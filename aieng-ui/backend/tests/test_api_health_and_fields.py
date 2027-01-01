"""Health, registry identity, BOM and result-field descriptor endpoints."""

import csv
import io
import json
import math
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app import runtime as _rt
from app.main import (
    Settings,
    app,
    create_app,
    default_project,
    project_dir,
    save_project,
    summarize_cae_payload,
)

from _api_support import (
    _make_patch_settings,
    _make_test_frd_with_coords,
    _make_test_multistep_frd_with_coords,
)


def _wait_for_autopilot_status(
    client: TestClient,
    run_id: str,
    statuses: set[str],
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    last: dict[str, Any] | None = None
    while time.time() < deadline:
        response = client.get(f"/api/agent/autopilot/runs/{run_id}")
        assert response.status_code == 200
        last = response.json()
        if last.get("status") in statuses:
            return last
        time.sleep(0.05)
    assert last is not None
    raise AssertionError(f"Autopilot run {run_id} did not reach {statuses}; last={last}")


def test_health_endpoint() -> None:
    client = TestClient(app)
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert isinstance(data["pid"], int)
    assert data["python_executable"]
    assert data["runtime_tool_count"] >= 0
    # Registry identity for stale-session detection (#29).
    assert data["registry_hash"].startswith("sha256:")


def test_health_registry_hash_matches_runtime_identity() -> None:
    """The health endpoint's registry_hash mirrors runtime.registry_identity()."""
    from app import runtime as _rt

    client = TestClient(app)
    data = client.get("/api/health").json()
    identity = _rt.registry_identity()
    assert data["registry_hash"] == identity["registry_hash"]
    assert data["runtime_tool_count"] == identity["tool_count"]


def test_registry_identity_is_deterministic_and_drift_sensitive() -> None:
    """The registry hash is stable across calls and changes when the tool set
    changes — the signal a long-lived MCP session uses to detect a stale registry.
    """
    from app import runtime as _rt

    first = _rt.registry_identity()
    second = _rt.registry_identity()
    assert first == second
    assert first["tool_count"] == len(_rt.registered_tool_names())

    sentinel = "test.stale_registry_probe"
    _rt.register_tool(sentinel, lambda inp, ctx: {"status": "ok"}, description="probe")
    try:
        changed = _rt.registry_identity()
        assert changed["tool_count"] == first["tool_count"] + 1
        assert changed["registry_hash"] != first["registry_hash"]
    finally:
        _rt._REGISTRY.pop(sentinel, None)
    # Removing the probe restores the original identity.
    assert _rt.registry_identity() == first


def test_field_descriptor_endpoint_returns_synthetic_contract(tmp_path: Path) -> None:
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    project = save_project(settings, default_project("field-test"))
    client = TestClient(create_app(settings))

    response = client.get(f"/api/projects/{project['id']}/fields/stress")
    assert response.status_code == 200
    data = response.json()
    assert data["field_name"] == "stress"
    assert data["project_id"] == project["id"]
    assert data["format"] == "vertex_synthetic"
    assert data["basis"] == "y_normalized"
    assert data["min_value"] == 0.0
    assert data["max_value"] == 250.0
    assert data["unit"] == "MPa"
    assert data["colormap"] == "thermal"
    assert data["source"] == "synthetic_mock"

    disp = client.get(f"/api/projects/{project['id']}/fields/displacement")
    assert disp.status_code == 200
    d = disp.json()
    assert d["field_name"] == "displacement"
    assert d["max_value"] == 5.0
    assert d["colormap"] == "coolwarm"

    unknown = client.get(f"/api/projects/{project['id']}/fields/temperature")
    assert unknown.status_code == 200
    u = unknown.json()
    assert u["field_name"] == "temperature"
    assert u["format"] == "vertex_synthetic"

    missing = client.get("/api/projects/nonexistent123456/fields/stress")
    assert missing.status_code == 404


def test_bom_endpoint_returns_frontend_payload(tmp_path: Path) -> None:
    """GET /api/projects/{id}/bom returns the camelCase BOMData the BOM panel expects."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("bom-ep"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "bom.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    feature_graph = {
        "format_version": "0.1.0",
        "features": [
            {"id": "b1", "type": "standard_part", "name": "bolt_M6", "canonical_type": "screw",
             "designation": "M6-1", "source_library": "bd_warehouse", "parameters": {}},
            {"id": "p1", "type": "named_part", "name": "base_plate", "parameters": {"material": "Al6061-T6"}},
        ],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "bom-ep", "resources": {}}))
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))
    project["aieng_file"] = "bom.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/bom")
    assert resp.status_code == 200
    data = resp.json()
    assert data["projectId"] == project_id
    assert data["totalCount"] == 2
    assert data["standardPartCount"] == 1
    assert data["customPartCount"] == 1
    assert {i["name"] for i in data["items"]} >= {"bolt_M6", "base_plate"}
    assert "generatedAt" in data
    bolt = next(i for i in data["items"] if i["name"] == "bolt_M6")
    assert bolt["isStandardPart"] is True
    assert bolt["standardPartType"] == "screw"

    csv_resp = client.get(f"/api/projects/{project_id}/bom?format=csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(csv_resp.text.splitlines()))
    assert rows
    assert set(rows[0]) == {
        "line_no", "part_name", "part_type", "material", "quantity",
        "standard_part", "canonical_type", "designation", "source_library",
        "size_mm", "volume_mm3", "unit_weight_kg",
        "profile", "cut_length_mm", "end_angles_off_square", "short_side_mm",
    }
    bolt_row = next(r for r in rows if r["part_name"] == "bolt_M6")
    assert bolt_row["standard_part"] == "true"
    assert bolt_row["canonical_type"] == "screw"
    assert bolt_row["designation"] == "M6-1"

    json_resp = client.get(f"/api/projects/{project_id}/bom?format=json")
    assert json_resp.status_code == 200
    export = json_resp.json()
    assert export["total_parts"] == 2
    assert any(r["part_name"] == "base_plate" for r in export["bill_of_materials"])

    xlsx_resp = client.get(f"/api/projects/{project_id}/bom?format=xlsx")
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert xlsx_resp.headers["content-disposition"].endswith(f'bom-{project_id}.xlsx"')
    assert xlsx_resp.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(xlsx_resp.content)) as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()

    bad_resp = client.get(f"/api/projects/{project_id}/bom?format=xml")
    assert bad_resp.status_code == 400


def test_bom_endpoint_404_when_package_missing(tmp_path: Path) -> None:
    """GET /bom returns 404 when the project has no .aieng package."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("bom-empty"))

    resp = client.get(f"/api/projects/{project['id']}/bom")
    assert resp.status_code == 404


def test_field_descriptor_returns_vtu_data_when_no_frd(tmp_path: Path) -> None:
    """GET /fields/{name} serves an external VTU result when no FRD is present (#279)."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("vtu-field"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "vtu-field.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    vtu = (
        '<?xml version="1.0"?>\n'
        '<VTKFile type="UnstructuredGrid" version="0.1">\n'
        '  <UnstructuredGrid><Piece NumberOfPoints="3" NumberOfCells="0">\n'
        '    <Points><DataArray NumberOfComponents="3" format="ascii">'
        "0 0 0 1 0 0 0 1 0</DataArray></Points>\n"
        '    <PointData><DataArray Name="von_mises" format="ascii">'
        "100 150 250</DataArray></PointData>\n"
        "  </Piece></UnstructuredGrid>\n</VTKFile>\n"
    )
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "vtu-field", "resources": {}}))
        zf.writestr("simulation/result.vtu", vtu)
        zf.writestr("results/computed_metrics.json", json.dumps({
            "metrics_source": {"run_id": "external", "source_files": ["simulation/result.vtu"]},
        }))
    project["aieng_file"] = "vtu-field.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/fields/von_mises")
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "vtu"
    assert data["basis"] == "vtu_point_data"
    assert data["values"] == [100.0, 150.0, 250.0]
    assert data["min_value"] == 100.0
    assert data["max_value"] == 250.0
    assert len(data["node_coords"]) == 3
    assert data["credibility"]["tier"] == "unverified"
    assert data["credibility"]["signals"]["solver_executed"] is False
    assert data["credibility"]["signals"]["is_solver_evidence"] is True


def test_field_descriptor_stale_external_until_native_solve(tmp_path: Path) -> None:
    from app.external_study import STAMP, SUMMARY, study_stamp

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = default_project("external")
    project["aieng_file"] = "part.aieng"
    save_project(settings, project)
    package = project_dir(settings, project["id"]) / project["aieng_file"]
    url = f"/api/projects/{project['id']}/fields/von_mises"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(SUMMARY, '{"source":"text-to-cad"}')
        archive.writestr(STAMP, study_stamp(archive))
        archive.writestr("geometry/generated.step", "edited")
    response = client.get(url)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "stale_external_study"

    frd = _make_test_frd_with_coords({1: (0, 0, 0)}, stress_nodes={1: [25, 0, 0, 0, 0, 0]})
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("simulation/runs/run_001/outputs/result.frd", frd)
    response = client.get(url)
    assert response.status_code == 200
    assert response.json()["source"] == "frd"
    assert response.json()["values"] == [25.0]


def test_field_descriptor_returns_real_frd_data(tmp_path: Path) -> None:
    """GET /fields/{name} returns real FRD data when result.frd exists in package."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-field"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-test.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    # Build an FRD with coordinates + stress field
    coords = {
        1: (0.0, 0.0, 0.0),
        2: (10.0, 0.0, 0.0),
        3: (10.0, 1.0, 0.0),
        4: (0.0, 1.0, 0.0),
        5: (0.0, 0.0, 1.0),
        6: (10.0, 0.0, 1.0),
        7: (10.0, 1.0, 1.0),
        8: (0.0, 1.0, 1.0),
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
    }
    frd_text = _make_test_frd_with_coords(coords, stress_nodes=stress)

    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "field-test", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", frd_text)

    project["aieng_file"] = "field-test.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/fields/stress")
    assert resp.status_code == 200
    data = resp.json()
    assert data["format"] == "vertex_json"
    assert data["basis"] == "frd_nearest_node"
    assert data["source"] == "frd"
    assert data["unit"] == "MPa"
    assert isinstance(data["values"], list)
    assert len(data["values"]) == 8
    assert isinstance(data["node_coords"], list)
    assert len(data["node_coords"]) == 8
    assert data["min_value"] == 10.0
    assert data["max_value"] == 220.0


_EARLY_FRD = "simulation/runs/alpha/outputs/result.frd"
_LATE_FRD = "simulation/runs/zulu/outputs/result.frd"


@pytest.mark.parametrize(("source", "expected"), [
    ({"run_id": "alpha", "source_files": [_EARLY_FRD]}, 3),
    ({"run_id": "alpha"}, 3),
    ({"source_files": [_EARLY_FRD]}, 3),
    ({"source_files": ["C:/Temp/solver_input.frd"]}, 9),
    ({"source_files": []}, 9),
    ({"run_id": "missing"}, None),
    ({"source_files": ["simulation/runs/missing/outputs/result.frd"]}, None),
    ({"run_id": "alpha", "source_files": [_LATE_FRD]}, None),
    ({"source_files": [_EARLY_FRD, _LATE_FRD]}, None),
])
def test_field_descriptor_matches_metrics_provenance(tmp_path: Path, source: dict, expected: int | None) -> None:
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("field-source"))
    project["aieng_file"] = "runs.aieng"
    save_project(settings, project)
    pkg = project_dir(settings, project["id"]) / project["aieng_file"]
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("results/computed_metrics.json", json.dumps({"metrics_source": source}))
        for path, value in [(_EARLY_FRD, 3), (_LATE_FRD, 9)]:
            zf.writestr(path, _make_test_frd_with_coords({1: (0, 0, 0)}, {1: (value, 0, 0)}))

    url = f"/api/projects/{project['id']}"
    response = client.get(f"{url}/fields/displacement")
    if expected is None:
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "invalid_frd_provenance"
        assert client.get(f"{url}/cae-result-fields").json()["frd_source"] is None
    else:
        assert response.status_code == 200
        assert response.json()["values"] == [expected]
        summary = client.get(f"{url}/cae-result-fields/displacement").json()
        assert summary["source"]["frd_path"] == (_EARLY_FRD if expected == 3 else _LATE_FRD)


def test_field_descriptor_rejects_binary_frd_instead_of_synthetic_fallback(tmp_path: Path) -> None:
    """A present but unsupported FRD must not be hidden behind synthetic fields."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("binary-frd-field"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "binary-frd.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "binary-frd-field", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", b"FRD\x00binary payload")
        zf.writestr(_LATE_FRD, _make_test_frd_with_coords({1: (0, 0, 0)}))
        zf.writestr("results/computed_metrics.json", json.dumps({"metrics_source": {"run_id": "run_001"}}))
    project["aieng_file"] = "binary-frd.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/fields/stress")

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "unsupported_frd_format"
    assert detail["source"] == "frd"
    assert "binary or non-UTF-8 FRD files are unsupported" in detail["message"]


def test_result_field_list_does_not_infer_fields_from_binary_frd(tmp_path: Path) -> None:
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("binary-frd-list"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "binary-list.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "binary-frd-list", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", b"FRD\x00binary payload")
    project["aieng_file"] = "binary-list.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields")

    assert resp.status_code == 200
    data = resp.json()
    assert data["available_fields"] == []
    assert data["frd_source"] == "simulation/runs/run_001/outputs/result.frd"
    assert any("binary or non-UTF-8 FRD files are unsupported" in warning for warning in data["warnings"])


def test_result_field_summary_rejects_binary_frd_without_computed_metrics(tmp_path: Path) -> None:
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("binary-frd-summary"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "binary-summary.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "binary-frd-summary", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", b"FRD\x00binary payload")
    project["aieng_file"] = "binary-summary.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields/stress")

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "unsupported_frd_format"
    assert detail["field_name"] == "stress"


def test_field_descriptor_load_case_switching(tmp_path: Path) -> None:
    """GET /fields/{name}?load_case_id=... selects the matching FRD step."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-field-multistep"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "multistep.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    coords = {
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (1.0, 1.0, 0.0),
        4: (0.0, 1.0, 0.0),
    }
    steps = [
        {"stress": {i: [float(i * 10), 0.0, 0.0, 0.0, 0.0, 0.0] for i in coords}},
        {"stress": {i: [float(90 + i * 10), 0.0, 0.0, 0.0, 0.0, 0.0] for i in coords}},
    ]
    frd_text = _make_test_multistep_frd_with_coords(coords, steps=steps)

    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "multistep", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", frd_text)

    project["aieng_file"] = "multistep.aieng"
    save_project(settings, project)

    resp1 = client.get(f"/api/projects/{project_id}/fields/stress")
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["source"] == "frd"
    assert data1["load_case_id"] == "load_case_001"
    assert data1["min_value"] == 10.0
    assert data1["max_value"] == 40.0

    resp2 = client.get(f"/api/projects/{project_id}/fields/stress?load_case_id=load_case_002")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["source"] == "frd"
    assert data2["load_case_id"] == "load_case_002"
    assert data2["min_value"] == 100.0
    assert data2["max_value"] == 130.0


def test_field_descriptor_returns_displacement_vectors(tmp_path: Path) -> None:
    """GET /fields/{name} returns per-node displacement vectors for DISP-sourced fields."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-disp-vectors"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "disp-test.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    coords = {
        1: (0.0, 0.0, 0.0),
        2: (10.0, 0.0, 0.0),
        3: (10.0, 1.0, 0.0),
        4: (0.0, 1.0, 0.0),
    }
    disp = {
        1: [0.1, 0.2, 0.3],
        2: [0.4, 0.5, 0.6],
        3: [0.7, 0.8, 0.9],
        4: [1.0, 1.1, 1.2],
    }
    frd_text = _make_test_frd_with_coords(coords, disp_nodes=disp)

    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "disp-test", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", frd_text)

    project["aieng_file"] = "disp-test.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/fields/disp_magnitude")
    assert resp.status_code == 200
    data = resp.json()
    assert data["format"] == "vertex_json"
    assert data["source"] == "frd"
    assert data["unit"] == "mm"
    assert len(data["values"]) == 4
    # Displacement-sourced fields must carry per-node vectors for deformed-shape rendering.
    assert "vectors" in data
    assert len(data["vectors"]) == 4
    assert data["vectors"][0] == [0.1, 0.2, 0.3]
    # Magnitude matches the vector length.
    assert data["values"][0] == pytest.approx(math.sqrt(0.1**2 + 0.2**2 + 0.3**2))

    # Per-component fields also carry vectors.
    ux = client.get(f"/api/projects/{project_id}/fields/ux").json()
    assert "vectors" in ux
    assert ux["vectors"][1] == [0.4, 0.5, 0.6]
    assert ux["values"][1] == pytest.approx(0.4)

    # Stress fields do not fabricate displacement vectors.
    stress = client.get(f"/api/projects/{project_id}/fields/stress").json()
    assert stress["format"] == "vertex_synthetic"
    assert stress.get("vectors") is None


def test_field_descriptor_serves_derived_fields_and_safety_factor(tmp_path: Path) -> None:
    """GET /fields/{name} serves derived fields (von_mises, components, principal)
    and a safety-factor field when the material yield is resolvable."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-derived"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "derived-test.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    coords = {i: (float(i), 0.0, 0.0) for i in range(1, 9)}
    # Uniaxial stress (only Sxx) → von Mises == Sxx == S1; min 10, max 220.
    stress = {i: [v, 0.0, 0.0, 0.0, 0.0, 0.0] for i, v in zip(range(1, 9), [10, 20, 30, 40, 50, 200, 210, 220])}
    frd_text = _make_test_frd_with_coords(coords, stress_nodes=stress)

    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "derived-test", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", frd_text)
        zf.writestr("simulation/setup.yaml", "material_name: Steel-316L\n")

    project["aieng_file"] = "derived-test.aieng"
    save_project(settings, project)

    def _field(name: str) -> dict:
        r = client.get(f"/api/projects/{project_id}/fields/{name}")
        assert r.status_code == 200, name
        return r.json()

    # von Mises / Sxx / S1 all equal the uniaxial Sxx field.
    for name in ("von_mises", "sxx", "s1"):
        d = _field(name)
        assert d["source"] == "frd", name
        assert d["unit"] == "MPa"
        assert d["min_value"] == 10.0 and d["max_value"] == 220.0, name

    # Safety factor = yield(290 for Steel-316L) / von Mises; min SF at the peak stress.
    sf = _field("safety_factor")
    assert sf["source"] == "frd"
    assert sf["unit"] == ""
    assert sf["min_value"] == pytest.approx(290.0 / 220.0, rel=1e-3)
    assert sf["max_value"] == pytest.approx(290.0 / 10.0, rel=1e-3)


def test_field_descriptor_derived_fields_differ_for_a_biaxial_state(tmp_path: Path) -> None:
    """sxx, s1 and von_mises are distinct derivations, not aliases of one field.

    Plane stress sxx=-100, syy=50 MPa: principal stresses 50, 0, -100, so
    s1 = 50 and von Mises = sqrt(50^2 + 100^2 + 50*100) = sqrt(17500).
    """
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("frd-biaxial"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "biaxial.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    coords = {i: (float(i), 0.0, 0.0) for i in range(1, 5)}
    stress = {i: [-100.0, 50.0, 0.0, 0.0, 0.0, 0.0] for i in range(1, 5)}
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "biaxial", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", _make_test_frd_with_coords(coords, stress_nodes=stress))
    project["aieng_file"] = "biaxial.aieng"
    save_project(settings, project)

    expected = {"sxx": -100.0, "s1": 50.0, "von_mises": math.sqrt(17500.0)}
    for name, value in expected.items():
        r = client.get(f"/api/projects/{project_id}/fields/{name}")
        assert r.status_code == 200, name
        d = r.json()
        assert d["source"] == "frd", name
        assert d["max_value"] == pytest.approx(value, abs=1e-6), name
        assert d["min_value"] == pytest.approx(value, abs=1e-6), name


def test_field_descriptor_safety_factor_unavailable_without_material(tmp_path: Path) -> None:
    """Without a resolvable material yield, safety_factor falls back to synthetic
    (honest: the field is not fabricated from FRD)."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("frd-nosf"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "nosf.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    coords = {i: (float(i), 0.0, 0.0) for i in range(1, 9)}
    stress = {i: [float(10 * i), 0.0, 0.0, 0.0, 0.0, 0.0] for i in range(1, 9)}
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "nosf", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", _make_test_frd_with_coords(coords, stress_nodes=stress))
        # no setup.yaml → no material yield
    project["aieng_file"] = "nosf.aieng"
    save_project(settings, project)

    sf = client.get(f"/api/projects/{project_id}/fields/safety_factor").json()
    assert sf["source"] == "synthetic_mock"  # not fabricated from FRD


def test_resolve_material_yield_reads_setup_without_enumerating_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.platform_logic import _resolve_material_yield

    pkg_path = tmp_path / "material-yield.aieng"
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "simulation/setup.yaml",
            yaml.safe_dump({"material": {"name": "custom", "yield_strength_mpa": 345.0}}),
        )

    def fail_namelist(self):
        raise AssertionError("namelist should not be needed for direct setup reads")

    monkeypatch.setattr(zipfile.ZipFile, "namelist", fail_namelist)

    assert _resolve_material_yield(pkg_path) == 345.0


def test_field_descriptor_fallback_to_synthetic_when_no_frd(tmp_path: Path) -> None:
    """GET /fields/{name} falls back to synthetic when package has no FRD."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("no-frd"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "no-frd.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "no-frd", "resources": {}}))

    project["aieng_file"] = "no-frd.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/fields/stress")
    assert resp.status_code == 200
    data = resp.json()
    assert data["format"] == "vertex_synthetic"
    assert data["basis"] == "y_normalized"
    assert data["source"] == "synthetic_mock"


def test_field_descriptor_all_selectable_fields_have_metadata(tmp_path: Path) -> None:
    """GET /fields/{name} returns honest synthetic metadata for every selectable field."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("field-metadata"))
    project_id = project["id"]

    expected: dict[str, dict[str, Any]] = {
        # stress scalar fields
        "von_mises": {"unit": "MPa", "colormap": "thermal"},
        "stress": {"unit": "MPa", "colormap": "thermal"},
        "sxx": {"unit": "MPa", "colormap": "coolwarm"},
        "syy": {"unit": "MPa", "colormap": "coolwarm"},
        "szz": {"unit": "MPa", "colormap": "coolwarm"},
        "sxy": {"unit": "MPa", "colormap": "coolwarm"},
        "sxz": {"unit": "MPa", "colormap": "coolwarm"},
        "syz": {"unit": "MPa", "colormap": "coolwarm"},
        # principal / equivalent stress fields
        "s1": {"unit": "MPa", "colormap": "thermal"},
        "s2": {"unit": "MPa", "colormap": "thermal"},
        "s3": {"unit": "MPa", "colormap": "thermal"},
        "tresca": {"unit": "MPa", "colormap": "thermal"},
        "max_shear": {"unit": "MPa", "colormap": "thermal"},
        # displacement fields
        "disp_magnitude": {"unit": "mm", "colormap": "coolwarm"},
        "displacement": {"unit": "mm", "colormap": "coolwarm"},
        "ux": {"unit": "mm", "colormap": "coolwarm"},
        "uy": {"unit": "mm", "colormap": "coolwarm"},
        "uz": {"unit": "mm", "colormap": "coolwarm"},
        # safety factor
        "safety_factor": {"unit": "", "colormap": "thermal"},
    }

    for name, meta in expected.items():
        resp = client.get(f"/api/projects/{project_id}/fields/{name}")
        assert resp.status_code == 200, name
        data = resp.json()
        assert data["field_name"] == name, name
        assert data["format"] == "vertex_synthetic", name
        assert data["source"] == "synthetic_mock", name
        assert data["unit"] == meta["unit"], name
        assert data["colormap"] == meta["colormap"], name
        assert data["credibility"]["tier"] == "unverified", name
        assert data["credibility"]["rank"] == 0, name


def _make_selectable_fields_package(pkg_path: Path) -> None:
    """Create a package with FRD stress + displacement data and a known material."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    coords = {i: (float(i), 0.0, 0.0) for i in range(1, 9)}
    # Uniaxial tension varying along X: Sxx = 10*i; von Mises == Sxx.
    stress = {i: [10.0 * i, 0.0, 0.0, 0.0, 0.0, 0.0] for i in range(1, 9)}
    # Linear displacement along X, Y, Z so all component fields are non-constant.
    disp = {i: [0.1 * i, 0.05 * i, 0.02 * i] for i in range(1, 9)}
    frd_text = _make_test_frd_with_coords(coords, disp_nodes=disp, stress_nodes=stress)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "selectable-fields", "resources": {}}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", frd_text)
        zf.writestr("simulation/setup.yaml", "material_name: Steel-316L\n")


def test_list_cae_result_fields_includes_all_selectable_fields(tmp_path: Path) -> None:
    """GET /cae-result-fields lists every selectable field when an FRD is present."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("fields-list-all"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fields-list-all.aieng"
    _make_selectable_fields_package(pkg_path)
    project["aieng_file"] = "fields-list-all.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields")
    assert resp.status_code == 200
    data = resp.json()
    available = {f["field_name"] for f in data["available_fields"]}

    canonical_fields = {
        "von_mises", "sxx", "syy", "szz", "sxy", "sxz", "syz",
        "s1", "s2", "s3", "tresca", "max_shear",
        "disp_magnitude", "ux", "uy", "uz",
        "safety_factor",
    }
    missing = canonical_fields - available
    assert not missing, f"Missing selectable fields: {missing}"


def test_get_cae_result_field_summary_supports_all_selectable_fields(tmp_path: Path) -> None:
    """GET /cae-result-fields/{name} returns FRD stats for every selectable field."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("fields-summ-all"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fields-summ-all.aieng"
    _make_selectable_fields_package(pkg_path)
    project["aieng_file"] = "fields-summ-all.aieng"
    save_project(settings, project)

    canonical_fields = [
        "von_mises", "sxx", "syy", "szz", "sxy", "sxz", "syz",
        "s1", "s2", "s3", "tresca", "max_shear",
        "disp_magnitude", "ux", "uy", "uz",
        "safety_factor",
    ]
    for name in canonical_fields:
        resp = client.get(f"/api/projects/{project_id}/cae-result-fields/{name}")
        assert resp.status_code == 200, name
        data = resp.json()
        assert data["field_name"] == name, name
        assert data["source"]["source_type"] == "frd", name
        stats = data["stats"]
        assert stats["node_count"] == 8, name
        assert stats["values_finite"] is True, name
        assert stats["max_value"] >= stats["min_value"], name


def test_package_summary_advertises_all_solver_fields(tmp_path: Path) -> None:
    """The project summary's cae.solver_fields includes every selectable field."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("fields-summary-all"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fields-summary-all.aieng"
    _make_selectable_fields_package(pkg_path)
    project["aieng_file"] = "fields-summary-all.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}")
    assert resp.status_code == 200
    data = resp.json()
    solver_fields = {f["field_name"] for f in data["cae"]["solver_fields"]}

    canonical_fields = {
        "von_mises", "sxx", "syy", "szz", "sxy", "sxz", "syz",
        "s1", "s2", "s3", "tresca", "max_shear",
        "disp_magnitude", "ux", "uy", "uz",
        "safety_factor",
    }
    missing = canonical_fields - solver_fields
    assert not missing, f"Missing solver_fields: {missing}"


def test_cae_artifacts_endpoint_returns_detection_result(monkeypatch, tmp_path: Path) -> None:
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    project = save_project(settings, default_project("cae-test"))
    pkg_dir = project_dir(settings, project["id"]) / "packages"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    pkg_path = pkg_dir / "test.aieng"
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test"}))
    project["aieng_file"] = "packages/test.aieng"
    save_project(settings, project)

    fake_result = {
        "mode": "cae_setup",
        "artifacts": {"graph/constraints.json": True, "simulation/mesh/model.vtu": False},
        "has_cae_setup": True,
        "has_mesh": False,
        "has_solver_settings": False,
        "has_results": False,
        "has_fields": False,
        "has_validation": False,
        "detected_count": 1,
        "total_count": 15,
    }
    monkeypatch.setattr("app.main._detect_cae_artifacts", lambda _s, _p: fake_result)

    client = TestClient(create_app(settings))
    response = client.get(f"/api/projects/{project['id']}/cae-artifacts")
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "cae_setup"
    assert data["has_cae_setup"] is True
    assert data["artifacts"]["graph/constraints.json"] is True
    assert data["artifacts"]["simulation/mesh/model.vtu"] is False


def test_cae_artifacts_endpoint_404_when_no_package(monkeypatch, tmp_path: Path) -> None:
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    project = save_project(settings, default_project("cae-test"))
    client = TestClient(create_app(settings))
    response = client.get(f"/api/projects/{project['id']}/cae-artifacts")
    assert response.status_code == 404


def test_cae_result_summary_endpoint_returns_summary(monkeypatch, tmp_path: Path) -> None:
    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    project = save_project(settings, default_project("cae-test"))
    pkg_dir = project_dir(settings, project["id"]) / "packages"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    pkg_path = pkg_dir / "test.aieng"
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test"}))
    project["aieng_file"] = "packages/test.aieng"
    save_project(settings, project)

    fake_result = {
        "schema_version": "0.1",
        "summary_type": "cae_postprocessing",
        "status": {"mode": "cad_only", "warnings": []},
        "computed_values": {"extrema_computed": False, "max_displacement": None, "max_von_mises_stress": None, "minimum_safety_factor": None},
        "llm_summary": {"one_line": "CAD-only package; no CAE artifacts detected.", "key_findings": [], "risks": [], "recommended_next_actions": [], "limitations": []},
    }
    monkeypatch.setattr("app.main._generate_cae_result_summary", lambda _s, _p: fake_result)

    client = TestClient(create_app(settings))
    response = client.get(f"/api/projects/{project['id']}/cae-result-summary")
    assert response.status_code == 200
    data = response.json()
    assert data["schema_version"] == "0.1"
    assert data["status"]["mode"] == "cad_only"


def test_summarize_cae_payload_does_not_include_solver_fields() -> None:
    result = summarize_cae_payload(
        constraints={"constraints": [{"id": "c1", "type": "simulation_target", "metric": "stress"}]},
        parsed_materials=None,
        parsed_boundary_conditions=None,
        parsed_loads=None,
        cae_mapping=None,
        evidence_index=None,
        validation_status=None,
    )
    assert "solver_fields" not in result

    # This used to also assert `"stress" in result["available_fields"]` — the
    # old derivation, where a design target that merely MENTIONS stress made the
    # payload claim a stress field was available. The assertion encoded the
    # defect as the expectation; the field now reports what the package carries
    # (see tests/test_cae_state_agreement.py), and the target is still visible
    # through `constraints_count`.
    assert result["available_fields"] == []
    assert result["constraints_count"] == 1
