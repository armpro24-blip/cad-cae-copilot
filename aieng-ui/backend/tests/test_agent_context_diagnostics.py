"""Diagnostics must reach normal MCP text, using real local failure inputs."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("case", [
    "cad_only", "missing_root", "invalid_zip", "package_directory", "missing_package",
    "missing_comparator", "missing_detector", "alternate_targets", "targets_without_metrics",
])
def test_normal_mcp_response_exposes_actionable_diagnostics(tmp_path: Path, case: str) -> None:
    core = ROOT / "aieng"
    if case in {"missing_comparator", "missing_detector"}:
        core = tmp_path / "core"
        shutil.copytree(ROOT / "aieng" / "src", core / "src", ignore=shutil.ignore_patterns("__pycache__"))
        module = "cae_result_summary.py" if case == "missing_comparator" else "cae_artifact_detector.py"
        (core / "src" / "aieng" / module).unlink()
    elif case == "missing_root":
        core = tmp_path / "nonexistent-core"
    # Inherit only OS process necessities, never ambient credentials or app settings.
    env = {key: os.environ[key] for key in (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    ) if key in os.environ}
    env.update(
        AIENG_ROOT=str(core), AIENG_PLATFORM_DATA=str(tmp_path / "data"), AIENG_BACKEND_URL="",
        PYTHONDONTWRITEBYTECODE="1",
        # Backend startup requires core imports even when its configured root is missing.
        PYTHONPATH=str(ROOT / "aieng" / "src"),
    )
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__)), case], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    body = observed["response"]
    assert observed["package_unchanged"] is True
    assert body["claim_advancement"] == "none"
    assert "does not execute tools" in body["claim_boundary"]
    diagnostics = body.get("diagnostics")
    assert isinstance(diagnostics, list), body
    assert all(item.get("component") and item.get("next_action") for item in diagnostics)
    codes = {item["code"] for item in diagnostics}
    print(json.dumps({"case": case, "mcp_diagnostics": diagnostics}, sort_keys=True))
    if case == "cad_only":
        assert codes == {"cad_only_no_targets"}
        assert body["cae"]["artifact_detection"]["mode"] == "cad_only"
        assert body["target_comparison"]["available"] is False
        assert body["target_comparison"]["warnings"][0].startswith("task/design_targets.yaml not found in package:")
        assert body["warnings"] == []
    elif case == "missing_root":
        # No checkout at AIENG_ROOT but `aieng` importable: the installed-package
        # layout `INSTALL.md` produces. It must behave like a checkout, not report
        # the core missing or mismatched.
        assert codes == {"cad_only_no_targets"}, diagnostics
        assert body["cae"]["artifact_detection"]["mode"] == "cad_only"
        assert body["target_comparison"]["available"] is False
        assert body["target_comparison"]["warnings"][0].startswith("task/design_targets.yaml not found in package:")
    elif case in {"invalid_zip", "package_directory"}:
        assert "package_unreadable" in codes
        assert "capability_load_failed" not in codes
        assert body["package"]["summary_error"]
    elif case == "missing_package":
        assert codes == {"package_missing"}
        assert "Project has no readable .aieng package." in body["warnings"]
    elif case in {"alternate_targets", "targets_without_metrics"}:
        if case == "alternate_targets":
            assert codes == {"target_artifact_path_unsupported"}
            assert diagnostics[0]["component"] == "target_comparator"
            assert diagnostics[0]["artifact_paths"] == ["task/design_targets.yml"]
            assert "task/design_targets.yaml" in diagnostics[0]["next_action"]
        else:
            assert diagnostics == []
        assert body["design_targets"]["count"] == 1
        assert body["warnings"] == []
        if case == "targets_without_metrics":
            assert body["target_comparison"]["available"] is True
            assert body["target_comparison"]["items"][0]["reason_code"] == "missing_metric"
        else:
            assert body["target_comparison"]["available"] is False
    else:
        assert observed["configured_core_used"] is True
        failed = {item["component"] for item in diagnostics if item["code"] == "capability_load_failed"}
        assert "target_comparator" in failed
        if case == "missing_detector":
            assert "cae_artifact_detector" in failed
        else:
            assert body["cae"]["artifact_detection"]["mode"] == "cad_only"
        assert all(item["error_type"] == "ModuleNotFoundError" for item in diagnostics)
        assert "core_source_missing" not in codes
    if case in {"invalid_zip", "package_directory", "missing_detector"}:
        assert "CAE artifact detector unavailable or no artifact-detection summary could be generated." in body["warnings"]


def _read_normal_tool_response(case: str) -> dict:
    """Fresh process: no hooks, patched imports, or shared module-cache effects."""
    import asyncio
    import zipfile

    core = Path(os.environ["AIENG_ROOT"])
    sys.path[:0] = [str(ROOT / "aieng-ui" / "backend"), str(core / "src")]
    # Import before backend bootstrap to exercise the actual disposable core copy.
    if (core / "src").exists():
        import aieng

        configured_core_used = Path(aieng.__file__).resolve().is_relative_to((core / "src").resolve())
    else:
        configured_core_used = False
    from app.config import Settings
    from app.project_io import default_project, project_dir, save_project
    from app.mcp_server import _build_mcp_server
    from test_mcp_protocol_smoke import _connected_client

    settings = Settings.from_env()
    project = default_project("diagnostic-regression")
    project["aieng_file"] = "test.aieng"
    save_project(settings, project)
    package = project_dir(settings, project["id"]) / "test.aieng"
    if case == "invalid_zip":
        package.write_bytes(b"not a ZIP archive")
    elif case == "package_directory":
        package.mkdir()
    elif case != "missing_package":
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("manifest.json", '{"model_id":"diagnostic-regression"}')
            if case in {"alternate_targets", "targets_without_metrics"}:
                member = "task/design_targets.yml" if case == "alternate_targets" else "task/design_targets.yaml"
                archive.writestr(member, json.dumps({"targets": [{
                    "id": "stress_limit", "metric": "max_von_mises_stress",
                    "operator": "<=", "value": 150.0, "unit": "MPa",
                }]}))
    original = package.read_bytes() if package.is_file() else None

    async def read() -> dict:
        server = _build_mcp_server()
        async with _connected_client(server) as client:
            await client.call_tool("aieng_agent_readme", {})
            result = await client.call_tool("aieng_agent_context", {"project_id": project["id"]})
            assert not result.model_dump(by_alias=True)["isError"], result
            return json.loads("".join(getattr(block, "text", "") for block in result.content))

    response = asyncio.run(asyncio.wait_for(read(), timeout=60))
    unchanged = package.read_bytes() == original if original is not None else (
        package.is_dir() and not list(package.iterdir()) if case == "package_directory" else not package.exists()
    )
    return {"response": response, "configured_core_used": configured_core_used, "package_unchanged": unchanged}


if __name__ == "__main__":
    print(json.dumps(_read_normal_tool_response(sys.argv[1])))
