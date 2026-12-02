"""Read diagnostics through MCP after unmodified backend startup import order."""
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
    "alternate_yml", "alternate_json", "missing_comparator", "missing_detector",
    "other_healthy_core", "configured_core", "canonical", "canonical_and_alternate", "cad_only",
])
def test_normal_startup_diagnostics(tmp_path: Path, case: str) -> None:
    core = ROOT / "aieng"
    if case in {"missing_comparator", "missing_detector", "other_healthy_core", "configured_core"}:
        core = tmp_path / "core"
        shutil.copytree(ROOT / "aieng" / "src", core / "src", ignore=shutil.ignore_patterns("__pycache__"))
        if case in {"missing_comparator", "missing_detector"}:
            module = "cae_result_summary.py" if case == "missing_comparator" else "cae_artifact_detector.py"
            (core / "src" / "aieng" / module).unlink()
    env = {key: os.environ[key] for key in (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    ) if key in os.environ}
    env.update(AIENG_ROOT=str(core), AIENG_PLATFORM_DATA=str(tmp_path / "data"),
               AIENG_BACKEND_URL="", PYTHONDONTWRITEBYTECODE="1",
               # Source-checkout equivalent of the required installed core dependency.
               # Do not import it, or prioritize the configured copy, before startup.
               PYTHONPATH=str(ROOT / "aieng" / "src"))
    if case == "configured_core":
        env["PYTHONPATH"] = str(core / "src")
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__)), case],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    body = observed["response"]
    assert observed["before_startup"] is None
    assert observed["package_unchanged"] is True
    assert body["claim_advancement"] == "none"
    assert body["warnings"] == []
    diagnostics = body["diagnostics"]
    assert all(item.get("component") and item.get("next_action") for item in diagnostics)
    for diagnostic in diagnostics:
        for value in diagnostic.values():
            if isinstance(value, str):
                assert str(core) not in value
                assert str(ROOT) not in value
                assert all(origin not in value for origin in observed["origins"].values() if origin)
    print(json.dumps({"case": case, "loaded_core_matches_configured": {
        component: Path(origin).is_relative_to((core / "src").resolve())
        for component, origin in observed["origins"].items()
    }, "diagnostics": diagnostics}, sort_keys=True))
    codes = {item["code"] for item in diagnostics}
    if case.startswith("alternate_"):
        assert codes == {"target_artifact_path_unsupported"}
        expected = "task/design_targets.yml" if case.endswith("yml") else "targets/design_targets.json"
        assert diagnostics[0]["artifact_paths"] == [expected]
        assert "task/design_targets.yaml" in diagnostics[0]["next_action"]
        assert body["design_targets"]["count"] == 1
        assert body["target_comparison"]["available"] is False
        assert body["target_comparison"]["warnings"][0].startswith("task/design_targets.yaml not found in package:")
    elif case in {"missing_comparator", "missing_detector", "other_healthy_core"}:
        # Assert origins, not an assumption that AIENG_ROOT controls import order.
        assert codes == {"core_source_mismatch"}
        assert {item["component"] for item in diagnostics} == {"target_comparator", "cae_artifact_detector"}
        for item in diagnostics:
            assert set(item) == {"code", "component", "next_action"}
            origin = Path(observed["origins"][item["component"]])
            assert origin.is_relative_to((ROOT / "aieng" / "src").resolve())
            assert not origin.is_relative_to((core / "src").resolve())
            assert "configured AIENG_ROOT/src" in item["next_action"]
            assert "restart" in item["next_action"]
        assert body["target_comparison"]["items"][0]["status"] == "fail"
        assert body["cae"]["artifact_detection"] is not None
    elif case == "cad_only":
        assert codes == {"cad_only_no_targets"}
        assert body["target_comparison"]["available"] is False
    else:
        assert diagnostics == []
        assert body["target_comparison"]["items"][0]["status"] == "fail"
        if case == "configured_core":
            assert all(Path(origin).is_relative_to((core / "src").resolve())
                       for origin in observed["origins"].values())


def _read_startup_context(case: str) -> dict:
    import asyncio
    import zipfile

    sys.path.insert(0, str(ROOT / "aieng-ui" / "backend"))
    before_startup = sys.modules.get("aieng")
    from app.mcp_server import _build_mcp_server

    server = _build_mcp_server()
    from app.config import Settings
    from app.project_io import default_project, project_dir, save_project
    from test_mcp_protocol_smoke import _connected_client

    settings = Settings.from_env()
    project = default_project("startup-diagnostics")
    project["aieng_file"] = "test.aieng"
    save_project(settings, project)
    package = project_dir(settings, project["id"]) / "test.aieng"
    target = json.dumps({"targets": [{
        "id": "stress_limit", "metric": "max_von_mises_stress", "operator": "<=",
        "value": 150.0, "unit": "MPa",
    }]})
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", '{"model_id":"startup-diagnostics"}')
        if case != "cad_only":
            member = {"alternate_yml": "task/design_targets.yml",
                      "alternate_json": "targets/design_targets.json"}.get(case, "task/design_targets.yaml")
            archive.writestr(member, target)
            archive.writestr("results/computed_metrics.json", json.dumps({
                "global_metrics": {"max_von_mises_stress": {"value": 172.5, "unit": "MPa"}},
                "load_cases": [],
            }))
            if case == "canonical_and_alternate":
                archive.writestr("task/design_targets.yml", target)
    original = package.read_bytes()

    async def read() -> dict:
        async with _connected_client(server) as client:
            await client.call_tool("aieng_agent_readme", {})
            result = await client.call_tool("aieng_agent_context", {"project_id": project["id"]})
            assert not result.model_dump(by_alias=True)["isError"], result
            return json.loads("".join(getattr(block, "text", "") for block in result.content))

    response = asyncio.run(asyncio.wait_for(read(), timeout=60))
    return {
        "response": response, "before_startup": before_startup,
        "origins": {component: getattr(sys.modules.get(module), "__file__", None) for component, module in (
            ("aieng", "aieng"), ("target_comparator", "aieng.cae_result_summary"),
            ("cae_artifact_detector", "aieng.cae_artifact_detector"),
        )},
        "package_unchanged": package.read_bytes() == original,
    }


if __name__ == "__main__":
    print(json.dumps(_read_startup_context(sys.argv[1])))
