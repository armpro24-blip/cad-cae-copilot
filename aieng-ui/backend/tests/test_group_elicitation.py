import json

import pytest

from app.mcp_approval import elicit_approval_message


@pytest.mark.parametrize("risk", [True, False, None])
def test_group_prompt_shows_complete_request_and_scope_risk(risk):
    args = {
        "project_id": "p\nApprove?",
        "featureId": 'plate"\u202e',
        "expected_revision_id": "12",
        "edits": [
            {"parameterName": "PITCH_X", "newValue": 10.25},
            {"parameterName": "PITCH_Y", "newValue": 0},
            {"parameterName": "<part>\r\n", "newValue": -2},
        ],
    }
    if risk is not None:
        args["confirmScopeRisk"] = risk
    expected = {"confirmScopeRisk": False, **args}
    message = elicit_approval_message("cad.edit_parameters", args)
    prompt, details = message.split("\n\n", 1)
    assert "one group (cad.edit_parameters)" in prompt
    assert "starting revision" in prompt
    assert "multiple parts or geometry with no assigned part" in prompt
    assert json.loads(details) == expected
    assert "\u202e" not in details and "<part>" not in details
    assert all(line.startswith("    ") for line in details.splitlines())


def test_single_edit_keeps_generic_prompt():
    assert elicit_approval_message("cad.edit_parameter", {"project_id": "p"}) == (
        "Approve gated workbench tool 'cad.edit_parameter' on project 'p'?\n\n"
        "This performs a side-effecting action (CAD/CAE mutation or solver run). "
        "Decline to cancel — the tool will not be executed."
    )
