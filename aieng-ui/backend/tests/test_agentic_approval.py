"""Phase 2 coverage for the agentic-session approval bridge (Approach A).

Pure-logic tests + an API roundtrip through the permission endpoints. No live
agent or MCP subprocess required. See
``aieng-ui/docs/web-chat-agentic-parity-plan.md``.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi.testclient import TestClient

from app import agent_activity
from app.agent_autopilot.agentic_approval import (
    PermissionBroker,
    build_approval_name_set,
    format_decision,
    requires_approval,
    resolve_registry_name,
    strip_mcp_prefix,
)
from app.main import Settings, create_app


TOOL_DEFS = [
    {"name": "cad.execute_build123d", "requires_approval": True},
    {"name": "cae.run_solver", "requires_approval": True},
    {"name": "cad.get_source", "requires_approval": False},
    {"name": "aieng.list_projects"},  # missing flag → not gated
]


# --- name normalization ---------------------------------------------------

def test_strip_mcp_prefix_workbench_and_generic():
    assert strip_mcp_prefix("mcp__aieng-workbench__cad_execute_build123d") == "cad_execute_build123d"
    assert strip_mcp_prefix("mcp__other-server__do_thing") == "do_thing"
    assert strip_mcp_prefix("cad_execute_build123d") == "cad_execute_build123d"


# --- gated classification (single source: registry requires_approval) -----

def test_gated_set_covers_both_forms():
    names = build_approval_name_set(TOOL_DEFS)
    assert "cad.execute_build123d" in names
    assert "cad_execute_build123d" in names
    assert "cae.run_solver" in names and "cae_run_solver" in names
    assert "cad.get_source" not in names


def test_requires_approval_matches_all_presentations():
    names = build_approval_name_set(TOOL_DEFS)
    assert requires_approval("cad.execute_build123d", names)
    assert requires_approval("cad_execute_build123d", names)
    assert requires_approval("mcp__aieng-workbench__cad_execute_build123d", names)
    # non-gated / unknown must not require approval
    assert not requires_approval("cad.get_source", names)
    assert not requires_approval("aieng.list_projects", names)
    assert not requires_approval("totally_unknown_tool", names)


def test_resolve_registry_name_returns_dotted():
    assert resolve_registry_name("cad_execute_build123d", TOOL_DEFS) == "cad.execute_build123d"
    assert resolve_registry_name("mcp__aieng-workbench__cae_run_solver", TOOL_DEFS) == "cae.run_solver"


# --- decision contract ----------------------------------------------------

def test_format_decision_allow_and_deny():
    allow = format_decision(allowed=True, tool_input={"a": 1})
    assert allow == {"behavior": "allow", "updatedInput": {"a": 1}}
    deny = format_decision(allowed=False, message="nope")
    assert deny == {"behavior": "deny", "message": "nope"}


# --- broker rendezvous ----------------------------------------------------

def test_broker_create_resolve_allow():
    broker = PermissionBroker()
    entry = broker.create(run_id="r1", tool_name="cad.execute_build123d", tool_input={"code": "x"})
    assert broker.get(entry.permission_id).status == "pending"
    broker.resolve(entry.permission_id, approved=True)
    decision = broker.decision_for(broker.get(entry.permission_id))
    assert decision["behavior"] == "allow"
    assert decision["updatedInput"] == {"code": "x"}


def test_broker_resolve_deny_with_message():
    broker = PermissionBroker()
    entry = broker.create(run_id=None, tool_name="cae.run_solver", tool_input={})
    broker.resolve(entry.permission_id, approved=False, message="not now")
    decision = broker.decision_for(broker.get(entry.permission_id))
    assert decision == {"behavior": "deny", "message": "not now"}


def test_broker_resolve_unknown_returns_none():
    broker = PermissionBroker()
    assert broker.resolve("nope", approved=True) is None


def test_broker_wait_returns_immediately_when_already_resolved():
    broker = PermissionBroker()
    entry = broker.create(run_id=None, tool_name="cae.run_solver", tool_input={})
    broker.resolve(entry.permission_id, approved=True)
    # Already resolved → wait should not block even with a large timeout.
    got = broker.wait(entry.permission_id, timeout=30)
    assert got is not None and got.status == "allowed"


def test_broker_wait_unblocks_on_resolve_from_another_thread():
    import threading as _t
    import time as _time
    broker = PermissionBroker()
    entry = broker.create(run_id=None, tool_name="cad.execute_build123d", tool_input={})

    def _resolve_soon():
        _time.sleep(0.05)
        broker.resolve(entry.permission_id, approved=False, message="no")

    _t.Thread(target=_resolve_soon).start()
    got = broker.wait(entry.permission_id, timeout=5)
    assert got is not None and got.status == "denied"


def test_broker_updated_input_overrides():
    broker = PermissionBroker()
    entry = broker.create(run_id=None, tool_name="cad.edit_parameter", tool_input={"v": 1})
    broker.resolve(entry.permission_id, approved=True, updated_input={"v": 2})
    assert broker.decision_for(broker.get(entry.permission_id))["updatedInput"] == {"v": 2}


# --- API roundtrip --------------------------------------------------------

def _client(tmp_path: Path) -> TestClient:
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    return TestClient(create_app(settings))


def test_api_non_gated_tool_auto_allows(tmp_path: Path):
    client = _client(tmp_path)
    resp = client.post("/api/agent/agentic/permission", json={"tool_name": "cad.get_source", "input": {}})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "resolved"
    assert body["decision"]["behavior"] == "allow"


def test_api_gated_tool_pending_then_approve(tmp_path: Path):
    client = _client(tmp_path)
    created = client.post(
        "/api/agent/agentic/permission",
        json={"tool_name": "cad.restore_snapshot", "input": {"snapshot_id": "snap_0001"}, "run_id": "r1"},
    ).json()
    assert created["status"] == "pending"
    pid = created["permission_id"]
    # poll before resolution → still pending
    assert client.get(f"/api/agent/agentic/permission/{pid}").json()["status"] == "pending"
    # user approves
    resolved = client.post(f"/api/agent/agentic/permission/{pid}/resolve", json={"approved": True}).json()
    assert resolved["approved"] is True
    assert resolved["decision"]["behavior"] == "allow"
    # subsequent poll returns the resolved decision
    polled = client.get(f"/api/agent/agentic/permission/{pid}").json()
    assert polled["status"] == "resolved" and polled["decision"]["behavior"] == "allow"


def test_api_gated_tool_deny(tmp_path: Path):
    client = _client(tmp_path)
    pid = client.post(
        "/api/agent/agentic/permission",
        json={"tool_name": "cae.run_solver", "input": {}, "run_id": "r2"},
    ).json()["permission_id"]
    resolved = client.post(
        f"/api/agent/agentic/permission/{pid}/resolve",
        json={"approved": False, "message": "review first"},
    ).json()
    assert resolved["decision"] == {"behavior": "deny", "message": "review first"}


def test_api_unknown_permission_id_404(tmp_path: Path):
    client = _client(tmp_path)
    assert client.get("/api/agent/agentic/permission/nope").status_code == 404
    assert client.post("/api/agent/agentic/permission/nope/resolve", json={"approved": True}).status_code == 404


def test_api_approval_surface_reflects_subscribers(tmp_path: Path):
    """The pre-flight surface endpoint reports whether a viewer can approve.

    Backs the #30 fast-fail: with no subscriber the bridge denies immediately
    instead of blocking to the long approval timeout.
    """
    from app import agent_activity

    agent_activity.reset()
    client = _client(tmp_path)
    try:
        # No viewer connected → no approval surface.
        body = client.get("/api/agent/agentic/approval-surface").json()
        assert body == {"available": False, "subscriber_count": 0}

        # A connected viewer (SSE subscriber) is an approval surface.
        q = agent_activity.subscribe()
        try:
            body = client.get("/api/agent/agentic/approval-surface").json()
            assert body["available"] is True
            assert body["subscriber_count"] == 1
        finally:
            agent_activity.unsubscribe(q)

        # Disconnecting it removes the surface again.
        body = client.get("/api/agent/agentic/approval-surface").json()
        assert body == {"available": False, "subscriber_count": 0}
    finally:
        agent_activity.reset()


PERMISSION = "/api/agent/agentic/permission"
GRANTS = "/api/agent/agentic/grants"
PROJECT = "a123456789ab"
OTHER = "b123456789ab"
SESSION = "a" * 64
PIPELINE = "cae.run_simulation_pipeline"
SOLVER = "cae.run_solver"
STUDY = "cae.mesh_convergence"
DECK = "simulation/runs/run_001/solver_input.inp"


@pytest.fixture
def viewer(tmp_path):
    client = _client(tmp_path)
    queue = agent_activity.subscribe()
    try:
        yield client
    finally:
        agent_activity.unsubscribe(queue)


def _request(client, tool=PIPELINE, project=PROJECT, options=None, **metadata):
    return client.post(PERMISSION, json={
        "tool_name": tool, "project_id": project, "managed_session": SESSION,
        "approval_deadline": time.time() + 900,
        "input": {"project_id": project, **(options or {})}, **metadata,
    }).json()


def _approve(client, pid, tools, calls):
    return client.post(f"{PERMISSION}/{pid}/resolve", json={
        "approved": True, "scope": {"tools": tools, "max_calls": calls},
    })


def _grants(client, project=PROJECT):
    return client.get(GRANTS, params={"project_id": project}).json()["grants"]


def test_scoped_reuse_and_atomic_exhaustion(viewer):
    pid = _request(viewer)["permission_id"]
    event = agent_activity.recent(PROJECT, limit=1)[0]
    assert event["payload"]["scope_offer"] == {
        "tools": [SOLVER, PIPELINE, STUDY], "max_calls": 8, "ttl_seconds": 1800,
    }
    assert SESSION not in json.dumps(event)
    assert _approve(viewer, pid, [PIPELINE, STUDY, SOLVER], 8).is_success
    assert _approve(viewer, pid, [PIPELINE], 8).status_code == 404
    assert viewer.get(f"{PERMISSION}/{pid}").json()["decision"]["behavior"] == "allow"
    assert viewer.get(f"{PERMISSION}/{pid}").status_code == 404
    grant, = _grants(viewer)
    assert set(grant) == {"id", "project_id", "tools", "remaining_calls", "expires_at"}
    assert grant["remaining_calls"] == 7 and grant["project_id"] == PROJECT
    assert grant["expires_at"] == pytest.approx(time.time() + 1800, abs=2)
    assert SESSION not in json.dumps(grant)
    assert _request(viewer, SOLVER, options={"input_deck_path": DECK, "overwrite": False})["scoped"]
    change, = agent_activity.recent(PROJECT, limit=1)
    assert change["type"] == "grant_consumed"
    assert set(change) == {"type", "project_id", "ts"}
    assert _request(viewer, STUDY, options={"mesh_sizes": [4, 2, 1]})["scoped"]
    assert _grants(viewer)[0]["remaining_calls"] == 5
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _request(viewer), range(10)))
    assert sum(r.get("decision", {}).get("behavior") == "allow" for r in results) == 5
    assert sum(r["status"] == "pending" for r in results) == 5
    assert not _grants(viewer)


def test_grant_boundaries_and_revoke(viewer):
    pid = _request(viewer)["permission_id"]
    assert _approve(viewer, pid, [PIPELINE], 2).is_success
    grant, = _grants(viewer)
    assert not _grants(viewer, OTHER)
    for metadata in [
        {"tool": STUDY}, {"project": OTHER}, {"managed_session": "b" * 64},
        {"managed_session": None, "session_id": SESSION},
        {"managed_session": None, "options": {"managed_session": SESSION}},
        {"input": {"project_id": OTHER}}, {"run_id": "autopilot"},
        {"managed_session": grant["id"]},
    ]:
        assert _request(viewer, **metadata)["status"] == "pending"
    assert _grants(viewer) == [grant]
    path = f"{GRANTS}/{grant['id']}/revoke"
    assert viewer.post(path, json={"project_id": OTHER}).status_code == 404
    assert viewer.post(path, json={"project_id": PROJECT}).json() == {"ok": True}
    assert _request(viewer)["status"] == "pending"


def test_unsafe_inputs_require_individual_approval(viewer):
    pid = _request(viewer)["permission_id"]
    assert _approve(viewer, pid, [PIPELINE, SOLVER, STUDY], 2).is_success
    for tool, options in [
        (PIPELINE, {"task_description": "use AI"}), (PIPELINE, {"code": "custom"}),
        (PIPELINE, {"packagePath": "external"}), (PIPELINE, {"overwrite": True}),
        (PIPELINE, {"run_id": "../run"}), (PIPELINE, {"timeout_seconds": 3601}),
        (PIPELINE, {"runId": "run_002", "run_id": "run_001"}),
        (SOLVER, {"input_deck_path": DECK}),
        (SOLVER, {"input_deck_path": DECK, "overwrite": False, "run_id": "run_002"}),
        (SOLVER, {"input_deck_path": "../deck.inp", "overwrite": False}),
        (SOLVER, {"input_deck_path": DECK, "overwrite": False, "solver": "other"}),
        (STUDY, {"mesh_sizes": list(range(7, 0, -1))}),
        ("cad.restore_snapshot", {}), ("cae_run_simulation_pipeline", {}),
    ]:
        pid = _request(viewer, tool, options=options)["permission_id"]
        assert "scope_offer" not in agent_activity.recent(PROJECT, limit=1)[0]["payload"]
        assert _approve(viewer, pid, [tool], 2).status_code == 400
    assert _grants(viewer)[0]["remaining_calls"] == 1


def test_invalid_scope_never_resolves_or_grants(viewer):
    pid = _request(viewer)["permission_id"]
    valid = {"tools": [PIPELINE], "max_calls": 2}
    for bad in [
        *[{"scope": {**valid, "max_calls": n}} for n in (False, True, 0, 9, 2.0, "2")],
        *[{"scope": {**valid, "tools": t}} for t in ([], PIPELINE, [SOLVER], [PIPELINE]*2, [PIPELINE, "cad.restore_snapshot"])],
        {"scope": None}, {"scope": {**valid, "ttl_seconds": 60}},
        {"approved": False}, {"approved": "yes"}, {"updated_input": {}}, {"project_id": OTHER},
    ]:
        result = viewer.post(f"{PERMISSION}/{pid}/resolve", json={"approved": True, "scope": valid, **bad})
        assert result.status_code == 400
    assert not _grants(viewer)
    assert _approve(viewer, pid, [PIPELINE], 1).is_success
    assert not _grants(viewer)
    for approved in (True, False):
        pid = _request(viewer)["permission_id"]
        assert viewer.post(f"{PERMISSION}/{pid}/resolve", json={"approved": approved}).is_success
        assert not _grants(viewer)


def test_pending_timeout_and_grant_expiry(viewer, monkeypatch):
    from app.agent_autopilot import agentic_approval

    now = time.time()
    monkeypatch.setattr(agentic_approval, "time", SimpleNamespace(time=lambda: now))
    stale = _request(viewer, approval_deadline=now + 30)["permission_id"]
    pid = _request(viewer)["permission_id"]
    assert _approve(viewer, pid, [PIPELINE], 3).is_success
    now += 30
    assert _approve(viewer, stale, [PIPELINE], 8).status_code == 404
    assert _request(viewer)["scoped"]
    now += 1770
    assert _request(viewer, approval_deadline=now + 900)["status"] == "pending"
    assert not _grants(viewer)


def test_managed_stdio_bridge_private_session_and_failed_calls(viewer, monkeypatch, tmp_path):
    from app import mcp_server as ms, runtime

    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "bridge"))
    monkeypatch.setenv("AIENG_MCP_MANAGED_APPROVAL", "1")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    for key in ("AIENG_AGENTIC_PERMISSION_TOOL", "AIENG_MCP_BLOCK_APPROVAL_TOOLS",
                "AIENG_AUTOPILOT_SESSION_ID", "AIENG_AUTOPILOT_RUN_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ms, "_BACKEND_URL", "http://testserver")
    monkeypatch.setattr(ms, "_reserve_stdin_for_protocol", lambda: None)
    monkeypatch.setattr(ms, "_reserve_stdout_for_protocol", lambda: None)
    monkeypatch.setattr(ms, "_preload_native_runtime", lambda: None)
    sessions, prompts, attempts = [], [], []

    def transport(req, timeout):
        if isinstance(req, str):
            response = viewer.get(req)
        else:
            data = json.loads(req.data)
            response = viewer.post(req.full_url, json=data)
            if req.full_url.endswith(PERMISSION):
                sessions.append(data["managed_session"])
                if response.json()["status"] == "pending":
                    pid = response.json()["permission_id"]
                    prompts.append(pid)
                    assert _approve(viewer, pid, [PIPELINE], 3).is_success
        return io.BytesIO(response.content)

    def fail_forward(name, args):
        attempts.append((name, args))
        raise TimeoutError("unknown backend outcome")

    def run(server, transport):
        assert transport == "stdio"
        for remaining in (2, 1):
            asyncio.run(server.call_tool("cae_run_simulation_pipeline", {"project_id": PROJECT}))
            assert _grants(viewer)[0]["remaining_calls"] == remaining

    monkeypatch.setattr(ms.urllib.request, "urlopen", transport)
    monkeypatch.setattr(ms.FastMCP, "run", run)
    monkeypatch.setattr(ms, "_forward_to_backend", fail_forward)
    monkeypatch.setattr(runtime, "invoke_tool", lambda *a: pytest.fail("unexpected local replay"))
    for _ in range(2):
        assert ms.main([]) == 0
        assert not _grants(viewer)
    assert len(prompts) == 2
    assert attempts == [(PIPELINE, {"project_id": PROJECT})] * 4
    assert sessions[0] == sessions[1] != sessions[2] == sessions[3]
    assert all(s not in json.dumps(agent_activity.recent(PROJECT)) for s in sessions)
