"""The recorded process decides what an edit is judged against (#1229)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="edits rebuild real geometry")

MILL = {"process": "cnc", "tool_diameter_mm": 10, "directions": [[0, 0, 1], [0, 0, -1]]}

POCKET = """from build123d import *
CORNER = 5.5
body = Box(100, 60, 20) - Pos(0, 0, 5) * extrude(RectangleRounded(60, 30, CORNER), 10)
body = body - Pos(42, 0, 0) * Cylinder(3, 40)
body.label = "base_plate"
result = Compound(children=[body])
"""
BRACKET = """from build123d import *
GAP = 24.0
base = Box(80, 40, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))
for side in (-1, 1):
    base = base + Pos(side * (GAP / 2 + 5), 0, 10) * Box(10, 40, 30, align=(Align.CENTER, Align.CENTER, Align.MIN))
base.label = "base_plate"
result = Compound(children=[base])
"""
SOLID = """from build123d import *
body = Box(60, 40, 40)
body.label = "base_plate"
result = Compound(children=[body])
"""
HOLLOW = SOLID.replace("Box(60, 40, 40)", "Box(60, 40, 40) - Box(40, 20, 20)")
ADD_HOLE = """body = previous_result.solids()[0] - {hole}
body.label = "base_plate"
result = Compound(children=[body])
"""


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings
    from app.main import default_project, save_project

    monkeypatch.chdir(tmp_path)
    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "sample.step",
    )
    create_app(settings)
    pid = save_project(settings, default_project("shop"))["id"]

    def call(tool: str, **inp):
        return runtime.invoke_tool(tool, {"project_id": pid, "thumbnail": False, **inp})

    return call


def _resize(shop, name: str, value: float, **extra):
    listed = shop("cad.list_editable_parameters")
    row = next(p for p in listed["parameters"] if p["cad_parameter_name"] == name)
    out = shop("cad.edit_parameter", featureId=row["featureId"], parameterName=row["parameterName"],
               newValue=value, confirmScopeRisk=True, **extra)
    assert out["status"] == "ok", out
    return out["critique_diff"]


def _rules(diff) -> list[str]:
    return [f["rule"] for f in diff["introduced"]]


@pytest.mark.parametrize("code, name, fits, too_narrow", [
    (POCKET, "CORNER", 7.0, 3.0), (BRACKET, "GAP", 16.0, 7.0)], ids=["pocket", "bracket"])
def test_the_users_cutter_is_checked_on_every_later_edit(shop, code, name, fits, too_narrow) -> None:
    assert shop("cad.execute_build123d", code=code, made_by=MILL)["status"] == "ok"

    wide = _resize(shop, name, fits)
    assert (wide["process"], wide["cutter_access"]["status"]) == ("cnc", "clear")
    assert "cutter_access" not in _rules(wide)

    narrow = _resize(shop, name, too_narrow)
    assert narrow["verdict"] == "fail" and _rules(narrow)[0] == "cutter_access"

    # The next edit did not cause the problem, so it is not blamed for it.
    again = _resize(shop, name, too_narrow - 0.5)
    assert again["cutter_access"]["before_edit"] == "blocked"
    assert "cutter_access" not in _rules(again)


def test_a_drilled_hole_is_fine_but_a_side_hole_is_not(shop) -> None:
    shop("cad.execute_build123d", code=SOLID, made_by=MILL)
    drilled = shop("cad.execute_build123d", mode="append", code=ADD_HOLE.format(hole="Cylinder(3, 60)"))
    assert drilled["critique_diff"]["cutter_access"]["status"] == "clear"
    side = shop("cad.execute_build123d", mode="append",
                code=ADD_HOLE.format(hole="Pos(15, 0, 0) * Rot(90, 0, 0) * Cylinder(3, 60)"))
    assert _rules(side["critique_diff"])[0] == "cutter_access"


def test_a_sealed_cavity_is_fails_for_milling_and_is_a_note_for_filament_printing(shop) -> None:
    shop("cad.execute_build123d", code=SOLID, made_by=MILL)
    milled = shop("cad.execute_build123d", code=HOLLOW)["critique_diff"]
    assert {"closed_cavity", "cutter_access"} <= set(_rules(milled)) and milled["verdict"] == "fail"
    shop("cad.execute_build123d", code=SOLID, made_by={"process": "fdm"})
    printed = shop("cad.execute_build123d", code=HOLLOW)["critique_diff"]
    # Only a note that supports would stay inside.
    assert printed["process"] == "fdm" and [f["severity"] for f in printed["introduced"]] == ["low"]
    assert "ask_how_made" not in printed and "cutter_access" not in printed


def test_without_a_record_it_asks_only_when_the_answer_matters(shop) -> None:
    shop("cad.execute_build123d", code=SOLID)
    drilled = shop("cad.execute_build123d", mode="append", code=ADD_HOLE.format(hole="Cylinder(3, 60)"))
    assert "ask_how_made" not in drilled["critique_diff"]
    hollow = shop("cad.execute_build123d", mode="append", code=ADD_HOLE.format(hole="Pos(18, 0, 0) * Box(10, 20, 20)"))
    assert "3D printing" in hollow["critique_diff"]["ask_how_made"]


def test_the_critique_uses_the_record_and_a_call_can_override_it(shop) -> None:
    shop("cad.execute_build123d", code=SOLID, made_by={"process": "fdm"})
    assert shop("cad.critique")["process"].startswith("fdm")
    assert shop("cad.critique", process="cnc")["process"] == "cnc_aluminium"


@pytest.mark.parametrize("made_by", [
    {"process": "forging"}, {"process": "fdm", "tool_diameter_mm": 10, "directions": [[0, 0, 1]]},
    {"process": "cnc", "tool_diameter_mm": 10}, "cnc"])
def test_a_bad_record_changes_nothing(shop, made_by) -> None:
    shop("cad.execute_build123d", code=SOLID, made_by={"process": "fdm"})
    before = shop("cad.get_source")
    refused = shop("cad.execute_build123d", code=HOLLOW, made_by=made_by)
    assert refused["code"] == "invalid_made_by"
    assert json.dumps(shop("cad.get_source"), sort_keys=True) == json.dumps(before, sort_keys=True)
    assert shop("cad.critique")["process"].startswith("fdm")
