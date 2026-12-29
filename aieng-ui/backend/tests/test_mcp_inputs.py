"""An input that a tool would ignore is refused at the MCP entry instead of dropped."""
from __future__ import annotations

import asyncio
import inspect
import json
import re

import pytest

from app import runtime
from app.mcp_inputs import UNLISTED_INPUTS, _plain
from app.mcp_server import _build_mcp_server


@pytest.fixture()
def call(monkeypatch, tmp_path):
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.delenv("AIENG_BACKEND_URL", raising=False)
    server = _build_mcp_server()
    received = []

    def run(tool, args):
        meta = runtime._REGISTRY[tool]
        monkeypatch.setitem(meta, "handler", lambda inp, ctx: received.append(inp) or {"status": "ok"})
        received.clear()
        reply = asyncio.run(server.call_tool(tool.replace(".", "_"), args))
        content = getattr(reply, "content", reply)
        return json.loads(content[0].text), list(received)

    return run


@pytest.mark.parametrize(("tool", "name", "hint"), [
    ("opt.sizing_sweep", "constraints", "displacement_limit"),
    ("cae.mesh_convergence", "mesh_sizes_mm", "did you mean 'mesh_sizes'?"),
    ("cae.setup_static", "loads", "did you mean 'load'?"),
])
def test_an_unknown_input_is_refused_before_the_tool_runs(call, tool, name, hint) -> None:
    out, received = call(tool, {"project_id": "p", name: [1, 2]})
    assert out["code"] == "invalid_input" and repr(name) in out["message"] and hint in out["message"]
    assert received == []


def test_another_spelling_of_a_listed_name_reaches_the_tool(call) -> None:
    out, received = call("cad.edit_parameter", {
        "project_id": "p", "feature_id": "plate", "parameter_name": "THICKNESS", "new_value": 8})
    assert out["status"] == "ok"
    assert received[0].items() >= {
        "project_id": "p", "featureId": "plate", "parameterName": "THICKNESS", "newValue": 8}.items()


def test_two_spellings_of_one_name_are_refused(call) -> None:
    out, received = call("cad.edit_parameter", {"project_id": "p", "newValue": 8, "new_value": 9})
    assert out["code"] == "invalid_input" and received == []


def test_names_read_by_a_tool_are_listed_or_exempt(call) -> None:
    """A name that a handler reads but no schema lists would become unusable over MCP."""
    missing = {}
    for name, meta in runtime._REGISTRY.items():
        listed = {_plain(key) for key in (meta.get("input_schema") or {}).get("properties") or {}}
        handler = meta["handler"]
        if not listed or not inspect.isfunction(handler):
            continue
        argument = next(iter(inspect.signature(handler).parameters))
        read = re.findall(rf"\b{argument}(?:\.get\(\s*|\[)[\"'](\w+)", inspect.getsource(handler))
        if extra := {key for key in read if _plain(key) not in listed | {_plain(k) for k in UNLISTED_INPUTS}}:
            missing[name] = extra
    assert missing == {}
