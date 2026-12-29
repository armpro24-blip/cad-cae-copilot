"""Shorten the agent context to what an agent needs before its next decision.

Drops repeats and raw records. ``aieng.inspect_package`` still returns them.
Unknown keys are kept, so a field added upstream still reaches the agent.
"""

from __future__ import annotations

from typing import Any

SHORTENED_NOTE = (
    "Shortened for reading at session start. aieng.inspect_package returns the full mapping, "
    "mesh record, run files and every face."
)

_RECENT_RUNS = 5
_RUN_RECORD_KEYS = {
    "input_files", "output_files", "log_file", "started_at", "finished_at", "software", "software_version",
}
_MAPPING_RECORD_KEYS = {"format", "format_version", "source_files", "notes", "stale_at", "topology_hash_at_stale"}
_MAPPING_ENTRY_RECORD_KEYS = {"face_signatures", "cae_type", "mapping_method"}
_MESH_RECORD_KEYS = {
    "schema_version", "generator", "step_sha256", "mesh_sha256", "min_size_mm", "algorithm_3d",
}
_BALANCE_RECORD_KEYS = {
    "applied_moment_n_mm", "moment_origin_mm", "moment_residual_n_mm", "moment_tolerance_n_mm",
    "reaction_moment_n_mm", "supports_n",
}
_FINDING_RECORD_KEYS = {"element_ids", "thresholds", "worst_element_id"}


def trim_cae_block(cae: dict[str, Any]) -> dict[str, Any]:
    """Return a shorter copy of the context's ``cae`` block."""
    out = dict(cae)
    if isinstance(cae.get("artifact_detection"), dict):
        out["artifact_detection"] = _without(cae["artifact_detection"], {"artifacts"})
    if isinstance(cae.get("preprocessing_summary"), dict):
        out["preprocessing_summary"] = _trim_preprocessing(cae["preprocessing_summary"], cae)
    if isinstance(cae.get("simulation_run_summary"), dict):
        out["simulation_run_summary"] = _trim_runs(cae["simulation_run_summary"])
    if isinstance(cae.get("result_summary"), dict):
        out["result_summary"] = _trim_result(cae["result_summary"])
        status, shown = out["result_summary"].get("status"), out.get("artifact_detection")
        if isinstance(status, dict) and isinstance(shown, dict):
            out["result_summary"]["status"] = {k: v for k, v in status.items() if k not in shown or shown[k] != v}
    if isinstance(cae.get("mapping"), dict):
        out["mapping"] = _trim_mapping(cae["mapping"])
    return out


def _without(record: dict[str, Any], keys: set[str]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key not in keys}


def _trim_mapping(mapping: dict[str, Any]) -> dict[str, Any]:
    out = _without(mapping, _MAPPING_RECORD_KEYS)
    if isinstance(mapping.get("mappings"), list):
        out["mappings"] = [
            _without(entry, _MAPPING_ENTRY_RECORD_KEYS) if isinstance(entry, dict) else entry
            for entry in mapping["mappings"]
        ]
    return out


def _trim_preprocessing(summary: dict[str, Any], cae: dict[str, Any]) -> dict[str, Any]:
    status = summary.get("status")
    if isinstance(status, dict) and status.get("ready_for_solver") is True:
        # Nothing the solver needs is missing, so the list only names optional files.
        summary = {**summary, "status": {
            k: v for k, v in status.items() if k != "missing_items" and not k.startswith("has_")}}
    artifacts = summary.get("artifacts")
    if not isinstance(artifacts, dict):
        return summary
    shown_above = {key: cae.get(key) for key in ("materials", "loads", "boundary_conditions")}
    kept = {
        key: value for key, value in artifacts.items()
        if value and not (key in shown_above and value == shown_above[key])
    }
    # Compare the bindings alone: the block above may have cleared an outdated stale flag.
    raw, shown = kept.get("cae_mapping"), cae.get("mapping")
    if isinstance(raw, dict) and isinstance(shown, dict) and raw.get("mappings") == shown.get("mappings"):
        del kept["cae_mapping"]
    if isinstance(kept.get("mesh_metadata"), dict):
        kept["mesh_metadata"] = _trim_mesh(kept["mesh_metadata"])
    return {**summary, "artifacts": kept}


def _trim_mesh(mesh: dict[str, Any]) -> dict[str, Any]:
    out = _without(mesh, _MESH_RECORD_KEYS)
    quality = mesh.get("quality")
    if isinstance(quality, dict):
        out["quality"] = {
            "verdict": quality.get("verdict"),
            "findings": [
                _without(item, _FINDING_RECORD_KEYS) if isinstance(item, dict) else item
                for item in quality.get("findings") or []
            ],
        }
    return out


def _trim_runs(summary: dict[str, Any]) -> dict[str, Any]:
    """Keep the latest runs, and each solver warning once."""
    runs = summary.get("runs")
    status = summary.get("status")
    if not isinstance(runs, list) or not isinstance(status, dict):
        return summary
    latest_id = status.get("latest_run_id")
    recent = [run for run in runs if run.get("run_id") != latest_id][-(_RECENT_RUNS - 1):]
    shown = [run for run in runs if run.get("run_id") == latest_id] + recent[::-1]

    seen: set[str] = set()
    trimmed = []
    for run in shown:
        warnings = [str(item) for item in run.get("warnings") or []]
        new = [item for item in dict.fromkeys(warnings) if item not in seen]
        seen.update(new)
        entry = {**_without(run, _RUN_RECORD_KEYS), "warnings": new}
        if len(new) < len(warnings):
            entry["repeated_warning_count"] = len(warnings) - len(new)
        trimmed.append(entry)
    run_ids = {str(run.get("run_id")) for run in runs}
    other = []
    for item in status.get("warnings") or []:
        run_id, _, text = str(item).partition(": ")
        if run_id not in run_ids:
            other.append(item)
        elif text not in seen:
            seen.add(text)
            other.append(item)
    out = {**summary, "status": {**status, "warnings": other}, "runs": trimmed}
    if len(shown) < len(runs):
        out["older_runs_not_shown"] = len(runs) - len(shown)
    return out


def _trim_result(summary: dict[str, Any]) -> dict[str, Any]:
    out = _without(summary, {"artifacts"})
    values = summary.get("computed_values")
    if not isinstance(values, dict):
        return out
    values = dict(values)
    out["computed_values"] = values
    balance = values.get("force_balance")
    # Anything but a balanced run keeps every reading: the agent has to diagnose it.
    if isinstance(balance, dict) and balance.get("status") == "balanced":
        values["force_balance"] = _without(balance, _BALANCE_RECORD_KEYS)
    cases = values.get("by_load_case")
    if isinstance(cases, list) and len(cases) == 1 and isinstance(cases[0], dict):
        metrics = cases[0].get("metrics")
        if isinstance(metrics, dict) and all(values.get(name) == value for name, value in metrics.items()):
            values["by_load_case"] = [{**cases[0], "metrics": "same as computed_values"}]
    return out
