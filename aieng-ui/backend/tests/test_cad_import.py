"""IGES, BREP and FreeCAD parts arrive as the same solid; unclear files are refused."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app import runtime
from tests.test_convert_new_revision import client, convert, project_id  # noqa: F401 - fixtures

cad = pytest.importorskip("build123d")


def _plate():
    plate = cad.Box(60, 40, 10) - cad.Pos(-20, 0, 0) * cad.Cylinder(4, 30) - cad.Pos(20, 0, 0) * cad.Cylinder(4, 30)
    return cad.fillet(plate.edges().filter_by(cad.Axis.Z).group_by(lambda e: e.length)[0].filter_by(cad.GeomType.LINE), 3)


def _iges(shape, path: Path, solids: bool) -> Path:
    from OCP.IGESControl import IGESControl_Controller, IGESControl_Writer

    IGESControl_Controller.Init_s()
    writer = IGESControl_Writer("MM", int(solids))
    assert writer.AddShape(shape.wrapped)
    writer.ComputeModel()
    assert writer.Write(str(path))
    return path


def _brep(shape, path: Path, binary: bool = False) -> Path:
    from OCP.BinTools import BinTools
    from OCP.BRepTools import BRepTools

    (BinTools if binary else BRepTools).Write_s(shape.wrapped, str(path))
    return path


def _freecad(folder: Path, objects: list[dict]) -> Path:
    """A document in FreeCAD's layout: an XML list of objects and one BREP file per shape."""
    path = folder / "part.FCStd"
    listed, data = "", ""
    with zipfile.ZipFile(path, "w") as archive:
        for item in objects:
            name = item["name"]
            listed += f'<Object type="{item["type"]}" name="{name}"/>'
            fields = f'<Property name="Label"><String value="{item.get("label", name)}"/></Property>'
            fields += f'<Property name="Visibility"><Bool value="{str(item.get("shown", True)).lower()}"/></Property>'
            if "at" in item:
                x, y, z = item["at"]
                fields += (f'<Property name="Placement"><PropertyPlacement Px="{x}" Py="{y}" Pz="{z}" '
                           'Q0="0" Q1="0" Q2="0" Q3="1"/></Property>')
            if "shape" in item:
                archive.write(_brep(item["shape"], folder / f"{name}.brp"), f"{name}.Shape.brp")
                fields += f'<Property name="Shape"><Part file="{name}.Shape.brp"/></Property>'
            if "link" in item:
                fields += (f'<Property name="LinkedObject"><XLink file="{item.get("file", "")}" name="{item["link"]}"/>'
                           f'</Property><Property name="ElementCount"><Integer value="{item.get("count", 0)}"/></Property>'
                           f'<Property name="LinkTransform"><Bool value="{str(item.get("follows", False)).lower()}"/></Property>')
            if "group" in item:
                fields += '<Property name="Group"><LinkList>' + "".join(
                    f'<Link value="{g}"/>' for g in item["group"]) + "</LinkList></Property>"
            data += f'<Object name="{name}"><Properties>{fields}</Properties></Object>'
        archive.writestr("Document.xml", f"<Document><Objects>{listed}</Objects><ObjectData>{data}</ObjectData></Document>")
    return path


@pytest.mark.parametrize("kind", ["iges_faces", "iges_solid", "brep", "brep_binary", "freecad"])
def test_part_arrives_as_the_same_solid(project_id, tmp_path, kind) -> None:  # noqa: F811
    plate = _plate()
    source = {
        "iges_faces": lambda: _iges(plate, tmp_path / "part.igs", False),
        "iges_solid": lambda: _iges(plate, tmp_path / "part.IGES", True),
        "brep": lambda: _brep(plate, tmp_path / "part.brep"),
        "brep_binary": lambda: _brep(plate, tmp_path / "part.brep", binary=True),
        "freecad": lambda: _freecad(tmp_path, [{"name": "Body", "type": "Part::Feature", "shape": plate}]),
    }[kind]()
    result = convert(project_id=project_id, sourcePath=str(source))
    assert result["ok"], result
    read = result["converted_from"]
    assert (read["solids"], read["faces"]) == (1, len(plate.faces()))
    assert read["volume_mm3"] == pytest.approx(plate.volume, rel=1e-6)
    assert read["size_mm"] == pytest.approx([60, 40, 10], abs=1e-3)
    # Its faces can be named, so it can be analysed.
    setup = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": "bolt holes",
        "load": {"at": "top", "force_n": 100, "direction": "-Z"}})
    assert setup["status"] == "ok", setup


def test_freecad_document_keeps_places_and_skips_what_is_not_the_part(tmp_path) -> None:
    from app.cad_import import convert_to_step

    source = _freecad(tmp_path, [
        {"name": "Part", "type": "App::Part", "group": ["Body", "Pin"], "at": (100, 0, 0)},
        {"name": "Body", "type": "PartDesign::Body", "group": ["Pad"], "shape": cad.Box(10, 10, 10), "label": "Housing"},
        {"name": "Pad", "type": "PartDesign::Pad", "shape": cad.Box(10, 10, 10)},
        {"name": "Pin", "type": "Part::Cylinder", "shape": cad.Cylinder(2, 10), "at": (0, 0, 20)},
        {"name": "Old", "type": "Part::Box", "shape": cad.Box(500, 5, 5), "shown": False},
        {"name": "Sketch", "type": "Sketcher::SketchObject", "shape": cad.Rectangle(300, 300)},
    ])
    read = convert_to_step(source, tmp_path / "out.step")
    assert read["solids"] == 2
    parts = {p.label: p.bounding_box().center() for p in cad.import_step(tmp_path / "out.step").children}
    assert parts["Housing"].X == pytest.approx(100, abs=1e-3)
    assert (parts["Pin"].X, parts["Pin"].Z) == pytest.approx((100, 20), abs=1e-3)


def test_freecad_assembly_places_every_linked_copy(tmp_path) -> None:
    """The assembly workbench hides the parts and shows links to them, each with its own place."""
    from app.cad_import import CadImportError, convert_to_step

    parts = [
        {"name": "Group", "type": "App::DocumentObjectGroup", "group": ["Pin", "Unit"], "shown": False},
        {"name": "Pin", "type": "Part::Feature", "shape": cad.Cylinder(2, 10), "at": (0, 0, 7), "shown": False},
        {"name": "Unit", "type": "App::Part", "group": ["Arm", "Spare"], "shown": False},
        {"name": "Arm", "type": "Part::Feature", "shape": cad.Box(30, 5, 5), "at": (0, 4, 0)},
        {"name": "Spare", "type": "Part::Feature", "shape": cad.Box(9, 9, 9), "shown": False},
    ]
    links = [
        {"name": "Assembly", "type": "Assembly::AssemblyObject", "group": ["Pin1", "Pin2", "Unit1", "Off"], "at": (0, 0, 100)},
        {"name": "Pin1", "type": "App::Link", "link": "Pin", "at": (50, 0, 0)},
        {"name": "Pin2", "type": "App::Link", "link": "Pin", "at": (-50, 0, 0), "follows": True},
        {"name": "Unit1", "type": "App::Link", "link": "Unit", "at": (0, 60, 0)},
        {"name": "Off", "type": "App::Link", "link": "Pin", "shown": False},
    ]
    assert convert_to_step(_freecad(tmp_path, parts + links), tmp_path / "out.step")["solids"] == 3
    at = {p.label: tuple(p.bounding_box().center()) for p in cad.import_step(tmp_path / "out.step").children}
    assert at["Pin1"] == pytest.approx((50, 0, 100), abs=1e-3)  # the link's place replaces the part's own
    assert at["Pin2"] == pytest.approx((-50, 0, 107), abs=1e-3)  # unless the link follows it
    assert at["Arm"] == pytest.approx((0, 64, 100), abs=1e-3)
    row = {"name": "Row", "type": "App::Link", "link": "Pin", "count": 4}
    with pytest.raises(CadImportError, match="Row .* is an array"):
        convert_to_step(_freecad(tmp_path, [*parts, row]), tmp_path / "out.step")
    loop = [{"name": "A", "type": "App::Link", "link": "B"}, {"name": "B", "type": "App::Link", "link": "A"}]
    with pytest.raises(CadImportError, match="leads back to itself"):
        convert_to_step(_freecad(tmp_path, loop), tmp_path / "out.step")


def test_hidden_freecad_part_is_read_when_it_is_the_only_one(tmp_path) -> None:
    """FreeCAD's own FEMExample.FCStd hides the part and shows the results."""
    from app.cad_import import CadImportError, convert_to_step

    beam = {"name": "Box", "type": "Part::Box", "shape": cad.Box(80, 10, 10), "shown": False}
    read = convert_to_step(_freecad(tmp_path, [beam]), tmp_path / "out.step")
    assert read["solids"] == 1 and any("Box, is hidden" in note for note in read["notes"])
    other = {"name": "Tool", "type": "Part::Box", "shape": cad.Box(5, 5, 5), "shown": False}
    with pytest.raises(CadImportError, match="hidden: Box, Tool"):
        convert_to_step(_freecad(tmp_path, [beam, other]), tmp_path / "out.step")


def test_separate_bodies_in_loose_faces_all_arrive(tmp_path) -> None:
    from app.cad_import import convert_to_step

    # A full sphere has no open edge; it was once dropped without a word.
    model = cad.Compound(children=[cad.Box(20, 20, 20), cad.Pos(40, 0, 0) * cad.Sphere(8)])
    read = convert_to_step(_iges(model, tmp_path / "two.igs", False), tmp_path / "two.step")
    assert read["solids"] == 2 and read["volume_mm3"] == pytest.approx(8000 + 4 / 3 * 3.14159265 * 512, rel=1e-5)


def test_unclear_files_are_refused_with_the_way_out(project_id, tmp_path) -> None:  # noqa: F811
    box = cad.Box(20, 20, 20)
    open_box = cad.Compound(children=list(box.faces())[:-1])
    touching = cad.Compound(children=[cad.Box(20, 20, 20), cad.Pos(20, 0, 0) * cad.Box(20, 20, 20)])
    boss = cad.Compound(children=[cad.Box(20, 20, 20), cad.Pos(0, 0, 12) * cad.Cylinder(4, 4)])
    hollow = box - cad.Box(5, 5, 5)
    native = tmp_path / "part.SLDPRT"
    native.write_bytes(b"native")
    linked = _freecad(tmp_path, [{"name": "Copy", "type": "App::Link", "link": "Bolt", "file": "../bolt.FCStd"},
                                 {"name": "Body", "type": "Part::Feature", "shape": box}])
    for source, reason in (
        (_iges(open_box, tmp_path / "open.igs", False), "4 edges stay open"),
        (_iges(touching, tmp_path / "touching.igs", False), "cannot be told apart"),
        (_iges(boss, tmp_path / "boss.igs", False), "cannot be told apart"),
        (_iges(hollow, tmp_path / "hollow.igs", False), "cavity"),
        (native, "SolidWorks: File > Save As"),
        (linked, "stored in another FreeCAD file, bolt.FCStd"),
    ):
        result = convert(project_id=project_id, sourcePath=str(source))
        assert result["status"] == "error" and reason in result["message"], (source.name, result)
    # Nothing was imported on the way.
    assert not [p for p in tmp_path.rglob("*.aieng")]


def test_upload_keeps_the_original_beside_the_step(client, project_id, tmp_path) -> None:  # noqa: F811
    source = _iges(_plate(), tmp_path / "part.igs", False)
    url = f"/api/projects/{project_id}/upload"
    response = client.post(url, files={"file": ("part.igs", source.read_bytes())})
    assert response.status_code == 200, response.text
    step = response.json()["source_step"]
    assert step.endswith("part.step")
    folder = next(tmp_path.rglob("part.step")).parent
    assert (folder / "part.igs").read_bytes() == source.read_bytes()
    refused = client.post(url, files={"file": ("part.ipt", b"native")})
    assert refused.status_code == 400 and "Inventor" in refused.json()["detail"]
