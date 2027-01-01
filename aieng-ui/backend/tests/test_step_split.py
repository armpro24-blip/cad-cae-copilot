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
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TopLoc import TopLoc_Location

from app import step_check


def _split(source, out):
    run = subprocess.run([sys.executable, step_check.__file__, "--split", source, out],
                         capture_output=True, timeout=30, check=True)
    return json.loads(run.stdout.splitlines()[-1])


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


@pytest.mark.parametrize(("pattern", "replacement", "message"), [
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
    assert not list(out.iterdir())
