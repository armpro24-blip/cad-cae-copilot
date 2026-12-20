"""Exercise automatic order selection at the production solver boundary."""
import json
import zipfile
from unittest.mock import Mock

import pytest

from app import project_io, simulation_runner
from app.mesh_convergence_runner import MESH_CONVERGENCE_REPORT_PATH, run_mesh_convergence

D = "max_displacement"


@pytest.fixture
def study(tmp_path, monkeypatch):
    pkg = tmp_path / "study.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("manifest.json", "{}")
    monkeypatch.setattr(project_io, "get_project", lambda *args: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *args: pkg)
    solver = Mock()
    monkeypatch.setattr(simulation_runner, "solve_package_static", solver)
    return solver, pkg


def grid(size, count, value, order=1, **overrides):
    return {"status": "success", "solver_executed": True, "element_order": order,
            "mesh_size_mm": size, "element_count": count, "metrics": {D: value},
            "mesh_accuracy": {"band": "reliable"}, **overrides}


def triple(order=1, values=(11, 10.25, 10.0625)):
    return [grid(s, c, v, order) for s, c, v in zip((4, 3, 2), (10, 80, 640), values)]


def run(**kwargs):
    return run_mesh_convergence(None, "proj", **{"auto_order": True, "mesh_sizes": [2, 4, 1, 3], **kwargs})


def test_stops_on_first_credible_linear_triple(study):
    solver, pkg = study
    solver.side_effect = triple()
    report = run(metrics=[D], timeout=42)
    assert report["overall_verdict"] == "converged"
    assert list(report["convergence"]) == [D]
    assert report["convergence"][D]["h_basis"] == "element_count"
    assert report["solved_count"] == solver.call_count == 3
    for call, size, prev in zip(solver.call_args_list, (4, 3, 2), (None, 10, 80)):
        assert call.args == (pkg,)
        assert call.kwargs == dict(element_order=1, mesh_size_mm=size, timeout=42, allow_crash_retry=False,
                                   refinement_counts=(prev, 90000), rebind_faces=True,
                                   baseline_package_path=pkg)
    with zipfile.ZipFile(pkg) as archive:
        saved = json.loads(archive.read(MESH_CONVERGENCE_REPORT_PATH))
    assert saved["initial_order"]["element_order"] == 1
    assert saved["initial_order"]["reason"]
    assert [a["action"] for a in saved["action_trace"]] == ["refine", "refine", "stop"]


def test_initial_choice_precedes_any_solve_and_reaches_report(study, monkeypatch):
    from app import initial_order

    solver, pkg = study
    decision = {"element_order": 2, "reason": "Bending load"}

    def choose(path, sizes, *, max_elements, max_solves):
        solver.assert_not_called()
        assert path == pkg and sizes == [4, 3, 2, 1]
        assert (max_elements, max_solves) == (90000, 6)
        return decision

    monkeypatch.setattr(initial_order, "choose_initial_order", choose)
    solver.side_effect = triple(order=2)
    report = run()
    assert report["initial_order"] == decision
    assert [c.kwargs["element_order"] for c in solver.call_args_list] == [2, 2, 2]
    assert report["overall_verdict"] == "converged"
    with zipfile.ZipFile(pkg) as archive:
        assert json.loads(archive.read(MESH_CONVERGENCE_REPORT_PATH))["initial_order"] == decision


def test_promising_linear_gets_fourth_grid(study):
    solver, _ = study
    solver.side_effect = triple() + [grid(1, 5120, 10.015625)]
    report = run(converged_gci_percent=0.3)
    assert report["overall_verdict"] == "converged"
    assert [s["element_order"] for s in report["solves"]] == [1] * 4
    assert report["action_trace"][2]["reason"] == "above_threshold"


@pytest.mark.parametrize("values", [(1, 2, 4), (1, 2, 1.8), (1, 1, 1)])
def test_restart_separate_order(study, values):
    solver, _ = study
    solver.side_effect = triple(values=values) + triple(2)
    report = run()
    assert report["overall_verdict"] == "converged"
    assert [s["element_order"] for s in report["solves"]] == [1] * 3 + [2] * 3
    assert report["action_trace"][2]["action"] == "switch"
    assert solver.call_args_list[3].kwargs["refinement_counts"] == (None, 90000)
    assert [c.kwargs["mesh_size_mm"] for c in solver.call_args_list] == [4, 3, 2] * 2
    assert [v["value"] for v in report["convergence"][D]["levels"]] == [10.0625, 10.25, 11]


@pytest.mark.parametrize("first", [
    grid(4, 10, 2, mesh_accuracy={"band": "unreliable"}),
    grid(4, 20000, 2),  # one more grid fits, but not the required two
    {"solver_executed": False, "status": "mesh_budget", "element_count": 90001},
])
def test_do_not_spend_more_on_blocked_linear(study, first):
    solver, _ = study
    solver.side_effect = [first] + triple(2)
    report = run()
    assert report["overall_verdict"] == "converged"
    assert [c.kwargs["element_order"] for c in solver.call_args_list] == [1, 2, 2, 2]


def test_mesh_only_skip_keeps_previous_count(study):
    solver, _ = study
    solver.side_effect = [grid(4, 10, 11),
                          {"status": "insufficient_refinement", "solver_executed": False, "element_count": 11},
                          grid(2, 80, 10.25), grid(1, 640, 10.0625)]
    report = run()
    assert report["solved_count"] == 3
    assert report["overall_verdict"] == "converged"
    assert solver.call_args_list[2].kwargs["refinement_counts"] == (10, 90000)


@pytest.mark.parametrize("bad", [
    None, RuntimeError("failed"), {"solver_executed": False, "status": "failure"},
    grid(2, 80, 10), grid(2, True, 10), grid(2, 640, True),
    grid(2, 640, float("nan")), grid(2, 640, 10, 2), grid(2, 640, 10, mesh_accuracy={}),
])
def test_bad_third_solve_cannot_pass_on_two_grid_agreement(study, bad):
    solver, _ = study
    solver.side_effect = [grid(4, 10, 10.2), grid(3, 80, 10.1), bad]
    report = run()
    assert solver.call_count == 3
    assert report["overall_verdict"] != "converged"
    assert report["convergence"][D]["converged"] is not True
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("values", [(1, 1, 1), (20, 12, 10)])
def test_no_flat_or_non_asymptotic_pass_or_seventh_solve(study, values):
    solver, _ = study
    solver.side_effect = triple(values=(1, 2, 4)) + triple(2, values)
    report = run(converged_gci_percent=20)
    assert solver.call_count == 6
    assert all(not c.kwargs["allow_crash_retry"] for c in solver.call_args_list)
    assert "Stopped:" in report["next_step"]
    assert report["overall_verdict"] != "converged"
    assert report["convergence"][D]["converged"] is not True
    assert report["action_trace"][-1]["action"] == "stop"


@pytest.mark.parametrize("bad", [
    {"mesh_sizes": [1, 2]}, {"mesh_sizes": [1, 2, 3, 3]}, {"mesh_sizes": list(range(1, 8))},
    {"mesh_sizes": [True, 2, 3]}, {"mesh_sizes": [1, 2, float("inf")]},
    {"metrics": []}, {"metrics": ["max_von_mises_stress"]}, {"evaluate_value": lambda _: {}},
    {"timeout": 0}, {"safety_factor": float("nan")}, {"converged_gci_percent": -1}, {"auto_order": 1},
])
def test_bad_inputs_never_solve(study, bad):
    assert run(**bad)["code"] == "bad_input"
    study[0].assert_not_called()


def test_default_production_contract(study):
    solver, _ = study
    solver.side_effect = triple()[:2]
    report = run_mesh_convergence(None, "proj", mesh_sizes=[3, 4])
    assert set(report["convergence"]) == {D, "max_von_mises_stress"}
    assert "action_trace" not in report
    assert solver.call_count == 2
    assert "element_order" not in solver.call_args.kwargs
    assert "refinement_counts" not in solver.call_args.kwargs
