"""Exercise the agent registry and check exactly the mesh submitted to CalculiX."""
import os
import shutil
from pathlib import Path

import pytest

from app import cae_recipe, runtime, simulation_runner as sr
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "scripts/bench/agent_ab/step_handover/press_fixture"


@pytest.fixture
def bridge(tmp_path):
    pytest.importorskip("OCP")
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package

    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=ROOT / "aieng", sample_step=tmp_path / "x.step")
    create_app(settings)
    pid = save_project(settings, {**default_project("bridge"), "aieng_file": "part.aieng"})["id"]
    package = project_dir(settings, pid) / "part.aieng"

    def revision(step):
        import_step_package(step, package, overwrite=True)
        extract_topology_package(package, backend="occ")

    revision(FIXTURE / "bridge.step")
    draft = dict(material="Al6061-T6", fix="two_bottom", load_at="highest_top", force_n=4000,
                 direction="-Z", mesh_size_mm=6, checks=[
                     dict(metric="loaded_face_abs_uz_bound_mm", limit=0.120),
                     dict(metric="peak_ip_mises_mpa", limit=100, exclusion_mm=5)])
    return dict(project_id=pid, solver_budget=1, total_solver_budget=2), draft, revision


def test_scoped_preview(bridge, monkeypatch):
    args, draft, revision = bridge
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    identity = {"version": 1}
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: identity)
    monkeypatch.setattr(sr, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))

    def preview():
        return runtime.invoke_tool("cae.preview_recipe", dict(args, draft=draft))

    result = preview()
    assert result["status"] == "ready", result
    assert set(result["bindings"]) == {"fix", "fix2", "load"}
    for cap in (None, 0, 3):
        changed = dict(args, action="trial", draft=draft, token=result["token"], total_solver_budget=cap)
        blocked = runtime.invoke_tool("cae.run_recipe", changed)
        assert blocked["status"] == "blocked" and blocked["solver_calls"] == 0
    identity["version"] = 2
    stale = runtime.invoke_tool("cae.run_recipe", dict(args, action="trial", draft=draft, token=result["token"]))
    assert stale["solver_calls"] == 0 and "Preview changed" in stale["message"]
    stress = draft["checks"][-1]
    stress.pop("exclusion_mm")
    assert "exclusion_mm" in preview()["message"]
    stress["exclusion_mm"] = 5
    revision(FIXTURE / "part.step")
    result = runtime.invoke_tool("cae.run_recipe", dict(args, action="trial", draft=draft, token=result["token"]))
    assert result["solver_calls"] == 0 and "two_bottom" in result["message"]


def test_competing_requires_ip_observer_before_launch(bridge, monkeypatch):
    from aieng.simulation import scoped_measurements

    args, draft, _ = bridge
    draft["local_hotspot"] = "competing_peaks"
    request = dict(args, draft=draft, solver_budget=3, total_solver_budget=3)
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: {"version": 1})
    monkeypatch.setattr(sr, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    preview = runtime.invoke_tool("cae.preview_recipe", request)
    assert preview["local_rules"]["max_cores"] == 4
    monkeypatch.setattr(scoped_measurements, "measure_verified_static", lambda *a: {})
    result = runtime.invoke_tool("cae.run_recipe", dict(request, action="trial", token=preview["token"]))
    assert result["status"] == "blocked" and "Update scoped measurements" in result["message"]
    assert result["solver_calls"] == result["budget"]["consumed"] == 0


@pytest.mark.parametrize("reported", [False, True])
def test_local_recipe_keeps_limits_separate_and_counts_partial_runs(bridge, monkeypatch, reported, tmp_path):
    args, draft, _ = bridge
    draft["local_hotspot"] = "seed_plus_two"
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: {"version": 1})
    calls = []

    def solve(path, *, recipe_intent, allow_crash_retry, **options):
        state = recipe_intent["local"]
        level = state["level"]
        assert not allow_crash_retry and options["refinement_counts"] == (None, 30000)
        if level:
            assert state["center_mm"] == [10, 4, 8]
        recipe_intent["reserve"]()
        calls.append(level)
        evidence = recipe_intent["evidence"]
        evidence.update(solver_calls=1)
        if len(calls) == 5:
            if reported:
                return dict(status="solver_error", solver_executed=False, failure_kind="solver_reported_error",
                            solver_diagnosis=["Solver reported: *ERROR in bounadd: increase nboun_",
                                              r"Solver reported: *ERROR C:\private\job.inp",
                                              "Solver reported: *ERROR /private/job.inp"])
            raise OSError("second launch failed")
        evidence.update(displacement=dict(bernstein_upper_bound=.1),
                        stress=dict(sampled_max=[80, 90, 81][level], sampled_location_mm=[10+level, 4, 8]))
        return dict(status="success", solver_executed=True, mesh_accuracy=dict(band="reliable"))

    monkeypatch.setattr(sr, "solve_package_static", solve)
    trial = dict(args, draft=draft, total_solver_budget=6)
    assert "solver_budget=3" in runtime.invoke_tool("cae.preview_recipe", trial)["message"]
    trial["solver_budget"] = 3
    preview = runtime.invoke_tool("cae.preview_recipe", trial)
    assert preview["local_rules"]["targets_mm"] == [6, 2.52, 1.5]
    result = runtime.invoke_tool("cae.run_recipe", dict(trial, action="trial", token=preview["token"]))
    assert result["design_limits_met"] and not result["passed"] and result["solver_calls"] == 3
    verdict = result["evidence"]["sensitivity"]
    assert verdict["displacement"] == "stable" and verdict["stress"] == verdict["drift"] == "unstable"
    assert verdict["stress_relative_span"] == pytest.approx(10/81)
    saved = runtime.invoke_tool("cae.run_recipe", dict(project_id=args["project_id"], action="save",
                                                       token=result["tested_token"], solver_budget=0))
    assert saved["status"] == "saved"
    trial.pop("draft")
    preview = runtime.invoke_tool("cae.preview_recipe", trial)
    failed = runtime.invoke_tool("cae.run_recipe", dict(trial, action="replay", token=preview["token"]))
    assert failed["status"] == "blocked" and failed["solver_calls"] == 2
    if reported:
        evidence = failed["evidence"]
        first, second = evidence["levels"]
        assert "solver_diagnosis" not in first
        assert evidence["failure_kind"] == second["failure_kind"] == "solver_reported_error"
        assert evidence["solver_diagnosis"] == second["solver_diagnosis"] == [
            "Solver reported: *ERROR in bounadd: increase nboun_"]
        history, = tmp_path.rglob("recipe_runs.jsonl")
        assert "solver_diagnosis" not in history.read_text(encoding="utf-8")
    assert failed["evidence"]["sensitivity"]["stress"] == "insufficient"
    assert failed["budget"]["remaining"] == 1
    assert runtime.invoke_tool("cae.preview_recipe", trial)["status"] == "blocked"
    assert calls == [0, 1, 2, 0, 1]


@pytest.mark.parametrize("legacy", [False, True])
def test_competing_plateau_explains_but_does_not_clear_drift(bridge, monkeypatch, tmp_path, legacy):
    import numpy as np
    from app.recipe_hotspots import observe

    args, draft, _ = bridge
    draft["local_hotspot"] = "competing_peaks"
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: {"version": 1})

    def solve(path, *, recipe_intent, **options):
        state = recipe_intent["local"]
        row = recipe_intent["evidence"]
        recipe_intent["reserve"]()
        points = np.column_stack((np.linspace(0, 4, 17), np.zeros(17), np.full(17, 8)))
        stress = np.full(17, 98.)
        stress[state["level"] * 8] = 99
        observe(state, row, points, stress, np.ones(17))
        row.update(displacement=dict(bernstein_upper_bound=.1),
                   stress=dict(sampled_max=99, sampled_location_mm=points[stress.argmax()].tolist()))
        return dict(status="success", solver_executed=True, mesh_accuracy=dict(band="reliable"))

    monkeypatch.setattr(sr, "solve_package_static", solve)
    trial = dict(args, draft=draft, solver_budget=3, total_solver_budget=3)
    from app import recipe_hotspots

    with monkeypatch.context() as policy:
        if legacy:
            old = recipe_hotspots.competition_rules()
            old.pop("seed_guard")
            policy.setattr(recipe_hotspots, "competition_rules", lambda: old)
        preview = runtime.invoke_tool("cae.preview_recipe", trial)
        result = runtime.invoke_tool("cae.run_recipe", dict(trial, action="trial", token=preview["token"]))
    assert result["design_limits_met"] and not result["passed"]
    evidence = result["evidence"]
    assert evidence["sensitivity"]["drift"] == "unstable"
    assert not evidence["hotspot_trends"][0]["stable"]
    assert [p["pattern"] for p in evidence["peak_localization"]["comparisons"]] == ["near_tied_path"] * 3
    profile, = evidence["fixed_profiles"]
    assert profile["persistent_near_peak_count"] == len(profile["samples"]) > 1
    assert all(s["pattern"] == "stable" for s in profile["samples"])

    saved = runtime.invoke_tool("cae.run_recipe", dict(project_id=args["project_id"], action="save",
                                                       token=result["tested_token"], solver_budget=0))
    assert saved["status"] == "saved"
    path, = tmp_path.rglob("static_recipe.json")
    before = path.read_bytes()
    replay = dict(args, solver_budget=3, total_solver_budget=6)
    check = runtime.invoke_tool("cae.preview_recipe", replay)
    if legacy:
        assert check["status"] == "blocked" and "Local rules changed" in check["message"]
        blocked = runtime.invoke_tool("cae.run_recipe", dict(replay, action="replay", token=result["token"]))
        assert blocked["status"] == "blocked" and blocked["solver_calls"] == 0
    else:
        assert check["status"] == "ready" and check["local_rules"]["seed_guard"] == "one_drift"
    assert path.read_bytes() == before


def test_unreliable_local_mesh_never_launches(bridge, monkeypatch):
    pytest.importorskip("gmsh")
    args, draft, _ = bridge
    draft["local_hotspot"] = "seed_plus_two"
    request = dict(args, draft=draft, solver_budget=3, total_solver_budget=3)
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: {"version": 1})
    monkeypatch.setattr(sr, "judge_mesh_accuracy", lambda *a: {"band": "coarse"})
    monkeypatch.setattr(sr, "_run_calculix", lambda *a, **k: pytest.fail("unexpected solve"))
    preview = runtime.invoke_tool("cae.preview_recipe", request)
    result = runtime.invoke_tool("cae.run_recipe", dict(request, action="trial", token=preview["token"]))
    assert result["status"] == "blocked" and "reliable mesh" in result["message"]
    assert result["solver_calls"] == result["budget"]["consumed"] == 0


def test_empty_stress_scope_never_launches(bridge, monkeypatch):
    pytest.importorskip("gmsh")
    args, draft, _ = bridge
    draft["checks"][-1]["exclusion_mm"] = 1000
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: {"version": 1})
    monkeypatch.setattr(sr, "_run_calculix", lambda *a, **k: pytest.fail("unexpected solve"))
    request = dict(args, draft=draft)
    preview = runtime.invoke_tool("cae.preview_recipe", request)
    result = runtime.invoke_tool("cae.run_recipe", dict(request, action="trial", token=preview["token"]))
    assert result["budget"]["consumed"] == 0
    assert result["solver_calls"] == 0 and "No eligible" in result["message"], result


@pytest.mark.parametrize("log,kind,clue", [
    (None, None, None),
    ("raw banner\n*ERROR in e_c3d: nonpositive jacobian", "solver_reported_error", "nonpositive jacobian"),
    ("raw banner", "solver_crash_undiagnosed", "No specific failure cause"),
])
def test_failed_attempt_consumes_slot_and_invalidates_preview(bridge, monkeypatch, log, kind, clue):
    pytest.importorskip("gmsh")
    args, draft, _ = bridge
    request = dict(args, draft=draft)
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(cae_recipe, "_scoped_tools", lambda: {"version": 1})
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        if log is not None:
            return 201, log, None
        raise OSError("failed launch")

    monkeypatch.setattr(sr, "_run_calculix", fail)
    preview = runtime.invoke_tool("cae.preview_recipe", request)
    run = dict(request, action="trial", token=preview["token"])
    failed = runtime.invoke_tool("cae.run_recipe", run)
    assert failed["status"] == "blocked" and failed["solver_calls"] == 1
    assert "tested_token" not in failed and "passed" not in failed
    if log is None:
        assert "failed launch" in failed["message"]
        assert "failure_kind" not in failed["evidence"]
    else:
        assert failed["message"] == "CalculiX returned code 201 or produced no FRD"
        assert failed["evidence"]["failure_kind"] == kind
        assert clue in failed["evidence"]["solver_diagnosis"][0]
        assert "raw banner" not in str(failed)
    assert failed["budget"] == dict(total_solver_budget=2, consumed=1, remaining=1)
    stale = runtime.invoke_tool("cae.run_recipe", run)
    assert stale["solver_calls"] == 0 and "Preview changed" in stale["message"]
    exhausted = runtime.invoke_tool("cae.preview_recipe", dict(request, total_solver_budget=1))
    assert exhausted["status"] == "blocked" and exhausted["budget"]["remaining"] == 0
    raised = runtime.invoke_tool("cae.preview_recipe", dict(request, total_solver_budget=3))
    assert raised["budget"]["remaining"] == 2 and raised["token"] != preview["token"]
    assert calls == [1]


@pytest.mark.parametrize("scope", ["scoped", "multi_load"])
def test_simultaneous_attempts_share_one_slot(tmp_path, scope):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ready = Barrier(2)

    def launch(run_id):
        budget = cae_recipe._budget(tmp_path, 1, scope)
        ready.wait(timeout=5)
        try:
            cae_recipe._reserve(tmp_path, budget, run_id, scope)
        except ValueError as exc:
            assert f"Another {scope} attempt" in str(exc)
            return None
        return run_id

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(launch, ["a", "b"]))
    assert results.count(None) == 1
    assert cae_recipe._budget(tmp_path, 1, scope) == dict(total_solver_budget=1, consumed=1, remaining=0)
    other = "multi_load" if scope == "scoped" else "scoped"
    assert cae_recipe._budget(tmp_path, 1, other)["consumed"] == 0


@pytest.mark.skipif(os.getenv("AIENG_RUN_SCOPED_RECIPE") != "1", reason="Two real CalculiX solves")
def test_scoped_replay(bridge, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(FIXTURE))
    from check_recipe import check

    args, draft, revision = bridge
    launch = sr._run_calculix
    outputs = []

    def capture(inp, work, timeout):
        destination = tmp_path / str(len(outputs))
        destination.mkdir()
        outputs.append(destination / inp.stem)
        result = launch(inp, work, timeout)
        for suffix in (".inp", ".frd", ".dat"):
            shutil.copyfile(inp.with_suffix(suffix), outputs[-1].with_suffix(suffix))
        return result

    monkeypatch.setattr(sr, "_run_calculix", capture)

    def run(action, **extra):
        request = dict(args, **extra)
        preview = runtime.invoke_tool("cae.preview_recipe", request)
        assert preview["status"] == "ready", preview
        result = runtime.invoke_tool("cae.run_recipe", dict(request, action=action, token=preview["token"]))
        print(action, result.get("message"), result["evidence"], outputs, flush=True)
        assert result["status"] == "completed" and result["solver_calls"] == 1, result
        reference = check(outputs[-1])
        print(reference, flush=True)
        assert result["passed"] == reference["within_limits"]
        assert result["checks"][0]["actual"] == pytest.approx(reference["uz_upper_mm"], abs=1e-10)
        assert result["checks"][1]["actual"] == pytest.approx(reference["vm_mpa"], abs=1e-6)
        assert result["evidence"]["stress"]["eligible"] == reference["eligible"]
        return result

    trial = run("trial", draft=draft)
    assert trial["budget"] == dict(total_solver_budget=2, consumed=1, remaining=1)
    saved = runtime.invoke_tool("cae.run_recipe", dict(project_id=args["project_id"], action="save",
                                                       token=trial["tested_token"], solver_budget=0))
    assert saved["status"] == "saved" and saved["solver_calls"] == 0
    # Deepen the underside recess by 0.5 mm, including both blend centres and p-curves.
    edited = tmp_path / "edited.step"
    edited.write_bytes((FIXTURE / "bridge.step").read_bytes().replace(b"7.3,", b"7.8,")
                       .replace(b"7.3)", b"7.8)").replace(b"2.3)", b"2.8)"))
    revision(edited)
    replay = run("replay")
    assert replay["budget"] == dict(total_solver_budget=2, consumed=2, remaining=0)
    exhausted = runtime.invoke_tool("cae.preview_recipe", args)
    assert exhausted["status"] == "blocked" and "explicit authorization" in exhausted["message"]
    assert len(outputs) == 2 and replay["step_sha256"] != trial["step_sha256"]
    assert replay["checks"][0]["actual"] > trial["checks"][0]["actual"]
    assert set(replay["revalidation"]) == {"fix", "fix2", "load"}
