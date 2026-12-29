"""Tests for cae.run_simulation_pipeline."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.app_factory import create_app
from app.config import Settings

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _make_settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "workspace"
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )


def _make_project(settings: Settings, name: str, *, with_setup: bool = True) -> tuple[str, Path]:
    from app.main import default_project, project_dir, save_project

    project = save_project(settings, default_project(name))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "model.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/topology_map.json", json.dumps({"format_version": "0.1", "entities": []}))
        zf.writestr("graph/feature_graph.json", json.dumps({"features": []}))
        zf.writestr("geometry/generated.step", "ISO-10303-21;\nEND-ISO-10303-21;\n")
        if with_setup:  # Without one the pipeline stops before its first stage.
            zf.writestr("simulation/load_cases/recorded.json", json.dumps({"loads": []}))
    project["aieng_file"] = "model.aieng"
    save_project(settings, project)
    return project_id, pkg_path


@pytest.mark.parametrize(("modulus", "missing"), [
    (None, ["materials", "boundary_conditions", "loads"]),
    (210000, ["boundary_conditions", "loads"]),
    ("invalid", []),
])
def test_generate_solver_input_missing_items(
    tmp_path: Path, modulus: int | str | None, missing: list[str]
) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg = _make_project(settings, "missing-setup")
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/mesh/mesh.inp", (
            "*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n*ELEMENT,TYPE=C3D4\n1,1,2,3,4\n"
        ))
        if modulus is not None:
            zf.writestr("simulation/setup.yaml", json.dumps({
                "materials": {"steel": {"youngs_modulus_mpa": modulus}},
            }))

    result = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id})

    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["code"] == "missing_setup", result
    if missing:
        assert result["message"] == f"Cannot generate solver input: missing required setup: {', '.join(missing)}"
    else:
        assert "invalid elastic.youngs_modulus" in result["message"]
    assert result["missing_items"] == missing
    with zipfile.ZipFile(pkg) as zf:
        assert "simulation/runs/run_001/solver_input.inp" not in zf.namelist()


def _fake_invoke_tool(
    real_invoke: Any,
    ok: bool = True,
    solver_executed: bool = True,
    mesh_ok: bool = True,
    deck_ok: bool = True,
    preprocess_ok: bool = True,
) -> Any:
    """Return a mock runtime.invoke_tool that succeeds for each pipeline stage.

    The outer ``cae.run_simulation_pipeline`` call is forwarded to the real
    handler so the HTTP endpoint test exercises the real pipeline logic; only
    the sub-tool calls inside the pipeline are mocked.
    """

    def _invoke(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
        if tool == "cae.run_simulation_pipeline":
            return real_invoke(tool, inp)
        if tool == "ai_preprocessing.run_ai_preprocessing":
            if not preprocess_ok:
                return {
                    "status": "error",
                    "code": "ai_preprocessing_failed",
                    "message": "ValueError: API key is required for provider 'anthropic'",
                }
            return {
                "status": "ok",
                "written_artifacts": ["simulation/setup.yaml", "simulation/cae_mapping.json"],
                "all_warnings": [],
            }
        if tool == "cae.generate_mesh":
            return {
                "ok": mesh_ok,
                "status": "completed" if mesh_ok else "error",
                "message": "" if mesh_ok else "gmsh unavailable",
                "element_count": 1234,
            }
        if tool == "cae.generate_solver_input":
            return {
                "ok": deck_ok,
                "status": "completed" if deck_ok else "error",
                "message": "" if deck_ok else "deck generation failed",
            }
        if tool == "cae.run_solver":
            return {
                "ok": ok and solver_executed,
                "status": "completed" if ok else "failed",
                "solver_execution_performed": solver_executed,
                "message": "" if ok else "solver failed",
                "return_code": 0 if ok else 1,
            }
        raise KeyError(f"unexpected tool in pipeline: {tool}")

    return _invoke


@pytest.mark.parametrize("case", ["flat", "thin", "healthy", "quadratic", "legacy", "mismatch", "modal", "mixed"])
def test_selected_deck_guard(tmp_path: Path, case: str) -> None:
    from app import runtime
    from app.runtime_registry.cae import _LINEAR_LIMIT

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg = _make_project(settings, case)
    member = "simulation/runs/run_002/solver_input.inp"
    mesh = "*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,1,1,{}\n*ELEMENT,TYPE=C3D4\n42,1,2,3,4\n"
    blocked = case in {"flat", "thin"}
    deck = mesh.format({"healthy": 1, "thin": 0.00001}.get(case, 0))
    if case == "quadratic":
        deck = (
            "*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n"
            "5,.5,0,0\n6,.5,.5,0\n7,0,.5,0\n8,0,0,.5\n9,.5,0,.5\n10,0,.5,.5\n"
            "*ELEMENT,TYPE=C3D10\n42,1,2,3,4,5,6,7,8,9,10\n"
        )
    if case == "mixed":
        deck += "*ELEMENT,TYPE=B31\n43,1,2\n"
    procedure = "*FREQUENCY" if case == "modal" else "*STATIC"
    deck += f"*STEP, NAME=LoadStep\n{procedure}\n1.0,1.0\n*END STEP\n"
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/mesh/mesh.inp", mesh.format(int(blocked)))
        zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({
            "element_order": 2 if case == "healthy" else 1,
        }))
        zf.writestr("simulation/solver_settings.json", '{"analysis_type":"static"}')
        zf.writestr("simulation/load_cases/load_case_001.json", "{}")
        zf.writestr(member, deck)
        if case != "legacy":
            digest = hashlib.sha256(deck.encode()).hexdigest()
            zf.writestr("simulation/runs/run_002/deck_provenance.json", json.dumps({
                "run_id": "run_002", "solver_input": member,
                "geometry_link": {"solver_input_sha256": "0" * 64 if case == "mismatch" else digest},
            }))

    invoke = runtime.invoke_tool
    inputs = {"project_id": project_id, "input_deck_path": member}
    with (
        patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["ccx"], {})),
        patch("subprocess.run", return_value=subprocess.CompletedProcess(["ccx"], 1, "", "")) as launch,
    ):
        if blocked:
            before = pkg.read_bytes()
            refusal = invoke("cae.run_solver", inputs)
            assert refusal.get("code") == "degenerate_tetrahedra"
            assert refusal["mesh_warning"]["element_ids"] == [42]
            assert not refusal["solver_execution_performed"]
            assert pkg.read_bytes() == before

        selection = {"project_id": project_id, "run_id": "run_002"} if case == "flat" else inputs
        plan = invoke("cae.prepare_solver_run", selection)
        assert plan["preflight"]["has_input_deck"]
        assert (_LINEAR_LIMIT in plan["warnings"]) == (case == "healthy")
        assert plan["requires_approval"] and not plan["solver_execution_performed"]
        assert plan["ready_to_run"] is not blocked, plan["preflight"]["missing_items"]
        calls = plan["recommended_next_calls"]
        if not blocked:
            run = next(c for c in calls if c["tool"] == "cae.run_solver")
            assert run["input"]["input_deck_path"] == member
            invoke("cae.run_solver", run["input"])
            launch.assert_called_once()
            return

        assert "degenerate_tetrahedra" in plan["blocked_reason_codes"]
        assert [c["tool"] for c in calls] == ["cae.generate_mesh", "cae.generate_solver_input"]
        assert calls[1]["input"]["run_id"] != "run_002"
        assert not any(a["tool"] == "cae.run_solver" for a in plan["next_actions"])

        def stages(tool, payload):
            return {"ok": True} if tool == "cae.generate_solver_input" else invoke(tool, payload)

        with patch("app.runtime.invoke_tool", side_effect=stages):
            result = invoke("cae.run_simulation_pipeline", {"project_id": project_id, "run_id": "run_002"})
        assert result["code"] == refusal["code"]
        assert not result["solver_execution_performed"]
        launch.assert_not_called()


def test_pipeline_runs_all_stages_when_setup_provided(tmp_path: Path) -> None:
    """cae.run_simulation_pipeline invokes preprocessing, mesh, deck, and solver in order."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, _pkg_path = _make_project(settings, "pipeline-full")

    from app import runtime as _rt

    real_invoke = _rt.invoke_tool
    with patch("app.runtime.invoke_tool", side_effect=_fake_invoke_tool(real_invoke)):
        resp = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.run_simulation_pipeline",
            "input": {
                "project_id": project_id,
                "task_description": "Bracket fixed at bolt holes, 500 N downward on top face",
                "mesh_size_mm": 2.5,
                "run_id": "pipeline_run_001",
            },
        })

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["ok"] is True
    assert data["solver_execution_performed"] is True
    phases = data["phase_results"]
    assert "ai_preprocessing" in phases
    assert "generate_mesh" in phases
    assert "generate_solver_input" in phases
    assert "run_solver" in phases
    assert phases["generate_mesh"]["element_count"] == 1234


def test_pipeline_skips_mesh_when_existing_mesh_and_no_size_override(tmp_path: Path) -> None:
    """If a mesh exists and no mesh_size_mm is given, the pipeline skips mesh generation."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "pipeline-existing-mesh")
    # Add an existing mesh to the package.
    _append_to_package(pkg_path, "simulation/mesh/mesh.inp", "*NODE\n1,0,0,0\n")

    invoked_tools: list[str] = []

    from app import runtime as _rt

    real_invoke = _rt.invoke_tool

    def _tracking_invoke(tool: str, _inp: dict[str, Any]) -> dict[str, Any]:
        invoked_tools.append(tool)
        return _fake_invoke_tool(real_invoke)(tool, _inp)

    with patch("app.runtime.invoke_tool", side_effect=_tracking_invoke):
        resp = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.run_simulation_pipeline",
            "input": {
                "project_id": project_id,
                "run_id": "pipeline_run_001",
            },
        })

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "cae.generate_mesh" not in invoked_tools
    assert "cae.generate_solver_input" in invoked_tools
    assert "cae.run_solver" in invoked_tools


def test_pipeline_stops_on_mesh_failure(tmp_path: Path) -> None:
    """A failure in an early stage prevents later stages from running."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, _pkg_path = _make_project(settings, "pipeline-mesh-fail")

    invoked_tools: list[str] = []

    from app import runtime as _rt

    real_invoke = _rt.invoke_tool

    def _failing_invoke(tool: str, _inp: dict[str, Any]) -> dict[str, Any]:
        invoked_tools.append(tool)
        fake = _fake_invoke_tool(real_invoke, mesh_ok=False)
        return fake(tool, _inp)

    with patch("app.runtime.invoke_tool", side_effect=_failing_invoke):
        resp = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.run_simulation_pipeline",
            "input": {
                "project_id": project_id,
                "task_description": "Bracket fixed at bolt holes, 500 N downward on top face",
                "mesh_size_mm": 2.5,
            },
        })

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "error"
    assert data["code"] == "mesh_failed"
    assert "recovery" not in data
    assert "cae.run_solver" not in invoked_tools


@pytest.mark.parametrize("code", ["empty_mesh", "inverted_elements", "gmsh_error"])
def test_pipeline_mesh_recovery(tmp_path: Path, code: str) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, _ = _make_project(settings, "mesh-recovery")

    def fake_mesh(step: Path, work: Path, size: float, **kwargs: Any) -> Path:
        if code == "gmsh_error":
            raise ValueError("empty_mesh inverted_elements timed out")
        if code == "inverted_elements":
            kwargs["quality_out"]["inverted_element_count"] = 1
        empty = work / "empty.inp"
        empty.write_bytes(b"*HEADING\n")
        return empty

    with (
        patch("app.simulation_runner._gmsh_available", return_value=True),
        patch("app.simulation_runner._auto_mesh_size_mm", return_value=(3.0, "automatic")),
        patch("app.simulation_runner._mesh_with_gmsh", side_effect=fake_mesh) as mesh,
    ):
        standalone = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.generate_mesh", "input": {"project_id": project_id},
        }).json()
        mesh.assert_called_once()
        result = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.run_simulation_pipeline", "input": {"project_id": project_id},
        }).json()
    assert mesh.call_count == 2
    assert standalone["code"] == code
    assert result["code"] == "mesh_failed"
    assert list(result["phase_results"]) == ["generate_mesh"]
    if code == "gmsh_error":
        assert "recovery" not in standalone
        assert "recovery" not in result
        return
    if code == "empty_mesh":
        assert "usually a defect" not in standalone["message"]
        assert "3 mm" in standalone["message"]
    recovery = result["recovery"]
    assert standalone["recovery"] == recovery == result["phase_results"]["generate_mesh"]["recovery"]
    assert "once" in recovery["guidance"]
    assert recovery["reason"] == code
    assert recovery["attempted"] == {"mesh_size_mm": 3.0, "element_order": 2}
    assert recovery["tool"] == "cae.generate_mesh"
    if code == "inverted_elements":
        assert standalone["jacobian"]["inverted_element_count"] == 1
        assert recovery["adjustment"] == {"mesh_size_mm": 3.0, "element_order": 1}
        assert "bending" in recovery["guidance"]
    else:
        assert recovery["adjustment"] == {"mesh_size_mm": 1.5, "element_order": 2}
    assert "both revisions" in recovery["guidance"] and "stop" in recovery["guidance"]
    assert "approval" in recovery["constraints"]
    assert "physics" in recovery["constraints"]


def test_pipeline_never_ignores_order_override(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, _ = _make_project(settings, "explicit-order")
    with patch("app.simulation_runner._mesh_with_gmsh") as mesh:
        for tool, order in [("cae.run_simulation_pipeline", 1), ("cae.generate_mesh", 1.5)]:
            result = client.post("/api/agent/invoke-tool", json={
                "tool": tool, "input": {"project_id": project_id, "element_order": order},
            }).json()
            assert result["code"] == "bad_input" and "element_order" in result["message"]
        mesh.assert_not_called()


def test_pipeline_fails_fast_with_root_cause_on_preprocessing_error(tmp_path: Path) -> None:
    """A structured ai_preprocessing error (e.g. missing LLM API key) must stop
    the pipeline immediately and surface the root cause — not continue to deck
    generation and die with a misleading 'missing setup' message."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, _pkg_path = _make_project(settings, "pipeline-preprocess-fail")

    invoked_tools: list[str] = []

    from app import runtime as _rt

    real_invoke = _rt.invoke_tool

    def _failing_invoke(tool: str, _inp: dict[str, Any]) -> dict[str, Any]:
        invoked_tools.append(tool)
        fake = _fake_invoke_tool(real_invoke, preprocess_ok=False)
        return fake(tool, _inp)

    with patch("app.runtime.invoke_tool", side_effect=_failing_invoke):
        resp = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.run_simulation_pipeline",
            "input": {
                "project_id": project_id,
                "task_description": "Cantilever fixed at xmin, 50 N downward at xmax",
                "mesh_size_mm": 6,
            },
        })

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "error"
    assert data["code"] == "preprocessing_failed"
    assert "recovery" not in data
    assert "API key is required" in data["message"]
    assert "cae.apply_setup_patch" in data["message"]  # actionable fallback
    phase = data["phase_results"]["ai_preprocessing"]
    assert phase["ok"] is False
    assert "API key is required" in (phase["message"] or "")
    assert "cae.generate_mesh" not in invoked_tools
    assert "cae.generate_solver_input" not in invoked_tools
    assert "cae.run_solver" not in invoked_tools


def _append_to_package(pkg_path: Path, member: str, content: str) -> None:
    """Append a member to an existing zip package."""
    import shutil

    tmp = pkg_path.with_suffix(".tmp")
    with zipfile.ZipFile(pkg_path, "r") as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.writestr(member, content)
    shutil.move(str(tmp), str(pkg_path))


@pytest.mark.parametrize(
    "outcome", [
        "completed", "nonzero", "launch_error", "timeout", "timeout_bytes", "timeout_text",
        "timeout_large", "timeout_unknown", "timeout_modal", "timeout_error", "timeout_singular",
        "nonzero_large", "extraction_error", "unavailable",
    ],
)
def test_pipeline_uses_real_solver_verdict(tmp_path: Path, outcome: str) -> None:
    """Tool execution is not solver success; retain the cause and run evidence."""
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings, f"pipeline-{outcome}")
    run_id = "run_001"
    run_prefix = f"simulation/runs/{run_id}"
    deck = "*FREQUENCY\n" if outcome == "timeout_modal" else "*HEADING\n"
    _append_to_package(pkg_path, f"{run_prefix}/solver_input.inp", deck)
    budget = 3600 if outcome == "timeout_modal" else 121
    trusted = ("results/computed_metrics.json", "results/result_summary.json",
               "simulation/runs/run_000/outputs/result.frd")
    if outcome.startswith("timeout"):
        for member in trusted:
            _append_to_package(pkg_path, member, "{}")

    from app import agent_activity, runtime as _rt

    real_invoke = _rt.invoke_tool
    fake = _fake_invoke_tool(real_invoke)
    solver_results: list[dict[str, Any]] = []

    def _invoke(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
        if tool == "cae.run_solver":
            result = real_invoke(tool, inp)
            solver_results.append(result)
            return result
        return fake(tool, inp)

    def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert isinstance(kwargs["env"], dict)
        if outcome == "launch_error":
            raise FileNotFoundError("ccx not found")
        if outcome in {"timeout", "timeout_modal"}:
            for suffix in ("frd", "dat"):
                (Path(kwargs["cwd"]) / f"solver_input.{suffix}").write_bytes(b"partial")
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if outcome == "timeout_unknown":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=b"progress \xff\n" * 4000)
        if outcome in {"timeout_error", "timeout_singular"}:
            clue = b"*ERROR: invalid material" if outcome == "timeout_error" else b"SINGULAR MATRIX"
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], stderr=clue)
        if outcome in {"timeout_bytes", "timeout_text"}:
            stdout = b"solver stdout: \xff\n" if outcome == "timeout_bytes" else "solver stdout: \ufffd\n"
            stderr = b"solver stderr: \xff\n" if outcome == "timeout_bytes" else "solver stderr: \ufffd\n"
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=stdout, stderr=stderr)
        if outcome in {"timeout_large", "nonzero_large"}:
            stdout = "*ERROR: custom cause " + "x" * 20000 + " cause end\n"
            stderr = "y" * 20000 + "\nSINGULAR MATRIX\n" + "y" * 20000
            if outcome == "timeout_large":
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=stdout.encode(), stderr=stderr.encode())
            return subprocess.CompletedProcess(cmd, 3, stdout=stdout, stderr="")
        if outcome == "extraction_error":
            (Path(kwargs["cwd"]) / "solver_input.frd").write_text("invalid FRD", encoding="utf-8")
        return subprocess.CompletedProcess(
            cmd, 1 if outcome == "nonzero" else 0,
            stdout="*ERROR: SINGULAR MATRIX timed out\n" if outcome == "nonzero" else "", stderr="",
        )

    with (
        patch("app.runtime.invoke_tool", side_effect=_invoke),
        patch("app.runtime_tool_registry.resolve_ccx_command", return_value=([] if outcome == "unavailable" else ["ccx"], {})),
        patch("subprocess.run", side_effect=_run) as run,
        patch("app.aieng_bridge.extract_frd_solver_results", side_effect=ValueError("invalid FRD")) as frd,
        patch("app.aieng_bridge.extract_dat_solver_results") as dat,
        patch("app.aieng_bridge.refresh_cae_result_summary") as summary,
        patch("app.aieng_bridge.refresh_preprocessing_summary"),
    ):
        response = client.post("/api/agent/invoke-tool", json={
            "tool": "cae.run_simulation_pipeline",
            "input": {"project_id": project_id, "run_id": run_id, "timeout_seconds": budget},
        })

    assert response.status_code == 200
    result = response.json()
    events = agent_activity.recent(project_id)
    completed = next(e for e in events if e["type"] == "tool_completed")
    failures = [e for e in events if e["type"] == "tool_failed"]
    assert completed["status"] == result["status"]
    assert completed["message"] == result["message"]

    assert solver_results, result
    solver_result, = solver_results
    assert result["run_id"] == run_id
    assert result["solver_execution_performed"] is (outcome != "unavailable")
    assert run.call_count == (0 if outcome == "unavailable" else 1)
    if outcome.startswith("timeout"):
        assert result["code"] == "solver_failed"
        recovery = result["recovery"]
        assert recovery["reason"] == "solver_timeout"
        assert recovery["attempted"] == {"timeout_seconds": budget}
        assert "approval" in recovery["constraints"]
        assert "fresh" in recovery["constraints"]
        if outcome in {"timeout_error", "timeout_singular", "timeout_large"}:
            assert recovery["adjustment"] is None
            assert "inspect" in recovery["guidance"]
            clues = " ".join(solver_result["diagnosis"]).lower()
            if outcome != "timeout_error":
                assert "singular" in clues
            if outcome != "timeout_singular":
                assert "*error:" in clues
        elif budget == 3600:
            assert recovery["adjustment"] is None
            assert "Stop" in recovery["guidance"]
        else:
            assert "reuse a valid current mesh" in recovery["guidance"]
            assert budget < recovery["adjustment"]["timeout_seconds"] <= 3600
        assert "timed out" in solver_result["diagnosis"][0]
        assert "No specific failure" not in str(solver_result)
        assert "access-violation" not in str(solver_result)
        assert "terminated" not in str(solver_result)
        frd.assert_not_called()
        dat.assert_not_called()
        summary.assert_not_called()
        with zipfile.ZipFile(pkg_path) as zf:
            assert not any(name.startswith(f"{run_prefix}/outputs/") for name in zf.namelist())
            assert all(zf.read(member) == b"{}" for member in trusted)
            assert json.loads(zf.read(f"{run_prefix}/solver_run.json"))["output_files"] == []
    else:
        assert "recovery" not in result
    if outcome == "completed":
        assert result["ok"] is True
        assert result["status"] == "ok"
        assert solver_result["status"] == "completed"
        assert "extracted_metrics" not in solver_result
        assert result["metrics"] == {}  # A completed solve need not yield metrics.
        assert not failures
        return

    assert solver_result["ok"] is (outcome != "unavailable")
    assert solver_result["status"] == ("error" if outcome == "unavailable" else "failed")
    assert result["ok"] is False
    assert result["status"] == "error"
    failed, = failures
    assert failed["code"] == result["code"]
    assert failed["message"] == result["message"]
    assert failed["diagnostic"]["message"] == result["message"]
    assert "completed" not in result["message"].lower()
    assert "metrics" not in result
    assert result["phase_results"]["run_solver"] == solver_result
    assert solver_result["receipt"]["status"] == "error"
    if outcome == "unavailable":
        assert result["code"] == "solver_not_found"
        assert "AIENG_CCX_CMD" in result["message"]
        return

    cause = {
        "nonzero": "singular",
        "launch_error": "ccx not found",
        "timeout": "timed out",
        "timeout_singular": "timed out",
        "timeout_error": "timed out",
        "timeout_modal": "timed out",
        "timeout_bytes": "timed out",
        "timeout_text": "timed out",
        "timeout_large": "timed out",
        "timeout_unknown": "timed out",
        "nonzero_large": "custom cause",
        "extraction_error": "invalid frd",
    }[outcome]
    assert cause in result["message"].lower()
    if outcome == "timeout_unknown":
        diagnosis_text = " ".join(solver_result["diagnosis"]).lower()
        assert "exited" not in diagnosis_text
        assert "return code" not in diagnosis_text
        assert "solver_log" not in diagnosis_text
    if outcome in {"timeout_large", "nonzero_large"}:
        assert len(json.dumps(solver_result["diagnosis"])) < 3000
        assert len(result["message"]) < 4000
        if outcome == "timeout_large":
            assert "singular" in " ".join(solver_result["diagnosis"]).lower()
        else:
            assert "cause end" in " ".join(solver_result["diagnosis"])
    if outcome == "launch_error":
        assert result["code"] == "solver_subprocess_error"
    assert any(a["path"] == f"{run_prefix}/solver_log.txt" for a in solver_result["changed_artifacts"])
    with zipfile.ZipFile(pkg_path) as zf:
        record = json.loads(zf.read(f"{run_prefix}/solver_run.json"))
        log = zf.read(f"{run_prefix}/solver_log.txt").decode("utf-8")
    assert record["state"] == ("completed" if outcome == "extraction_error" else "failed")
    assert record["return_code"] == solver_result["return_code"]
    if outcome != "extraction_error":  # Run metadata is written before extraction.
        assert record["errors"] == solver_result["errors"]
    assert record["diagnosis"] == solver_result["diagnosis"]
    assert record["log_file"] == f"{run_prefix}/solver_log.txt"
    assert str(solver_result["return_code"]) in log
    if outcome in {"timeout_large", "nonzero_large"}:
        assert "x" * 20000 + " cause end" in log  # Persisted evidence is not truncated.
        if outcome == "timeout_large":
            assert "y" * 20000 + "\nSINGULAR MATRIX\n" + "y" * 20000 in log.replace("\r\n", "\n")
    if outcome in {"timeout_bytes", "timeout_text"}:
        assert "solver stdout: \ufffd" in log.splitlines()
        assert "solver stderr: \ufffd" in log.splitlines()


@pytest.mark.parametrize("outcome", ["success", "native_code", "burst", "again", "missing", "reported", "timeout",
                                     "partial", "counted"])
def test_pipeline_silent_crash(tmp_path: Path, outcome: str) -> None:
    from app import runtime
    from app.runtime_registry.cae import _counted_analysis

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings, "crash")
    prefix = "simulation/runs/run_001"
    _append_to_package(package, f"{prefix}/solver_input.inp", "*STATIC\n")
    if outcome == "counted":
        _append_to_package(package, f"{prefix}/outputs/result.dat", "previous")
    real = runtime.invoke_tool
    fake = _fake_invoke_tool(real)

    def invoke(tool, inp):
        return (real if tool == "cae.run_solver" else fake)(tool, inp)

    decks = []
    wrapper = "ERROR conda.cli.main_run:execute(49): `conda run ccx solver_input` failed. (See above for error)"
    if outcome in {"again", "native_code"}:
        wrapper = ""  # Direct ccx launch.
    # ccx 2.24 started without conda, at the same point of the log (#549).
    crash_code = 0xC0000090 if outcome == "native_code" else 0xFFFFFFFF

    def launch(cmd, cwd, timeout, **kwargs):
        deck = Path(cwd) / "solver_input.inp"
        decks.append(deck.read_bytes())
        if run.call_count == 1:
            deck.write_bytes(b"changed")
            deck.with_suffix(".dat").write_bytes(b"partial")
            if outcome == "partial":
                deck.with_suffix(".frd").write_bytes(b"partial")
            error = "*ERROR: invalid set\n" if outcome == "reported" else ""
            return subprocess.CompletedProcess(cmd, crash_code, "property cards: 0", error + wrapper)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        if outcome == "again" or (outcome == "burst" and run.call_count < 5):
            return subprocess.CompletedProcess(cmd, 4294967295, "property cards: 0", "")
        if outcome in {"success", "native_code", "burst"}:
            deck.with_suffix(".frd").write_bytes(b"fresh")
        return subprocess.CompletedProcess(cmd, 0, "done", "")

    with (
        patch("app.runtime.invoke_tool", side_effect=invoke),
        patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["ccx"], {})),
        patch("subprocess.run", side_effect=launch) as run,
        patch("app.aieng_bridge.extract_frd_solver_results", return_value={}) as extract,
    ):
        token = _counted_analysis.set(outcome == "counted")
        try:
            result = real("cae.run_simulation_pipeline", {"project_id": project_id, "run_id": "run_001"})
        finally:
            _counted_analysis.reset(token)

    retried = outcome not in {"reported", "partial", "counted"}
    assert run.call_count == (5 if outcome in {"burst", "again"} else 1 + retried)
    assert decks == [b"*STATIC\n"] * run.call_count
    assert 0 < run.call_args.kwargs["timeout"] <= 180
    assert result["ok"] is (outcome in {"success", "native_code", "burst"}), result
    assert extract.call_count == int(result["ok"])
    if outcome == "timeout":
        assert result["recovery"]["reason"] == "solver_timeout"
    with zipfile.ZipFile(package) as zf:
        record = json.loads(zf.read(f"{prefix}/solver_run.json"))
        log = zf.read(f"{prefix}/solver_log.txt").decode()
        if wrapper:
            assert wrapper in log
        if outcome == "reported":
            assert "*ERROR: invalid set" in log
            assert "invalid set" in str(record["diagnosis"])
        assert record["output_files"] == ([f"{prefix}/outputs/result.frd"] if result["ok"] else [])
        if not result["ok"]:
            assert "artifact_sha256" not in record
            assert "extracted_metrics" not in result["phase_results"]["run_solver"]
        if outcome == "partial":
            assert zf.read(f"{prefix}/outputs/result.frd") == b"partial"
            assert zf.read(f"{prefix}/outputs/result.dat") == b"partial"
        if outcome == "counted":
            assert zf.read(f"{prefix}/outputs/result.dat") == b"previous"
        if retried:
            assert f"{prefix}/outputs/result.dat" not in zf.namelist()
        for source in (record, result["phase_results"]["run_solver"]):
            assert str(source.get("warnings")).count("retry") == retried  # said once per run


@pytest.mark.parametrize("returncode", [0, 3, pytest.param(None, id="timeout")])
def test_run_solver_records_undecodable_process_diagnostics(tmp_path, monkeypatch, returncode) -> None:
    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "solver-diagnostics")
    run_prefix = "simulation/runs/run_001"
    _append_to_package(pkg_path, f"{run_prefix}/solver_input.inp", "*HEADING\n")

    from app import runtime

    real_run = subprocess.run

    def run_utf8(*args, **kwargs):
        return real_run(*args, encoding="utf-8", **kwargs)

    code = (
        "import os, sys; "
        "os.write(1, b'solver stdout: \\xff\\n'); "
        "os.write(2, b'solver stderr: \\xff\\n'); "
        + ("import time; time.sleep(10)" if returncode is None else f"sys.exit({returncode})")
    )
    monkeypatch.setattr("app.runtime_tool_registry.resolve_ccx_command",
                        lambda: ([sys.executable, "-c", code], {}))
    monkeypatch.setattr(subprocess, "run", run_utf8)
    result = runtime.invoke_tool("cae.run_solver", {
        "project_id": project_id, "run_id": "run_001",
        "input_deck_path": f"{run_prefix}/solver_input.inp",
        "extract_results": False, "refresh_summary": False,
        "timeout_seconds": 1,
    })

    assert result["status"] == ("completed" if returncode == 0 else "failed"), result
    assert result["solver_execution_performed"] is True
    expected_code = -1 if returncode is None else returncode
    assert result["return_code"] == expected_code
    if returncode is None:
        assert any("timed out" in error for error in result["errors"])
    with zipfile.ZipFile(pkg_path) as zf:
        record = json.loads(zf.read(f"{run_prefix}/solver_run.json"))
        log = zf.read(f"{run_prefix}/solver_log.txt").decode("utf-8")
    assert record["state"] == result["status"]
    assert record["return_code"] == expected_code
    assert "solver stdout: \ufffd" in log.splitlines()
    assert "solver stderr: \ufffd" in log.splitlines()


def test_pipeline_without_a_run_id_writes_a_new_run_and_overwrites_nothing(tmp_path: Path) -> None:
    """The one-call re-solve after an edit must not destroy the baseline run.

    The defaults were run_id "pipeline_run_001" and overwrite=True, so a second
    call replaced the first run's deck and results — the comparison an edit is
    for became impossible, on the path that is supposed to be the short one.
    """
    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "pipeline-defaults")
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/runs/run_001/solver_input.inp", "*HEADING\n")

    from app import runtime as _rt

    real_invoke = _rt.invoke_tool
    calls: dict[str, dict[str, Any]] = {}
    fake = _fake_invoke_tool(real_invoke)

    def _recording(tool: str, inp: dict[str, Any]) -> Any:
        calls[tool] = dict(inp)
        return fake(tool, inp)

    with patch("app.runtime.invoke_tool", side_effect=_recording):
        result = _rt.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id, "mesh_size_mm": 2.5})

    assert result["status"] == "ok"
    for tool in ("cae.generate_solver_input", "cae.run_solver"):
        assert calls[tool]["run_id"] == "run_002", f"{tool} must target the next free run"
    assert calls["cae.generate_solver_input"].get("overwrite") is False


@pytest.mark.parametrize(("first", "previous", "current", "incomplete"), [
    ("value_demo_run_001", "run_002", "run_001", ()),
    ("value_demo_run_020", "run_002", "run_001", ("run_998", "run_999")),
    ("run_2", "run_10", "run_11", ()),
    ("run_002", "run_001", "run_003", ()),
])
def test_pipeline_compares_latest_prior_result(tmp_path: Path, first, previous, current, incomplete) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "pipeline-history")
    with zipfile.ZipFile(pkg_path, "a") as zf:
        for day, run in enumerate((first, previous, current, *incomplete), 1):
            root = f"simulation/runs/{run}"
            zf.writestr(f"{root}/solver_run.json", json.dumps({
                "state": "completed", "solved": run != "run_998",
                "finished_at": f"2026-01-0{day}T00:00:00+00:00",
            }))
            if run != "run_999":
                zf.writestr(f"{root}/outputs/result.frd", "fixture")

    fake = _fake_invoke_tool(_rt.invoke_tool)

    def invoke(tool, inp):
        if tool == "cae.compare_runs":
            assert inp["current_run"] == current
            return {"status": "ok"}
        return fake(tool, inp)

    with patch("app.runtime.invoke_tool", side_effect=invoke):
        result = _rt.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id, "run_id": current})
    assert result["change_since_previous_run"]["baseline_run"] == previous


@pytest.mark.parametrize(("types", "baseline"), [
    (("static", "modal", "static"), "run_001"),
    (("static", "buckling", "modal"), None),
    (("modal", "static", None), "run_002"),  # a run without a recorded type is compared as before
    ((None, "modal", "static"), "run_001"),
])
def test_pipeline_compares_runs_of_one_analysis_type(tmp_path: Path, types, baseline) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "pipeline-types")
    with zipfile.ZipFile(pkg_path, "a") as zf:
        for day, analysis in enumerate(types, 1):
            root = f"simulation/runs/run_{day:03d}"
            zf.writestr(f"{root}/solver_run.json", json.dumps({
                "state": "completed", "solved": True, "analysis_type": analysis,
                "finished_at": f"2026-01-0{day}T00:00:00+00:00"}))
            zf.writestr(f"{root}/outputs/result.frd", "fixture")

    fake = _fake_invoke_tool(_rt.invoke_tool)
    with patch("app.runtime.invoke_tool",
               side_effect=lambda tool, inp: {"status": "ok"} if tool == "cae.compare_runs" else fake(tool, inp)):
        result = _rt.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id, "run_id": "run_003"})
    assert result["status"] == "ok"
    assert (result.get("change_since_previous_run") or {}).get("baseline_run") == baseline


@pytest.mark.parametrize(("key", "nset"), [
    ("load_set_displacements", "LOAD_001"),
    ("boundary_set_displacements", "MOTOR"),
    ("thermal_cycle", "END"),
])
def test_pipeline_after_an_edit_remeshes_at_the_previous_size_and_reports_the_change(
    tmp_path: Path, key: str, nset: str,
) -> None:
    """Edit -> one pipeline call is the whole re-analysis.

    The caller passes no mesh size and no run id. A mesh older than the geometry
    is regenerated at the size it was built with (it used to be reused, and the
    deck refused it as stale_mesh), and the result carries the metrics and the
    before/after against the previous completed run, so no further call is
    needed to answer "what changed".
    """
    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "pipeline-after-edit")
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/mesh/mesh.inp", "*NODE\n")
        zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({"target_size_mm": 3.0, "element_order": 1}))
        zf.writestr("simulation/runs/run_001/solver_run.json", json.dumps({"state": "completed", "solved": True}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", "fixture")

    from app import runtime as _rt

    calls: dict[str, dict[str, Any]] = {}
    fake = _fake_invoke_tool(_rt.invoke_tool)

    samples = {
        "run_id": "run_002", "unit": "mm",
        "sets": {nset: {"Uz": {"min": {"value": -0.18, "node": 5}}}},
    }

    if key == "thermal_cycle":
        samples["samples"] = [{"time_s": 1.0, "sets": samples.pop("sets")}]

    def _recording(tool: str, inp: dict[str, Any]) -> Any:
        calls[tool] = dict(inp)
        if tool == "cae.run_solver":
            return {**fake(tool, inp), "extracted_metrics": {key: samples, "load_cases": [
                {"id": "load_case_001", "metrics": {"max_displacement": {"value": 0.29, "unit": "mm", "basis": "x"}}},
            ]}}
        if tool == "cae.compare_runs":
            return {"status": "ok", "geometry_changed": True, "binding_count_changed": False, "warnings": [],
                    "comparison": [{"metric": "max_displacement", "load_case_id": "load_case_001",
                                    "before": 2.3, "after": 0.29, "unit": "mm", "percent_change": -87.4}]}
        return fake(tool, inp)

    with (
        patch("app.runtime.invoke_tool", side_effect=_recording),
        patch("app.runtime_registry.cae._stale_mesh_revisions", return_value=(0, 1)),
    ):
        result = _rt.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id})

    assert result["status"] == "ok"
    assert result["mesh_regenerated"] == {"done": True, "reason": "mesh predates the current geometry"}
    assert calls["cae.generate_mesh"]["mesh_size_mm"] == 3.0
    assert calls["cae.generate_mesh"]["element_order"] == 1
    assert result["run_id"] == "run_002"
    assert result[key] == samples
    assert result["metrics"] == {"load_case_001": {"max_displacement": {"value": 0.29, "unit": "mm"}}}
    change = result["change_since_previous_run"]
    assert (change["baseline_run"], change["geometry_changed"]) == ("run_001", True)
    assert change["changes"][0]["percent_change"] == -87.4
    assert calls["cae.compare_runs"] == {"project_id": project_id, "baseline_run": "run_001", "current_run": "run_002"}


@pytest.mark.parametrize(("x_after", "singular", "stored_run", "expected"), [
    (10.0, False, "run_001", "10 mm apart"),
    (0.5, True, "run_001", "sharp concave edge"),
    (10.0, False, "run_000", None),  # Regions of another run say nothing about the baseline.
    (0.5, False, "run_001", None),
])
def test_a_stress_change_between_two_places_is_not_credited_to_the_edit(
    tmp_path: Path, x_after: float, singular: bool, stored_run: str, expected: str | None,
) -> None:
    """A hook's peak fell 12 % after a 0.2 mm edit because it had moved to another corner 10 mm away."""
    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "pipeline-stress-change")

    def regions(x: float, run: str) -> dict[str, Any]:
        return {"status": "ok", "field": "stress", "source_frd": f"simulation/runs/{run}/outputs/result.frd",
                "clusters": [{"magnitude": {"value": 0.2}, "peak_location": {"x": x, "y": 0.0, "z": 0.0}}]}

    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/mesh/mesh.inp", "*NODE\n")
        zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({"target_size_mm": 2.5}))
        zf.writestr("simulation/runs/run_001/solver_run.json", json.dumps({"state": "completed", "solved": True}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", "fixture")
        zf.writestr("results/field_regions.json", json.dumps(regions(0.0, stored_run)))

    from app import runtime as _rt

    fake = _fake_invoke_tool(_rt.invoke_tool)

    def _solved(tool: str, inp: dict[str, Any]) -> Any:
        if tool == "cae.run_solver":
            return {**fake(tool, inp), "extracted_metrics": {"load_cases": [
                {"id": "load_case_001", "metrics": {"max_von_mises_stress": {"value": 0.2, "unit": "MPa"}}}]}}
        if tool == "cae.compare_runs":
            return {"status": "ok", "geometry_changed": True, "comparison": [], "warnings": ["kept"]}
        if tool == "cae.extract_field_regions":
            after = regions(x_after, "run_002")
            after["clusters"][0]["peak_singularity"] = {"singular": singular}
            return after
        return fake(tool, inp)

    with (
        patch("app.runtime.invoke_tool", side_effect=_solved),
        patch("app.runtime_registry.cae._stale_mesh_revisions", return_value=None),
    ):
        result = _rt.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id})

    kept, *added = result["change_since_previous_run"]["warnings"]
    assert kept == "kept" and len(added) == (expected is not None)
    assert expected is None or expected in added[0]


def test_pipeline_keeps_a_current_mesh(tmp_path: Path) -> None:
    """A mesh built for the current geometry is reused, not regenerated."""
    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "pipeline-current-mesh")
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/mesh/mesh.inp", "*NODE\n")

    from app import runtime as _rt

    calls: list[str] = []
    fake = _fake_invoke_tool(_rt.invoke_tool)

    def _recording(tool: str, inp: dict[str, Any]) -> Any:
        calls.append(tool)
        return fake(tool, inp)

    with (
        patch("app.runtime.invoke_tool", side_effect=_recording),
        patch("app.runtime_registry.cae._stale_mesh_revisions", return_value=None),
    ):
        result = _rt.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id})

    assert result["status"] == "ok"
    assert "cae.generate_mesh" not in calls
    assert result["mesh_regenerated"] == {"done": False, "reason": None}


@pytest.mark.parametrize(("with_mesh", "expected"), [(True, [6.0, 4.243, 3.0]), (False, None)])
def test_mesh_convergence_without_sizes_studies_the_current_mesh(tmp_path: Path, with_mesh, expected) -> None:
    """Asked bare, the convergence study refines around the mesh in use.

    Three of nine 2026-11-05 agent runs called cae.mesh_convergence without
    mesh_sizes and were refused. With a mesh, its size is the finest level and
    two coarser ones follow at r = sqrt(2); without one it still refuses.
    """
    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, f"convergence-{with_mesh}")
    if with_mesh:
        with zipfile.ZipFile(pkg_path, "a") as zf:
            zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({"target_size_mm": 3.0}))

    from app import runtime as _rt

    seen: dict[str, Any] = {}

    def _fake_convergence(_settings, _pid, *, mesh_sizes, **_kw):
        seen["sizes"] = mesh_sizes
        return {"status": "ok"}

    with patch("app.mesh_convergence_runner.run_mesh_convergence", side_effect=_fake_convergence):
        result = _rt.invoke_tool("cae.mesh_convergence", {"project_id": project_id})

    if expected is None:
        assert result["code"] == "bad_input" and "sizes" not in seen
    else:
        assert seen["sizes"] == expected
        assert result["mesh_sizes_defaulted"] == expected


def test_edit_review_reaches_sizing_tool_without_applying(tmp_path: Path) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg = _make_project(settings, "edit-review")
    original = pkg.read_bytes()
    tool = "opt.sizing_sweep"
    schema = next(t["input_schema"] for t in runtime.list_tools_for_mcp() if t["name"] == tool)
    assert schema["properties"]["verify_edits"]["default"] is False
    args = dict(project_id=project_id, featureId="rib", parameterName="height", values=[3, 4],
                mesh_size_mm=2, stress_limit=120, safety_factor=2, displacement_limit=0.1,
                density=2700, cnc_access={"tool_diameter_mm": 6, "directions": [[0, 0, 1]]})
    with patch("app.sizing_sweep_runner.run_sizing_sweep", return_value={"status": "ok"}) as sweep:
        runtime.invoke_tool(tool, args)
        assert sweep.call_args.kwargs["verify_edits"] is False
        sweep.return_value = {"status": "ok", "edit_review": {"verified": False, "solve_count": 1}}
        result = runtime.invoke_tool(tool, {**args, "verify_edits": True})
        saved = json.loads((pkg.parent / result["review_file"]).read_text(encoding="utf-8"))
        assert saved["edit_review"] == result["edit_review"]
        assert pkg.read_bytes() == original
        assert sweep.call_args.kwargs["verify_edits"] is True
        assert sweep.call_args.kwargs["apply_winner"] is False
        assert sweep.call_args.kwargs["cnc_access"] == args["cnc_access"]


def test_mesh_convergence_local_budget_option(tmp_path: Path) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, _ = _make_project(settings, "local-budget")
    tool = "cae.mesh_convergence"
    schema = next(t["input_schema"] for t in runtime.list_tools_for_mcp() if t["name"] == tool)
    assert schema["properties"]["auto_local"]["default"] is True
    args = dict(project_id=project_id, mesh_sizes=[4, 2, 1])
    with patch("app.mesh_convergence_runner.run_mesh_convergence", return_value={"status": "ok"}) as study:
        runtime.invoke_tool(tool, args)
        assert study.call_args.kwargs["auto_local"] is True
        runtime.invoke_tool(tool, {**args, "auto_local": False})
        assert study.call_args.kwargs["auto_local"] is False


def test_auto_order_tool_uses_one_credible_series(tmp_path: Path) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg = _make_project(settings, "auto-order")
    tool = "cae.mesh_convergence"
    schema = next(t["input_schema"] for t in runtime.list_tools_for_mcp() if t["name"] == tool)
    assert schema["properties"]["auto_order"]["default"] is False
    args = dict(project_id=project_id, mesh_sizes=[8, 4, 2, 1], auto_order=True)
    calls = []

    def solve(path, *, element_order, mesh_size_mm, **kwargs):
        calls.append((element_order, mesh_size_mm))
        i = [8, 4, 2, 1].index(mesh_size_mm)
        return dict(status="success", solver_executed=True, mesh_size_mm=mesh_size_mm,
                    element_order=element_order, element_count=1000 * 8**i,
                    mesh_accuracy={"band": "reliable"},
                    metrics={"max_displacement": [6.25, 9.25, 10, 10.1875][i]})

    with patch("app.simulation_runner.solve_package_static", side_effect=solve):
        for invalid in ({"auto_order": "false"}, {"metrics": ["max_von_mises_stress"]},
                        {"timeout": 1.5}, {"safety_factor": True}):
            assert runtime.invoke_tool(tool, {**args, **invalid})["code"] == "bad_input"
        assert not calls
        result = runtime.invoke_tool(tool, args)
    assert calls == [(1, 8), (1, 4), (1, 2)]
    assert result["overall_verdict"] == "converged"
    assert set(result["convergence"]) == {"max_displacement"}
    with zipfile.ZipFile(pkg) as zf:
        saved = json.loads(zf.read("analysis/mesh_convergence_report.json"))
    assert saved["solves"] == result["solves"]


def test_pipeline_refuses_a_missing_setup_before_meshing(tmp_path: Path) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings, "no-setup", with_setup=False)
    before = package.read_bytes()

    result = runtime.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id})

    assert result["code"] == "missing_setup"
    assert "cae.setup_static" in result["message"]
    assert package.read_bytes() == before
