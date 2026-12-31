"""cad.diagnose fits_onto: a part made for another part touches it, clears it and meets its holes."""
from __future__ import annotations

import pytest

pytest.importorskip("build123d")

from app import runtime
from app.fit_check import check_fit
from test_beside_original import desk  # noqa: F401 - the fixture points the backend at a scratch folder

PLATE = """from build123d import *
plate = Box(80, 60, 10, align=(Align.CENTER, Align.CENTER, Align.MAX))
for x in (-25, 25):
    plate -= Pos(x, 0, -5) * Cylinder(3, 10)
plate.label = "plate"
"""
BRACKET = """foot = Pos(0, 0, {lift}) * Box(70, 30, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
for x in (-25, {right}):
    foot -= Pos(x, 0, {lift} + 2) * Cylinder(3.3, 4)
foot -= Pos(0, 10, {lift} + 2) * Cylinder(2, 4)
foot.label = "foot"
"""


def _project(name: str, code: str) -> str:
    pid = runtime.invoke_tool("aieng.create_project", {"name": name})["id"]
    built = runtime.invoke_tool("cad.execute_build123d", {"project_id": pid, "code": code, "thumbnail": False})
    assert built["status"] == "ok", built
    return pid


def _fit(pid: str, onto: str) -> tuple[dict, list[str]]:
    seen = runtime.invoke_tool("cad.diagnose", {"project_id": pid, "fits_onto": onto})
    assert seen["status"] == "ok", seen
    issues = [action["issue"] for action in seen["repair_actions"] if action["source"] == "fit_check"]
    assert all(issue in seen["blocking_issues"] for issue in issues)
    return seen["snapshot"]["fit"], issues


def test_a_bracket_in_its_own_project_is_checked_against_the_part_it_mounts_on(desk) -> None:  # noqa: F811
    plate = _project("plate", PLATE + "result = plate")

    def bracket(lift: float = 0, right: float = 25) -> tuple[dict, list[str]]:
        code = "from build123d import *\n" + BRACKET.format(lift=lift, right=right) + "result = foot"
        return _fit(_project("bracket", code), plate)

    fit, issues = bracket()
    assert fit["verdict"] == "touches" and issues == []
    # The whole foot rests on the plate, less the foot's three holes.
    assert fit["flat_contact_mm2"] == pytest.approx(70 * 30 - 3.14159 * (2 * 3.3**2 + 2**2), abs=0.5)
    assert [row["meets"]["diameter_mm"] for row in fit["aligned_holes"]] == [6, 6]
    assert [row["diameter_mm"] for row in fit["holes_meeting_nothing"]] == [4]

    # The motor bracket hung 4.5 mm above its seat and was handed over as sitting on it.
    fit, issues = bracket(lift=4.5)
    assert fit["verdict"] == "does_not_touch" and fit["nearest"]["gap_mm"] == 4.5
    assert len(issues) == 1 and "plate, 4.5 mm away along [0.0, 0.0, -1.0]" in issues[0]

    fit, issues = bracket(lift=-1)
    assert fit["verdict"] == "collides" and "foot cuts" in issues[0]

    fit, issues = bracket(right=26)
    assert fit["verdict"] == "touches" and len(fit["aligned_holes"]) == 1
    assert issues == ["hole 6.6 mm at [26.0, 0.0, 2.0] is 1.0 mm off the hole of plate"]


def test_parts_of_one_project_are_checked_by_name(desk) -> None:  # noqa: F811
    pid = _project("both", PLATE + BRACKET.format(lift=0, right=25) + "result = Compound(children=[plate, foot])")

    fit, issues = _fit(pid, "plate")
    assert fit["verdict"] == "touches" and len(fit["aligned_holes"]) == 2 and issues == []

    refused = runtime.invoke_tool("cad.diagnose", {"project_id": pid, "fits_onto": "lid"})
    assert refused["code"] == "fits_onto_not_found" and "foot, plate" in refused["message"]


def test_an_unreadable_file_is_unknown_and_never_a_fit() -> None:
    fit = check_fit(b"not a step file", b"nor this")
    assert fit["verdict"] == "unknown" and fit["reason"]


def test_a_part_built_in_the_imported_parts_project_is_checked_against_the_import(desk) -> None:  # noqa: F811
    import build123d as b3d

    folder, _, _ = desk
    b3d.export_step(b3d.Box(80, 60, 10, align=(b3d.Align.CENTER, b3d.Align.CENTER, b3d.Align.MAX)), str(folder / "motor.step"))
    pid = runtime.invoke_tool("aieng.create_project", {"name": "motor"})["id"]
    imported = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(folder / "motor.step")})
    assert f'cad.diagnose {{fits_onto: "{pid}"}}' in imported["mounting_on_this"]
    alone = runtime.invoke_tool("cad.diagnose", {"project_id": pid, "fits_onto": pid})
    assert alone["snapshot"]["fit"]["verdict"] == "unknown" and alone["verdict"] == "needs_repair"

    built = runtime.invoke_tool("cad.execute_build123d", {
        "project_id": pid, "mode": "replace", "thumbnail": False,
        "code": "from build123d import *\n" + BRACKET.format(lift=2, right=25) + "result = foot"})
    assert built["status"] == "ok", built
    fit, issues = _fit(pid, pid)
    assert fit["nearest"]["gap_mm"] == 2 and "2.0 mm away" in issues[0]
