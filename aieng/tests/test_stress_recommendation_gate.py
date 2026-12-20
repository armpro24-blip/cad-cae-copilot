"""A mesh diagnosis gates recommendations, not the underlying safety evidence."""

import json
import zipfile
from pathlib import Path

import pytest

from aieng.cae_recommendation import (
    generate_cad_modification_recommendations as recommend,
    generate_recommendations_markdown,
)


_RESOLVED = {
    "classification": "resolved_hotspot",
    "reason": "peak stabilised",
    "withhold_reinforcement": False,
}


def _package(root: Path, study, *, zipped=False, current=0, rib_sf=1.1) -> Path:
    members = {
        "task/design_targets.yaml": {"targets": [
            {"target_id": "floor", "target_type": "minimum_safety_factor", "threshold": 1.5},
            {"target_id": "mass", "target_type": "mass_reduction_percent", "threshold": 10},
        ]},
        "simulation/cae_imports/parsed_features.json": {"features": [
            {"id": fid, "kind": "rib", "parameters": {"thickness_mm": 4}, "mass_contribution_kg": 1}
            for fid in ("rib", "safe", "at_floor", "unknown")
        ]},
        "results/stress_by_feature.json": {"features": [
            {"feature_ref": "rib", "safety_factor": rib_sf},
            {"feature_ref": "safe", "safety_factor": 4},
            {"feature_ref": "at_floor", "safety_factor": 1.5},
        ]},
        "results/computed_metrics.json": {"load_cases": [
            {"metrics": {"minimum_safety_factor": {"value": 1.0, "passed": False}}}
        ]},
        "state/revalidation_status.json": {"current_geometry_revision": current},
        "analysis/mesh_convergence_report.json": study,
    }
    files = {k: v if isinstance(v, str) else json.dumps(v) for k, v in members.items()}
    if zipped:
        path = root / "case.aieng"
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return path
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


@pytest.mark.parametrize("zipped", [True, False])
@pytest.mark.parametrize("classification", ["suspected_singularity", "inconclusive"])
def test_unresolved_veto_preserves_failure(tmp_path, zipped, classification):
    diagnosis = dict(classification=classification, reason="peak increasing", withhold_reinforcement=True)
    study = {"geometry_revision": 0, "stress_diagnosis": diagnosis}
    result = recommend(_package(tmp_path, study, zipped=zipped))
    assert not result["proposals"]
    evidence = result["evidence"]
    assert evidence["current_metrics"]["minimum_safety_factor"] == {"value": 1.0, "passed": False}
    assert evidence["min_required_safety_factor"] == 1.5
    assert evidence["mesh_convergence"]["stress_diagnosis"] == diagnosis
    summary = generate_recommendations_markdown(result)
    assert classification in summary and "peak increasing" in summary and "refine" in summary


@pytest.mark.parametrize("rib_sf", [1.1, 1.5, 2, None, True])
def test_resolved_needs_independent_local_shortfall(tmp_path, rib_sf):
    study = {"geometry_revision": 2, "stress_diagnosis": _RESOLVED}
    result = recommend(_package(tmp_path, study, current=2, rib_sf=rib_sf, zipped=True))
    edits = [(p["feature_ref"], p["action_type"]) for p in result["proposals"]]
    assert edits == ([("rib", "thicken")] if rib_sf == 1.1 else [])
    assert any("below" in w for w in result["warnings"])


@pytest.mark.parametrize("diagnosis", [
    None, [], {}, dict(_RESOLVED, reason=" "), dict(_RESOLVED, classification="unknown"),
    dict(_RESOLVED, withhold_reinforcement=0), dict(_RESOLVED, withhold_reinforcement=True),
    dict(_RESOLVED, classification="suspected_singularity"),
])
def test_invalid_or_contradictory_diagnosis(tmp_path, diagnosis):
    result = recommend(_package(tmp_path, {"geometry_revision": 0, "stress_diagnosis": diagnosis}))
    assert not result["proposals"]
    assert any("withheld" in w for w in result["warnings"])


@pytest.mark.parametrize("revision,current", [(0, 1), (None, 0), (False, 0), (0, "0")])
def test_stale_or_unknown_revision(tmp_path, revision, current):
    study = {"geometry_revision": revision, "stress_diagnosis": _RESOLVED}
    result = recommend(_package(tmp_path, study, current=current))
    assert not result["proposals"]
    assert any("geometry revision" in w for w in result["warnings"])


@pytest.mark.parametrize("zipped", [True, False])
def test_parse_failure_is_not_absence(tmp_path, zipped):
    result = recommend(_package(tmp_path, "{", zipped=zipped))
    assert not result["proposals"]
    assert any("Failed to parse" in w for w in result["warnings"])
    assert any("withheld" in w for w in result["warnings"])


def test_pre_diagnosis_report_keeps_legacy_behavior(tmp_path):
    result = recommend(_package(tmp_path, {"geometry_revision": 0, "overall_verdict": "indeterminate"}))
    assert {p["action_type"] for p in result["proposals"]} == {"thin", "thicken"}
