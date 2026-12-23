"""aieng.open_workbench: an installed MCP server can show its own workbench."""

from __future__ import annotations

import asyncio
import json
import socket
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app import agent_activity, mcp_server, workbench_server


@pytest.fixture
def server(monkeypatch, tmp_path: Path):
    build = tmp_path / "workbench"
    build.mkdir()
    (build / "index.html").write_text("<title>workbench</title>", encoding="utf-8")
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(workbench_server, "_PACKAGED_BUILD", build)
    monkeypatch.setattr(workbench_server, "PREFERRED_PORT", 38210)
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    opened: list[str] = []
    monkeypatch.setattr(workbench_server.webbrowser, "open", lambda url: opened.append(url) or True)
    yield mcp_server._build_mcp_server(), opened, build
    workbench_server.stop()


def _call(mcp, tool: str, **args):
    raw = asyncio.run(mcp.call_tool(tool, args))
    return json.loads(getattr(raw, "content", raw)[0].text)


def _get(url: str, **headers: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def test_opens_the_project_and_later_calls_reach_the_page(server) -> None:
    mcp, opened, _ = server
    first = _call(mcp, "aieng_open_workbench", project_id="a b")
    assert first["status"] == "ok" and first["browser_opened"] is True
    assert opened == [first["url"]] and first["url"].endswith("/app/?project=a+b")
    assert "workbench" in _get(first["url"])[1]

    # A second call reuses the server and can leave the browser alone.
    second = _call(mcp, "aieng_open_workbench", open_browser=False)
    assert second["url"] == first["url"].split("?")[0]
    assert second["browser_opened"] is False and len(opened) == 1

    # Calls now go through the served app, which publishes what the page listens to.
    events = agent_activity.subscribe()
    try:
        assert "projects" in _call(mcp, "aieng_list_projects")
        assert events.get(timeout=5)["tool"] == "aieng.list_projects"
    finally:
        agent_activity.unsubscribe(events)


def test_reopening_uses_the_same_address_so_an_open_page_recovers(server) -> None:
    mcp, _, _ = server
    first = _call(mcp, "aieng_open_workbench", open_browser=False)["url"]
    assert _get(first)[0] == 200
    workbench_server.stop()
    assert _call(mcp, "aieng_open_workbench", open_browser=False)["url"] == first
    assert _get(first)[0] == 200


def test_refuses_other_host_names_and_steps_past_a_busy_port(server, monkeypatch) -> None:
    mcp, _, _ = server
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        monkeypatch.setattr(workbench_server, "PREFERRED_PORT", busy.getsockname()[1])
        base = _call(mcp, "aieng_open_workbench", open_browser=False)["url"].split("/app/")[0]
    assert not base.endswith(f":{workbench_server.PREFERRED_PORT}")
    assert _get(f"{base}/api/health")[0] == 200
    assert _get(f"{base}/api/health", Host="rebound.example")[0] == 400


def test_says_so_when_the_package_has_no_workbench(server, monkeypatch) -> None:
    mcp, opened, build = server
    monkeypatch.setattr(workbench_server, "workbench_build", lambda _root: None)
    result = _call(mcp, "aieng_open_workbench")
    assert result["code"] == "workbench_not_installed"
    assert not opened and not workbench_server.is_running()
