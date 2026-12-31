"""Reopen and edit real documents when the local FreeCAD runtime is enabled."""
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
