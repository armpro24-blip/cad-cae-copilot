"""Artifact review and solver-input deck import endpoints."""

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.main import (
    Settings,
    app,
    create_app,
    default_project,
    get_project,
    project_dir,
    save_project,
)

from _api_support import _WORKSPACE_ROOT, _make_runtime_settings


# ---------------------------------------------------------------------------
# Phase 26 — artifact review endpoint
# ---------------------------------------------------------------------------

def _setup_project_with_package(
    tmp_path: Path,
    package_members: dict[str, bytes],
) -> tuple[TestClient, str]:
    """Build a project with a .aieng package containing the supplied members."""
    from app.main import default_project, project_dir

    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("artifact-review"))
    pkg_dir = project_dir(settings, project["id"]) / "packages"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    pkg_path = pkg_dir / "review.aieng"
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "review"}))
        for name, data in package_members.items():
            zf.writestr(name, data)
    project["aieng_file"] = "packages/review.aieng"
    save_project(settings, project)
    return TestClient(create_app(settings)), project["id"]


def test_artifact_read_returns_parsed_json(tmp_path: Path) -> None:
    payload = {"schema_version": "0.3", "load_cases": [{"id": "lc1"}]}
    client, pid = _setup_project_with_package(
        tmp_path,
        {"results/computed_metrics.json": json.dumps(payload).encode()},
    )

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["path"] == "results/computed_metrics.json"
    assert body["exists"] is True
    assert body["media_type"] == "application/json"
    assert body["size_bytes"] > 0
    assert body["parsed_json"] == payload
    assert "text" in body  # JSON is also returned as text
    assert body["warnings"] == []


def test_artifact_read_returns_text_for_markdown(tmp_path: Path) -> None:
    markdown = "# Result Summary\n\n- max stress: 187.4 MPa\n"
    client, pid = _setup_project_with_package(
        tmp_path,
        {"results/postprocessing_summary.md": markdown.encode("utf-8")},
    )

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "results/postprocessing_summary.md"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert body["media_type"] == "text/markdown"
    assert body["text"] == markdown
    assert "parsed_json" not in body


def test_artifact_read_returns_exists_false_for_missing(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is False
    assert body["path"] == "results/computed_metrics.json"
    assert "size_bytes" not in body
    assert "parsed_json" not in body
    assert "text" not in body


def test_artifact_read_rejects_parent_traversal(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "../../../etc/passwd"},
    )
    assert resp.status_code == 400
    assert "invalid artifact path" in resp.json()["detail"]


def test_artifact_read_rejects_absolute_path(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "/etc/passwd"},
    )
    assert resp.status_code == 400


def test_artifact_read_rejects_backslash(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "results\\computed_metrics.json"},
    )
    assert resp.status_code == 400


def test_artifact_read_rejects_empty_path(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.get(f"/api/projects/{pid}/artifact", params={"path": ""})
    assert resp.status_code == 400


def test_artifact_read_large_text_returns_size_only(tmp_path: Path) -> None:
    # 300 KB markdown exceeds the 256 KB inline cap.
    big_md = ("line " + "x" * 100 + "\n") * 3000
    assert len(big_md.encode("utf-8")) > 256 * 1024
    client, pid = _setup_project_with_package(
        tmp_path,
        {"results/postprocessing_summary.md": big_md.encode("utf-8")},
    )

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "results/postprocessing_summary.md"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert body["size_bytes"] > 256 * 1024
    assert "text" not in body
    assert any("exceeds inline text cap" in w for w in body["warnings"])


def test_artifact_read_binary_suppresses_text(tmp_path: Path) -> None:
    # Synthetic binary blob with embedded NUL bytes inside the first 4 KB.
    binary = b"FRD\x00\x00binary content\x00\x01\x02more"
    client, pid = _setup_project_with_package(
        tmp_path,
        {"simulation/runs/run_001/outputs/result.frd": binary},
    )

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "simulation/runs/run_001/outputs/result.frd"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert body["media_type"] == "application/octet-stream"
    assert "text" not in body
    assert "parsed_json" not in body
    assert any("binary content detected" in w for w in body["warnings"])


def test_artifact_read_invalid_json_returns_warning(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(
        tmp_path,
        {"results/computed_metrics.json": b"{not valid json}"},
    )

    resp = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert "parsed_json" not in body
    assert any("json parse failed" in w for w in body["warnings"])
    assert body["text"] == "{not valid json}"  # text still returned


def test_artifact_read_404_when_package_missing(tmp_path: Path) -> None:
    from app.main import default_project

    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("no-package"))
    client = TestClient(create_app(settings))

    resp = client.get(
        f"/api/projects/{project['id']}/artifact",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 404


def test_artifact_diff_reports_changed_added_removed_paths(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    before = {
        "schema_version": "0.1",
        "load_cases": [{"id": "lc1", "metrics": {"max_stress": 100.0}}],
        "removed_block": {"obsolete": True},
    }
    after = {
        "schema_version": "0.3",
        "load_cases": [
            {"id": "lc1", "metrics": {"max_stress": 187.4}},
            {"id": "lc2"},
        ],
        "added_block": {"new": True},
    }

    resp = client.post(
        f"/api/projects/{pid}/artifact/diff",
        json={"before": before, "after": after},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "/schema_version" in body["changed_paths"]
    assert "/load_cases/0/metrics/max_stress" in body["changed_paths"]
    assert "/load_cases/1" in body["added_paths"]
    assert "/added_block" in body["added_paths"]
    assert "/removed_block" in body["removed_paths"]


def test_artifact_diff_identical_documents_empty(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    doc = {"a": 1, "b": [1, 2, 3], "c": {"d": "x"}}
    resp = client.post(
        f"/api/projects/{pid}/artifact/diff",
        json={"before": doc, "after": doc},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["changed_paths"] == []
    assert body["added_paths"] == []
    assert body["removed_paths"] == []


def test_artifact_diff_rejects_missing_before_after(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.post(
        f"/api/projects/{pid}/artifact/diff",
        json={"before": {"a": 1}},
    )
    assert resp.status_code == 400
    assert "before" in resp.json()["detail"] and "after" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Phase 29 — solver input deck import endpoint
# ---------------------------------------------------------------------------

_FIXTURE_INP_PATH = Path(__file__).resolve().parent / "fixtures" / "minimal_cantilever.inp"


def _read_fixture_inp() -> str:
    return _FIXTURE_INP_PATH.read_text(encoding="utf-8")


def test_solver_input_happy_path_writes_into_package(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    deck = _read_fixture_inp()

    resp = client.post(
        f"/api/projects/{pid}/solver-input",
        json={"text": deck},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["run_id"] == "run_001"
    assert body["artifact"]["path"] == "simulation/runs/run_001/solver_input.inp"
    assert body["artifact"]["kind"] == "solver_input"
    assert body["artifact"]["role"] == "solver_input_deck"
    assert body["artifact"]["size_bytes"] == len(deck.encode("utf-8"))
    assert body["keyword_count"] > 0
    # The fixture deck has *HEADING / *NODE / *ELEMENT / *MATERIAL / *STEP etc.
    assert "HEADING" in body["keywords"]
    assert "NODE" in body["keywords"]
    assert "STEP" in body["keywords"]
    # No missing-block warnings for a complete deck.
    assert all("*NODE" not in w and "*STEP" not in w for w in body["warnings"])

    # The package now contains the deck on disk at the canonical path.
    from app.main import get_project, resolve_project_path

    settings = _make_runtime_settings(tmp_path)
    project = get_project(settings, pid)
    package_path = resolve_project_path(settings, pid, project["aieng_file"])
    with zipfile.ZipFile(package_path, "r") as zf:
        assert "simulation/runs/run_001/solver_input.inp" in zf.namelist()
        assert zf.read("simulation/runs/run_001/solver_input.inp").decode("utf-8") == deck


def test_solver_input_custom_run_id(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    deck = _read_fixture_inp()

    resp = client.post(
        f"/api/projects/{pid}/solver-input",
        json={"text": deck, "run_id": "experiment_42"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == "experiment_42"
    assert body["artifact"]["path"] == "simulation/runs/experiment_42/solver_input.inp"


def test_solver_input_overwrites_existing_by_default(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    deck_a = "*HEADING\nfirst\n*NODE\n1, 0, 0, 0\n*STEP\n*STATIC\n*END STEP\n"
    deck_b = "*HEADING\nsecond\n*NODE\n2, 1, 1, 1\n*STEP\n*STATIC\n*END STEP\n"

    resp1 = client.post(f"/api/projects/{pid}/solver-input", json={"text": deck_a})
    assert resp1.status_code == 200

    resp2 = client.post(f"/api/projects/{pid}/solver-input", json={"text": deck_b})
    assert resp2.status_code == 200

    from app.main import get_project, resolve_project_path

    settings = _make_runtime_settings(tmp_path)
    project = get_project(settings, pid)
    package_path = resolve_project_path(settings, pid, project["aieng_file"])
    with zipfile.ZipFile(package_path, "r") as zf:
        contents = zf.read("simulation/runs/run_001/solver_input.inp").decode("utf-8")
    assert contents == deck_b


def test_solver_input_overwrite_false_conflicts(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    deck = "*HEADING\nfirst\n*NODE\n1, 0, 0, 0\n*STEP\n*STATIC\n*END STEP\n"

    resp1 = client.post(f"/api/projects/{pid}/solver-input", json={"text": deck})
    assert resp1.status_code == 200

    resp2 = client.post(
        f"/api/projects/{pid}/solver-input",
        json={"text": deck, "overwrite": False},
    )
    assert resp2.status_code == 409


def test_solver_input_rejects_empty_text(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.post(f"/api/projects/{pid}/solver-input", json={"text": ""})
    assert resp.status_code == 400
    assert "text" in resp.json()["detail"]


def test_solver_input_rejects_missing_text(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.post(f"/api/projects/{pid}/solver-input", json={})
    assert resp.status_code == 400


def test_solver_input_rejects_non_string_text(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.post(f"/api/projects/{pid}/solver-input", json={"text": 42})
    assert resp.status_code == 400


def test_solver_input_rejects_text_without_keywords(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})

    resp = client.post(
        f"/api/projects/{pid}/solver-input",
        json={"text": "this is not a CalculiX deck\njust prose\n"},
    )
    assert resp.status_code == 400
    assert "CalculiX" in resp.json()["detail"]


def test_solver_input_rejects_run_id_traversal(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    deck = _read_fixture_inp()

    resp = client.post(
        f"/api/projects/{pid}/solver-input",
        json={"text": deck, "run_id": "../etc"},
    )
    assert resp.status_code == 400


def test_solver_input_rejects_run_id_with_slash(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    deck = _read_fixture_inp()

    resp = client.post(
        f"/api/projects/{pid}/solver-input",
        json={"text": deck, "run_id": "run/001"},
    )
    assert resp.status_code == 400


def test_solver_input_rejects_oversized_deck(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    # Build a >10 MB string with a valid header so size triggers before parse.
    header = "*HEADING\noversized\n*NODE\n"
    bulk = ("1, 0.0, 0.0, 0.0\n") * 700_000
    deck = header + bulk
    assert len(deck.encode("utf-8")) > 10 * 1024 * 1024

    resp = client.post(f"/api/projects/{pid}/solver-input", json={"text": deck})
    assert resp.status_code == 413


def test_solver_input_warns_on_incomplete_deck(tmp_path: Path) -> None:
    client, pid = _setup_project_with_package(tmp_path, {})
    # A deck with a keyword but missing *NODE and *STEP — accepted with warnings.
    minimal = "*HEADING\nincomplete\n"

    resp = client.post(f"/api/projects/{pid}/solver-input", json={"text": minimal})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert any("*NODE" in w for w in body["warnings"])
    assert any("*STEP" in w for w in body["warnings"])


def test_solver_input_404_when_package_missing(tmp_path: Path) -> None:
    from app.main import default_project

    settings = _make_runtime_settings(tmp_path)
    project = save_project(settings, default_project("no-package-import"))
    client = TestClient(create_app(settings))

    resp = client.post(
        f"/api/projects/{project['id']}/solver-input",
        json={"text": _read_fixture_inp()},
    )
    assert resp.status_code == 404


def test_solver_input_imported_deck_is_visible_via_artifact_api(tmp_path: Path) -> None:
    """The artifact-read endpoint should surface the just-imported deck so a
    reviewer can confirm what landed inside the package before running it."""
    client, pid = _setup_project_with_package(tmp_path, {})
    deck = _read_fixture_inp()

    post = client.post(f"/api/projects/{pid}/solver-input", json={"text": deck})
    assert post.status_code == 200

    get = client.get(
        f"/api/projects/{pid}/artifact",
        params={"path": "simulation/runs/run_001/solver_input.inp"},
    )
    assert get.status_code == 200
    body = get.json()
    assert body["exists"] is True
    assert body["media_type"] == "text/plain"
    assert body["text"] == deck


def test_llm_test_endpoint_config_ready_without_key(tmp_path: Path) -> None:
    """/api/llm/test returns config_ready=False when API key env is missing."""
    from app.main import Settings, create_app
    from starlette.testclient import TestClient

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    resp = client.post("/api/llm/test", json={
        "llm_config": {"provider": "openai-compatible", "model": "gpt-4o", "api_key_env": "NONEXISTENT_KEY_XYZ"},
        "verify_connection": False,
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["config_ready"] is False
    assert data["api_key_present"] is False
    assert data["connection_verified"] is False
    assert "NONEXISTENT_KEY_XYZ" in data["error_message"]


def test_llm_test_endpoint_no_api_key_in_response(tmp_path: Path) -> None:
    """/api/llm/test must never expose the API key in the response."""
    from app.main import Settings, create_app
    from starlette.testclient import TestClient

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    resp = client.post("/api/llm/test", json={
        "llm_config": {
            "provider": "openai-compatible",
            "model": "gpt-4o",
            "api_key_env": "OPENAI_API_KEY",
            "api_key": "sk-secret123",
        },
        "verify_connection": False,
    })
    assert resp.status_code == 200
    data = resp.json()
    response_text = json.dumps(data)
    assert "sk-secret123" not in response_text


def test_llm_test_endpoint_missing_config_returns_400(tmp_path: Path) -> None:
    """/api/llm/test returns 400 when llm_config is missing."""
    from app.main import Settings, create_app
    from starlette.testclient import TestClient

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    app = create_app(settings)
    client = TestClient(app)

    resp = client.post("/api/llm/test", json={})
    assert resp.status_code == 400


def _make_lifecycle_pkg(pkg_path: Path) -> str:
    """Create a .aieng package with CAE evidence artifacts for lifecycle tests.

    Returns the path of the displacement field summary (used as supporting evidence).
    """
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    cm_path = "results/computed_metrics.json"
    frd_path = "simulation/runs/run_001/outputs/result.frd"
    disp_summary_path = "results/fields/displacement.summary.json"
    stress_summary_path = "results/fields/stress.summary.json"

    members: dict[str, str] = {
        "manifest.json": json.dumps({"model_id": "lifecycle-test"}),
        cm_path: json.dumps({
            "schema_version": "0.1",
            "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
            "load_cases": [{"id": "lc1", "metrics": {
                "max_displacement": {"value": 0.18, "unit": "mm"},
                "max_von_mises_stress": {"value": 92.0, "unit": "MPa"},
            }}],
            "warnings": [],
        }),
        frd_path: "FAKE FRD CONTENT FOR LIFECYCLE TEST",
        "simulation/runs/run_001/solver_run.json": json.dumps({
            "schema_version": "0.1", "run_id": "run_001", "solver": "CalculiX",
            "converged": None, "state": "completed", "return_code": 0,
            "claim_advancement": "none",
        }),
        disp_summary_path: json.dumps({
            "schema_version": "0.1", "field_name": "displacement", "unit": "mm",
            "source": {"source_type": "computed_metrics", "computed_metrics_path": cm_path},
            "stats": {"max_value": 0.18, "min_value": None, "node_count": None, "values_finite": None},
            "evidence_role": "displacement_extrema", "claim_advancement": "none",
        }),
        stress_summary_path: json.dumps({
            "schema_version": "0.1", "field_name": "stress", "unit": "MPa",
            "source": {"source_type": "computed_metrics", "computed_metrics_path": cm_path},
            "stats": {"max_value": 92.0, "min_value": None, "node_count": None, "values_finite": None},
            "evidence_role": "stress_extrema", "claim_advancement": "none",
        }),
        "results/result_summary.json": json.dumps({
            "schema_version": "0.1", "summary_type": "cae_postprocessing",
            "claim_advancement": "none",
        }),
        "results/evidence_index.json": json.dumps({
            "evidence_type": "cae_artifacts",
            "entries": [
                {"id": "cm_entry", "path": cm_path, "kind": "result",
                 "role": "computed_extrema", "exists": True, "supports": ["audit"]},
                {"id": "frd_entry", "path": frd_path, "kind": "solver_raw_output",
                 "role": "solver_raw_output", "exists": True, "supports": ["numerical_result_source"]},
                {"id": "disp_entry", "path": disp_summary_path, "kind": "field",
                 "role": "displacement_extrema", "exists": True,
                 "supports": ["displacement_extrema", "field_evidence", "audit"]},
                {"id": "stress_entry", "path": stress_summary_path, "kind": "field",
                 "role": "stress_extrema", "exists": True,
                 "supports": ["stress_extrema", "field_evidence", "audit"]},
            ],
        }),
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            if isinstance(data, bytes):
                zf.writestr(name, data)
            else:
                zf.writestr(name, data)
    return disp_summary_path


def _setup_lifecycle_project(tmp_path: Path) -> tuple[TestClient, str, Path]:
    """Return (client, project_id, pkg_path) with a lifecycle-test-ready package."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("lifecycle-contract"))
    pkg_path = project_dir(settings, project["id"]) / "lifecycle.aieng"
    _make_lifecycle_pkg(pkg_path)
    project["aieng_file"] = "lifecycle.aieng"
    save_project(settings, project)
    return client, project["id"], pkg_path


def _package_digest(pkg_path: Path) -> tuple[int, bytes]:
    data = pkg_path.read_bytes()
    return len(data), hashlib.sha256(data).digest()


# ---------------------------------------------------------------------------
# Closed-loop Copilot Stepper v0.2 — Multi-loop history & comparison
# ---------------------------------------------------------------------------


def _summary_contract_fields() -> set[str]:
    return {
        "loop_id",
        "status",
        "created_at",
        "updated_at",
        "current_step_id",
        "step_total",
        "step_terminal_count",
        "waiting_for_approval",
        "decision",
        "proposal_summary",
        "verification_status",
        "report_path",
        "stale_artifact_count",
        "warning_count",
        "error_count",
        "metric_summary",
        "target_summary",
        "strictness",
    }


# ---------------------------------------------------------------------------
# Closed-loop Copilot Stepper v0.3 — Report-level diff inside compare panel
# ---------------------------------------------------------------------------


def _highlights_by_id(diff_body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {h["id"]: h for h in (diff_body.get("highlights") or [])}


def _required_highlight_ids() -> set[str]:
    return {
        "approval_decision",
        "proposal",
        "verification_status",
        "stale_artifacts",
        "metric_summary",
        "target_summary",
        "warnings_errors",
        "report_availability",
    }
