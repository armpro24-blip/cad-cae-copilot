"""Guard a single MCP parameter edit without turning it into a group."""
import asyncio
import json

import pytest

from app import app_factory, cad_generation as cad, mcp_server, snapshots
from app.project_io import require_project_package
from test_mcp_server import _read_guide, _tool_text
from test_parametric_edit_proposal import _build_bracket, _find_parameter, _make_project, _make_settings


def test_single_edit_revision_guard(tmp_path, monkeypatch):
    pytest.importorskip("build123d")
    settings = _make_settings(tmp_path)
    create = app_factory.create_app
    monkeypatch.setattr(app_factory, "create_app", lambda _settings=None: create(settings))
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    server = mcp_server._build_mcp_server(cad_surface=True)
    _read_guide(server, "cad")
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "cad_edit_parameter")
    schema = tool.model_dump(by_alias=True)["inputSchema"]
    assert "expected_revision_id" not in schema["required"]
    assert schema["properties"]["expected_revision_id"]["type"] == "string"
    assert "cad.get_source" in tool.description and "stale_revision" in tool.description

    pid = _make_project(settings, "plate")
    built = _build_bracket(settings, pid)
    fid, name = _find_parameter(built["feature_graph"], "PLATE_LENGTH")
    pkg = require_project_package(settings, pid)

    def edit(value, **extra):
        args = {"project_id": pid, "featureId": fid, "parameterName": name, "newValue": value}
        return json.loads(_tool_text(asyncio.run(server.call_tool(tool.name, {**args, **extra}))))

    revision = cad.read_cad_source(settings, pid)["revision_id"]
    result = edit(130, expected_revision_id=revision)
    assert result["status"] == "ok", result
    assert result["receipt"]["operation"] == "cad.edit_parameter"
    assert result["previous_value"] == 120 and result["new_value"] == 130 and "edits" not in result
    current = cad.read_cad_source(settings, pid)["revision_id"]
    assert current != revision
    before = pkg.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(cad, "_execute_build123d_cached", lambda *_a, **_kw: pytest.fail("unexpected build"))
        stale = edit(140, expected_revision_id=revision)
        assert stale["code"] == "stale_revision" and not stale["receipt"]["mutated"]
        for invalid in (None, False, 1, "01", "1\n", "-1", ""):
            assert edit(140, expected_revision_id=invalid)["code"] == "invalid_request", invalid
        assert edit(140, expected_revision_id=current, proposal_id="missing")["code"] == "proposal_not_found"
    assert pkg.read_bytes() == before

    execute = cad._execute_build123d_cached

    def replace_during_build(*args, **kwargs):
        rebuilt = execute(*args, **kwargs)
        replacement = pkg.with_suffix(".replacement")
        replacement.write_bytes(before)
        replacement.replace(pkg)
        return rebuilt

    with monkeypatch.context() as patch:
        patch.setattr(cad, "_execute_build123d_cached", replace_during_build)
        patch.setattr(snapshots, "record_snapshot", lambda *_: pytest.fail("unexpected snapshot"))
        assert edit(140, expected_revision_id=current)["code"] == "stale_revision"
    assert pkg.read_bytes() == before
    assert edit(140)["status"] == "ok"
