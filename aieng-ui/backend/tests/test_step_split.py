import json
import re
import subprocess
import sys

import numpy as np
import pytest

pytest.importorskip("OCP")
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Trsf
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Reader, STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_LabelSequence
from OCP.TopLoc import TopLoc_Location

from app import step_check


def _run(*args):
    run = subprocess.run([sys.executable, step_check.__file__, *args],
                         capture_output=True, timeout=30, check=True)
    return json.loads(run.stdout.splitlines()[-1])


def _split(source, out):
    return _run("--split", source, out)


@pytest.fixture
def assembly(tmp_path):
    doc, tool = step_check._document()
    root, group = tool.NewShape(), tool.NewShape()

    def add(parent, label, matrix):
        tr = gp_Trsf()
        tr.SetValues(*matrix)
        child = tool.AddComponent(parent, label, TopLoc_Location(tr))
        TDataStd_Name.Set_s(child, TCollection_ExtendedString("same"))

    for x in (2, 8):
        part = tool.AddShape(BRepPrimAPI_MakeBox(1, 2, 3).Shape(), False)
        TDataStd_Name.Set_s(part, TCollection_ExtendedString("../duplicate"))
        add(group, part, (1, 0, 0, x, 0, 1, 0, 0, 0, 0, 1, 0))
    for z in (0, 10):
        add(root, group, (0, -1, 0, 5, 1, 0, 0, 0, 0, 0, 1, z))
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    source = tmp_path / "source.step"
    assert writer.Transfer(doc, STEPControl_AsIs)
    assert writer.Write(str(source)) == IFSelect_RetDone
    out = tmp_path / "out"
    out.mkdir()
    return source, out


@pytest.fixture
def multisolid(tmp_path, request):
    from OCP.gp import gp_Pnt

    doc, tool = step_check._document()
    root = tool.NewShape()
    for index, name in enumerate(("LED", "switch")):
        parent = tool.NewShape()
        TDataStd_Name.Set_s(parent, TCollection_ExtendedString(name))
        shape = _members(BRepPrimAPI_MakeBox(1, 2, 3).Shape(),
                         BRepPrimAPI_MakeBox(gp_Pnt(4, 0, 0), 2 + index, 1, 1).Shape())
        leaf = tool.AddShape(shape, False)
        TDataStd_Name.Set_s(leaf, TCollection_ExtendedString(getattr(request, "param", "COMPOUND"), True))
        tool.AddComponent(parent, leaf, TopLoc_Location())
        for z in range(index + 1):
            tr = gp_Trsf()
            tr.SetValues(0, -1, 0, 5, 1, 0, 0, 10 * index, 0, 0, 1, 8 * z)
            tool.AddComponent(root, parent, TopLoc_Location(tr))
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    source, out = tmp_path / "source.step", tmp_path / "out"
    assert writer.Transfer(doc, STEPControl_AsIs)
    assert writer.Write(str(source)) == IFSelect_RetDone
    out.mkdir()
    return source, out


@pytest.mark.parametrize("multisolid", ["Körper-电机"], indirect=True)
def test_multisolid_split_product_name(multisolid):
    source, out = multisolid
    result = _split(source, out)
    assert [row["part"] for row in result["placements"]] == ["P001", "P002", "P002"]
    assert len(result["parts"]) == 2
    for part in result["parts"]:
        doc, tool = step_check._document()
        reader = STEPCAFControl_Reader()
        assert reader.ReadFile(str(out / part["file"])) == IFSelect_RetDone and reader.Transfer(doc)
        roots = TDF_LabelSequence()
        tool.GetFreeShapes(roots)
        assert roots.Length() == 1
        assert step_check._name(roots.Value(1)) == part["name"] == "Körper-电机"


@pytest.mark.parametrize("persistent", [False, True])
def test_multisolid_retry_uses_measured_uncertainty(tmp_path, monkeypatch, persistent):
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopoDS import TopoDS

    shape = _members(BRepPrimAPI_MakeBox(1, 2, 3).Shape(), BRepPrimAPI_MakeBox(2, 2, 3).Shape())
    vertex = TopoDS.Vertex_s(step_check._parts(shape, TopAbs_VERTEX)[-1])
    BRep_Builder().UpdateVertex(vertex, 0.009)
    path = tmp_path / "part.step"
    roundtrip = step_check._roundtrip_part
    attempts = []

    def changed_readback(shape, path, name, count, tolerance):
        attempts.append(tolerance)
        actual = roundtrip(shape, path, name, count, tolerance)
        if persistent or tolerance is None:
            return [actual[0], actual[0]]
        return actual

    monkeypatch.setattr(step_check, "_roundtrip_part", changed_readback)
    if persistent:
        with pytest.raises(ValueError, match="geometry changed"):
            step_check._write_part(shape, path, "part", split=True)
    else:
        assert len(step_check._write_part(shape, path, "part", split=True)) == 2
    assert attempts == [None, 0.009]
    uncertainty = re.search(r"UNCERTAINTY_MEASURE_WITH_UNIT\s*\(LENGTH_MEASURE\(([^)]+)", path.read_text())
    assert float(uncertainty[1]) == pytest.approx(0.009)


def _indirect(data, count=2, *, repeat_frame=True):
    # Keep occurrence endpoints on the original representation, moving only its solids.
    leaves = re.findall(r"(#\d+) = SHAPE_REPRESENTATION\('',\((#\d+),(#\d+,#\d+)\),(#\d+)\);", data)
    assert len(leaves) == 2
    for i, (rep, frame, solids, context) in enumerate(leaves[:count]):
        items = f"{frame},{solids}" if repeat_frame else solids
        data = data.replace(
            f"{rep} = SHAPE_REPRESENTATION('',({frame},{solids}),{context});",
            f"{rep} = SHAPE_REPRESENTATION('',({frame}),{context});\n"
            f"#900{i} = ADVANCED_BREP_SHAPE_REPRESENTATION('',({items}),{context});\n"
            f"#910{i} = SHAPE_REPRESENTATION_RELATIONSHIP('','',{rep},#900{i});",
        )
    return data


@pytest.mark.parametrize("layout", ["direct", "repeated_frame", "solids_only"])
def test_multisolid_definitions_keep_local_geometry_and_world_occurrences(tmp_path, multisolid, layout):
    source, out = multisolid
    if layout != "direct":
        source.write_text(_indirect(source.read_text(), repeat_frame=layout == "repeated_frame"))
    for args in [("--changes", source, source, out), ("--envelope", source, out / "envelope.step")]:
        assert "Multi-solid" in _run(*args)["problems"][0]
        assert not list(out.iterdir())
    result = _split(source, out)
    assert result["parts"] == [
        {"id": pid, "name": "COMPOUND", "file": pid + ".step", "quantity": i}
        for i, pid in enumerate(("P001", "P002"), 1)
    ]
    assert [row["part"] for row in result["placements"]] == ["P001", "P002", "P002"]
    for i, part in enumerate(result["parts"]):
        path = out / part["file"]
        assert path.read_bytes().count(b"PRODUCT(") == 1
        reader = STEPControl_Reader()
        assert reader.ReadFile(str(path)) == IFSelect_RetDone and reader.TransferRoots() == 1
        first, second = step_check._parts(reader.OneShape(), step_check.TopAbs_SOLID)
        assert step_check._bounds(first) == pytest.approx((0, 0, 0, 1, 2, 3))
        assert step_check._bounds(second) == pytest.approx((4, 0, 0, 6 + i, 1, 1))
    for row, (i, z) in zip(result["placements"], [(0, 0), (1, 0), (1, 8)], strict=True):
        assert ("LED", "switch")[i] in row["path"][1]
        np.testing.assert_allclose(row["matrix"], [
            [0, -1, 0, 5], [1, 0, 0, i * 10], [0, 0, 1, z]
        ], atol=1e-9)

    # Removing a representation item still leaves its B-rep entity in the file.
    data = source.read_bytes()
    solid = re.search(rb"(#\d+) = MANIFOLD_SOLID_BREP", data)[1]
    changed = data.replace(solid + b",", b"", 1)
    assert changed != data
    source.write_bytes(changed)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "directly assigned" in _split(source, empty)["problems"][0]
    assert not list(empty.iterdir())


@pytest.mark.parametrize("problem", [
    "mixed", "duplicate", "reversed", "shared", "context", "frame", "extra_frame", "chained", "transformed", "endpoint",
])
def test_ambiguous_indirect_ownership(multisolid, problem):
    source, out = multisolid
    data = _indirect(source.read_text(), count=1 if problem == "mixed" else 2)
    link = re.search(r"#9100 = SHAPE_REPRESENTATION_RELATIONSHIP\('','',(#\d+),#9000\);", data)
    if problem == "duplicate":
        data = data.replace(link[0], link[0] + "\n" + link[0].replace("#9100", "#9200"))
    elif problem == "reversed":
        data = data.replace(f"{link[1]},#9000", f"#9000,{link[1]}")
    elif problem == "shared":
        data = data.replace(",#9001);", ",#9000);")
    elif problem == "chained":
        data = data.replace(link[0], link[0] + "\n#9200 = SHAPE_REPRESENTATION_RELATIONSHIP('','',#9000,#9001);")
    elif problem == "transformed":
        transform = re.search(r"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION\(#\d+\)", data)[0]
        data = data.replace(link[0], f"#9100 = ( REPRESENTATION_RELATIONSHIP('','',{link[1]},#9000) "
                                     f"{transform} SHAPE_REPRESENTATION_RELATIONSHIP() );")
    elif problem == "endpoint":
        data = data.replace(f" REPRESENTATION_RELATIONSHIP('','',{link[1]},", " REPRESENTATION_RELATIONSHIP('','',#9000,")
    elif problem in ("frame", "extra_frame", "context"):
        root = re.search(r"SHAPE_REPRESENTATION\('',\(#\d+,(#\d+),#\d+,#\d+\),(#\d+)\);", data)
        target = re.search(r"#9000 = ADVANCED_BREP_SHAPE_REPRESENTATION\('',\((#\d+),#\d+,#\d+\),(#\d+)\);", data)
        index = 2 if problem == "context" else 1
        replacement = target[1] + "," + root[1] if problem == "extra_frame" else root[index]
        data = data.replace(target[0], target[0].replace(target[index], replacement))
    source.write_text(data)
    with pytest.raises(ValueError, match="Ambiguous STEP solid ownership"):
        step_check._split(source, out)
    assert not list(out.iterdir())


def test_nested_repeated_group_and_distinct_identical_definitions(assembly):
    source, out = assembly
    result = _split(source, out)
    assert result["warnings"] == []
    assert result["parts"] == [
        {"id": pid, "name": "../duplicate", "file": pid + ".step", "quantity": 2}
        for pid in ("P001", "P002")
    ]
    assert sorted(p.name for p in out.iterdir()) == ["P001.step", "P002.step"]
    for part in result["parts"]:
        reader = STEPControl_Reader()
        assert reader.ReadFile(str(out / part["file"])) == IFSelect_RetDone
        assert reader.TransferRoots() == 1
        assert step_check._bounds(reader.OneShape()) == pytest.approx((0, 0, 0, 1, 2, 3))
    rows = result["placements"]
    assert [row["part"] for row in rows] == ["P001", "P002"] * 2
    assert len({tuple(row["path"]) for row in rows}) == 4
    for i, row in enumerate(rows):
        assert len(row["path"]) == 3
        np.testing.assert_allclose(row["matrix"], [
            [0, -1, 0, 5], [1, 0, 0, (2, 8)[i % 2]], [0, 0, 1, 10 * (i // 2)]
        ], atol=1e-9)
    assert "empty" in _split(source, out)["problems"][0]
    empty = source.parent / "empty"
    empty.mkdir()
    assert _split(out / "P001.step", empty)["problems"]


@pytest.mark.parametrize(("token", "kind"), [
    (b"UNSUPPORTED_RECORD", "UNSUPPORTED_RECORD"),
    (b"PRIVATE" * 12, "UndefinedEntity"),
])
def test_split_unknown_entity(assembly, token, kind):
    source, out = assembly
    record = b"#9001=" + token + b"('private data');"
    source.write_bytes(source.read_bytes().replace(b"DATA;", b"DATA;\n" + record))
    assert _split(source, out)["problems"] == [
        f"Unresolved or unsupported STEP entities. {kind} (model index 1): unknown entity type."
    ]
    assert not list(out.iterdir())


def test_split_explicit_si_dimensions(assembly):
    source, out = assembly
    baseline = source.parent / "baseline"
    baseline.mkdir()
    expected = _split(source, baseline)
    data = source.read_bytes().replace(b"NAMED_UNIT(*)", b"NAMED_UNIT(#9001)", 1)
    data = data.replace(b"NAMED_UNIT(*)", b"NAMED_UNIT(#9002)", 2)
    source.write_bytes(data.replace(b"DATA;", b"DATA;\n#9001=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
                                    b"#9002=DIMENSIONAL_EXPONENTS(0.,0.,0.,0.,0.,0.,0.);"))
    expected["warnings"] = ["Explicit STEP SI dimensions were verified against the standard units."]
    assert _split(source, out) == expected
    assert "Unresolved" in _run("--envelope", source, source.parent / "envelope.step")["problems"][0]

    # A separate bad record must still block the entire delivery.
    source.write_bytes(source.read_bytes().replace(b"ITEM_DEFINED_TRANSFORMATION('','',",
                                                  b"ITEM_DEFINED_TRANSFORMATION(42,$,", 1))
    empty = source.parent / "empty"
    empty.mkdir()
    message = _split(source, empty)["problems"][0]
    assert "Unresolved" in message and "ItemDefinedTransformation" in message
    assert not list(empty.iterdir())


@pytest.mark.parametrize(("dimensions", "unit"), [
    (b"0.,0.,0.,0.,0.,0.,0.", b".METRE."),
    (b"1.,0.,0.,0.,0.,0.,1.", b".METRE."),
    (b"1.,0.,0.,0.,0.,0.,0.", b".RADIAN."),
    (b"1.,0.,0.,0.,0.,0.,0.", b".UNKNOWN."),
    (None, b".METRE."),
])
def test_split_invalid_si_dimensions(assembly, dimensions, unit):
    source, out = assembly
    data = source.read_bytes().replace(b"NAMED_UNIT(*)", b"NAMED_UNIT(#9001)", 1)
    if dimensions:
        data = data.replace(b"DATA;", b"DATA;\n#9001=DIMENSIONAL_EXPONENTS(" + dimensions + b");")
    source.write_bytes(data.replace(b".METRE.", unit, 1))
    assert _split(source, out)["problems"]
    assert not list(out.iterdir())


def test_split_omitted_relationship_names(assembly):
    source, out = assembly
    baseline = source.parent / "baseline"
    baseline.mkdir()
    expected = _split(source, baseline)
    data = source.read_bytes()
    for record in (b"ITEM_DEFINED_TRANSFORMATION", b"REPRESENTATION_RELATIONSHIP"):
        data = data.replace(record + b"('','',", record + b"($,$,")
    data = data.replace(b"PRODUCT_DEFINITION_SHAPE('Placement','Placement of an item',",
                        b"PRODUCT_DEFINITION_SHAPE($,$,")
    source.write_bytes(data)
    expected["warnings"] = ["Omitted STEP relationship names were treated as empty strings."]
    assert _split(source, out) == expected


def test_split_insufficient_embedded_solids(assembly):
    source, out = assembly
    data = source.read_bytes()
    solid = re.search(rb"(#\d+) = MANIFOLD_SOLID_BREP[^;]*;", data)
    source.write_bytes(data.replace(solid[0], b"").replace(b"," + solid[1] + b")", b")"))
    assert _split(source, out)["problems"] == [
        "Insufficient embedded STEP solids: found 1 for 2 leaf part definitions. "
        "Re-export the assembly with complete solid geometry for every part."
    ]
    assert not list(out.iterdir())


@pytest.mark.parametrize(("pattern", "replacement", "message"), [
    (rb"ITEM_DEFINED_TRANSFORMATION\('','',#\d+", b"ITEM_DEFINED_TRANSFORMATION($,$,#99999", "Invalid STEP assembly"),
    (rb"ITEM_DEFINED_TRANSFORMATION\('','',", b"ITEM_DEFINED_TRANSFORMATION(42,$,", "Unresolved"),
    (rb"DATA;", b"DATA;\n#99999=DOCUMENT_FILE('1','external.step','',#1,$);", "External"),
    (rb"#\d+\s*=\s*CONTEXT_DEPENDENT_SHAPE_REPRESENTATION[^;]*;", b"", "placement"),
    (rb"DIRECTION\('[^']*',\([^;]*?\)\)", b"DIRECTION('',(0.,0.,0.))", "Degenerate"),
])
def test_invalid_assembly(assembly, pattern, replacement, message):
    source, out = assembly
    data = source.read_bytes()
    changed = re.sub(pattern, replacement, data, count=1)
    assert changed != data
    source.write_bytes(changed)
    assert message in _split(source, out)["problems"][0]
    assert message in _run("--envelope", source, out / "envelope.step")["problems"][0]
    assert not list(out.iterdir())


def _revision(path, instances, notch=1, rotated=(), wrappers=None):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt, gp_Vec

    doc, tool = step_check._document()
    root = tool.NewShape()
    TDataStd_Name.Set_s(root, TCollection_ExtendedString("unit"))
    labels = {}
    for name, occurrence, x in instances:
        if name not in labels:
            shape = BRepPrimAPI_MakeBox(10, 4, 2).Shape()
            if name == "plate":
                cutter = BRepPrimAPI_MakeBox(gp_Pnt(notch, 1, -1), 1, 1, 4).Shape()
                shape = BRepAlgoAPI_Cut(shape, cutter).Shape()
            labels[name] = tool.AddShape(shape, False)
            if wrappers and name in wrappers:
                wrapper = tool.NewShape()
                TDataStd_Name.Set_s(labels[name], TCollection_ExtendedString("SOLID"))
                tool.AddComponent(wrapper, labels[name], TopLoc_Location())
                TDataStd_Name.Set_s(wrapper, TCollection_ExtendedString(wrappers[name]))
                labels[name] = wrapper
            else:
                TDataStd_Name.Set_s(labels[name], TCollection_ExtendedString(name))
        tr = gp_Trsf()
        tr.SetTranslation(gp_Vec(x, 0, 0))
        if name in rotated:
            tr.SetValues(0, -1, 0, 0, 1, 0, 0, x, 0, 0, 1, 0)
        child = tool.AddComponent(root, labels[name], TopLoc_Location(tr))
        TDataStd_Name.Set_s(child, TCollection_ExtendedString(occurrence))
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    assert writer.Transfer(doc, STEPControl_AsIs)
    assert writer.Write(str(path)) == IFSelect_RetDone
    return path


@pytest.mark.parametrize("base_name", ["foot", "cover"])
def test_changes_single_solid_wrappers(tmp_path, base_name):
    wrappers = {"plate": "cover", "base": base_name}
    instances = [("plate", "a", 15), ("plate", "b", 30), ("base", "c", 45)]
    old = _revision(tmp_path / "old.step", instances, wrappers=wrappers)
    new = _revision(tmp_path / "new.step", instances[::-1], notch=6, wrappers=wrappers)
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", old, new, out)
    if base_name == "cover":
        assert [c["kind"] for c in result["changes"]] == ["unpaired"] * 4
        assert not list(out.iterdir())
    else:
        change, = result["changes"]
        assert (change["name"], change["kind"]) == ("cover", "modified")
        assert [p["matrix"][0][3] for p in result["placements"]] == [30, 15]
        assert list(out.iterdir()) == [out / "P002.step"]


def test_changes_shared_equal_volume_and_bounds(tmp_path):
    old = _revision(tmp_path / "old.step", [
        ("plate", "a", 0), ("plate", "b", 20), ("base", "fixed", 40)])
    new = _revision(tmp_path / "new.step", [
        ("base", "fixed", 40), ("plate", "b", 21), ("plate", "a", 0)], notch=6)
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", old, new, out)
    assert result["parts"] == [
        {"id": "P002", "name": "plate", "file": "P002.step", "quantity": 2},
    ]
    assert list(out.iterdir()) == [out / "P002.step"]
    change, = result["changes"]
    assert (change["name"], change["kind"]) == ("plate", "modified")
    assert result["placements"] == change["after"]
    for side, pid, xs in (("before", "P001", [0, 20]), ("after", "P002", [21, 0])):
        rows = change[side]
        assert [row["part"] for row in rows] == [pid, pid]
        assert [row["matrix"][0][3] for row in rows] == xs


def test_changes_new_and_removed_list_only(tmp_path):
    old = _revision(tmp_path / "old.step", [("base", "a", 0), ("plate", "b", 20)])
    new = _revision(tmp_path / "new.step", [("base", "a", 0), ("cap", "b", 20)])
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", old, new, out)
    assert result["parts"] == result["placements"] == []
    assert not list(out.iterdir())
    assert [(r["name"], r["kind"], len(r["before"]), len(r["after"])) for r in result["changes"]] == [
        ("cap", "added", 0, 1), ("plate", "removed", 1, 0)]


@pytest.mark.parametrize("instances, kind", [
    ([("pin", "same", 20), ("pin", "same", 0)], None),
    ([("pin", "same", 0), ("pin", "same", 21)], "placement"),
    ([("pin", "other", 0), ("pin", "same", 20)], None),
    ([("pin", "same", 0)], "quantity"),
])
def test_changes_occurrences_only(tmp_path, instances, kind):
    original = [("pin", "same", 0), ("pin", "same", 20)]
    base = ("base", "fixed", 40)
    old = _revision(tmp_path / "old.step", [*original, base])
    new = _revision(tmp_path / "new.step", [base, *instances])
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", old, new, out)
    assert result["parts"] == result["placements"] == result["warnings"] == []
    assert not list(out.iterdir())
    if kind is None:
        assert result["changes"] == []
    else:
        change, = result["changes"]
        assert (change["name"], change["kind"]) == ("pin", kind)
        for side, expected in (("before", original), ("after", instances)):
            assert [(r["path"][-1].partition(": ")[2], r["matrix"][0][3])
                    for r in change[side]] == [(name, x) for _, name, x in expected]


@pytest.mark.parametrize("rotated, expected", [
    (["base", "pin"], []),
    (["base"], [("base", "placement")]),
])
def test_changes_rotation(tmp_path, rotated, expected):
    instances = [("base", "a", 0), ("pin", "b", 20)]
    old = _revision(tmp_path / "old.step", instances)
    new = _revision(tmp_path / "new.step", instances[::-1], rotated=rotated)
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", old, new, out)
    assert [(r["name"], r["kind"]) for r in result["changes"]] == expected
    assert any("frame" in w for w in result["warnings"]) == (not expected)
    assert not list(out.iterdir())


def test_changes_unpaired_duplicate_names(assembly):
    source, out = assembly
    result = _run("--changes", source, source, out)
    assert result["warnings"]
    assert [(r["kind"], len(r["before"]), len(r["after"])) for r in result["changes"]] == [
        ("unpaired", 2, 0), ("unpaired", 2, 0), ("unpaired", 0, 2), ("unpaired", 0, 2)]
    assert not list(out.iterdir())


@pytest.mark.parametrize("names", [["rod"], ["rod", "axle"]])
def test_changes_possible_rename(tmp_path, names):
    base = ("base", "fixed", 0)
    old = _revision(tmp_path / "old.step", [base, ("bar", "a", 20)])
    new = _revision(tmp_path / "new.step", [base, *((n, "a", 20 * i) for i, n in enumerate(names, 1))])
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", old, new, out)
    assert not list(out.iterdir())
    assert result["warnings"]
    assert {r["kind"] for r in result["changes"]} == {"unpaired"}
    if len(names) == 1:
        change, = result["changes"]
        assert change["name"] == "rod" and change["before"] and change["after"]
        assert any("bar" in w and "rod" in w for w in result["warnings"])
    else:
        assert [(r["name"], len(r["before"]), len(r["after"])) for r in result["changes"]] == [
            ("axle", 0, 1), ("bar", 1, 0), ("rod", 0, 1)]


def test_changes_product_id_fallback(tmp_path):
    source = _revision(tmp_path / "source.step", [("pin", "a", 0), ("base", "b", 20)])
    blank = tmp_path / "blank.step"
    blank.write_bytes(source.read_bytes().replace(b"PRODUCT('pin','pin'", b"PRODUCT('pin',''"))
    out = tmp_path / "out"
    out.mkdir()
    result = _run("--changes", source, blank, out)
    assert result["changes"] == []
    assert any("product IDs" in w for w in result["warnings"])
    blank.write_bytes(blank.read_bytes().replace(b"PRODUCT('pin',''", b"PRODUCT('',''"))
    assert "nonempty" in _run("--changes", source, blank, out)["problems"][0]
    assert not list(out.iterdir())


def _members(*members):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    builder, shape = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(shape)
    for member in members:
        builder.Add(shape, member)
    return shape


def _compound(path, *members):
    from OCP.STEPControl import STEPControl_Writer

    writer = STEPControl_Writer()
    assert writer.Transfer(_members(*members), STEPControl_AsIs) == IFSelect_RetDone
    assert writer.Write(str(path)) == IFSelect_RetDone
    return path


def test_envelope_preserves_open_bore_and_its_insert(tmp_path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt

    block = BRepPrimAPI_MakeBox(20, 10, 10).Shape()
    bore = BRepPrimAPI_MakeBox(gp_Pnt(2, 2, -1), 4, 4, 12).Shape()
    exterior = BRepAlgoAPI_Cut(block, bore).Shape()
    void = BRepPrimAPI_MakeBox(gp_Pnt(10, 2, 2), 5, 5, 5).Shape()
    housing = BRepAlgoAPI_Cut(exterior, void).Shape()
    hidden = BRepPrimAPI_MakeBox(gp_Pnt(11, 3, 3), 1, 1, 1).Shape()
    insert = BRepPrimAPI_MakeBox(gp_Pnt(3, 3, 3), 1, 1, 1).Shape()
    source = _compound(tmp_path / "source.step", housing, hidden, insert)
    out = tmp_path / "out.step"
    result = _run("--envelope", source, out)
    assert result == {"input_solids": 3, "output_solids": 2, "filled_shells": 1,
                      "bounds_mm": [0, 0, 0, 20, 10, 10], "warnings": [], "retained": result["retained"]}
    assert "Exterior faces: 16 planar, 0 cylindrical." in result["retained"]
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(out)) == IFSelect_RetDone and reader.TransferRoots() == 1
    actual = sorted(step_check._parts(reader.OneShape(), step_check.TopAbs_SOLID), key=step_check._bounds)
    assert step_check._properties(actual[0])[1] == pytest.approx(1840)
    assert step_check._bounds(actual[1]) == pytest.approx((3, 3, 3, 4, 4, 4))


@pytest.mark.parametrize("gap", [0, 0.1, 1e-7, -0.5])
def test_envelope_only_sealed_lid(tmp_path, gap):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt

    block = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    pocket = BRepPrimAPI_MakeBox(gp_Pnt(2, 2, 2), 6, 6, 9).Shape()
    lid = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 10 + gap), 10, 10, 1).Shape()
    source = _compound(tmp_path / "lid.step", BRepAlgoAPI_Cut(block, pocket).Shape(), lid)
    out = tmp_path / "out.step"
    result = _run("--envelope", source, out)
    if gap > 0:
        assert result["problems"] and not out.exists()
    else:
        assert result["filled_shells"] == result["output_solids"] == 1
        assert result["bounds_mm"] == [0, 0, 0, 10, 10, 11 + gap]
        assert any("overlap" in message for message in result["warnings"]) == (gap < 0)


def test_envelope_overlap_alone_is_not_simplification(tmp_path):
    from OCP.gp import gp_Pnt

    block = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    lid = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 9), 10, 10, 2).Shape()
    source = _compound(tmp_path / "source.step", block, lid)
    out = tmp_path / "out.step"
    assert "No sealed" in _run("--envelope", source, out)["problems"][0]
    assert not out.exists()


def test_envelope_exterior_cylinder_counts(tmp_path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    block = BRepPrimAPI_MakeBox(20, 10, 10).Shape()
    for x, radius, z, height in [(3, 1, -1, 12), (7, 1, -1, 12), (11, 1.5, -1, 12), (16, 2, 1, 8)]:
        axis = gp_Ax2(gp_Pnt(x, 5, z), gp_Dir(0, 0, 1))
        block = BRepAlgoAPI_Cut(block, BRepPrimAPI_MakeCylinder(axis, radius, height).Shape()).Shape()
    source = _compound(tmp_path / "source.step", block)
    result = _run("--envelope", source, tmp_path / "out.step")
    assert "Exterior faces: 6 planar, 3 cylindrical." in result["retained"]
    assert "Cylinder diameter (mm) x faces: 2 x 2, 3 x 1" in result["retained"]


def test_envelope_rotated_assembly(tmp_path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt

    doc, tool = step_check._document()
    root = tool.NewShape()
    block = BRepPrimAPI_MakeBox(10, 5, 6).Shape()
    void = BRepPrimAPI_MakeBox(gp_Pnt(1, 1, 1), 5, 3, 4).Shape()
    housing = tool.AddShape(BRepAlgoAPI_Cut(block, void).Shape(), False)
    tr = gp_Trsf()
    tr.SetValues(0, -1, 0, 20, 1, 0, 0, 30, 0, 0, 1, 40)
    tool.AddComponent(root, housing, TopLoc_Location(tr))
    tool.UpdateAssemblies()
    source = tmp_path / "source.step"
    writer = STEPCAFControl_Writer()
    assert writer.Transfer(doc, STEPControl_AsIs)
    assert writer.Write(str(source)) == IFSelect_RetDone
    result = _run("--envelope", source, tmp_path / "out.step")
    assert result["bounds_mm"] == pytest.approx((15, 30, 40, 20, 40, 46))
    assert result["input_solids"] == result["output_solids"] == result["filled_shells"] == 1
