import hashlib
import json
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from app import aieng_bridge, runtime
from app.app_factory import create_app
from _api_support import _make_patch_settings, _make_test_frd


STATUS = "validation/status.yaml"
REPORT = "validation/completeness_report.json"
MARKDOWN = ("README_FOR_AI.md", "ai/summary.md")
TRACKING = "state/generated_handoff_sha256.json"
RUN = "simulation/runs/run_001/"


@pytest.mark.parametrize("case", [
    "default", "disabled", "legacy", "failure", "failed_run", "redirect", STATUS, REPORT, *MARKDOWN,
])
def test_solver_handoff(tmp_path: Path, case: str, monkeypatch) -> None:
    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    pkg = tmp_path / "part.aieng"
    step = tmp_path / "part.step"
    step.write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;")
    aieng_bridge.import_step_to_aieng(step, pkg, aieng_root=settings.aieng_root)
    enriched = aieng_bridge.enrich_imported_package(
        pkg, aieng_root=settings.aieng_root, topology_backend="mock",
    )
    assert enriched["status"] == "ok", enriched
    with zipfile.ZipFile(pkg) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    if case == "legacy":
        del members[TRACKING]
    elif case == "redirect":
        manifest = json.loads(members["manifest.json"])
        manifest["resources"]["ai"]["summary"] = "ai/custom.md"
        members["manifest.json"] = json.dumps(manifest).encode()
        members["ai/custom.md"] = b"review notes"
    elif case in MARKDOWN:
        members[case] += b"\nProject notes\n"
    elif case == STATUS:
        members[case] += b"reviewer_override: hold\n"
    elif case == REPORT:
        members[case] = json.dumps({**json.loads(members[case]), "custom": True}).encode()
    elif case == "failure":
        def fail(*args, **kwargs):
            raise OSError("summary writer unavailable")

        monkeypatch.setattr("aieng.ai.summary_writer.summarize_package", fail)
    members[RUN + "solver_input.inp"] = b"*STATIC\n"
    with zipfile.ZipFile(pkg, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)

    frd = _make_test_frd({1: [1., 0., 0., 1.]}, None).encode()

    def run(cmd, *, cwd, **kwargs):
        (Path(cwd) / "solver_input.frd").write_bytes(frd)
        return subprocess.CompletedProcess(cmd, int(case == "failed_run"), "", "")

    args = {"package_path": str(pkg), "input_deck_path": RUN + "solver_input.inp"}
    if case == "disabled":
        args["refresh_summary"] = False
    with (
        patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["ccx"], {})),
        patch("subprocess.run", side_effect=run),
    ):
        result = runtime.invoke_tool("cae.run_solver", args)

    assert result["status"] == ("failed" if case == "failed_run" else "completed"), result
    with zipfile.ZipFile(pkg) as archive:
        assert archive.read(RUN + "outputs/result.frd") == frd
        assert archive.read(RUN + "solver_input.inp") == b"*STATIC\n"
        assert json.loads(archive.read(RUN + "solver_run.json"))["solved"] == (case != "failed_run")
        if case == "default":
            evidence = yaml.safe_load(archive.read(STATUS))["external_solver_evidence"]
            assert evidence["completed_run_ids"] == ["run_001"]
            assert evidence["metrics_run_id"] == "run_001"
            for name in MARKDOWN:
                assert b"1 completed of 1" in archive.read(name)
                assert b"run run_001:" in archive.read(name)
            categories = json.loads(archive.read(REPORT))["categories"]
            status = next(item for item in categories if item["category"] == "validation_status")
            assert status["status"] == "available"
            assert json.loads(archive.read(TRACKING)) == {
                path: hashlib.sha256(archive.read(path)).hexdigest() for path in (STATUS, REPORT, *MARKDOWN)
            }
        else:
            if case == "redirect":
                assert json.loads(archive.read("manifest.json"))["resources"]["ai"]["summary"] == "ai/custom.md"
                assert archive.read("ai/custom.md") == b"review notes"
            for name in (STATUS, REPORT, *MARKDOWN, TRACKING):
                if name in members:
                    assert archive.read(name) == members[name]
                else:
                    assert name not in archive.namelist()
            if case not in ("disabled", "failed_run"):
                expected = "summary writer unavailable" if case == "failure" else "preserved"
                assert any(expected in warning for warning in result["warnings"]), result
