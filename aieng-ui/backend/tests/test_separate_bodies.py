"""Loads pass only between parts that share a face; every other body needs to be held."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("build123d")
pytest.importorskip("gmsh")

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _deck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, height: float, fix, between=None) -> tuple[dict, str]:
    """A block above a plate whose top is at 10 mm; the solver input and its deck.

    ``between`` makes further parts to put between them.
    """
    from build123d import Align, Box, Compound, Pos, export_step

    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings

    monkeypatch.chdir(tmp_path)
    create_app(Settings(platform_root=tmp_path / "platform", workspace_root=tmp_path / "workspace",
                        data_root=tmp_path / "data", aieng_root=_WORKSPACE_ROOT / "aieng",
                        sample_step=tmp_path / "sample.step"))
    align = (Align.CENTER, Align.CENTER, Align.MIN)
    plate, block = Box(60, 40, 10, align=align), Pos(0, 0, height) * Box(20, 20, 20, align=align)
    plate.label, block.label = "plate", "block"
    export_step(Compound(children=[plate, block, *(between() if between else [])]), str(tmp_path / "pair.step"))
    project = {"project_id": runtime.invoke_tool("aieng.create_project", {"name": "pair"})["id"]}
    runtime.invoke_tool("aieng.convert", {**project, "sourcePath": str(tmp_path / "pair.step")})
    setup = runtime.invoke_tool("cae.setup_static", {
        **project, "material": "Al6061-T6", "fix": fix,
        "load": {"at": "block top", "force_n": 1000, "direction": "-Z"}})
    assert setup["status"] == "ok", setup
    mesh = runtime.invoke_tool("cae.generate_mesh", {**project, "mesh_size_mm": 10})
    assert mesh["status"] in ("ok", "completed"), mesh
    out = runtime.invoke_tool("cae.generate_solver_input", {**project, "run_id": "run_001"})
    package = next((tmp_path / "data" / "projects" / project["project_id"]).rglob("*.aieng"))
    member = "simulation/runs/run_001/solver_input.inp"
    with zipfile.ZipFile(package) as zf:
        return out, zf.read(member).decode() if member in zf.namelist() else ""


def test_a_part_across_a_gap_is_refused_by_name(tmp_path, monkeypatch) -> None:
    """A 0.01 mm gap solved to 2e12 mm, reported as a completed run."""
    out, deck = _deck(tmp_path, monkeypatch, 10.01, "plate bottom")
    assert not deck and out["status"] == "error", out
    message = json.dumps(out)
    assert "(block: it is not held at all)" in message and "do not touch" in message


@pytest.mark.parametrize(("height", "fix"), [
    (10, "plate bottom"),
    (10.01, ["plate bottom", "block bottom"]),
])
def test_touching_or_separately_held_parts_are_solved(tmp_path, monkeypatch, height, fix) -> None:
    out, deck = _deck(tmp_path, monkeypatch, height, fix)
    assert "*STATIC" in deck, out


def test_a_separate_body_must_be_held_in_every_direction(tmp_path, monkeypatch) -> None:
    out, deck = _deck(tmp_path, monkeypatch, 12, ["plate bottom", {"at": "block bottom", "type": "sliding"}])
    assert not deck
    assert "block: it can still slide along any direction perpendicular to [0, 0, 1]" in json.dumps(out)


def _rods(*places: float):
    """Rods of 10 mm diameter lying on the plate."""
    def build() -> list:
        from build123d import Cylinder, Pos, Rot

        rods = [Pos(x, 0, 15) * Rot(90, 0, 0) * Cylinder(5, 20) for x in places]
        for index, rod in enumerate(rods, 1):
            rod.label = f"rod_{index}"
        return rods

    return build


@pytest.mark.parametrize(("places", "motion"), [
    ((0,), "rod_1: it can still turn about [0, 1, 0]"),
    ((-6, 6), "rod_2: it can still turn about [0, 1, 0]"),  # The block rolls sideways on both.
])
def test_parts_that_touch_along_a_line_are_refused(tmp_path, monkeypatch, places, motion) -> None:
    """A rod between two parts solved to 2.6e10 mm, reported as a completed run."""
    out, deck = _deck(tmp_path, monkeypatch, 20, "plate bottom", _rods(*places))
    message = json.dumps(out)
    assert not deck and out["status"] == "error", out
    assert motion in message and "block: it can still move with its neighbours" in message
    assert "only along a line" in message


def test_a_rod_held_along_two_lines_is_solved(tmp_path, monkeypatch) -> None:
    out, deck = _deck(tmp_path, monkeypatch, 20, ["plate bottom", "block bottom"], _rods(0))
    assert "*STATIC" in deck, out
