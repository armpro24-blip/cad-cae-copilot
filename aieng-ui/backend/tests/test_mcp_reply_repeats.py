"""An MCP reply states each fact once and keeps every fact that appears once."""

from __future__ import annotations

import copy

from app.mcp_reply import without_repeats

_MESH = {"tool": "cae.generate_mesh", "input": {"project_id": "p"}, "reason": "No mesh yet."}
_SOLVE = {"tool": "cae.run_solver", "input": {"project_id": "p"}, "reason": "Run once ready.",
          "blocked_reason": "Not ready.", "label": "Run Solver", "available_now": False}


def test_a_readiness_reply_names_each_next_step_once() -> None:
    codes = {"blocked_reason_codes": ["missing_mesh"], "blocked_reason_code_details": [{"code": "missing_mesh"}]}
    reply = {
        "ready_to_run": False, "warnings": ["Run is not ready."], **codes,
        "preflight": {"has_mesh": False, "mesh_geometry_revision": None, **codes},
        "recommended_next_calls": [_MESH],
        "next_actions": [_SOLVE, {**_MESH, "label": "Generate Mesh"}],
        "receipt": {"operation": "cae.prepare_solver_run", "warnings": ["Run is not ready."],
                    "next_actions": [_SOLVE, _MESH]},
    }
    original = copy.deepcopy(reply)
    out = without_repeats(reply)

    assert reply == original
    assert out["recommended_next_calls"] == [_MESH]
    assert [action["tool"] for action in out["next_actions"]] == ["cae.run_solver"]
    assert out["next_actions"][0]["blocked_reason"] == "Not ready."
    assert out["preflight"] == {"has_mesh": False, "mesh_geometry_revision": None}
    assert out["blocked_reason_codes"] == ["missing_mesh"]
    assert out["receipt"] == {"operation": "cae.prepare_solver_run", "next_actions": []}


def test_what_only_the_receipt_or_preflight_says_stays() -> None:
    out = without_repeats({
        "blocked_reason_codes": ["missing_mesh"],
        "preflight": {"blocked_reason_codes": ["solver_missing"]},
        "receipt": {"warnings": ["The mesh is stale."], "stale_artifacts": ["simulation/mesh/mesh.inp"],
                    "evidence_created": [], "next_actions": [_MESH]},
    })
    assert out["preflight"] == {"blocked_reason_codes": ["solver_missing"]}
    assert out["receipt"] == {"warnings": ["The mesh is stale."], "evidence_created": [],
                              "stale_artifacts": ["simulation/mesh/mesh.inp"], "next_actions": [_MESH]}


def test_a_full_build_reply_is_complete_and_a_compact_one_drops_preview_counts() -> None:
    reply = {"response_detail": "compact", "geometry_report": "3 part(s)", "geometry_report_summary": "3 part(s)",
             "mesh_meta": {"bodies": [{"name": "plate", "triangle_count": 12}]}}
    assert without_repeats(reply) == {"response_detail": "compact", "geometry_report_summary": "3 part(s)"}
    full = {**reply, "response_detail": "full"}
    assert without_repeats(full) == full
