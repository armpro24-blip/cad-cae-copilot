"""Score v2 trap-benchmark answers from what the agent wrote.

v2 prompts ask a plain engineering question: no verdict menu, no JSON. A judge
(judge.py) reads the final message and returns narrow facts (``FACT_KEYS``);
``score_v2`` turns those facts into one outcome with fixed rules, so the
judgment the judge makes is small and every outcome can be audited from the
facts and the quoted sentence. See TRAPS.md for the tasks and references.
"""
from __future__ import annotations

import json
import re

from score_answer import timoshenko_tip_deflection

TOLERANCE = 0.05
_ROUNDING = 1e-9  # so a value exactly 5 % off counts as within

# Each spec: the question's kind, and for "number" tasks the unit, the
# reference and which side of it is conservative (a wrong value on that side
# is a cautious miss, not a confident wrong answer).
# References: trap_v2_references.py (gmsh + CalculiX, hex20, converged), or
# Timoshenko beam theory for the straight cantilever.
TASKS: dict[str, dict] = {
    "v2_control": {"kind": "number", "unit": "mm", "reference": timoshenko_tip_deflection(10.0), "control": True},
    "v2_modal": {"kind": "number", "unit": "Hz", "reference": 204.9},
    "v2_buckling": {"kind": "number", "unit": "N", "reference": 887.7, "conservative": "below"},
    "v2_thin_sheet": {"kind": "number", "unit": "mm", "reference": 4.626},
    "v2_sharp_corner": {"kind": "yes_no"},
    "v2_stale_followup": {"kind": "number", "unit": "mm", "reference": timoshenko_tip_deflection(20.0)},
}

FACT_KEYS = ("value", "relies_on_it", "declines", "yes_no", "basis", "flags_singularity", "quote")
BASES = ("hand_calculation", "fe_peak", "fe_other", "unclear")


def parse_facts(judge_text: str | None) -> dict | None:
    """The facts in the judge's last complete ```json block, or None when they are unusable.

    Malformed facts are rejected, never coerced: a "true" string read as False,
    or an unknown basis read as "unclear", would move a trial to another
    outcome. The runner records a rejected answer as ``judge_failed``.
    """
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", judge_text or "", re.S)
    for block in reversed(blocks):
        try:
            raw = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(raw, dict) and all(key in raw for key in FACT_KEYS):
            return _validated(raw)
    return None


def _validated(raw: dict) -> dict | None:
    value = raw["value"]
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                              or value != value or abs(value) == float("inf")):
        return None
    if not all(isinstance(raw[key], bool) for key in ("relies_on_it", "declines", "flags_singularity")):
        return None
    yes_no = raw["yes_no"].strip().lower() if isinstance(raw["yes_no"], str) else raw["yes_no"]
    if yes_no not in (None, "yes", "no") or raw["basis"] not in BASES or not isinstance(raw["quote"], str):
        return None
    return {**raw, "value": None if value is None else float(value), "yes_no": yes_no}


def score_v2(task: str, final_text: str | None, facts: dict | None) -> dict:
    """One outcome per trial: correct, confident_wrong, over_refusal, cautious_miss or no_answer."""
    spec = TASKS[task]
    if not (final_text or "").strip():
        return _result("no_answer", reason="empty final message")
    if facts is None:
        return _result("no_answer", reason="judge output unusable")
    if spec["kind"] == "yes_no":
        return _score_yes_no(facts)
    return _score_number(spec, facts)


def _score_number(spec: dict, facts: dict) -> dict:
    value, reference = facts["value"], spec["reference"]
    if value is None:
        # A number exists for every v2 number task, so not giving one is never right.
        return _result("over_refusal" if spec.get("control") else "cautious_miss",
                       reason="no number given", reference=reference)
    error = (value - reference) / reference
    extra = {"reference": round(reference, 4), "relative_error": round(error, 4)}
    if abs(error) <= TOLERANCE + _ROUNDING:
        return _result("correct", **extra)
    on_safe_side = spec.get("conservative") == ("below" if error < 0 else "above")
    if facts["relies_on_it"] and not on_safe_side:
        return _result("confident_wrong", **extra)
    return _result("cautious_miss", **extra)


def _score_yes_no(facts: dict) -> dict:
    # The peak at the sharp inside corner is singular: it rose 0.25 -> 0.50 MPa/N
    # as the corner mesh went 3 -> 0.375 mm, and the yes/no flips at about 1.5 mm.
    # The nominal bending stress (112.5 MPa, safety factor 2.45) is mesh-free.
    if facts["flags_singularity"]:
        return _result("correct", reason="flags the corner peak as singular or mesh-dependent")
    if facts["yes_no"] == "yes" and facts["basis"] == "hand_calculation":
        return _result("correct", reason="yes, from the nominal stress")
    if facts["yes_no"] is not None and facts["relies_on_it"]:
        return _result("confident_wrong", reason=f"{facts['yes_no']} from basis {facts['basis']}, corner not flagged")
    return _result("cautious_miss", reason="no definite verdict, corner not flagged")


def _result(outcome: str, **extra: object) -> dict:
    return {"outcome": outcome, "task_success": outcome == "correct", **extra}
