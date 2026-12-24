import asyncio
import json
from unittest.mock import Mock

import httpx
import pytest

from app import agent_activity, app_factory, mcp_server, runtime
from test_agent_activity import _make_settings

TOOL = "cad.edit_parameters"
ARGS = {
    "project_id": "p1",
    "featureId": "plate",
    "expected_revision_id": "0",
    "edits": [
        {"parameterName": "PITCH_X", "newValue": 112},
        {"parameterName": "PITCH_Y", "newValue": 50},
    ],
}


@pytest.fixture
def backend(tmp_path, monkeypatch):
    app = app_factory.create_app(_make_settings(tmp_path))
    monkeypatch.setattr(runtime, "invoke_tool", Mock(return_value={"status": "ok"}))
    monkeypatch.setattr(agent_activity, "publish", Mock())
    return app


def _post(app, peer, tool=TOOL, args=ARGS):
    async def send():
        transport = httpx.ASGITransport(app=app, client=peer)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            return await client.post(
                "/api/agent/invoke-tool",
                headers={"X-Forwarded-For": "127.0.0.1", "Forwarded": "for=127.0.0.1"},
                json={"tool": tool, "input": args},
            )

    return asyncio.run(send())


@pytest.mark.parametrize("peer", [None, ("localhost", 1), ("192.168.1.2", 1), ("2001:db8::1", 1)])
def test_untrusted_peer_cannot_dispatch_or_publish(backend, peer):
    response = _post(backend, peer)
    runtime.invoke_tool.assert_not_called()
    agent_activity.publish.assert_not_called()
    assert response.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_local_group_publishes_change(backend, host):
    assert _post(backend, (host, 1)).json() == {"status": "ok"}
    runtime.invoke_tool.assert_called_once_with(TOOL, ARGS)
    assert [call.args[0]["type"] for call in agent_activity.publish.call_args_list] == [
        "tool_started", "tool_completed", "project_changed",
    ]


def test_single_edit_keeps_existing_bridge_access(backend):
    assert _post(backend, None, "cad.edit_parameter").json() == {"status": "ok"}
    runtime.invoke_tool.assert_called_once_with("cad.edit_parameter", ARGS)


@pytest.fixture
def server(backend, monkeypatch):
    monkeypatch.setattr(app_factory, "create_app", lambda: backend)
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "0")
    monkeypatch.setenv("AIENG_MCP_MANAGED_APPROVAL", "0")
    monkeypatch.setenv("AIENG_AGENTIC_PERMISSION_TOOL", "0")
    monkeypatch.delenv("AIENG_MCP_APPROVAL_MODE", raising=False)
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    return mcp_server._build_mcp_server(compact_surface=True)


def _call(server):
    result = asyncio.run(server.call_tool("cad_edit_parameters", ARGS))
    return json.loads(getattr(result, "content", result)[0].text)


def test_client_trusted_local_execution(server):
    assert _call(server)["status"] == "ok"
    runtime.invoke_tool.assert_called_once_with(TOOL, ARGS)


@pytest.mark.parametrize("lost_reply", [False, True])
def test_forward_dispatches_once_even_if_reply_lost(server, backend, monkeypatch, lost_reply):
    def forward(tool, args):
        response = _post(backend, ("127.0.0.1", 1), tool, args)
        if lost_reply:
            raise TimeoutError("lost reply")
        return response.json()

    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "http://localhost")
    monkeypatch.setattr(mcp_server, "_forward_to_backend", forward)
    result = _call(server)
    runtime.invoke_tool.assert_called_once_with(TOOL, ARGS)
    agent_activity.publish.assert_called()
    if lost_reply:
        assert result["code"] == "forward_failed"
    else:
        assert result["status"] == "ok"
