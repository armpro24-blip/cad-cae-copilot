"""A requirement recorded in words gets a verdict from the run that solved it.

One real CalculiX solve. The recorded requirement is then changed around that
run, so each later verdict must follow the solved setup, not a name.
"""
from __future__ import annotations

import json

import pytest

from tests.test_product_path_benchmarks import _build, _member, bench  # noqa: F401 - `bench` is a fixture

PLATE = """from build123d import *
plate = Box(80, 40, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))
for x, y in ((-30, -12), (-30, 12)):
    plate -= Pos(x, y, 0) * Cylinder(4, 40)
for y in (-15, 12):
    plate += Pos(30, y, 8) * Box(10, 10 if y < 0 else 16, 6, align=(Align.CENTER, Align.CENTER, Align.MIN))
plate.label = "plate"
result = Compound(children=[plate])
"""
CASE = {"name": "service", "material": "Al6061-T6", "fix": "bolt holes", "mesh_size_mm": 4,
        "load": {"at": "all outermost top", "force_n": 200, "direction": "down"},
        "acceptance": {"min_safety_factor": 2.0, "max_stress_mpa": 1.0, "max_displacement_mm": 5.0}}


def test_verdict_follows_the_solved_setup(bench) -> None:
    pid, package = _build(bench, PLATE, "bolted plate")

    def tool(tool_name, **inp):
        return bench["runtime"].invoke_tool(tool_name, {"project_id": pid, **inp})

    def verdicts(**changes):
        recorded = tool("cae.author_load_case", **{**CASE, **changes})
        assert recorded["status"] == "ok", recorded
        items = tool("aieng.agent_context")["target_comparison"]["items"]
        return {i["target_id"].split("__")[1]: i for i in items if i["target_id"].startswith(recorded["load_case"]["name"] + "__")}

    assert tool("cae.author_load_case", **CASE)["status"] == "ok"
    applied = tool("cae.apply_load_case", name="service")
    assert applied["status"] == "ok", applied
    run = tool("cae.run_simulation_pipeline", mesh_size_mm=4)
    assert run["status"] in ("ok", "completed"), run
    # Both kinds of answer: a met limit and a missed one.
    assert run["acceptance_verdict"]["summary"] == {
        "total": 3, "pass": 2, "fail": 1, "unknown": 0, "not_evaluated": 0}

    metrics = json.loads(_member(package, "results/computed_metrics.json"))
    peak = metrics["load_cases"][0]["metrics"]["max_von_mises_stress"]["value"]
    items = verdicts()
    assert items["minimum_safety_factor"]["actual"]["value"] == pytest.approx(276 / peak, abs=1e-3)
    assert {k: i["status"] for k, i in items.items()} == {
        "minimum_safety_factor": "pass", "max_von_mises_stress": "fail", "max_displacement": "pass"}
    # The requirement can rise without a new solve.
    assert verdicts(acceptance={"min_safety_factor": 276 / peak + 1})["minimum_safety_factor"]["status"] == "fail"

    limit = {"acceptance": {"min_safety_factor": 2.0}}
    for changes, reason in (
        ({"load": {**CASE["load"], "force_n": 201}}, "another force"),
        ({"load": {**CASE["load"], "direction": "up"}}, "another force"),
        ({"load": {**CASE["load"], "at": "bottom"}}, "loaded at other faces"),
        ({"fix": "left"}, "held at other faces"),
        ({"material": "Steel-316L"}, "another material"),
        ({"mesh_size_mm": 3}, "3 mm mesh"),
    ):
        item = verdicts(**limit, **changes)["minimum_safety_factor"]
        assert (item["status"], item["actual"]["value"]) == ("unknown", None), changes
        assert reason in item["notes"], (changes, item["notes"])

    # The same setup under another name is the same question.
    assert verdicts(name="again", **limit)["minimum_safety_factor"]["status"] == "pass"
    # An edited part has not been solved.
    edited = tool("cad.execute_build123d", code=PLATE.replace("Box(80, 40, 8", "Box(80, 40, 7"))
    assert edited["status"] == "ok", edited
    item = verdicts(**limit)["minimum_safety_factor"]
    assert item["status"] != "pass" and item["actual"]["value"] is None
