"""Reopen and edit real documents when the local FreeCAD runtime is enabled."""
import hashlib
import os
from pathlib import Path

import pytest

b3d = pytest.importorskip("build123d")

from app import cad_convert  # noqa: E402
from app.analysis_convert import convert_file  # noqa: E402
from test_cad_convert import _box  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("FREECAD_CMD"), reason="Set FREECAD_CMD to FreeCADCmd")


def test_reopened_freecad_stock_tracks_a_workbench_dimension_edit(tmp_path):
    from app.cad_generation import _execute_build123d_code

    def plate(height):
        code = ("from build123d import *\n"
                f"result = Pos(-5, 2, {height}/2) * Box(40, 20, {height}) - Pos(1, 3, 6) * Cylinder(4, 16)")
        return _execute_build123d_code(code)[0]

    source = tmp_path / "plate.step"
    source.write_bytes(plate(10))
    said = convert_file({"source_path": str(source), "target": "freecad"})
    assert said["status"] == "completed" and said["target"] == "freecad", said
    assert said["files"] == ["plate.FCStd", "README.md"]
    folder = Path(said["path"])
    cad_convert._freecad(Path(os.environ["FREECAD_CMD"]), folder, """
import FreeCAD as App
from pathlib import Path
doc = App.openDocument(str(Path.cwd() / "plate.FCStd"))
doc.Stock.Height = 12
doc.recompute()
doc.Cut.Shape.exportBrep(str(Path.cwd() / "edited.brep"))
""")
    edited = b3d.import_brep(folder / "edited.brep")
    expected = tmp_path / "expected.step"
    expected.write_bytes(plate(12))
    rebuilt = b3d.import_step(expected)
    assert edited.volume == pytest.approx(rebuilt.volume)
    assert not (edited - rebuilt).solids() and not (rebuilt - edited).solids()


def test_freecad_does_not_replace_a_blind_hole_with_a_through_cut(tmp_path):
    source = tmp_path / "blind.step"
    b3d.export_step(_box(0, 40, 20, 10) - b3d.Pos(20, 10, 9) * b3d.Cylinder(4, 4), source)
    said = convert_file({"source_path": str(source), "target": "freecad"})
    assert said["target"] == "step" and "STEP only" in said["warnings"][0]
    assert said["files"] == ["blind.step", "README.md"]
    assert (Path(said["path"]) / "blind.step").read_bytes() == source.read_bytes()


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


def test_freecad_notch_is_not_a_bore(tmp_path):
    source = tmp_path / "notch.step"
    b3d.export_step(_box(0, 20, 20, 6) - b3d.Pos(0, 10, 3) * b3d.Cylinder(4, 8), source)
    data, record = cad_convert.to_freecad(source)
    assert record["target"] == "step" and data == source.read_bytes()
    assert not any("Reopened" in c["check"] for c in record["checks"])


@pytest.mark.parametrize("dimension, rotation, centres, edited_size", [
    ("Length", (0, 90, 0), {"Y": 12, "Z": 16}, (48, 30, 20)),
    ("Width", (-90, 0, 0), {"X": 10, "Z": 16}, (40, 38, 20)),
])
def test_freecad_side_bore_tracks_stock_edit(tmp_path, dimension, rotation, centres, edited_size):
    cutter = b3d.Pos(10, 12, 16) * b3d.Cylinder(3, 100, rotation=rotation)

    def drilled(size):
        return b3d.Pos(-5, 2, 9) * b3d.Box(*size, align=b3d.Align.MIN) - cutter

    source = tmp_path / "side.step"
    b3d.export_step(drilled((40, 30, 20)), source)
    data, record = cad_convert.to_freecad(source)
    assert record["target"] == "freecad", record
    assert {c["check"]: c["value"] for c in record["checks"]
            if c["check"].startswith("Reopened bore 1 centre")} == pytest.approx({
        f"Reopened bore 1 centre {axis} (mm)": value for axis, value in centres.items()
    })

    depth = edited_size[0 if dimension == "Length" else 1]
    (tmp_path / "side.FCStd").write_bytes(data)
    cad_convert._freecad(Path(os.environ["FREECAD_CMD"]), tmp_path, f"""
import FreeCAD as App
from pathlib import Path
doc = App.openDocument(str(Path.cwd() / "side.FCStd"))
doc.Stock.{dimension} = {depth}
doc.recompute()
doc.Cut.Shape.exportBrep(str(Path.cwd() / "edited.brep"))
(Path.cwd() / "depth.txt").write_text(str(doc.Cut.Tool.Height.Value))
""")
    assert float((tmp_path / "depth.txt").read_text()) == pytest.approx(depth)
    edited = b3d.import_brep(tmp_path / "edited.brep")
    expected = drilled(edited_size)
    assert edited.is_valid and len(edited.solids()) == 1
    assert not (edited - expected).solids() and not (expected - edited).solids()


def test_freecad_mixed_bore_directions_keep_step(tmp_path):
    source = tmp_path / "mixed.step"
    stock = b3d.Box(40, 30, 20)
    x_cut = b3d.Pos(0, 4, -5) * b3d.Cylinder(2, 50, rotation=(0, 90, 0))
    y_cut = b3d.Pos(6, 0, 5) * b3d.Cylinder(2, 50, rotation=(-90, 0, 0))
    b3d.export_step(stock - x_cut - y_cut, source)
    data, record = cad_convert.to_freecad(source)
    assert record["target"] == "step" and data == source.read_bytes()
    assert not any("Reopened" in c["check"] for c in record["checks"])
