import asyncio
import json

import pytest

from app import mcp_server, runtime


@pytest.mark.parametrize("surface", ["default", "compact", "cad"])
def test_context_actions_match_listed_tools(surface, tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path))
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    server = mcp_server._build_mcp_server(
        compact_surface=surface == "compact", cad_surface=surface == "cad", experimental_tools=False,
    )
    listed = {tool.name for tool in asyncio.run(server.list_tools())}
    project = runtime.invoke_tool("aieng.create_project", {"name": "context"})
    args = {"project_id": project["id"]}
    original = runtime.invoke_tool("aieng.agent_context", args)["available_actions"]
    assert "cae.extract_solver_results" in {action["tool_hint"] for action in original}

    result = asyncio.run(server.call_tool("aieng_agent_context", args))
    actions = json.loads(getattr(result, "content", result)[0].text)["available_actions"]
    assert actions == [
        action for action in original if action["tool_hint"].replace(".", "_") in listed
    ]
    hints = {action["tool_hint"] for action in actions}
    assert "aieng.inspect_package" in hints
    assert ("cae.extract_solver_results" in hints) == (surface != "cad")
