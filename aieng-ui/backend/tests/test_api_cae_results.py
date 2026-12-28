"""Solver-result extraction, field regions, evidence import and package validate/convert."""

import json
import os
import zipfile
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app import runtime as _rt
from app.main import (
    Settings,
    app,
    create_app,
    default_project,
    get_project,
    import_aieng_file,
    package_summary,
    project_dir,
    recent_logs,
    save_project,
    write_json,
)

from _api_support import (
    _WORKSPACE_ROOT,
    _make_patch_settings,
    _make_setup_package,
    _make_test_frd,
    _make_test_frd_with_coords,
)


# ---------------------------------------------------------------------------
# Phase 19 — cae.extract_solver_results runtime tool
# ---------------------------------------------------------------------------

def test_cae_extract_solver_results_success(tmp_path: Path) -> None:
    """cae.extract_solver_results parses FRD and writes computed_metrics.json into package."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-extract"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "extract-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "extract-test.aieng"
    save_project(settings, project)

    frd_path = tmp_path / "job.frd"
    frd_path.write_text(
        _make_test_frd(
            {1: [1.0, 0.0, 0.0, 1.0], 2: [5.0, 0.0, 0.0, 5.0]},
            {1: [200.0, 100.0, 50.0, 10.0, 0.0, 0.0]},
        ),
        encoding="utf-8",
    )

    resp = client.post("/api/runtime/runs", json={
        "message": "extract solver results",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "frdPath": str(frd_path),
            "loadCaseId": "load_case_001",
            "refresh_result_summary": False,
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "ok"
    assert any("computed_metrics" in a["path"] for a in result["artifacts"])

    # Verify actual values were extracted
    metrics = result["metrics"]
    lc = metrics["load_cases"][0]
    assert abs(lc["metrics"]["max_displacement"]["value"] - 5.0) < 1e-4
    assert "max_von_mises_stress" in lc["metrics"]

    # Verify package was updated
    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "results/computed_metrics.json" in zf.namelist()
        written = json.loads(zf.read("results/computed_metrics.json"))
    assert written["schema_version"] == "0.1"
    assert abs(written["load_cases"][0]["metrics"]["max_displacement"]["value"] - 5.0) < 1e-4


def test_cae_extract_solver_results_missing_frd_returns_error(tmp_path: Path) -> None:
    """cae.extract_solver_results returns error when frdPath does not exist."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-missing"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "extract-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "extract-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "extract solver results",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "frdPath": str(tmp_path / "nonexistent.frd"),
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "file_not_found"


def test_cae_extract_solver_results_missing_frd_path_returns_error(tmp_path: Path) -> None:
    """cae.extract_solver_results returns error when frdPath is not provided."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-nopath"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "extract-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "extract-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "extract solver results",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "missing_frd_path"


def test_cae_extract_solver_results_binary_frd_returns_error_without_metrics(
    tmp_path: Path,
) -> None:
    """Binary/non-text FRD input must not produce fake computed_metrics.json."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-binary"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "extract-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "extract-test.aieng"
    save_project(settings, project)

    frd_path = tmp_path / "binary.frd"
    frd_path.write_bytes(b"\x00\x01not-a-text-frd\x00\xff")

    resp = client.post("/api/runtime/runs", json={
        "message": "extract solver results",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "frdPath": str(frd_path),
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "extraction_error"
    assert "binary or non-UTF-8 FRD files are unsupported" in result["message"]

    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "results/computed_metrics.json" not in zf.namelist()


# ---------------------------------------------------------------------------
# Phase 31 — cae.extract_field_regions runtime tool
# ---------------------------------------------------------------------------

def test_cae_extract_field_regions_success(tmp_path: Path) -> None:
    """cae.extract_field_regions parses FRD with coordinates and writes field_regions.json."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("field-regions"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-regions.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "field-regions.aieng"
    save_project(settings, project)

    # Two spatial groups: low-stress near origin, high-stress near x=10
    coords = {
        1: (0.0, 0.0, 0.0),
        2: (0.1, 0.0, 0.0),
        3: (0.2, 0.0, 0.0),
        4: (0.3, 0.0, 0.0),
        5: (0.4, 0.0, 0.0),
        6: (10.0, 0.0, 0.0),
        7: (10.1, 0.0, 0.0),
        8: (10.2, 0.0, 0.0),
        9: (10.3, 0.0, 0.0),
        10: (10.4, 0.0, 0.0),
    }
    stress = {
        1: [10.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        2: [20.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        3: [30.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        4: [40.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        5: [50.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        6: [200.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        7: [210.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        8: [220.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        9: [230.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        10: [240.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }
    frd_path = tmp_path / "job.frd"
    frd_path.write_text(_make_test_frd_with_coords(coords, stress_nodes=stress), encoding="utf-8")

    resp = client.post("/api/runtime/runs", json={
        "message": "extract field regions",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "frdPath": str(frd_path),
            "field": "S",
            "metric": "von_mises",
            "maxClusters": 3,
            "thresholdPercentile": 80.0,
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "completed"
    assert result["cluster_count"] >= 1
    clusters = result["clusters"]
    assert len(clusters) >= 1
    # The high-stress group near x=10 should form at least one cluster
    assert any(c["node_count"] >= 3 for c in clusters)
    assert any("field_regions" in a["path"] for a in result["artifacts"])

    # Verify package was updated
    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "results/field_regions.json" in zf.namelist()
        written = json.loads(zf.read("results/field_regions.json"))
    assert written["format_version"] is not None
    assert written["cluster_count"] >= 1
    assert len(written["clusters"]) >= 1


def test_cae_extract_field_regions_resolves_package_frd(tmp_path: Path) -> None:
    """Without frd_path the tool uses the newest simulation/runs/*.frd package
    member; a package-relative frd_path resolves the same way. Regression for
    the #368 value-demo finding where the natural post-solve call failed with
    file_not_found because only absolute filesystem paths were accepted."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    coords = {1: (0.0, 0.0, 0.0), 2: (0.1, 0.0, 0.0), 3: (10.0, 0.0, 0.0)}
    stress = {
        1: [200.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        2: [210.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        3: [10.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }
    frd_text = _make_test_frd_with_coords(coords, stress_nodes=stress)
    # A newer run whose peak (300 MPa) sits at the far node, so the two FRDs are distinguishable.
    newer_stress = {
        1: [10.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        2: [20.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        3: [300.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }
    newer_frd_text = _make_test_frd_with_coords(coords, stress_nodes=newer_stress)

    project = save_project(settings, default_project("field-regions-pkg-frd"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-regions-pkg-frd.aieng"
    _make_setup_package(
        pkg_path,
        extra={
            "simulation/runs/run_001/outputs/result.frd": frd_text,
            "simulation/runs/run_002/outputs/result.frd": newer_frd_text,
        },
    )
    project["aieng_file"] = "field-regions-pkg-frd.aieng"
    save_project(settings, project)

    # 1. No frd_path at all: newest package run FRD is used.
    resp = client.post("/api/agent/invoke-tool", json={
        "tool": "cae.extract_field_regions",
        "input": {"project_id": project_id, "thresholdPercentile": 60.0},
    })
    assert resp.status_code == 200
    result = resp.json()
    assert result["status"] == "completed", result
    assert result["cluster_count"] >= 1
    peak = max(result["clusters"], key=lambda c: c["magnitude"]["value"])
    assert peak["magnitude"]["value"] == 300.0
    assert peak["peak_location"]["node_id"] == 3

    # 2. A package-relative member path selects that (older) run's FRD.
    resp = client.post("/api/agent/invoke-tool", json={
        "tool": "cae.extract_field_regions",
        "input": {
            "project_id": project_id,
            "frd_path": "simulation/runs/run_001/outputs/result.frd",
            "thresholdPercentile": 60.0,
            "overwrite": True,
        },
    })
    assert resp.status_code == 200
    result = resp.json()
    assert result["status"] == "completed", result
    peak = max(result["clusters"], key=lambda c: c["magnitude"]["value"])
    assert peak["magnitude"]["value"] == 210.0
    assert peak["peak_location"]["node_id"] == 2

    # 3. A wrong path still fails honestly.
    resp = client.post("/api/agent/invoke-tool", json={
        "tool": "cae.extract_field_regions",
        "input": {"project_id": project_id, "frd_path": "simulation/runs/nope.frd"},
    })
    assert resp.status_code == 200
    result = resp.json()
    assert result["status"] == "error"
    assert result["code"] == "file_not_found"


def test_write_field_summary_skipped_when_core_module_missing(monkeypatch, tmp_path: Path) -> None:
    """When aieng.cae_field_summary is removed, write_field_summary returns skipped without crashing."""
    import builtins
    from app import aieng_bridge
    from app.main import Settings

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    pkg_path = tmp_path / "test.aieng"
    _make_setup_package(pkg_path)

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "aieng.cae_field_summary":
            raise ModuleNotFoundError(f"No module named '{name}'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    result = aieng_bridge.write_field_summary(
        pkg_path,
        aieng_root=settings.aieng_root,
        overwrite=False,
    )
    assert result["status"] == "skipped"
    assert "cae_field_summary" in result["reason"]
    assert result["artifacts"] == []


def test_write_field_summary_skipped_when_field_regions_missing(monkeypatch, tmp_path: Path) -> None:
    """When results/field_regions.json is missing, write_field_summary returns skipped without crashing."""
    import aieng.cae_field_summary
    from app import aieng_bridge
    from app.main import Settings

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    pkg_path = tmp_path / "test.aieng"
    _make_setup_package(pkg_path)

    def fake_write(pkg, overwrite=False):
        raise FileNotFoundError("results/field_regions.json missing")

    monkeypatch.setattr(aieng.cae_field_summary, "write_field_summary_package", fake_write)

    result = aieng_bridge.write_field_summary(
        pkg_path,
        aieng_root=settings.aieng_root,
        overwrite=False,
    )
    assert result["status"] == "skipped"
    assert "field_regions" in result["reason"].lower()
    assert result["artifacts"] == []


def test_write_field_summary_ok(monkeypatch, tmp_path: Path) -> None:
    """When field summary succeeds, write_field_summary returns ok with artifacts."""
    import aieng.cae_field_summary
    from app import aieng_bridge
    from app.main import Settings

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    pkg_path = tmp_path / "test.aieng"
    _make_setup_package(pkg_path, extra={"results/field_regions.json": {"clusters": []}})

    monkeypatch.setattr(aieng.cae_field_summary, "write_field_summary_package", lambda pkg, overwrite=False: None)

    result = aieng_bridge.write_field_summary(
        pkg_path,
        aieng_root=settings.aieng_root,
        overwrite=False,
    )
    assert result["status"] == "ok"
    assert result["package_path"] == str(pkg_path)
    assert len(result["artifacts"]) == 2
    assert any(a["path"] == "results/field_summary.json" for a in result["artifacts"])


def test_extract_field_regions_passes_field_summary_status(monkeypatch, tmp_path: Path) -> None:
    """_tool_cae_extract_field_regions must expose field_summary_status when write_field_summary is skipped."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient
    from app import aieng_bridge

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("field-summary-status"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-summary-status.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "field-summary-status.aieng"
    save_project(settings, project)

    coords = {
        1: (0.0, 0.0, 0.0),
        2: (10.0, 0.0, 0.0),
    }
    stress = {
        1: [10.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        2: [200.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    }
    frd_path = tmp_path / "job.frd"
    frd_path.write_text(_make_test_frd_with_coords(coords, stress_nodes=stress), encoding="utf-8")

    # Force write_field_summary to return skipped (simulating missing core module)
    monkeypatch.setattr(
        aieng_bridge,
        "write_field_summary",
        lambda *a, **kw: {
            "status": "skipped",
            "package_path": str(a[0]) if a else "",
            "reason": "mock missing core module",
            "artifacts": [],
        },
    )

    resp = client.post("/api/runtime/runs", json={
        "message": "extract field regions",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "frdPath": str(frd_path),
            "field": "S",
            "metric": "von_mises",
            "maxClusters": 3,
            "thresholdPercentile": 80.0,
            "refresh_field_summary": True,
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["status"] == "completed"
    assert result["field_summary_status"] == "skipped"
    assert any("mock missing core module" in w for w in result["warnings"])
    assert result["refreshed_artifacts"] == []


def test_cae_extract_field_regions_missing_frd_returns_error(tmp_path: Path) -> None:
    """cae.extract_field_regions returns error when frdPath does not exist."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-missing-regions"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "regions-test.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "regions-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "extract field regions",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "frdPath": str(tmp_path / "nonexistent.frd"),
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["status"] == "error"
    assert result["code"] == "file_not_found"


def _make_cad_parameter_package(pkg_path: Path) -> None:
    """Create a minimal .aieng package with one declared editable CAD parameter."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    feature_graph = {
        "features": [
            {
                "id": "feat_base_001",
                "type": "base_plate",
                "name": "Base plate",
                "cad_object_name": "BasePlate",
                "parameters": [
                    {
                        "name": "thickness_mm",
                        "current_value": 10.0,
                        "min_value": 5.0,
                        "max_value": 20.0,
                        "editability": {"executable": True},
                        "cad_parameter_name": "Thickness",
                    }
                ],
            }
        ]
    }
    manifest = {
        "model_id": "cad-edit-test",
        "resources": {
            "geometry": {"source": "geometry/source.step"},
            "graph": {"feature_graph": "graph/feature_graph.json"},
        },
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("geometry/source.step", "ISO-10303-21;\nEND-ISO-10303-21;\n")
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))


def _make_package_with_topology(pkg_path: Path) -> None:
    """Create a minimal .aieng package with topology_map.json for handoff tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    topology = {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid"},
            {"id": "face_001", "type": "face"},
            {"id": "edge_001", "type": "edge"},
        ],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "handoff-test", "resources": {}}))
        zf.writestr("geometry/topology_map.json", json.dumps(topology))
        zf.writestr("simulation/setup.yaml", yaml.safe_dump({"mesh": {"element_size": 2.5}}))


def test_cae_write_mesh_handoff_success(tmp_path: Path) -> None:
    """cae.write_mesh_handoff writes mesh_handoff_contract.json into package."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("handoff"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "handoff-test.aieng"
    _make_package_with_topology(pkg_path)
    project["aieng_file"] = "handoff-test.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "write mesh handoff",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "handoff_id": "handoff_001"},
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["handoff_id"] == "handoff_001"
    assert any(a["path"] == "simulation/mesh_handoff_contract.json" for a in result["artifacts"])

    # Verify package was updated
    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "simulation/mesh_handoff_contract.json" in zf.namelist()
        contract = json.loads(zf.read("simulation/mesh_handoff_contract.json"))
    assert contract["handoff_id"] == "handoff_001"
    assert contract["mesher_target"] == "gmsh"
    assert "topology_refs" in contract


def test_cae_write_mesh_handoff_missing_topology_returns_error(tmp_path: Path) -> None:
    """cae.write_mesh_handoff returns error when topology_map.json is missing."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("handoff-no-topo"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "handoff-no-topo.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "handoff-no-topo.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "write mesh handoff",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "topology_missing"


# ---------------------------------------------------------------------------
# cae.import_solver_evidence
# ---------------------------------------------------------------------------

def _make_package_with_evidence_scaffold(pkg_path: Path) -> None:
    """Create a minimal .aieng package with evidence scaffold for solver evidence tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_index = {
        "format_version": "0.1",
        "evidence_items": [],
    }
    claim_map = {
        "format_version": "0.1",
        "claims": [
            {"claim_id": "claim_solver_result_001", "claim_type": "solver/result_available", "verification_status": "unsupported"}
        ],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "ev-test", "resources": {}}))
        zf.writestr("simulation/solver_settings.json", json.dumps({"solver": "CalculiX", "n_cpus": 4}))
        zf.writestr("results/evidence_index.json", json.dumps(evidence_index))
        zf.writestr("results/claim_map.json", json.dumps(claim_map))


def test_cae_import_solver_evidence_success(tmp_path: Path) -> None:
    """cae.import_solver_evidence imports solver result as evidence into package."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-ev"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver-ev.aieng"
    _make_package_with_evidence_scaffold(pkg_path)
    project["aieng_file"] = "solver-ev.aieng"
    save_project(settings, project)

    result_file = tmp_path / "job.dat"
    result_file.write_text(
        "max von Mises stress = 250.0 MPa\n"
        "maximum displacement = 1.23 mm\n",
        encoding="utf-8",
    )

    resp = client.post("/api/runtime/runs", json={
        "message": "import solver evidence",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "result_file": str(result_file),
            "result_format": "calculix_dat",
            "producer_tool": "calculix",
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["status"] == "completed"
    assert any(a["path"] == "results/evidence_index.json" for a in result["artifacts"])


def test_cae_import_solver_evidence_missing_result_file_returns_error(tmp_path: Path) -> None:
    """cae.import_solver_evidence returns error when result_file does not exist."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-ev-missing"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver-ev-missing.aieng"
    _make_package_with_evidence_scaffold(pkg_path)
    project["aieng_file"] = "solver-ev-missing.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "import solver evidence",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "result_file": str(tmp_path / "nonexistent.dat"),
        },
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "result_file_not_found"


# ---------------------------------------------------------------------------
# aieng.write_evidence_scaffold
# ---------------------------------------------------------------------------

def test_aieng_validate_success(tmp_path: Path) -> None:
    """aieng.validate returns PASS/WARN/FAIL messages for a real package."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("validate-test"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "validate.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "validate.aieng"
    save_project(settings, project)

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.validate", "description": "validate", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "validate package",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert "validation_ok" in result
    assert "messages" in result
    assert "counts" in result
    assert isinstance(result["messages"], list)
    assert any(m["level"] == "PASS" for m in result["messages"])


def test_aieng_validate_missing_package_returns_error(tmp_path: Path) -> None:
    """aieng.validate returns error when package is missing."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("validate-missing"))
    project_id = project["id"]

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.validate", "description": "validate", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "validate package",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "missing_package_path"


def test_aieng_convert_step_success_via_mocked_bridge(monkeypatch, tmp_path: Path) -> None:
    """aieng.convert returns out_path and source_type on successful conversion."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("convert-test"))
    project_id = project["id"]
    step_path = project_dir(settings, project_id) / "source" / "test_part.step"
    step_path.parent.mkdir(parents=True, exist_ok=True)
    step_path.write_text("dummy step content")
    project["source_step"] = "source/test_part.step"
    save_project(settings, project)

    def _mock_convert(*a, **kw):
        return {
            "status": "ok",
            "out_path": str(project_dir(settings, project_id) / "packages" / "test_part.aieng"),
            "converter_id": "step_importer",
            "source_type": "step",
        }

    monkeypatch.setattr("app.aieng_bridge.convert_source_to_package", _mock_convert)

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.convert", "description": "convert", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "convert step to aieng",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["out_path"].endswith("test_part.aieng")
    assert result["source_type"] == "step"
    assert result["converter_id"] == "step_importer"


def test_aieng_convert_missing_source_returns_error(tmp_path: Path) -> None:
    """aieng.convert returns error when no source path can be resolved."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("convert-missing"))
    project_id = project["id"]

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.convert", "description": "convert", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "convert step to aieng",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "missing_source_path"


def test_import_aieng_file_uses_core_bridge_without_cad_provider(tmp_path: Path) -> None:
    settings = _make_patch_settings(tmp_path)
    write_json(settings.runtime_config_path, {
        "provider": "none",
        "aieng_root": str(settings.aieng_root),
        "topology_backend": "auto",
    })
    project = save_project(settings, default_project("bridge-import"))
    project_id = project["id"]
    step_path = project_dir(settings, project_id) / "source" / "bracket.step"
    step_path.parent.mkdir(parents=True, exist_ok=True)
    step_path.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    project["source_step"] = "source/bracket.step"
    save_project(settings, project)

    result = import_aieng_file(settings, project_id)
    summary = package_summary(settings, project_id)
    pkg_path = project_dir(settings, project_id) / "packages" / "bracket.aieng"

    assert result["status"] == "ok"
    assert pkg_path.exists()
    assert summary["files"]["aieng_file"]["exists"] is True
    assert summary["project"]["aieng_file"] == "packages/bracket.aieng"
    assert summary["summary_mode"] in {"bridge", "zip_fallback"}
    assert "geometry/source.step" in summary["members"]
    assert "validation/completeness_report.json" in summary["members"]


def test_recent_logs_returns_newest_logs_with_metadata(tmp_path: Path) -> None:
    settings = _make_patch_settings(tmp_path)
    project = save_project(settings, default_project("logs"))
    project_id = project["id"]
    logs_dir = project_dir(settings, project_id) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    older = logs_dir / "older.json"
    newer = logs_dir / "newer.json"
    older.write_text('{"message":"old"}', encoding="utf-8")
    newer.write_text('{"message":"new"}', encoding="utf-8")
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))

    logs = recent_logs(settings, project_id)

    assert [item["name"] for item in logs] == ["newer.json", "older.json"]
    assert logs[0]["size"] == newer.stat().st_size
    assert logs[0]["updated_at"].startswith("1970-01-01T00:33:20")


def test_archive_summary_distinguishes_provider_limits_from_failures(tmp_path: Path, monkeypatch) -> None:
    from app.providers.build123d_preview import Build123dPreviewProvider

    settings = _make_patch_settings(tmp_path)
    write_json(settings.runtime_config_path, {"provider": "build123d"})
    project = default_project("archive-summary")
    project.update(aieng_file="part.aieng", last_validation_ok=True)
    save_project(settings, project)
    pid = project["id"]
    package = project_dir(settings, pid) / "part.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        for member in (
            "manifest.json", "geometry/topology_map.json", "graph/feature_graph.json",
            "objects/interface_graph.json", "validation/completeness_report.json",
            "validation/evidence_report.json",
        ):
            archive.writestr(member, "{}")

    summary = package_summary(settings, pid)
    assert summary["summary_error"] is None
    assert summary["summary_mode"] == "zip_fallback"
    assert summary["validation"]["status"] == "degraded"
    assert summary["validation"]["report_ok"] is None
    messages = summary["validation"]["messages"]
    assert len(messages) == 1
    warning = messages[0]["text"]
    assert "No validation was performed during this inspection" in warning
    assert "aieng_validate" in warning and "validation_ok" in warning
    assert "missing" not in warning

    def fail(self, *, package_path):
        raise RuntimeError("unexpected provider failure")

    monkeypatch.setattr(Build123dPreviewProvider, "package_summary_snapshot", fail)
    assert "unexpected provider failure" in package_summary(settings, pid)["summary_error"]
    package.write_bytes(b"not a zip")
    summary = package_summary(settings, pid)
    assert "unexpected provider failure" in summary["summary_error"]
    assert "BadZipFile" in summary["summary_error"]
    assert summary["validation"]["report_ok"] is None


def test_archive_summary_exposes_invalid_manifest(tmp_path: Path) -> None:
    from app.agent_context import build_agent_context

    settings = _make_patch_settings(tmp_path)
    project = default_project("broken-manifest")
    project["aieng_file"] = "part.aieng"
    save_project(settings, project)
    pid = project["id"]
    with zipfile.ZipFile(project_dir(settings, pid) / "part.aieng", "w") as archive:
        archive.writestr("manifest.json", "{")

    assert "manifest.json" in package_summary(settings, pid)["summary_error"]
    assert "manifest.json" in build_agent_context(settings, pid)["package"]["summary_error"]


def test_package_summary_reports_file_metadata(tmp_path: Path) -> None:
    settings = _make_patch_settings(tmp_path)
    project = save_project(settings, default_project("summary-files"))
    project_id = project["id"]
    root = project_dir(settings, project_id)
    source = root / "source" / "part.step"
    package = root / "packages" / "part.aieng"
    viewer = root / "viewer" / "part.glb"
    source.parent.mkdir(parents=True, exist_ok=True)
    package.parent.mkdir(parents=True, exist_ok=True)
    viewer.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("STEP", encoding="utf-8")
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "summary-files"}))
    viewer.write_bytes(b"glb")
    project["source_step"] = "source/part.step"
    project["aieng_file"] = "packages/part.aieng"
    project["web_asset"] = "viewer/part.glb"
    project["web_asset_format"] = "glb"
    save_project(settings, project)

    summary = package_summary(settings, project_id)

    assert summary["files"]["source_step"]["exists"] is True
    assert summary["files"]["source_step"]["size"] == source.stat().st_size
    assert summary["files"]["aieng_file"]["exists"] is True
    assert summary["files"]["aieng_file"]["size"] == package.stat().st_size
    assert summary["files"]["web_asset"]["exists"] is True
    assert summary["files"]["web_asset"]["size"] == viewer.stat().st_size
    assert summary["viewer"]["asset_exists"] is True


def test_convert_asset_reports_unavailable_honestly_without_provider(monkeypatch, tmp_path: Path) -> None:
    from app.main import convert_asset
    from app.services import platform_logic

    settings = _make_patch_settings(tmp_path)
    monkeypatch.setattr(
        platform_logic,
        "_step_to_stl_via_build123d",
        lambda *_args, **_kwargs: {
            "status": "unavailable",
            "code": "build123d_missing",
            "message": "build123d not installed",
        },
    )
    write_json(settings.runtime_config_path, {
        "provider": "none",
        "aieng_root": str(settings.aieng_root),
        "topology_backend": "auto",
    })
    project = save_project(settings, default_project("no-preview-provider"))
    project_id = project["id"]
    step_path = project_dir(settings, project_id) / "source" / "simple.step"
    step_path.parent.mkdir(parents=True, exist_ok=True)
    step_path.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    project["source_step"] = "source/simple.step"
    save_project(settings, project)

    result = convert_asset(settings, project_id)
    saved = get_project(settings, project_id)

    assert result["status"] == "unavailable"
    assert result["viewer_url"] is None
    assert saved["web_asset"] is None
    assert saved["web_asset_format"] is None
    assert saved["status"] == "preview_unavailable"


def test_convert_asset_publishes_embedded_package_preview_without_provider(tmp_path: Path) -> None:
    from app.main import convert_asset

    settings = _make_patch_settings(tmp_path)
    write_json(settings.runtime_config_path, {
        "provider": "none",
        "aieng_root": str(settings.aieng_root),
        "topology_backend": "auto",
    })
    project = save_project(settings, default_project("package-preview"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "packages" / "package-preview.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    preview_bytes = b"solid preview\nendsolid preview\n"
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        archive.writestr("geometry/preview.stl", preview_bytes)
    project["aieng_file"] = "packages/package-preview.aieng"
    save_project(settings, project)

    result = convert_asset(settings, project_id)
    saved = get_project(settings, project_id)
    viewer_file = project_dir(settings, project_id) / "viewer" / "model.stl"

    assert result["status"] == "ok"
    assert result["asset_format"] == "stl"
    assert result["source"] == "package_preview"
    assert viewer_file.read_bytes() == preview_bytes
    assert saved["web_asset"] == "viewer/model.stl"
    assert saved["web_asset_format"] == "stl"
    assert saved["status"] == "viewer_ready_stl"


def test_aieng_convert_shape_ir_executes_and_publishes_glb(monkeypatch, tmp_path: Path) -> None:
    """aieng.convert can import Shape IR, execute generated source.py, and publish GLB."""
    from app.main import create_app, default_project, get_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("shape-ir"))
    project_id = project["id"]
    source_path = project_dir(settings, project_id) / "source" / "organic.shape_ir.json"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_text(json.dumps({
        "format_version": "0.1.0",
        "model_id": "organic",
        "parts": [
            {
                "id": "body",
                "kind": "rounded_box",
                "dimensions": [20, 12, 8],
                "radius": 2,
                "parameters": {"radius": 2},
            }
        ],
    }), encoding="utf-8")

    fake_topology = {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid", "name": "body", "bounding_box": [0, 0, 0, 20, 12, 8]},
            {
                "id": "face_001",
                "type": "face",
                "body_id": "body_001",
                "surface_type": "plane",
                "bounding_box": [0, 0, 8, 20, 12, 8],
                "area": 240,
                "normal": [0, 0, 1],
            },
        ],
    }

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {
            "name": "aieng.convert",
            "description": "convert shape ir",
            "input": {
                "project_id": pid,
                "sourcePath": str(source_path),
                "overwrite": True,
            },
        }
    ]
    try:
        monkeypatch.setattr(
            "app.cad_generation._execute_build123d_code",
            lambda *_args, **_kwargs: (b"ISO-10303-21;", b"solid\nendsolid\n", b"glTF\x02\x00\x00\x00", fake_topology, None),
        )
        resp = client.post("/api/runtime/runs", json={
            "message": "convert shape ir",
            "project_id": project_id,
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    output = run["tool_results"][0]["output"]
    assert output["ok"] is True
    assert output["source_type"] == "shape_ir"
    assert output["shape_ir_execution"]["status"] == "ok"
    assert output["preview"]["asset_format"] == "glb"

    saved = get_project(settings, project_id)
    assert saved["status"] == "viewer_ready_glb"
    assert saved["web_asset"] == "viewer/model.glb"
    viewer_file = project_dir(settings, project_id) / "viewer" / "model.glb"
    assert viewer_file.read_bytes().startswith(b"glTF")

    package_path = project_dir(settings, project_id) / saved["aieng_file"]
    with zipfile.ZipFile(package_path) as archive:
        names = set(archive.namelist())
        assert "geometry/shape_ir.json" in names
        assert "geometry/source.py" in names
        assert "geometry/generated.step" in names
        assert "geometry/preview.glb" in names


def test_runtime_snapshot_names_a_saved_provider_that_no_longer_exists(tmp_path: Path) -> None:
    """A config saved while FreeCAD was a provider must say so, not just stop previewing."""
    from app.main import runtime_config_snapshot

    settings = _make_patch_settings(tmp_path)
    write_json(settings.runtime_config_path, {"provider": "freecad", "aieng_root": str(tmp_path)})
    snapshot = runtime_config_snapshot(settings)

    assert snapshot["probe"]["ready"] is False
    assert "'freecad' is not available" in snapshot["probe"]["issues"][0]
    assert "build123d" in snapshot["probe"]["issues"][0]


def test_runtime_snapshot_probe_uses_frontend_compatible_fields(tmp_path: Path) -> None:
    from app.main import runtime_config_snapshot

    settings = _make_patch_settings(tmp_path)
    snapshot = runtime_config_snapshot(settings)

    assert snapshot["config"]["provider"] == "build123d"
    assert snapshot["probe"]["provider"] == "build123d"
    assert isinstance(snapshot["probe"]["ready"], bool)
    assert snapshot["probe"]["topology_backend_requested"] == "auto"
    assert snapshot["probe"]["topology_backend_resolved"] in {"mock", "occ"}
    assert isinstance(snapshot["probe"]["build123d_available"], bool)
    assert isinstance(snapshot["probe"]["issues"], list)


def test_aieng_convert_bridge_exception_produces_tool_failed(monkeypatch, tmp_path: Path) -> None:
    """aieng.convert propagates bridge RuntimeError as tool_failed."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("convert-fail"))
    project_id = project["id"]
    step_path = project_dir(settings, project_id) / "source" / "fail.step"
    step_path.parent.mkdir(parents=True, exist_ok=True)
    step_path.write_text("dummy")
    project["source_step"] = "source/fail.step"
    save_project(settings, project)

    def _fail(*a, **kw):
        raise Exception("converter exploded")

    monkeypatch.setattr("app.aieng_bridge.convert_source_to_package", _fail)

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.convert", "description": "convert", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "convert step to aieng",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "failed"
    event_types = [e["type"] for e in data["events"]]
    assert "tool_failed" in event_types
    assert "run_failed" in event_types
    failed_event = next(e for e in data["events"] if e["type"] == "tool_failed")
    assert failed_event["payload"]["code"] == "tool_execution_error"
    assert failed_event["payload"]["diagnostic"]["remediation"]
    assert data["tool_errors"][0]["details"]["code"] == "tool_execution_error"


def test_runtime_plan_selects_convert_intent(tmp_path: Path) -> None:
    from app.runtime import build_plan
    for msg in ["convert step to aieng", "convert fcstd file", "import step to aieng"]:
        plan = build_plan(msg, None)
        assert len(plan) == 1, f"Expected 1 step for {msg!r}, got {plan!r}"
        assert plan[0]["name"] == "aieng.convert"


def test_aieng_write_completeness_report_success(tmp_path: Path) -> None:
    """aieng.write_completeness_report creates validation/completeness_report.json."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("completeness"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "completeness.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "completeness.aieng"
    save_project(settings, project)

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.write_completeness_report", "description": "completeness", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "write completeness report",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert any(a["path"] == "validation/completeness_report.json" for a in result["artifacts"])


def test_aieng_write_completeness_report_missing_package_returns_error(tmp_path: Path) -> None:
    """aieng.write_completeness_report returns error when package is missing."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("completeness-missing"))
    project_id = project["id"]

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.write_completeness_report", "description": "completeness", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "write completeness report",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "missing_package_path"


def test_aieng_update_validation_status_success(tmp_path: Path) -> None:
    """aieng.update_validation_status creates validation/status.yaml."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("validation-status"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "validation_status.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "validation_status.aieng"
    save_project(settings, project)

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.update_validation_status", "description": "validation status", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "update validation status",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert any(a["path"] == "validation/status.yaml" for a in result["artifacts"])


def test_aieng_update_validation_status_missing_package_returns_error(tmp_path: Path) -> None:
    """aieng.update_validation_status returns error when package is missing."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("validation-missing"))
    project_id = project["id"]

    original_build = _rt.build_plan
    _rt.build_plan = lambda msg, pid: [
        {"name": "aieng.update_validation_status", "description": "validation status", "input": {"project_id": pid}}
    ]
    try:
        resp = client.post("/api/runtime/runs", json={
            "message": "update validation status",
            "project_id": project_id,
            "tool_input": {"project_id": project_id},
        })
    finally:
        _rt.build_plan = original_build

    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "missing_package_path"


def test_runtime_plan_selects_completeness_intent(tmp_path: Path) -> None:
    from app.runtime import build_plan
    for msg in ["write completeness report", "missingness report", "what is missing"]:
        plan = build_plan(msg, None)
        names = [s["name"] for s in plan]
        assert "aieng.write_completeness_report" in names, f"Expected aieng.write_completeness_report in plan for {msg!r}, got {names!r}"


def test_runtime_plan_selects_validation_status_intent(tmp_path: Path) -> None:
    from app.runtime import build_plan
    for msg in ["write validation status", "update validation status yaml"]:
        plan = build_plan(msg, None)
        names = [s["name"] for s in plan]
        assert "aieng.update_validation_status" in names, f"Expected aieng.update_validation_status in plan for {msg!r}, got {names!r}"


def test_aieng_write_evidence_scaffold_success(tmp_path: Path) -> None:
    """aieng.write_evidence_scaffold creates evidence_index.json without advancing claims."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("scaffold"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "scaffold.aieng"
    _make_setup_package(pkg_path)
    project["aieng_file"] = "scaffold.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "write evidence scaffold",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert any(a["path"] == "results/evidence_index.json" for a in result["artifacts"])
    assert not any(a["path"] == "results/claim_map.json" for a in result["artifacts"])

    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "results/evidence_index.json" in zf.namelist()
        assert "results/claim_map.json" not in zf.namelist()
        assert "ai/claim_map.json" not in zf.namelist()


def test_aieng_write_evidence_scaffold_missing_package_returns_error(tmp_path: Path) -> None:
    """aieng.write_evidence_scaffold returns error when package is missing."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("scaffold-missing"))
    project_id = project["id"]

    resp = client.post("/api/runtime/runs", json={
        "message": "write evidence scaffold",
        "project_id": project_id,
        "tool_input": {"project_id": project_id},
    })
    assert resp.status_code == 200
    result = resp.json()["tool_results"][0]["output"]
    assert result["ok"] is False
    assert result["code"] == "missing_package_path"


# ---------------------------------------------------------------------------
# cae.import_solver_evidence auto-scaffold
# ---------------------------------------------------------------------------

def test_cae_import_solver_evidence_auto_scaffold_when_missing(tmp_path: Path) -> None:
    """cae.import_solver_evidence auto-creates scaffold when it is missing."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("solver-ev-auto"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver-ev-auto.aieng"
    # Use _make_setup_package which does NOT include evidence scaffold
    _make_setup_package(pkg_path)
    project["aieng_file"] = "solver-ev-auto.aieng"
    save_project(settings, project)

    result_file = tmp_path / "job.dat"
    result_file.write_text(
        "max von Mises stress = 250.0 MPa\n"
        "maximum displacement = 1.23 mm\n",
        encoding="utf-8",
    )

    resp = client.post("/api/runtime/runs", json={
        "message": "import solver evidence",
        "project_id": project_id,
        "tool_input": {
            "project_id": project_id,
            "result_file": str(result_file),
            "result_format": "calculix_dat",
            "producer_tool": "calculix",
        },
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed"
    result = run["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result.get("scaffold_created") is True
    assert any("auto-created" in w for w in result.get("warnings", []))
    assert any(a["path"] == "results/evidence_index.json" for a in result["artifacts"])
