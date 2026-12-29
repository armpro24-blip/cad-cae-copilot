import json

import pytest

from app.adaptive_convergence import assess

D = "max_displacement"
S = "max_von_mises_stress"


def grid(size, count, displacement, stress=None):
    return {"solver_executed": True, "status": "success", "mesh_size_mm": size,
            "element_count": count, "metrics": {D: displacement, S: stress}}


def series(values, *, limit=12, counts=(1000, 8000, 64000, 512000), budget=3):
    requests = []

    def evaluate(size):
        requests.append(size)
        i = len(requests)
        return grid(size, counts[i], values[i])

    report = assess(grid(7, counts[0], values[0]), evaluate,
                    limits={D: limit}, max_extra_solves=budget)
    json.dumps(report, allow_nan=False)
    assert len(requests) == report["extra_solves"]
    return report, requests


def test_count_based_gci_and_early_stop():
    # r=2, p=2, extrapolated 10.25, fine=10, GCI=3.125%.
    report, sizes = series([6.25, 9.25, 10], limit=10.3125)
    assert report["verified"]
    assert report["metrics"][D]["upper_bound"] == 10.3125
    assert set(report["metrics"]) == {D}
    assert sizes[0] == 4 and 4 / 1.75 < sizes[1] < 4


def test_uncertainty_needs_another_grid():
    report, _ = series([6, 9, 9.75], limit=10, budget=2)
    assert report["metrics"][D]["upper_bound"] > 10
    assert not report["verified"]
    report, sizes = series([6, 9, 9.75, 9.9375], limit=10.02)
    assert report["verified"] and len(sizes) == 3


@pytest.mark.parametrize("values", [[10, 10, 10], [10, 9, 9.1], [8, 9, 9.75], [5, 6, 9]])
def test_flat_oscillatory_high_gci_or_diverging(values):
    report, _ = series(values, budget=2, limit=20)
    assert not report["verified"]


def test_small_gci_outside_asymptotic_range():
    report, _ = series([1, 8.9, 10], budget=2)
    assert report["metrics"][D]["verdict"] == "converged"
    assert not report["metrics"][D]["asymptotic_range"]
    assert not report["verified"]


def test_two_grids_never_verify():
    report, _ = series([10, 10.001], budget=1)
    assert not report["verified"] and report["reason"] == "solve_budget"


@pytest.mark.parametrize("count", [1000, 2196])
def test_realized_ratio_below_minimum(count):
    report, sizes = series([10, 10.1], counts=[1000, count])
    assert not report["verified"] and len(sizes) == 1


def test_minimum_ratio_allowed():
    report, _ = series([10, 10.1], counts=[1000, 2197], budget=1)
    assert len(report["levels"]) == 2


@pytest.mark.parametrize("bad", [0, None, float("nan"), float("inf"), True, 10**400])
def test_bad_constrained_metric_stops(bad):
    report, sizes = series([10, bad])
    assert not report["verified"] and len(sizes) == 1


def test_second_constraint_fails_early():
    report = assess(grid(7, 1000, 9, 20), lambda size: grid(size, 8000, 9.1, 21),
                    limits={D: 12, S: 20})
    assert report["reason"] == "limit_exceeded" and report["extra_solves"] == 1


def test_mesh_only_skips_bounded():
    sizes = []

    def skip(size):
        sizes.append(size)
        return {"solver_executed": False, "status": "insufficient_refinement",
                "element_count": 1000}

    report = assess(grid(7, 1000, 9), skip, limits={D: 12})
    assert report["reason"] == "insufficient_refinement"
    assert report["extra_solves"] == 0 and len(sizes) == 3
    assert sizes[0] > sizes[1] > sizes[2] > 0


@pytest.mark.parametrize("status, attempts", [("mesh_budget", 0), ("solver_error", 1)])
def test_terminal_failure(status, attempts):
    calls = []

    def fail(size):
        calls.append(size)
        return {"solver_executed": False, "status": status}

    report = assess(grid(7, 1000, 9), fail, limits={D: 12})
    assert not report["verified"] and report["extra_solves"] == attempts
    assert len(calls) == 1


def test_count_ceiling_stops_before_an_unaffordable_mesh():
    requests = []

    def evaluate(size):
        requests.append(size)
        return grid(size, 3000, 9.5)

    result = assess(grid(7, 1000, 9), evaluate, limits={D: 10}, max_elements=3375)
    assert result["reason"] == "mesh_budget" and not result["verified"]
    assert len(requests) == 1 and 7 / 1.5 < requests[0] < 7 / 1.3


def test_bracket_skipped_sizes_without_spending_solve_budget():
    requests = []

    def evaluate(size):
        requests.append(size)
        if len(requests) == 1:
            return dict(solver_executed=False, status="insufficient_refinement", element_count=2100)
        if len(requests) == 2:
            return dict(solver_executed=False, status="mesh_budget", element_count=5400)
        return grid(size, 3100, 9.5)

    result = assess(grid(7, 1000, 9), evaluate, limits={D: 10}, max_elements=5000)
    assert requests[1] < requests[2] < requests[0]
    assert len(result["levels"]) == 2 and result["extra_solves"] == 1


@pytest.mark.parametrize("bad_index", [0, 1, 2])
def test_unreliable_grid_cannot_establish_convergence(bad_index):
    levels = [grid(7, 1000, 6.25), grid(4, 8000, 9.25), grid(2, 64000, 10)]
    levels[bad_index]["mesh_accuracy"] = {"band": "unreliable"}
    pending = iter(levels[1:])
    report = assess(levels[0], lambda _: next(pending), limits={D: 12})
    assert not report["verified"] and report["reason"] == "unreliable_mesh"
    assert report["extra_solves"] == bad_index
    assert len(report["levels"]) == bad_index


@pytest.mark.parametrize("limits, reason", [({D: 12, S: 200}, "stress_peak_beside_fold"), ({D: 12}, "verified")])
def test_a_peak_beside_a_fold_only_blocks_a_stress_limit(limits, reason):
    levels = [grid(7, 1000, 6.25, 100), grid(4, 8000, 9.25, 100), grid(2, 64000, 10, 100)]
    for level in levels:
        level["mesh_accuracy"] = {"band": "reliable", "jacobian": {"peak_beside_fold": True}}
    pending = iter(levels[1:])
    assert assess(levels[0], lambda _: next(pending), limits=limits)["reason"] == reason
