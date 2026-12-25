"""Read-side revision identity and MCP argument transport for CAD builds."""

import asyncio
from pathlib import Path

import pytest

from app import cad_generation, mcp_server
from app.project_io import REVALIDATION_STATUS_PATH
from test_cad_generation import _attach_package, _make_project, _make_settings


def test_source_revision_from_import_through_edit(tmp_path: Path) -> None:
    bd = pytest.importorskip("build123d")
    from app.aieng_bridge import import_step_to_aieng

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "Imported")
    assert cad_generation.read_cad_source(settings, pid)["revision_id"] is None
    pkg = _attach_package(settings, pid, {})
    assert cad_generation.read_cad_source(settings, pid)["revision_id"] is None

    step = tmp_path / "plate.step"
    bd.export_step(bd.Box(12, 8, 3), str(step))
    import_step_to_aieng(step, pkg, aieng_root=settings.aieng_root)
    base = cad_generation.read_cad_source(settings, pid)
    assert base["revision_id"] == "0"
    assert base["has_base"] and "imported_step(" in base["source"]

    code = "result = previous_result - Cylinder(1, 6)"
    result = cad_generation.execute_build123d_code(
        settings, pid, {"mode": "append", "code": code, "thumbnail": False}
    )
    assert result["status"] == "ok", result
    edited = cad_generation.read_cad_source(settings, pid)
    assert edited["revision_id"] == "1"
    assert code in edited["source"]


def test_malformed_revision_is_not_a_fresh_base(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "Invalid revision")
    _attach_package(settings, pid, {
        "geometry/source.py": b"result = Box(1, 1, 1)",
        REVALIDATION_STATUS_PATH: b'{"current_geometry_revision": false}',
    })
    assert cad_generation.read_cad_source(settings, pid)["code"] == "read_failed"


def test_mcp_optional_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path))
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    server = mcp_server._build_mcp_server(cad_surface=True)
    tools = {t.name: t.model_dump(by_alias=True) for t in asyncio.run(server.list_tools())}
    schema = tools["cad_execute_build123d"]["inputSchema"]
    field = "expected_revision_id"
    assert field in tools["cad_get_source"]["description"]
    assert field in tools["cad_execute_build123d"]["description"]
    assert field not in schema["required"]
    prop = schema["properties"][field]
    assert prop["type"] == "string" and "default" not in prop

    received = []

    def capture(settings, project_id, args):
        received.append(args)
        return {"status": "error", "code": "probe"}

    monkeypatch.setattr(cad_generation, "execute_build123d_code", capture)
    asyncio.run(server.call_tool("aieng_guide", {"topic": "cad"}))
    args = {"project_id": "probe", "code": "result = Box(1, 1, 1)"}
    for extra in ({}, {field: "0"}):
        asyncio.run(server.call_tool("cad_execute_build123d", {**args, **extra}))
    assert len(received) == 2
    assert field not in received[0]
    assert received[1][field] == "0"
