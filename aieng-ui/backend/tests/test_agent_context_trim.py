"""The agent context is shortened without losing a fact the agent has to act on."""

from __future__ import annotations

import copy

from app.agent_context_trim import trim_cae_block


def _run(run_id: str, *warnings: str, **extra) -> dict:
    return {"run_id": run_id, "state": "completed", "warnings": list(warnings), "errors": [],
            "log_file": f"simulation/runs/{run_id}/solver_log.txt", **extra}


def _block() -> dict:
    load = {"id": "load_001", "type": "force", "value_n": 500.0}
    stress = {"value": 2.6, "unit": "MPa", "basis": "nodal"}
    runs = [_run("run_001", "old card", "tiny step"), _run("run_002", "tiny step")]
    return {
        "loads": [load],
        "mapping": {"stale": True, "mappings": [
            {"cae_entity": "LOAD_001", "face_ids": ["face_030"], "face_signatures": {"face_030": {}}}]},
        "artifact_detection": {"mode": "cae_validation", "has_mesh": True, "artifacts": {"a.json": True}},
        "preprocessing_summary": {"status": {"ready_for_solver": True}, "artifacts": {
            "loads": [dict(load)],
            "mesh_metadata": {
                "mesh_sha256": "0" * 64, "element_count": 7893, "accuracy": {"band": "marginal"},
                "quality": {"verdict": "warning", "poor_element_ids": [1, 2], "findings": [
                    {"code": "poor_tetrahedra", "message": "Slivers.", "element_ids": [1, 2]}]},
            }}},
        "simulation_run_summary": {
            "status": {"latest_run_id": "run_002", "run_count": 2, "warnings": [
                "simulation/runs.json is malformed; skipped.",
                *(f"{run['run_id']}: {text}" for run in runs for text in run["warnings"])]},
            "runs": runs},
        "result_summary": {
            "artifacts": {"field_files": ["x"]},
            "computed_values": {
                "force_balance": {"status": "balanced", "residual_n": 0.1, "supports_n": {"BC_001": [0, 0, 500]}},
                "max_von_mises_stress": stress,
                "by_load_case": [{"id": "case_1", "metrics": {"max_von_mises_stress": dict(stress)}}]}},
    }


def test_repeats_and_raw_records_go_and_the_facts_stay() -> None:
    block = _block()
    original = copy.deepcopy(block)
    out = trim_cae_block(block)

    assert block == original
    assert out["loads"] == original["loads"]
    assert out["mapping"] == {
        "stale": True, "mappings": [{"cae_entity": "LOAD_001", "face_ids": ["face_030"]}]}
    assert out["artifact_detection"] == {"mode": "cae_validation", "has_mesh": True}
    assert out["preprocessing_summary"] == {"status": {"ready_for_solver": True}, "artifacts": {"mesh_metadata": {
        "element_count": 7893, "accuracy": {"band": "marginal"},
        "quality": {"verdict": "warning", "findings": [{"code": "poor_tetrahedra", "message": "Slivers."}]}}}}
    values = out["result_summary"]["computed_values"]
    assert values["max_von_mises_stress"]["value"] == 2.6
    assert values["force_balance"] == {"status": "balanced", "residual_n": 0.1}
    assert values["by_load_case"][0]["metrics"] == "same as computed_values"


def test_a_ready_setup_lists_no_missing_items_and_an_unready_one_does() -> None:
    block = _block()
    block["mapping"] = {"mappings": block["mapping"]["mappings"]}
    raw = {"stale": True, "mappings": copy.deepcopy(block["mapping"]["mappings"])}
    summary = block["preprocessing_summary"]
    summary["artifacts"]["cae_mapping"] = raw
    summary["status"] = {"ready_for_solver": True, "has_loads": True, "missing_items": ["load_cases"], "warnings": ["w"]}
    out = trim_cae_block(block)["preprocessing_summary"]
    assert out["status"] == {"ready_for_solver": True, "warnings": ["w"]}
    assert "cae_mapping" not in out["artifacts"]

    raw["mappings"][0]["face_ids"] = ["face_031"]
    summary["status"] = {"ready_for_solver": False, "has_loads": False, "missing_items": ["loads"]}
    out = trim_cae_block(block)["preprocessing_summary"]
    assert out["status"] == summary["status"]
    assert out["artifacts"]["cae_mapping"] == raw


def test_every_different_solver_warning_is_shown_once_with_the_latest_run_first() -> None:
    summary = trim_cae_block(_block())["simulation_run_summary"]
    assert [(run["run_id"], run["warnings"]) for run in summary["runs"]] == [
        ("run_002", ["tiny step"]), ("run_001", ["old card"])]
    assert summary["runs"][1]["repeated_warning_count"] == 1
    assert summary["status"]["warnings"] == ["simulation/runs.json is malformed; skipped."]


def test_older_runs_are_counted_and_their_own_warnings_stay() -> None:
    block = _block()
    runs = [_run(f"run_{i:03d}", *(["only here"] if i == 1 else [])) for i in range(1, 9)]
    block["simulation_run_summary"] = {
        "status": {"latest_run_id": "run_008", "run_count": 8, "warnings": ["run_001: only here"]}, "runs": runs}
    summary = trim_cae_block(block)["simulation_run_summary"]
    assert [run["run_id"] for run in summary["runs"]] == ["run_008", "run_007", "run_006", "run_005", "run_004"]
    assert summary["older_runs_not_shown"] == 3
    assert summary["status"]["warnings"] == ["run_001: only here"]


def test_a_difference_is_never_treated_as_a_repeat() -> None:
    block = _block()
    block["preprocessing_summary"]["artifacts"]["loads"][0]["value_n"] = 900.0
    values = block["result_summary"]["computed_values"]
    values["by_load_case"][0]["metrics"]["max_von_mises_stress"]["value"] = 9.9
    values["force_balance"]["status"] = "unbalanced"
    out = trim_cae_block(block)
    assert out["preprocessing_summary"]["artifacts"]["loads"][0]["value_n"] == 900.0
    assert out["result_summary"]["computed_values"] == values
