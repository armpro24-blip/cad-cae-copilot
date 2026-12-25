"""Tests for the headless elicitation-approval decision logic (#228)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.mcp_approval import (
    ApprovalConfirmation,
    decision_from_elicitation,
    elicit_approval_message,
    no_surface_deny,
)


def test_plan_prompt_quotes_only_the_supplied_plan() -> None:
    plan = {
        "project_id": "p\nApprove?",
        "summary": 'Resize "plate" to 72 mm',
        "steps": ["Set WIDTH", "Check <plate>"],
        "assumptions": ["Units: mm"],
        "scope": "仅修改宽度 Width only\u202e",
    }
    message = elicit_approval_message("cad.confirm_modeling_plan", {**plan, "extra": "ignore"})
    prompt, details = message.split("\n\n", 1)
    assert "cad.confirm_modeling_plan" in prompt and "does not change CAD" in prompt
    assert "仅修改宽度" in details
    assert json.loads(details) == plan
    assert "\u202e" not in details and "<plate>" not in details
    assert all(line.startswith("    ") for line in details.splitlines())


@pytest.mark.parametrize("action", ["decline", "cancel", "accept"])
def test_plan_refusal_stops_without_a_retry_hint(action: str) -> None:
    from app.mcp_server import _elicit_permission_decision

    ctx = Mock()
    ctx.request_context.session.check_client_capability.return_value = True
    data = ApprovalConfirmation(approve=False) if action == "accept" else None
    ctx.elicit = AsyncMock(return_value=SimpleNamespace(action=action, data=data))
    plan = {"project_id": "p", "summary": "Resize plate", "steps": ["Set WIDTH to 72 mm"]}
    decision = asyncio.run(_elicit_permission_decision("cad.confirm_modeling_plan", plan, ctx=ctx))
    schema = ctx.elicit.call_args.kwargs["schema"]
    assert "modeling plan" in schema.model_fields["approve"].description
    assert decision["behavior"] == "deny" and not decision.get("recoverable")
    assert "Stop" in decision["message"] and "Re-run" not in decision["message"]


def test_accept_with_approve_true_allows() -> None:
    decision = decision_from_elicitation("accept", ApprovalConfirmation(approve=True))
    assert decision["behavior"] == "allow"


def test_accept_with_approve_false_denies() -> None:
    decision = decision_from_elicitation("accept", ApprovalConfirmation(approve=False))
    assert decision["behavior"] == "deny"
    assert decision["recoverable"] is True


def test_decline_denies() -> None:
    decision = decision_from_elicitation("decline", None)
    assert decision["behavior"] == "deny"
    assert "NOT executed" in decision["message"]
    assert decision["recoverable"] is True


def test_cancel_denies() -> None:
    decision = decision_from_elicitation("cancel", None)
    assert decision["behavior"] == "deny"


def test_accept_without_data_defaults_to_allow() -> None:
    # If a client returns accept with no structured data, treat the explicit
    # accept action as approval.
    decision = decision_from_elicitation("accept", None)
    assert decision["behavior"] == "allow"


def test_no_surface_is_fail_safe_deny() -> None:
    decision = no_surface_deny("cae.run_solver")
    assert decision["behavior"] == "deny"
    assert decision["code"] == "approval_surface_unavailable"
    assert "cae.run_solver" in decision["message"]
    assert decision["recoverable"] is True


def test_message_names_tool_and_project() -> None:
    msg = elicit_approval_message("cad.execute_build123d", {"project_id": "bracket_01"})
    assert "cad.execute_build123d" in msg
    assert "bracket_01" in msg
    # no project_id is tolerated
    assert "cae.run_solver" in elicit_approval_message("cae.run_solver", {})
