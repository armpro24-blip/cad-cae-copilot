import hashlib
import json
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app import runtime
from app.app_factory import create_app
from app.config import Settings


@pytest.mark.parametrize("case", [
    "fresh", "both", "frd_only", "refused", "mixed", "write_error", "failed", "missing_frd", "modal", "skipped",
])
def test_solver_artifact_hashes(tmp_path: Path, case: str) -> None:
    create_app(Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng",
        sample_step=tmp_path / "sample.step",
    ))
    package = tmp_path / "model.aieng"
    root = "simulation/runs/run_002/"
    deck = b"*FREQUENCY\n" if case == "modal" else b"*STATIC\r\n** \xff\r\n"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr(root + "solver_input.inp", deck)
        for suffix in ("frd", "dat"):
            if case == "fresh" or (case == "mixed" and suffix == "dat"):
                continue
            zf.writestr(root + "outputs/result." + suffix, b"old")

    outputs = {"frd": b"fresh\x00\r\n", "dat": b"\xff\n"}
    if case == "frd_only":
        del outputs["dat"]
    if case == "missing_frd":
        del outputs["frd"]

    def run(cmd, *, cwd, **kwargs):
        assert (Path(cwd) / "solver_input.inp").read_bytes() == deck
        for suffix, data in outputs.items():
            (Path(cwd) / f"solver_input.{suffix}").write_bytes(data)
        return subprocess.CompletedProcess(cmd, int(case == "failed"), "", "")

    rewrites = []
    original_write = zipfile.ZipFile.writestr

    def write(archive, name, data, *args, **kwargs):
        if archive.mode == "w" and name == "manifest.json":
            rewrites.append(archive.filename)
        if case == "write_error" and name == root + "outputs/result.frd":
            raise OSError("FRD write failed")
        return original_write(archive, name, data, *args, **kwargs)

    command = [] if case == "skipped" else ["ccx"]
    with (
        patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(command, {})),
        patch.object(zipfile.ZipFile, "writestr", write),
        patch("app.runtime_registry.cae._record_solver_validation_in_package"),
        patch("app.runtime_registry.cae._append_audit_event_to_package"),
        patch("subprocess.run", side_effect=run) as execute,
    ):
        result = runtime.invoke_tool("cae.run_solver", {
            "package_path": str(package),
            "input_deck_path": root + "solver_input.inp",
            "overwrite": case not in {"refused", "fresh", "mixed"},
            "extract_results": False,
            "refresh_summary": False,
            "auto_import_evidence": False,
        })

    with zipfile.ZipFile(package) as zf:
        if case == "skipped":
            execute.assert_not_called()
            assert result["code"] == "solver_not_found"
            assert root + "solver_run.json" not in zf.namelist()
            return
        execute.assert_called_once()
        record = json.loads(zf.read(root + "solver_run.json"))
        assert record["run_id"] == "run_002"
        assert record["input_files"] == [root + "solver_input.inp"]
        assert record["solved"] is (case != "failed")
        changed = [a["path"] for a in result["changed_artifacts"]]
        if case == "fresh":
            assert len(rewrites) == 1
            assert changed == [root + name for name in (
                "solver_log.txt", "outputs/result.frd", "outputs/result.dat", "solver_run.json",
            )]
            assert not any("already exists" in w for w in record["warnings"])
        if case in {"mixed", "write_error"}:
            assert root + "outputs/result.frd" not in changed
            assert zf.read(root + "outputs/result.frd") == b"old"
            assert zf.read(root + "outputs/result.dat") == outputs["dat"]
            assert any("NOT this run" in w for w in record["warnings"])
            if case == "write_error":
                assert any("FRD write failed" in w for w in record["warnings"])
        if case in {"fresh", "both", "frd_only", "modal"}:
            expected = {"solver_input.inp": deck}
            expected.update({f"outputs/result.{ext}": data for ext, data in outputs.items()})
            assert record["artifact_sha256"] == {
                name: hashlib.sha256(data).hexdigest() for name, data in expected.items()
            }
            assert all(zf.read(root + name) == data for name, data in expected.items())
        else:
            assert "artifact_sha256" not in record
