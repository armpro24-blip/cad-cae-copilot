"""Tests for the agent setup doctor (#229)."""

import json

from app.mcp_doctor import format_report, run_doctor


def _ok_health(_url: str) -> dict:
    return {"status": "ok", "runtime_tool_count": 74, "cad_tool_count": 11}


def _boom(_url: str):
    raise ConnectionError("connection refused")


def test_all_green(tmp_path) -> None:
    (tmp_path / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"aieng-workbench": {"command": "aieng-workbench-mcp"}}}),
        encoding="utf-8",
    )
    report = run_doctor(root=tmp_path, backend_url="http://127.0.0.1:8000", tool_count=74, http_get=_ok_health,
                        missing_modules=[], ccx=(["/usr/bin/ccx"], "found 'ccx' on PATH"), workbench=True)
    assert report["overall"] == "ok"
    names = {c["name"]: c["status"] for c in report["checks"]}
    assert names == {"mcp_config": "ok", "backend": "ok", "tools": "ok",
                     "analysis_stack": "ok", "solver": "ok", "workbench": "ok"}


def test_missing_workbench_warns_but_does_not_fail(tmp_path) -> None:
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=74, http_get=_ok_health, workbench=False)
    check = next(c for c in report["checks"] if c["name"] == "workbench")
    assert check["status"] == "warn" and "npm run build" in check["fix"]
    assert report["overall"] == "warn"


def test_missing_mcp_config_warns_with_fix(tmp_path) -> None:
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=74, http_get=_ok_health)
    cfg = next(c for c in report["checks"] if c["name"] == "mcp_config")
    assert cfg["status"] == "warn"
    assert cfg["fix"] and ".mcp.json" in cfg["fix"]
    # no backend configured → skipped, not fail
    backend = next(c for c in report["checks"] if c["name"] == "backend")
    assert backend["status"] == "skipped"
    # overall is warn (a warn, no fail)
    assert report["overall"] == "warn"


def test_non_utf8_config_does_not_block_diagnostics_or_other_clients(tmp_path) -> None:
    (tmp_path / ".mcp.json").write_text("{}", encoding="utf-16")
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=0, http_get=_ok_health)
    text = format_report(report)
    assert "[WARN] mcp_config" in text and ".mcp.json" in text and "UTF-8" in text
    assert "[FAIL] tools" in text

    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "mcp.json").write_text('{"aieng-workbench": {}}', encoding="utf-8")
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health)
    assert report["overall"] == "ok"
    assert ".cursor/mcp.json" in format_report(report)


def test_unreachable_backend_fails_with_fix(tmp_path) -> None:
    (tmp_path / ".mcp.json").write_text("aieng-workbench", encoding="utf-8")
    report = run_doctor(root=tmp_path, backend_url="http://127.0.0.1:8000", tool_count=74, http_get=_boom)
    backend = next(c for c in report["checks"] if c["name"] == "backend")
    assert backend["status"] == "fail"
    assert "uvicorn" in backend["fix"]
    assert report["overall"] == "fail"


def test_zero_tools_fails(tmp_path) -> None:
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode" / "mcp.json").write_text("aieng-workbench", encoding="utf-8")
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=0, http_get=_ok_health)
    tools = next(c for c in report["checks"] if c["name"] == "tools")
    assert tools["status"] == "fail"
    assert report["overall"] == "fail"


def test_detects_config_in_vscode_and_cursor(tmp_path) -> None:
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "mcp.json").write_text('{"aieng-workbench": {}}', encoding="utf-8")
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health)
    cfg = next(c for c in report["checks"] if c["name"] == "mcp_config")
    assert cfg["status"] == "ok"
    assert ".cursor/mcp.json" in cfg["detail"]


def test_format_report_is_ascii_and_includes_fixes(tmp_path) -> None:
    report = run_doctor(root=tmp_path, backend_url="http://x", tool_count=0, http_get=_boom)
    text = format_report(report)
    assert "aieng-workbench doctor: FAIL" in text
    assert "[FAIL]" in text
    assert "-> fix:" in text
    assert "backend" in text and "tools" in text
    # must be printable on a cp1252 (Windows) console — no unicode glyphs
    text.encode("cp1252")


def test_a_missing_mesher_fails_and_a_missing_renderer_only_warns(tmp_path) -> None:
    """Without gmsh no analysis can run; without matplotlib only the thumbnail is lost."""
    no_mesher = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health,
                           missing_modules=["gmsh", "PIL"])
    stack = next(c for c in no_mesher["checks"] if c["name"] == "analysis_stack")
    assert stack["status"] == "fail" and no_mesher["overall"] == "fail"
    assert "gmsh" in stack["detail"] and "PIL" in stack["detail"]
    assert "[full]" in stack["fix"]

    no_renderer = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health,
                             missing_modules=["matplotlib"])
    stack = next(c for c in no_renderer["checks"] if c["name"] == "analysis_stack")
    assert stack["status"] == "warn", stack

    complete = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health,
                          missing_modules=[])
    assert next(c for c in complete["checks"] if c["name"] == "analysis_stack")["status"] == "ok"


def test_cad_only_thumbnail_failure_warns(tmp_path) -> None:
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=28, http_get=_ok_health,
                        cad_surface=True, missing_modules=["matplotlib", "PIL"])
    stack = next(c for c in report["checks"] if c["name"] == "analysis_stack")
    assert stack["status"] == report["overall"] == "warn"
    assert "thumbnail" in stack["detail"] and "PIL" in stack["detail"]


def test_an_unresolved_solver_fails_with_the_reason(tmp_path) -> None:
    missing = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health,
                         ccx=(None, "AIENG_CCX_CMD launcher 'conda' is not resolvable"))
    solver = next(c for c in missing["checks"] if c["name"] == "solver")
    assert solver["status"] == "fail" and missing["overall"] == "fail"
    assert "not resolvable" in solver["detail"] and "AIENG_CCX_CMD" in solver["fix"]

    found = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health,
                       ccx=(["/usr/bin/ccx"], "found 'ccx' on PATH"))
    assert next(c for c in found["checks"] if c["name"] == "solver")["status"] == "ok"


def test_unmeasured_stack_and_solver_are_skipped_not_passed(tmp_path) -> None:
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health)
    statuses = {c["name"]: c["status"] for c in report["checks"]}
    assert statuses["analysis_stack"] == "skipped" and statuses["solver"] == "skipped"


def test_a_module_that_is_installed_but_fails_to_load_is_reported_with_its_reason(tmp_path) -> None:
    """find_spec passes a module whose native library cannot load; the import failure must show."""
    report = run_doctor(root=tmp_path, backend_url=None, tool_count=5, http_get=_ok_health,
                        missing_modules={"gmsh": "OSError: libGLU.so.1: cannot open shared object file"})
    stack = next(c for c in report["checks"] if c["name"] == "analysis_stack")
    assert stack["status"] == "fail"
    assert "libGLU.so.1" in stack["detail"], stack
    assert "libglu1-mesa" in stack["fix"] and "[full]" not in stack["fix"]
