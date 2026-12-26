"""CAD recommendations, critique and cae.apply_setup_patch."""

import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import (
    Settings,
    app,
    create_app,
    default_project,
    project_dir,
    save_project,
)

from _api_support import _WORKSPACE_ROOT, _make_patch_settings, _make_setup_package


# ---------------------------------------------------------------------------
# Phase 39 — CAD recommendations + verification endpoint (MVP)
# ---------------------------------------------------------------------------


def _build_phase39_fixture_package(pkg_path: Path) -> None:
    """Build a minimal .aieng package with the four inputs Phase 36/37 need."""
    import zipfile
    import yaml

    design_targets = {
        "format_version": "0.1.1",
        "target_set_id": "phase39_mvp_v1",
        "targets": [
            {
                "target_id": "mass_reduce_10pct",
                "target_type": "mass_reduction_target",
                "comparator": "reduce_by_at_least",
                "threshold": 10.0,
                "priority": "high",
            },
            {
                "target_id": "safety_factor_min",
                "target_type": "minimum_safety_factor",
                "comparator": ">=",
                "threshold": 1.5,
                "priority": "critical",
            },
        ],
        "claim_policy": {
            "targets_are_acceptance_criteria": True,
            "compliance_requires_evidence": True,
            "physical_correctness_not_claimed": True,
        },
    }
    features = {
        "features": [
            {
                "id": "back_wall",
                "kind": "wall",
                "parameters": {"thickness_mm": 20.0, "width_mm": 120.0},
                "mass_contribution_kg": 1.51,
            },
            {
                "id": "central_rib",
                "kind": "rib",
                "parameters": {"thickness_mm": 8.0, "length_mm": 100.0},
                "mass_contribution_kg": 0.38,
            },
        ],
    }
    stress = {
        "schema_version": "0.1",
        "load_case_id": "load_case_001",
        "yield_strength_mpa": 350.0,
        "minimum_required_safety_factor": 1.5,
        "max_allowable_stress_mpa": 233.0,
        "features": [
            {"feature_ref": "back_wall", "max_von_mises_stress_mpa": 22.0, "safety_factor": 15.91},
            {"feature_ref": "central_rib", "max_von_mises_stress_mpa": 195.0, "safety_factor": 1.79},
        ],
    }
    metrics = {
        "schema_version": "0.1",
        "metrics_source": {"tool": "external_postprocessor", "software": "CalculiX"},
        "load_cases": [
            {
                "id": "load_case_001",
                "metrics": {
                    "max_von_mises_stress": {"value": 195.0, "unit": "MPa"},
                    "minimum_safety_factor": {"value": 1.79},
                    "total_mass": {"value": 2.30, "unit": "kg"},
                },
            }
        ],
    }
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "phase39_mvp", "resources": {}}))
        zf.writestr("task/design_targets.yaml", yaml.safe_dump(design_targets, sort_keys=False))
        zf.writestr("simulation/cae_imports/parsed_features.json", json.dumps(features))
        zf.writestr("results/stress_by_feature.json", json.dumps(stress))
        zf.writestr("results/computed_metrics.json", json.dumps(metrics))


def test_get_cad_recommendations_endpoint_returns_proposals_and_verdicts(tmp_path: Path) -> None:
    """GET /api/projects/{id}/cad-recommendations returns Phase 36 + Phase 37 combined."""
    from app.main import Settings, create_app, default_project, project_dir, save_project

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("rec-test"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "rec-test.aieng"
    _build_phase39_fixture_package(pkg_path)
    project["aieng_file"] = "rec-test.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cad-recommendations")
    assert resp.status_code == 200
    data = resp.json()
    assert data["package_path"]
    assert data["strictness"] == "default"
    assert data["recommendations"]["schema_version"] == "0.1"
    assert data["recommendations"]["proposals"], "expected at least one proposal"
    # Top proposal must be back_wall thin (the safe candidate) and pass verification.
    top = data["recommendations"]["proposals"][0]
    assert top["feature_ref"] == "back_wall"
    assert top["action_type"] == "thin"
    verdicts = {v["proposal_id"]: v["verdict"] for v in data["verification"]["verdicts"]}
    assert verdicts.get(top["proposal_id"]) == "pass"
    # Honesty boundary block must be present.
    assert data["claim_policy"]["proposals_are_hypotheses"] is True
    assert data["claim_policy"]["claims_advanced"] is False


def test_get_cad_recommendations_endpoint_honours_strictness_param(tmp_path: Path) -> None:
    """`?strictness=lenient` is forwarded to the verifier."""
    from app.main import Settings, create_app, default_project, project_dir, save_project

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)
    project = save_project(settings, default_project("rec-lenient"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "rec-lenient.aieng"
    _build_phase39_fixture_package(pkg_path)
    project["aieng_file"] = "rec-lenient.aieng"
    save_project(settings, project)

    resp = client.get(
        f"/api/projects/{project_id}/cad-recommendations", params={"strictness": "lenient"}
    )
    assert resp.status_code == 200
    assert resp.json()["strictness"] == "lenient"


def test_get_cad_recommendations_endpoint_missing_package_returns_404(tmp_path: Path) -> None:
    """GET /api/projects/{id}/cad-recommendations returns 404 when package missing."""
    from app.main import Settings, create_app, default_project, save_project

    workspace = tmp_path / "workspace"
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)
    project = save_project(settings, default_project("no-pkg-rec"))
    resp = client.get(f"/api/projects/{project['id']}/cad-recommendations")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Phase 18 — cae.apply_setup_patch runtime tool
# ---------------------------------------------------------------------------

def test_project_critique_endpoint_includes_advisory_fastener_plan(monkeypatch, tmp_path: Path) -> None:
    """The UI critique endpoint can surface manufacturing advice without mutation."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("critique-fasteners"))

    from app import cad_generation as _cg

    def fake_critique(settings_arg, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert settings_arg is settings
        assert project_id == project["id"]
        return {
            "status": "ok",
            "findings": [],
            "summary": {"by_severity": {"high": 0, "medium": 0, "low": 0}},
            "credibility": {"tier": "critique_finding", "rank": 1},
        }

    def fake_design_review(settings_arg, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert settings_arg is settings
        assert project_id == project["id"]
        return {
            "status": "ok",
            "findings": [],
            "standard_fastener_plan": {
                "status": "ok",
                "advisory_only": True,
                "mutates_geometry": False,
                "matched_count": 2,
                "plan_count": 2,
            },
            "summary": {
                "by_severity": {"high": 0, "medium": 0, "low": 0},
                "standard_fastener_matches": 2,
                "standard_fastener_plan_count": 2,
            },
            "recommendation": "review standard_fastener_plan before insertion",
        }

    monkeypatch.setattr(_cg, "critique", fake_critique)
    monkeypatch.setattr(_cg, "design_review", fake_design_review)

    response = client.get(f"/api/projects/{project['id']}/critique")
    assert response.status_code == 200
    data = response.json()
    assert data["standard_fastener_plan"]["matched_count"] == 2
    assert data["standard_fastener_plan"]["advisory_only"] is True
    assert data["standard_fastener_plan"]["mutates_geometry"] is False
    assert data["summary"]["standard_fastener_matches"] == 2
    assert "review standard_fastener_plan" in data["recommendation"]


def test_project_critique_endpoint_surfaces_design_review_structure_findings(monkeypatch, tmp_path: Path) -> None:
    """The UI critique endpoint includes placement findings from cad.design_review."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("critique-placement"))

    from app import cad_generation as _cg

    def fake_design_review(settings_arg, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert settings_arg is settings
        assert project_id == project["id"]
        return {
            "status": "ok",
            "findings": [
                {
                    "id": "spatial_001",
                    "severity": "high",
                    "category": "structure",
                    "rule": "bbox_interference",
                    "feature": "shaft / housing",
                    "observation": "parts may be interpenetrating or incorrectly placed.",
                    "suggested_fix": "Re-check the shared coordinate landmarks.",
                }
            ],
            "summary": {
                "by_severity": {"high": 1, "medium": 0, "low": 0},
                "spatial_issues": ["shaft / housing"],
            },
            "credibility": {"tier": "critique_finding", "rank": 1},
            "standard_fastener_plan": {"status": "unavailable", "matched_count": 0},
        }

    monkeypatch.setattr(_cg, "design_review", fake_design_review)

    response = client.get(f"/api/projects/{project['id']}/critique")
    assert response.status_code == 200
    data = response.json()
    assert data["findings"][0]["rule"] == "bbox_interference"
    assert data["summary"]["spatial_issues"] == ["shaft / housing"]
    assert data["credibility"]["tier"] == "critique_finding"


def test_cae_setup_patch_rejects_path_traversal(tmp_path: Path) -> None:
    """cae.apply_setup_patch rejects paths containing '..'."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-traversal"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{"path": "simulation/../secret.json", "action_type": "create_file", "content": {}}],
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "forbidden_path"


def test_merge_object_creates_file_when_absent_and_accepts_content_key() -> None:
    """merge_object into a MISSING file creates it, and accepts the `content` key
    (consistent with create_file). The documented cae.apply_setup_patch materials
    example uses merge_object + content as the first write, which previously failed
    with 'requires an existing file'. Dogfood friction."""
    import json
    from app.project_io import _apply_single_patch

    # merge into a missing file with `content` -> creates it
    op = {
        "action_type": "merge_object",
        "path": "simulation/cae_imports/parsed_materials.json",
        "content": {"materials": [{"name": "aluminum_6061"}]},
    }
    doc = json.loads(_apply_single_patch(None, op, op["path"]))
    assert doc == {"materials": [{"name": "aluminum_6061"}]}

    # merge into an existing file still merges (regression), `value` key still works
    existing = json.dumps({"a": 1}).encode()
    doc2 = json.loads(_apply_single_patch(existing, {"action_type": "merge_object", "path": "x.json", "value": {"b": 2}}, "x.json"))
    assert doc2 == {"a": 1, "b": 2}


def test_replace_json_accepts_payload_key_as_value_alias() -> None:
    """cae.apply_setup_patch replace_json accepts the `payload` key that the tool
    schema documented, not only `value` / `content`. Regression from #378."""
    import json
    from app.project_io import _apply_single_patch

    existing = json.dumps({"settings": {"solver": "foo"}}).encode()
    op = {
        "action_type": "replace_json",
        "path": "simulation/solver_settings.json",
        "pointer": "/settings/solver",
        "payload": "CalculiX",
    }
    doc = json.loads(_apply_single_patch(existing, op, op["path"]))
    assert doc["settings"]["solver"] == "CalculiX"

    # whole-document replace with `payload` also works
    op2 = {
        "action_type": "replace_json",
        "path": "x.json",
        "payload": {"new": "doc"},
    }
    doc2 = json.loads(_apply_single_patch(existing, op2, op2["path"]))
    assert doc2 == {"new": "doc"}


def test_create_file_accepts_payload_key_as_content_alias() -> None:
    """cae.apply_setup_patch create_file accepts `payload` as an alias for `content`."""
    import json
    from app.project_io import _apply_single_patch

    op = {
        "action_type": "create_file",
        "path": "simulation/load_cases/load_case_001.json",
        "payload": {"id": "load_case_001", "loads": []},
    }
    doc = json.loads(_apply_single_patch(None, op, op["path"]))
    assert doc["id"] == "load_case_001"


def test_cae_setup_patch_can_create_canonical_setup_yaml(tmp_path: Path) -> None:
    """The patch tool can write the canonical setup.yaml path recommended by preflight."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-setup-yaml"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    setup = {
        "analysis_type": "static_structural",
        "boundary_conditions": [{"id": "bc_001", "target_feature": "fixed_base", "type": "fixed"}],
        "loads": [{"id": "load_001", "target_feature": "load_top", "type": "force", "value_n": 500.0}],
    }
    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/setup.yaml",
                "action_type": "create_file",
                "content": setup,
            }],
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    assert "simulation/setup.yaml" in {d["path"] for d in result["artifact_diffs"]}
    with zipfile.ZipFile(pkg_path) as zf:
        written = json.loads(zf.read("simulation/setup.yaml"))
    assert written["loads"][0]["target_feature"] == "load_top"


def test_cae_setup_patch_rejects_unknown_face_ids_in_cae_mapping(tmp_path: Path) -> None:
    """cae.apply_setup_patch rejects cae_mapping.json patches that reference
    face IDs absent from the current topology."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("cae-mapping-face-ids"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(
        pkg_path,
        extra={
            "geometry/topology_map.json": {
                "entities": [
                    {"id": "face_001", "type": "face"},
                    {"id": "face_002", "type": "face"},
                    {"id": "body_001", "type": "solid"},
                ]
            }
        },
    )
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "action_type": "create_file",
                "path": "simulation/cae_mapping.json",
                "content": {
                    "schema_version": "0.1",
                    "mappings": [
                        {
                            "cae_entity": "FIXED_BASE",
                            "maps_to": {"role": "fixed_support", "target_pointers": ["@face:face_001"]},
                            "face_ids": ["face_001", "face_999"],
                        }
                    ],
                },
            }],
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "unknown_face_ids"
    assert "face_999" in result["message"]
    assert "face_001" not in result["message"]


def test_cae_setup_patch_accepts_valid_face_ids_in_cae_mapping(tmp_path: Path) -> None:
    """cae.apply_setup_patch writes cae_mapping.json when all referenced face IDs exist."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("cae-mapping-valid"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(
        pkg_path,
        extra={
            "geometry/topology_map.json": {
                "entities": [
                    {"id": "face_003", "type": "face"},
                    {"id": "body_001", "type": "solid"},
                ]
            }
        },
    )
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    mapping = {
        "schema_version": "0.1",
        "mappings": [
            {
                "cae_entity": "LOAD_TOP",
                "maps_to": {
                    "role": "load_application",
                    "load_type": "force",
                    "target_pointers": ["@face:face_003"],
                },
                "face_ids": ["face_003"],
            }
        ],
    }
    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "action_type": "create_file",
                "path": "simulation/cae_mapping.json",
                "content": mapping,
            }],
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "ok"
    diff_paths = {d["path"] for d in result.get("artifact_diffs", [])}
    assert "simulation/cae_mapping.json" in diff_paths


@pytest.fixture
def strict_beam(tmp_path: Path, monkeypatch):
    from app import runtime
    from app.runtime_registry.aieng import _validate_received_package

    monkeypatch.setattr(runtime, "_REGISTRY", {})
    create_app(_make_patch_settings(tmp_path))
    package = tmp_path / "beam.aieng"
    shutil.copyfile(_WORKSPACE_ROOT / "docs/assets/cantilever/beam.aieng", package)
    _validate_received_package(package)
    return package


@pytest.mark.parametrize("case", ["independent", "stale", "missing_evidence"])
def test_setup_static_replaces_old_setup_targets(strict_beam: Path, case: str) -> None:
    from app import runtime
    from app.runtime_registry.aieng import _validate_received_package

    independent = {"cae_entity": "REGION", "cae_type": "analysis_region", "maps_to": None,
                   "mapping_method": "user_provided", "mapping_status": "unmapped", "confidence": "none"}
    path = "simulation/cae_mapping.json"
    with zipfile.ZipFile(strict_beam) as archive:
        mapping = json.loads(archive.read(path))
    if case == "independent":
        mapping["mappings"].append(independent)
    else:
        mapping.update(stale=True, stale_reason="CAD snapshot restored")
        if case == "missing_evidence":
            mapping["mappings"][0]["maps_to"].pop("target_pointers")
    patch = runtime.invoke_tool("cae.apply_setup_patch", {
        "package_path": str(strict_beam),
        "patch": {"path": path, "operation": "replace_json", "value": mapping},
    })
    assert patch["status"] == "ok", patch
    before = strict_beam.read_bytes()
    result = runtime.invoke_tool("cae.setup_static", {
        "package_path": str(strict_beam), "material": "Al6061-T6", "fix": "@face:face_001",
        "load": {"at": "@face:face_002", "force_n": 50, "direction": "-Z"},
    })
    _validate_received_package(strict_beam)
    if case == "missing_evidence":
        assert result["status"] == "error" and strict_beam.read_bytes() == before
        return
    assert result["status"] == "ok", result
    with zipfile.ZipFile(strict_beam) as archive:
        mapping = json.loads(archive.read("simulation/cae_mapping.json"))
    assert not mapping.get("stale")
    rows = mapping["mappings"]
    if case == "independent":
        rows.remove(independent)
    assert {row["maps_to"]["cae_target_id"]: row["face_ids"] for row in rows} == {
        "bc_001": ["face_001"], "load_001": ["face_002"],
    }


def test_new_mapping_cannot_reference_a_missing_target(tmp_path: Path) -> None:
    from app.project_io import _apply_patches_to_package

    package = tmp_path / "setup.aieng"
    _make_setup_package(package)
    before = package.read_bytes()
    with pytest.raises(ValueError, match="unknown cae_target_id missing.*same batch"):
        _apply_patches_to_package(package, [{
            "path": "simulation/cae_mapping.json", "operation": "create_file",
            "content": {"mappings": [{"maps_to": {"cae_target_id": "missing"}}]},
        }])
    assert package.read_bytes() == before


@pytest.mark.parametrize("mapping_first", [False, True])
def test_setup_patch_checks_final_target_references(strict_beam: Path, mapping_first: bool) -> None:
    from app import runtime
    from app.runtime_registry.aieng import _validate_received_package

    package = str(strict_beam)
    setup = runtime.invoke_tool("cae.setup_static", {
        "package_path": package, "material": "Al6061-T6", "fix": "@face:face_001",
        "load": [{"at": f"@face:{face}", "force_n": 50, "direction": "-Z"}
                 for face in ("face_002", "face_003")],
    })
    assert setup["status"] == "ok", setup
    loads_path = "simulation/cae_imports/parsed_loads.json"
    mapping_path = "simulation/cae_mapping.json"
    with zipfile.ZipFile(strict_beam) as archive:
        loads = json.loads(archive.read(loads_path))["loads"]
        rows = json.loads(archive.read(mapping_path))["mappings"]
    assert [load["id"] for load in loads] == ["load_001", "load_002"]
    shrink = {"path": loads_path, "operation": "merge_object", "value": {"loads": loads[:1]}}
    before = strict_beam.read_bytes()
    for patch, missing in [
        (shrink, "load_002"),
        ({"path": "simulation/cae_imports/parsed_boundary_conditions.json", "operation": "delete_file"}, "bc_001"),
    ]:
        result = runtime.invoke_tool("cae.apply_setup_patch", {"package_path": package, "patch": patch})
        assert result["status"] == "error", result
        assert missing in result["message"] and "same batch" in result["message"]
        assert strict_beam.read_bytes() == before

    keep = [row for row in rows if row["maps_to"]["cae_target_id"] != "load_002"]
    repair = {"path": mapping_path, "operation": "merge_object", "value": {"mappings": keep}}
    result = runtime.invoke_tool("cae.apply_setup_patch", {
        "package_path": package, "patches": [repair, shrink] if mapping_first else [shrink, repair],
    })
    assert result["status"] == "ok", result
    _validate_received_package(strict_beam)
    with zipfile.ZipFile(strict_beam) as archive:
        assert json.loads(archive.read(loads_path))["loads"] == loads[:1]
        assert json.loads(archive.read(mapping_path))["mappings"] == keep


@pytest.mark.parametrize("key", ["loads", "boundary_conditions"])
def test_setup_patch_preserves_valid_parsed_documents(strict_beam: Path, key: str) -> None:
    from app import runtime
    from app.runtime_registry.aieng import _validate_received_package

    path = f"simulation/cae_imports/parsed_{key}.json"
    with zipfile.ZipFile(strict_beam) as archive:
        document = json.loads(archive.read(path))
    partial = {key: document.pop(key)}
    replace = {"path": path, "operation": "replace_json", "value": partial}
    before = strict_beam.read_bytes()
    result = runtime.invoke_tool("cae.apply_setup_patch", {
        "package_path": str(strict_beam), "patch": replace,
    })
    assert result["status"] == "error", result
    assert path in result["message"] and "merge_object" in result["message"]
    assert strict_beam.read_bytes() == before

    result = runtime.invoke_tool("cae.apply_setup_patch", {
        "package_path": str(strict_beam), "patches": [
            replace, {"path": path, "operation": "merge_object", "value": document},
        ],
    })
    assert result["status"] == "ok", result
    _validate_received_package(strict_beam)


def test_parsed_patch_without_mapping_allows_legacy_but_protects_valid_data(tmp_path: Path) -> None:
    from app.project_io import _apply_patches_to_package

    package = tmp_path / "setup.aieng"
    path = "simulation/cae_imports/parsed_loads.json"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(path, '{"loads": []}')
    merge = {"path": path, "operation": "merge_object"}
    _apply_patches_to_package(package, [{**merge, "value": {"format": "aieng.parsed_cae_loads"}}])
    _apply_patches_to_package(package, [{**merge, "value": {"format_version": "0.1.0", "authored_by": "test"}}])
    before = package.read_bytes()
    with pytest.raises(ValueError, match="parsed_loads.json.*schema"):
        _apply_patches_to_package(package, [{**merge, "value": {"loads": [42]}}])
    assert package.read_bytes() == before


def test_mapping_patch_validates_final_document_before_any_write(strict_beam: Path) -> None:
    from app import runtime
    from app.runtime_registry.aieng import _validate_received_package

    path = "simulation/cae_mapping.json"
    with zipfile.ZipFile(strict_beam) as archive:
        original = json.loads(archive.read(path))
    legacy = {"schema_version": "0.1", "mappings": [
        {k: row[k] for k in ("cae_entity", "maps_to", "face_ids")} for row in original["mappings"]
    ]}
    before = strict_beam.read_bytes()
    for patch in [
        {"action_type": "replace_json", "value": legacy},
        {"action_type": "create_file", "payload": legacy},
        {"action_type": "replace_json", "pointer": "/mappings/0/confidence", "value": "invalid"},
        {"action_type": "replace_json", "pointer": "/mappings/0/maps_to/cae_target_id", "value": "missing"},
    ]:
        result = runtime.invoke_tool("cae.apply_setup_patch", {
            "package_path": str(strict_beam), "patches": [
                {"path": "simulation/solver_settings.json", "action_type": "merge_object", "value": {"test": 1}},
                {"path": path, **patch},
            ],
        })
        assert result["status"] == "error" and path in result["message"], result
        assert strict_beam.read_bytes() == before

    result = runtime.invoke_tool("cae.apply_setup_patch", {
        "package_path": str(strict_beam),
        "patch": {"path": path, "operation": "merge_object", "content": {"notes": ["Reviewed"]}},
    })
    assert result["status"] == "ok", result
    _validate_received_package(strict_beam)


def test_cae_setup_patch_rejects_absolute_path(tmp_path: Path) -> None:
    """cae.apply_setup_patch rejects absolute paths."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-abspath"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{"path": "/etc/passwd", "action_type": "create_file", "content": "x"}],
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "forbidden_path"


def test_cae_setup_patch_rejects_results_write(tmp_path: Path) -> None:
    """cae.apply_setup_patch rejects writes to results/ paths."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-results"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{"path": "results/result_summary.json", "action_type": "create_file", "content": {}}],
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "forbidden_path"


def test_cae_setup_patch_rejects_unsupported_operation(tmp_path: Path) -> None:
    """cae.apply_setup_patch rejects unknown action_type values."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-badop"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "rename_file",
            }],
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "unsupported_operation"


def test_cae_setup_patch_delete_file_removes_the_member_and_its_manifest_entry(tmp_path: Path) -> None:
    """delete_file drops a stale setup.yaml (it outranks cae_imports/); an absent member is a no-op."""
    import zipfile

    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("patch-delete"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path, extra={"simulation/setup.yaml": "loads: []\n"})
    with zipfile.ZipFile(pkg_path) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members["manifest.json"] = json.dumps(
        {"model_id": "patch-test", "resources": {"simulation": {"setup": "simulation/setup.yaml"}}}).encode()
    with zipfile.ZipFile(pkg_path, "w") as zf:
        for name, blob in members.items():
            zf.writestr(name, blob)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    def delete(path: str) -> dict:
        resp = client.post("/api/runtime/runs", json={
            "message": "apply cae setup patch", "project_id": project_id,
            "tool_input": {"project_id": project_id,
                           "patches": [{"path": path, "action_type": "delete_file"}]},
        })
        assert resp.status_code == 200
        return resp.json()["tool_results"][0]["output"]

    result = delete("simulation/setup.yaml")
    assert result["status"] == "ok", result
    assert [a["path"] for a in result["changed_artifacts"]] == ["simulation/setup.yaml"]
    with zipfile.ZipFile(pkg_path) as zf:
        assert "simulation/setup.yaml" not in zf.namelist()
        assert "simulation/cae_imports/parsed_loads.json" in zf.namelist()
        assert "simulation/setup.yaml" not in zf.read("manifest.json").decode()

    again = delete("simulation/setup.yaml")
    assert again["status"] == "ok" and again["changed_artifacts"] == []


def test_cae_setup_patch_rejects_before_mismatch(tmp_path: Path) -> None:
    """cae.apply_setup_patch rejects replace_json when 'before' does not match current value."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-before"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "replace_json",
                "pointer": "/n_cpus",
                "before": 99,
                "value": 8,
            }],
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "patch_error"
    assert "before mismatch" in result["message"]


def test_cae_setup_patch_create_file_success(tmp_path: Path) -> None:
    """cae.apply_setup_patch creates a new load-case file inside the package."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-create"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    new_load_case = {"id": "load_case_001", "name": "Static", "loads": []}
    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/load_cases/load_case_001.json",
                "action_type": "create_file",
                "content": new_load_case,
            }],
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "ok"
    changed = [a["path"] for a in result["changed_artifacts"]]
    assert "simulation/load_cases/load_case_001.json" in changed

    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "simulation/load_cases/load_case_001.json" in zf.namelist()
        written = json.loads(zf.read("simulation/load_cases/load_case_001.json"))
        assert written["id"] == "load_case_001"


def test_cae_setup_patch_rejects_missing_patches_and_patch(tmp_path: Path) -> None:
    """Schema no longer enforces patches/patch at the schema level; runtime must still reject.

    Regression guard for the Codex compatibility fix that removed top-level ``anyOf``.
    """
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-missing"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "no_patches"


def test_cae_setup_patch_accepts_legacy_single_patch_object(tmp_path: Path) -> None:
    """cae.apply_setup_patch accepts the legacy single-object `patch` input."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-legacy-single"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patch": {
                "path": "simulation/load_cases/load_case_legacy.json",
                "action_type": "create_file",
                "content": {"id": "load_case_legacy", "loads": []},
            },
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        written = json.loads(zf.read("simulation/load_cases/load_case_legacy.json"))
    assert written["id"] == "load_case_legacy"


def test_cae_setup_patch_accepts_legacy_operation_map(tmp_path: Path) -> None:
    """cae.apply_setup_patch expands legacy operation maps into normalized patches."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-legacy-map"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patch": {
                "create_file": {
                    "path": "simulation/load_cases/load_case_map.json",
                    "content": {"id": "load_case_map", "loads": []},
                },
                "merge_object:solver_settings": {
                    "path": "simulation/solver_settings.json",
                    "content": {"new_key": "new_value"},
                },
            },
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    changed = {a["path"] for a in result["changed_artifacts"]}
    assert "simulation/load_cases/load_case_map.json" in changed
    assert "simulation/solver_settings.json" in changed

    with zipfile.ZipFile(pkg_path, "r") as zf:
        written_load_case = json.loads(zf.read("simulation/load_cases/load_case_map.json"))
        solver_settings = json.loads(zf.read("simulation/solver_settings.json"))
    assert written_load_case["id"] == "load_case_map"
    assert solver_settings["new_key"] == "new_value"


def test_cae_setup_patch_replace_json_mutates_value(tmp_path: Path) -> None:
    """cae.apply_setup_patch replace_json via pointer updates the target field."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-replace"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "replace_json",
                "pointer": "/n_cpus",
                "before": 4,
                "value": 8,
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    assert any(a["path"] == "simulation/solver_settings.json" for a in result["changed_artifacts"])

    with zipfile.ZipFile(pkg_path, "r") as zf:
        updated = json.loads(zf.read("simulation/solver_settings.json"))
    assert updated["n_cpus"] == 8
    assert updated["solver"] == "CalculiX"


@pytest.mark.parametrize("case", ["changed", "noop", "cancelled", "rejected", "geometry_pending", "legacy"])
def test_setup_patch_result_freshness(tmp_path: Path, case: str) -> None:
    from aieng.revalidation_status import (
        REVALIDATION_STATUS_PATH, record_geometry_edit_status, record_solver_validation_status,
    )

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("setup-freshness"))
    pkg = project_dir(settings, project["id"]) / "modal.aieng"
    project["aieng_file"] = pkg.name
    save_project(settings, project)
    original = record_solver_validation_status({"current_geometry_revision": 1}, run_id="run_003")
    if case == "geometry_pending":
        original = record_geometry_edit_status(original)
    material = "simulation/cae_imports/parsed_materials.json"
    metrics = "results/computed_metrics.json"
    raw = "simulation/runs/run_003/outputs/modal.frd"
    extra = {material: {"materials": [{"elastic": {"youngs_modulus": 210000}}]},
             metrics: b'{"status":"ok"}', raw: b"old modes"}
    if case != "legacy":
        extra[REVALIDATION_STATUS_PATH] = original
    _make_setup_package(pkg, extra)

    patch = {"path": material, "action_type": "replace_json",
             "pointer": "/materials/0/elastic/youngs_modulus", "value": 70000}
    patches = [patch]
    if case == "noop":
        patch["value"] = 210000
    if case in ("cancelled", "rejected"):
        patches.append(dict(patch, before=1 if case == "rejected" else 70000, value=210000))
    response = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch", "project_id": project["id"],
        "tool_input": {"project_id": project["id"], "patches": patches,
                       "refresh_preprocessing_summary": False},
    })
    result = response.json()["tool_results"][0]["output"]
    assert result["status"] == ("error" if case == "rejected" else "ok")
    with zipfile.ZipFile(pkg) as zf:
        assert zf.read(metrics) == extra[metrics]
        assert zf.read(raw) == extra[raw]
        modulus = json.loads(zf.read(material))["materials"][0]["elastic"]["youngs_modulus"]
        assert modulus == (210000 if case in ("noop", "cancelled", "rejected") else 70000)
        status = json.loads(zf.read(REVALIDATION_STATUS_PATH))
    if case in ("changed", "legacy"):
        assert status["requires_revalidation"] is True
        assert status["reason"] == "setup_changed"
        assert status["affected_artifacts"] == [material]
        assert status["validated_by_run_id"] is None
        assert status["geometry_modified"] is False
        assert status["current_geometry_revision"] == (0 if case == "legacy" else 1)
        assert status["last_validated_geometry_revision"] == (None if case == "legacy" else 1)
    else:
        assert status == original


def test_cae_setup_patch_preserves_unrelated_entries(tmp_path: Path) -> None:
    """cae.apply_setup_patch leaves unrelated package entries intact."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-preserve"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path, extra={"simulation/mesh/model.vtu": b"<vtu/>"})
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/load_cases/lc_new.json",
                "action_type": "create_file",
                "content": {"id": "lc_new"},
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "simulation/mesh/model.vtu" in names
    assert "simulation/solver_settings.json" in names
    assert "simulation/cae_imports/parsed_loads.json" in names
    assert "simulation/load_cases/lc_new.json" in names


def test_cae_setup_patch_no_duplicate_zip_entries(tmp_path: Path) -> None:
    """cae.apply_setup_patch does not create duplicate ZIP entries when replacing."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-nodup"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "replace_json",
                "pointer": "/n_cpus",
                "value": 2,
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    assert resp.json()["tool_results"][0]["output"]["status"] == "ok"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = zf.namelist()
    assert names.count("simulation/solver_settings.json") == 1
    assert names.count("manifest.json") == 1


def test_cae_setup_patch_returns_stale_artifacts_and_warnings(tmp_path: Path) -> None:
    """cae.apply_setup_patch returns stale_artifacts and a warning when preprocessing refresh fails."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-stale"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    # Use refresh_preprocessing_summary=True (default) — refresh will fail since
    # aieng package is not importable in test env, so all stale artifacts remain.
    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "replace_json",
                "pointer": "/n_cpus",
                "value": 16,
            }],
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    stale = result["stale_artifacts"]
    assert isinstance(stale, list)
    # At minimum the result summary and evidence index are stale
    assert any("result_summary" in p for p in stale)
    assert any("evidence_index" in p for p in stale)


def test_cae_setup_patch_replace_json_returns_artifact_diffs(tmp_path: Path) -> None:
    """cae.apply_setup_patch replace_json returns artifact_diffs with path, operation, pointer, before, after, changed_paths."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-diff-replace"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "replace_json",
                "pointer": "/n_cpus",
                "before": 4,
                "value": 8,
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    diffs = result.get("artifact_diffs", [])
    assert len(diffs) == 1
    d = diffs[0]
    assert d["path"] == "simulation/solver_settings.json"
    assert d["operation"] == "replace_json"
    assert d["json_pointer"] == "/n_cpus"
    assert d["before"] == 4
    assert d["after"] == 8
    assert "/n_cpus" in d["changed_paths"]
    assert d["added_paths"] == []
    assert d["removed_paths"] == []


def test_cae_setup_patch_create_file_returns_artifact_diffs(tmp_path: Path) -> None:
    """cae.apply_setup_patch create_file returns artifact_diffs with added_paths and null before."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-diff-create"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    new_lc = {"id": "load_case_001", "loads": []}
    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/load_cases/load_case_001.json",
                "action_type": "create_file",
                "content": new_lc,
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    diffs = result.get("artifact_diffs", [])
    assert len(diffs) == 1
    d = diffs[0]
    assert d["path"] == "simulation/load_cases/load_case_001.json"
    assert d["operation"] == "create_file"
    assert d["before"] is None
    assert d["after"] == new_lc
    assert d["added_paths"] == [""]
    assert d["changed_paths"] == []
    assert d["removed_paths"] == []


def test_cae_setup_patch_merge_object_returns_artifact_diffs(tmp_path: Path) -> None:
    """cae.apply_setup_patch merge_object returns artifact_diffs with changed/added paths."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-diff-merge"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "merge_object",
                "value": {"new_key": "new_value"},
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    diffs = result.get("artifact_diffs", [])
    assert len(diffs) == 1
    d = diffs[0]
    assert d["path"] == "simulation/solver_settings.json"
    assert d["operation"] == "merge_object"
    assert "/new_key" in d["added_paths"]
    # stale_artifacts should still be present
    assert "stale_artifacts" in result
    assert isinstance(result["stale_artifacts"], list)


def test_cae_setup_patch_stale_artifacts_still_present(tmp_path: Path) -> None:
    """cae.apply_setup_patch still returns stale_artifacts after setup changes even with artifact_diffs."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("patch-stale-28"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "patch-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "patch-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "apply cae setup patch",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "patches": [{
                "path": "simulation/solver_settings.json",
                "action_type": "replace_json",
                "pointer": "/time_limit_s",
                "value": 7200,
            }],
            "refresh_preprocessing_summary": False,
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "ok"
    assert "artifact_diffs" in result
    assert "stale_artifacts" in result
    stale = result["stale_artifacts"]
    assert isinstance(stale, list)
    assert len(stale) > 0
    assert any("result_summary" in p for p in stale)
