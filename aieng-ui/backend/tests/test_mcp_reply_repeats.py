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


def test_an_edit_reply_states_the_id_change_and_the_written_files_once() -> None:
    kept = {"before_count": 2, "after_count": 2, "added_count": 0, "removed_count": 0}
    face = {"before_count": 12, "after_count": 12, "added_count": 1, "removed_count": 1,
            "sample_added": ["face_013"], "sample_removed": ["face_001"]}
    files = ["geometry/generated.step", "geometry/source.py"]
    reply = {
        "topology_changed": True,
        "topology_change": {"topology_changed": True, "stale_reference_risk": True, "message": "IDs changed.",
                            "entity_id_changes": {"solid": kept, "face": face, "edge": kept}},
        "geometry_verification": {"topology_preserved": False, "stale_reference_risk": True,
                                  "brep_validity": {"status": "unknown"}},
        "written_artifacts": files,
        "receipt": {"artifacts_written": [{"path": path, "kind": "cad_geometry", "role": ""} for path in files]},
    }
    original = copy.deepcopy(reply)
    out = without_repeats(reply)

    assert reply == original
    assert out["topology_change"] == {"stale_reference_risk": True, "message": "IDs changed.",
                                      "entity_id_changes": {"face": face}}
    assert out["geometry_verification"] == {"brep_validity": {"status": "unknown"}}
    assert out["written_artifacts"] == files and out["receipt"] == {}

    # Values that disagree, or that no other field states, stay.
    reply["topology_change"].update(topology_changed=None, stale_reference_risk=None)
    reply["geometry_verification"]["topology_preserved"] = None
    reply["written_artifacts"] = files[:1]
    out = without_repeats(reply)
    assert out["topology_change"]["topology_changed"] is None
    assert out["geometry_verification"] == reply["geometry_verification"]
    assert out["receipt"] == reply["receipt"]


def _solved(value, **changes) -> dict:
    return {
        "value": value, "metrics": {"mass": value}, "status": "feasible", "rank": 1, "error": None,
        "credibility": {"tier": "executed_solver_result", "rank": 4, "signals": {"mesh_accuracy_band": "marginal"}},
        "force_balance": {"status": "balanced", "residual_n": 0.001},
        "mesh_accuracy": {"band": "marginal", "reason": "r", "recommended_action": "a", "element_order": 2,
                          "jacobian": {"inverted_element_count": 0}},
        "stress_peak": {"value_mpa": 9.0, "location_mm": [1.0, 2.0, 3.0], "causes": ["concave_edge"],
                        "examined": True, "ambiguous_edge": True},
        **changes,
    }


def test_a_sizing_reply_keeps_what_tells_the_variants_apart() -> None:
    doubted = _solved(
        5.0, credibility={"tier": "unverified", "rank": 0, "downgrade_reason": "coarse mesh"},
        force_balance={"status": "unbalanced", "residual_n": 90.0},
        mesh_accuracy={"band": "unreliable", "element_order": 2, "jacobian": {"inverted_element_count": 3}})
    reply = {"tool": "opt.sizing_sweep", "credibility": {"tier": "executed_solver_result", "rank": 4},
             "variants": [_solved(6.0), doubted], "recommended": _solved(6.0)}
    original = copy.deepcopy(reply)
    out = without_repeats(reply)

    assert reply == original
    good, bad = out["variants"]
    assert good == {"value": 6.0, "metrics": {"mass": 6.0}, "status": "feasible", "rank": 1,
                    "force_balance": {"status": "balanced"},
                    "mesh_accuracy": {"band": "marginal", "reason": "r", "recommended_action": "a"},
                    "stress_peak": {"location_mm": [1.0, 2.0, 3.0], "causes": ["concave_edge"]}}
    assert bad["credibility"] == {"tier": "unverified", "downgrade_reason": "coarse mesh"}
    assert bad["force_balance"] == doubted["force_balance"]
    assert bad["mesh_accuracy"] == doubted["mesh_accuracy"]
    assert out["recommended"] == {"value": 6.0, "rank": 1, "metrics": {"mass": 6.0}}


def test_a_winner_that_no_variant_describes_stays_whole() -> None:
    winner = _solved(7.0)
    assert without_repeats({"tool": "opt.sizing_sweep", "variants": [_solved(6.0)],
                            "recommended": winner})["recommended"] == winner


def test_a_convergence_reply_states_a_shared_warning_once() -> None:
    unread = "The mesh records no geometry revision, so it cannot be checked."
    solves = [{"size": size, "warnings": [unread, "renamed material", *extra]}
              for size, extra in ((8, ["folded"]), (6, []), (4, []))]
    level = {"size": 4, "value": 1.0, "element_count": 9.0}
    out = without_repeats({"tool": "cae.mesh_convergence", "solves": solves, "convergence": {
        "max_displacement": {"verdict": "converged", "honesty": {"note": "n"}, "levels": [{**level, "node_count": 20.0}]}}})
    assert out["warnings_of_every_solve"] == ["renamed material"]
    assert [row["warnings"] for row in out["solves"]] == [["folded"], [], []]
    assert out["convergence"] == {"max_displacement": {"verdict": "converged", "levels": [level]}}


def test_studies_that_did_not_run_are_passed_through() -> None:
    for tool in ("opt.sizing_sweep", "opt.doe_sizing_study", "cae.mesh_convergence"):
        refusal = {"tool": tool, "status": "error", "message": "m"}
        assert without_repeats(refusal) == refusal
        empty = {"tool": tool, "variants": [], "solves": [], "recommended": None}
        assert without_repeats(empty) == empty
