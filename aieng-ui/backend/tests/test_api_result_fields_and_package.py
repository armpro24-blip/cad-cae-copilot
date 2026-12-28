"""Result-field summaries, runtime tool contract, artifact manifest and package consistency."""

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import (
    ARTIFACT_MANIFEST_PATH,
    AUDIT_EVENTS_PATH,
    _append_audit_event_to_package,
    _build_audit_event,
    _build_revalidation_response,
    _classify_artifact_path,
    _generate_artifact_manifest,
    _is_internal_package_path,
    _read_audit_events_from_package,
    _read_revalidation_status,
    _record_geometry_edit_in_package,
    _record_solver_validation_in_package,
    _run_package_consistency_checks,
    app,
    create_app,
    default_project,
    project_dir,
    save_project,
)
from app.runtime_tool_registry import _resolve_ccx_cmd

from _api_support import (
    _execute_run_solver,
    _make_computed_metrics_pkg,
    _make_consistency_pkg,
    _make_manifest_pkg,
    _make_patch_settings,
    _make_preflight_package,
    _make_runtime_settings,
    _make_test_frd,
    _make_test_frd_with_coords,
)


# ---------------------------------------------------------------------------
# CAE result field summary endpoints
# ---------------------------------------------------------------------------

def test_list_cae_result_fields_returns_displacement_and_stress(tmp_path: Path) -> None:
    """GET /cae-result-fields lists displacement and stress when computed_metrics.json exists."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fields-list"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fields-list.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.42, stress_val=18.5)
    project["aieng_file"] = "fields-list.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields")
    assert resp.status_code == 200
    data = resp.json()

    assert data["schema_version"] == "0.1"
    assert data["project_id"] == project_id
    assert data["claim_advancement"] == "none"

    field_names = {f["field_name"] for f in data["available_fields"]}
    assert "displacement" in field_names
    assert "stress" in field_names

    by_name = {f["field_name"]: f for f in data["available_fields"]}
    disp = by_name["displacement"]
    assert disp["unit"] == "mm"
    assert disp["source_type"] == "computed_metrics"
    assert disp["source_artifact"] == "results/computed_metrics.json"
    stress = by_name["stress"]
    assert stress["unit"] == "MPa"
    assert stress["source_type"] == "computed_metrics"


def test_list_cae_result_fields_missing_package_returns_404(tmp_path: Path) -> None:
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fields-404"))
    resp = client.get(f"/api/projects/{project['id']}/cae-result-fields")
    assert resp.status_code == 404


def test_get_cae_result_field_summary_displacement(tmp_path: Path) -> None:
    """GET /cae-result-fields/displacement returns field summary from computed_metrics."""
    from unittest.mock import patch as _patch

    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("field-disp"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-disp.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.35, stress_val=12.0)
    project["aieng_file"] = "field-disp.aieng"
    save_project(settings, project)

    # No FRD in package — endpoint must fall back to computed_metrics
    resp = client.get(f"/api/projects/{project_id}/cae-result-fields/displacement")
    assert resp.status_code == 200
    data = resp.json()

    assert data["schema_version"] == "0.1"
    assert data["field_name"] == "displacement"
    assert data["unit"] == "mm"
    assert data["evidence_role"] == "displacement_extrema"
    assert data["claim_advancement"] == "none"
    assert data["source"]["source_type"] == "computed_metrics"
    assert data["source"]["computed_metrics_path"] == "results/computed_metrics.json"
    assert data["stats"]["max_value"] == 0.35


def test_get_cae_result_field_summary_stress(tmp_path: Path) -> None:
    """GET /cae-result-fields/stress returns field summary from computed_metrics."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("field-stress"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-stress.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.1, stress_val=55.7)
    project["aieng_file"] = "field-stress.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields/stress")
    assert resp.status_code == 200
    data = resp.json()

    assert data["field_name"] == "stress"
    assert data["unit"] == "MPa"
    assert data["evidence_role"] == "stress_extrema"
    assert data["claim_advancement"] == "none"
    assert data["stats"]["max_value"] == 55.7


def test_get_cae_result_field_summary_with_frd(tmp_path: Path) -> None:
    """GET /cae-result-fields/{name} uses FRD stats when FRD is present in package."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("field-frd"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-frd.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.2, stress_val=20.0)

    # Add a minimal FRD to the package
    coords = {1: (0.0, 0.0, 0.0), 2: (10.0, 0.0, 0.0)}
    stress_data = {1: [5.0, 0.0, 0.0, 0.0, 0.0, 0.0], 2: [15.0, 0.0, 0.0, 0.0, 0.0, 0.0]}
    frd_text = _make_test_frd_with_coords(coords, stress_nodes=stress_data)
    with zipfile.ZipFile(pkg_path, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("simulation/runs/run_001/outputs/result.frd", frd_text)

    project["aieng_file"] = "field-frd.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields/stress")
    assert resp.status_code == 200
    data = resp.json()

    assert data["field_name"] == "stress"
    assert data["source"]["source_type"] == "frd"
    assert data["source"]["frd_path"] == "simulation/runs/run_001/outputs/result.frd"
    stats = data["stats"]
    assert stats["node_count"] == 2
    assert stats["values_finite"] is True
    assert stats["max_value"] > stats["min_value"]


def test_get_cae_result_field_summary_unsupported_field_returns_404(tmp_path: Path) -> None:
    """GET /cae-result-fields/temperature returns 404 for unsupported field."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("field-unsupported"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-unsup.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.1, stress_val=10.0)
    project["aieng_file"] = "field-unsup.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields/temperature")
    assert resp.status_code == 404


def test_get_cae_result_field_summary_no_results_returns_404(tmp_path: Path) -> None:
    """GET /cae-result-fields/displacement returns 404 when no computed_metrics and no FRD."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("field-empty"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-empty.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "empty", "resources": {}}))
    project["aieng_file"] = "field-empty.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/cae-result-fields/displacement")
    assert resp.status_code == 404


def test_cae_result_field_summary_does_not_advance_claims(tmp_path: Path) -> None:
    """Field summary endpoints do not write claim maps or advance engineering claims."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("field-noclaim"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "field-noclaim.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.5, stress_val=30.0)
    project["aieng_file"] = "field-noclaim.aieng"
    save_project(settings, project)

    # Call both endpoints
    r1 = client.get(f"/api/projects/{project_id}/cae-result-fields")
    assert r1.status_code == 200
    r2 = client.get(f"/api/projects/{project_id}/cae-result-fields/displacement")
    assert r2.status_code == 200

    # Responses carry claim_advancement="none"
    assert r1.json()["claim_advancement"] == "none"
    assert r2.json()["claim_advancement"] == "none"

    # Package must not contain any claim map after these read-only calls
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


# ---------------------------------------------------------------------------
# CAE field summary artifact persistence (written during refresh_cae_summary)
# ---------------------------------------------------------------------------

def test_refresh_cae_summary_writes_field_summary_artifacts(tmp_path: Path) -> None:
    """postprocess.refresh_cae_summary writes field summary artifacts when computed_metrics exists."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fsummary-write"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fsummary-write.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.42, stress_val=18.5)
    project["aieng_file"] = "fsummary-write.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed", f"refresh failed: {run}"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
        assert "results/fields/displacement.summary.json" in names
        assert "results/fields/stress.summary.json" in names

        disp = json.loads(zf.read("results/fields/displacement.summary.json"))
        stress = json.loads(zf.read("results/fields/stress.summary.json"))

    # Displacement artifact structure
    assert disp["schema_version"] == "0.1"
    assert disp["field_name"] == "displacement"
    assert disp["unit"] == "mm"
    assert disp["stats"]["max_value"] == 0.42
    assert disp["stats"]["min_value"] is None
    assert disp["stats"]["node_count"] is None
    assert disp["claim_advancement"] == "none"
    assert disp["evidence_role"] == "displacement_extrema"
    assert disp["source"]["computed_metrics_path"] == "results/computed_metrics.json"

    # Stress artifact structure
    assert stress["field_name"] == "stress"
    assert stress["unit"] == "MPa"
    assert stress["stats"]["max_value"] == 18.5
    assert stress["claim_advancement"] == "none"
    assert stress["evidence_role"] == "stress_extrema"


def test_field_summary_artifacts_in_evidence_index_after_refresh(tmp_path: Path) -> None:
    """The CAE catalog references field summary artifacts after a second refresh."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fsummary-index"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fsummary-index.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.15, stress_val=8.0)
    project["aieng_file"] = "fsummary-index.aieng"
    save_project(settings, project)

    # First refresh writes field summaries
    r1 = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })
    assert r1.json()["status"] == "completed"

    # Second refresh: field summaries are now in the package, so evidence_index should show exists=True
    r2 = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })
    assert r2.json()["status"] == "completed"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        ledger = json.loads(zf.read("results/evidence_index.json"))
        assert "evidence_items" in ledger and "entries" not in ledger
        evidence = json.loads(zf.read("results/cae_evidence_catalog.json"))

    entries_by_path = {e["path"]: e for e in evidence["entries"]}
    disp_entry = entries_by_path.get("results/fields/displacement.summary.json")
    stress_entry = entries_by_path.get("results/fields/stress.summary.json")

    assert disp_entry is not None
    assert disp_entry["kind"] == "field"
    assert disp_entry["role"] == "cae_field_summary"
    assert disp_entry["exists"] is True
    assert "displacement_extrema" in disp_entry["supports"]
    assert "audit" in disp_entry["supports"]

    assert stress_entry is not None
    assert stress_entry["exists"] is True
    assert "stress_extrema" in stress_entry["supports"]


def test_field_summary_artifact_consistent_with_endpoint(tmp_path: Path) -> None:
    """Field summary artifact max_value matches the field-summary endpoint response."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fsummary-consistent"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fsummary-consistent.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.77, stress_val=42.1)
    project["aieng_file"] = "fsummary-consistent.aieng"
    save_project(settings, project)

    client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })

    # Read artifact from package
    with zipfile.ZipFile(pkg_path, "r") as zf:
        disp_artifact = json.loads(zf.read("results/fields/displacement.summary.json"))
        stress_artifact = json.loads(zf.read("results/fields/stress.summary.json"))

    # Read from endpoint
    disp_resp = client.get(f"/api/projects/{project_id}/cae-result-fields/displacement")
    assert disp_resp.status_code == 200
    disp_endpoint = disp_resp.json()

    stress_resp = client.get(f"/api/projects/{project_id}/cae-result-fields/stress")
    assert stress_resp.status_code == 200
    stress_endpoint = stress_resp.json()

    # Artifact and endpoint must agree on the key scalar values
    assert disp_artifact["stats"]["max_value"] == disp_endpoint["stats"]["max_value"]
    assert disp_artifact["unit"] == disp_endpoint["unit"]
    assert disp_artifact["claim_advancement"] == "none"
    assert disp_endpoint["claim_advancement"] == "none"

    assert stress_artifact["stats"]["max_value"] == stress_endpoint["stats"]["max_value"]
    assert stress_artifact["unit"] == stress_endpoint["unit"]


def test_field_summary_artifact_no_claim_advancement(tmp_path: Path) -> None:
    """Field summary artifacts carry claim_advancement='none'; no claim maps are written."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fsummary-noclaim"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fsummary-noclaim.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.3, stress_val=15.0)
    project["aieng_file"] = "fsummary-noclaim.aieng"
    save_project(settings, project)

    client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
        disp = json.loads(zf.read("results/fields/displacement.summary.json"))
        stress = json.loads(zf.read("results/fields/stress.summary.json"))

    assert disp["claim_advancement"] == "none"
    assert stress["claim_advancement"] == "none"
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_no_field_summaries_without_computed_metrics(tmp_path: Path) -> None:
    """refresh_cae_summary does not write field summaries when computed_metrics.json is absent."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("fsummary-empty"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "fsummary-empty.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "empty", "resources": {}}))
    project["aieng_file"] = "fsummary-empty.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })
    assert resp.json()["status"] == "completed"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "results/fields/displacement.summary.json" not in names
    assert "results/fields/stress.summary.json" not in names


@pytest.mark.skipif(
    _resolve_ccx_cmd() is None,
    reason="CalculiX command unavailable via AIENG_CCX_CMD or PATH — skipping real solver smoke test.",
)
def test_run_solver_real_ccx_skipped_if_unavailable(tmp_path: Path) -> None:
    """Real CalculiX smoke test: runs ccx against minimal cantilever fixture if available.

    This test verifies that the external solver adapter (cae.run_solver) can:
      - locate a real ccx executable on PATH
      - execute it in a temp working directory
      - capture stdout/stderr and return code
      - write solver_run.json, solver_log.txt, and result.frd back into the .aieng package

    If ccx is not installed, the test is skipped cleanly so CI/environments without
    CalculiX do not fail.
    """
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project = save_project(settings, default_project("real-ccx-smoke"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "solver.aieng"

    # Load the real fixture input deck
    fixture_path = Path(__file__).with_name("fixtures") / "minimal_cantilever.inp"
    inp_content = fixture_path.read_text(encoding="utf-8")

    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "real-ccx-smoke", "resources": {}}))
        zf.writestr("simulation/runs/run_001/solver_input.inp", inp_content)

    project["aieng_file"] = "solver.aieng"
    save_project(settings, project)

    data = _execute_run_solver(client, project_id, {
        "project_id": project_id,
        "input_deck_path": "simulation/runs/run_001/solver_input.inp",
        "extract_results": True,
        "refresh_summary": True,
    })

    result = data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["solver_execution_performed"] is True
    assert result["return_code"] == 0
    assert result["status"] == "completed"

    # Verify artifacts were written back into the package
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
        assert "simulation/runs/run_001/solver_run.json" in names
        assert "simulation/runs/run_001/solver_log.txt" in names
        assert "simulation/runs/run_001/solver_input.inp" in names
        assert "simulation/runs/run_001/outputs/result.frd" in names

        # Verify solver_run.json content
        run_json = json.loads(zf.read("simulation/runs/run_001/solver_run.json"))
        assert run_json["solver"] == "CalculiX"
        assert run_json["solved"] is True
        assert run_json["converged"] is None  # honest boundary: no convergence claim
        assert run_json["return_code"] == 0
        assert "simulation/runs/run_001/outputs/result.frd" in run_json["output_files"]

    # Verify extracted metrics were produced
    assert "extracted_metrics" in result


def test_vertical_cae_workflow_end_to_end(tmp_path: Path) -> None:
    """Full CAE vertical workflow: preflight -> solver run -> FRD extraction -> summary refresh.

    This is the Phase 22 benchmark / agent-run vertical demo. It demonstrates that
    the runtime can execute the full CAE lifecycle -- preflight, external solver
    execution (mocked), FRD scalar extraction, and summary refresh -- entirely
    through the runtime REST API, producing honest evidence-backed results.
    """
    from unittest.mock import patch, MagicMock
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    def _output_for_tool(run_data: dict[str, Any], tool_name: str) -> dict[str, Any]:
        for tc, tr in zip(run_data["tool_calls"], run_data["tool_results"]):
            if tc["name"] == tool_name:
                return tr["output"]
        raise AssertionError(f"Tool {tool_name} not found in run tool_calls")

    settings = _make_patch_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    # fixture: generic .aieng package with all CAE setup artifacts
    project = save_project(settings, default_project("cae-benchmark"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "benchmark.aieng"
    _make_preflight_package(pkg_path, mesh=True, solver_settings=True, load_case=True, input_deck=True)
    project["aieng_file"] = "benchmark.aieng"
    save_project(settings, project)

    # Mock ccx availability for both preflight and solver run
    with patch("app.runtime_tool_registry.resolve_ccx_command", return_value=(["/fake/ccx"], "stubbed")):
        # Step 1: prepare solver run (reads evidence, no execution)
        resp = client.post("/api/runtime/runs", json={
            "message": "prepare solver run",
            "project_id": project_id,
            "tool_input": {"project_id": project_id, "run_id": "run_001"},
        })
        assert resp.status_code == 200
        preflight = resp.json()["tool_results"][0]["output"]
        assert preflight["ok"] is True
        assert preflight["solver_execution_performed"] is False
        assert preflight["ready_to_run"] is True

        # Step 2: run solver (mocked ccx producing a parseable FRD)
        def fake_run(cmd, **kwargs):
            cwd = Path(kwargs.get("cwd", "."))
            frd_path = cwd / "solver_input.frd"
            frd_path.write_text(
                _make_test_frd(
                    {1: [1.0, 0.0, 0.0, 1.0], 2: [5.0, 0.0, 0.0, 5.0]},
                    {1: [200.0, 100.0, 50.0, 10.0, 0.0, 0.0]},
                ),
                encoding="utf-8",
            )
            return MagicMock(returncode=0, stdout="solver completed\n", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            resp = client.post("/api/runtime/runs", json={
                "message": "execute solver run",
                "project_id": project_id,
                "tool_input": {
                    "project_id": project_id,
                    "run_id": "run_001",
                    "input_deck_path": "simulation/runs/run_001/solver_input.inp",
                    "extract_results": False,
                    "refresh_summary": False,
                },
            })
            assert resp.status_code == 200
            run_data = resp.json()
            # Approval gate: cae.run_solver requires explicit approval
            assert run_data["status"] == "awaiting_approval"
            run_id = run_data["run_id"]
            approve_resp = client.post(f"/api/runtime/runs/{run_id}/approve")
            assert approve_resp.status_code == 200
            run_data = approve_resp.json()

    result = run_data["tool_results"][0]["output"]
    assert result["ok"] is True
    assert result["solver_execution_performed"] is True
    assert result["return_code"] == 0
    assert result["status"] == "completed"
    assert any("solver_run.json" in a["path"] for a in result["changed_artifacts"])
    assert any("solver_log.txt" in a["path"] for a in result["changed_artifacts"])
    assert any("result.frd" in a["path"] for a in result["changed_artifacts"])

    # Verify solver artifacts persisted in the package
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = zf.namelist()
        assert "simulation/runs/run_001/solver_run.json" in names
        assert "simulation/runs/run_001/solver_log.txt" in names
        assert "simulation/runs/run_001/outputs/result.frd" in names
        solver_run = json.loads(zf.read("simulation/runs/run_001/solver_run.json"))
    assert solver_run["solved"] is True
    assert solver_run["converged"] is None  # conservative: no reliable convergence evidence

    # Step 3: extract FRD scalar results
    frd_path = tmp_path / "solver_input.frd"
    with zipfile.ZipFile(pkg_path, "r") as zf:
        frd_content = zf.read("simulation/runs/run_001/outputs/result.frd")
    frd_path.write_bytes(frd_content)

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
    extract_result = resp.json()["tool_results"][0]["output"]
    assert extract_result["status"] == "ok"
    assert any(a["path"] == "results/computed_metrics.json" for a in extract_result["artifacts"])

    # Verify computed_metrics.json inside the package
    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "results/computed_metrics.json" in zf.namelist()
        metrics = json.loads(zf.read("results/computed_metrics.json"))
    assert metrics["schema_version"] == "0.1"
    lc = metrics["load_cases"][0]
    assert lc["id"] == "load_case_001"
    assert abs(lc["metrics"]["max_displacement"]["value"] - 5.0) < 1e-4
    assert "max_von_mises_stress" in lc["metrics"]

    # Step 4: refresh CAE result summary
    resp = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })
    assert resp.status_code == 200
    refresh_run = resp.json()
    refresh_result = _output_for_tool(refresh_run, "postprocess.refresh_cae_summary")
    assert refresh_result["status"] == "ok"

    # Verify the summary endpoint now reports real extrema
    resp = client.get(f"/api/projects/{project_id}/cae-result-summary")
    assert resp.status_code == 200
    summary = resp.json()
    assert summary["computed_values"]["extrema_computed"] is True
    assert summary["computed_values"]["max_displacement"] is not None
    assert summary["computed_values"]["max_von_mises_stress"] is not None
    assert len(summary["llm_summary"]["limitations"]) > 0

    # Benchmark checklist
    assert preflight["solver_execution_performed"] is False  # reads evidence before acting
    assert result["solver_execution_performed"] is True      # uses prepare/run/extract flow
    assert run_data["status"] == "completed"                 # approval semantics respected
    assert solver_run["converged"] is None                   # does not claim convergence
    assert extract_result["status"] == "ok"                  # distinguishes extraction from execution
    assert "limitations" in summary["llm_summary"]           # reports limitations honestly


# ---------------------------------------------------------------------------
# Bridge schema_version validation hook
# ---------------------------------------------------------------------------

def test_bridge_check_schema_version_matching_returns_no_warnings() -> None:
    """A matching on-disk schema_version yields an empty warnings list."""
    from app.aieng_bridge import _check_schema_version

    warnings = _check_schema_version("0.3", "0.3", "cae_result_summary")
    assert warnings == []


def test_bridge_check_schema_version_mismatch_returns_regenerate_warning() -> None:
    """A drifted on-disk schema_version produces an actionable warning."""
    from app.aieng_bridge import _check_schema_version

    warnings = _check_schema_version("0.1", "0.3", "cae_result_summary")
    assert len(warnings) == 1
    assert "regenerate" in warnings[0].lower()
    assert "'0.1'" in warnings[0]
    assert "'0.3'" in warnings[0]
    assert "cae_result_summary" in warnings[0]


def test_bridge_check_schema_version_missing_returns_regenerate_warning() -> None:
    """A missing on-disk schema_version produces an actionable warning."""
    from app.aieng_bridge import _check_schema_version

    warnings = _check_schema_version(None, "0.3", "cae_result_summary")
    assert len(warnings) == 1
    assert "regenerate" in warnings[0].lower()
    assert "missing" in warnings[0].lower()


# ---------------------------------------------------------------------------
# Runtime CAE tool contract
# ---------------------------------------------------------------------------
# Critical runtime tools that agent-facing surfaces (MCP wrappers, capability
# registry, agent vertical workflow) depend on. Adding a tool here means it
# must survive any future runtime-registry refactor.
#
# Subset membership only — we do not assert an exact total, since non-critical
# tools (aieng.*, mcp.*) are free to change without breaking this contract.

CRITICAL_RUNTIME_TOOLS: tuple[str, ...] = (
    "postprocess.generate_computed_metrics",
    "postprocess.refresh_cae_summary",
    "cae.apply_setup_patch",
    "cae.extract_solver_results",
    "cae.prepare_solver_run",
    "cae.run_solver",
)


def test_runtime_introspection_includes_critical_cae_tools(tmp_path: Path) -> None:
    """Every critical CAE/postprocess runtime tool must appear in
    /api/runtime/tools introspection with a non-empty description."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/runtime/tools")
    assert resp.status_code == 200
    tools_by_name = {t["name"]: t for t in resp.json()}

    missing = [name for name in CRITICAL_RUNTIME_TOOLS if name not in tools_by_name]
    assert not missing, (
        f"Critical runtime tools missing from introspection: {missing}. "
        f"Either register them in app.main.create_app or remove them from "
        f"CRITICAL_RUNTIME_TOOLS if intentionally deprecated."
    )

    for name in CRITICAL_RUNTIME_TOOLS:
        entry = tools_by_name[name]
        assert isinstance(entry["description"], str) and entry["description"], (
            f"{name} is registered but has no description"
        )
        assert "requires_approval" in entry


def test_run_solver_introspection_requires_approval(tmp_path: Path) -> None:
    """cae.run_solver is potentially destructive; the approval gate must
    survive any future refactor of the registry."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/runtime/tools")
    assert resp.status_code == 200
    run_solver = next(t for t in resp.json() if t["name"] == "cae.run_solver")
    assert run_solver["requires_approval"] is True


def _make_revalidation_pkg(pkg_path: Path) -> None:
    """Minimal .aieng package with computed_metrics for revalidation tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    cm = {
        "schema_version": "0.1",
        "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
        "load_cases": [
            {
                "id": "load_case_001",
                "metrics": {
                    "max_displacement": {"value": 0.25, "unit": "mm"},
                    "max_von_mises_stress": {"value": 120.0, "unit": "MPa"},
                },
            }
        ],
        "warnings": [],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "rev-test", "resources": {}}))
        zf.writestr("results/computed_metrics.json", json.dumps(cm))
        zf.writestr("results/result_summary.json", json.dumps({"schema_version": "0.1", "summary_type": "cae_postprocessing"}))
        zf.writestr("results/evidence_index.json", json.dumps({"evidence_type": "cae_artifacts", "entries": []}))


@pytest.mark.parametrize("case", ["clean", "setup", "revision", "missing", "malformed", "bad_flag", "incomplete"])
def test_inspect_package_historical_solve(tmp_path: Path, case: str) -> None:
    from aieng.revalidation_status import record_setup_edit_status, record_solver_validation_status
    from app import runtime

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, {**default_project("history"), "aieng_file": "part.aieng"})
    pkg = project_dir(settings, project["id"]) / "part.aieng"
    status = record_solver_validation_status(None, run_id="run_001")
    if case == "setup":
        status = record_setup_edit_status(status, affected_artifacts=["results/computed_metrics.json"])
    elif case == "revision":
        status["last_validated_geometry_revision"] = 1
    elif case == "bad_flag":
        status["requires_revalidation"] = "false"
    elif case == "incomplete":
        del status["claim_advancement"]
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("results/computed_metrics.json", json.dumps({
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "run_id": "run_001"},
            "force_balance": {"status": "balanced"},
            "load_cases": [{"id": "static", "metrics": {"max_displacement": {"value": 0.25, "unit": "mm"}}}],
        }))
        archive.writestr("simulation/runs/run_001/solver_run.json", '{"state":"completed","solved":true}')
        archive.writestr("simulation/runs/run_001/deck_provenance.json", '{"geometry_revision":0}')
        archive.writestr("task/design_targets.yaml", json.dumps({
            "targets": [
                {"id": "deflection", "metric": "max_displacement", "operator": "<=", "value": 1},
                {"id": "strict", "metric": "max_displacement", "operator": "<=", "value": 0.1},
            ],
        }))
        if case != "missing":
            archive.writestr("state/revalidation_status.json", "{" if case == "malformed" else json.dumps(status))

    before = pkg.read_bytes()
    summary = runtime.invoke_tool("aieng.inspect_package", {"project_id": project["id"]})
    base = f"/api/projects/{project['id']}"
    direct = client.get(f"{base}/cae-result-summary")
    review = client.get(f"{base}/cae-review-report")
    assert direct.status_code == review.status_code == 200
    assert pkg.read_bytes() == before
    result = summary["cae"]["result_summary"]
    report = review.json()
    comparisons = result["design_target_comparisons"]
    if case == "clean":
        assert comparisons["summary"]["fail"] == 1
    else:
        assert all(item["met"] == "unknown" for item in result["targets"]["items"])
        assert comparisons["summary"]["pass"] == comparisons["summary"]["fail"] == 0
        assert comparisons["summary"]["unknown"] == 2
        assert all(item["status"] == "unknown" for item in comparisons["items"])
    for response in (direct.json(), report["source_summaries"]["result"]):
        for key in ("targets", "computed_values", "revalidation_status"):
            assert response.get(key) == result.get(key)
        for key in ("items", "summary"):
            assert response["design_target_comparisons"][key] == comparisons[key]
    assert report["source_summaries"]["revalidation_status"] == result.get("revalidation_status")
    assert report["sections"]["design_targets"]["summary"] == comparisons["summary"]
    expected = result.get("revalidation_status", {}).get("requires_revalidation")
    assert report["sections"]["stale_evidence"]["requires_revalidation"] is expected
    label = {True: "yes", False: "no", None: "unknown"}[expected]
    assert f"Requires revalidation: {label}" in report["markdown"]
    assert result["status"]["solved"] is True
    assert result["result_contract"]["claim_tier"] == "executed_solver_result"
    assert result["computed_values"]["max_displacement"]["value"] == 0.25
    if case in ("missing", "malformed", "bad_flag", "incomplete"):
        assert "revalidation_status" not in result
        assert "revalidation_status" not in summary["validation"]
        assert "unavailable" in result["result_contract"]["qualifications"][-1]
        assert "Archived" in result["design_target_comparisons_scope"]
        return
    evidence = result["revalidation_status"]
    assert summary["validation"]["revalidation_status"] == evidence
    assert evidence["requires_revalidation"] is (case != "clean")
    assert evidence["claim_advancement"] == "none"
    if case == "setup":
        assert evidence["reason"] == "setup_changed"
        assert evidence["triggering_tool"] == "cae.apply_setup_patch"
    if case == "clean":
        assert evidence["validated_by_run_id"] == "run_001"
        assert result["design_target_comparisons"]["summary"]["pass"] == 1
        assert result["targets"]["items"][0]["met"] is True
        assert not result["result_contract"]["qualifications"]
    else:
        assert result["design_target_comparisons"]["summary"]["pass"] == 0
        assert result["targets"]["items"][0]["met"] == "unknown"
        assert "historical" in result["result_contract"]["qualifications"][-1]


def test_read_revalidation_status_returns_none_when_absent(tmp_path: Path) -> None:
    """_read_revalidation_status returns None when the artifact is not in the package."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    result = _read_revalidation_status(pkg)
    assert result is None


def test_cae_result_summary_no_stale_when_artifact_absent(tmp_path: Path) -> None:
    """cae-result-summary returns requires_revalidation=False when no stale artifact exists."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("rev-test"))
    pkg = project_dir(settings, project["id"]) / "packages" / "rev.aieng"
    _make_revalidation_pkg(pkg)
    project["aieng_file"] = "packages/rev.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/cae-result-summary")
    assert resp.status_code == 200
    data = resp.json()
    assert "revalidation_status" in data
    assert data["revalidation_status"]["requires_revalidation"] is False


def test_default_revalidation_response_has_revision_fields(tmp_path: Path) -> None:
    """_build_revalidation_response with None returns safe defaults for all revision fields."""
    resp = _build_revalidation_response(None)
    assert resp["requires_revalidation"] is False
    assert resp["current_geometry_revision"] == 0
    assert resp["last_validated_geometry_revision"] is None
    assert resp["stale_since_geometry_revision"] is None
    assert resp["validated_by_run_id"] is None
    assert resp["claim_advancement"] == "none"


def test_first_geometry_edit_increments_revision_to_one(tmp_path: Path) -> None:
    """First call to _record_geometry_edit_in_package sets current_geometry_revision=1."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    new_rev = _record_geometry_edit_in_package(pkg, affected_artifacts=[])

    assert new_rev == 1
    data = _read_revalidation_status(pkg)
    assert data is not None
    assert data["current_geometry_revision"] == 1
    assert data["requires_revalidation"] is True
    assert data["stale_since_geometry_revision"] == 1


def test_repeated_geometry_edits_increment_revision(tmp_path: Path) -> None:
    """Each call to _record_geometry_edit_in_package increments the revision by 1."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    _record_geometry_edit_in_package(pkg, affected_artifacts=[])
    _record_geometry_edit_in_package(pkg, affected_artifacts=[])
    new_rev = _record_geometry_edit_in_package(pkg, affected_artifacts=[])

    assert new_rev == 3
    data = _read_revalidation_status(pkg)
    assert data is not None
    assert data["current_geometry_revision"] == 3
    assert data["stale_since_geometry_revision"] == 3


def test_geometry_edit_preserves_last_validated_revision(tmp_path: Path) -> None:
    """_record_geometry_edit_in_package preserves the last validated revision from prior state."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    # Simulate: edit -> solver validates (revision 1) -> edit again
    _record_geometry_edit_in_package(pkg, affected_artifacts=[])
    _record_solver_validation_in_package(pkg, run_id="run_001")
    _record_geometry_edit_in_package(pkg, affected_artifacts=[])

    data = _read_revalidation_status(pkg)
    assert data is not None
    assert data["current_geometry_revision"] == 2
    assert data["last_validated_geometry_revision"] == 1
    assert data["stale_since_geometry_revision"] == 2
    assert data["requires_revalidation"] is True


def test_solver_validation_clears_stale_and_sets_last_validated(tmp_path: Path) -> None:
    """_record_solver_validation_in_package sets last_validated == current and clears stale."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    _record_geometry_edit_in_package(pkg, affected_artifacts=[])
    _record_solver_validation_in_package(pkg, run_id="run_002")

    data = _read_revalidation_status(pkg)
    assert data is not None
    assert data["requires_revalidation"] is False
    assert data["current_geometry_revision"] == 1
    assert data["last_validated_geometry_revision"] == 1
    assert data["stale_since_geometry_revision"] is None
    assert data["validated_by_run_id"] == "run_002"
    assert data["claim_advancement"] == "none"


def test_solver_validation_on_fresh_package_records_revision_zero(tmp_path: Path) -> None:
    """Solver validation on a package with no prior edits records current_geometry_revision=0."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    _record_solver_validation_in_package(pkg, run_id="run_001")

    data = _read_revalidation_status(pkg)
    assert data is not None
    assert data["current_geometry_revision"] == 0
    assert data["last_validated_geometry_revision"] == 0
    assert data["requires_revalidation"] is False


def test_no_claim_map_after_geometry_edit_helper(tmp_path: Path) -> None:
    """_record_geometry_edit_in_package does not create a claim map."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    _record_geometry_edit_in_package(pkg, affected_artifacts=[])

    with zipfile.ZipFile(pkg, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_historical_evidence_preserved_after_geometry_edit(tmp_path: Path) -> None:
    """Old CAE artifacts remain in the package after recording a geometry edit."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    _record_geometry_edit_in_package(pkg, affected_artifacts=["results/result_summary.json"])

    with zipfile.ZipFile(pkg, "r") as zf:
        names = set(zf.namelist())
    assert "results/computed_metrics.json" in names
    assert "results/result_summary.json" in names
    assert "results/evidence_index.json" in names


def test_cae_result_summary_exposes_revision_fields_when_fresh(tmp_path: Path) -> None:
    """cae-result-summary revalidation_status includes revision fields (no prior edit)."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("rev-fresh"))
    pkg = project_dir(settings, project["id"]) / "packages" / "rev.aieng"
    _make_revalidation_pkg(pkg)
    project["aieng_file"] = "packages/rev.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/cae-result-summary")
    assert resp.status_code == 200
    rs = resp.json()["revalidation_status"]
    assert "current_geometry_revision" in rs
    assert "last_validated_geometry_revision" in rs
    assert rs["current_geometry_revision"] == 0
    assert rs["requires_revalidation"] is False
    assert rs["claim_advancement"] == "none"


def test_cae_result_summary_exposes_revision_after_geometry_edit(tmp_path: Path) -> None:
    """cae-result-summary revalidation_status shows incremented revision after edit."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("rev-edited"))
    pkg = project_dir(settings, project["id"]) / "packages" / "rev.aieng"
    _make_revalidation_pkg(pkg)
    project["aieng_file"] = "packages/rev.aieng"
    save_project(settings, project)

    _record_geometry_edit_in_package(pkg, affected_artifacts=[])

    resp = client.get(f"/api/projects/{project['id']}/cae-result-summary")
    assert resp.status_code == 200
    rs = resp.json()["revalidation_status"]
    assert rs["requires_revalidation"] is True
    assert rs["current_geometry_revision"] == 1
    assert rs["stale_since_geometry_revision"] == 1
    assert rs["last_validated_geometry_revision"] is None


def test_cae_result_fields_exposes_revision_fields(tmp_path: Path) -> None:
    """cae-result-fields revalidation_status contains all revision fields."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("rev-fields"))
    pkg = project_dir(settings, project["id"]) / "packages" / "rev.aieng"
    _make_revalidation_pkg(pkg)
    project["aieng_file"] = "packages/rev.aieng"
    save_project(settings, project)

    _record_geometry_edit_in_package(pkg, affected_artifacts=[])

    resp = client.get(f"/api/projects/{project['id']}/cae-result-fields")
    assert resp.status_code == 200
    rs = resp.json()["revalidation_status"]
    assert rs["current_geometry_revision"] == 1
    assert rs["requires_revalidation"] is True
    assert rs["claim_advancement"] == "none"


def test_read_audit_events_returns_empty_list_when_absent(tmp_path: Path) -> None:
    """_read_audit_events_from_package returns [] when no audit artifact exists."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    assert _read_audit_events_from_package(pkg) == []


def test_audit_event_required_fields_all_present(tmp_path: Path) -> None:
    """_build_audit_event produces a dict with all required schema fields."""
    pkg = tmp_path / "test.aieng"
    _make_revalidation_pkg(pkg)

    _append_audit_event_to_package(
        pkg,
        _build_audit_event(
            tool="cae.run_solver", event_type="solver_run_completed", status="completed",
            artifacts_written=["simulation/runs/run_001/solver_run.json"],
            evidence_created=["simulation/runs/run_001/solver_run.json"],
            state_changes={"requires_revalidation": False},
            geometry_revision=1, revalidation_status="fresh",
        ),
    )

    e = _read_audit_events_from_package(pkg)[0]
    for field in (
        "schema_version", "event_id", "timestamp", "tool", "event_type",
        "status", "artifacts_written", "evidence_created", "state_changes",
        "geometry_revision", "revalidation_status", "claim_advancement",
    ):
        assert field in e, f"Missing field: {field}"


def test_audit_events_endpoint_returns_empty_list(tmp_path: Path) -> None:
    """GET /audit-events returns empty list and count=0 when no audit log exists."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("audit-empty"))
    pkg = project_dir(settings, project["id"]) / "packages" / "audit.aieng"
    _make_revalidation_pkg(pkg)
    project["aieng_file"] = "packages/audit.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/audit-events")
    assert resp.status_code == 200
    data = resp.json()
    assert data["events"] == []
    assert data["count"] == 0
    assert data["claim_advancement"] == "none"


def test_audit_events_endpoint_404_when_package_missing(tmp_path: Path) -> None:
    """GET /audit-events returns 404 when no .aieng package is registered."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("audit-no-pkg"))

    resp = client.get(f"/api/projects/{project['id']}/audit-events")
    assert resp.status_code == 404


def test_refresh_cae_summary_appends_cae_summary_refreshed_event(tmp_path: Path) -> None:
    """postprocess.refresh_cae_summary appends a cae_summary_refreshed audit event."""
    settings = _make_patch_settings(tmp_path)
    test_app = create_app(settings)
    client = TestClient(test_app)

    project = save_project(settings, default_project("audit-refresh"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "audit-refresh.aieng"
    _make_computed_metrics_pkg(pkg_path, disp_val=0.3, stress_val=50.0)
    project["aieng_file"] = "audit-refresh.aieng"
    save_project(settings, project)

    resp = client.post("/api/runtime/runs", json={
        "message": "refresh cae summary",
        "project_id": project_id,
        "tool_input": {"project_id": project_id, "overwrite": True},
    })
    assert resp.status_code == 200
    run = resp.json()
    assert run["status"] == "completed", f"refresh failed: {run}"

    events = _read_audit_events_from_package(pkg_path)
    refresh_events = [e for e in events if e["event_type"] == "cae_summary_refreshed"]
    assert len(refresh_events) >= 1
    e = refresh_events[-1]
    assert e["tool"] == "postprocess.refresh_cae_summary"
    assert e["claim_advancement"] == "none"
    assert "results/result_summary.json" in e["artifacts_written"]
    assert "results/evidence_index.json" in e["artifacts_written"]


# ---------------------------------------------------------------------------
# Package artifact manifest tests
# ---------------------------------------------------------------------------

def test_classify_audit_events_as_audit(tmp_path: Path) -> None:
    """audit/events.jsonl is classified as category 'audit'."""
    kind, category, producer, _ = _classify_artifact_path(AUDIT_EVENTS_PATH)
    assert category == "audit"
    assert kind == "audit_log"
    assert producer is None


def test_classify_solver_run_json_as_solver_output(tmp_path: Path) -> None:
    """simulation/runs/*/solver_run.json is classified as category 'solver_output'."""
    kind, category, producer, role = _classify_artifact_path(
        "simulation/runs/run_001/solver_run.json"
    )
    assert category == "solver_output"
    assert kind == "solver_run_metadata"
    assert producer == "cae.run_solver"
    assert role == "solver_execution_evidence"


def test_classify_frd_as_solver_output(tmp_path: Path) -> None:
    """simulation/runs/*/outputs/*.frd is classified as category 'solver_output'."""
    kind, category, producer, role = _classify_artifact_path(
        "simulation/runs/run_001/outputs/result.frd"
    )
    assert category == "solver_output"
    assert kind == "solver_raw_output"
    assert producer == "cae.run_solver"
    assert role == "solver_raw_output"


def test_classify_field_summary_displacement(tmp_path: Path) -> None:
    """results/fields/displacement.summary.json is classified as category 'field_summary'."""
    kind, category, producer, role = _classify_artifact_path(
        "results/fields/displacement.summary.json"
    )
    assert category == "field_summary"
    assert kind == "field"
    assert producer == "postprocess.refresh_cae_summary"
    assert role == "displacement_extrema"


def test_classify_evidence_index(tmp_path: Path) -> None:
    """results/evidence_index.json is classified as category 'evidence_index'."""
    kind, category, producer, role = _classify_artifact_path("results/evidence_index.json")
    assert category == "evidence_index"
    assert kind == "evidence_index"
    assert producer == "postprocess.refresh_cae_summary"


def test_classify_unknown_path_returns_unknown_category(tmp_path: Path) -> None:
    """An unrecognised path returns category 'unknown'."""
    kind, category, producer, role = _classify_artifact_path("some/unknown/artifact.bin")
    assert category == "unknown"
    assert kind == "unknown"
    assert producer is None
    assert role is None


def test_generate_manifest_all_entries_claim_advancement_none(tmp_path: Path) -> None:
    """Every artifact entry in the manifest carries claim_advancement='none'."""
    pkg = tmp_path / "test.aieng"
    _make_manifest_pkg(pkg)
    manifest = _generate_artifact_manifest(pkg)
    assert manifest["claim_advancement"] == "none"
    for entry in manifest["artifacts"]:
        assert entry["claim_advancement"] == "none", f"Missing on entry: {entry['path']}"


def test_generate_manifest_top_level_claim_advancement_none(tmp_path: Path) -> None:
    """Top-level manifest has claim_advancement='none'."""
    pkg = tmp_path / "test.aieng"
    _make_manifest_pkg(pkg)
    manifest = _generate_artifact_manifest(pkg)
    assert manifest["claim_advancement"] == "none"
    assert manifest["schema_version"] == "0.1"
    assert "generated_at" in manifest
    assert isinstance(manifest["artifact_count"], int)
    assert manifest["artifact_count"] == len(manifest["artifacts"])


def test_generate_manifest_excludes_self_reference(tmp_path: Path) -> None:
    """manifest/artifacts.json is excluded from the artifact list if present in the ZIP."""
    pkg = tmp_path / "self-ref.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "self-ref"}))
        zf.writestr(ARTIFACT_MANIFEST_PATH, json.dumps({"schema_version": "0.1"}))
    manifest = _generate_artifact_manifest(pkg)
    paths = {e["path"] for e in manifest["artifacts"]}
    assert ARTIFACT_MANIFEST_PATH not in paths


def test_manifest_endpoint_returns_200(tmp_path: Path) -> None:
    """GET /artifact-manifest returns 200 with correct structure for a valid package."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("manifest-ok"))
    pkg = project_dir(settings, project["id"]) / "packages" / "manifest.aieng"
    _make_manifest_pkg(pkg)
    project["aieng_file"] = "packages/manifest.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/artifact-manifest")
    assert resp.status_code == 200
    data = resp.json()
    assert data["schema_version"] == "0.1"
    assert data["claim_advancement"] == "none"
    assert "artifacts" in data
    assert isinstance(data["artifacts"], list)
    assert data["artifact_count"] == len(data["artifacts"])


def test_manifest_endpoint_404_when_no_package(tmp_path: Path) -> None:
    """GET /artifact-manifest returns 404 when no package is registered."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("manifest-404"))
    resp = client.get(f"/api/projects/{project['id']}/artifact-manifest")
    assert resp.status_code == 404


def test_manifest_endpoint_does_not_write_claim_map(tmp_path: Path) -> None:
    """Calling GET /artifact-manifest does not create a claim map in the package."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("manifest-noclaim"))
    pkg = project_dir(settings, project["id"]) / "packages" / "noclaim.aieng"
    _make_manifest_pkg(pkg)
    project["aieng_file"] = "packages/noclaim.aieng"
    save_project(settings, project)

    client.get(f"/api/projects/{project['id']}/artifact-manifest")

    with zipfile.ZipFile(pkg, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


# ---------------------------------------------------------------------------
# Package consistency check tests
# ---------------------------------------------------------------------------

def test_consistency_endpoint_404_when_no_package(tmp_path: Path) -> None:
    """GET /package-consistency returns 404 when no .aieng package is registered."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("cons-404"))
    resp = client.get(f"/api/projects/{project['id']}/package-consistency")
    assert resp.status_code == 404


def test_consistency_endpoint_ok_minimal_package(tmp_path: Path) -> None:
    """Minimal package without optional artifacts returns 200 and overall warning (no evidence)."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("cons-minimal"))
    pkg = project_dir(settings, project["id"]) / "cons.aieng"
    _make_consistency_pkg(pkg, with_evidence_index=False)
    project["aieng_file"] = "cons.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/package-consistency")
    assert resp.status_code == 200
    data = resp.json()
    assert data["schema_version"] == "0.1"
    assert data["claim_advancement"] == "none"
    assert "status" in data
    assert "checks" in data


def test_consistency_evidence_paths_ok(tmp_path: Path) -> None:
    """Evidence index referencing existing artifacts -> evidence_paths_exist ok."""
    pkg = tmp_path / "evid-ok.aieng"
    _make_consistency_pkg(pkg, with_evidence_index=True, evidence_path_exists=True)
    checks = _run_package_consistency_checks(pkg)
    evid = next(c for c in checks if c["id"] == "evidence_paths_exist")
    assert evid["status"] == "ok"


def test_consistency_evidence_paths_warning_missing(tmp_path: Path) -> None:
    """Evidence index entry with missing path -> evidence_paths_exist warning."""
    pkg = tmp_path / "evid-miss.aieng"
    _make_consistency_pkg(pkg, with_evidence_index=True, evidence_path_exists=False)
    checks = _run_package_consistency_checks(pkg)
    evid = next(c for c in checks if c["id"] == "evidence_paths_exist")
    assert evid["status"] == "warning"
    assert "missing_paths" in evid.get("details", {})


def test_consistency_evidence_index_missing_is_warning(tmp_path: Path) -> None:
    """Absent evidence_index.json -> evidence_paths_exist warning, not error."""
    pkg = tmp_path / "evid-absent.aieng"
    _make_consistency_pkg(pkg, with_evidence_index=False)
    checks = _run_package_consistency_checks(pkg)
    evid = next(c for c in checks if c["id"] == "evidence_paths_exist")
    assert evid["status"] == "warning"


def test_consistency_audit_references_ok(tmp_path: Path) -> None:
    """Audit events referencing existing artifacts -> audit_artifact_references ok."""
    pkg = tmp_path / "audit-ok.aieng"
    _make_consistency_pkg(pkg, with_audit_events=True, audit_ref_exists=True)
    checks = _run_package_consistency_checks(pkg)
    audit_chk = next(c for c in checks if c["id"] == "audit_artifact_references")
    assert audit_chk["status"] == "ok"


def test_consistency_audit_references_warning_missing(tmp_path: Path) -> None:
    """Audit events referencing missing internal artifacts -> audit_artifact_references warning."""
    pkg = tmp_path / "audit-miss.aieng"
    _make_consistency_pkg(pkg, with_audit_events=True, audit_ref_exists=False)
    checks = _run_package_consistency_checks(pkg)
    audit_chk = next(c for c in checks if c["id"] == "audit_artifact_references")
    assert audit_chk["status"] == "warning"
    assert "missing_references" in audit_chk.get("details", {})


def test_consistency_field_summary_source_ok(tmp_path: Path) -> None:
    """Field summaries with traceable source artifacts -> field_summary_source_* ok."""
    pkg = tmp_path / "field-ok.aieng"
    _make_consistency_pkg(pkg, with_field_summaries=True, field_source_exists=True)
    checks = _run_package_consistency_checks(pkg)
    for field in ("displacement", "stress"):
        chk = next(c for c in checks if c["id"] == f"field_summary_source_{field}")
        assert chk["status"] == "ok", f"{field}: expected ok, got {chk['status']}"


def test_consistency_field_summary_source_warning_missing(tmp_path: Path) -> None:
    """Field summaries referencing missing source -> field_summary_source_* warning."""
    pkg = tmp_path / "field-miss.aieng"
    _make_consistency_pkg(pkg, with_field_summaries=True, field_source_exists=False)
    checks = _run_package_consistency_checks(pkg)
    for field in ("displacement", "stress"):
        chk = next(c for c in checks if c["id"] == f"field_summary_source_{field}")
        assert chk["status"] == "warning", f"{field}: expected warning, got {chk['status']}"


def test_consistency_revalidation_stale_is_warning_not_error(tmp_path: Path) -> None:
    """Stale revalidation state -> revalidation_status_consistency warning, never error."""
    pkg = tmp_path / "stale.aieng"
    _make_consistency_pkg(
        pkg,
        with_revalidation={
            "requires_revalidation": True,
            "reason": "geometry_changed",
            "current_geometry_revision": 2,
        },
    )
    checks = _run_package_consistency_checks(pkg)
    reval = next(c for c in checks if c["id"] == "revalidation_status_consistency")
    assert reval["status"] == "warning"
    # Must NOT be error — stale is valid state
    assert reval["status"] != "error"


def test_consistency_revalidation_inconsistent_revisions_warning(tmp_path: Path) -> None:
    """requires_revalidation=False but revisions disagree -> warning."""
    pkg = tmp_path / "rev-mismatch.aieng"
    _make_consistency_pkg(
        pkg,
        with_revalidation={
            "requires_revalidation": False,
            "reason": "solver_rerun_completed",
            "current_geometry_revision": 3,
            "last_validated_geometry_revision": 1,
        },
    )
    checks = _run_package_consistency_checks(pkg)
    reval = next(c for c in checks if c["id"] == "revalidation_status_consistency")
    assert reval["status"] == "warning"


def test_consistency_claim_map_absent_ok(tmp_path: Path) -> None:
    """No claim map in package -> claim_map_absent ok."""
    pkg = tmp_path / "noclaim.aieng"
    _make_consistency_pkg(pkg, with_claim_map=False)
    checks = _run_package_consistency_checks(pkg)
    claim_chk = next(c for c in checks if c["id"] == "claim_map_absent")
    assert claim_chk["status"] == "ok"


def test_consistency_top_level_claim_advancement_none(tmp_path: Path) -> None:
    """Consistency endpoint top-level has claim_advancement='none'."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("cons-claim"))
    pkg = project_dir(settings, project["id"]) / "claim.aieng"
    _make_consistency_pkg(pkg)
    project["aieng_file"] = "claim.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/package-consistency")
    assert resp.status_code == 200
    assert resp.json()["claim_advancement"] == "none"


def test_consistency_endpoint_does_not_mutate_package(tmp_path: Path) -> None:
    """Calling GET /package-consistency does not add, remove, or change any ZIP members."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("cons-nomut"))
    pkg = project_dir(settings, project["id"]) / "nomut.aieng"
    _make_consistency_pkg(pkg, with_evidence_index=True, with_audit_events=True)
    project["aieng_file"] = "nomut.aieng"
    save_project(settings, project)

    bytes_before = pkg.read_bytes()
    with zipfile.ZipFile(pkg, "r") as zf:
        names_before = set(zf.namelist())

    resp = client.get(f"/api/projects/{project['id']}/package-consistency")
    assert resp.status_code == 200

    with zipfile.ZipFile(pkg, "r") as zf:
        names_after = set(zf.namelist())

    assert names_before == names_after
    assert pkg.read_bytes() == bytes_before


def test_is_internal_package_path_rejects_absolute() -> None:
    """_is_internal_package_path rejects absolute and external paths."""
    assert not _is_internal_package_path("/etc/passwd")
    assert not _is_internal_package_path("C:\\Windows\\System32\\file.txt")
    assert not _is_internal_package_path("C:/absolute/path.json")
    assert not _is_internal_package_path("")
    assert _is_internal_package_path("results/computed_metrics.json")
    assert _is_internal_package_path("simulation/runs/run_001/solver_run.json")
