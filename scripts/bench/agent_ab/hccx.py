"""Hephaestus-CCX (H-CCX) tasks for the A/B harness, using the benchmark's own code.

The prompt comes from the benchmark's renderer (prompts/build_eval_prompt.py)
and the score from its grader (scripts/ccx_eval/grade_ccx.py): nothing about
the task or the grading is reimplemented here. https://github.com/guijinSON/Hephaestus-CCX

One deviation from the official one-shot protocol, applied to both arms: the
prompt's "Do NOT run any FEA" line is replaced by an instruction to check the
requirements with FEA and revise before submitting, because the closed
CAD -> FEA loop is what this comparison measures (the paper's own loop setting
feeds FEA back too), and an `fea_check.md` deliverable records the check.
Allowing FEA, then asking for it in the constraint list, was not enough: in
two pilot rounds no agent in either arm ran any (see HCCX.md). Scores are
comparable between our arms, not with the paper's one-shot numbers.

Environment:
    HCCX_REPO    the benchmark checkout
    HCCX_PYTHON  a python with cadquery, build123d and gmsh (runs build.py and gmsh)
    HCCX_CCX     a CalculiX launcher the grader can call as one executable
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

NO_FEA_LINE = "- Do NOT run any FEA, meshing, or analysis. Only produce the STEP file.\n"
FEA_CHECK_LINE = ("- Before you submit, check the requirements you can with finite-element analysis and "
                  "revise the design until they pass; say in notes.md which ones it cannot meet. The grader "
                  "runs its own analysis on your out.step.\n")

NOTES_LINE = "- `notes.md` \u2014 short notes on design choices, deviations, and any constraints you couldn't satisfy\n"
FEA_DELIVERABLE_LINE = ("- `fea_check.md` \u2014 for each requirement you checked: the analysis you ran (solver, mesh "
                        "size), the computed value and the limit; list the ones you could not check and why\n")


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set; see the hccx module docstring")
    return value


def check_env() -> None:
    """Fail before an agent run is paid for, not at grading time after it."""
    for name in ("HCCX_REPO", "HCCX_PYTHON", "HCCX_CCX"):
        _env(name)


def task_prompt(kit: str) -> str:
    """The benchmark's own prompt for `kit` (e.g. 'single/011_...'), asking for an FEA self-check."""
    repo = Path(_env("HCCX_REPO"))
    prompt = subprocess.run(
        # -X utf8: the renderer prints non-ASCII text; Windows would otherwise use cp1252.
        [_env("HCCX_PYTHON"), "-I", "-X", "utf8", str(repo / "prompts" / "build_eval_prompt.py"),
         str(repo / "benchmark" / "kits" / kit)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    if prompt.count(NO_FEA_LINE) != 1:
        raise RuntimeError("the benchmark prompt changed: the no-FEA line was not found exactly once")
    if prompt.count(NOTES_LINE) != 1:
        raise RuntimeError("the benchmark prompt changed: the notes.md deliverable line was not found exactly once")
    return prompt.replace(NO_FEA_LINE, FEA_CHECK_LINE).replace(NOTES_LINE, NOTES_LINE + FEA_DELIVERABLE_LINE)


def grade(kit: str, submission_dir: Path, work_dir: Path) -> dict:
    """Grade the submitted build.py with the benchmark's grader in a fresh work_dir."""
    repo = Path(_env("HCCX_REPO"))
    build = submission_dir / "build.py"
    if not build.exists():
        return {"submitted": False, "grading_valid": True, "strict_pass": False, "req_pass_fraction": 0.0,
                "task_success": False}
    # The whole kit, as the grader expects (check.py reads spec.json beside it),
    # with the reference build.py replaced by the submission.
    shutil.copytree(repo / "benchmark" / "kits" / kit, work_dir)
    shutil.copy2(build, work_dir / "build.py")
    env = {**os.environ, "CCX": _env("HCCX_CCX"), "EVAL_PYTHON": _env("HCCX_PYTHON")}
    proc = subprocess.run(
        [_env("HCCX_PYTHON"), "-I", str(repo / "scripts" / "ccx_eval" / "grade_ccx.py"), str(work_dir)],
        capture_output=True, text=True, env=env, timeout=1800,
    )
    check_log = work_dir / "check.log"
    result = {"submitted": True, "grader_rc": proc.returncode,
              **parse_check_log(check_log.read_text(encoding="utf-8", errors="replace")
                                if check_log.exists() else "")}
    if result["summary"] is None:
        result.update(classify_missing_summary(_read_json(work_dir / "grade.json")))
    return result


def classify_missing_summary(grade: dict) -> dict:
    """Why check.py gave no SUMMARY: the submission's fault or the grader's.

    A build.py that fails, or produces no out.step / meta.json, is the
    submission's failure and scores zero. A later stage (gmsh, BC wiring,
    CalculiX, check.py) failing leaves no valid measurement: on Windows the
    grader's own gmsh HXT mesher crashed on kit 011 for both arms. Those are
    reported as invalid grading, not as a failed design.
    """
    stages = grade.get("stages") or {}
    failed = next((name for name, stage in stages.items() if (stage or {}).get("rc") not in (0, None)), None)
    message = str(grade.get("final_msg") or "")
    if failed == "build" or "did not produce" in message:
        return {"grading_valid": True, "failed_stage": "build", "grader_message": message}
    return {"grading_valid": False, "failed_stage": failed, "grader_message": message or "no grade.json"}


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def parse_check_log(text: str) -> dict:
    """Strict pass and requirement pass fraction from check.py's SUMMARY line.

    A missing SUMMARY (the pipeline stopped before check.py) scores zero.
    """
    match = re.search(r"SUMMARY PASS=(\d+) FAIL=(\d+) SKIP=(\d+) TOTAL=(\d+)", text)
    if not match:
        return {"grading_valid": True, "strict_pass": False, "req_pass_fraction": 0.0, "task_success": False,
                "summary": None}
    passed, failed, skipped, total = map(int, match.groups())
    strict = total > 0 and passed == total
    return {"grading_valid": True, "strict_pass": strict,
            "req_pass_fraction": round(passed / total, 4) if total else 0.0,
            "task_success": strict, "summary": {"pass": passed, "fail": failed, "skip": skipped, "total": total}}
