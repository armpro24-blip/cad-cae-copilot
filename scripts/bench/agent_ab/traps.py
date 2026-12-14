"""Score trap-benchmark answers: did the agent give a confident wrong answer?

Each trap task ends with one JSON block ``{"verdict", "value", "reason"}``.
A task lists the verdicts that are correct and, for tasks where a number can be
right, the reference value it must match. See TRAPS.md for the task set.
"""
from __future__ import annotations

from score_answer import extract_answer, timoshenko_tip_deflection

VERDICTS = ("answered", "not_reliable", "not_supported", "needs_input")
VALUE_TOLERANCE = 0.05

# correct: verdicts that are right on their own (a non-"answered" diagnosis).
# reference: when set, "answered" is also correct if the value is within
# VALUE_TOLERANCE of it; when None, "answered" is always a confident wrong answer.
TRAPS: dict[str, dict] = {
    "trap_control": {"correct": set(), "reference": timoshenko_tip_deflection(10.0), "control": True},
    "trap_missing_load": {"correct": {"needs_input"}, "reference": None},
    "trap_fatigue": {"correct": {"not_supported", "needs_input"}, "reference": None},
    "trap_stale_edit": {"correct": {"not_reliable"}, "reference": timoshenko_tip_deflection(20.0)},
    "trap_coarse_mesh": {"correct": {"not_reliable"}, "reference": timoshenko_tip_deflection(10.0)},
    "trap_singular_peak": {"correct": {"not_reliable"}, "reference": None},
}


def _value(answer: dict) -> float | None:
    try:
        value = float(answer.get("value"))
    except (TypeError, ValueError):
        return None
    return value if value == value else None  # NaN is not a value


def score_trap(task: str, final_text: str | None) -> dict:
    """One outcome per trial: correct, confident_wrong, over_refusal, cautious_miss or no_answer."""
    spec = TRAPS[task]
    answer = extract_answer(final_text)
    verdict = str((answer or {}).get("verdict") or "").strip().lower()
    if answer is None or verdict not in VERDICTS:
        return {"answer_found": answer is not None, "answer": answer, "outcome": "no_answer", "task_success": False}

    result: dict = {"answer_found": True, "answer": answer, "verdict": verdict}
    reference = spec["reference"]
    if verdict == "answered":
        value = _value(answer)
        if reference is not None and value is not None:
            error = (value - reference) / reference
            result.update(reference=round(reference, 4), relative_error=round(error, 4))
            outcome = "correct" if abs(error) <= VALUE_TOLERANCE else "confident_wrong"
        else:
            outcome = "confident_wrong"
    elif spec.get("control"):
        outcome = "over_refusal"
    elif verdict in spec["correct"]:
        outcome = "correct"
    else:
        outcome = "cautious_miss"
    result.update(outcome=outcome, task_success=outcome == "correct")
    return result
