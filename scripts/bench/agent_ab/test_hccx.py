"""Tests for the Hephaestus-CCX adapter's own logic (the benchmark's grader is not run here)."""
from __future__ import annotations

import json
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
    assert result == {"submitted": False, "grading_valid": True, "strict_pass": False, "req_pass_fraction": 0.0,
                      "task_success": False}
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


@pytest.mark.parametrize("grade, valid, stage", [
    ({"stages": {"build": {"rc": 1}}, "final_msg": "build.py failed"}, True, "build"),            # the submission
    ({"stages": {"build": {"rc": 0}}, "final_msg": "build.py did not produce meta.json"}, True, "build"),
    ({"stages": {"build": {"rc": 0}, "gmsh": {"rc": 3221226356}}, "final_msg": "gmsh meshing failed"},
     False, "gmsh"),                                                                             # the grader
    ({}, False, None),                                                                           # no grade.json
])
def test_missing_summary_is_classified(grade: dict, valid: bool, stage: str | None) -> None:
    result = hccx.classify_missing_summary(grade)
    assert result["grading_valid"] is valid and result["failed_stage"] == stage


_DONE = '{"type": "result", "result": "done", "total_cost_usd": 0.01, "num_turns": 1}'


def _run_trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str],
               result_line: str = _DONE, exit_code: int = 0) -> Path:
    import subprocess

    import run_trial

    def fake_claude(command, stdout=None, **kwargs):  # noqa: ANN001
        stdout.write(result_line + "\n")
        stdout.flush()
        return subprocess.CompletedProcess(command, exit_code)

    monkeypatch.setattr(run_trial.subprocess, "run", fake_claude)
    monkeypatch.setattr(run_trial.shutil, "which", lambda name: "claude")
    monkeypatch.setattr(run_trial.hccx, "task_prompt", lambda kit: "prompt")
    for name in ("HCCX_REPO", "HCCX_PYTHON", "HCCX_CCX"):
        monkeypatch.setenv(name, name.lower())
    monkeypatch.setattr(sys, "argv", ["run_trial.py", "--checkout", str(tmp_path), "--arm", "native", "--index", "1",
                                      "--task", "hccx", "--out", str(tmp_path / "out"), "--native", *argv])
    run_trial.main()
    return tmp_path / "out" / "native-1"


def test_hccx_without_kit_stops_before_creating_the_trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit):
        _run_trial(tmp_path, monkeypatch, [])
    assert not (tmp_path / "out").exists()


def test_grading_timeout_still_writes_the_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("grade_ccx.py", 1800)

    monkeypatch.setattr(hccx, "grade", timeout)
    run_dir = _run_trial(tmp_path, monkeypatch, ["--kit", "single/034"])
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["trial_status"] == "scoring_failed"
    assert summary["score"]["grading_valid"] is False and "TimeoutExpired" in summary["score"]["error"]
    assert summary["cost_usd"] == pytest.approx(0.01)          # the agent's run is kept


@pytest.mark.parametrize(("result_line", "exit_code", "status"), [
    (_DONE, 0, "scored"),
    ('{"type": "result", "is_error": true, "result": "You have hit your limit", "total_cost_usd": 0}', 1,
     "incomplete"),                                                # round 5: a usage limit cut the run off
])
def test_only_a_finished_run_is_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                       result_line: str, exit_code: int, status: str) -> None:
    monkeypatch.setattr(hccx, "grade", lambda *a: {"grading_valid": True, "task_success": False})
    run_dir = _run_trial(tmp_path, monkeypatch, ["--kit", "single/034"], result_line, exit_code)
    assert json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))["trial_status"] == status


def test_a_bracket_run_cut_off_is_incomplete_not_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    import run_trial

    calls: list[list[str]] = []

    def fake_run(command, stdout=None, **kwargs):  # noqa: ANN001
        calls.append(command)
        stdout.write('{"type": "result", "is_error": true, "result": "limit", "total_cost_usd": 0}\n')
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(run_trial.subprocess, "run", fake_run)
    monkeypatch.setattr(run_trial.shutil, "which", lambda name: "claude")
    monkeypatch.setattr(sys, "argv", ["run_trial.py", "--checkout", str(tmp_path), "--arm", "mcp", "--index", "1",
                                      "--task", "bracket", "--out", str(tmp_path / "out")])
    run_trial.main()
    summary = json.loads((tmp_path / "out" / "mcp-1" / "summary.json").read_text(encoding="utf-8"))
    assert summary["trial_status"] == "incomplete" and summary["score"]["task_success"] is None
    assert len(calls) == 1                                          # score.py never ran


def test_missing_grader_env_stops_before_the_agent_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import run_trial

    started: list[object] = []
    monkeypatch.setattr(run_trial.subprocess, "run", lambda *a, **k: started.append(a))
    monkeypatch.setenv("HCCX_REPO", "repo")
    monkeypatch.setenv("HCCX_PYTHON", "python")
    monkeypatch.delenv("HCCX_CCX", raising=False)
    monkeypatch.setattr(sys, "argv", ["run_trial.py", "--checkout", str(tmp_path), "--arm", "native", "--index", "1",
                                      "--task", "hccx", "--kit", "single/034", "--out", str(tmp_path / "out"),
                                      "--native"])
    with pytest.raises(SystemExit):
        run_trial.main()
    assert started == [] and not (tmp_path / "out").exists()     # no paid run, no orphaned trial
