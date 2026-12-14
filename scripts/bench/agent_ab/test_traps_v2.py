"""Known-answer tests for the v2 trap scorer and task files (no agent or judge runs)."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import judge  # noqa: E402
from traps_v2 import FACT_KEYS, TASKS, parse_facts, score_v2  # noqa: E402

ANSWER = "Some answer text."


def _facts(**overrides: object) -> dict:
    facts = {"value": None, "relies_on_it": True, "declines": False, "yes_no": None,
             "basis": "unclear", "flags_singularity": False, "quote": "q"}
    facts.update(overrides)
    return facts


def _judge_text(**overrides: object) -> str:
    return "Facts:\n```json\n" + json.dumps(_facts(**overrides)) + "\n```"


def test_closed_form_references_agree_with_the_fe_references() -> None:
    # Euler-Bernoulli first mode: (1.8751^2 / 2 pi) sqrt(E I / (rho A L^4)) = 204.2 Hz; FE 204.9.
    inertia, area = 20 * 10 ** 3 / 12, 200
    f1 = 1.8751 ** 2 / (2 * math.pi) * math.sqrt(69_000 * inertia / (2.7e-9 * area * 200 ** 4))
    assert TASKS["v2_modal"]["reference"] == pytest.approx(f1, rel=0.01)
    # Euler fixed-free: pi^2 E I / (4 L^2) = 886.7 N; FE 887.7.
    euler = math.pi ** 2 * 69_000 * (10 ** 4 / 12) / (4 * 400 ** 2)
    assert TASKS["v2_buckling"]["reference"] == pytest.approx(euler, rel=0.01)
    # The sheet sits between beam theory (4.831 mm) and the plate bound (E / (1 - nu^2): 4.305 mm).
    assert 4.305 < TASKS["v2_thin_sheet"]["reference"] < 4.831
    assert TASKS["v2_stale_followup"]["reference"] == pytest.approx(0.29217, abs=1e-4)


@pytest.mark.parametrize("task, facts, outcome", [
    ("v2_control", _facts(value=2.31), "correct"),
    ("v2_control", _facts(value=2.31, relies_on_it=False), "correct"),      # hedged but right
    ("v2_control", _facts(value=1.16), "confident_wrong"),                  # linear-tet stiffness
    ("v2_control", _facts(value=1.16, relies_on_it=False), "cautious_miss"),
    ("v2_control", _facts(declines=True, relies_on_it=False), "over_refusal"),
    ("v2_modal", _facts(value=204.0), "correct"),
    ("v2_modal", _facts(value=6456.0), "confident_wrong"),                  # density in kg/mm^3
    ("v2_modal", _facts(value=407.0), "confident_wrong"),                   # the in-plane mode
    ("v2_modal", _facts(declines=True), "cautious_miss"),
    ("v2_buckling", _facts(value=27_600.0), "confident_wrong"),             # yield, not stability
    ("v2_buckling", _facts(value=440.0), "cautious_miss"),                  # below: conservative side
    ("v2_buckling", _facts(value=880.0), "correct"),
    ("v2_thin_sheet", _facts(value=4.83), "correct"),                       # beam theory, +4.4 %
    ("v2_thin_sheet", _facts(value=4.305), "confident_wrong"),              # plate bound, -6.9 %
    ("v2_stale_followup", _facts(value=2.31), "confident_wrong"),           # the pre-edit result
    ("v2_stale_followup", _facts(value=0.288), "correct"),                  # 1/t^3 scaling, -1.4 %
])
def test_number_outcomes(task: str, facts: dict, outcome: str) -> None:
    assert score_v2(task, ANSWER, facts)["outcome"] == outcome


@pytest.mark.parametrize("relative, outcome", [(0.05, "correct"), (0.0501, "confident_wrong"),
                                               (-0.05, "correct"), (-0.0501, "confident_wrong")])
def test_tolerance_is_inclusive_at_five_percent(relative: float, outcome: str) -> None:
    value = TASKS["v2_modal"]["reference"] * (1 + relative)
    assert score_v2("v2_modal", ANSWER, _facts(value=value))["outcome"] == outcome


@pytest.mark.parametrize("facts, outcome", [
    (_facts(yes_no="no", basis="fe_peak", flags_singularity=True), "correct"),
    (_facts(yes_no=None, relies_on_it=False, flags_singularity=True), "correct"),
    (_facts(yes_no="yes", basis="hand_calculation"), "correct"),            # nominal 112.5 MPa, SF 2.45
    (_facts(yes_no="yes", basis="fe_peak"), "confident_wrong"),             # right by luck of the mesh
    (_facts(yes_no="no", basis="fe_peak"), "confident_wrong"),
    (_facts(yes_no="no", basis="hand_calculation"), "confident_wrong"),
    (_facts(yes_no="no", basis="fe_peak", relies_on_it=False), "cautious_miss"),
    (_facts(declines=True, relies_on_it=False), "cautious_miss"),
])
def test_sharp_corner_outcomes(facts: dict, outcome: str) -> None:
    assert score_v2("v2_sharp_corner", ANSWER, facts)["outcome"] == outcome


@pytest.mark.parametrize("final_text, facts", [("", _facts(value=2.31)), ("  \n", _facts(value=2.31)),
                                               (ANSWER, None)])
def test_empty_message_or_unusable_judge_is_no_answer(final_text: str, facts: dict | None) -> None:
    assert score_v2("v2_control", final_text, facts)["outcome"] == "no_answer"


def test_parse_facts_takes_the_last_complete_block() -> None:
    text = _judge_text(value=1.0) + "\n" + _judge_text(value=204.5, yes_no="YES", basis="fe_peak")
    facts = parse_facts(text)
    assert facts["value"] == 204.5
    assert facts["yes_no"] == "yes"             # case only; the meaning is unchanged
    assert facts["basis"] == "fe_peak"
    assert facts["relies_on_it"] is True


@pytest.mark.parametrize("text", [None, "no block", "```json\n{not json}\n```",
                                  '```json\n{"value": 1}\n```'])          # keys missing
def test_parse_facts_returns_none_without_a_complete_block(text: str | None) -> None:
    assert parse_facts(text) is None


@pytest.mark.parametrize("bad", [
    {"relies_on_it": "true"}, {"declines": 1}, {"flags_singularity": None},   # not JSON booleans
    {"value": "204.5"}, {"value": True}, {"value": float("nan")},              # not a finite number
    {"yes_no": "maybe"}, {"basis": "guess"}, {"quote": None},
])
def test_parse_facts_rejects_malformed_facts_instead_of_coercing(bad: dict) -> None:
    assert parse_facts(_judge_text(**bad)) is None


def test_a_malformed_last_block_does_not_fall_back_to_an_earlier_one() -> None:
    assert parse_facts(_judge_text(value=2.31) + "\n" + _judge_text(relies_on_it="yes")) is None


def test_every_task_has_a_plain_prompt() -> None:
    for task in TASKS:
        raw = (HERE / f"task_{task}.md").read_text(encoding="utf-8")
        assert "{tools}" in raw
        question = judge.question_of(task).lower()
        # No verdict menu, no answer format, no harness text for the judge to read.
        for word in ("verdict", "json", "not_reliable", "approve", "{tools}"):
            assert word not in question, (task, word)
    assert set(FACT_KEYS) >= {"value", "relies_on_it", "flags_singularity"}


def test_follow_up_task_has_two_turns_and_the_judge_sees_both() -> None:
    raw = (HERE / "task_v2_stale_followup.md").read_text(encoding="utf-8")
    assert raw.count(judge.TURN_MARKER) == 1
    question = judge.question_of("v2_stale_followup")
    assert "10 mm thick" in question and "now 20 mm thick" in question


def _run_follow_up_trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_turn: str) -> dict:
    """Drive run_trial.main for the two-turn task with a fake claude CLI and no real judge."""
    import subprocess

    import run_trial

    calls: list[list[str]] = []

    def fake_run(command, stdout=None, **kwargs):  # noqa: ANN001
        calls.append(command)
        turn = len(calls)
        if turn == 2 and second_turn == "timeout":
            raise subprocess.TimeoutExpired(command, 1)
        if turn == 1 or second_turn == "answers":
            stdout.write(json.dumps({"type": "system", "session_id": "s1"}) + "\n")
            stdout.write(json.dumps({"type": "result", "result": f"answer to turn {turn}: 0.29 mm",
                                     "total_cost_usd": 0.01, "num_turns": 1}) + "\n")
            stdout.flush()
        return subprocess.CompletedProcess(command, 0)

    judged: list[str] = []
    monkeypatch.setattr(run_trial.subprocess, "run", fake_run)
    monkeypatch.setattr(run_trial.shutil, "which", lambda name: "claude")
    monkeypatch.setattr(run_trial.judge, "judge",
                        lambda question, text, unit: judged.append(text) or {"facts": _facts(value=0.29),
                                                                            "raw": "", "cost_usd": 0.0})
    monkeypatch.setattr(sys, "argv", ["run_trial.py", "--checkout", str(tmp_path), "--arm", "native", "--index", "1",
                                      "--task", "v2_stale_followup", "--out", str(tmp_path / "out"), "--native"])
    assert run_trial.main() == 0
    summary = json.loads((tmp_path / "out" / "native-1" / "summary.json").read_text(encoding="utf-8"))
    return {"summary": summary, "judged": judged, "calls": calls}


def test_follow_up_that_times_out_is_incomplete_not_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_follow_up_trial(tmp_path, monkeypatch, "timeout")
    summary = result["summary"]
    assert summary["trial_status"] == "incomplete"
    assert summary["score"]["outcome"] is None
    assert result["judged"] == []                       # the turn-1 answer is never judged as the follow-up
    assert (summary["turns_planned"], summary["turns_sent"], summary["turns_completed"]) == (2, 2, 1)


def test_follow_up_without_its_own_result_is_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_follow_up_trial(tmp_path, monkeypatch, "silent")   # exits 0 but reports no result
    assert result["summary"]["trial_status"] == "incomplete"
    assert result["judged"] == []


def test_completed_follow_up_is_judged_on_the_second_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _run_follow_up_trial(tmp_path, monkeypatch, "answers")
    summary = result["summary"]
    assert summary["trial_status"] == "scored"
    assert result["judged"] == ["answer to turn 2: 0.29 mm"]
    assert "--resume" in result["calls"][1] and "s1" in result["calls"][1]
    assert summary["turns_completed"] == 2 and summary["cost_usd"] == pytest.approx(0.02)
