"""Runtime runs, approvals, capability profile, workflows and CAE summaries."""

import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import runtime as _rt
from app.main import (
    Settings,
    app,
    create_app,
    default_project,
    project_dir,
    save_project,
)

from _api_support import _WORKSPACE_ROOT, _make_patch_settings, _make_runtime_settings


# ── runtime tests ──────────────────────────────────────────────────────────────

def test_runtime_run_completed_with_registered_tool(tmp_path: Path) -> None:
    called: list[dict] = []

    def fake_tool(inp: dict, ctx: dict) -> dict:
        called.append({"inp": inp, "ctx": ctx})
        return {"result": "ok", "data": 42}

    _rt.register_tool("test.echo", fake_tool)
    try:
        run = _rt.RunRecord(
            run_id="test001",
            message="echo test",
            created_at="2026-01-01T00:00:00+00:00",
            status="pending",
        )
        # Override plan to use our registered test tool
        run.plan = [{"name": "test.echo", "description": "echo", "input": {"x": 1}}]
        _rt._STORE.pop("test001", None)

        # patch build_plan to return our custom step
        original_build = _rt.build_plan
        _rt.build_plan = lambda msg, pid: [{"name": "test.echo", "description": "echo", "input": {"x": 1}}]
        try:
            result = _rt.execute_run(run, {})
        finally:
            _rt.build_plan = original_build

        assert result.status == "completed"
        assert len(result.tool_results) == 1
        assert result.tool_results[0].status == "success"
        assert result.tool_results[0].output == {"result": "ok", "data": 42}
        event_types = [e.type for e in result.events]
        assert "run_started" in event_types
        assert "tool_started" in event_types
        assert "tool_succeeded" in event_types
        assert "run_completed" in event_types
        assert called[0]["inp"] == {"x": 1}
    finally:
        _rt._REGISTRY.pop("test.echo", None)
        _rt._STORE.pop("test001", None)


def test_runtime_run_failed_tool_produces_error_event(tmp_path: Path) -> None:
    def boom_tool(inp: dict, ctx: dict) -> dict:
        raise ValueError("something went wrong")

    _rt.register_tool("test.boom", boom_tool)
    try:
        original_build = _rt.build_plan
        _rt.build_plan = lambda msg, pid: [{"name": "test.boom", "description": "fail", "input": {}}]
        try:
            run = _rt.RunRecord(
                run_id="test002",
                message="boom",
                created_at="2026-01-01T00:00:00+00:00",
                status="pending",
            )
            _rt._STORE.pop("test002", None)
            result = _rt.execute_run(run, {})
        finally:
            _rt.build_plan = original_build

        assert result.status == "failed"
        assert len(result.errors) == 1
        assert "ValueError" in result.errors[0]
        assert "something went wrong" in result.errors[0]
        event_types = [e.type for e in result.events]
        assert "tool_failed" in event_types
        assert "run_failed" in event_types
        failed_ev = next(e for e in result.events if e.type == "tool_failed")
        assert failed_ev.payload["tool"] == "test.boom"
        assert failed_ev.payload["error"] == result.errors[0]
        assert failed_ev.payload["code"] == "tool_execution_error"
        assert failed_ev.payload["message"] == result.errors[0]
        assert failed_ev.payload["diagnostic"]["code"] == "tool_execution_error"
        assert failed_ev.payload["diagnostic"]["remediation"]
        assert result.tool_errors[0].details["code"] == "tool_execution_error"
    finally:
        _rt._REGISTRY.pop("test.boom", None)
        _rt._STORE.pop("test002", None)


def test_runtime_run_status_readable_after_execution(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/runtime/runs",
        json={"message": "inspect package"},
    )
    assert response.status_code == 200
    run_id = response.json()["run_id"]

    get_resp = client.get(f"/api/runtime/runs/{run_id}")
    assert get_resp.status_code == 200
    fetched = get_resp.json()
    assert fetched["run_id"] == run_id
    assert fetched["status"] in ("completed", "failed", "awaiting_approval")

    events_resp = client.get(f"/api/runtime/runs/{run_id}/events")
    assert events_resp.status_code == 200
    events = events_resp.json()
    assert isinstance(events, list)
    assert any(e["type"] == "run_started" for e in events)


def test_runtime_run_not_found_returns_404(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    assert client.get("/api/runtime/runs/doesnotexist").status_code == 404
    assert client.get("/api/runtime/runs/doesnotexist/events").status_code == 404


def test_runtime_inspect_package_tool_via_endpoint(monkeypatch, tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("rt-test"))

    monkeypatch.setattr(
        "app.main.resolve_provider_bundle",
        lambda s, overrides=None: ({}, s, type("P", (), {"probe_capabilities": lambda *a, **kw: {}})()),
    )
    monkeypatch.setattr("app.main.runtime_status", lambda s: {"provider": "mock", "ready": False})

    client = TestClient(create_app(settings))
    response = client.post(
        "/api/runtime/runs",
        json={"message": "inspect the package", "project_id": project["id"]},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["project_id"] == project["id"]
    assert any(tc["name"] == "aieng.inspect_package" for tc in data["tool_calls"])
    assert data["status"] in ("completed", "failed")


# ── Phase 1 hardening tests ────────────────────────────────────────────────────

def test_runtime_run_is_persisted_after_creation(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    response = client.post("/api/runtime/runs", json={"message": "inspect package"})
    assert response.status_code == 200
    run_id = response.json()["run_id"]

    state_dir = tmp_path / "data" / "runtime" / "runs"
    run_file = state_dir / f"{run_id}.json"
    assert run_file.exists(), "run should be persisted to disk"
    persisted = json.loads(run_file.read_text(encoding="utf-8"))
    assert persisted["run_id"] == run_id
    assert persisted["status"] in ("completed", "failed", "awaiting_approval")


def test_runtime_run_listing_endpoint(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp1 = client.post("/api/runtime/runs", json={"message": "inspect package"})
    assert resp1.status_code == 200
    run_id = resp1.json()["run_id"]

    list_resp = client.get("/api/runtime/runs")
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert isinstance(items, list)
    found = next((r for r in items if r["run_id"] == run_id), None)
    assert found is not None, "created run must appear in listing"
    assert "status" in found
    assert "message" in found
    assert "created_at" in found
    assert "event_count" in found
    assert "last_event_type" in found


def test_runtime_run_remains_readable_after_store_reload(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.post("/api/runtime/runs", json={"message": "inspect package"})
    assert resp.status_code == 200
    run_id = resp.json()["run_id"]

    # Simulate server restart: clear in-memory store
    _rt._STORE.pop(run_id, None)

    # The run must still be loadable via the GET endpoint (from disk)
    get_resp = client.get(f"/api/runtime/runs/{run_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["run_id"] == run_id


def test_runtime_approval_required_pauses_run(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    response = client.post("/api/runtime/runs", json={"message": "execute solver run"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "awaiting_approval"
    assert data["pending_step_index"] is not None
    assert any(e["type"] == "approval_required" for e in data["events"])


def test_runtime_approve_run_executes_pending_tool(tmp_path: Path) -> None:
    """A custom approval-gated tool executes successfully after approve is called."""
    executed: list[dict] = []

    def _approvalable_tool(inp: dict, ctx: dict) -> dict:
        executed.append(inp)
        return {"approved": True}

    _rt.register_tool("test.gated", _approvalable_tool, requires_approval=True, description="test")
    settings = _make_runtime_settings(tmp_path)

    try:
        original_build = _rt.build_plan
        _rt.build_plan = lambda msg, pid: [{"name": "test.gated", "description": "test", "input": {}}]
        client = TestClient(create_app(settings))
        try:
            resp = client.post("/api/runtime/runs", json={"message": "run gated"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "awaiting_approval"
            run_id = data["run_id"]

            approve_resp = client.post(f"/api/runtime/runs/{run_id}/approve")
            assert approve_resp.status_code == 200
            approved = approve_resp.json()
            assert approved["status"] == "completed"
            assert len(executed) == 1
            assert any(e["type"] == "approval_granted" for e in approved["events"])
            assert any(e["type"] == "tool_succeeded" for e in approved["events"])
            assert any(e["type"] == "run_completed" for e in approved["events"])
        finally:
            _rt.build_plan = original_build
    finally:
        _rt._REGISTRY.pop("test.gated", None)


def test_runtime_reject_run_does_not_execute_tool(tmp_path: Path) -> None:
    """Rejecting an approval-gated run does not execute the tool."""
    executed: list[dict] = []

    def _dangerous_tool(inp: dict, ctx: dict) -> dict:
        executed.append(inp)
        return {"oops": "should not reach here"}

    _rt.register_tool("test.dangerous", _dangerous_tool, requires_approval=True, description="test")
    settings = _make_runtime_settings(tmp_path)

    try:
        original_build = _rt.build_plan
        _rt.build_plan = lambda msg, pid: [{"name": "test.dangerous", "description": "test", "input": {}}]
        client = TestClient(create_app(settings))
        try:
            resp = client.post("/api/runtime/runs", json={"message": "run dangerous"})
            assert resp.status_code == 200
            run_id = resp.json()["run_id"]

            reject_resp = client.post(f"/api/runtime/runs/{run_id}/reject")
            assert reject_resp.status_code == 200
            rejected = reject_resp.json()
            assert rejected["status"] == "rejected"
            assert len(executed) == 0, "tool must NOT have been executed"
            assert any(e["type"] == "approval_rejected" for e in rejected["events"])
            assert any(e["type"] == "run_rejected" for e in rejected["events"])
            assert len(rejected["tool_errors"]) > 0
            assert rejected["tool_errors"][0]["code"] == "approval_rejected"
            assert rejected["tool_errors"][0]["details"]["remediation"]
            run_rejected = next(e for e in rejected["events"] if e["type"] == "run_rejected")
            assert run_rejected["payload"]["diagnostics"][0]["code"] == "approval_rejected"
        finally:
            _rt.build_plan = original_build
    finally:
        _rt._REGISTRY.pop("test.dangerous", None)


def test_runtime_approve_nonexistent_run_returns_404(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    assert client.post("/api/runtime/runs/nonexistent/approve").status_code == 404
    assert client.post("/api/runtime/runs/nonexistent/reject").status_code == 404


def test_agent_plan_dry_run_without_api_key_returns_guarded_plan(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("agent-test"))
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/agent/plan",
        json={
            "message": "Help me check this model and prepare weight reduction modelling",
            "project_id": project["id"],
            "dry_run": True,
            "llm_config": {
                "provider": "openai-compatible",
                "model": "fake",
                "api_key": "must-not-persist",
            },
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "heuristic"
    assert data["project_id"] == project["id"]
    tools = data["preview"]["tools"]
    assert "aieng.agent_context" in tools
    assert "aieng.inspect_package" in tools
    # The mcp.* bridge returned `unavailable` on every provider; this line used
    # to assert it was LISTED, which is how three dead tools shipped green.
    assert "mcp.check" not in tools
    assert data["agent_context"]["agent_brief"]["next_decision_focus"]
    assert data["action_selection"]["policy"]
    assert "allowed_actions" in data["action_selection"]
    assert "api_key" not in data["llm_config"]
    assert data["warnings"], "modeling requests without patch_json should explain the missing executable patch"


def test_agent_plan_accepts_selected_geometry_context(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("agent-selection-test"))
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/agent/plan",
        json={
            "message": "Use the selected face as a load surface",
            "project_id": project["id"],
            "dry_run": True,
            "selected_geometry": {
                "pointers": ["@face:f_top_001"],
                "faces": [
                    {
                        "pointer": "@face:f_top_001",
                        "label": "top planar face",
                        "surface_type": "plane",
                        "roles": ["load_surface"],
                    }
                ],
            },
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["selected_geometry"]["pointers"] == ["@face:f_top_001"]
    assert data["selected_geometry"]["faces"][0]["roles"] == ["load_surface"]


def test_agent_run_without_project_completes_with_empty_safe_plan(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/agent/runs",
        json={"message": "Explain how to start modelling", "dry_run": True},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["agent"]["mode"] == "heuristic"
    assert data["agent"]["steps"] == []
    assert data["run"]["status"] == "completed"
    assert data["run"]["project_id"] is None


def _execute_run_macro(client, tool_input):
    """Start a macro run via the runtime endpoint and auto-approve if gated."""
    resp = client.post("/api/runtime/runs", json={
        "message": "run macro",
        "tool_input": tool_input,
    })
    assert resp.status_code == 200
    data = resp.json()
    if data["status"] == "awaiting_approval":
        run_id = data["run_id"]
        approve_resp = client.post(f"/api/runtime/runs/{run_id}/approve")
        assert approve_resp.status_code == 200
        data = approve_resp.json()
    return data


def test_runtime_artifacts_extracted_into_tool_result(tmp_path: Path) -> None:
    """Artifacts returned by a tool handler are hoisted into ToolResult.artifacts."""
    artifact = {"path": "/fake/out.step", "kind": "step", "role": "primary_geometry"}

    def artifact_tool(inp: dict, ctx: dict) -> dict:
        return {"status": "ok", "artifacts": [artifact]}

    _rt.register_tool("test.artifact", artifact_tool)
    try:
        original_build = _rt.build_plan
        _rt.build_plan = lambda msg, pid: [
            {"name": "test.artifact", "description": "test", "input": {}}
        ]
        run = _rt.RunRecord(
            run_id="art001",
            message="artifact test",
            created_at="2026-01-01T00:00:00+00:00",
            status="pending",
        )
        _rt._STORE.pop("art001", None)
        try:
            result = _rt.execute_run(run, {})
        finally:
            _rt.build_plan = original_build

        assert result.status == "completed"
        assert len(result.tool_results) == 1
        tr = result.tool_results[0]
        assert tr.status == "success"
        assert len(tr.artifacts) == 1
        assert tr.artifacts[0]["kind"] == "step"
        assert tr.artifacts[0]["path"] == "/fake/out.step"
    finally:
        _rt._REGISTRY.pop("test.artifact", None)
        _rt._STORE.pop("art001", None)


def test_runtime_plan_selects_computed_metrics_intent(tmp_path: Path) -> None:
    """'generate computed metrics' routes to postprocess.generate_computed_metrics."""
    from app.runtime import build_plan

    for msg in ["generate computed metrics", "import computed metrics", "normalize metrics"]:
        plan = build_plan(msg, None)
        assert len(plan) == 1, f"Expected 1 step for {msg!r}, got {plan}"
        assert plan[0]["name"] == "postprocess.generate_computed_metrics", (
            f"Expected postprocess.generate_computed_metrics for {msg!r}, got {plan[0]['name']}"
        )


def test_runtime_tool_input_merged_into_step_input(tmp_path: Path) -> None:
    """Structured tool_input from ctx is merged into each plan step."""
    called: list[dict] = []

    def capture_tool(inp: dict, ctx: dict) -> dict:
        called.append(inp)
        return {"status": "ok"}

    _rt.register_tool("test.capture", capture_tool)
    try:
        original_build = _rt.build_plan
        _rt.build_plan = lambda msg, pid: [{"name": "test.capture", "description": "capture", "input": {"base": 1}}]
        try:
            run = _rt.RunRecord(
                run_id="ti001",
                message="capture test",
                created_at="2026-01-01T00:00:00+00:00",
                status="pending",
            )
            _rt._STORE.pop("ti001", None)
            result = _rt.execute_run(run, {"tool_input": {"extra": 2}})
        finally:
            _rt.build_plan = original_build

        assert result.status == "completed"
        assert called[0]["base"] == 1
        assert called[0]["extra"] == 2
    finally:
        _rt._REGISTRY.pop("test.capture", None)
        _rt._STORE.pop("ti001", None)


def test_generate_computed_metrics_tool_registered(tmp_path: Path) -> None:
    """The runtime tool registry includes postprocess.generate_computed_metrics."""
    from app.runtime import registered_tools_info

    names = [t["name"] for t in registered_tools_info()]
    assert "postprocess.generate_computed_metrics" in names


def test_refresh_cae_summary_tool_registered(tmp_path: Path) -> None:
    """The runtime tool registry includes postprocess.refresh_cae_summary."""
    from app.runtime import registered_tools_info

    names = [t["name"] for t in registered_tools_info()]
    assert "postprocess.refresh_cae_summary" in names


# ---------------------------------------------------------------------------
# Runtime capability profile endpoint
# ---------------------------------------------------------------------------

def test_runtime_capabilities_endpoint_returns_expected_structure(tmp_path: Path) -> None:
    """GET /api/runtime/capabilities returns a valid capability profile."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    resp = client.get("/api/runtime/capabilities")
    assert resp.status_code == 200
    data = resp.json()

    assert data["schema_version"] == "0.1"
    assert "generated_at" in data
    assert "environment" in data
    assert "tools" in data
    assert "result_fields" in data
    assert "local_execution_boundary" in data
    assert "claim_policy" in data


def test_runtime_capabilities_refresh_cae_summary_artifact_paths(tmp_path: Path) -> None:
    """postprocess.refresh_cae_summary lists result_summary, evidence_index, and field summaries."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    resp = client.get("/api/runtime/capabilities")
    data = resp.json()
    by_name = {t["name"]: t for t in data["tools"]}

    refresh = by_name["postprocess.refresh_cae_summary"]
    assert refresh["advances_claims"] is False
    assert refresh["produces_evidence"] is True
    assert refresh["writes_artifacts"] is True
    paths = refresh["artifact_paths"]
    assert any("result_summary.json" in p for p in paths)
    assert any("evidence_index.json" in p for p in paths)
    assert any("displacement.summary.json" in p for p in paths)
    assert any("stress.summary.json" in p for p in paths)


def test_runtime_capabilities_result_fields_supported(tmp_path: Path) -> None:
    """Capability profile lists displacement and stress as supported result fields."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    resp = client.get("/api/runtime/capabilities")
    data = resp.json()
    fields = data["result_fields"]

    assert "displacement" in fields["supported"]
    assert "stress" in fields["supported"]
    assert fields["produces_evidence"] is False
    assert fields["advances_claims"] is False


def test_runtime_capabilities_claim_policy_no_auto_advancement(tmp_path: Path) -> None:
    """Global claim policy declares no automatic claim advancement."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    resp = client.get("/api/runtime/capabilities")
    data = resp.json()
    policy = data["claim_policy"]

    assert policy["automatic_claim_advancement"] is False
    assert policy["claim_advancement_requires_explicit_workflow"] is True


def test_runtime_capabilities_local_execution_boundary_is_honest_and_redacted(tmp_path: Path) -> None:
    """Capability profile surfaces local-first execution limits without secrets."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    resp = client.get("/api/runtime/capabilities")
    data = resp.json()
    boundary = data["local_execution_boundary"]

    assert boundary["backend_requires_api_key"] is False
    assert boundary["project_data_local"] is True
    assert boundary["external_model_calls_may_occur_outside_backend"] is True
    assert boundary["cad_execution"]["runs_in_subprocess"] is True
    assert boundary["cad_execution"]["wall_clock_timeout"] is True
    assert boundary["cad_execution"]["full_untrusted_code_sandbox"] is False
    assert "cae.run_solver" in boundary["approval_gated_tools"]
    assert boundary["secret_redaction"]["backend_logs"] is True
    assert "api_key" in boundary["secret_redaction"]["common_secret_keys"]
    assert "docs/cad_execution_boundary.md" in boundary["docs"]
    assert "api_key_value" not in json.dumps(boundary).lower()


def test_structural_preflight_missing_tools_are_machine_readable(tmp_path: Path, monkeypatch) -> None:
    """Structural preflight distinguishes missing binaries before a workflow is attempted."""
    from app import structural_adapter

    monkeypatch.setattr(structural_adapter, "_which_existing", lambda *names: None)

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/adapters/structural/preflight")

    assert resp.status_code == 200
    data = resp.json()
    ccx = data["checked_paths"]["ccx"]
    assert ccx["present"] is False
    assert ccx["availability_state"] == "missing_binary"
    assert ccx["version_status"] == "not_available"
    assert ccx["verified_by_preflight"] is False

    run_solver = next(
        item for item in data["capability_status"]
        if item["capability_id"] == "structural.run_solver"
    )
    required_ccx = run_solver["required_tools"][0]
    assert run_solver["status"] == "blocked"
    assert required_ccx["availability_state"] == "missing_binary"
    assert required_ccx["version_status"] == "not_available"


def test_structural_preflight_found_tools_are_configured_but_not_tested(tmp_path: Path, monkeypatch) -> None:
    """Found executables are reported as configured with unknown versions, not proven workflows."""
    from app import structural_adapter

    def fake_which(*names: str) -> Path | None:
        first = names[0].lower()
        if first.startswith("freecad"):
            return Path(r"C:\tools\FreeCADCmd.exe")
        if first == "gmsh":
            return Path(r"C:\tools\gmsh.exe")
        if first == "ccx":
            return Path(r"C:\tools\ccx.exe")
        return None

    monkeypatch.setattr(structural_adapter, "_which_existing", fake_which)

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/adapters/structural/preflight")

    assert resp.status_code == 200
    data = resp.json()
    for key in ("freecad", "gmsh", "ccx"):
        checked = data["checked_paths"][key]
        assert checked["present"] is True
        assert checked["availability_state"] == "configured"
        assert checked["version"] is None
        assert checked["version_status"] == "unknown"
        assert checked["configured_but_not_tested"] is True
        assert checked["verified_by_preflight"] is False
        assert checked["preflight_method"] == "path_lookup_only"
        assert checked["known_limitations"]

    mesh = next(
        item for item in data["capability_status"]
        if item["capability_id"] == "structural.generate_mesh"
    )
    assert mesh["status"] == "ready"
    assert all(tool["configured_but_not_tested"] for tool in mesh["required_tools"])
    assert all(tool["version_status"] == "unknown" for tool in mesh["required_tools"])


def test_runtime_plan_selects_refresh_cae_summary_intent(tmp_path: Path) -> None:
    """'refresh cae summary' includes postprocess.refresh_cae_summary in plan."""
    from app.runtime import build_plan

    for msg in ["refresh cae summary", "update postprocessing summary", "refresh CAE summary"]:
        plan = build_plan(msg, None)
        names = [s["name"] for s in plan]
        assert "postprocess.refresh_cae_summary" in names, (
            f"Expected postprocess.refresh_cae_summary in plan for {msg!r}, got {names}"
        )


def test_refresh_cae_summary_missing_package_path_returns_error(tmp_path: Path) -> None:
    """refresh_cae_summary returns structured error when no package path can be resolved."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "postprocess.refresh_cae_summary", "description": "refresh", "input": {}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "refresh cae summary",
            "tool_input": {},
        })
        assert resp.status_code == 200
        run = resp.json()
        # Runtime treats handler returns without exception as success;
        # the error is encoded in the tool result output.
        assert run["status"] == "completed"
        results = run["tool_results"]
        assert any(
            r.get("output", {}).get("code") == "missing_cae_summary_package_path"
            for r in results
        )
    finally:
        _rt.build_plan = original_build


def test_postprocessing_smoke_metrics_import_and_summary_refresh(tmp_path: Path) -> None:
    """Generic end-to-end smoke test for the post-processing workflow.

    Flow:
      1. Create a temp project with a minimal .aieng package.
      2. Write a generic metrics CSV to a temp path.
      3. Run postprocess.generate_computed_metrics via runtime.
      4. Assert computed_metrics.json was written back into the .aieng package.
      5. Run postprocess.refresh_cae_summary via runtime.
      6. Assert the refreshed summary contains the imported metrics.

    This test uses generic names only (no part-family-specific fixtures).
    """
    from app.main import Settings, create_app, default_project, get_project, project_dir, save_project
    import zipfile

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    # 1. Create project and minimal .aieng package
    project = save_project(settings, default_project("generic-smoke"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "generic-smoke.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "generic-smoke", "resources": {}}))
    project["aieng_file"] = "generic-smoke.aieng"
    save_project(settings, project)

    # 2. Write generic metrics CSV
    metrics_csv = tmp_path / "generic_metrics.csv"
    metrics_csv.write_text(
        "metric,value,unit,load_case_id\n"
        "max_von_mises_stress,187.4,MPa,load_case_001\n"
        "max_displacement,0.82,mm,load_case_001\n"
        "minimum_safety_factor,1.33,,load_case_001\n",
        encoding="utf-8",
    )

    # 3. Generate computed metrics via runtime
    gen_resp = client.post("/api/runtime/runs", json={
        "message": "generate computed metrics",
        "project_id": project_id,
        "tool_input": {
            "inputPath": str(metrics_csv),
            "project_id": project_id,
            "loadCaseId": "load_case_001",
            "software": "External postprocessor",
        },
    })
    assert gen_resp.status_code == 200
    gen_run = gen_resp.json()
    assert gen_run["status"] == "completed", f"generate computed metrics failed: {gen_run}"
    # Assert artifact was written into the .aieng package
    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "results/computed_metrics.json" in zf.namelist(), "computed_metrics.json not in package"

    # 4. Refresh CAE summary via runtime
    refresh_resp = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "overwrite": True,
        },
    })
    assert refresh_resp.status_code == 200
    refresh_run = refresh_resp.json()
    assert refresh_run["status"] == "completed", f"refresh cae summary failed: {refresh_run}"
    # Assert changed artifacts include the summary files
    artifact_paths = [
        a["path"]
        for tr in refresh_run["tool_results"]
        for a in (tr.get("artifacts") or [])
        if isinstance(a, dict) and "path" in a
    ]
    assert any("result_summary.json" in p for p in artifact_paths), artifact_paths
    assert any("evidence_index.json" in p for p in artifact_paths), artifact_paths
    assert any("postprocessing_summary.md" in p for p in artifact_paths), artifact_paths

    # 5. Read the refreshed summary and assert imported metrics are visible
    summary_resp = client.get(f"/api/projects/{project_id}/cae-result-summary")
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["computed_values"]["extrema_computed"] is True
    assert summary["computed_values"]["max_von_mises_stress"]["value"] == 187.4
    assert summary["computed_values"]["max_displacement"]["value"] == 0.82
    assert summary["computed_values"]["minimum_safety_factor"]["value"] == 1.33


def test_evidence_claim_contract_after_cae_run(tmp_path: Path) -> None:
    """Evidence/claim contract: refresh_cae_summary records solver artifacts as evidence.

    Pre-injects a package that looks like a completed solver run (solver_run.json,
    result.frd, computed_metrics.json) then calls postprocess.refresh_cae_summary
    and reads the resulting CAE catalog to verify:

    1. solver_run.json appears as a ``solver_run_metadata`` evidence entry.
    2. result.frd appears as a ``solver_raw_output`` evidence entry.
    3. computed_metrics.json appears as a ``computed_metrics`` evidence entry.
    4. Every evidence entry has auditable provenance: path, kind, role, supports.
    5. No supports tag implies a claim has been validated or auto-advanced.
    6. Neither ai/claim_map.json nor results/claim_map.json is written.

    No external solver is needed; solver run artifacts are pre-injected into the
    package.  This verifies the evidence production contract without claim
    advancement.
    """
    from app.main import create_app, default_project, project_dir, save_project

    settings = _make_patch_settings(tmp_path)
    app_inst = create_app(settings)
    client = TestClient(app_inst)

    project = save_project(settings, default_project("evidence-claim-test"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "evidence.aieng"

    # Build a package that looks like a completed CalculiX run.
    metrics = {
        "schema_version": "0.1",
        "metrics_source": {"tool": "CalculiX", "format": "frd_extracted"},
        "load_cases": [{
            "load_case_id": "load_case_001",
            "metrics": {
                "max_von_mises_stress": {"value": 42.0, "unit": "MPa"},
                "max_displacement": {"value": 0.03, "unit": "mm"},
            },
        }],
    }
    solver_run = {
        "run_id": "run_001",
        "solver": "CalculiX",
        "state": "completed",
        "solved": True,
        "converged": None,
        "return_code": 0,
        "started_at": "2026-05-18T12:00:00+00:00",
        "finished_at": "2026-05-18T12:00:01+00:00",
        "duration_seconds": 1.0,
        "input_files": ["simulation/runs/run_001/solver_input.inp"],
        "output_files": ["simulation/runs/run_001/outputs/result.frd"],
        "log_file": "simulation/runs/run_001/solver_log.txt",
        "warnings": [],
        "errors": [],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "evidence-claim-test", "resources": {}}))
        zf.writestr("results/computed_metrics.json", json.dumps(metrics))
        zf.writestr("simulation/runs/run_001/solver_run.json", json.dumps(solver_run))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", "** CalculiX FRD stub\n")
        zf.writestr("simulation/runs/run_001/solver_log.txt", "CalculiX complete\n")

    project["aieng_file"] = "evidence.aieng"
    save_project(settings, project)

    # refresh_cae_summary generates result_summary.json, evidence_index.json,
    # and postprocessing_summary.md.  It must NOT touch claim_map.
    refresh_resp = client.post(
        "/api/runtime/runs",
        json={
            "message": "refresh cae summary",
            "project_id": project_id,
            "tool_input": {"project_id": project_id, "overwrite": True},
        },
    )
    assert refresh_resp.status_code == 200
    assert refresh_resp.json()["status"] == "completed"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        pkg_names = set(zf.namelist())
        assert "results/evidence_index.json" in pkg_names
        ledger = json.loads(zf.read("results/evidence_index.json"))
        assert "evidence_items" in ledger and "entries" not in ledger
        evidence = json.loads(zf.read("results/cae_evidence_catalog.json"))

    for path, present in [("results/computed_metrics.json", True), ("simulation/mesh/model.vtu", False)]:
        response = client.get(
            f"/api/projects/{project_id}/evidence-references/resolve", params={"path": path}
        )
        assert response.status_code == 200
        assert response.json()["claim_advancement"] == "none"
        resolved = response.json()["resolved"]
        assert resolved["in_evidence_index"] is True
        assert resolved["exists"] is present
        assert resolved["evidence_index_entry"]["exists"] is present

    assert evidence.get("evidence_type") == "cae_artifacts"
    entries_by_path = {e["path"]: e for e in evidence["entries"]}

    # 1. solver_run.json is catalogued as solver execution evidence.
    sr = entries_by_path.get("simulation/runs/run_001/solver_run.json")
    assert sr is not None, "evidence_index must contain simulation/runs/run_001/solver_run.json"
    assert sr["kind"] == "result"
    assert sr["role"] == "solver_run_metadata"
    assert sr["exists"] is True
    assert "solver_execution_evidence" in sr["supports"]

    # 2. result.frd is catalogued as raw solver output (source for numerical extraction).
    frd = entries_by_path.get("simulation/runs/run_001/outputs/result.frd")
    assert frd is not None, "evidence_index must contain simulation/runs/run_001/outputs/result.frd"
    assert frd["kind"] == "result"
    assert frd["role"] == "solver_raw_output"
    assert frd["exists"] is True
    assert "numerical_result_source" in frd["supports"]

    # 3. computed_metrics.json is catalogued with the correct evidence kind.
    cm = entries_by_path.get("results/computed_metrics.json")
    assert cm is not None, "evidence_index must contain results/computed_metrics.json"
    assert cm["kind"] == "computed_metrics"
    assert cm["exists"] is True
    assert cm["supports"]  # non-empty

    # 4. The catalog describes final package contents.
    rs = entries_by_path.get("results/result_summary.json")
    assert rs is not None
    assert rs["kind"] == "result"
    assert rs["exists"] is True

    # 5. Every present entry has auditable provenance: path, kind, role, supports.
    for entry in evidence["entries"]:
        if entry["exists"]:
            assert entry.get("path"), f"evidence entry missing path: {entry}"
            assert entry.get("kind"), f"evidence entry missing kind: {entry}"
            assert entry.get("role"), f"evidence entry missing role: {entry}"
            assert isinstance(entry.get("supports"), list), f"evidence entry supports must be a list: {entry}"

    # 6. No supports tag implies a claim has been validated or auto-advanced.
    # Solver output and metrics are evidence; claim advancement is a separate
    # explicit workflow.
    _CLAIM_ADVANCE_TERMS = {"validated", "claim_advanced", "claim_pass", "accepted_claim"}
    for entry in evidence["entries"]:
        for tag in entry.get("supports", []):
            assert not any(t in tag.lower() for t in _CLAIM_ADVANCE_TERMS), (
                f"entry {entry['path']!r} has a supports tag implying claim "
                f"advancement: {tag!r}"
            )

    # 7. Neither possible claim_map path is written by refresh_cae_summary.
    assert "ai/claim_map.json" not in pkg_names
    assert "results/claim_map.json" not in pkg_names


def test_write_artifact_to_package_adds_new_file(tmp_path: Path) -> None:
    """write_artifact_to_package inserts a new file into an .aieng package."""
    from app.main import write_artifact_to_package
    import zipfile

    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))
        zf.writestr("other.txt", b"keep me")

    source = tmp_path / "computed_metrics.json"
    source.write_text('{"metrics": []}', encoding="utf-8")

    result = write_artifact_to_package(pkg, "results/computed_metrics.json", source, overwrite=True)
    assert result["path"] == "results/computed_metrics.json"

    with zipfile.ZipFile(pkg, "r") as zf:
        names = set(zf.namelist())
        assert "results/computed_metrics.json" in names
        assert "other.txt" in names
        assert "manifest.json" in names
        assert zf.read("other.txt") == b"keep me"
        assert json.loads(zf.read("results/computed_metrics.json")) == {"metrics": []}


def test_write_artifact_to_package_overwrites_existing(tmp_path: Path) -> None:
    """write_artifact_to_package replaces an existing entry without duplicates."""
    from app.main import write_artifact_to_package
    import zipfile

    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))
        zf.writestr("results/computed_metrics.json", b"old")

    source = tmp_path / "computed_metrics.json"
    source.write_text('{"metrics": [1]}', encoding="utf-8")

    write_artifact_to_package(pkg, "results/computed_metrics.json", source, overwrite=True)

    with zipfile.ZipFile(pkg, "r") as zf:
        names = zf.namelist()
        assert names.count("results/computed_metrics.json") == 1
        assert zf.read("results/computed_metrics.json") == b'{"metrics": [1]}'


def test_write_artifact_to_package_refuses_overwrite_by_default(tmp_path: Path) -> None:
    """write_artifact_to_package raises FileExistsError when overwrite=False."""
    from app.main import write_artifact_to_package
    import zipfile

    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))
        zf.writestr("results/computed_metrics.json", b"old")

    source = tmp_path / "computed_metrics.json"
    source.write_text('{"metrics": [1]}', encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_artifact_to_package(pkg, "results/computed_metrics.json", source, overwrite=False)


def test_write_artifact_to_package_missing_source_raises(tmp_path: Path) -> None:
    """write_artifact_to_package raises FileNotFoundError when source is missing."""
    from app.main import write_artifact_to_package
    import zipfile

    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))

    with pytest.raises(FileNotFoundError):
        write_artifact_to_package(pkg, "results/x.json", tmp_path / "missing.json")


def test_write_artifact_to_package_missing_manifest_raises(tmp_path: Path) -> None:
    """write_artifact_to_package raises ValueError when package lacks manifest.json."""
    from app.main import write_artifact_to_package
    import zipfile

    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("other.txt", b"data")

    source = tmp_path / "source.json"
    source.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="missing manifest"):
        write_artifact_to_package(pkg, "results/x.json", source)


def test_cae_preprocessing_and_simulation_summary_endpoints(monkeypatch, tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("cae-summaries"))
    pkg = project_dir(settings, project["id"]) / "packages" / "test.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test"}))
    project["aieng_file"] = "packages/test.aieng"
    save_project(settings, project)

    monkeypatch.setattr(
        "app.main._generate_cae_preprocessing_summary",
        lambda _settings, _pkg: {"summary_type": "cae_preprocessing", "status": {"ready_for_solver": False}},
    )
    monkeypatch.setattr(
        "app.main._generate_cae_simulation_run_summary",
        lambda _settings, _pkg: {"summary_type": "cae_simulation_run", "status": {"run_count": 0}},
    )

    client = TestClient(create_app(settings))
    prep = client.get(f"/api/projects/{project['id']}/cae-preprocessing-summary")
    sim = client.get(f"/api/projects/{project['id']}/cae-simulation-run-summary")

    assert prep.status_code == 200
    assert prep.json()["summary_type"] == "cae_preprocessing"
    assert sim.status_code == 200
    assert sim.json()["summary_type"] == "cae_simulation_run"


def test_runtime_workflow_endpoint_executes_explicit_steps(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/runtime/runs",
        json={
            "message": "workflow smoke",
            "workflow_id": "custom",
            "steps": [
                {"id": "llm-plan", "kind": "llm", "description": "Plan with LLM", "status": "pending"},
                {"id": "artifact-note", "kind": "artifact", "description": "Record artifact", "status": "pending"},
            ],
            "llm_config": {"provider": "openai-compatible", "model": "demo", "api_key": "must_not_persist"},
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert [step["kind"] for step in data["plan"]] == ["llm", "artifact"]
    assert "must_not_persist" not in json.dumps(data)


def test_runtime_missing_workflow_surfaces_structured_diagnostic(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    response = client.post(
        "/api/runtime/runs",
        json={"message": "run missing workflow", "workflow_id": "does-not-exist"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "failed"
    assert data["tool_errors"][0]["code"] == "workflow_not_found"
    assert data["tool_errors"][0]["details"]["remediation"]
    run_failed = next(event for event in data["events"] if event["type"] == "run_failed")
    assert run_failed["payload"]["diagnostics"][0]["code"] == "workflow_not_found"


def test_get_cae_preprocessing_summary_endpoint(tmp_path: Path) -> None:
    """GET /api/projects/{id}/cae-preprocessing-summary returns preprocessing summary."""
    from app.main import Settings, create_app, default_project, project_dir, save_project
    import zipfile

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("preproc-test"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "preproc-test.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps({"materials": [{"name": "Steel"}]}).encode())
    project["aieng_file"] = "preproc-test.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-preprocessing-summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["schema_version"] == "0.1"
    assert data["summary_type"] == "cae_preprocessing"
    assert data["status"]["has_materials"] is True
    assert data["status"]["has_mesh"] is False


def test_get_cae_preprocessing_summary_missing_package_returns_404(tmp_path: Path) -> None:
    """GET /api/projects/{id}/cae-preprocessing-summary returns 404 when package missing."""
    from app.main import Settings, create_app, default_project, save_project

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("no-pkg"))
    resp = client.get(f"/api/projects/{project['id']}/cae-preprocessing-summary")
    assert resp.status_code == 404


def test_get_cae_simulation_run_summary_missing_package_returns_404(tmp_path: Path) -> None:
    """GET /api/projects/{id}/cae-simulation-run-summary returns 404 when package missing."""
    from app.main import Settings, create_app, default_project, save_project

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("no-pkg"))
    resp = client.get(f"/api/projects/{project['id']}/cae-simulation-run-summary")
    assert resp.status_code == 404
