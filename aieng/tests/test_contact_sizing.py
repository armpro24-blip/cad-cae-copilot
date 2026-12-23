import json
from pathlib import Path

import pytest

from aieng.nafems_verification import _find_ccx
from aieng.assembly.contact import resolve_clearance, size_clearance


ARGS = dict(model="guided_bars", gaps_mm=[.3, .2, .1], force_N=200, max_mean_end_mm=.15,
            revision="r1", allowance_revision="r1", gap_tolerance_mm=.01,
            load_fraction=.05, model_fraction=.25, solve_budget=5,
            bars=dict(length_mm=100, stop_length_mm=50, width_mm=10, height_mm=10,
                      modulus_mpa=1000, stop_modulus_mpa=1000))

real = pytest.mark.skipif(not _find_ccx(), reason="requires CalculiX")


@real
def test_select_using_contact_instead_of_free_travel():
    result = size_clearance(**ARGS)
    assert result["status"] == "recommended", result
    assert result["solves"] == 5 and result["selected_gap_mm"] == .1
    trials = result["trials"]
    assert [t["loaded_clearance"]["status"] for t in trials] == [
        "separated_within_bounds", "uncertain", "predicted_closure"]
    assert len({t["free"]["deck_sha256"] for t in trials}) == 3
    assert "contact" not in trials[0]
    for trial in trials:
        assert trial["free"]["mean_end_mm"] == pytest.approx(.2)
        assert "stop_reaction_N" not in trial["free"]
    assert abs(trials[1]["contact"]["stop_reaction_N"]) < .2
    job = trials[2]["contact"]
    # Independent axial equilibrium: 200 = 1000*u + 2000*(u - .1).
    assert job["mean_end_mm"] == pytest.approx(400 / 3000, rel=.01)
    assert job["stop_reaction_N"] == pytest.approx(200 / 3, rel=.01)
    assert job["clamp_N"] == pytest.approx(400 / 3, rel=.01)
    assert job["axial_residual_fraction"] < .001


@real
@pytest.mark.parametrize("gap", [.25, .13, .08])
def test_strip_vs_audit(gap):
    archive = Path(__file__).resolve().parents[2] / "scripts/bench/agent_ab/step_handover/bolted_contact/results.json"
    cases = json.loads(archive.read_text(encoding="utf-8"))["cases"]
    ref = next(c["contact_1mm"] for c in cases if (c["gap_mm"], c["load_N"]) == (gap, 600))
    result = size_clearance(**{**ARGS, "model": "fixed_square_neck", "bars": None,
                               "gaps_mm": [gap], "force_N": 600, "max_mean_end_mm": 1})
    assert result["selected_gap_mm"] == gap, result
    trial, = result["trials"]
    if gap == .25:
        assert "contact" not in trial and ref["bolt_N"] == 0
        assert trial["free"]["mean_end_mm"] == pytest.approx(ref["end_mm"], rel=.05)
    else:
        assert trial["contact"]["stop_reaction_N"] == pytest.approx(ref["bolt_N"], abs=.01)
        assert trial["contact"]["mean_end_mm"] == pytest.approx(ref["end_mm"], abs=1e-5)


@real
def test_no_budget_for_contact():
    result = size_clearance(**{**ARGS, "gaps_mm": [.1], "solve_budget": 1, "max_mean_end_mm": 1})
    assert result["status"] == "blocked" and result["solves"] == 1
    assert "before contact" in result["reason"]
    assert result["selected_gap_mm"] is None
    assert "contact" not in result["trials"][0]


@pytest.mark.parametrize("change", [
    dict(revision="r2"), dict(solve_budget=True), dict(load_fraction=1.1),
    dict(model_fraction=float("nan")), dict(model="pretension"), dict(bars=None),
    dict(gap_tolerance_mm=.1), dict(force_N=2000),
])
def test_refuse(change):
    with pytest.raises(ValueError):
        size_clearance(**{**ARGS, **change})


def test_missing_solver(monkeypatch):
    monkeypatch.setenv("AIENG_CCX_CMD", "unavailable-contact-solver")
    result = size_clearance(**ARGS)
    assert result["status"] == "blocked" and result["solves"] == 0
    assert result["selected_gap_mm"] is None


def test_moving_faces_drive_approved_solve():
    calls = []

    def solve():
        calls.append("contact")
        return {"travel_mm": .09}

    inputs = dict(nodes={1: (0, 0, 0), 2: (0, .15, 0)},
                  motion={1: (0, .08, 0), 2: (0, -.12, 0)},
                  surface_a=[1], surface_b=[2], normal=(0, 2, 0),
                  gap_mm=.15, gap_tolerance_mm=.01, load_fraction=.05, model_fraction=.25,
                  revision="a", allowance_revision="a", load_case_id="pull", source="linear",
                  remaining_budget=1, solve_contact=solve)
    result = resolve_clearance(**inputs)
    assert result["free_closing_mm"] == pytest.approx(.2)
    assert result["loaded_clearance"]["status"] == "uncertain"
    assert result["contact"] == {"travel_mm": .09}
    for change in (dict(remaining_budget=0), dict(solve_contact=None)):
        blocked = resolve_clearance(**{**inputs, **change})
        assert blocked["status"] == "blocked" and "contact" not in blocked
    for change in (dict(revision="b"), dict(motion={1: (0, .08, 0)}),
                   dict(normal=(0, -1, 0)), dict(motion={1: (0, .08, 0), 2: (0, float("nan"), 0)})):
        with pytest.raises(ValueError):
            resolve_clearance(**{**inputs, **change})
    inputs["motion"][2] = (0, .03, 0)
    opened = resolve_clearance(**inputs)
    assert opened["status"] == "open" and "contact" not in opened
    assert calls == ["contact"]
