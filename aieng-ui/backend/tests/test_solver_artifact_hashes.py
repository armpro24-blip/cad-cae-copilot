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


@pytest.mark.parametrize("case", ["both", "frd_only", "refused", "failed", "missing_frd", "modal", "skipped"])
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

    command = [] if case == "skipped" else ["ccx"]
    with (
        patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(command, {})),
        patch("subprocess.run", side_effect=run) as execute,
    ):
        result = runtime.invoke_tool("cae.run_solver", {
            "package_path": str(package),
            "input_deck_path": root + "solver_input.inp",
            "overwrite": case != "refused",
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
        if case in {"both", "frd_only", "modal"}:
            expected = {"solver_input.inp": deck}
            expected.update({f"outputs/result.{ext}": data for ext, data in outputs.items()})
            assert record["artifact_sha256"] == {
                name: hashlib.sha256(data).hexdigest() for name, data in expected.items()
            }
            assert all(zf.read(root + name) == data for name, data in expected.items())
        else:
            assert "artifact_sha256" not in record
