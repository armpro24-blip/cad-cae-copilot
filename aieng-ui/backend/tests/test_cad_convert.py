"""CAD parts to checked STEP, with cadmpeg optional for unreadable FreeCAD files."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

b3d = pytest.importorskip("build123d")

from app import cad_convert, step_check  # noqa: E402
from app.analysis_convert import convert_file  # noqa: E402

CHECKER = Path(step_check.__file__)


def _check(folder: Path, shape, dump: dict | None = None) -> dict:
    """Run the checker as the converter does: in its own process."""
    b3d.export_step(shape, folder / "in.step")
    call = [sys.executable, "-I", str(CHECKER), str(folder / "in.step"), str(folder / "out.step")]
    if dump is not None:
        (folder / "dump.json").write_text(json.dumps(dump))
        call.append(str(folder / "dump.json"))
    ran = subprocess.run(call, capture_output=True, text=True, timeout=120)
    return json.loads(ran.stdout.strip().splitlines()[-1])


def _drawn(shape) -> dict:
    points, triangles = shape.tessellate(0.1)
    vertices = [dict(zip("xyz", tuple(p))) for p in points]
    return {"model": {"tessellations": [{"mesh": {"kind": "list", "vertices": vertices, "triangles": triangles}}]}}


def _box(x: float, *size: float):
    return b3d.Pos(x, 0, 0) * b3d.Box(*size, align=(b3d.Align.MIN,) * 3)


def test_a_good_part_is_measured(tmp_path):
    found = _check(tmp_path, _box(0, 40, 20, 10) - b3d.Pos(20, 10, 5) * b3d.Cylinder(4, 10))
    assert found["problems"] == [] and found["solids"] == 1 and found["faces"] == 7 and not found["repaired"]
    assert found["size_mm"] == [40, 20, 10]
    assert found["volume_mm3"] == pytest.approx(8000 - 3.14159265 * 16 * 10, rel=2e-3)


def test_neighbours_that_touch_overlap_or_almost_touch_are_told_apart(tmp_path):
    parts = [_box(0, 10, 10, 10), _box(10, 10, 10, 10), _box(20.05, 10, 10, 10), _box(29, 10, 10, 10), _box(80, 10, 10, 10)]
    near = _check(tmp_path, b3d.Compound(children=parts))["neighbours"]
    assert near["touching"] == 1 and near["pairs_not_examined"] == 0
    assert [(g["solids"], g["gap_mm"]) for g in near["gaps"]] == [([2, 3], 0.05)]
    assert [(o["solids"], o["volume_mm3"]) for o in near["overlaps"]] == [([3, 4], pytest.approx(105))]


def test_loose_faces_that_close_are_joined_and_an_open_box_is_refused(tmp_path):
    faces = _box(0, 30, 20, 10).faces()
    joined = _check(tmp_path, b3d.Compound(children=list(faces)))
    assert joined["problems"] == [] and joined["repaired"] and joined["volume_mm3"] == pytest.approx(6000)
    assert b3d.import_step(tmp_path / "out.step").solids()[0].volume == pytest.approx(6000)
    assert _check(tmp_path, b3d.Compound(children=list(faces[1:])))["problems"] == ["The file holds no closed solid."]


def test_the_shape_stored_by_the_cad_program_shows_a_missing_and_an_added_feature(tmp_path):
    plain = _box(0, 60, 40, 10)
    boss = plain + b3d.Pos(30, 20, 12) * b3d.Cylinder(5, 4)
    assert _check(tmp_path, boss, _drawn(boss))["problems"] == []
    for solid, drawn in ((plain, boss), (boss, plain)):
        assert "differs by 4 mm" in _check(tmp_path, solid, _drawn(drawn))["problems"][0]


@pytest.mark.parametrize("name", ["part.sldprt", "part.PRT.5"])
def test_without_cadmpeg_the_user_is_told_what_to_install(tmp_path, monkeypatch, name):
    monkeypatch.delenv("AIENG_CADMPEG_CMD", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(cad_convert, "_programs", lambda: tmp_path / "none")
    (tmp_path / name).write_bytes(b"x")
    said = convert_file({"source_path": str(tmp_path / name), "target": "step"})
    assert said["code"] == "cadmpeg_missing" and "Ask the user" in said["message"]
    assert [p.name for p in tmp_path.iterdir()] == [name]


def test_cadmpeg_is_found_where_the_user_unpacked_it(tmp_path, monkeypatch):
    monkeypatch.delenv("AIENG_CADMPEG_CMD", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(cad_convert, "_programs", lambda: tmp_path)
    program = tmp_path / "cadmpeg-1" / ("cadmpeg.exe" if os.name == "nt" else "cadmpeg")
    program.parent.mkdir()
    program.write_bytes(b"x")
    program.chmod(0o755)
    assert cad_convert._command() == str(program)


def test_envelope_delivers_only_the_exterior_and_limitations(tmp_path):
    source = tmp_path / "housing.STP"
    body = b3d.Box(20, 20, 20) - b3d.Box(8, 8, 8)
    bore = b3d.Pos(7, 0, 0) * b3d.Cylinder(1, 24)
    assembly = b3d.Compound(children=[body - bore, b3d.Box(2, 2, 2)])
    b3d.export_step(b3d.Pos(30, 0, 0) * assembly, source)
    original = source.read_bytes()
    existing = tmp_path / "housing-for-envelope"
    existing.mkdir()
    result = convert_file({"source_path": str(source), "target": "envelope"})
    assert result["status"] == "completed", result
    assert result["input_solids"] == 2 and result["output_solids"] == 1 and result["filled_shells"] == 1
    assert result["bounds_mm"] == pytest.approx([20, -10, -10, 40, 10, 10], abs=1e-5)
    folder = Path(result["path"])
    assert folder == tmp_path / "housing-for-envelope-2" and not list(existing.iterdir())
    assert result["files"] == ["envelope.step", "README.md"] and source.read_bytes() == original
    solid, = b3d.import_step(folder / "envelope.step").solids()
    assert solid.is_inside((30, 0, 0)) and not solid.is_inside((37, 0, 0))
    notes = (folder / "README.md").read_text(encoding="utf-8")
    for text in ["assembly metadata", "bores", "not automatic IP removal", "FEA", "mass", *result["retained"]]:
        assert text in notes


def test_envelope_rejects_unchanged_geometry_and_extra_options(tmp_path):
    source = tmp_path / "block.step"
    b3d.export_step(b3d.Box(10, 10, 10), source)
    request = {"source_path": str(source), "target": "envelope"}
    for extra in ({"file_case": 1}, {"k_factor": 0.4}, {"accept_not_read": ["holes"]}, {"mesh_only": True},
                  {"source_path": source.name}, {"source_path": str(source.with_suffix(".zip"))}):
        assert convert_file({**request, **extra})["code"] == "bad_input"
    result = convert_file(request)
    assert result["code"] == "not_usable" and result["problems"]
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("invalid", [
    {"input_solids": True}, {"output_solids": 2}, {"filled_shells": 0},
    {"bounds_mm": [0, 0, 0, 1, 1, float("nan")]}, {"retained": "all"}, {"warnings": [None]},
])
def test_invalid_envelope_report_blocks_delivery(tmp_path, monkeypatch, invalid):
    source = tmp_path / "housing.step"
    b3d.export_step(b3d.Box(8, 8, 8) - b3d.Box(2, 2, 2), source)

    def malformed(command):
        b3d.export_step(b3d.Box(8, 8, 8), Path(command[-1]))
        return {"input_solids": 1, "output_solids": 1, "filled_shells": 1, "bounds_mm": [-4]*3 + [4]*3,
                "warnings": [], "retained": ["outer shell"], **invalid}

    monkeypatch.setattr(cad_convert, "_checked", malformed)
    assert convert_file({"source_path": str(source), "target": "envelope"})["code"] == "not_converted"
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("names,reason", [
    (["root.CATProduct", "../escape.CATPart"], "flat native"),
    (["root.CATProduct", "C:\\outside.CATPart"], "flat native"),
    (["root.CATProduct", "a.CATPart", "A.catpart"], "Ambiguous"),
    (["root.CATProduct", "sub.CATProduct"], "without subassemblies"),
    (["root.CATProduct", "a.sldprt"], "same CAD"),
    (["root.SLDASM", "a.SLDPRT"], "Cannot verify SOLIDWORKS assembly revisions"),
    (["root.CATProduct", *(f"{i}.CATPart" for i in range(17))], "17 files"),
])
def test_bad_assembly_zip_is_never_delivered(tmp_path, names, reason):
    source = tmp_path / "assembly.zip"
    with zipfile.ZipFile(source, "w") as archive:
        for name in names:
            archive.writestr(name, b"x")
    result = convert_file({"source_path": str(source), "target": "step"})
    assert result["code"] == "bad_input" and reason in result["message"]
    assert list(tmp_path.iterdir()) == [source]


def test_assembly_directory_rejects_external_links(tmp_path):
    source = tmp_path / "assembly"
    source.mkdir()
    (source / "root.CATProduct").write_bytes(b"x")
    external = tmp_path / "other.CATPart"
    external.write_bytes(b"x")
    os.link(external, source / "part.CATPart")
    result = convert_file({"source_path": str(source), "target": "step"})
    assert result["code"] == "bad_input" and "unlinked" in result["message"]
    assert not (tmp_path / "assembly-for-step").exists()


def test_assembly_checker_occurrence_id(tmp_path, monkeypatch):
    import re

    from OCP.XCAFDoc import XCAFDoc_ShapeTool

    b3d.export_step(_box(0, 10, 4, 2), tmp_path / "part.step")
    plan = {"name": "Pair", "parts": [{"name": "Block", "step": "part.step"}], "instances": [
        {"name": "电机", "part": "Block", "transform": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]},
        {"name": "Second", "part": "Block", "transform": [[1, 0, 0, 30], [0, 1, 0, 0], [0, 0, 1, 0]]},
    ]}
    (tmp_path / "assembly.json").write_text(json.dumps(plan))
    original = step_check._name

    # Linux XCAF can expose the occurrence ID instead of the UTF-8 STEP name.
    def read_name(label):
        if XCAFDoc_ShapeTool.IsComponent_s(label) and original(label) != "Second":
            data = (tmp_path / "assembly.step").read_bytes()
            ids = re.findall(rb"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('([^']+)','([^']+)'", data)
            return next(i.decode() for i, name in ids if name == id_for.encode())
        return original(label)

    monkeypatch.setattr(step_check, "_name", read_name)
    id_for = "电机"
    assert not step_check._assembly(tmp_path)["problems"]
    id_for = "Second"
    with pytest.raises(ValueError, match="instance or link changed"):
        step_check._assembly(tmp_path)


@pytest.mark.parametrize("root, part, first", [("Pair", "Block", "First"), ("组装-Pär", "Körper", "电机")])
def test_assembly_checker_places_named_repeated_parts_and_refuses_scaling(tmp_path, root, part, first):
    b3d.export_step(_box(0, 10, 4, 2), tmp_path / "part.step")
    instances = [
        {"name": first, "part": part, "transform": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]},
        {"name": "Second", "part": part, "transform": [[0, -1, 0, 30], [1, 0, 0, 5], [0, 0, 1, 0]]},
    ]
    plan = {"name": root, "parts": [{"name": part, "step": "part.step"}], "instances": instances}

    def run():
        (tmp_path / "assembly.json").write_text(json.dumps(plan))
        return cad_convert._checked([sys.executable, "-I", str(CHECKER), "--assembly", str(tmp_path)])

    result = run()
    assert result["problems"] == [] and result["solids"] == 2 and result["size_mm"] == [30, 15, 2]
    instances[1]["transform"][0][1] = -2
    assert "rigid" in run()["problems"][0]


def test_an_assembly_is_refused(tmp_path):
    (tmp_path / "all.sldasm").write_bytes(b"x")
    assert convert_file({"source_path": str(tmp_path / "all.sldasm"), "target": "step"})["code"] == "bad_input"


# ── With the real reader ────────────────────────────────────────────────────

def _freecad(path: Path, shape) -> Path:
    """A FreeCAD document with one shape, written by hand."""
    b3d.export_brep(shape, path.with_suffix(".brp"))
    document = """<?xml version='1.0' encoding='utf-8'?>
<Document SchemaVersion="4" ProgramVersion="0.21" FileVersion="1">
<Properties Count="0"></Properties>
<Objects Count="1"><Object type="Part::Feature" name="Body" id="1"/></Objects>
<ObjectData Count="1"><Object name="Body"><Properties Count="1">
<Property name="Shape" type="Part::PropertyPartShape"><Part file="PartShape.brp"/></Property>
</Properties></Object></ObjectData>
</Document>
"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Document.xml", document)
        archive.write(path.with_suffix(".brp"), "PartShape.brp")
    path.with_suffix(".brp").unlink()
    return path


@pytest.fixture()
def cadmpeg():
    import os

    if not os.environ.get("AIENG_CADMPEG_CMD"):
        pytest.skip("Set AIENG_CADMPEG_CMD to a cadmpeg executable")


def test_a_native_part_becomes_a_checked_step_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_CADMPEG_CMD", str(tmp_path / "missing"))
    solid = _box(0, 40, 20, 10) - b3d.Pos(20, 10, 5) * b3d.Cylinder(4, 10)
    source = _freecad(tmp_path / "plate 2.5.FCStd", b3d.Pos(-50, 0, 0) * solid)
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["status"] == "completed", said
    folder = tmp_path / "plate 2.5-for-step"
    assert Path(said["path"]) == folder and said["files"] == ["plate 2.5.step", "README.md"]
    read = b3d.import_step(folder / "plate 2.5.step")
    assert read.volume == pytest.approx(solid.volume)
    assert read.bounding_box().min.X == pytest.approx(-50)
    assert "| Size (mm) | 40 x 20 x 10 |" in (folder / "README.md").read_text(encoding="utf-8")
    assert said["source"]["read_by"] == "OpenCASCADE"
    assert any("independent mesh" in w for w in said["warnings"])


def test_a_part_that_does_not_close_is_not_delivered(tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_CADMPEG_CMD", str(tmp_path / "missing"))
    source = _freecad(tmp_path / "open.FCStd", b3d.Shell(list(_box(0, 30, 20, 10).faces()[1:])))
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["code"] in ("not_usable", "not_converted")
    assert [p.name for p in tmp_path.iterdir()] == ["open.FCStd"]


def test_missing_freecad_geometry_is_not_bypassed(tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_CADMPEG_CMD", str(tmp_path / "missing"))
    source = tmp_path / "missing.FCStd"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Document.xml", '<Document><Objects><Object type="Part::Feature" name="Body"/></Objects>'
                         '<ObjectData><Object name="Body"><Properties><Property name="Shape"><Part file="gone.brp"/>'
                         '</Property></Properties></Object></ObjectData></Document>')
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["code"] == "not_converted" and "no stored solid" in said["message"]
    assert list(tmp_path.iterdir()) == [source]


def test_unreadable_freecad_uses_cadmpeg_and_checks_the_result(tmp_path, cadmpeg):
    source = _freecad(tmp_path / "part.FCStd", _box(0, 30, 20, 10))
    with zipfile.ZipFile(source, "a") as archive:
        # The XML declaration disagrees with the bytes; only cadmpeg can read this document.
        archive.writestr("GuiDocument.xml", b'<?xml version="1.0" encoding="UTF-16"?><GuiDocument/>')
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["status"] == "completed", said
    assert said["source"]["read_by"].startswith("cadmpeg")
    assert said["checks"][0]["value"] == 1 and said["part"]["volume_mm3"] == pytest.approx(6000)


@pytest.mark.parametrize("ext", [".IGES", ".brp"])
def test_exchange_formats_preserve_both_solid_positions(tmp_path, ext, monkeypatch):
    from OCP.IGESControl import IGESControl_Controller, IGESControl_Writer

    monkeypatch.setenv("AIENG_CADMPEG_CMD", str(tmp_path / "missing"))
    source = tmp_path / ("boxes" + ext)
    boxes = b3d.Compound(children=[_box(x, 2, 4, 6) for x in (-7, 10)])
    if ext == ".IGES":
        IGESControl_Controller.Init_s()
        writer = IGESControl_Writer("MM", 0)
        assert writer.AddShape(boxes.wrapped)
        assert writer.Write(str(source))
    else:
        b3d.export_brep(boxes, source)
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["status"] == "completed", said
    assert said["source"]["read_by"] == "OpenCASCADE"
    assert said["part"]["solids"] == 2 and said["part"]["volume_mm3"] == pytest.approx(96)
    assert any(("joined" if ext == ".IGES" else "no length unit") in w for w in said["warnings"])
    read = b3d.import_step(Path(said["path"]) / "boxes.step")
    assert sorted(s.center().X for s in read.solids()) == pytest.approx([-6, 11])


@pytest.mark.parametrize("target, intent", [
    ("step", None), ("step", []), ("step", "catia"), ("abaqus", "abaqus_analysis"),
    ("parts", "catia_view"), ("envelope", "catia_edit"),
])
def test_invalid_handoff_precedes_conversion(tmp_path, target, intent):
    result = convert_file({"source_path": str(tmp_path / "absent.prt"), "target": target, "handoff": intent})
    assert result["code"] == "bad_input" and "handoff" in result["message"]
    assert not list(tmp_path.iterdir())


def test_handoff_does_not_guess_prt_origin_or_hide_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_CADMPEG_CMD", str(tmp_path / "missing"))
    source = tmp_path / "housing.PRT.3"
    source.touch()
    result = convert_file({"source_path": str(source), "target": "step", "handoff": "catia_edit"})
    assert result["status"] == "error" and result["code"] == "cadmpeg_missing"
    assert "NX" in result["message"] and "Creo" in result["message"]
    assert "handoff" not in result and list(tmp_path.iterdir()) == [source]


def test_handoff_adds_guidance_only_to_checked_step(tmp_path):
    source = tmp_path / "part.brep"
    b3d.export_brep(_box(0, 1, 2, 3), source)
    request = {"source_path": str(source), "target": "step"}
    plain = convert_file(request)
    assert plain["status"] == "completed" and "handoff" not in plain
    assert "Requested use" not in (Path(plain["path"]) / "README.md").read_text(encoding="utf-8")
    for intent, application, action in [
        ("catia_edit", "CATIA", "sketches"), ("catia_view", "CATIA", "orientation"),
        ("abaqus_geometry", "Abaqus", "diagnostics"), ("abaqus_analysis", "Abaqus", "mesh quality"),
    ]:
        result = convert_file({**request, "handoff": intent})
        assert result["status"] == "completed", result
        for key in ("target", "files", "checks", "warnings", "part", "not_carried"):
            assert result[key] == plain[key], (intent, key)
        info = result["handoff"]
        assert info["intent"] == intent and info["application"] == application and info["target_run"] is False
        assert "STEP geometry" in info["delivered"] and "OpenCASCADE" in info["verified_locally"]
        assert "No native feature history" in info["limitations"] and "simulation results" in info["limitations"]
        assert action in " ".join(info["next_checks"])
        if intent == "abaqus_analysis":
            missing = " ".join(info["missing_inputs"]).lower()
            assert all(item in missing for item in ("units", "materials", "loads", "boundary", "contacts", "mesh"))
        else:
            assert not info["missing_inputs"]
        page = (Path(result["path"]) / "README.md").read_text(encoding="utf-8")
        for text in (intent, f"{application} was not run", info["delivered"], info["limitations"],
                     *info["next_checks"], *info["missing_inputs"], *plain["warnings"]):
            assert text in page


def test_failed_readme_write_leaves_no_partial_delivery(tmp_path, monkeypatch):
    source = tmp_path / "part.brep"
    b3d.export_brep(_box(0, 1, 2, 3), source)
    write = Path.write_text

    def fail_page(path, *args, **kwargs):
        if path.name == "README.md":
            raise OSError("no space for page")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_page)
    result = convert_file({"source_path": str(source), "target": "step"})
    assert result["code"] == "not_written" and "no space for page" in result["message"]
    assert list(tmp_path.iterdir()) == [source]


def test_no_partial_brep_delivery(tmp_path):
    source = tmp_path / "partial.brep"
    b3d.export_brep(b3d.Compound(children=[_box(0, 1, 1, 1), _box(4, 1, 1, 1).faces()[0]]), source)
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["code"] == "not_converted" and "Loose geometry" in said["message"]
    assert list(tmp_path.iterdir()) == [source]


def test_freecad_requires_checked_step(tmp_path, monkeypatch):
    monkeypatch.delenv("FREECAD_CMD", raising=False)
    monkeypatch.setattr(cad_convert, "_standard_freecad", lambda: [])
    source = tmp_path / "plate.stp"
    request = {"source_path": str(source), "target": "freecad"}
    assert convert_file(request)["code"] == "bad_input"
    source.write_bytes(b"not STEP")
    assert convert_file(request)["code"] == "not_usable"
    assert list(tmp_path.iterdir()) == [source]
    b3d.export_step(_box(-3, 10, 4, 2), source)
    said = convert_file(request)
    assert said["target"] == "step" and "No standard FreeCADCmd" in said["warnings"][0]
    assert "Which trusted FreeCADCmd" in said["warnings"][0] and "FREECAD_CMD" in said["warnings"][0]
    assert (Path(said["path"]) / "plate.step").read_bytes() == source.read_bytes()
    assert not any("Reopened" in c["check"] for c in said["checks"])


def test_offline_through_bores_are_measured_on_step_only(tmp_path, monkeypatch):
    monkeypatch.setenv("FREECAD_CMD", str(tmp_path / "missing"))
    source = tmp_path / "angled.step"
    plate = _box(-10, 40, 30, 6)
    for x, y, d in [(-5, 6, 4), (7, 22, 8)]:
        plate -= b3d.Pos(x, y, 3) * b3d.Cylinder(d / 2, 8)
    plate -= b3d.Pos(18, 12, 6) * b3d.Cylinder(2, 4)  # blind
    b3d.export_step(plate, source)
    result = convert_file({"source_path": str(source), "target": "freecad"})
    checks = {c["check"]: c["value"] for c in result["checks"]}
    assert result["target"] == "step" and "FreeCAD version" not in checks
    assert checks["STEP bore pitch (mm)"] == pytest.approx(20)
    assert checks["STEP bore 2 diameter (mm)"] == pytest.approx(8)
    assert result["part"]["volume_mm3"] == pytest.approx(plate.volume)


@pytest.mark.skipif(not os.environ.get("FREECAD_CMD"), reason="requires explicit FreeCADCmd")
@pytest.mark.parametrize("count", [1, 2, 3])
def test_freecad_reopened_bores(tmp_path, count):
    source = tmp_path / "plate.step"
    plate = _box(-10, 40, 30, 6)
    holes = [(-5, 6, 4), (7, 22, 8), (20, 10, 6)][:count]
    for x, y, diameter in holes:
        plate -= b3d.Pos(x, y, 3) * b3d.Cylinder(diameter / 2, 8)
    b3d.export_step(plate, source)
    said = convert_file({"source_path": str(source), "target": "freecad"})
    assert said["target"] == "freecad", said
    checks = {c["check"]: c["value"] for c in said["checks"]}
    assert checks["STEP SHA-256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert checks["FreeCAD version"]
    for i, (x, y, diameter) in enumerate(holes, 1):
        assert checks[f"Reopened bore {i} centre X (mm)"] == pytest.approx(x)
        assert checks[f"Reopened bore {i} centre Y (mm)"] == pytest.approx(y)
        assert checks[f"Reopened bore {i} diameter (mm)"] == pytest.approx(diameter)
    if count == 2:
        assert checks["Reopened bore pitch (mm)"] == pytest.approx(20)
    else:
        assert "Reopened bore pitch (mm)" not in checks


@pytest.mark.skipif(not os.environ.get("FREECAD_CMD"), reason="requires explicit FreeCADCmd")
def test_freecad_notch_is_not_a_bore(tmp_path):
    source = tmp_path / "notch.step"
    b3d.export_step(_box(0, 20, 20, 6) - b3d.Pos(0, 10, 3) * b3d.Cylinder(4, 8), source)
    data, record = cad_convert.to_freecad(source)
    assert record["target"] == "step" and data == source.read_bytes()
    assert not any("Reopened" in c["check"] for c in record["checks"])


def test_freecad_discovery_and_override(tmp_path, monkeypatch):
    monkeypatch.delenv("FREECAD_CMD", raising=False)
    name = "FreeCADCmd.exe" if os.name == "nt" else "freecadcmd"
    commands = [tmp_path / version / "bin" / name for version in ("FreeCAD 1.0", "FreeCAD 1.1")]
    for command in commands:
        command.parent.mkdir(parents=True)
        command.touch(mode=0o755)
    if os.name == "nt":
        monkeypatch.setattr(cad_convert, "_program_files", lambda: tmp_path)
    else:
        monkeypatch.setattr(cad_convert, "_standard_freecad", lambda: commands)
        # Temporary directories are not system-owned.
        monkeypatch.setattr(cad_convert, "_installed", Path.is_file)

    selected, reason = cad_convert._freecad_command()
    assert selected is None and "Multiple" in reason and "Which trusted FreeCADCmd" in reason
    monkeypatch.setenv("FREECAD_CMD", str(commands[1]))
    assert cad_convert._freecad_command() == (commands[1], "")
    commands[1].unlink()
    for override in (str(commands[1]), "", name, str(tmp_path)):
        monkeypatch.setenv("FREECAD_CMD", override)
        selected, reason = cad_convert._freecad_command()
        assert selected is None and "Invalid FREECAD_CMD" in reason and "Which trusted FreeCADCmd" in reason
    monkeypatch.delenv("FREECAD_CMD")
    assert cad_convert._freecad_command() == (commands[0], "")


def test_uncertain_freecad_is_not_executed(tmp_path, monkeypatch):
    monkeypatch.delenv("FREECAD_CMD", raising=False)
    suspect = tmp_path / "FreeCADCmd.exe"
    suspect.mkdir()
    monkeypatch.setattr(cad_convert, "_standard_freecad", lambda: [suspect])
    monkeypatch.setattr(cad_convert, "_freecad", lambda *args: pytest.fail("unexpected launch"))
    source = tmp_path / "box.step"
    b3d.export_step(_box(0, 3, 4, 5), source)
    said = convert_file({"source_path": str(source), "target": "freecad"})
    assert said["target"] == "step" and "Could not verify" in said["warnings"][0]
    assert "Which trusted FreeCADCmd" in said["warnings"][0]
    assert (Path(said["path"]) / "box.step").read_bytes() == source.read_bytes()


def test_invalid_freecad_override_not_hidden_by_unsupported_geometry(tmp_path, monkeypatch):
    monkeypatch.setenv("FREECAD_CMD", "relative")
    source = tmp_path / "pair.step"
    b3d.export_step(b3d.Compound(children=[_box(x, 1, 2, 3) for x in (0, 5)]), source)
    said = convert_file({"source_path": str(source), "target": "freecad"})
    assert said["target"] == "step"
    assert "one solid" in said["warnings"][0] and "Invalid FREECAD_CMD" in said["warnings"][0]


def test_freecad_disables_system_addons(tmp_path, monkeypatch):
    command = tmp_path / "bin" / "FreeCADCmd.exe"
    for module in ("Part", "FreecadRobustMCPBridge", "Extra"):
        (tmp_path / "Mod" / module).mkdir(parents=True)
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args))
    cad_convert._freecad(command, tmp_path, "")
    args, = calls
    assert "--safe-mode" in args
    assert {args[i + 1] for i, v in enumerate(args) if v == "--disable-addon"} == {"FreecadRobustMCPBridge", "Extra"}
