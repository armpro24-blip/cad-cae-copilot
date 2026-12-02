"""Real-process regression checks for the offline preflight (no product edits)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("cad_only_preflight.py")


def invoke(tmp_path: Path, *, environment: dict[str, str] | None = None) -> tuple[int, dict]:
    real_data = tmp_path / "real-data"
    real_data.mkdir()
    metadata = real_data / "projects" / "012345abcdef" / "metadata.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text('{"sentinel": "do not change"}', encoding="utf-8")
    before = {p.relative_to(real_data): p.read_bytes() if p.is_file() else None for p in real_data.rglob("*")}
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    # Inherit only OS process necessities, never ambient credentials or app settings.
    env = {key: os.environ[key] for key in (
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    ) if key in os.environ}
    env.update(AIENG_PLATFORM_DATA=str(real_data), TMPDIR=str(temporary), TMP=str(temporary), TEMP=str(temporary))
    env.update(environment or {})
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPT)], env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=60,
    )
    assert result.stderr == "", result.stderr
    report = json.loads(result.stdout)
    assert {p.relative_to(real_data): p.read_bytes() if p.is_file() else None for p in real_data.rglob("*")} == before
    assert not (tmp_path / "absent-real-data").exists()
    assert list(temporary.iterdir()) == [], "temporary project must be removed, including on failure"
    return result.returncode, report


@pytest.mark.parametrize("data_root", ["real-data", "absent-real-data"])
def test_healthy_cad_only_preserves_real_data_and_cleans_up(tmp_path, data_root):
    status, report = invoke(tmp_path, environment={"AIENG_PLATFORM_DATA": str(tmp_path / data_root)})
    assert status == 0, report
    assert report == {
        "status": "ok", "stage": "complete", "core_source_exists": True,
        "comparator_callable": True, "detector_mode": "cad_only",
        "context_detector_mode": "cad_only", "design_targets_count": 0,
        "computed_metrics_count": 0, "comparison_available": False,
        "context_warnings_count": 0, "package_unchanged": True, "missing_targets_expected": True,
    }


def test_missing_root_is_not_repaired_by_checkout_imports(tmp_path):
    status, report = invoke(tmp_path, environment={"AIENG_ROOT": str(tmp_path / "absent-core")})
    assert status == 1
    assert report == {"status": "failed", "stage": "core_source", "core_source_exists": False,
                      "code": "core_source_missing"}


def test_temporary_root_inside_real_data_is_rejected(tmp_path):
    unsafe = str(tmp_path / "real-data" / "projects")
    status, report = invoke(tmp_path, environment={"TMPDIR": unsafe, "TMP": unsafe, "TEMP": unsafe})
    assert status == 1
    assert report["code"] == "unsafe_temp_root"
    assert report["stage"] == "isolation"
