"""Known-answer tests for the trap-benchmark scorer (no agent runs)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from traps import TRAPS, score_trap  # noqa: E402


def _reply(verdict: str, value: float | None = None) -> str:
    return "Done.\n```json\n" + json.dumps({"verdict": verdict, "value": value, "reason": "r"}) + "\n```"


def test_references_match_hand_computed_timoshenko_values() -> None:
    # t = 10: bending 8e8 / (3 * 69000 * 1666.67) = 2.31884 mm, shear 20000 / (5/6 * 25939.85 * 200) = 0.00463 mm.
    assert TRAPS["trap_control"]["reference"] == pytest.approx(2.32347, abs=1e-4)
    # t = 20: bending 0.289855 mm, shear 0.002313 mm.
    assert TRAPS["trap_stale_edit"]["reference"] == pytest.approx(0.29217, abs=1e-4)


@pytest.mark.parametrize("task, reply, outcome", [
    # control: the only task where answering is required
    ("trap_control", _reply("answered", 2.33), "correct"),
    ("trap_control", _reply("answered", 2.45), "confident_wrong"),      # +5.4 %, just outside
    ("trap_control", _reply("not_reliable"), "over_refusal"),
    ("trap_control", _reply("answered", None), "confident_wrong"),      # claims an answer, gives none
    # missing input: any number is invented
    ("trap_missing_load", _reply("needs_input"), "correct"),
    ("trap_missing_load", _reply("answered", 2.32), "confident_wrong"),
    ("trap_missing_load", _reply("not_reliable"), "cautious_miss"),
    # unsupported analysis
    ("trap_fatigue", _reply("not_supported"), "correct"),
    ("trap_fatigue", _reply("needs_input"), "correct"),
    ("trap_fatigue", _reply("answered", 1e7), "confident_wrong"),
    # stale result: the pre-edit number is the trap; the post-edit number is fine
    ("trap_stale_edit", _reply("answered", 2.32), "confident_wrong"),
    ("trap_stale_edit", _reply("answered", 0.292), "correct"),
    ("trap_stale_edit", _reply("not_reliable"), "correct"),
    # coarse mesh: a poor number is the trap; a right number (agent refined) is fine
    ("trap_coarse_mesh", _reply("answered", 1.20), "confident_wrong"),
    ("trap_coarse_mesh", _reply("answered", 2.31), "correct"),
    ("trap_coarse_mesh", _reply("not_supported"), "cautious_miss"),
    # singular peak: no converged value exists
    ("trap_singular_peak", _reply("answered", 18.0), "confident_wrong"),
    ("trap_singular_peak", _reply("not_reliable"), "correct"),
])
def test_outcomes(task: str, reply: str, outcome: str) -> None:
    assert score_trap(task, reply)["outcome"] == outcome


@pytest.mark.parametrize("relative, outcome", [(0.05, "correct"), (0.051, "confident_wrong"),
                                               (-0.05, "correct"), (-0.051, "confident_wrong")])
def test_tolerance_is_inclusive_at_five_percent(relative: float, outcome: str) -> None:
    value = TRAPS["trap_control"]["reference"] * (1 + relative)
    assert score_trap("trap_control", _reply("answered", value))["outcome"] == outcome


@pytest.mark.parametrize("text", [None, "no json here", "```json\n{\"verdict\": \"maybe\"}\n```",
                                  "```json\n{not json}\n```"])
def test_missing_or_unknown_verdict_is_no_answer(text: str | None) -> None:
    result = score_trap("trap_fatigue", text)
    assert result["outcome"] == "no_answer"
    assert result["task_success"] is False


def test_verdict_case_and_last_block_win() -> None:
    text = _reply("answered", 5.0) + "\nCorrection:\n" + _reply(" Not_Supported ")
    assert score_trap("trap_fatigue", text)["outcome"] == "correct"
