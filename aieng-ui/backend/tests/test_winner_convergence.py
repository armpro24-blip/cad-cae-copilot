"""Use production sizing evaluators with mock CAD and static solve boundaries."""
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from app import cad_generation, project_io, simulation_runner
from app.doe_sizing_runner import run_doe_sizing_study
from app.sizing_sweep_runner import run_sizing_sweep

D = "max_displacement"
S = "max_von_mises_stress"


@pytest.fixture
def study(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.aieng"
    with ZipFile(baseline, "w") as archive:
        archive.writestr("geometry/source.py", "A = 1\nB = 1\n")
    monkeypatch.setattr(project_io, "get_project", lambda *_: {})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: baseline)
    monkeypatch.setattr(project_io, "_validate_cad_parameter_edit_contract",
                        lambda *_: {"parameter": {}})
    monkeypatch.setattr(project_io, "write_json_artifact_to_package", Mock())
    state = SimpleNamespace(builds=[], screens=[], checks=[], mode="pass",
                            apply=Mock(return_value={"status": "ok"}))
    monkeypatch.setattr(cad_generation, "edit_build123d_parameter", state.apply)

    def build(settings, code, **kwargs):
        a = float(code.splitlines()[0].split("=")[1])
        state.builds.append(a)
        volume = 1 if state.mode == "tie" else a
        return {"topo": {"entities": [{"type": "solid", "volume": volume}]},
                "step_bytes": str(len(state.builds)).encode(), "feature_graph": {}}

    def write(pkg_path, step_bytes, **kwargs):
        with ZipFile(pkg_path, "a") as archive:
            archive.writestr("build_id", step_bytes)

    def solve(package, **kwargs):
        counts = kwargs.get("refinement_counts")
        if counts is None:
            state.screens.append(package.read_bytes())
            value = 20 if state.builds[-1] == 1 else 6.25
            count = 1000
        else:
            state.checks.append((package.read_bytes(), kwargs))
            if state.mode == "fail":
                raise RuntimeError("solver failure")
            value = 12 if state.mode == "exceed" else (9.25, 10)[len(state.checks) - 1]
            count = counts[0] * 8
        return {"status": "success", "solver_executed": True, "element_count": count,
                "mesh_size_mm": kwargs["mesh_size_mm"] or 7, "metrics": {D: value, S: value},
                "mesh_accuracy": {"band": "unreliable" if counts and state.mode == "bad" else "ok"}}

    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", build)
    monkeypatch.setattr(cad_generation, "_write_cad_artifacts", write)
    monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
    state.baseline = baseline
    return state


def run(kind, **kwargs):
    if kind == "sweep":
        return run_sizing_sweep(None, "p", feature_id="f", parameter_name="A",
                                values=[1, 3, 2], apply_winner=True, **kwargs)
    return run_doe_sizing_study(None, "p", parameters=[
        {"featureId": "f", "parameterName": "A", "values": [2.000001, 2, 3]},
        {"featureId": "g", "parameterName": "B", "values": [4]},
    ], **kwargs)


@pytest.mark.parametrize("kind", ["sweep", "doe"])
def test_exact_winner_only(study, kind):
    report = run(kind, verify_convergence=True, displacement_limit=11,
                 stress_limit=21, safety_factor=2)
    evidence = report["convergence"]
    assert evidence["verified"] and report["safe_to_apply"]
    assert evidence["metrics"][S]["limit"] == 10.5
    assert evidence["metrics"][D]["limit"] == 11
    assert report["recommended"]["metrics"][D] == 6.25
    assert evidence["metrics"][D]["finest"] == 10
    assert len(study.builds) == len(study.screens) == 3
    assert len(study.checks) == evidence["extra_solves"] == 2
    for (data, options), previous in zip(study.checks, [1000, 8000]):
        assert data == study.screens[2 if kind == "sweep" else 1]
        assert options["refinement_counts"] == (previous, 90000)
        assert options["repair_marginal_tets"] and options["rebind_faces"]
        assert options["baseline_package_path"] == study.baseline
    first, second = (options for _, options in study.checks)
    assert first["elements_per_circle"] > 12  # Small holes are refined with the rest of the mesh.
    assert second["elements_per_circle"] / first["elements_per_circle"] == pytest.approx(
        first["mesh_size_mm"] / second["mesh_size_mm"], rel=0.05)
    if kind == "sweep":
        study.apply.assert_called_once()
        assert study.apply.call_args.args[4] == 2
    else:
        assert evidence["screening_winner"] == {"f#A": 2, "g#B": 4}


def test_margin_requires_explicit_permission_and_evidence(study):
    default = run("sweep", displacement_limit=11)
    assert default["load_margin"] == {"status": "unknown", "reason": "not_authorized", "extra_solves": 0}
    assert default["recommended"]
    study.apply.reset_mock()
    unsupported = run("sweep", check_margin=True, displacement_limit=11)
    assert unsupported["load_margin"]["status"] == "unknown"
    assert unsupported["load_margin"]["extra_solves"] == 0
    assert unsupported["recommended"] is None and not unsupported["safe_to_apply"]
    study.apply.assert_not_called()
    assert run("sweep", check_margin="false")["code"] == "bad_input"


def test_full_doe_budget_blocks_margin(study):
    report = run("doe", budget=3, check_margin=True, displacement_limit=11)
    assert len(study.screens) == 3
    assert report["load_margin"]["reason"] == "budget_exhausted"
    assert report["load_margin"]["extra_solves"] == 0
    assert not report["safe_to_apply"] and report["recommended"] is None


def test_stable_tie(study):
    study.mode = "tie"
    report = run("doe", verify_convergence=True, displacement_limit=11)
    assert report["recommended"]["parameters"]["f#A"] == 2.000001
    assert study.checks[0][0] == study.screens[0]


@pytest.mark.parametrize("kind", ["sweep", "doe"])
@pytest.mark.parametrize(("mode", "reason"), [
    ("fail", "solve_failed"), ("bad", "unreliable_mesh"),
    ("exceed", "limit_exceeded"), ("pass", "mesh_budget"),
])
def test_no_fallback_or_apply(study, kind, mode, reason):
    study.mode = mode
    options = {"refine_boundary": True} if kind == "sweep" else {}
    report = run(kind, verify_convergence=True, stress_limit=20, safety_factor=2, **options)
    assert report["feasible_count"] >= 2
    assert report["convergence"]["reason"] == reason
    assert not report["safe_to_apply"] and report["recommended"] is None
    assert "No feasible" not in report["next_step"]
    if kind == "sweep":
        assert report["refinement"]["recommended"] is False
        assert study.checks[0][0] == study.screens[3]
        assert len(study.builds) == 4
    study.apply.assert_not_called()


@pytest.mark.parametrize("kind", ["sweep", "doe"])
def test_no_extra_work_by_default_or_without_winner(study, kind):
    report = run(kind, displacement_limit=11)
    assert report["safe_to_apply"] and "convergence" not in report
    report = run(kind, verify_convergence=True, displacement_limit=1)
    assert report["convergence"]["reason"] == "no_feasible_winner"
    assert not study.checks and len(study.screens) == 6


@pytest.mark.parametrize("kind", ["sweep", "doe"])
def test_reject_before_build(study, kind):
    evaluator = "evaluate_value" if kind == "sweep" else "evaluate_design_point"
    for options in ({"verify_convergence": 1, "stress_limit": 11},
                    {"verify_convergence": True},
                    {"verify_convergence": True, "stress_limit": 11, evaluator: pytest.fail}):
        assert run(kind, **options)["code"] == "bad_input"
    assert not study.builds


def test_doe_reserves_three_studies(study):
    def lhs(n):
        return run_doe_sizing_study(None, "p", parameters=[
            {"featureId": "f", "parameterName": name, "range": {"min": 2, "max": 3}}
            for name in ("A", "B")
        ], method="lhs", budget=n, seed=3, verify_convergence=True, displacement_limit=11)

    rejected = lhs(62)
    assert rejected["code"] == "bad_input" and "61" in rejected["message"]
    assert not study.builds
    report = lhs(61)
    assert report["budget"] == report["design_points_count"] == len(study.screens) == 61
