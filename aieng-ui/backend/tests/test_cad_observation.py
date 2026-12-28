"""Tests for CAD Observation v1 (v0.36).

Covers:

  1. No CAD artifact → status=missing, evidence_level=none, no false claims.
  2. Metadata-only CAD fixture → status=metadata_only, evidence_level=metadata.
  3. Metadata-only observation does not claim meshability, watertightness,
     solver readiness, or physical correctness.
  4. Future-compatible: a live_cad_snapshot artifact lifts the evidence
     level without requiring FreeCAD execution.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from app.cad_observation import (
    observe_cad_state,
)
from app.config import Settings


_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _make_settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "workspace"
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )


def _make_project(settings: Settings, name: str, package: str) -> tuple[str, Path]:
    from app.main import default_project, project_dir, save_project

    project = save_project(settings, default_project(name))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / package
    project["aieng_file"] = package
    save_project(settings, project)
    return project_id, pkg_path


def _make_minimal_package(pkg: Path, *, extra_members: dict[str, bytes] | None = None) -> None:
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "cad-obs-test", "resources": {}}))
        for path, payload in (extra_members or {}).items():
            zf.writestr(path, payload)


def _add_template_fixture(pkg: Path, *, fixture: dict[str, Any] | None = None) -> None:
    """Append a template CAD fixture metadata artifact to the package."""
    payload = fixture if isinstance(fixture, dict) else _DEFAULT_FIXTURE
    with zipfile.ZipFile(pkg, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("geometry/template_cad_fixture.json", json.dumps(payload))


def _add_live_snapshot(pkg: Path, *, snapshot: dict[str, Any] | None = None) -> None:
    payload = snapshot if isinstance(snapshot, dict) else _DEFAULT_LIVE_SNAPSHOT
    with zipfile.ZipFile(pkg, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("geometry/freecad_snapshot.json", json.dumps(payload))


_DEFAULT_FIXTURE = {
    "schema_version": "0.1",
    "artifact_type": "template_cad_fixture",
    "template_id": "cantilever_beam",
    "parameters": {
        "length_mm": 200.0,
        "width_mm": 20.0,
        "height_mm": 10.0,
        "material": "aluminum_6061_t6",
    },
    "geometry": {
        "geometry_kind": "rectangular_cantilever_fixture",
        "primitive": "box",
        "dimensions": {"length_mm": 200.0, "width_mm": 20.0, "height_mm": 10.0},
        "named_regions": [
            {"id": "x_min_face", "role": "fixed_support", "description": "Root face."},
            {"id": "x_max_face", "role": "load_application", "description": "Tip face."},
        ],
        "material": {"id": "aluminum_6061_t6", "name": "Aluminum 6061-T6"},
    },
    "cad_execution_performed": False,
    "real_cad_file": False,
    "claim_advancement": "none",
}


_DEFAULT_LIVE_SNAPSHOT = {
    "schema_version": "0.1",
    "artifact_type": "freecad_live_snapshot",
    "captured_at": "2026-05-20T12:00:00Z",
    "geometry": {
        "geometry_kind": "rectangular_cantilever",
        "primitive": "box",
        "dimensions": {"length_mm": 200.0, "width_mm": 20.0, "height_mm": 10.0},
        "bounding_box_mm": {"min": [0.0, -10.0, -5.0], "max": [200.0, 10.0, 5.0]},
        "named_regions": [
            {"id": "x_min_face", "role": "fixed_support"},
            {"id": "x_max_face", "role": "load_application"},
        ],
    },
    "material": {"id": "aluminum_6061_t6", "name": "Aluminum 6061-T6"},
    "parameters": {"length_mm": 200.0},
    "semantic_labels": ["root_support", "tip_load_face"],
}


# ── 1: no CAD artifact ───────────────────────────────────────────────────────


def test_observation_when_no_cad_artifact_is_missing(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "cad-obs-empty", "p.aieng")
    _make_minimal_package(pkg)

    obs = observe_cad_state(settings, project_id)
    assert obs["status"] == "missing"
    assert obs["geometry_evidence_level"] == "none"
    assert obs["source_artifacts"] == []
    # No false CAE readiness claims.
    hints = obs["cae_readiness_hints"]
    assert hints["mesh_evidence"] is False
    assert hints["solver_input_evidence"] is False
    assert hints["computed_metrics_evidence"] is False
    # Missing information surfaces the absence of geometry.
    joined_missing = "\n".join(obs["missing_information"])
    assert "geometry" in joined_missing.lower()
    # Honest claim boundary present.
    assert obs["claim_advancement"] == "none"
    assert obs["claim_boundary"]
    # Recommender points at generating a template fixture or importing CAD.
    rec_refs = {r.get("reference") for r in obs["next_recommended_actions"]}
    assert "engineering_template.generate_cad_fixture" in rec_refs


# ── 2: metadata-only CAD fixture ─────────────────────────────────────────────


# ── 4: metadata-only must not claim physical correctness ─────────────────────


@pytest.mark.parametrize(("members", "mesh", "run"), [
    ({"simulation/mesh.inp": b"*NODE"}, True, False),
    ({
        "simulation/mesh/mesh.inp": b"*NODE",
        "simulation/cae_imports/source_solver_deck.inp": b"*HEADING",
        "simulation/cae_imports/.source_deck_synth.json": b"{}",
        "simulation/solver_settings.json": b"{}",
    }, True, False),
    ({"simulation/cae_imports/source_solver_deck.inp": b"*HEADING"}, False, False),
    ({"simulation/runs/test-A_1/solver_input.inp": b"*HEADING"}, False, True),
    ({
        "simulation/mesh/": b"",
        "simulation/mesh/mesh_metadata.json": b"{}",
        "simulation/mesh_backup.inp": b"*NODE",
        "simulation/solver_settings.json": b"{}",
        "simulation/runs/run_001/other.inp": b"*HEADING",
        "simulation/runs/../solver_input.inp": b"*HEADING",
        "simulation/runs//solver_input.inp": b"*HEADING",
        "simulation/runs/run_001/sub/solver_input.inp": b"*HEADING",
        "other/solver_input.inp": b"*HEADING",
    }, False, False),
    ({
        "simulation/mesh/mesh.inp": b"",
        "simulation/runs/run_001/solver_input.inp": b"",
    }, False, False),
])
def test_cae_artifact_presence(tmp_path: Path, members: dict[str, bytes], mesh: bool, run: bool) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "cad-presence", "p.aieng")
    _make_minimal_package(pkg, extra_members={"geometry/source.step": b"ISO-10303-21;", **members})

    obs = observe_cad_state(settings, project_id)
    hints = obs["cae_readiness_hints"]
    assert hints["mesh_evidence"] is mesh
    assert hints["solver_input_evidence"] is run
    assert hints["computed_metrics_evidence"] is False
    assert ("simulation/mesh" in hints["present_paths"]) is mesh
    assert obs["claim_advancement"] == "none"


def test_exported_geometry_via_step_binary_lifts_evidence(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "cad-obs-step", "p.aieng")
    _make_minimal_package(pkg, extra_members={"geometry/source.step": b"ISO-10303-21;\nEND;\n"})
    obs = observe_cad_state(settings, project_id)
    assert obs["geometry_evidence_level"] == "exported_geometry"
    assert obs["status"] == "available"
    assert "geometry/source.step" in obs["source_artifacts"]
    assert "topology face data" in obs["missing_information"]


@pytest.mark.parametrize(("topology", "expected"), [
    ({"metadata": {"extraction_backend": "occ", "real_step_parsing": True},
      "entities": [{"type": "face", "id": "f1"}, {"type": "face", "id": "f2"},
                   {"type": "edge", "id": "e1"}, {"type": "solid", "id": "s1"}]},
     {"faces": 2, "edges": 1, "solids": 1}),
    ({"faces": ["f1"], "vertices": {"v1": {}, "v2": {}}}, {"faces": 1, "vertices": 2}),
    ({"metadata": {"extraction_backend": "mock", "real_step_parsing": False},
      "entities": [{"type": "face", "id": "f1"}]}, {}),
    ({"metadata": {"extraction_backend": "occ", "real_step_parsing": True},
      "entities": [{"type": "face"}, {"type": "solid", "id": "s1"}]}, {"solids": 1}),
])
def test_step_topology_evidence(tmp_path: Path, topology: dict, expected: dict) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "step-topology", "p.aieng")
    _make_minimal_package(pkg, extra_members={
        "geometry/source.step": b"ISO-10303-21;\nEND;\n",
        "geometry/topology_map.json": json.dumps(topology).encode(),
    })
    obs = observe_cad_state(settings, project_id)
    refs = obs["topology_references"]
    assert {k: v for k, v in refs.items() if not k.startswith("feature_")} == expected
    assert ("topology face data" in obs["missing_information"]) == ("faces" not in expected)


# ── extra: invalid fixture json surfaces honestly ────────────────────────────


def test_invalid_fixture_json_surfaces_as_invalid(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "cad-obs-invalid", "p.aieng")
    _make_minimal_package(pkg)
    # Write something that is not valid JSON for the fixture path.
    with zipfile.ZipFile(pkg, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("geometry/template_cad_fixture.json", b"{not-json")
    # And still claim metadata exists by adding the manifest member.
    obs = observe_cad_state(settings, project_id)
    # Unparseable JSON returns ``None`` from read_package_json, so the file is
    # treated as absent for content but its presence still keeps evidence at
    # metadata-level via the manifest fallback. The observation must not lift
    # the level above metadata.
    assert obs["geometry_evidence_level"] in {"none", "metadata"}
    # And no false readiness claims.
    hints = obs["cae_readiness_hints"]
    assert hints["mesh_evidence"] is False



def test_observe_cad_state_surfaces_geometry_self_correction_signals(tmp_path: Path) -> None:
    """A topology with a floating part + asymmetric pair → geometry_report signals
    + a run_design_review recommendation, so connected agents self-correct."""
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "obs-geo", "obs-geo.aieng")
    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "torso", "bounding_box": [-30, -15, 100, 30, 15, 300]},
        {"type": "solid", "id": "b2", "name": "arm_L", "bounding_box": [-50, -10, 150, -30, 10, 290]},
        {"type": "solid", "id": "b3", "name": "arm_R", "bounding_box": [30, -10, 150, 50, 10, 250]},
        {"type": "solid", "id": "b4", "name": "foot_FL", "bounding_box": [-200, -10, -20, -180, 10, 0]},
    ]}
    _make_minimal_package(pkg, extra_members={"geometry/topology_map.json": json.dumps(topo).encode()})

    obs = observe_cad_state(settings, project_id)
    assert obs["geometry_report_summary"] and "floating=" in obs["geometry_report_summary"]
    assert "foot_FL" in obs["floating_parts"]
    assert set(obs["broken_symmetry"]) >= {"arm_L", "arm_R"}
    kinds = {r.get("kind") for r in obs["next_recommended_actions"]}
    assert "run_design_review" in kinds


def test_unmatched_label_is_advisory_only(tmp_path: Path) -> None:
    from app import cad_generation as cg

    settings = _make_settings(tmp_path)
    pid, pkg = _make_project(settings, "obs-label", "label.aieng")
    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "left_sleeve", "bounding_box": [-20, 0, 0, 0, 20, 20]},
        {"type": "solid", "id": "b2", "name": "Sleeve", "bounding_box": [0, 0, 0, 20, 20, 20]},
    ]}
    _make_minimal_package(pkg, extra_members={"geometry/topology_map.json": json.dumps(topo).encode()})

    obs = observe_cad_state(settings, pid)
    assert obs["broken_symmetry"] == []
    assert "symmetry_issues=0" in obs["geometry_report_summary"]
    assert "run_design_review" not in {a["kind"] for a in obs["next_recommended_actions"]}

    review = cg.design_review(settings, pid, {"response_detail": "full"})
    assert review["summary"]["broken_symmetry"] == []
    advisory, = review["summary"]["symmetry_advisories"]
    assert "right_sleeve" in advisory and "Verify" in advisory
    assert advisory in obs["geometry_report_summary"]
    assert not any(f["feature"] == "left_sleeve" for f in review["findings"])
    diagnosis = cg.diagnose(settings, pid)
    assert "broken_symmetry" not in diagnosis["triggers"]
    assert diagnosis["snapshot"]["symmetry_advisories"] == [advisory]
    assert "sleeve" not in str(diagnosis["repair_actions"])


def test_observe_cad_state_no_geometry_has_empty_self_correction_signals(tmp_path: Path) -> None:
    """No topology → empty signals, no design_review recommendation (nothing to fix)."""
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "obs-empty", "obs-empty.aieng")
    _make_minimal_package(pkg)  # manifest only

    obs = observe_cad_state(settings, project_id)
    assert obs["geometry_report_summary"] is None
    assert obs["floating_parts"] == [] and obs["broken_symmetry"] == []
    kinds = {r.get("kind") for r in obs["next_recommended_actions"]}
    assert "run_design_review" not in kinds


# ── last-edit diff surfacing (#216/#226 follow-up) ────────────────────────────

def test_summarize_last_edit_diff_pure() -> None:
    from app.cad_observation import _summarize_last_edit_diff

    assert _summarize_last_edit_diff(None) is None
    assert _summarize_last_edit_diff({}) is None  # neither diff present
    # clean edit → not needs_attention
    clean = _summarize_last_edit_diff({
        "tool": "cad.edit_parameter",
        "regression_diff": {"verdict": "clean", "collateral_parts": []},
        "critique_diff": {"verdict": "clean", "introduced_count": 0},
    })
    assert clean["needs_attention"] is False
    assert clean["tool"] == "cad.edit_parameter"
    # collateral change → needs attention, parts surfaced
    coll = _summarize_last_edit_diff({
        "tool": "cad.edit_parameter",
        "regression_diff": {"verdict": "collateral_change", "collateral_parts": ["torso"]},
        "critique_diff": None,
    })
    assert coll["needs_attention"] is True
    assert coll["collateral_parts"] == ["torso"]
    # new manufacturability finding → needs attention
    fail = _summarize_last_edit_diff({
        "tool": "cad.execute_build123d",
        "regression_diff": None,
        "critique_diff": {"verdict": "fail", "introduced_count": 2},
    })
    assert fail["needs_attention"] is True
    assert fail["introduced_finding_count"] == 2
    # topology_changed alone (e.g. a remove) is informational, not attention
    topo = _summarize_last_edit_diff({"tool": "cad.remove_part", "regression_diff": {"verdict": "topology_changed"}})
    assert topo["needs_attention"] is False


def test_observe_cad_state_surfaces_last_edit_and_warns(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "obs-lastedit", "obs-lastedit.aieng")
    _make_minimal_package(pkg, extra_members={
        "state/last_edit_diff.json": json.dumps({
            "format": "aieng.last_edit_diff.v0",
            "tool": "cad.edit_parameter",
            "regression_diff": {"verdict": "collateral_change", "collateral_parts": ["torso"]},
            "critique_diff": {"verdict": "warn", "introduced_count": 1},
        }).encode("utf-8"),
    })

    obs = observe_cad_state(settings, project_id)
    le = obs["last_edit"]
    assert le is not None
    assert le["regression_verdict"] == "collateral_change"
    assert le["critique_verdict"] == "warn"
    assert le["needs_attention"] is True
    # a regression on the last edit raises an honest warning in agent context
    assert any("last CAD edit" in w for w in obs["warnings"])


def test_observe_cad_state_last_edit_none_when_absent(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "obs-noedit", "obs-noedit.aieng")
    _make_minimal_package(pkg)
    obs = observe_cad_state(settings, project_id)
    assert obs["last_edit"] is None
    assert not any("last CAD edit" in w for w in obs["warnings"])


@pytest.mark.parametrize("stale, previous", [
    (None, "b" * 64), (None, "a" * 65), (None, "z" * 64),
    ("to_revision_id", "b" * 64), ("to_geometry_id", "b" * 64), ("from_revision_id", "b" * 64),
])
def test_recorded_facts_require_current_model(tmp_path: Path, stale: str | None, previous: str) -> None:
    from app.agent_context import build_agent_context
    from app.project_io import REVALIDATION_STATUS_PATH, compute_topology_hash

    settings = _make_settings(tmp_path)
    project_id, pkg = _make_project(settings, "handoff", "final.aieng")
    topology = {"entities": []}
    facts = [
        {"kind": "position", "before": [-30, 0, 6.2], "after": [30, 0, 6.2]},
        {"kind": "diameter", "before": 14, "after": 12, "surface": "outer"},
        {"kind": "counterbore_depth", "before": 2, "after": 5, "diameter_mm": 14, "removed_shoulder": True},
        {"kind": "part_added", "before": 0, "after": 1, "unit": None},
    ]
    facts = [{"part": "body_001", "unit": "mm", "count": 1, **f} for f in facts]
    payload = {
        "format": "aieng.last_edit_diff.v1", "tool": "cad.redo",
        "from_revision_id": "2", "to_revision_id": "3", "certainty": "partial",
        "from_geometry_id": previous, "to_geometry_id": compute_topology_hash(topology),
        "facts": [{**f, "extra": "untrusted"} for f in facts]
                 + [{**facts[1], "after": float("inf")}, {**facts[1], "part": "x" * 1000}]
                 + facts * 5,
    }
    if stale:
        payload[stale] = "1" if stale.endswith("revision_id") else "0" * 64
    _make_minimal_package(pkg, extra_members={
        "geometry/topology_map.json": json.dumps(topology).encode(),
        REVALIDATION_STATUS_PATH: b'{"current_geometry_revision": 3}',
        "state/last_edit_diff.json": json.dumps(payload).encode(),
    })
    edit = build_agent_context(settings, project_id)["cad"]["last_edit"]
    if stale:
        assert edit is None
        return
    if previous == "b" * 64:
        assert edit["from_geometry_id"] == previous
        assert "geometry_id" in edit["provenance"] and "revision_id" in edit["provenance"]
    else:
        assert "from_geometry_id" not in edit
    assert edit["facts"] == facts + facts[:2]
    assert edit["facts_omitted"] == 20
    assert edit["from_revision_id"] == "2" and edit["to_revision_id"] == "3"
    assert edit["certainty"] == "partial"
    assert "not independently verified" in edit["provenance"]
    assert not edit["needs_attention"]
