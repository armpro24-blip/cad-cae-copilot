"""cae.prepare_solver_run preflight and the solver path."""

import json
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import app, create_app, default_project, project_dir, save_project
from app.runtime_tool_registry import _resolve_ccx_cmd, _split_ccx_cmd

from _api_support import (
    _execute_run_solver,
    _make_patch_settings,
    _make_preflight_package,
    _make_test_frd,
)


# ---------------------------------------------------------------------------
# cae.prepare_solver_run (Phase 20B)
# ---------------------------------------------------------------------------

def test_prepare_solver_run_reports_missing_artifacts(tmp_path: Path) -> None:
    """cae.prepare_solver_run honestly reports missing mesh, settings, load case, and input deck."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-missing"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    # Package with nothing — no mesh, no solver settings, no load case, no input deck
    _make_preflight_package(pkg_path, mesh=False, solver_settings=False, load_case=False, input_deck=False)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]

    assert result["ok"] is True
    assert result["ready_to_run"] is False

    # Receipt is additive and describes the non-mutating preflight outcome.
    receipt = result.get("receipt")
    assert receipt is not None
    assert receipt["format"] == "aieng.operation_receipt.v0"
    assert receipt["operation"] == "cae.prepare_solver_run"
    assert receipt["status"] == "warning"
    assert receipt["mutated"] is False
    assert receipt["approval_required"] is True
    assert receipt["approval_used"] is None

    # Standardized next_actions are exposed alongside the legacy recommended_next_calls.
    assert "next_actions" in result
    assert isinstance(result["next_actions"], list)
    assert "recommended_next_calls" in result
    run_action = next(a for a in result["next_actions"] if a["tool"] == "cae.run_solver")
    assert run_action["available_now"] is False
    assert run_action["blocked_reason"]
    assert run_action["runs_solver"] is True
    assert run_action["input"]["overwrite"] is False
    assert "id" in run_action
    assert "label" in run_action
    assert "priority" in run_action

    preflight = result["preflight"]
    assert preflight["has_mesh"] is False
    assert preflight["has_solver_settings"] is False
    assert preflight["has_load_case"] is False
    assert preflight["has_input_deck"] is False
    assert len(preflight["missing_items"]) >= 4


def _hide_calculix(monkeypatch) -> None:
    """Make every ccx discovery route come up empty, so "solver unavailable" is real.

    The resolver tries AIENG_CCX_CMD, a sibling conda env (activation or interpreter prefix) and
    PATH; a configured dev machine or the real-ccx lane satisfies at least one.
    """
    for var in ("CONDA_EXE", "CONDA_PREFIX", "CONDA_ROOT", "AIENG_CCX_CMD"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("app.runtime_tool_registry._interpreter_conda_root", lambda: None)
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which",
        lambda name, *a, **k: None if "ccx" in str(name).lower() else real_which(name, *a, **k),
    )


def test_prepare_solver_run_blocked_reason_codes_are_stable(tmp_path: Path, monkeypatch) -> None:
    """cae.prepare_solver_run exposes stable blocked_reason_codes and preserves prose fields."""
    # ccx resolution auto-discovers a sibling conda env, so a configured dev
    # machine really does have a solver. Clear the conda hints to assert the
    # 'solver unavailable' preflight deterministically — and the explicit
    # override, which the real-ccx lane exports for the whole run.
    _hide_calculix(monkeypatch)
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-codes"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path, mesh=False, solver_settings=False, load_case=False, input_deck=False)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    with patch("app.main.shutil.which", return_value=None):
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["ready_to_run"] is False

    # Top-level codes mirror the preflight blockers.
    codes = set(result["blocked_reason_codes"])
    assert "missing_mesh" in codes
    assert "missing_analysis_type" in codes
    assert "missing_solver" in codes
    assert "missing_loads" in codes
    assert "deck_not_prepared" in codes
    assert "solver_unavailable" in codes
    detail_codes = {item["code"] for item in result["blocked_reason_code_details"]}
    assert codes == detail_codes
    assert result["preflight"]["blocked_reason_code_details"] == result["blocked_reason_code_details"]
    assert any(
        item["code"] == "solver_unavailable" and "AIENG_CCX_CMD" in item["recommended_action"]
        for item in result["blocked_reason_code_details"]
    )

    # The blocked cae.run_solver action carries approval + technical codes.
    run_action = next(a for a in result["next_actions"] if a["tool"] == "cae.run_solver")
    assert run_action["available_now"] is False
    action_codes = set(run_action["blocked_reason_codes"])
    assert "approval_required" in action_codes
    assert "missing_mesh" in action_codes
    assert "deck_not_prepared" in action_codes
    assert {item["code"] for item in run_action["blocked_reason_code_details"]} == action_codes

    # Human-readable fields are still present.
    assert run_action["blocked_reason"]
    assert result["preflight"]["missing_items"]


def test_prepare_solver_run_next_actions_resolve_blocker_codes(tmp_path: Path, monkeypatch) -> None:
    """Repair recommendations identify which stable blocked_reason_codes they address."""
    # ccx resolution auto-discovers a sibling conda env, so a configured dev
    # machine really does have a solver. Clear the conda hints to assert the
    # 'solver unavailable' preflight deterministically — and the explicit
    # override, which the real-ccx lane exports for the whole run.
    _hide_calculix(monkeypatch)
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-code-remediation"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path, mesh=False, solver_settings=False, load_case=False, input_deck=False)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    with patch("app.main.shutil.which", return_value=None):
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id, "run_id": "run_001", "load_case_id": "load_case_001"},
        })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    actions = result["next_actions"]

    mesh_action = next(a for a in actions if a["tool"] == "cae.write_mesh_handoff")
    settings_action = next(
        a for a in actions
        if a["tool"] == "cae.apply_setup_patch"
        and "simulation/solver_settings.json" in json.dumps(a["input"])
    )
    deck_action = next(a for a in actions if a["tool"] == "cae.generate_solver_input")
    solver_env_action = next(a for a in actions if a["tool"] == "")

    assert mesh_action["resolves_blocked_reason_codes"] == ["missing_mesh"]
    assert mesh_action["resolves_blocked_reason_code_details"][0]["label"] == "Missing mesh"
    assert set(settings_action["resolves_blocked_reason_codes"]) == {"missing_analysis_type", "missing_solver"}
    assert deck_action["resolves_blocked_reason_codes"] == ["deck_not_prepared"]
    assert solver_env_action["resolves_blocked_reason_codes"] == ["solver_unavailable"]
    assert solver_env_action["resolves_blocked_reason_code_details"][0]["recommended_action"]
    assert set(result["blocked_reason_codes"]) >= {
        "missing_mesh",
        "missing_analysis_type",
        "missing_solver",
        "deck_not_prepared",
        "solver_unavailable",
    }


def test_prepare_solver_run_accepts_legacy_top_level_mesh(tmp_path: Path) -> None:
    """Back-compat: legacy packages with simulation/mesh.inp still satisfy mesh readiness."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-legacy-mesh"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path, mesh=False, solver_settings=True, load_case=True, input_deck=True)
    with zipfile.ZipFile(pkg_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("simulation/mesh.inp", "*NODE\n1,0,0,0\n*ELEMENT, TYPE=C3D4, ELSET=EALL\n")
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["ccx"], "found")):
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })

    assert resp.status_code == 200
    preflight = resp.json()["tool_results"][0]["output"]["preflight"]
    assert preflight["has_mesh"] is True
    assert preflight["mesh_artifact_path"] == "simulation/mesh.inp"


@pytest.mark.parametrize("case", ["legacy", "swapped_legacy", "changed_step", "changed_mesh", "linked"])
def test_prepare_solver_run_static_mesh_proof(tmp_path: Path, monkeypatch, case: str) -> None:
    from hashlib import sha256

    from app import runtime, runtime_tool_registry, simulation_runner

    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (["ccx"], "stub"))
    project = save_project(settings, {**default_project("beam"), "aieng_file": "beam.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / "beam.aieng"
    root = Path(__file__).resolve().parents[3]
    shutil.copyfile(root / "docs/assets/cantilever/beam.aieng", package)
    setup = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "left",
        "load": {"at": "right", "force_n": 100, "direction": "-Z"},
    })
    assert setup["status"] == "ok", setup

    step = "geometry/generated.step"
    mesh = "simulation/mesh/mesh.inp"
    metadata = "simulation/mesh/mesh_metadata.json"
    changes = {}
    with zipfile.ZipFile(package) as archive:
        meta = json.loads(archive.read(metadata))
        assert "step_sha256" not in meta and "mesh_sha256" not in meta
        if case not in ("legacy", "swapped_legacy"):
            meta["step_sha256"] = sha256(archive.read(step)).hexdigest()
            meta["mesh_sha256"] = sha256(archive.read(mesh)).hexdigest()
            changes[metadata] = json.dumps(meta).encode()
        if case == "changed_mesh":
            changes[mesh] = archive.read(mesh) + b"\n"
        if case in ("swapped_legacy", "changed_step"):
            changes[step] = (root / "aieng/examples/bracket.step").read_bytes()
    if changes:
        simulation_runner._write_members_to_package(package, changes)

    plan = runtime.invoke_tool("cae.prepare_solver_run", {"project_id": pid, "run_id": "fresh"})
    assert plan["ok"] and not plan["ready_to_run"]
    calls = plan["recommended_next_calls"]
    if case == "linked":
        assert calls[0]["tool"] == "cae.generate_solver_input"
        return

    forbidden = {"cae.generate_solver_input", "cae.run_solver"}
    # Without the optional CAD kernel, topology cannot clear a legacy mesh for remeshing.
    from importlib.util import find_spec

    if case in ("swapped_legacy", "changed_step") or (case == "legacy" and find_spec("OCP") is None):
        assert "geometry_review_required" in plan["blocked_reason_codes"]
        forbidden.add("cae.generate_mesh")
        advice = str(plan["preflight"]["missing_items"]).lower()
        assert "geometry" in advice or "step" in advice
        assert "rebind" in advice or ("load" in advice and "support" in advice)
    else:
        assert calls[0]["tool"] == "cae.generate_mesh"
        assert calls[0]["input"]["mesh_size_mm"] == meta["target_size_mm"]
    assert not forbidden.intersection(call["tool"] for call in calls)
    assert not forbidden.intersection(a["tool"] for a in plan["next_actions"] if a["available_now"])


def test_prepare_solver_run_ready_to_run_false_when_ccx_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    """cae.prepare_solver_run returns ready_to_run=false when ccx is unavailable.

    Nulling shutil.which is not enough on a dev machine: resolution also
    auto-discovers ccx in a sibling conda env, so the conda hints must be
    cleared for this to be a genuine "no ccx anywhere" simulation.
    """
    from unittest.mock import patch

    _hide_calculix(monkeypatch)
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-noccx"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    # Package with all artifacts present except ccx
    _make_preflight_package(pkg_path, mesh=True, solver_settings=True, load_case=True, input_deck=True)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    # Patch shutil.which to simulate ccx not found
    with patch("app.main.shutil.which", return_value=None):
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["ready_to_run"] is False
    assert result["preflight"]["ccx_available"] is False
    assert any("ccx" in item.lower() for item in result["preflight"]["missing_items"])


def test_prepare_solver_run_planned_artifacts_include_frd_and_summaries(tmp_path: Path) -> None:
    """planned_artifacts include FRD, computed_metrics, and result summaries when requested."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-artifacts"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "run_id": "run_001",
            "extract_results": True,
            "refresh_summary": True,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True

    paths = [a["path"] for a in result["planned_artifacts"]]
    assert any("result.frd" in p for p in paths)
    assert any("computed_metrics.json" in p for p in paths)
    assert any("result_summary.json" in p for p in paths)
    assert any("evidence_index.json" in p for p in paths)
    assert any("postprocessing_summary.md" in p for p in paths)


def test_prepare_solver_run_always_has_approval_and_no_execution(tmp_path: Path) -> None:
    """requires_approval is always true and solver_execution_performed is always false."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-contracts"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["requires_approval"] is True
    assert result["solver_execution_performed"] is False
    assert any("No solver execution" in w for w in result["warnings"])


def test_prepare_solver_run_tool_registered_in_introspection(tmp_path: Path) -> None:
    """cae.prepare_solver_run appears in /api/runtime/tools introspection."""
    from app.main import create_app
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    resp = client.get("/api/runtime/tools")
    assert resp.status_code == 200
    tools = resp.json()
    names = [t["name"] for t in tools]
    assert "cae.prepare_solver_run" in names


def test_prepare_solver_run_no_solver_subprocess(tmp_path: Path) -> None:
    """cae.prepare_solver_run never invokes a subprocess (no solver execution)."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-nosub"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    mock_run = MagicMock()
    mock_popen = MagicMock()
    with patch("subprocess.run", mock_run), patch("subprocess.Popen", mock_popen):
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })

    assert resp.status_code == 200
    mock_run.assert_not_called()
    mock_popen.assert_not_called()


def test_missing_mesh_recommends_meshing_the_step_the_package_has(tmp_path: Path) -> None:
    from app import runtime
    from app.main import create_app, default_project, project_dir, save_project

    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    project = save_project(settings, default_project("preflight-step"))
    package = project_dir(settings, project["id"]) / "preflight.aieng"
    _make_preflight_package(package, mesh=False)
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/generated.step", "ISO-10303-21;")
    save_project(settings, {**project, "aieng_file": "preflight.aieng"})

    result = runtime.invoke_tool("cae.prepare_solver_run", {"project_id": project["id"]})
    (mesh,) = [call for call in result["recommended_next_calls"]
               if "missing_mesh" in call.get("resolves_blocked_reason_codes", [])]
    assert (mesh["tool"], mesh["input"]) == ("cae.generate_mesh", {"project_id": project["id"]})


def test_a_missing_setup_asks_for_the_users_load_and_invents_none(tmp_path: Path) -> None:
    from app import runtime

    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    project = save_project(settings, {**default_project("no-setup"), "aieng_file": "beam.aieng"})
    package = project_dir(settings, project["id"]) / "beam.aieng"
    root = Path(__file__).resolve().parents[3]
    with zipfile.ZipFile(root / "docs/assets/cantilever/beam.aieng") as source, \
            zipfile.ZipFile(package, "w") as target:
        for name in source.namelist():
            if name.startswith("geometry/") or name == "manifest.json":
                target.writestr(name, source.read(name))

    def plan() -> dict[str, Any]:
        return runtime.invoke_tool("cae.prepare_solver_run", {"project_id": project["id"]})

    calls = plan()["recommended_next_calls"]
    assert "cae.apply_setup_patch" not in [call["tool"] for call in calls]
    (setup,) = [call for call in calls if call["tool"] == "cae.setup_static"]
    assert setup["input"] == {"project_id": project["id"]}
    assert setup["missing_input"] == ["material", "fix", "load"]
    assert setup["available_now"] is False

    # Followed literally, the call is refused; with the user's words it completes the setup.
    assert runtime.invoke_tool(setup["tool"], setup["input"])["status"] == "error"
    done = runtime.invoke_tool(setup["tool"], {
        **setup["input"], "material": "Al6061-T6", "fix": "left",
        "load": {"at": "right", "force_n": 100, "direction": "-Z"}})
    assert done["status"] == "ok", done
    after = plan()
    assert not set(after["blocked_reason_codes"]) & set(setup["resolves_blocked_reason_codes"])
    assert "cae.setup_static" not in [call["tool"] for call in after["recommended_next_calls"]]


def test_prepare_solver_run_recommended_next_calls(tmp_path: Path, monkeypatch) -> None:
    """cae.prepare_solver_run returns actionable next-call recommendations for missing artifacts."""
    # ccx resolution auto-discovers a sibling conda env, so a configured dev
    # machine really does have a solver. Clear the conda hints to assert the
    # 'solver unavailable' preflight deterministically — and the explicit
    # override, which the real-ccx lane exports for the whole run.
    _hide_calculix(monkeypatch)
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-recs"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(
        pkg_path,
        mesh=False,
        solver_settings=False,
        load_case=False,
        input_deck=False,
    )
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "run_id": "run_001", "load_case_id": "load_case_001"},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert "recommended_next_calls" in result

    recs = result["recommended_next_calls"]
    tools = [r["tool"] for r in recs]
    assert "cae.write_mesh_handoff" in tools
    assert "cae.apply_setup_patch" in tools
    assert "cae.generate_solver_input" in tools

    # ccx is unavailable in this environment, so a non-tool environment action is present
    env_recs = [r for r in recs if r.get("tool") is None]
    assert env_recs
    assert any("ccx" in r["action"].lower() or "calculix" in r["action"].lower() for r in env_recs)

    # Solver run is NOT recommended until everything is present
    assert "cae.run_solver" not in tools


@pytest.mark.parametrize("artifact", ["solver_run.json", "solver_log.txt", "outputs/result.frd", "outputs/result.dat"])
def test_prepare_solver_run_preserves_used_run(tmp_path, monkeypatch, artifact):
    from app import runtime, runtime_tool_registry

    create_app(_make_patch_settings(tmp_path))
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (["fake"], "stub"))
    pkg = tmp_path / "used.aieng"
    _make_preflight_package(pkg, input_deck=True)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr(f"simulation/runs/run_001/{artifact}", "{}")

    before = pkg.read_bytes()
    result = runtime.invoke_tool("cae.prepare_solver_run", {"package_path": str(pkg)})
    assert pkg.read_bytes() == before
    assert not result["ready_to_run"] and not result["preflight"]["stale_deck"]
    assert result["blocked_reason_codes"] == ["run_already_used"]
    assert result["receipt"]["status"] == "warning" and result["requires_approval"]
    for calls in (result["recommended_next_calls"], result["next_actions"], result["receipt"]["next_actions"]):
        call, = calls
        assert call["tool"] == "cae.generate_solver_input"
        assert call["input"] == {"package_path": str(pkg), "run_id": "run_002"}


def test_prepare_solver_run_redirects_used_run_to_verified_input(tmp_path, monkeypatch):
    from hashlib import sha256

    from aieng.simulation import deck_generator as dg
    from app import runtime, runtime_tool_registry, simulation_runner as sr

    create_app(_make_patch_settings(tmp_path))
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (["fake"], "stub"))
    pkg = tmp_path / "used.aieng"
    _make_preflight_package(pkg, input_deck=True)
    with zipfile.ZipFile(pkg) as zf:
        setup = dg._setup_sha256(zf)
        mesh = zf.read("simulation/mesh/mesh.inp")
    member = "simulation/runs/run_002/solver_input.inp"
    entry = {"solver_input": member, "deck_provenance": "simulation/runs/run_002/deck_provenance.json"}
    hashes = {"step_sha256": sha256(b"step").hexdigest(), "mesh_sha256": sha256(mesh).hexdigest()}
    sr._write_members_to_package(pkg, {
        "simulation/runs/run_001/solver_run.json": b'{"state":"completed","solved":true}',
        "geometry/normalized.step": b"step",
        dg.MESH_METADATA_PATH: json.dumps(dict(hashes, generator="gmsh", geometry_revision=0)).encode(),
        "manifest.json": json.dumps({"resources": {"simulation": {"runs": {"run_002": entry}}}}).encode(),
        member: b"deck",
        entry["deck_provenance"]: json.dumps({
            "solver_input": member, "run_id": "run_002", "geometry_revision": 0, "setup_sha256": setup,
            "geometry_link": dict(hashes, solver_input_sha256=sha256(b"deck").hexdigest()),
        }).encode(),
    })
    tool = "cae.prepare_solver_run"
    args = {"package_path": str(pkg)}
    result = runtime.invoke_tool(tool, args)
    assert result["run_id"] == "run_001" and not result["ready_to_run"]
    for calls in (result["recommended_next_calls"], result["next_actions"], result["receipt"]["next_actions"]):
        call, = calls
        assert call["tool"] == tool and call["input"]["run_id"] == "run_002"
        assert "generate_solver_input" not in json.dumps(call)
    fresh = runtime.invoke_tool(tool, call["input"])
    assert fresh["ready_to_run"] and fresh["requires_approval"]
    conflict = runtime.invoke_tool(tool, {**args, "run_id": "run_001", "input_deck_path": member})
    assert not conflict["ready_to_run"] and "run_id_conflict" in str(conflict["preflight"]["missing_items"])
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (None, "missing"))
    unavailable = runtime.invoke_tool(tool, args)
    assert "solver_unavailable" in unavailable["blocked_reason_codes"]
    assert unavailable["recommended_next_calls"][0]["tool"] == tool
    sr._write_members_to_package(pkg, {member: b"changed"})
    fallback = runtime.invoke_tool(tool, args)["recommended_next_calls"][0]
    assert fallback["tool"] == "cae.generate_solver_input" and fallback["input"]["run_id"] == "run_003"


@pytest.mark.parametrize("case", [
    "warned", "normal", "other_mesh", "changed_bytes", "legacy", "bad_hash",
    "changed_deck", "used", "missing_quality",
])
def test_prepare_solver_run_linked_quality(tmp_path, monkeypatch, case):
    from hashlib import sha256
    from unittest.mock import patch

    from app import runtime, runtime_tool_registry, simulation_runner as sr

    monkeypatch.setattr(runtime_tool_registry, "_resolve_ccx_cmd", lambda: None)
    create_app(_make_patch_settings(tmp_path))
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (["fake"], "stub"))
    pkg = tmp_path / "quality.aieng"
    _make_preflight_package(pkg, mesh=False)
    mesh = (
        b"*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n5,.3,0,0\n6,.5,.5,0\n"
        b"7,0,.5,0\n8,0,0,.5\n9,.5,0,.5\n10,0,.5,.5\n"
        b"*ELEMENT, TYPE=C3D10, ELSET=EALL\n1,1,2,3,4,5,6,7,8,9,10\n"
    )
    deck = mesh + b"*STEP\n*STATIC\n*END STEP\n"
    prefix = "simulation/runs/run_001/"
    member = prefix + "solver_input.inp"
    hashes = {"mesh_sha256": sha256(mesh).hexdigest(), "step_sha256": sha256(b"step").hexdigest()}
    link = dict(hashes, solver_input_sha256=sha256(deck).hexdigest())
    if case == "other_mesh":
        link["mesh_sha256"] = sha256(b"old mesh").hexdigest()
    elif case == "legacy":
        del link["mesh_sha256"]
    elif case == "bad_hash":
        link["mesh_sha256"] = "z" * 64
    findings = [
        {"code": "near_singular_c3d10", "severity": "warning", "count": 1, "message": "untrusted"},
        {"code": "poor_tetrahedra", "severity": "warning", "count": 1},
        {"code": "untrusted", "severity": "warning"},
    ]
    quality = {"verdict": "ok", "findings": []} if case == "normal" else {"verdict": "warning", "findings": findings}
    meta = dict(hashes, generator="gmsh", geometry_revision=0, element_type="C3D10", element_count=1, quality=quality)
    if case == "missing_quality":
        del meta["quality"]
    members = {
        "geometry/normalized.step": b"step",
        sr.CANONICAL_MESH_INP_PATH: mesh.replace(b"2,1,0,0", b"2,2,0,0") if case == "changed_bytes" else mesh,
        sr.MESH_METADATA_PATH: json.dumps(meta).encode(),
        member: deck + (b"\n" if case == "changed_deck" else b""),
        prefix + "deck_provenance.json": json.dumps({
            "solver_input": member, "run_id": "run_001", "geometry_revision": 0, "geometry_link": link,
        }).encode(),
    }
    if case == "used":
        members[prefix + "solver_run.json"] = b"{}"
    sr._write_members_to_package(pkg, members)
    args = {"package_path": str(pkg), "run_id": "run_001", "input_deck_path": member}
    before = pkg.read_bytes()
    result = runtime.invoke_tool("cae.prepare_solver_run", args)
    stale = case in ("other_mesh", "changed_bytes")
    assert result["preflight"]["stale_deck"] == stale
    assert result["ready_to_run"] == (not stale and case != "used")
    if case == "other_mesh":
        call, = result["recommended_next_calls"]
        assert call["tool"] == "cae.generate_solver_input" and call["input"]["run_id"] == "run_002"
    if case != "used":
        with patch("subprocess.run") as launch:
            refusal = runtime.invoke_tool("cae.run_solver", args)
            launch.assert_not_called()
        assert refusal["code"] == ("stale_deck" if stale else "solver_not_found")
        assert not refusal["solver_execution_performed"]
    assert pkg.read_bytes() == before
    assert result["preflight"]["deck_geometry_revision"] == 0
    assert result["requires_approval"] and not result["solver_execution_performed"]
    warnings = " ".join(result["warnings"])
    assert "untrusted" not in warnings
    for code in ("near_singular_c3d10", "poor_tetrahedra"):
        if case == "warned":
            assert f"{code} (1)" in warnings
        else:
            assert code not in warnings


def test_prepare_solver_run_recommends_run_solver_when_ready(tmp_path: Path) -> None:
    """When all artifacts are present and ccx is available, the final recommendation is cae.run_solver."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-ready"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_preflight_package(pkg_path, mesh=True, solver_settings=True, load_case=True, input_deck=True)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")):
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id, "run_id": "run_001", "load_case_id": "load_case_001"},
        })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["ready_to_run"] is True

    run_recs = [r for r in result["recommended_next_calls"] if r.get("tool") == "cae.run_solver"]
    assert len(run_recs) == 1
    assert run_recs[0].get("requires_approval") is True
    from app.agent_autopilot.agentic_approval import scope_eligible

    run_action = next(a for a in result["next_actions"] if a["tool"] == "cae.run_solver")
    for call in (run_recs[0], run_action):
        assert call["input"]["input_deck_path"] == "simulation/runs/run_001/solver_input.inp"
        assert call["input"]["overwrite"] is False
        assert scope_eligible(call["tool"], call["input"], project_id)


def test_prepare_solver_run_partial_readiness_recommends_only_missing_items(tmp_path: Path) -> None:
    """Partial readiness produces targeted recommendations for exactly the missing items."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-partial"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    # Mesh + load case present; solver settings + input deck missing.
    _make_preflight_package(pkg_path, mesh=True, solver_settings=False, load_case=True, input_deck=False)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "run_id": "run_001", "load_case_id": "load_case_001"},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["ready_to_run"] is False

    preflight = result["preflight"]
    assert preflight["has_mesh"] is True
    assert preflight["has_solver_settings"] is False
    assert preflight["has_load_case"] is True
    assert preflight["has_input_deck"] is False

    recs = result["recommended_next_calls"]
    tools = [r["tool"] for r in recs]
    assert "cae.write_mesh_handoff" not in tools
    assert "cae.apply_setup_patch" in tools
    assert "cae.generate_solver_input" in tools
    assert "cae.run_solver" not in tools


def _make_ai_preprocessing_package(pkg_path: Path) -> None:
    """Create a minimal .aieng package usable by ai_preprocessing tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    topology: dict[str, Any] = {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 10.0]},
            {"id": "face_001", "type": "face", "surface_type": "plane", "area": 5000.0, "normal": [0.0, 0.0, -1.0], "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 0.0], "body_id": "body_001"},
            {"id": "face_002", "type": "face", "surface_type": "plane", "area": 5000.0, "normal": [0.0, 0.0, 1.0], "bounding_box": [0.0, 0.0, 10.0, 100.0, 50.0, 10.0], "body_id": "body_001"},
        ],
    }
    feature_graph: dict[str, Any] = {
        "features": [
            {"id": "feat_base_001", "type": "base_plate", "name": "Main plate", "geometry_refs": {"faces": ["face_001", "face_002"]}, "parameters": {"length_mm": 100.0, "width_mm": 50.0, "thickness_mm": 10.0}},
        ]
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/topology_map.json", json.dumps(topology))
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))


def test_runtime_tool_ai_preprocessing_run_writes_setup(tmp_path: Path) -> None:
    """ai_preprocessing.run_ai_preprocessing can be invoked directly and writes the CAE setup."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("ai-preprocessing-runtime"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "model.aieng"
    _make_ai_preprocessing_package(pkg_path)
    project["aieng_file"] = "model.aieng"
    save_project(settings, project)

    mock_response = {
        "material": "Al6061-T6",
        "material_reason": "typical bracket material",
        "boundary_conditions": [
            {"id": "bc_001", "target_feature_id": "feat_base_001", "target_face_ids": ["face_001"], "target_description": "Bottom face", "type": "fixed", "reason": "fixed base"},
        ],
        "loads": [
            {"id": "load_001", "target_feature_id": "feat_base_001", "target_face_ids": ["face_002"], "target_description": "Top face", "type": "force", "value_n": 500.0, "direction": [0.0, 0.0, -1.0], "reason": "downward load"},
        ],
        "mesh": {"target_size_mm": 2.5, "refinement_note": "", "reason": "medium"},
        "analysis_type": "static_structural",
        "assumptions": [],
        "warnings": [],
    }

    with patch("app.ai_preprocessing.call_claude_for_fea_setup", return_value=mock_response):
        resp = client.post("/api/agent/invoke-tool", json={
            "tool": "ai_preprocessing.run_ai_preprocessing",
            "input": {
                "project_id": project_id,
                "task_description": "Plate fixed on bottom, 500 N downward on top",
            },
        })

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["tool"] == "ai_preprocessing.run_ai_preprocessing"
    assert "simulation/setup.yaml" in data["written_artifacts"]
    assert "simulation/cae_mapping.json" in data["written_artifacts"]

    with zipfile.ZipFile(pkg_path, "r") as zf:
        setup = yaml.safe_load(zf.read("simulation/setup.yaml"))
        assert setup["material_name"] == "Al6061-T6"
        mapping = json.loads(zf.read("simulation/cae_mapping.json"))
        assert mapping["ai_generated"] is True


def test_prepare_solver_run_stale_topology_recommends_ai_preprocessing(tmp_path: Path) -> None:
    """When CAE face references are stale, cae.prepare_solver_run recommends ai_preprocessing.run_ai_preprocessing."""
    from app import blocked_reason_codes as _blocked_reason_codes
    from app.main import create_app, default_project, project_dir, save_project
    from app.project_io import compute_topology_hash
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    topology: dict[str, Any] = {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 10.0]},
            {"id": "face_001", "type": "face", "surface_type": "plane", "area": 5000.0, "normal": [0.0, 0.0, -1.0], "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 0.0], "body_id": "body_001"},
            {"id": "face_002", "type": "face", "surface_type": "plane", "area": 5000.0, "normal": [0.0, 0.0, 1.0], "bounding_box": [0.0, 0.0, 10.0, 100.0, 50.0, 10.0], "body_id": "body_001"},
        ],
    }
    stale_hash = "deadbeef"
    current_hash = compute_topology_hash(topology)
    assert stale_hash != current_hash

    project = save_project(settings, default_project("preflight-stale-topology"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_canonical_cae_package(
        pkg_path,
        mesh=True,
        solver_settings=True,
        topology=topology,
        setup_yaml={
            "topology_hash": stale_hash,
            "loads": [{"id": "load_001", "type": "force", "target_feature": "feat_top", "value": 500.0}],
            "boundary_conditions": [{"id": "bc_001", "type": "fixed", "target_feature": "feat_base"}],
        },
        cae_mapping={
            "topology_hash": stale_hash,
            "mappings": [
                {"cae_entity": "LOAD_TOP", "maps_to": {"feature_id": "feat_top", "role": "load_application"}, "face_ids": ["face_002"]},
                {"cae_entity": "FIXED_BASE", "maps_to": {"feature_id": "feat_base", "role": "fixed_support"}, "face_ids": ["face_001"]},
            ],
        },
        input_deck=True,
    )
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "run_id": "run_001", "load_case_id": "load_case_001"},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["preflight"]["topology_references_valid"] is False
    assert result["preflight"]["references_reverified"] is False
    assert result["preflight"]["reverification_note"] is None

    recs = result["recommended_next_calls"]
    ai_rec = next((r for r in recs if r.get("tool") == "ai_preprocessing.run_ai_preprocessing"), None)
    assert ai_rec is not None, "expected ai_preprocessing.run_ai_preprocessing recommendation for stale topology"
    assert ai_rec["input"]["project_id"] == project_id
    assert _blocked_reason_codes.STALE_TOPOLOGY_REFERENCE in ai_rec.get("resolves_blocked_reason_codes", [])


def _plane(normal: list[Any]) -> dict[str, Any]:
    return {"surface_type": "plane", "normal": normal}


_UP = _plane([0, 0, 1])


@pytest.mark.parametrize("hash_status, signature, observed, outcome", [
    pytest.param("ok", _UP, _UP, "verified", id="unchanged"),
    pytest.param("mismatch", _UP, _UP, "verified", id="resized"),
    pytest.param("mismatch", _UP, _plane([0, 0, -1]), "changed", id="reversed"),
    pytest.param("mismatch", _plane([0, 0, 0.1]), _UP, "verified", id="scaled-aligned"),
    pytest.param("mismatch", _UP, _plane([3, 0, 1]), "changed", id="scaled-oblique"),
    pytest.param("missing_hash", _UP, _UP, "verified", id="stale-without-hash"),
    pytest.param("missing_hash", _UP, {"surface_type": "plane"}, "unknown", id="missing-current-normal"),
    pytest.param("mismatch", {"surface_type": "plane"}, _UP, "unknown", id="missing-bound-normal"),
    pytest.param("mismatch", _UP, _plane([0, None, 1]), "unknown", id="null-component"),
    pytest.param("mismatch", _plane([0, 0, True]), _UP, "unknown", id="boolean-component"),
    pytest.param("mismatch", _plane([0, 0, float("inf")]), _UP, "unknown", id="nonfinite"),
    pytest.param("mismatch", _UP, _plane([0, 0, 0]), "unknown", id="zero-vector"),
    pytest.param("mismatch", {}, _UP, "unknown", id="empty-signature"),
    pytest.param("mismatch", {"surface_type": " "}, _UP, "unknown", id="blank-surface"),
    pytest.param("mismatch", _UP, {"normal": [0, 0, 1]}, "unknown", id="missing-current-surface"),
])
def test_prepare_solver_run_face_reverification(
    tmp_path: Path, monkeypatch, hash_status: str, signature: dict[str, Any],
    observed: dict[str, Any], outcome: str,
) -> None:
    from app.blocked_reason_codes import STALE_TOPOLOGY_REFERENCE
    from app.project_io import compute_topology_hash, validate_cae_topology_references

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("preflight-face"))
    project_id = project["id"]
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)
    pkg = project_dir(settings, project_id) / "preflight.aieng"
    area = 100 if hash_status == "ok" else 160
    bound = {"id": "face_001", "type": "face", "area": 100, **_UP}
    base = {"id": "face_002", "type": "face", **_plane([0, 0, -1])}
    current = {"id": "face_001", "type": "face", "area": area, **observed}
    stale = hash_status == "missing_hash"
    binding = {"stale": True} if stale else {"topology_hash": compute_topology_hash({"entities": [bound, base]})}
    _make_canonical_cae_package(
        pkg, input_deck=True, topology={"entities": [current, base]},
        parsed_loads={"loads": [{"type": "force", "target": "top", "dof": 3, "value": 500}]},
        parsed_bcs={"boundary_conditions": [{"type": "fixed", "target": "base"}]},
        cae_mapping={
            **binding,
            "mappings": [
                {"cae_entity": "top", "face_ids": ["face_001"],
                 "face_signatures": {"face_001": signature}},
                {"cae_entity": "base", "face_ids": ["face_002"],
                 "face_signatures": {"face_002": {"surface_type": "plane", "normal": [0, 0, -1]}}},
            ],
        },
    )
    before = pkg.read_bytes()
    verdict = validate_cae_topology_references(pkg)
    monkeypatch.setattr("app.runtime_tool_registry.resolve_ccx_command", lambda: (["ccx"], "stubbed"))
    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run", "project_id": project_id,
        "tool_input": {"project_id": project_id, "run_id": "run_001"},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    preflight = result["preflight"]
    reverified = outcome == "verified"
    assert preflight["hash_status"] == hash_status
    assert preflight["cae_mapping_stale"] is stale
    assert preflight["references_reverified"] is reverified
    assert bool(verdict["face_character_mismatches"]) is (outcome == "changed")
    assert preflight["reverification_note"] == verdict.get("reverification_note")
    if hash_status != "ok" and reverified:
        assert preflight["reverification_note"] in result["warnings"]
    else:
        assert preflight["reverification_note"] is None
    assert preflight["topology_references_valid"] is reverified
    assert result["ready_to_run"] is reverified, preflight["missing_items"]
    assert (STALE_TOPOLOGY_REFERENCE in result["blocked_reason_codes"]) is not reverified
    assert f"{area:.1f} mm²" in " ".join(result["setup_description"])
    assert pkg.read_bytes() == before


def test_prepare_solver_run_external_input_deck_bypasses_package_deck_check(tmp_path: Path) -> None:
    """An externally-supplied input_deck_path satisfies the input deck check even when the package has no deck."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-external-deck"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    # Everything present except the in-package input deck.
    _make_preflight_package(pkg_path, mesh=True, solver_settings=True, load_case=True, input_deck=False)
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    external_deck = tmp_path / "external_solver_input.inp"
    external_deck.write_text("** external CalculiX deck\n", encoding="utf-8")

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "run_id": "run_001",
            "load_case_id": "load_case_001",
            "input_deck_path": str(external_deck),
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["preflight"]["has_input_deck"] is True

    # Missing items should no longer mention the input deck.
    missing_items = result["preflight"]["missing_items"]
    assert not any("solver_input.inp" in item for item in missing_items)


def _make_canonical_cae_package(
    pkg_path: Path,
    *,
    mesh: bool = True,
    solver_settings: bool = True,
    setup_yaml: dict[str, Any] | None = None,
    cae_mapping: dict[str, Any] | None = None,
    parsed_loads: dict[str, Any] | None = None,
    parsed_bcs: dict[str, Any] | None = None,
    topology: dict[str, Any] | None = None,
    input_deck: bool = False,
    run_id: str = "run_001",
    load_case_id: str = "load_case_001",
) -> None:
    """Build a .aieng package using canonical CAE setup sources."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "canonical-cae-test", "resources": {}}))
        if topology:
            zf.writestr("geometry/topology_map.json", json.dumps(topology))
        if mesh:
            zf.writestr("simulation/mesh/mesh.inp", "*NODE\n1,0,0,0\n*ELEMENT, TYPE=C3D4, ELSET=EALL\n")
            zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({"elements": 10, "nodes": 5}))
        if solver_settings:
            zf.writestr("simulation/solver_settings.json", json.dumps({"solver": "CalculiX", "analysis_type": "linear_static"}))
        if setup_yaml is not None:
            zf.writestr("simulation/setup.yaml", yaml.dump(setup_yaml))
        if cae_mapping is not None:
            zf.writestr("simulation/cae_mapping.json", json.dumps(cae_mapping))
        if parsed_loads is not None:
            zf.writestr("simulation/cae_imports/parsed_loads.json", json.dumps(parsed_loads))
        if parsed_bcs is not None:
            zf.writestr("simulation/cae_imports/parsed_boundary_conditions.json", json.dumps(parsed_bcs))
        if input_deck:
            zf.writestr(f"simulation/runs/{run_id}/solver_input.inp", "** CalculiX input deck placeholder\n")


def test_prepare_solver_run_detects_setup_yaml_loads_and_constraints(tmp_path: Path) -> None:
    """cae.prepare_solver_run treats simulation/setup.yaml loads/BCs as a valid load case."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-setup-yaml"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_canonical_cae_package(
        pkg_path,
        setup_yaml={
            "loads": [{"id": "load_001", "type": "force", "target_feature": "top", "value": 500.0}],
            "boundary_conditions": [{"id": "bc_001", "type": "fixed", "target_feature": "base"}],
        },
        cae_mapping={
            "mappings": [
                {"cae_entity": "top_nset", "maps_to": {"feature_id": "top"}, "face_ids": ["face_001"]},
                {"cae_entity": "base_nset", "maps_to": {"feature_id": "base"}, "face_ids": ["face_002"]},
            ]
        },
        topology={"entities": [
            {"id": "face_001", "type": "face", "bounding_box": [0, 0, 10, 10, 10, 10]},
            {"id": "face_002", "type": "face", "bounding_box": [0, 0, 0, 10, 10, 0]},
        ]},
    )
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    preflight = result["preflight"]
    assert preflight["has_load_case"] is True
    assert preflight["has_setup_yaml"] is True
    assert preflight["has_legacy_load_case"] is False
    assert preflight["nset_binding_valid"] is True
    assert "simulation/setup.yaml" not in " ".join(preflight["missing_items"])
    assert "loads/boundary_conditions" not in " ".join(preflight["missing_items"])


def test_prepare_solver_run_detects_parsed_loads_and_bcs(tmp_path: Path) -> None:
    """cae.prepare_solver_run treats simulation/cae_imports/parsed_*.json as valid load cases."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-parsed"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_canonical_cae_package(
        pkg_path,
        parsed_loads={"loads": [{"id": "load_001", "type": "force", "target": "top_nset", "dof": 2, "value": 500.0}]},
        parsed_bcs={"boundary_conditions": [{"id": "bc_001", "type": "fixed", "target": "base_nset"}]},
        cae_mapping={
            "mappings": [
                {"cae_entity": "top_nset", "maps_to": {"feature_id": "top"}, "face_ids": ["face_001"]},
                {"cae_entity": "base_nset", "maps_to": {"feature_id": "base"}, "face_ids": ["face_002"]},
            ]
        },
        topology={"entities": [
            {"id": "face_001", "type": "face", "bounding_box": [0, 0, 10, 10, 10, 10]},
            {"id": "face_002", "type": "face", "bounding_box": [0, 0, 0, 10, 10, 0]},
        ]},
    )
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    preflight = result["preflight"]
    assert preflight["has_load_case"] is True
    assert preflight["has_parsed_loads"] is True
    assert preflight["has_parsed_bcs"] is True
    assert preflight["nset_binding_valid"] is True


def test_prepare_solver_run_blocks_empty_and_undefined_nsets(tmp_path: Path) -> None:
    """cae.prepare_solver_run rejects setups whose loads/BCs map to empty or undefined NSETs."""
    from app import blocked_reason_codes as _blocked_reason_codes
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preflight-empty-nset"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preflight.aieng"
    _make_canonical_cae_package(
        pkg_path,
        setup_yaml={
            "loads": [{"id": "load_001", "type": "force", "target_feature": "top", "value": 500.0}],
            "boundary_conditions": [{"id": "bc_001", "type": "fixed", "target_feature": "base"}],
        },
        cae_mapping={
            "mappings": [
                # top is defined but has no face_ids -> empty NSET
                {"cae_entity": "top_nset", "maps_to": {"feature_id": "top"}, "face_ids": []},
                # base is referenced but not defined at all
            ]
        },
        topology={"entities": [{"id": "face_001", "type": "face", "bounding_box": [0, 0, 0, 1, 1, 0]}]},
    )
    project["aieng_file"] = "preflight.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "prepare solver run",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["ready_to_run"] is False
    preflight = result["preflight"]
    assert preflight["has_load_case"] is True
    assert preflight["nset_binding_valid"] is False
    nset_val = preflight["nset_validation"]
    assert "top_nset" in nset_val["empty_nsets"]
    assert "base" in nset_val["unmapped_features"]
    assert _blocked_reason_codes.NSET_BINDING_INVALID in preflight["blocked_reason_codes"]


def test_run_solver_rejects_path_traversal(tmp_path: Path) -> None:
    """cae.run_solver rejects input_deck_path containing '..'."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-traversal"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/../secret.inp",
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "forbidden_path"
    assert result["solver_execution_performed"] is False


def test_run_solver_rejects_non_inp(tmp_path: Path) -> None:
    """cae.run_solver rejects input_deck_path that does not end with .inp."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-noninp"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.txt",
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "invalid_input_deck"
    assert result["solver_execution_performed"] is False


def test_run_solver_ccx_unavailable_returns_error(tmp_path: Path, monkeypatch) -> None:
    """cae.run_solver returns a clear error when ccx is unavailable.

    Conda hints are cleared as well as PATH: auto-discovery would otherwise find
    a real calculix env on a configured developer machine.
    """
    from unittest.mock import patch

    _hide_calculix(monkeypatch)
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-noccx"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    with patch("app.main.shutil.which", return_value=None):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "solver_not_found"
    assert result["solver_execution_performed"] is False
    assert "ccx" in result["message"].lower()
    receipt = result.get("receipt")
    assert receipt is not None
    assert receipt["operation"] == "cae.run_solver"
    assert receipt["status"] == "error"
    assert receipt["mutated"] is False
    assert receipt["approval_required"] is True
    assert receipt["approval_used"] is None
    assert receipt["next_actions"] == []


def test_run_solver_uses_aieng_ccx_cmd_env_var(tmp_path: Path, monkeypatch) -> None:
    """cae.run_solver uses AIENG_CCX_CMD when set, bypassing PATH lookup."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    monkeypatch.setenv("AIENG_CCX_CMD", "conda run -n calculix-env ccx")

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-ccx-cmd"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        return MagicMock(returncode=0, stdout="solver completed\n", stderr="")

    with patch("app.main.shutil.which", return_value="/fake/conda"), \
         patch("subprocess.run", side_effect=fake_run) as mock_run:
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["solver_execution_performed"] is True
    assert result["return_code"] == 0

    assert len(mock_run.call_args_list) == 1
    args, kwargs = mock_run.call_args_list[0]
    # The launcher is substituted with its RESOLVED absolute path; the rest of
    # the operator-supplied argv is preserved verbatim. Resolving up front makes
    # the launch immune to later PATH mutation — gmsh corrupts the child PATH,
    # so a bare name re-resolved at CreateProcess time fails once a run has
    # meshed first (sizing sweep / run_simulation_pipeline).
    assert args[0] == ["/fake/conda", "run", "-n", "calculix-env", "ccx", "solver_input"]
    assert kwargs.get("shell") is False
    # An explicit environment must be handed to the solver for the same reason.
    assert isinstance(kwargs.get("env"), dict) and kwargs["env"]


def test_split_ccx_cmd_preserves_windows_paths() -> None:
    """Windows command parsing preserves backslashes and removes wrapping quotes."""
    command = r'"C:\Program Files\CalculiX\ccx.exe" --solver-option'

    assert _split_ccx_cmd(command, platform="nt") == [
        r"C:\Program Files\CalculiX\ccx.exe",
        "--solver-option",
    ]


def test_resolve_ccx_command_auto_discovers_conda_env_ccx(monkeypatch, tmp_path) -> None:
    """With AIENG_CCX_CMD unset and ccx not on PATH, a sibling conda env is found.

    The documented install puts CalculiX in its OWN env (installing it into the
    backend env downgrades OpenSSL), so ccx is never on the backend's PATH.
    Requiring the operator to hand-write AIENG_CCX_CMD in the exact shell that
    launches uvicorn is easy to forget and silently disables every solver path —
    so the path is derived instead.
    """
    from app.runtime_tool_registry import resolve_ccx_command

    conda_root = tmp_path / "anaconda3"
    env_ccx = conda_root / "envs" / "calculix-env" / "Library" / "bin" / "ccx.exe"
    env_ccx.parent.mkdir(parents=True)
    env_ccx.write_text("")
    (conda_root / "envs" / "unrelated-env").mkdir(parents=True)
    conda_exe = conda_root / "Scripts" / "conda.exe"
    conda_exe.parent.mkdir(parents=True)
    conda_exe.write_text("")

    monkeypatch.delenv("AIENG_CCX_CMD", raising=False)
    monkeypatch.setenv("CONDA_EXE", str(conda_exe))
    # Local, platform-safe: patching global os.name makes pathlib build
    # WindowsPath on Linux and crashes pytest itself.
    monkeypatch.setattr("app.runtime_tool_registry._is_windows", lambda: True)
    # nothing named ccx* on PATH; the conda launcher resolves
    monkeypatch.setattr(
        "app.runtime_tool_registry.shutil.which",
        lambda n: str(conda_exe) if n.lower().startswith("conda") else None,
    )

    parts, reason = resolve_ccx_command()

    assert parts == [str(conda_exe), "run", "-n", "calculix-env", "ccx"]
    assert "auto-discovered" in reason and "calculix-env" in reason
    assert "no AIENG_CCX_CMD needed" in reason


def test_resolve_ccx_command_explicit_env_var_still_wins(monkeypatch, tmp_path) -> None:
    """Auto-discovery is a pure fallback — an explicit AIENG_CCX_CMD is untouched."""
    from app.runtime_tool_registry import resolve_ccx_command

    conda_root = tmp_path / "anaconda3"
    env_ccx = conda_root / "envs" / "calculix-env" / "Library" / "bin" / "ccx.exe"
    env_ccx.parent.mkdir(parents=True)
    env_ccx.write_text("")
    monkeypatch.setenv("CONDA_EXE", str(conda_root / "Scripts" / "conda.exe"))

    abs_ccx = r"C:\tools\calculix\ccx.exe"
    monkeypatch.setenv("AIENG_CCX_CMD", abs_ccx)
    monkeypatch.setattr(
        "app.runtime_tool_registry.shutil.which",
        lambda n: n if n.endswith("ccx.exe") else None,
    )

    parts, reason = resolve_ccx_command()
    assert parts == [abs_ccx]
    assert "auto-discovered" not in reason


def test_resolve_ccx_command_interpreter_conda_fallback(monkeypatch, tmp_path) -> None:
    from app.runtime_tool_registry import resolve_ccx_command

    for var in ("AIENG_CCX_CMD", "CONDA_EXE", "CONDA_PREFIX", "CONDA_ROOT", "MAMBA_EXE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setitem(sys.modules, "cad_ccx", None)
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr("app.runtime_tool_registry._is_windows", lambda: True)
    prefix = tmp_path / "envs" / "backend"
    prefix.mkdir(parents=True)
    monkeypatch.setattr("sys.prefix", str(prefix))
    launcher = tmp_path / "Scripts" / "conda.exe"
    ccx = tmp_path / "envs" / "calculix-env" / "Library" / "bin" / "ccx.exe"
    for exe in (launcher, ccx):
        exe.parent.mkdir(parents=True)
        exe.touch()

    # A directory named envs alone is not evidence of a conda interpreter.
    assert resolve_ccx_command()[0] is None
    (prefix / "conda-meta").mkdir()
    (prefix / "conda-meta" / "history").touch()
    assert resolve_ccx_command()[0] == [str(launcher), "run", "-n", "calculix-env", "ccx"]

    monkeypatch.setenv("AIENG_CCX_CMD", "missing-launcher")
    assert resolve_ccx_command()[0] is None


def test_resolve_ccx_command_reports_honestly_when_nothing_is_installed(monkeypatch, tmp_path) -> None:
    """No env var, no PATH hit, no conda env with ccx -> None plus actionable advice."""
    from app.runtime_tool_registry import resolve_ccx_command

    monkeypatch.delenv("AIENG_CCX_CMD", raising=False)
    # Clear every conda hint so discovery cannot reach the real machine's envs.
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    monkeypatch.setitem(sys.modules, "cad_ccx", None)
    for var in ("CONDA_EXE", "CONDA_PREFIX", "CONDA_ROOT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("app.runtime_tool_registry.shutil.which", lambda _n: None)

    parts, reason = resolve_ccx_command()
    assert parts is None
    assert "conda-forge calculix" in reason  # tells the operator what to install


def test_resolve_ccx_command_absolute_path(monkeypatch) -> None:
    """A non-conda absolute ccx path resolves directly and unchanged."""
    from app.runtime_tool_registry import resolve_ccx_command

    abs_ccx = r"C:\tools\calculix\ccx.exe"  # not inside a conda env
    monkeypatch.setenv("AIENG_CCX_CMD", abs_ccx)
    monkeypatch.setattr("shutil.which", lambda n: n if n.endswith("ccx.exe") else None)

    parts, reason = resolve_ccx_command()
    assert parts == [abs_ccx]
    assert "path" in reason.lower()


def test_resolve_ccx_command_conda_env_exe_autorewrites_to_conda_run(monkeypatch) -> None:
    """A bare conda-env ccx.exe (set as AIENG_CCX_CMD) auto-rewrites to the
    conda-run launcher on Windows — avoids the 0xC0000005 DLL-load crash."""
    from app.runtime_tool_registry import resolve_ccx_command

    # Local, platform-safe: patching global os.name makes pathlib build
    # WindowsPath on Linux and crashes pytest itself.
    monkeypatch.setattr("app.runtime_tool_registry._is_windows", lambda: True)
    abs_ccx = r"C:\anaconda3\envs\calculix-env\Library\bin\ccx.exe"
    conda_exe = r"C:\anaconda3\Scripts\conda.exe"
    monkeypatch.setenv("AIENG_CCX_CMD", abs_ccx)
    monkeypatch.setenv("CONDA_EXE", conda_exe)
    monkeypatch.setattr("shutil.which", lambda n: abs_ccx if n.endswith("ccx.exe") else None)
    monkeypatch.setattr("os.path.exists", lambda p: p in {conda_exe, abs_ccx})

    parts, reason = resolve_ccx_command()
    assert parts == [conda_exe, "run", "-n", "calculix-env", "ccx"]
    assert "conda" in reason.lower()


def test_resolve_ccx_command_conda_env_exe_kept_when_conda_unresolvable(monkeypatch, tmp_path) -> None:
    """If no conda launcher resolves, a conda-env ccx path is kept as-is (honest
    fallback — the crash hint then guides the operator)."""
    from app.runtime_tool_registry import resolve_ccx_command

    # Local, platform-safe: patching global os.name makes pathlib build
    # WindowsPath on Linux and crashes pytest itself.
    monkeypatch.setattr("app.runtime_tool_registry._is_windows", lambda: True)
    abs_ccx = r"C:\anaconda3\envs\calculix-env\Library\bin\ccx.exe"
    monkeypatch.setenv("AIENG_CCX_CMD", abs_ccx)
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    monkeypatch.delenv("CONDA_EXE", raising=False)
    monkeypatch.delenv("MAMBA_EXE", raising=False)
    monkeypatch.setattr("shutil.which", lambda n: abs_ccx if n.endswith("ccx.exe") else None)

    parts, reason = resolve_ccx_command()
    assert parts == [abs_ccx]


def test_resolve_ccx_command_conda_env_exe_via_path_discovery(monkeypatch) -> None:
    """With AIENG_CCX_CMD unset, a conda-env ccx discovered on PATH also rewrites
    to conda-run (the env-var-unset failure mode)."""
    from app.runtime_tool_registry import resolve_ccx_command

    # Local, platform-safe: patching global os.name makes pathlib build
    # WindowsPath on Linux and crashes pytest itself.
    monkeypatch.setattr("app.runtime_tool_registry._is_windows", lambda: True)
    env_ccx = r"C:\anaconda3\envs\calculix-env\Library\bin\ccx.exe"
    conda_exe = r"C:\anaconda3\Scripts\conda.exe"
    monkeypatch.delenv("AIENG_CCX_CMD", raising=False)
    monkeypatch.setenv("CONDA_EXE", conda_exe)
    monkeypatch.setattr("shutil.which", lambda n: env_ccx if n == "ccx" else None)
    monkeypatch.setattr("os.path.exists", lambda p: p == conda_exe)

    parts, reason = resolve_ccx_command()
    assert parts == [conda_exe, "run", "-n", "calculix-env", "ccx"]


def test_resolve_ccx_command_conda_run_via_conda_exe(monkeypatch) -> None:
    """`conda run ... ccx` resolves when CONDA_EXE points at a real conda exe,
    even though bare `conda` is not on PATH (the Windows failure mode)."""
    from app.runtime_tool_registry import resolve_ccx_command

    conda_exe = r"C:\anaconda3\Scripts\conda.exe"
    monkeypatch.setenv("AIENG_CCX_CMD", "conda run -n calculix-env ccx")
    monkeypatch.setenv("CONDA_EXE", conda_exe)
    monkeypatch.setattr("shutil.which", lambda n: None)  # nothing resolvable on PATH
    monkeypatch.setattr("os.path.exists", lambda p: p == conda_exe)

    parts, reason = resolve_ccx_command()
    assert parts == [conda_exe, "run", "-n", "calculix-env", "ccx"]
    assert "conda" in reason


def test_resolve_ccx_command_conda_unresolvable_explains_why(monkeypatch) -> None:
    """When the conda launcher cannot be resolved, the reason says so (not a
    generic 'unavailable') so the operator knows to use the absolute path."""
    from app.runtime_tool_registry import resolve_ccx_command, _resolve_ccx_cmd

    monkeypatch.setenv("AIENG_CCX_CMD", "conda run -n calculix-env ccx")
    monkeypatch.delenv("CONDA_EXE", raising=False)
    monkeypatch.delenv("MAMBA_EXE", raising=False)
    monkeypatch.setattr("shutil.which", lambda n: None)

    parts, reason = resolve_ccx_command()
    assert parts is None
    assert "conda" in reason and "not resolvable" in reason.lower()
    assert _resolve_ccx_cmd() is None  # back-compat wrapper


def test_resolve_ccx_command_path_fallback_and_unset(monkeypatch, tmp_path) -> None:
    """With AIENG_CCX_CMD unset: resolve a bare ccx on PATH, else explain it's unset."""
    from app.runtime_tool_registry import resolve_ccx_command

    monkeypatch.delenv("AIENG_CCX_CMD", raising=False)
    # Isolate from the developer machine's conda envs: with the env var unset,
    # resolution now falls back to auto-discovering ccx in a sibling conda env,
    # which would otherwise make the "nothing found" half machine-dependent.
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    monkeypatch.setitem(sys.modules, "cad_ccx", None)
    for var in ("CONDA_EXE", "CONDA_PREFIX", "CONDA_ROOT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("shutil.which", lambda n: "/usr/bin/ccx" if n == "ccx" else None)
    parts, reason = resolve_ccx_command()
    assert parts == ["/usr/bin/ccx"]
    assert "ccx" in reason

    monkeypatch.setattr("shutil.which", lambda n: None)
    parts, reason = resolve_ccx_command()
    assert parts is None
    assert "not set" in reason.lower()


def test_ccx_dll_crash_hint_detects_windows_access_violation() -> None:
    """A bare ccx.exe that crashed on DLL load (NTSTATUS access violation, no
    output, no FRD) yields a hint to use the env-activating conda-run form."""
    from app.runtime_registry.cae import _ccx_dll_crash_hint

    hint = _ccx_dll_crash_hint(3221225781, "", frd_exists=False)  # 0xC0000005
    assert hint is not None and "conda run" in hint

    # Not a crash: clean exit, a normal solver error (with output), or FRD present.
    assert _ccx_dll_crash_hint(0, "", frd_exists=False) is None
    assert _ccx_dll_crash_hint(201, " *ERROR in calinput", frd_exists=False) is None
    assert _ccx_dll_crash_hint(1, "", frd_exists=False) is None  # small non-crash code
    assert _ccx_dll_crash_hint(3221225781, "", frd_exists=True) is None
    assert _ccx_dll_crash_hint(None, "", frd_exists=False) is None


def test_audit_artifact_paths_normalizes_descriptor_dicts() -> None:
    """changed_artifacts holds {path,kind,role} dicts; the audit log needs path
    strings. _audit_artifact_paths must extract paths (not crash on .endswith)."""
    from app.runtime_registry.cae import _audit_artifact_paths

    artifacts = [
        {"path": "simulation/runs/run_001/solver_run.json", "kind": "solver_run", "role": "artifact"},
        {"path": "simulation/runs/run_001/outputs/result.frd", "kind": "result", "role": "artifact"},
        "results/computed_metrics.json",  # tolerate a bare string too
        {"kind": "no_path"},               # pathless descriptor is dropped
    ]
    paths = _audit_artifact_paths(artifacts)
    assert paths == [
        "simulation/runs/run_001/solver_run.json",
        "simulation/runs/run_001/outputs/result.frd",
        "results/computed_metrics.json",
    ]
    # The exact operation that crashed before: filtering evidence by suffix.
    evidence = [p for p in paths if p.endswith("solver_run.json") or p.endswith(".frd")]
    assert evidence == [
        "simulation/runs/run_001/solver_run.json",
        "simulation/runs/run_001/outputs/result.frd",
    ]
    assert _audit_artifact_paths([]) == []
    assert _audit_artifact_paths(None) == []


def test_runtime_capabilities_treats_malformed_ccx_cmd_as_unavailable(tmp_path: Path, monkeypatch) -> None:
    """Malformed AIENG_CCX_CMD does not crash the capabilities endpoint."""
    monkeypatch.setenv("AIENG_CCX_CMD", '"unterminated')

    client = TestClient(create_app(_make_patch_settings(tmp_path)))
    response = client.get("/api/runtime/capabilities")

    assert response.status_code == 200
    assert response.json()["environment"]["ccx_available"] is False


@pytest.mark.parametrize("stale_core", [False, True])
def test_run_solver_mocked_subprocess_success(tmp_path: Path, monkeypatch, stale_core) -> None:
    """cae.run_solver invokes ccx with shell=False and writes solver_run.json + solver_log.txt."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-success"))
    if stale_core:
        import sys
        monkeypatch.setitem(sys.modules, "aieng.simulation.solver_warnings", None)
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        return MagicMock(
            returncode=0,
            stdout=(
                "No warnings\n *WARNING reading *STEP: parameter not recognized:\n\n"
                "          NAME=STATIC\n *WARNING reading *STEP. Card image:\n"
                "          *STEP,NAME=STATIC\n"
            ),
            stderr=(
                " *WARNING reading *STATIC:\n\n          the minimum increment is changed\n\n"
                "          to 9.9999999999999995E-007\n Static analysis was selected\n"
            ),
        )

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run) as mock_run:
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["solver_execution_performed"] is True
    assert result["return_code"] == 0
    assert result["status"] == "completed"

    # Receipt is attached as additive metadata and preserves all original fields.
    receipt = result.get("receipt")
    assert receipt is not None
    assert receipt["format"] == "aieng.operation_receipt.v0"
    assert receipt["operation"] == "cae.run_solver"
    assert receipt["status"] == "ok"
    assert receipt["mutated"] is True
    assert receipt["approval_required"] is True
    assert receipt["approval_used"] is True
    assert any(a["path"].endswith("result.frd") for a in receipt["artifacts_written"])
    assert any(a["tool"] == "cae.extract_solver_results" for a in receipt["next_actions"])
    extract_action = next(a for a in receipt["next_actions"] if a["tool"] == "cae.extract_solver_results")
    assert extract_action["input"]["project_id"] == project_id
    assert extract_action["input"]["run_id"] == "run_001"

    # Verify subprocess args
    assert len(mock_run.call_args_list) == 1
    args, kwargs = mock_run.call_args_list[0]
    assert args[0] == ["/fake/ccx", "solver_input"]
    assert kwargs.get("shell") is False

    # Verify package artifacts
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = zf.namelist()
        assert "simulation/runs/run_001/solver_input.inp" in names
        assert "simulation/runs/run_001/solver_log.txt" in names
        assert "simulation/runs/run_001/solver_run.json" in names
        assert "simulation/runs/run_001/outputs/result.frd" in names

    # Verify solver_run.json content
    with zipfile.ZipFile(pkg_path, "r") as zf:
        run_meta = json.loads(zf.read("simulation/runs/run_001/solver_run.json"))
    assert run_meta["run_id"] == "run_001"
    assert run_meta["solver"] == "CalculiX"
    assert run_meta["state"] == "completed"
    assert run_meta["solved"] is True
    assert run_meta["converged"] is None
    assert run_meta["return_code"] == 0
    expected = ["Solver warnings not parsed. Upgrade aieng-format and inspect solver_log.txt."] if stale_core else [
        "*WARNING reading *STEP: parameter not recognized: NAME=STATIC",
        "*WARNING reading *STEP. Card image: *STEP,NAME=STATIC",
        "*WARNING reading *STATIC: the minimum increment is changed to 9.9999999999999995E-007",
    ]
    assert run_meta["warnings"] == result["warnings"][:len(expected)] == expected
    assert "started_at" in run_meta
    assert "finished_at" in run_meta
    assert "duration_seconds" in run_meta
    assert run_meta["input_files"] == ["simulation/runs/run_001/solver_input.inp"]
    assert "simulation/runs/run_001/outputs/result.frd" in run_meta["output_files"]


@pytest.mark.parametrize("dat", [
    pytest.param(b"max von Mises stress = 180.5 MPa\nmaximum displacement = 0.42 mm\n", id="numeric"),
    pytest.param(b"", id="empty"),
    pytest.param(None, id="refused"),
])
def test_run_solver_auto_imports_evidence_when_dat_present(tmp_path: Path, dat: bytes | None) -> None:
    """cae.run_solver auto-imports solver evidence when .dat file is present after successful run."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-auto-import"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    member = "simulation/runs/run_001/outputs/result.dat"
    if dat is None:  # Existing output refuses replacement.
        with zipfile.ZipFile(pkg_path, "a") as zf:
            zf.writestr(member, b"old")
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        dat_path = cwd / "solver_input.dat"
        dat_path.write_bytes(b"new" if dat is None else dat)
        return MagicMock(returncode=0, stdout="solver completed\n", stderr="")

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "overwrite": False,
            "extract_results": False,
            "refresh_summary": False,
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["return_code"] == 0
    assert result.get("auto_import") is not None
    with zipfile.ZipFile(pkg_path) as zf:
        if dat is None:
            assert result["auto_import"]["status"] == "error"
            assert zf.read(member) == b"old"
            assert "results/evidence_index.json" not in zf.namelist()
            return
        items = json.loads(zf.read("results/evidence_index.json"))["evidence_items"]
        assert items[-1]["artifact"]["path"] == member
        assert zf.read(member) == dat
    assert result["auto_import"]["status"] == "ok"
    assert any(a["path"] == "results/evidence_index.json" for a in result["changed_artifacts"])


def test_run_solver_skips_auto_import_when_disabled(tmp_path: Path) -> None:
    """cae.run_solver skips auto-import when auto_import_evidence is false."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-no-auto"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        dat_path = cwd / "solver_input.dat"
        dat_path.write_text("max von Mises stress = 180.5 MPa\n", encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
            "auto_import_evidence": False,
        })

    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert "auto_import" not in result


@pytest.mark.parametrize("analysis", ["static", "modal"])
def test_run_solver_writes_frd_to_outputs(tmp_path: Path, analysis: str) -> None:
    """cae.run_solver writes result.frd into simulation/runs/<run_id>/outputs/."""
    from hashlib import sha256
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-frd"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path)
    prefix = "simulation/runs/run_001/"
    procedure = "*STATIC" if analysis == "static" else "*FREQUENCY\n3"
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr(prefix + "solver_input.inp", f"*STEP\n{procedure}\n*END STEP\n")
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        if analysis == "modal":
            (cwd / "solver_input.dat").write_bytes(b"modal results")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    with zipfile.ZipFile(pkg_path, "r") as zf:
        record = json.loads(zf.read(prefix + "solver_run.json"))
        assert record["analysis_type"] == analysis
        paths = ["solver_input.inp", "outputs/result.frd"]
        if analysis == "modal":
            paths.append("outputs/result.dat")
        assert record["artifact_sha256"] == {
            path: sha256(zf.read(prefix + path)).hexdigest() for path in paths
        }


def test_run_solver_extracts_results_when_requested(tmp_path: Path) -> None:
    """cae.run_solver calls existing FRD extraction when extract_results=true."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-extract"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    extract_called: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    def fake_extract(package_path, frd_path, *, aieng_root, load_case_id, software,
                     overwrite, run_id=None):
        extract_called["package_path"] = package_path
        extract_called["frd_path"] = frd_path
        extract_called["load_case_id"] = load_case_id
        extract_called["software"] = software
        # The run this FRD came from, so `metrics_source` can name it instead of
        # the temp path the file was staged at.
        extract_called["run_id"] = run_id
        return {
            "status": "ok",
            "metrics": {"load_cases": [{"id": load_case_id, "metrics": {}}]},
            "artifacts": [{"path": "results/computed_metrics.json", "kind": "computed_metrics", "role": "extracted_metrics"}],
        }

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run), \
         patch("app.aieng_bridge.extract_frd_solver_results", fake_extract):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": True,
            "refresh_summary": False,
        })

    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert extract_called.get("load_case_id") == "load_case_001"
    assert extract_called.get("run_id") == "run_001"
    assert extract_called.get("software") == "CalculiX"
    assert "extracted_metrics" in result


def test_cae_compare_runs_reaches_the_tool_layer(tmp_path: Path) -> None:
    """The deliverable half of the promised task, invoked the way a user gets it.

    The core comparison is covered in `aieng/tests/test_cae_run_comparison.py`;
    this pins that it is reachable as an MCP tool from a project_id, which is
    the only way anyone but a test can call it.
    """
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("compare-runs"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "beam.aieng"
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "beam"}))
        for run_id, disp, revision in (("run_001", 2.4, 0), ("run_002", 0.3, 1)):
            zf.writestr(
                f"simulation/runs/{run_id}/outputs/result.frd",
                _make_test_frd({1: [disp, 0.0, 0.0, disp]}, {1: [disp * 50, 0, 0, 0, 0, 0]}),
            )
            zf.writestr(
                f"simulation/runs/{run_id}/solver_run.json",
                json.dumps({
                    "run_id": run_id, "solver": "CalculiX", "state": "completed",
                    "solved": True, "analysis_type": "static",
                }),
            )
            zf.writestr(
                f"simulation/runs/{run_id}/deck_provenance.json",
                json.dumps({"run_id": run_id, "geometry_revision": revision}),
            )
    project["aieng_file"] = "beam.aieng"
    save_project(settings, project)

    # The agent surface, not the keyword-planned /api/runtime/runs: an MCP
    # client calls the tool by name.
    resp = client.post("/api/agent/invoke-tool", json={
        "tool": "cae.compare_runs",
        "input": {"project_id": project_id},
    })
    assert resp.status_code == 200, resp.text
    result = resp.json()

    assert result["status"] == "ok", result
    assert result["baseline"]["run_id"] == "run_001"
    assert result["current"]["run_id"] == "run_002"
    assert result["geometry_changed"] is True
    disp = next(r for r in result["comparison"] if r["metric"] == "max_displacement")
    assert disp["before"] > disp["after"] > 0
    assert disp["percent_change"] < -50.0


def test_compare_runs_matches_only_indexed_project_snapshot(tmp_path: Path) -> None:
    from hashlib import sha256

    from app import runtime

    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    project = save_project(settings, default_project("compare-snapshot"))
    pid = project["id"]
    package = project_dir(settings, pid) / "beam.aieng"
    project["aieng_file"] = package.name
    save_project(settings, project)
    member = "geometry/generated.step"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(member, b"new")
        archive.writestr("state/revalidation_status.json", json.dumps({
            "current_geometry_revision": 1, "requires_revalidation": False,
        }))
        for revision, step in enumerate((b"old", b"new")):
            run = f"run_00{revision + 1}"
            prefix = f"simulation/runs/{run}/"
            inp, frd = "solver_input.inp", "outputs/result.frd"
            files = {inp: b"*Heading", frd: _make_test_frd({1: [1, 0, 0, 1]}, None).encode()}
            hashes = {name: sha256(value).hexdigest() for name, value in files.items()}
            for name, value in files.items():
                archive.writestr(prefix + name, value)
            archive.writestr(prefix + "solver_run.json", json.dumps({
                "run_id": run, "analysis_type": "static", "state": "completed", "solved": True,
                "input_files": [prefix + inp], "output_files": [prefix + frd], "artifact_sha256": hashes,
            }))
            archive.writestr(prefix + "deck_provenance.json", json.dumps({
                "run_id": run, "geometry_revision": revision, "solver_input": prefix + inp,
                "geometry_link": {"step_sha256": sha256(step).hexdigest(),
                                  "solver_input_sha256": hashes[inp], "mesh_sha256": sha256(b"mesh").hexdigest()},
            }))

    def compare(**kwargs):
        return runtime.invoke_tool("cae.compare_runs", {"project_id": pid, **kwargs})

    snapshots = package.parent / "snapshots"
    snapshots.mkdir(exist_ok=True)
    with zipfile.ZipFile(snapshots / "snap_0001.aieng", "w") as archive:
        archive.writestr(member, b"old")
    index = snapshots / "manifest.jsonl"
    for content in (b"{}", b"\xff"):
        index.write_bytes(content)
        assert compare()["baseline"]["geometry_link"]["status"] == "unverified"
    index.write_text(json.dumps({"snapshot_id": "snap_0001"}), encoding="utf-8")
    other = package.with_name("other.aieng")
    other.write_bytes(package.read_bytes())
    case = {
        "name": "service", "material": "Al6061-T6", "fix": "bottom",
        "load": {"at": "top", "force_n": 500, "direction": "-Z"},
        "acceptance": {"max_displacement_mm": 0.5},
    }
    cases = [case, {**case, "name": "overload", "acceptance": {"min_safety_factor": 2}}]
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("task/cae_load_cases.json", json.dumps({
            "format_version": "0.1", "load_cases": [{**c, "passed": True} for c in cases],
        }))
    for key in ("packagePath", "package_path"):
        explicit = compare(**{key: str(package)})
        assert explicit["baseline"]["geometry_link"]["status"] == "unverified"
        assert explicit["load_case_requirements"] == cases
        assert "aieng.agent_context" not in explicit["load_case_scope"]
    assert "load_case_requirements" not in compare(package_path=str(other))
    with zipfile.ZipFile(other, "a") as archive:
        archive.writestr("task/cae_load_cases.json", "invalid")
    invalid = compare(package_path=str(other))
    assert invalid["status"] == "ok" and "load_case_requirements" not in invalid
    assert "Cannot verify packaged load requirements." in invalid["warnings"]
    result = compare()
    assert result["load_case_requirements"] == cases
    assert "either run" in result["load_case_scope"]
    assert "target_comparison" in result["load_case_scope"]
    before = result["baseline"]
    assert before["geometry_relation"] == "older"
    link = before["geometry_link"]
    assert link["status"] == "matched"
    assert link["matching_snapshot"] == {"snapshot_id": "snap_0001", "member": member}
    assert link["matching_step_members"] == [] and link["matches_current_step"] is False
    assert not any("Historical STEP unavailable" in warning for warning in result["warnings"])
    assert compare(baseline_run="run_002", current_run="run_001")["current"]["geometry_link"] == link


def test_run_solver_does_not_name_a_stale_frd_as_the_new_metrics_source(
    tmp_path: Path,
) -> None:
    """`overwrite=False` over an existing result keeps the OLD file in the package.

    The metrics still come from the solver's fresh output — so stamping this
    run's package path onto them points `metrics_source` at an artifact the
    numbers did not come from. The extractor is told `run_id=None` instead, and
    the discrepancy is warned about rather than papered over.
    """
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-stale-frd"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/runs/run_001/outputs/result.frd", "OLD RESULT")
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    extract_called: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        (cwd / "solver_input.frd").write_text(
            _make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8"
        )
        return MagicMock(returncode=0, stdout="", stderr="")

    def fake_extract(package_path, frd_path, *, aieng_root, load_case_id, software,
                     overwrite, run_id=None):
        extract_called["run_id"] = run_id
        extract_called["overwrite"] = overwrite
        return {
            "status": "ok",
            "metrics": {"load_cases": [{"id": load_case_id, "metrics": {}}]},
            "artifacts": [],
        }

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")),          patch("subprocess.run", side_effect=fake_run),          patch("app.aieng_bridge.extract_frd_solver_results", fake_extract):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": True,
            "refresh_summary": False,
            "overwrite": False,
        })

    result = data["tool_results"][0]["output"]
    assert "run_id" in extract_called, "the FRD extraction path did not run"
    assert extract_called["run_id"] is None
    # Not this run's file, so not this run's to replace the latest metrics with.
    assert extract_called["overwrite"] is False
    warnings = " ".join(result.get("warnings", []))
    assert "is NOT this run's result" in warnings

    # And the package still holds the old file — that is what overwrite=False asked for.
    with zipfile.ZipFile(pkg_path) as zf:
        assert zf.read("simulation/runs/run_001/outputs/result.frd") == b"OLD RESULT"


def test_a_resolve_under_a_new_run_replaces_the_latest_metrics(tmp_path: Path) -> None:
    """A second run's extraction replaces `results/computed_metrics.json`.

    `overwrite=False` protects a run's own members; the latest-metrics file is
    the package's, and the earlier run keeps its own FRD. Passing the run-level
    flag through refused every re-solve's extraction, so
    `cae.run_simulation_pipeline` returned `metrics: {}` after each edit and the
    agent had to re-extract by hand. Nor is the deck `cae.generate_solver_input`
    wrote under this run reported as "already exists": it is the deck solved.
    """
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("solver-second-run"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True, run_id="run_002")
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/runs/run_001/outputs/result.frd", "RUN 1 RESULT")
        zf.writestr("results/computed_metrics.json", "{}")
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    extract_called: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        (cwd / "solver_input.frd").write_text(
            _make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8"
        )
        return MagicMock(returncode=0, stdout="", stderr="")

    def fake_extract(package_path, frd_path, *, aieng_root, load_case_id, software,
                     overwrite, run_id=None):
        extract_called.update(overwrite=overwrite, run_id=run_id)
        return {"status": "ok", "metrics": {"load_cases": [{"id": load_case_id, "metrics": {}}]},
                "artifacts": []}

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")),          patch("subprocess.run", side_effect=fake_run),          patch("app.aieng_bridge.extract_frd_solver_results", fake_extract):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_002/solver_input.inp",
            "extract_results": True,
            "refresh_summary": False,
            "overwrite": False,
        })

    result = data["tool_results"][0]["output"]
    assert extract_called == {"overwrite": True, "run_id": "run_002"}
    assert not [w for w in result.get("warnings", []) if "already exists" in w]
    with zipfile.ZipFile(pkg_path) as zf:
        assert zf.read("simulation/runs/run_001/outputs/result.frd") == b"RUN 1 RESULT"


def test_run_solver_refreshes_summaries_when_requested(tmp_path: Path) -> None:
    """cae.run_solver refreshes CAE summaries when refresh_summary=true."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-refresh"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    refreshed: list[str] = []

    def fake_run(cmd, **kwargs):
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    def fake_refresh_result(pkg, *, aieng_root, overwrite=True):
        refreshed.append("result_summary")

    def fake_refresh_preproc(pkg, *, aieng_root, overwrite=True):
        refreshed.append("preprocessing_summary")

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run), \
         patch("app.aieng_bridge.refresh_cae_result_summary", fake_refresh_result), \
         patch("app.aieng_bridge.refresh_preprocessing_summary", fake_refresh_preproc):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": True,
        })

    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert "result_summary" in refreshed
    assert "preprocessing_summary" in refreshed
    assert result.get("refreshed_summaries") == ["result_summary", "preprocessing_summary"]


def test_run_solver_timeout_records_failed_metadata(tmp_path: Path) -> None:
    """cae.run_solver handles timeout by recording failed run metadata."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient
    import subprocess

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-timeout"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(
            cmd=cmd, timeout=kwargs.get("timeout", 1),
            output=b"".join((b"*WARNING %d " % i + b"x" * 800 + b"\n") * 2 for i in range(30)),
        )

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "timeout_seconds": 1,
            "extract_results": False,
            "refresh_summary": False,
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["status"] == "failed"
    assert result["solver_execution_performed"] is True
    assert result["return_code"] == -1
    assert any("timed out" in w.lower() for w in result["errors"])

    with zipfile.ZipFile(pkg_path, "r") as zf:
        run_meta = json.loads(zf.read("simulation/runs/run_001/solver_run.json"))
    assert run_meta["state"] == "failed"
    assert run_meta["solved"] is False
    assert run_meta["return_code"] == -1
    assert any("timed out" in w.lower() for w in run_meta["errors"])
    assert "lingering solver" in run_meta["warnings"][0]
    assert len(run_meta["warnings"]) == 22
    assert len(run_meta["warnings"][1]) == 512
    assert run_meta["warnings"][2].startswith("*WARNING 1 ")
    assert "solver_log.txt" in run_meta["warnings"][-1]


def test_run_solver_subprocess_launch_failure_records_failed_metadata(tmp_path: Path) -> None:
    """cae.run_solver records a failed solver_run.json even when the subprocess cannot start."""
    from unittest.mock import patch
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-launch-fail"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=FileNotFoundError("ccx not found")):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["status"] == "failed"
    assert result["solver_execution_performed"] is True
    assert result["return_code"] == -1
    assert result["code"] == "solver_subprocess_error"
    assert "subprocess" in result["message"].lower()

    with zipfile.ZipFile(pkg_path, "r") as zf:
        run_meta = json.loads(zf.read("simulation/runs/run_001/solver_run.json"))
    assert run_meta["state"] == "failed"
    assert run_meta["solved"] is False
    assert run_meta["return_code"] == -1
    assert any("subprocess" in e.lower() for e in run_meta["errors"])


def test_run_solver_nonzero_return_code_includes_diagnosis(tmp_path: Path) -> None:
    """cae.run_solver surfaces actionable diagnosis when ccx exits non-zero."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-diagnosis"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        return MagicMock(
            returncode=1,
            stdout="*ERROR in u_singular: zero pivot\nSINGULAR MATRIX\n",
            stderr="",
        )

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    assert data["status"] == "completed"
    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["status"] == "failed"
    assert result["return_code"] == 1
    assert result["diagnosis"]
    assert any("singular" in d.lower() for d in result["diagnosis"])

    with zipfile.ZipFile(pkg_path, "r") as zf:
        run_meta = json.loads(zf.read("simulation/runs/run_001/solver_run.json"))
    assert run_meta["diagnosis"]
    assert any("singular" in d.lower() for d in run_meta["diagnosis"])


def test_run_solver_failure_emits_package_audit_event(tmp_path: Path) -> None:
    """cae.run_solver appends a solver_run_failed audit event to the package on failure."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-fail-audit"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    def fake_run(cmd, **kwargs):
        return MagicMock(returncode=2, stdout="*ERROR\n", stderr="")

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    result = data["tool_results"][0]["output"]
    assert result["status"] == "failed"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        audit_raw = zf.read("audit/events.jsonl")
    events = [json.loads(line) for line in audit_raw.decode().splitlines() if line.strip()]
    fail_events = [e for e in events if e.get("event_type") == "solver_run_failed"]
    assert len(fail_events) == 1
    assert fail_events[0]["tool"] == "cae.run_solver"
    assert fail_events[0]["status"] == "failed"


def test_run_solver_registered_in_introspection(tmp_path: Path) -> None:
    """cae.run_solver appears in /api/runtime/tools with requires_approval=true."""
    from app.main import create_app
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    resp = client.get("/api/runtime/tools")
    assert resp.status_code == 200
    tools = resp.json()
    names = [t["name"] for t in tools]
    assert "cae.run_solver" in names
    solver_tool = next(t for t in tools if t["name"] == "cae.run_solver")
    assert solver_tool["requires_approval"] is True


def test_run_solver_no_mesh_generation(tmp_path: Path, monkeypatch) -> None:
    """cae.run_solver does not attempt mesh generation or input deck generation."""
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-nomesh"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"
    _make_preflight_package(pkg_path, input_deck=True)
    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        cwd = Path(kwargs.get("cwd", "."))
        frd_path = cwd / "solver_input.frd"
        frd_path.write_text(_make_test_frd({1: [1.0, 0.0, 0.0, 1.0]}, None), encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")), \
         patch("subprocess.run", side_effect=fake_run):
        data = _execute_run_solver(client, project_id, {
            "project_id": project_id,
            "input_deck_path": "simulation/runs/run_001/solver_input.inp",
            "extract_results": False,
            "refresh_summary": False,
        })

    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    # Only one subprocess invocation: ccx
    assert len(calls) == 1
    assert calls[0] == ["/fake/ccx", "solver_input"]
