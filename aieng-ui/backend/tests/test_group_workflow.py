"""Approval and post-write behavior of grouped CAD edits."""

import pytest

from app import cad_generation, runtime

TOOL = "cad.edit_parameters"
INVALID = {"project_id": "p1", "proposal_id": "single"}


@pytest.fixture
def writes(monkeypatch, tmp_path):
    monkeypatch.setenv("AIENG_PLATFORM_DATA", str(tmp_path))
    from app import main  # noqa: F401 - register the real CAD tools

    calls = []
    monkeypatch.setattr(runtime, "_STORE", {})
    monkeypatch.setattr(runtime, "_STATE_DIR", None)
    monkeypatch.setattr(runtime, "_AFTER_WRITE", calls.append)
    return calls


def workflow(**flags):
    run = runtime.RunRecord("group", "edit", "2026-01-01", "pending")
    return runtime.execute_run_with_plan(run, [
        {"name": TOOL, "input": INVALID, **flags},
        {"kind": "artifact", "name": "next"},
    ])


def test_step_cannot_waive_group_approval(writes):
    run = workflow(requires_approval=False)
    assert run.status == "awaiting_approval"
    assert runtime.reject_run(run.run_id).status == "rejected"
    assert not any(e.type == "tool_started" for e in run.events)
    assert writes == []


def test_invalid_group_stops_approved_workflow(writes):
    run = workflow()
    assert run.status == "awaiting_approval"
    resumed = runtime.resume_run(run.run_id)
    assert resumed.status == "failed"
    assert [tc.name for tc in resumed.tool_calls] == [TOOL]
    assert resumed.tool_results[0].status == "error"
    assert resumed.tool_results[0].output["code"] == "invalid_request"
    assert [e.type for e in resumed.events[-2:]] == ["tool_failed", "run_failed"]
    assert writes == []


def test_direct_group_only_follows_success(writes, monkeypatch):
    assert runtime.invoke_tool(TOOL, INVALID)["code"] == "invalid_request"
    assert writes == []
    monkeypatch.setattr(cad_generation, "edit_build123d_parameters", lambda *a, **kw: {"status": "ok"})
    assert runtime.invoke_tool(TOOL, {"project_id": "p1"})["status"] == "ok"
    assert writes == ["p1"]
