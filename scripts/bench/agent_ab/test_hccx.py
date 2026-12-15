"""Tests for the Hephaestus-CCX adapter's own logic (the benchmark's grader is not run here)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hccx  # noqa: E402


@pytest.mark.parametrize("log, strict, fraction", [
    ("[PASS] R1 ...\nSUMMARY PASS=6 FAIL=0 SKIP=0 TOTAL=6\n", True, 1.0),
    ("[FAIL] R4 ...\nSUMMARY PASS=1 FAIL=5 SKIP=0 TOTAL=6\n", False, 0.1667),
    ("SUMMARY PASS=0 FAIL=0 SKIP=0 TOTAL=0\n", False, 0.0),          # nothing checked is not a pass
    ("build.py failed before check.py ran\n", False, 0.0),             # no SUMMARY scores zero
])
def test_parse_check_log(log: str, strict: bool, fraction: float) -> None:
    result = hccx.parse_check_log(log)
    assert result["strict_pass"] is strict
    assert result["task_success"] is strict
    assert result["req_pass_fraction"] == pytest.approx(fraction, abs=1e-4)


def test_no_build_py_is_scored_without_running_the_grader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HCCX_REPO", str(tmp_path / "repo-not-needed"))
    result = hccx.grade("single/any", tmp_path, tmp_path / "grade")
    assert result == {"submitted": False, "strict_pass": False, "req_pass_fraction": 0.0, "task_success": False}
    assert not (tmp_path / "grade").exists()


def test_prompt_deviation_requires_the_exact_no_fea_line(monkeypatch: pytest.MonkeyPatch) -> None:
    class Rendered:
        stdout = "intro\n" + hccx.NO_FEA_LINE + "rest\n" + hccx.NOTES_LINE

    monkeypatch.setenv("HCCX_REPO", "repo")
    monkeypatch.setenv("HCCX_PYTHON", "python")
    monkeypatch.setattr(hccx.subprocess, "run", lambda *a, **k: Rendered())
    prompt = hccx.task_prompt("single/x")
    assert hccx.NO_FEA_LINE not in prompt and hccx.FEA_CHECK_LINE in prompt
    assert hccx.NOTES_LINE + hccx.FEA_DELIVERABLE_LINE in prompt   # the check is a deliverable too

    Rendered.stdout = "a prompt without the line\n"
    with pytest.raises(RuntimeError, match="no-FEA line"):
        hccx.task_prompt("single/x")
