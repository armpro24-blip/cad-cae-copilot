"""Metadata contracts, claim proposals, evidence resolver, support packets and review readiness."""

import json
import zipfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.main import (
    CLAIM_PROPOSALS_DIR,
    _STALE_EVIDENCE_CATEGORIES,
    _VALID_PROPOSED_STATUSES,
    _build_audit_event,
    _build_claim_proposal,
    _build_claim_support_packet,
    _build_review_readiness,
    _read_audit_events_from_package,
    _read_claim_proposals_from_package,
    _resolve_evidence_reference,
    _write_claim_proposal_to_package,
    _write_revalidation_status,
    create_app,
    default_project,
    project_dir,
    save_project,
)

from _api_support import (
    _make_computed_metrics_pkg,
    _make_consistency_pkg,
    _make_manifest_pkg,
    _make_patch_settings,
    _make_runtime_settings,
)


# ---------------------------------------------------------------------------
# Runtime metadata contract tests
# ---------------------------------------------------------------------------
# Contract helper functions — reusable assertion libraries for stable shapes.
# Each helper documents intentional omissions where noted.

def _assert_revalidation_status_contract(obj: dict[str, Any]) -> None:
    """Assert state/revalidation_status.json has the required schema_version 0.2 fields."""
    required = {
        "schema_version", "geometry_modified", "requires_revalidation",
        "reason", "triggering_tool", "affected_artifacts", "affected_domains",
        "claim_advancement", "recorded_at",
        "current_geometry_revision", "last_validated_geometry_revision",
        "stale_since_geometry_revision", "validated_by_run_id",
    }
    for field in required:
        assert field in obj, f"revalidation_status artifact missing field: {field!r}"
    assert obj["schema_version"] == "0.2", (
        f"Expected schema_version '0.2', got {obj['schema_version']!r}"
    )
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["requires_revalidation"], bool)
    assert isinstance(obj["affected_artifacts"], list)
    assert isinstance(obj["affected_domains"], list)


def _assert_revalidation_response_contract(obj: dict[str, Any]) -> None:
    """Assert the revalidation_status sub-object injected into API responses.

    This is the shape produced by _build_revalidation_response(), not the raw
    artifact. It intentionally omits schema_version (it's a sub-object), and
    omits geometry_modified / affected_artifacts / reason because those belong
    to the full artifact, not the lightweight API projection.
    """
    required = {
        "requires_revalidation", "claim_advancement",
        "current_geometry_revision", "last_validated_geometry_revision",
        "stale_since_geometry_revision", "validated_by_run_id",
    }
    for field in required:
        assert field in obj, f"revalidation_response sub-object missing field: {field!r}"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["requires_revalidation"], bool)


def _assert_audit_event_contract(obj: dict[str, Any]) -> None:
    """Assert a single audit event has the required schema_version 0.1 fields."""
    required = {
        "schema_version", "event_id", "timestamp", "tool", "event_type",
        "status", "artifacts_written", "evidence_created", "claim_advancement",
    }
    for field in required:
        assert field in obj, f"audit event missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["artifacts_written"], list)
    assert isinstance(obj["evidence_created"], list)
    assert obj["event_id"]


def _assert_audit_events_response_contract(obj: dict[str, Any]) -> None:
    """Assert GET /audit-events response envelope contract."""
    for field in ("schema_version", "project_id", "events", "count", "claim_advancement"):
        assert field in obj, f"audit-events response missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["events"], list)
    assert obj["count"] == len(obj["events"])
    for event in obj["events"]:
        _assert_audit_event_contract(event)


def _assert_artifact_entry_contract(entry: dict[str, Any]) -> None:
    """Assert a single artifact entry in the manifest."""
    for field in ("path", "kind", "category", "exists", "claim_advancement"):
        assert field in entry, f"artifact entry missing field: {field!r}"
    assert entry["claim_advancement"] == "none"
    assert isinstance(entry["exists"], bool)
    assert entry["path"]


def _assert_artifact_manifest_contract(obj: dict[str, Any]) -> None:
    """Assert GET /artifact-manifest response contract."""
    for field in (
        "schema_version", "generated_at", "claim_advancement",
        "artifacts", "artifact_count",
    ):
        assert field in obj, f"artifact-manifest missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["artifacts"], list)
    assert obj["artifact_count"] == len(obj["artifacts"])
    for entry in obj["artifacts"]:
        _assert_artifact_entry_contract(entry)


def _assert_consistency_check_contract(check: dict[str, Any]) -> None:
    """Assert a single package consistency check result."""
    for field in ("id", "status", "message"):
        assert field in check, f"consistency check missing field: {field!r}"
    assert check["status"] in ("ok", "warning", "error"), (
        f"unexpected check status: {check['status']!r}"
    )
    assert check["id"]
    assert check["message"]


def _assert_package_consistency_contract(obj: dict[str, Any]) -> None:
    """Assert GET /package-consistency response contract."""
    for field in ("schema_version", "project_id", "status", "claim_advancement", "checks"):
        assert field in obj, f"package-consistency missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert obj["status"] in ("ok", "warning", "error")
    assert isinstance(obj["checks"], list)
    for check in obj["checks"]:
        _assert_consistency_check_contract(check)


def _assert_cae_fields_list_contract(obj: dict[str, Any]) -> None:
    """Assert GET /cae-result-fields response contract."""
    for field in ("schema_version", "project_id", "available_fields", "claim_advancement"):
        assert field in obj, f"cae-result-fields missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["available_fields"], list)
    for entry in obj["available_fields"]:
        for fld in ("field_name", "unit", "source_type", "source_artifact"):
            assert fld in entry, f"available_fields entry missing: {fld!r}"
    if "revalidation_status" in obj:
        _assert_revalidation_response_contract(obj["revalidation_status"])


def _assert_cae_field_summary_contract(obj: dict[str, Any]) -> None:
    """Assert GET /cae-result-fields/{name} response contract.

    Note: max_value under stats may be None when only computed_metrics is
    available (min_value, node_count, values_finite are None too in that case).
    """
    for field in (
        "schema_version", "field_name", "unit", "source",
        "stats", "evidence_role", "claim_advancement",
    ):
        assert field in obj, f"cae-field-summary missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert "source_type" in obj["source"], "source missing source_type"
    assert "max_value" in obj["stats"], "stats missing max_value"
    if "revalidation_status" in obj:
        _assert_revalidation_response_contract(obj["revalidation_status"])


def _assert_capability_tool_contract(tool: dict[str, Any]) -> None:
    """Assert a single tool entry in the capability profile.

    advances_claims must always be False — this is a hard design contract.
    """
    for field in (
        "name", "implemented", "available", "registered",
        "requires_approval", "writes_artifacts", "produces_evidence",
        "advances_claims",
    ):
        assert field in tool, f"capability tool {tool.get('name', '?')!r} missing field: {field!r}"
    assert isinstance(tool["implemented"], bool)
    assert isinstance(tool["available"], bool)
    assert tool["advances_claims"] is False, (
        f"tool {tool['name']!r} has advances_claims=True — violates claim non-advancement contract"
    )


def _assert_capability_profile_contract(obj: dict[str, Any]) -> None:
    """Assert GET /api/runtime/capabilities response contract."""
    for field in (
        "schema_version", "generated_at", "environment",
        "tools", "result_fields", "claim_policy",
    ):
        assert field in obj, f"capability-profile missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    env = obj["environment"]
    assert "ccx_available" in env
    assert isinstance(obj["tools"], list)
    assert len(obj["tools"]) > 0
    for tool in obj["tools"]:
        _assert_capability_tool_contract(tool)
    cp = obj["claim_policy"]
    assert cp.get("automatic_claim_advancement") is False
    assert cp.get("claim_advancement_requires_explicit_workflow") is True


def _assert_claim_proposal_contract(obj: dict[str, Any]) -> None:
    """Assert a single claim proposal object satisfies the stable schema contract."""
    required = (
        "schema_version", "proposal_id", "claim_id", "proposed_status",
        "status", "supporting_evidence", "rationale", "created_at",
        "created_by_tool", "claim_advancement",
    )
    for field in required:
        assert field in obj, f"claim proposal missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["status"] == "proposed"
    assert obj["claim_advancement"] == "none"
    assert obj["created_by_tool"] == "claims.propose_update"
    assert obj["proposed_status"] in {"supported", "not_supported", "needs_review"}
    assert isinstance(obj["proposal_id"], str) and len(obj["proposal_id"]) > 0
    assert isinstance(obj["claim_id"], str) and len(obj["claim_id"]) > 0
    assert isinstance(obj["rationale"], str) and len(obj["rationale"]) > 0
    assert isinstance(obj["supporting_evidence"], list) and len(obj["supporting_evidence"]) > 0
    assert "T" in obj["created_at"]


def _assert_claim_proposals_list_contract(obj: dict[str, Any]) -> None:
    """Assert GET /api/projects/{id}/claim-proposals response contract."""
    for field in ("schema_version", "project_id", "count", "proposals", "claim_advancement"):
        assert field in obj, f"claim-proposals list missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["proposals"], list)
    assert obj["count"] == len(obj["proposals"])
    for proposal in obj["proposals"]:
        _assert_claim_proposal_contract(proposal)


def _assert_review_readiness_contract(obj: dict[str, Any]) -> None:
    """Assert a review_readiness object satisfies the stable schema contract."""
    for field in ("status", "checks", "claim_advancement"):
        assert field in obj, f"review_readiness missing field: {field!r}"
    assert obj["status"] in {"ready", "warning", "blocked"}
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["checks"], list) and len(obj["checks"]) > 0
    check_ids = {c["id"] for c in obj["checks"]}
    for expected_id in (
        "supporting_evidence_present",
        "no_missing_evidence",
        "stale_evidence",
        "proposal_status_reviewable",
        "claim_map_not_advanced",
    ):
        assert expected_id in check_ids, f"readiness check missing: {expected_id!r}"
    for check in obj["checks"]:
        assert "id" in check
        assert check.get("status") in {"ok", "warning", "blocked"}
        assert "message" in check


def _assert_claim_support_packet_contract(obj: dict[str, Any]) -> None:
    """Assert a claim support packet satisfies the stable schema contract."""
    required = (
        "schema_version", "proposal_id", "proposal_path", "claim_id",
        "proposed_status", "proposal_status", "rationale",
        "supporting_evidence", "evidence_warnings", "stale_evidence_count",
        "missing_evidence_count", "related_audit_events",
        "review_readiness", "claim_advancement",
    )
    for field in required:
        assert field in obj, f"support packet missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert obj["proposal_status"] == "proposed"
    assert obj["proposed_status"] in {"supported", "not_supported", "needs_review"}
    assert isinstance(obj["supporting_evidence"], list)
    assert isinstance(obj["evidence_warnings"], list)
    assert isinstance(obj["stale_evidence_count"], int) and obj["stale_evidence_count"] >= 0
    assert isinstance(obj["missing_evidence_count"], int) and obj["missing_evidence_count"] >= 0
    assert isinstance(obj["related_audit_events"], list)
    _assert_review_readiness_contract(obj["review_readiness"])
    for ref in obj["supporting_evidence"]:
        _assert_evidence_reference_contract(ref)


def _assert_evidence_reference_contract(obj: dict[str, Any]) -> None:
    """Assert a single resolved evidence reference satisfies the stable contract."""
    required = (
        "schema_version", "path", "exists", "in_evidence_index",
        "evidence_index_entry", "manifest_category", "manifest_kind",
        "evidence_role", "requires_revalidation", "current_geometry_revision",
        "last_validated_geometry_revision", "usable_for_claim_proposal",
        "warnings", "claim_advancement",
    )
    for field in required:
        assert field in obj, f"evidence reference missing field: {field!r}"
    assert obj["schema_version"] == "0.1"
    assert obj["claim_advancement"] == "none"
    assert isinstance(obj["exists"], bool)
    assert isinstance(obj["in_evidence_index"], bool)
    assert isinstance(obj["usable_for_claim_proposal"], bool)
    assert isinstance(obj["requires_revalidation"], bool)
    assert isinstance(obj["warnings"], list)
    assert isinstance(obj["path"], str) and len(obj["path"]) > 0
    assert isinstance(obj["manifest_category"], str)
    assert isinstance(obj["manifest_kind"], str)


# ── contract tests ──────────────────────────────────────────────────────────

def test_contract_audit_event_struct(tmp_path: Path) -> None:
    """_build_audit_event produces a dict that satisfies the audit event v0.1 contract."""
    event = _build_audit_event(
        tool="cae.run_solver",
        event_type="solver_run_completed",
        status="completed",
        artifacts_written=["simulation/runs/run_001/solver_run.json"],
        evidence_created=["simulation/runs/run_001/solver_run.json"],
        state_changes={"requires_revalidation": False},
        geometry_revision=1,
        revalidation_status="fresh",
    )
    _assert_audit_event_contract(event)


def test_contract_artifact_manifest_endpoint(tmp_path: Path) -> None:
    """GET /artifact-manifest response satisfies the manifest contract (all entries checked)."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("contract-manifest"))
    pkg = project_dir(settings, project["id"]) / "contract-manifest.aieng"
    _make_manifest_pkg(pkg)
    project["aieng_file"] = "contract-manifest.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/artifact-manifest")
    assert resp.status_code == 200
    _assert_artifact_manifest_contract(resp.json())


def test_contract_package_consistency_endpoint(tmp_path: Path) -> None:
    """GET /package-consistency response satisfies the consistency contract (all checks)."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("contract-cons"))
    pkg = project_dir(settings, project["id"]) / "contract-cons.aieng"
    _make_consistency_pkg(
        pkg,
        with_evidence_index=True,
        with_audit_events=True,
        with_field_summaries=True,
    )
    project["aieng_file"] = "contract-cons.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/package-consistency")
    assert resp.status_code == 200
    _assert_package_consistency_contract(resp.json())


def test_contract_cae_result_fields_list(tmp_path: Path) -> None:
    """GET /cae-result-fields response satisfies the fields-list contract."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("contract-fields-list"))
    pkg = project_dir(settings, project["id"]) / "contract-fields.aieng"
    _make_computed_metrics_pkg(pkg, disp_val=0.42, stress_val=18.5)
    project["aieng_file"] = "contract-fields.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/cae-result-fields")
    assert resp.status_code == 200
    _assert_cae_fields_list_contract(resp.json())


def test_contract_cae_result_field_summary(tmp_path: Path) -> None:
    """GET /cae-result-fields/displacement response satisfies the field-summary contract."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("contract-field-summ"))
    pkg = project_dir(settings, project["id"]) / "contract-field-summ.aieng"
    _make_computed_metrics_pkg(pkg, disp_val=0.35, stress_val=12.0)
    project["aieng_file"] = "contract-field-summ.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project['id']}/cae-result-fields/displacement")
    assert resp.status_code == 200
    _assert_cae_field_summary_contract(resp.json())


def test_contract_capability_profile(tmp_path: Path) -> None:
    """GET /api/runtime/capabilities response satisfies the capability profile contract."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/runtime/capabilities")
    assert resp.status_code == 200
    _assert_capability_profile_contract(resp.json())


def test_contract_capability_profile_no_tool_advances_claims(tmp_path: Path) -> None:
    """Every tool in the capability profile has advances_claims=False."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/runtime/capabilities")
    assert resp.status_code == 200
    for tool in resp.json()["tools"]:
        assert tool.get("advances_claims") is False, (
            f"Tool {tool.get('name')!r} has advances_claims=True"
        )


def test_contract_reads_do_not_mutate_package(tmp_path: Path) -> None:
    """All read-only metadata endpoints leave the ZIP namelist unchanged."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("contract-nomut"))
    pkg = project_dir(settings, project["id"]) / "contract-nomut.aieng"
    _make_consistency_pkg(pkg, with_evidence_index=True, with_audit_events=True)
    project["aieng_file"] = "contract-nomut.aieng"
    save_project(settings, project)

    with zipfile.ZipFile(pkg, "r") as zf:
        names_before = set(zf.namelist())

    pid = project["id"]
    for url in (
        f"/api/projects/{pid}/audit-events",
        f"/api/projects/{pid}/artifact-manifest",
        f"/api/projects/{pid}/package-consistency",
    ):
        client.get(url)

    with zipfile.ZipFile(pkg, "r") as zf:
        names_after = set(zf.namelist())

    assert names_before == names_after


def test_contract_no_claim_map_created_by_metadata_endpoints(tmp_path: Path) -> None:
    """None of the read-only metadata endpoints create a claim map in the package."""
    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("contract-noclaim"))
    pkg = project_dir(settings, project["id"]) / "contract-noclaim.aieng"
    _make_consistency_pkg(pkg)
    project["aieng_file"] = "contract-noclaim.aieng"
    save_project(settings, project)

    pid = project["id"]
    for url in (
        f"/api/projects/{pid}/audit-events",
        f"/api/projects/{pid}/artifact-manifest",
        f"/api/projects/{pid}/package-consistency",
    ):
        client.get(url)

    with zipfile.ZipFile(pkg, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


# ---------------------------------------------------------------------------
# Claim proposal tests
# ---------------------------------------------------------------------------

def _make_claim_proposal_pkg(pkg_path: Path, *, with_evidence: bool = True) -> str:
    """Create a minimal .aieng package for claim proposal tests.

    Returns the path of the evidence artifact written (used as supporting_evidence).
    """
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path = "results/computed_metrics.json"
    members: dict[str, str] = {
        "manifest.json": json.dumps({"model_id": "claim-proposal-test"}),
        evidence_path: json.dumps({"schema_version": "0.1", "load_cases": []}),
    }
    if with_evidence:
        members["results/evidence_index.json"] = json.dumps({
            "evidence_type": "cae_artifacts",
            "entries": [
                {
                    "id": "computed_metrics_entry",
                    "path": evidence_path,
                    "kind": "result",
                    "role": "computed_extrema",
                    "exists": True,
                    "supports": ["audit"],
                }
            ],
        })
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return evidence_path


def _setup_claim_proposal_project(tmp_path: Path) -> tuple[TestClient, str, Path]:
    """Return (client, project_id, pkg_path) with a claim-proposal-ready package."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("claim-proposal"))
    pkg_path = project_dir(settings, project["id"]) / "claim-proposal.aieng"
    evidence_path = _make_claim_proposal_pkg(pkg_path)
    project["aieng_file"] = "claim-proposal.aieng"
    save_project(settings, project)
    return client, project["id"], pkg_path


def test_claim_proposal_creates_artifact(tmp_path: Path) -> None:
    """POST /claim-proposals writes claims/proposals/{id}.json into the package."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "structural_integrity",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Stress within allowable limits per computed metrics.",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    proposal_path = data["proposal_path"]
    assert proposal_path.startswith(f"{CLAIM_PROPOSALS_DIR}/")
    assert proposal_path.endswith(".json")

    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert proposal_path in zf.namelist()


def test_claim_proposal_response_claim_advancement_none(tmp_path: Path) -> None:
    """POST /claim-proposals response always carries claim_advancement: 'none'."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "load_path",
            "proposed_status": "needs_review",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Load path not yet fully verified.",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["claim_advancement"] == "none"


def test_claim_proposal_artifact_contract_fields(tmp_path: Path) -> None:
    """Proposal artifact contains all required contract fields."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "fatigue_life",
            "proposed_status": "not_supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Insufficient cycle data.",
        },
    )
    assert resp.status_code == 200
    proposal_path = resp.json()["proposal_path"]

    with zipfile.ZipFile(pkg_path, "r") as zf:
        artifact = json.loads(zf.read(proposal_path))

    assert artifact["schema_version"] == "0.1"
    assert artifact["claim_id"] == "fatigue_life"
    assert artifact["proposed_status"] == "not_supported"
    assert artifact["status"] == "proposed"
    assert artifact["claim_advancement"] == "none"
    assert artifact["created_by_tool"] == "claims.propose_update"
    assert isinstance(artifact["proposal_id"], str) and len(artifact["proposal_id"]) > 0
    assert isinstance(artifact["created_at"], str) and "T" in artifact["created_at"]
    assert isinstance(artifact["supporting_evidence"], list)
    assert isinstance(artifact["rationale"], str) and len(artifact["rationale"]) > 0


def test_claim_proposal_references_existing_evidence(tmp_path: Path) -> None:
    """POST /claim-proposals succeeds when supporting evidence exists in the package."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "displacement_ok",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Displacement below 5 mm threshold.",
        },
    )
    assert resp.status_code == 200
    proposal = resp.json()["proposal"]
    assert "results/computed_metrics.json" in proposal["supporting_evidence"]


def test_claim_proposal_missing_evidence_returns_400(tmp_path: Path) -> None:
    """POST /claim-proposals returns 400 when a supporting evidence path is absent."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "some_claim",
            "proposed_status": "supported",
            "supporting_evidence": ["simulation/runs/run_001/outputs/result.frd"],
            "rationale": "FRD confirms convergence.",
        },
    )
    assert resp.status_code == 400
    assert "supporting_evidence" in resp.json()["detail"].lower()


def test_claim_proposal_empty_rationale_returns_400(tmp_path: Path) -> None:
    """POST /claim-proposals returns 400 when rationale is blank."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "some_claim",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "   ",
        },
    )
    assert resp.status_code == 400
    assert "rationale" in resp.json()["detail"].lower()


def test_claim_proposal_invalid_status_returns_400(tmp_path: Path) -> None:
    """POST /claim-proposals returns 400 for proposed_status not in the allowed set."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "some_claim",
            "proposed_status": "validated",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "All checks passed.",
        },
    )
    assert resp.status_code == 400
    assert "proposed_status" in resp.json()["detail"].lower()


def test_claim_proposal_audit_event_appended(tmp_path: Path) -> None:
    """POST /claim-proposals appends a claim_proposal_created audit event."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "stress_check",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Max stress within limits.",
        },
    )
    assert resp.status_code == 200

    events = _read_audit_events_from_package(pkg_path)
    assert len(events) >= 1
    last = events[-1]
    assert last["event_type"] == "claim_proposal_created"
    assert last["tool"] == "claims.propose_update"
    assert last["claim_advancement"] == "none"
    assert last["status"] in ("completed", "ok")


def test_claim_proposal_classified_in_manifest(tmp_path: Path) -> None:
    """Artifact manifest classifies claims/proposals/*.json as claim_proposal."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "yield_margin",
            "proposed_status": "needs_review",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Margin needs independent review.",
        },
    )
    assert resp.status_code == 200

    manifest_resp = client.get(f"/api/projects/{pid}/artifact-manifest")
    assert manifest_resp.status_code == 200
    manifest = manifest_resp.json()

    proposal_entries = [
        e for e in manifest["artifacts"]
        if e.get("category") == "claim_proposal"
    ]
    assert len(proposal_entries) == 1
    assert proposal_entries[0]["kind"] == "claim_proposal"


def test_claim_proposal_consistency_check_accepts_proposal(tmp_path: Path) -> None:
    """Package consistency check reports ok when a well-formed proposal is present."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "stiffness_ok",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Stiffness meets spec.",
        },
    )

    checks_resp = client.get(f"/api/projects/{pid}/package-consistency")
    assert checks_resp.status_code == 200
    checks = checks_resp.json()

    proposal_check = next(
        (c for c in checks["checks"] if c["id"] == "claim_proposals"), None
    )
    assert proposal_check is not None
    assert proposal_check["status"] == "ok"


def test_claim_proposal_no_claim_map_created(tmp_path: Path) -> None:
    """POST /claim-proposals never writes ai/claim_map.json or results/claim_map.json."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "safety_factor",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Safety factor > 1.5.",
        },
    )

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_capability_profile_includes_claims_propose_update(tmp_path: Path) -> None:
    """Capability profile endpoint lists claims.propose_update."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/runtime/capabilities")
    assert resp.status_code == 200
    caps = resp.json()

    tool_names = [t["name"] for t in caps.get("tools", [])]
    assert "claims.propose_update" in tool_names


def test_capability_claims_propose_update_advances_claims_false(tmp_path: Path) -> None:
    """claims.propose_update capability entry has advances_claims: false."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/runtime/capabilities")
    assert resp.status_code == 200
    caps = resp.json()

    tool = next(
        (t for t in caps.get("tools", []) if t["name"] == "claims.propose_update"),
        None,
    )
    assert tool is not None
    assert tool["advances_claims"] is False
    assert tool["creates_proposal"] is True
    assert tool["requires_explicit_acceptance_workflow"] is True


def test_build_claim_proposal_unit() -> None:
    """_build_claim_proposal produces a well-formed proposal dict."""
    proposal = _build_claim_proposal(
        claim_id="test_claim",
        proposed_status="supported",
        supporting_evidence=["results/computed_metrics.json"],
        rationale="Test rationale.",
    )
    assert proposal["schema_version"] == "0.1"
    assert proposal["status"] == "proposed"
    assert proposal["claim_advancement"] == "none"
    assert proposal["proposed_status"] == "supported"
    assert proposal["claim_id"] == "test_claim"
    assert proposal["created_by_tool"] == "claims.propose_update"
    assert isinstance(proposal["proposal_id"], str)


def test_valid_proposed_statuses_set() -> None:
    """_VALID_PROPOSED_STATUSES contains the expected values and no extras."""
    assert "supported" in _VALID_PROPOSED_STATUSES
    assert "not_supported" in _VALID_PROPOSED_STATUSES
    assert "needs_review" in _VALID_PROPOSED_STATUSES
    assert "validated" not in _VALID_PROPOSED_STATUSES
    assert "accepted" not in _VALID_PROPOSED_STATUSES


# ---------------------------------------------------------------------------
# Claim proposal inspection tests (read-only list/read endpoints)
# ---------------------------------------------------------------------------

def test_list_proposals_empty_when_none_exist(tmp_path: Path) -> None:
    """GET /claim-proposals returns empty list for a package with no proposals."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.get(f"/api/projects/{pid}/claim-proposals")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 0
    assert data["proposals"] == []
    assert data["claim_advancement"] == "none"


def test_list_proposals_returns_created_proposal(tmp_path: Path) -> None:
    """Creating a proposal then listing returns it."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "load_path",
            "proposed_status": "needs_review",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Load path under review.",
        },
    )

    resp = client.get(f"/api/projects/{pid}/claim-proposals")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 1
    assert len(data["proposals"]) == 1
    assert data["proposals"][0]["claim_id"] == "load_path"


def test_list_proposals_contract(tmp_path: Path) -> None:
    """GET /claim-proposals response satisfies the list contract."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "structural_integrity",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Stress within limits.",
        },
    )

    resp = client.get(f"/api/projects/{pid}/claim-proposals")
    assert resp.status_code == 200
    _assert_claim_proposals_list_contract(resp.json())


def test_get_proposal_by_id_returns_artifact(tmp_path: Path) -> None:
    """GET /claim-proposals/{id} returns the same artifact written by POST."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    create_resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "fatigue_life",
            "proposed_status": "not_supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Insufficient cycle data.",
        },
    )
    assert create_resp.status_code == 200
    proposal_id = create_resp.json()["proposal"]["proposal_id"]

    read_resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}")
    assert read_resp.status_code == 200
    data = read_resp.json()
    assert data["proposal"]["proposal_id"] == proposal_id
    assert data["proposal"]["claim_id"] == "fatigue_life"
    assert data["proposal_path"] == f"{CLAIM_PROPOSALS_DIR}/{proposal_id}.json"
    assert data["claim_advancement"] == "none"


def test_get_proposal_by_id_contract(tmp_path: Path) -> None:
    """GET /claim-proposals/{id} response satisfies the proposal contract."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    create_resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "yield_margin",
            "proposed_status": "needs_review",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Margin requires independent review.",
        },
    )
    proposal_id = create_resp.json()["proposal"]["proposal_id"]

    read_resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}")
    assert read_resp.status_code == 200
    _assert_claim_proposal_contract(read_resp.json()["proposal"])


def test_get_proposal_missing_id_returns_404(tmp_path: Path) -> None:
    """GET /claim-proposals/{id} returns 404 for an unknown proposal_id."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.get(f"/api/projects/{pid}/claim-proposals/nonexistentid12345")
    assert resp.status_code == 404


def test_list_proposals_claim_advancement_none(tmp_path: Path) -> None:
    """List endpoint always carries claim_advancement: 'none'."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    resp = client.get(f"/api/projects/{pid}/claim-proposals")
    assert resp.status_code == 200
    assert resp.json()["claim_advancement"] == "none"


def test_get_proposal_claim_advancement_none(tmp_path: Path) -> None:
    """Read-by-id endpoint always carries claim_advancement: 'none'."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    create_resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "displacement_ok",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Displacement within spec.",
        },
    )
    proposal_id = create_resp.json()["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}")
    assert resp.status_code == 200
    assert resp.json()["claim_advancement"] == "none"


def test_list_proposals_does_not_mutate_package(tmp_path: Path) -> None:
    """GET /claim-proposals does not modify the package ZIP."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    names_before = set(zipfile.ZipFile(pkg_path, "r").namelist())
    client.get(f"/api/projects/{pid}/claim-proposals")
    names_after = set(zipfile.ZipFile(pkg_path, "r").namelist())

    assert names_before == names_after


def test_get_proposal_does_not_mutate_package(tmp_path: Path) -> None:
    """GET /claim-proposals/{id} does not modify the package ZIP."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    create_resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "some_claim",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Within allowable limits.",
        },
    )
    proposal_id = create_resp.json()["proposal"]["proposal_id"]

    names_before = set(zipfile.ZipFile(pkg_path, "r").namelist())
    client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}")
    names_after = set(zipfile.ZipFile(pkg_path, "r").namelist())

    assert names_before == names_after


def test_list_proposals_no_claim_map_created(tmp_path: Path) -> None:
    """GET /claim-proposals does not create ai/claim_map.json or results/claim_map.json."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    client.get(f"/api/projects/{pid}/claim-proposals")

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_get_proposal_no_claim_map_created(tmp_path: Path) -> None:
    """GET /claim-proposals/{id} does not create claim maps."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    create_resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "safety_factor",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Safety factor > 1.5.",
        },
    )
    proposal_id = create_resp.json()["proposal"]["proposal_id"]

    client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}")

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_list_proposals_ordering_deterministic(tmp_path: Path) -> None:
    """Multiple proposals are returned in deterministic created_at / proposal_id order."""
    client, pid, _ = _setup_claim_proposal_project(tmp_path)

    ids = []
    for claim in ("claim_a", "claim_b", "claim_c"):
        resp = client.post(
            f"/api/projects/{pid}/claim-proposals",
            json={
                "claim_id": claim,
                "proposed_status": "needs_review",
                "supporting_evidence": ["results/computed_metrics.json"],
                "rationale": f"Review needed for {claim}.",
            },
        )
        ids.append(resp.json()["proposal"]["proposal_id"])

    list_resp = client.get(f"/api/projects/{pid}/claim-proposals")
    assert list_resp.status_code == 200
    data = list_resp.json()
    assert data["count"] == 3
    returned_ids = [p["proposal_id"] for p in data["proposals"]]
    # Order is deterministic: same call returns same order
    list_resp2 = client.get(f"/api/projects/{pid}/claim-proposals")
    returned_ids2 = [p["proposal_id"] for p in list_resp2.json()["proposals"]]
    assert returned_ids == returned_ids2


def test_read_claim_proposals_from_package_unit(tmp_path: Path) -> None:
    """_read_claim_proposals_from_package returns proposals sorted by created_at."""
    pkg = tmp_path / "proposals.aieng"
    _make_claim_proposal_pkg(pkg)

    proposal_a = _build_claim_proposal(
        claim_id="a", proposed_status="supported",
        supporting_evidence=["results/computed_metrics.json"], rationale="A.",
    )
    proposal_b = _build_claim_proposal(
        claim_id="b", proposed_status="needs_review",
        supporting_evidence=["results/computed_metrics.json"], rationale="B.",
    )
    _write_claim_proposal_to_package(pkg, proposal_a)
    _write_claim_proposal_to_package(pkg, proposal_b)

    proposals = _read_claim_proposals_from_package(pkg)
    assert len(proposals) == 2
    for p in proposals:
        _assert_claim_proposal_contract(p)
    # created_at is monotonically non-decreasing
    assert proposals[0]["created_at"] <= proposals[1]["created_at"]


def test_contract_claim_proposal_artifact(tmp_path: Path) -> None:
    """Proposal artifact written to the package satisfies the contract helper."""
    client, pid, pkg_path = _setup_claim_proposal_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "contract_check",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Validated by contract test.",
        },
    )
    assert resp.status_code == 200
    proposal_path = resp.json()["proposal_path"]

    with zipfile.ZipFile(pkg_path, "r") as zf:
        artifact = json.loads(zf.read(proposal_path))
    _assert_claim_proposal_contract(artifact)


# ---------------------------------------------------------------------------
# Evidence reference resolver tests
# ---------------------------------------------------------------------------

def _make_evidence_resolver_pkg(pkg_path: Path, *, with_revalidation: bool = False) -> None:
    """Create a .aieng package with field summaries and an evidence index for resolver tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    cm_path = "results/computed_metrics.json"
    frd_path = "simulation/runs/run_001/outputs/result.frd"
    members = {
        "manifest.json": json.dumps({"model_id": "resolver-test"}),
        cm_path: json.dumps({"schema_version": "0.1", "load_cases": []}),
        frd_path: "FAKE FRD CONTENT",
        "results/fields/displacement.summary.json": json.dumps({
            "schema_version": "0.1",
            "field_name": "displacement",
            "unit": "mm",
            "source": {"source_type": "computed_metrics", "computed_metrics_path": cm_path},
            "stats": {"max_value": 0.42},
            "evidence_role": "displacement_extrema",
            "claim_advancement": "none",
        }),
        "results/evidence_index.json": json.dumps({
            "evidence_type": "cae_artifacts",
            "entries": [
                {
                    "id": "cm_entry",
                    "path": cm_path,
                    "kind": "result",
                    "role": "computed_extrema",
                    "exists": True,
                    "supports": ["audit"],
                },
                {
                    "id": "frd_entry",
                    "path": frd_path,
                    "kind": "solver_raw_output",
                    "role": "solver_raw_output",
                    "exists": True,
                    "supports": ["numerical_result_source"],
                },
            ],
        }),
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    if with_revalidation:
        _write_revalidation_status(
            pkg_path,
            requires_revalidation=True,
            reason="geometry_changed",
            triggering_tool="cad.edit_parameter",
            affected_artifacts=["results/result_summary.json"],
            current_geometry_revision=2,
            last_validated_geometry_revision=1,
        )


def _setup_resolver_project(tmp_path: Path, *, stale: bool = False) -> tuple[TestClient, str, Path]:
    """Return (client, project_id, pkg_path) for resolver tests."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("evidence-resolver"))
    pkg_path = project_dir(settings, project["id"]) / "evidence-resolver.aieng"
    _make_evidence_resolver_pkg(pkg_path, with_revalidation=stale)
    project["aieng_file"] = "evidence-resolver.aieng"
    save_project(settings, project)
    return client, project["id"], pkg_path


def _setup_evidence_lifecycle_rollup_project(tmp_path: Path) -> tuple[TestClient, str, Path]:
    """Return a package with stale, unsupported, claim-linked, and missing evidence."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("evidence-lifecycle"))
    pkg_path = project_dir(settings, project["id"]) / "evidence-lifecycle.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    cm_path = "results/computed_metrics.json"
    frd_path = "simulation/runs/run_001/outputs/result.frd"
    members: dict[str, str | bytes] = {
        "manifest.json": json.dumps({"model_id": "lifecycle-test"}),
        "geometry/generated.step": "ISO-10303-21;\nEND-ISO-10303-21;\n",
        "geometry/topology_map.json": json.dumps({"entities": []}),
        cm_path: json.dumps({"schema_version": "0.1", "load_cases": []}),
        frd_path: b"FRD\x00BINARY",
        "simulation/runs/run_001/solver_run.json": json.dumps({
            "schema_version": "0.1",
            "status": "completed",
            "solver": "ccx",
        }),
        "results/evidence_index.json": json.dumps({
            "evidence_type": "cae_artifacts",
            "entries": [
                {
                    "id": "cm_entry",
                    "path": cm_path,
                    "kind": "result",
                    "role": "computed_extrema",
                    "exists": True,
                    "supports": ["stress_claim"],
                }
            ],
        }),
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    _write_revalidation_status(
        pkg_path,
        requires_revalidation=True,
        reason="geometry_changed",
        triggering_tool="cad.edit_parameter",
        affected_artifacts=[cm_path, frd_path],
        current_geometry_revision=2,
        last_validated_geometry_revision=1,
    )
    proposal = _build_claim_proposal(
        claim_id="stress_limit_review",
        proposed_status="needs_review",
        supporting_evidence=[cm_path],
        rationale="Computed stress evidence exists but must be reviewed after geometry changes.",
    )
    _write_claim_proposal_to_package(pkg_path, proposal)

    project["aieng_file"] = "evidence-lifecycle.aieng"
    save_project(settings, project)
    return client, project["id"], pkg_path


def test_evidence_lifecycle_surfaces_core_states(tmp_path: Path) -> None:
    """Lifecycle rollup distinguishes stale, unsupported, claim-linked, and missing evidence."""
    client, pid, _ = _setup_evidence_lifecycle_rollup_project(tmp_path)

    resp = client.get(f"/api/projects/{pid}/evidence-lifecycle")
    assert resp.status_code == 200
    data = resp.json()

    assert data["schema_version"] == "0.1"
    assert data["claim_advancement"] == "none"
    assert data["status"] == "warning"
    assert data["summary"]["stale"] >= 1
    assert data["summary"]["unsupported"] >= 1
    assert data["summary"]["claim_supporting"] >= 1
    assert data["summary"]["missing"] >= 1
    assert data["governance"]["automatic_claim_advancement"] is False
    assert data["governance"]["unsupported_evidence_is_not_claim_support"] is True

    by_path = {item["path"]: item for item in data["evidence"]}
    computed = by_path["results/computed_metrics.json"]
    assert computed["primary_state"] == "stale"
    assert "claim_supporting" in computed["lifecycle_states"]
    assert computed["supports_claim_proposal"] is True

    frd = by_path["simulation/runs/run_001/outputs/result.frd"]
    assert frd["primary_state"] == "unsupported"
    assert frd["usable_for_claim_proposal"] is False
    assert "unsupported by the field viewer" in frd["unsupported_reason"]

    missing_paths = {item["path"] for item in data["missing_evidence"]}
    assert "graph/feature_graph.json" in missing_paths
    assert "simulation/setup.{yaml,json}" in missing_paths


def test_evidence_lifecycle_endpoint_does_not_mutate_package(tmp_path: Path) -> None:
    """GET /evidence-lifecycle is read-only and does not rewrite the package."""
    client, pid, pkg_path = _setup_evidence_lifecycle_rollup_project(tmp_path)
    before = pkg_path.read_bytes()

    resp = client.get(f"/api/projects/{pid}/evidence-lifecycle")

    assert resp.status_code == 200
    assert pkg_path.read_bytes() == before


def test_evidence_lifecycle_endpoint_404_when_no_package(tmp_path: Path) -> None:
    """GET /evidence-lifecycle returns 404 when no .aieng package is registered."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("lifecycle-404"))

    resp = client.get(f"/api/projects/{project['id']}/evidence-lifecycle")

    assert resp.status_code == 404


def test_resolve_existing_field_summary(tmp_path: Path) -> None:
    """Resolving a field summary artifact that exists returns exists=True."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/fields/displacement.summary.json"},
    )
    assert resp.status_code == 200
    data = resp.json()
    resolved = data["resolved"]
    assert resolved["exists"] is True
    assert resolved["manifest_category"] == "field_summary"
    assert resolved["manifest_kind"] == "field"
    assert resolved["evidence_role"] == "displacement_extrema"
    assert resolved["claim_advancement"] == "none"
    assert resolved["usable_for_claim_proposal"] is True


def test_resolve_existing_frd_artifact(tmp_path: Path) -> None:
    """Resolving a solver FRD artifact that exists returns the correct classification."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "simulation/runs/run_001/outputs/result.frd"},
    )
    assert resp.status_code == 200
    resolved = resp.json()["resolved"]
    assert resolved["exists"] is True
    assert resolved["manifest_category"] == "solver_output"
    assert resolved["manifest_kind"] == "solver_raw_output"
    assert resolved["in_evidence_index"] is True
    assert resolved["usable_for_claim_proposal"] is True


def test_resolve_path_in_evidence_index(tmp_path: Path) -> None:
    """Resolving a path listed in the evidence index sets in_evidence_index=True."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    resolved = resp.json()["resolved"]
    assert resolved["in_evidence_index"] is True
    assert resolved["evidence_index_entry"] is not None
    assert resolved["evidence_index_entry"]["path"] == "results/computed_metrics.json"


def test_resolve_missing_path_returns_200_with_exists_false(tmp_path: Path) -> None:
    """Resolving a path absent from the package returns 200 with exists=False and a warning."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "simulation/runs/run_999/outputs/result.frd"},
    )
    assert resp.status_code == 200
    resolved = resp.json()["resolved"]
    assert resolved["exists"] is False
    assert resolved["in_evidence_index"] is False
    assert resolved["usable_for_claim_proposal"] is False
    assert "path_not_found_in_package_or_evidence_index" in resolved["warnings"]


def test_resolve_empty_path_returns_400(tmp_path: Path) -> None:
    """Resolving with an empty path returns 400."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "   "},
    )
    assert resp.status_code == 400


def test_resolve_missing_package_returns_404(tmp_path: Path) -> None:
    """Resolving against a project with no package returns 404."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("no-pkg-resolver"))

    resp = client.get(
        f"/api/projects/{project['id']}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 404


def test_resolve_stale_evidence_includes_warning(tmp_path: Path) -> None:
    """Stale revalidation status causes stale CAE output to include a staleness warning."""
    client, pid, _ = _setup_resolver_project(tmp_path, stale=True)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    resolved = resp.json()["resolved"]
    assert resolved["requires_revalidation"] is True
    assert "evidence_from_stale_geometry_state" in resolved["warnings"]


def test_resolve_stale_evidence_still_exists(tmp_path: Path) -> None:
    """Stale evidence is not marked as non-existent; exists remains True."""
    client, pid, _ = _setup_resolver_project(tmp_path, stale=True)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    resolved = resp.json()["resolved"]
    assert resolved["exists"] is True
    assert resolved["usable_for_claim_proposal"] is True


def test_resolve_endpoint_does_not_mutate_package(tmp_path: Path) -> None:
    """GET /evidence-references/resolve does not modify the package ZIP."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)

    names_before = set(zipfile.ZipFile(pkg_path, "r").namelist())
    client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/fields/displacement.summary.json"},
    )
    names_after = set(zipfile.ZipFile(pkg_path, "r").namelist())
    assert names_before == names_after


def test_resolve_endpoint_no_claim_map_created(tmp_path: Path) -> None:
    """GET /evidence-references/resolve does not create claim maps."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)

    client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_resolve_endpoint_claim_advancement_none(tmp_path: Path) -> None:
    """Resolver endpoint always carries claim_advancement: 'none'."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    assert resp.json()["claim_advancement"] == "none"
    assert resp.json()["resolved"]["claim_advancement"] == "none"


def test_claim_proposal_creation_rejects_truly_missing_evidence(tmp_path: Path) -> None:
    """Proposal creation still rejects evidence paths absent from package and evidence index."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "missing_ev",
            "proposed_status": "supported",
            "supporting_evidence": ["nonexistent/artifact.json"],
            "rationale": "This evidence does not exist.",
        },
    )
    assert resp.status_code == 400
    assert "supporting_evidence" in resp.json()["detail"].lower()


def test_claim_proposal_creation_accepts_resolvable_existing_evidence(tmp_path: Path) -> None:
    """Proposal creation succeeds when supporting evidence is resolvable (exists in package)."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "displacement_ok",
            "proposed_status": "supported",
            "supporting_evidence": ["results/fields/displacement.summary.json"],
            "rationale": "Displacement summary confirms extrema.",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["claim_advancement"] == "none"


def test_resolve_evidence_reference_unit_existing(tmp_path: Path) -> None:
    """_resolve_evidence_reference returns correct fields for an existing path."""
    pkg_names = {
        "results/computed_metrics.json",
        "results/evidence_index.json",
    }
    evidence_entries = [
        {"path": "results/computed_metrics.json", "kind": "result", "role": "computed_extrema"},
    ]
    resolved = _resolve_evidence_reference(
        path="results/computed_metrics.json",
        pkg_names=pkg_names,
        evidence_entries=evidence_entries,
        revalidation_status=None,
    )
    assert resolved["exists"] is True
    assert resolved["in_evidence_index"] is True
    assert resolved["manifest_category"] == "solver_output"
    assert resolved["usable_for_claim_proposal"] is True
    assert resolved["requires_revalidation"] is False
    assert resolved["warnings"] == []
    assert resolved["claim_advancement"] == "none"


def test_resolve_evidence_reference_unit_missing(tmp_path: Path) -> None:
    """_resolve_evidence_reference returns usable=False for a path not in package or index."""
    resolved = _resolve_evidence_reference(
        path="nonexistent/artifact.json",
        pkg_names={"manifest.json"},
        evidence_entries=[],
        revalidation_status=None,
    )
    assert resolved["exists"] is False
    assert resolved["in_evidence_index"] is False
    assert resolved["usable_for_claim_proposal"] is False
    assert "path_not_found_in_package_or_evidence_index" in resolved["warnings"]


def test_resolve_evidence_reference_unit_stale(tmp_path: Path) -> None:
    """_resolve_evidence_reference adds stale warning for downstream CAE outputs."""
    pkg_names = {"results/computed_metrics.json"}
    resolved = _resolve_evidence_reference(
        path="results/computed_metrics.json",
        pkg_names=pkg_names,
        evidence_entries=[],
        revalidation_status={"requires_revalidation": True, "current_geometry_revision": 2},
    )
    assert resolved["exists"] is True
    assert resolved["requires_revalidation"] is True
    assert resolved["current_geometry_revision"] == 2
    assert "evidence_from_stale_geometry_state" in resolved["warnings"]
    assert resolved["usable_for_claim_proposal"] is True  # stale is still usable


def test_stale_evidence_categories_set() -> None:
    """_STALE_EVIDENCE_CATEGORIES contains the expected downstream output categories."""
    assert "solver_output" in _STALE_EVIDENCE_CATEGORIES
    assert "summary" in _STALE_EVIDENCE_CATEGORIES
    assert "field_summary" in _STALE_EVIDENCE_CATEGORIES
    assert "evidence_index" in _STALE_EVIDENCE_CATEGORIES
    assert "geometry" not in _STALE_EVIDENCE_CATEGORIES
    assert "package" not in _STALE_EVIDENCE_CATEGORIES


def test_contract_evidence_reference_resolver(tmp_path: Path) -> None:
    """Evidence reference resolver response satisfies the contract helper."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(
        f"/api/projects/{pid}/evidence-references/resolve",
        params={"path": "results/computed_metrics.json"},
    )
    assert resp.status_code == 200
    _assert_evidence_reference_contract(resp.json()["resolved"])


def test_consistency_check_passes_with_resolvable_proposal_evidence(tmp_path: Path) -> None:
    """Package consistency check still reports ok for proposals with resolvable evidence."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)

    client.post(
        f"/api/projects/{pid}/claim-proposals",
        json={
            "claim_id": "stress_ok",
            "proposed_status": "supported",
            "supporting_evidence": ["results/computed_metrics.json"],
            "rationale": "Stress within allowable limits.",
        },
    )

    checks_resp = client.get(f"/api/projects/{pid}/package-consistency")
    assert checks_resp.status_code == 200
    checks = checks_resp.json()
    proposal_check = next(
        (c for c in checks["checks"] if c["id"] == "claim_proposals"), None
    )
    assert proposal_check is not None
    assert proposal_check["status"] == "ok"


# ---------------------------------------------------------------------------
# Claim support packet tests
# ---------------------------------------------------------------------------

def _create_proposal_via_api(client: TestClient, pid: str, **kwargs: Any) -> dict[str, Any]:
    """POST a claim proposal and return the full response body."""
    payload = {
        "claim_id": kwargs.get("claim_id", "default_claim"),
        "proposed_status": kwargs.get("proposed_status", "supported"),
        "supporting_evidence": kwargs.get("supporting_evidence", ["results/computed_metrics.json"]),
        "rationale": kwargs.get("rationale", "Default test rationale."),
    }
    resp = client.post(f"/api/projects/{pid}/claim-proposals", json=payload)
    assert resp.status_code == 200, f"proposal creation failed: {resp.json()}"
    return resp.json()


def test_support_packet_returns_proposal_metadata(tmp_path: Path) -> None:
    """Support packet for a valid proposal includes all core proposal metadata."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(
        client, pid,
        claim_id="structural_integrity",
        proposed_status="supported",
        rationale="Stress within allowable limits.",
    )
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    packet = resp.json()["support_packet"]
    assert packet["proposal_id"] == proposal_id
    assert packet["claim_id"] == "structural_integrity"
    assert packet["proposed_status"] == "supported"
    assert packet["proposal_status"] == "proposed"
    assert packet["rationale"] == "Stress within allowable limits."
    assert packet["claim_advancement"] == "none"


def test_support_packet_includes_resolved_evidence(tmp_path: Path) -> None:
    """Support packet resolves each supporting evidence entry via the resolver."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(
        client, pid,
        supporting_evidence=["results/computed_metrics.json"],
    )
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    packet = resp.json()["support_packet"]
    assert len(packet["supporting_evidence"]) == 1
    resolved = packet["supporting_evidence"][0]
    assert resolved["path"] == "results/computed_metrics.json"
    assert resolved["exists"] is True
    assert resolved["claim_advancement"] == "none"


def test_support_packet_contract(tmp_path: Path) -> None:
    """Support packet satisfies the full contract helper."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    _assert_claim_support_packet_contract(resp.json()["support_packet"])


def test_support_packet_missing_proposal_returns_404(tmp_path: Path) -> None:
    """GET /claim-proposals/{id}/support-packet returns 404 for unknown proposal_id."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    resp = client.get(f"/api/projects/{pid}/claim-proposals/nonexistent1234/support-packet")
    assert resp.status_code == 404


def test_support_packet_missing_package_returns_404(tmp_path: Path) -> None:
    """GET /claim-proposals/{id}/support-packet returns 404 when package is absent."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("no-pkg-sp"))

    resp = client.get(f"/api/projects/{project['id']}/claim-proposals/anyid/support-packet")
    assert resp.status_code == 404


def test_support_packet_stale_evidence_warning(tmp_path: Path) -> None:
    """Support packet surfaces stale_evidence_count > 0 when revalidation is required."""
    client, pid, _ = _setup_resolver_project(tmp_path, stale=True)

    created = _create_proposal_via_api(
        client, pid,
        supporting_evidence=["results/computed_metrics.json"],
    )
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    packet = resp.json()["support_packet"]
    assert packet["stale_evidence_count"] > 0
    assert any(
        "evidence_from_stale_geometry_state" in w
        for w in packet["evidence_warnings"]
    )


def test_support_packet_missing_evidence_count(tmp_path: Path) -> None:
    """Support packet reports missing_evidence_count for proposals with absent evidence.

    This requires injecting a proposal that references a path not in the package
    (bypassing create_claim_proposal's validation by writing directly to the ZIP).
    """
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("missing-ev-sp"))
    pkg_path = project_dir(settings, project["id"]) / "missing-ev-sp.aieng"
    _make_evidence_resolver_pkg(pkg_path)
    project["aieng_file"] = "missing-ev-sp.aieng"
    save_project(settings, project)

    # Build a proposal referencing a non-existent path and write it directly.
    phantom_proposal = _build_claim_proposal(
        claim_id="phantom_claim",
        proposed_status="supported",
        supporting_evidence=["simulation/runs/run_999/outputs/ghost.frd"],
        rationale="References absent evidence for test.",
    )
    _write_claim_proposal_to_package(pkg_path, phantom_proposal)
    proposal_id = phantom_proposal["proposal_id"]

    resp = client.get(f"/api/projects/{project['id']}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    packet = resp.json()["support_packet"]
    assert packet["missing_evidence_count"] == 1
    assert any(
        "path_not_found_in_package_or_evidence_index" in w
        for w in packet["evidence_warnings"]
    )


def test_support_packet_related_audit_event_for_creation(tmp_path: Path) -> None:
    """Support packet includes the claim_proposal_created audit event."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(client, pid, claim_id="audit_check")
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    packet = resp.json()["support_packet"]
    related = packet["related_audit_events"]
    assert len(related) >= 1
    creation_event = next(
        (e for e in related if e.get("event_type") == "claim_proposal_created"), None
    )
    assert creation_event is not None
    assert creation_event.get("tool") == "claims.propose_update"
    assert creation_event.get("claim_advancement") == "none"


def test_support_packet_claim_advancement_none(tmp_path: Path) -> None:
    """Support packet envelope and packet body both carry claim_advancement: 'none'."""
    client, pid, _ = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    body = resp.json()
    assert body["claim_advancement"] == "none"
    assert body["support_packet"]["claim_advancement"] == "none"


def test_support_packet_does_not_mutate_package(tmp_path: Path) -> None:
    """GET .../support-packet does not modify the package ZIP."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    names_before = set(zipfile.ZipFile(pkg_path, "r").namelist())
    client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    names_after = set(zipfile.ZipFile(pkg_path, "r").namelist())
    assert names_before == names_after


def test_support_packet_no_claim_map_created(tmp_path: Path) -> None:
    """GET .../support-packet does not create ai/claim_map.json or results/claim_map.json."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)

    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_build_claim_support_packet_unit() -> None:
    """_build_claim_support_packet produces a correct packet from raw inputs."""
    proposal = _build_claim_proposal(
        claim_id="unit_claim",
        proposed_status="needs_review",
        supporting_evidence=["results/computed_metrics.json"],
        rationale="Unit test rationale.",
    )
    proposal_path = f"{CLAIM_PROPOSALS_DIR}/{proposal['proposal_id']}.json"
    pkg_names = {"results/computed_metrics.json", proposal_path}
    evidence_entries: list[dict[str, Any]] = []
    audit_events = [
        {
            "event_type": "claim_proposal_created",
            "tool": "claims.propose_update",
            "artifacts_written": [proposal_path],
            "claim_advancement": "none",
        }
    ]
    packet = _build_claim_support_packet(
        proposal=proposal,
        proposal_path=proposal_path,
        pkg_names=pkg_names,
        evidence_entries=evidence_entries,
        revalidation_status=None,
        audit_events=audit_events,
    )
    assert packet["claim_id"] == "unit_claim"
    assert packet["proposed_status"] == "needs_review"
    assert packet["proposal_status"] == "proposed"
    assert packet["claim_advancement"] == "none"
    assert packet["stale_evidence_count"] == 0
    assert packet["missing_evidence_count"] == 0
    assert len(packet["supporting_evidence"]) == 1
    assert packet["supporting_evidence"][0]["exists"] is True
    assert len(packet["related_audit_events"]) == 1
    assert packet["related_audit_events"][0]["event_type"] == "claim_proposal_created"


def test_build_support_packet_stale_unit() -> None:
    """_build_claim_support_packet counts stale evidence correctly."""
    proposal = _build_claim_proposal(
        claim_id="stale_claim",
        proposed_status="supported",
        supporting_evidence=["results/computed_metrics.json"],
        rationale="Stale test.",
    )
    proposal_path = f"{CLAIM_PROPOSALS_DIR}/{proposal['proposal_id']}.json"
    packet = _build_claim_support_packet(
        proposal=proposal,
        proposal_path=proposal_path,
        pkg_names={"results/computed_metrics.json", proposal_path},
        evidence_entries=[],
        revalidation_status={"requires_revalidation": True, "current_geometry_revision": 3},
        audit_events=[],
    )
    assert packet["stale_evidence_count"] == 1
    assert "evidence_from_stale_geometry_state" in packet["evidence_warnings"]
    assert packet["missing_evidence_count"] == 0
    assert packet["claim_advancement"] == "none"


# ---------------------------------------------------------------------------
# Review readiness diagnostics tests
# ---------------------------------------------------------------------------

def test_readiness_ready_for_fresh_valid_proposal(tmp_path: Path) -> None:
    """Valid proposal with existing fresh evidence returns review_readiness.status == 'ready'."""
    client, pid, _ = _setup_resolver_project(tmp_path)  # fresh (no stale)

    created = _create_proposal_via_api(
        client, pid,
        supporting_evidence=["results/computed_metrics.json"],
    )
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    rr = resp.json()["support_packet"]["review_readiness"]
    assert rr["status"] == "ready"
    assert rr["claim_advancement"] == "none"


def test_readiness_warning_for_stale_evidence(tmp_path: Path) -> None:
    """Stale evidence causes review_readiness.status == 'warning'."""
    client, pid, _ = _setup_resolver_project(tmp_path, stale=True)

    created = _create_proposal_via_api(
        client, pid,
        supporting_evidence=["results/computed_metrics.json"],
    )
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    rr = resp.json()["support_packet"]["review_readiness"]
    assert rr["status"] == "warning"
    stale_check = next(c for c in rr["checks"] if c["id"] == "stale_evidence")
    assert stale_check["status"] == "warning"


def test_readiness_blocked_for_missing_evidence(tmp_path: Path) -> None:
    """Missing evidence causes review_readiness.status == 'blocked'."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("readiness-missing"))
    pkg_path = project_dir(settings, project["id"]) / "readiness-missing.aieng"
    _make_evidence_resolver_pkg(pkg_path)
    project["aieng_file"] = "readiness-missing.aieng"
    save_project(settings, project)

    # Inject a proposal referencing an absent path.
    phantom = _build_claim_proposal(
        claim_id="blocked_claim",
        proposed_status="supported",
        supporting_evidence=["simulation/runs/run_999/outputs/ghost.frd"],
        rationale="References absent evidence.",
    )
    _write_claim_proposal_to_package(pkg_path, phantom)

    resp = client.get(
        f"/api/projects/{project['id']}/claim-proposals/{phantom['proposal_id']}/support-packet"
    )
    assert resp.status_code == 200
    rr = resp.json()["support_packet"]["review_readiness"]
    assert rr["status"] == "blocked"
    missing_check = next(c for c in rr["checks"] if c["id"] == "no_missing_evidence")
    assert missing_check["status"] == "blocked"


def test_readiness_blocked_for_empty_supporting_evidence(tmp_path: Path) -> None:
    """Proposal with no supporting evidence paths causes readiness == 'blocked'."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("readiness-empty-ev"))
    pkg_path = project_dir(settings, project["id"]) / "readiness-empty-ev.aieng"
    _make_evidence_resolver_pkg(pkg_path)
    project["aieng_file"] = "readiness-empty-ev.aieng"
    save_project(settings, project)

    # Build proposal with empty supporting_evidence (bypasses API validation).
    empty_proposal: dict[str, Any] = {
        "schema_version": "0.1",
        "proposal_id": "emptyev01234567",
        "claim_id": "no_evidence_claim",
        "proposed_status": "supported",
        "status": "proposed",
        "supporting_evidence": [],
        "rationale": "Empty evidence for readiness test.",
        "created_at": "2026-01-01T00:00:00+00:00",
        "created_by_tool": "claims.propose_update",
        "claim_advancement": "none",
    }
    import io as _io
    with zipfile.ZipFile(pkg_path, "r") as _zf:
        _members = [(_i, _zf.read(_i.filename) if not _i.is_dir() else b"") for _i in _zf.infolist()]
    import tempfile as _tmp
    _tp = Path(_tmp.mktemp(suffix=".aieng", dir=pkg_path.parent))
    with zipfile.ZipFile(_tp, "w", compression=zipfile.ZIP_DEFLATED) as _ozf:
        for _info, _data in _members:
            _ozf.writestr(_info, _data)
        _ep = f"{CLAIM_PROPOSALS_DIR}/emptyev01234567.json"
        _ozf.writestr(_ep, (json.dumps(empty_proposal, indent=2) + "\n").encode())
    import shutil as _sh
    _sh.move(str(_tp), pkg_path)

    resp = client.get(
        f"/api/projects/{project['id']}/claim-proposals/emptyev01234567/support-packet"
    )
    assert resp.status_code == 200
    rr = resp.json()["support_packet"]["review_readiness"]
    assert rr["status"] == "blocked"
    ev_check = next(c for c in rr["checks"] if c["id"] == "supporting_evidence_present")
    assert ev_check["status"] == "blocked"


def test_readiness_warning_for_unknown_proposal_status(tmp_path: Path) -> None:
    """Unknown proposal status causes proposal_status_reviewable check to warn."""
    # Use _build_review_readiness directly: proposal_status="accepted" -> warning.
    rr = _build_review_readiness(
        ev_paths=["results/computed_metrics.json"],
        missing_count=0,
        stale_count=0,
        proposal_status="accepted",
        pkg_names={"results/computed_metrics.json"},
    )
    status_check = next(c for c in rr["checks"] if c["id"] == "proposal_status_reviewable")
    assert status_check["status"] == "warning"
    # Overall status is warning because of unknown proposal status.
    assert rr["status"] == "warning"


def test_readiness_warning_when_claim_map_present(tmp_path: Path) -> None:
    """claim_map_not_advanced check warns when ai/claim_map.json is present."""
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("readiness-claimmap"))
    pkg_path = project_dir(settings, project["id"]) / "readiness-claimmap.aieng"
    _make_evidence_resolver_pkg(pkg_path)

    # Inject ai/claim_map.json directly.
    with zipfile.ZipFile(pkg_path, "r") as zf:
        members = [(info, zf.read(info.filename) if not info.is_dir() else b"")
                   for info in zf.infolist()]
    import tempfile as _tmpmod
    tp = Path(_tmpmod.mktemp(suffix=".aieng", dir=pkg_path.parent))
    with zipfile.ZipFile(tp, "w", compression=zipfile.ZIP_DEFLATED) as ozf:
        for info, data in members:
            ozf.writestr(info, data)
        ozf.writestr("ai/claim_map.json", json.dumps({"claims": []}).encode())
    import shutil as _sh2
    _sh2.move(str(tp), pkg_path)

    project["aieng_file"] = "readiness-claimmap.aieng"
    save_project(settings, project)

    # Create a valid proposal.
    created = _create_proposal_via_api(client, project["id"])
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(
        f"/api/projects/{project['id']}/claim-proposals/{proposal_id}/support-packet"
    )
    assert resp.status_code == 200
    rr = resp.json()["support_packet"]["review_readiness"]
    cm_check = next(c for c in rr["checks"] if c["id"] == "claim_map_not_advanced")
    assert cm_check["status"] == "warning"
    # Endpoint still returns 200 (not an error).
    assert rr["status"] in {"warning", "blocked"}


def test_readiness_claim_advancement_none(tmp_path: Path) -> None:
    """review_readiness object always carries claim_advancement: 'none'."""
    client, pid, _ = _setup_resolver_project(tmp_path)
    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    assert resp.json()["support_packet"]["review_readiness"]["claim_advancement"] == "none"


def test_readiness_does_not_mutate_package(tmp_path: Path) -> None:
    """Support packet endpoint (including readiness) does not modify the package."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)
    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    names_before = set(zipfile.ZipFile(pkg_path, "r").namelist())
    client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    names_after = set(zipfile.ZipFile(pkg_path, "r").namelist())
    assert names_before == names_after


def test_readiness_no_claim_map_created(tmp_path: Path) -> None:
    """Support packet endpoint never creates claim maps."""
    client, pid, pkg_path = _setup_resolver_project(tmp_path)
    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = set(zf.namelist())
    assert "ai/claim_map.json" not in names
    assert "results/claim_map.json" not in names


def test_readiness_contract_via_endpoint(tmp_path: Path) -> None:
    """review_readiness in support packet satisfies the contract helper."""
    client, pid, _ = _setup_resolver_project(tmp_path)
    created = _create_proposal_via_api(client, pid)
    proposal_id = created["proposal"]["proposal_id"]

    resp = client.get(f"/api/projects/{pid}/claim-proposals/{proposal_id}/support-packet")
    assert resp.status_code == 200
    _assert_review_readiness_contract(resp.json()["support_packet"]["review_readiness"])


def test_build_review_readiness_unit_ready() -> None:
    """_build_review_readiness returns 'ready' for a clean, fresh proposal."""
    rr = _build_review_readiness(
        ev_paths=["results/computed_metrics.json"],
        missing_count=0,
        stale_count=0,
        proposal_status="proposed",
        pkg_names={"results/computed_metrics.json"},
    )
    assert rr["status"] == "ready"
    assert rr["claim_advancement"] == "none"
    for check in rr["checks"]:
        assert check["status"] == "ok"


def test_build_review_readiness_unit_blocked_missing() -> None:
    """_build_review_readiness returns 'blocked' when evidence is missing."""
    rr = _build_review_readiness(
        ev_paths=["nonexistent/artifact.json"],
        missing_count=1,
        stale_count=0,
        proposal_status="proposed",
        pkg_names=set(),
    )
    assert rr["status"] == "blocked"
    missing_check = next(c for c in rr["checks"] if c["id"] == "no_missing_evidence")
    assert missing_check["status"] == "blocked"


def test_build_review_readiness_unit_checks_all_ids() -> None:
    """_build_review_readiness always emits all five expected check IDs."""
    rr = _build_review_readiness(
        ev_paths=["results/computed_metrics.json"],
        missing_count=0,
        stale_count=0,
        proposal_status="proposed",
        pkg_names={"results/computed_metrics.json"},
    )
    ids = {c["id"] for c in rr["checks"]}
    assert ids == {
        "supporting_evidence_present",
        "no_missing_evidence",
        "stale_evidence",
        "proposal_status_reviewable",
        "claim_map_not_advanced",
    }
