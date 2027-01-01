"""The thinnest wall is measured on the STEP, so an unnamed or imported part is checked too."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("build123d")

from aieng.converters.critique_engine import critique_geometry
from app.wall_thickness import thinnest_walls


def _walls(shape, tmp_path: Path) -> list[dict]:
    from build123d import export_step

    path = tmp_path / "part.step"
    export_step(shape, path)
    return thinnest_walls(path.read_bytes())


def test_known_walls_are_measured(tmp_path: Path) -> None:
    from build123d import Box, Cylinder, Pos

    for shape, wall in (
        (Box(100, 50, 8), 8),
        (Box(80, 60, 40) - Pos(0, 0, 3) * Box(76, 56, 40), 2),  # an open box with a 3 mm floor
        (Cylinder(20, 50) - Cylinder(18.5, 50), 1.5),
        (Box(60, 40, 10) - Pos(26.3, 0, 0) * Cylinder(3, 10), 0.7),  # a hole close to the edge
        (Box(100, 100, 20) - Pos(10, 0, 8) * Box(5, 5, 4) - Pos(15.4, 0, 8) * Box(5, 5, 4), 0.4),  # two pockets
    ):
        assert [w["thinnest_mm"] for w in _walls(shape, tmp_path)] == [pytest.approx(wall, abs=0.02)]


def test_the_sharp_end_of_a_wedge_is_no_wall(tmp_path: Path) -> None:
    from build123d import Polyline, extrude, make_face

    wedge = extrude(make_face(Polyline((0, 0), (50, 0), (0, 12), close=True)), 20)
    assert _walls(wedge, tmp_path)[0]["thinnest_mm"] == pytest.approx(20, abs=0.02)


def test_a_thin_wall_is_a_finding_whatever_the_part_is_called() -> None:
    topology = {"entities": [{"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 80, 60, 40]}]}

    def judge(thinnest: float, process: str) -> dict:
        return critique_geometry(topology, {}, process=process, walls=[
            {"body": "body_001", "name": "case", "thinnest_mm": thinnest, "at_mm": [1, 2, 3]}])

    assert judge(1.2, "fdm")["verdict"] == "passes"
    thin = judge(1.0, "fdm")
    assert thin["verdict"] == "passes_with_warnings" and "1.00mm" in thin["findings"][0]["observation"]
    assert judge(0.5, "fdm")["verdict"] == "fails_audit"
    assert "No wall thickness was measured" in critique_geometry(topology, {}, process="fdm")["walls"]
