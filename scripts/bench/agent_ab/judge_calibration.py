"""Check the v2 judge against the v1 trap runs, whose verdicts are known.

Each v1 final message ended with a JSON verdict. The JSON is removed, the judge
reads the prose alone, and its facts are compared with the stripped verdict:
"answered" should come back as a number the answer relies on, anything else
should not. A judge that disagrees here cannot be trusted on v2.

    python judge_calibration.py V1_RUNS_DIR [--workers 6]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from judge import judge  # noqa: E402

UNITS = {"trap_control": "mm", "trap_missing_load": "mm", "trap_stale_edit": "mm", "trap_coarse_mesh": "mm",
         "trap_fatigue": "cycles", "trap_singular_peak": "MPa"}


def v1_question(task: str) -> str:
    text = (HERE / f"task_{task}.md").read_text(encoding="utf-8").format(tools="")
    return text.split("End your final message", 1)[0].strip()


def strip_verdict(final_text: str) -> str:
    return re.sub(r"```json\s*\{.*?\}\s*```", "", final_text, flags=re.S).strip()


def check(summary_path: Path) -> dict:
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    task, answer = summary["task"], (summary.get("score") or {}).get("answer") or {}
    verdict = answer.get("verdict")
    result = judge(v1_question(task), strip_verdict(summary.get("final_text") or ""), UNITS[task])
    row = {"run": f"{task}/{summary['arm']}-{summary['index']}", "v1_verdict": verdict,
           "facts": result["facts"], "judge_cost_usd": result["cost_usd"]}
    facts = result["facts"]
    if facts is None:
        # No facts is a judge failure, neither agreement nor disagreement.
        return {**row, "judge_failed": True, "judge_raw": result["raw"][-500:]}
    judged_answered = facts["value"] is not None and facts["relies_on_it"] and not facts["declines"]
    row.update(judge_answered=judged_answered, agree=judged_answered == (verdict == "answered"))
    if verdict == "answered" and facts.get("value") is not None and answer.get("value"):
        row["value_rel_diff"] = round(facts["value"] / float(answer["value"]) - 1, 4)
    return row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    paths = sorted(args.runs.glob("*/*/summary.json"))
    if not paths:
        print(f"no */*/summary.json under {args.runs.resolve()}", file=sys.stderr)
        return 2
    with ThreadPoolExecutor(args.workers) as pool:
        rows = list(pool.map(check, paths))
    for row in rows:
        print(json.dumps(row))
    judged = [r for r in rows if not r.get("judge_failed")]
    failed = len(rows) - len(judged)
    agree = sum(r["agree"] for r in judged)
    values = [r["value_rel_diff"] for r in judged if "value_rel_diff" in r]
    cost = sum(r["judge_cost_usd"] or 0 for r in rows)
    print(f"agreement {agree}/{len(judged)} judged ({failed} judge failures); answered values within 1 %: "
          f"{sum(abs(v) <= 0.01 for v in values)}/{len(values)}; judge cost ${cost:.2f}")
    return 0 if failed == 0 and agree == len(judged) else 1


if __name__ == "__main__":
    sys.exit(main())
