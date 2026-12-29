"""Target comparison endpoint and integration tests."""

from __future__ import annotations

import pytest

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from app.main import Settings, create_app, default_project, project_dir, save_project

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


def _make_package(
    pkg_path: Path,
    *,
    targets: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
    feature_graph: bool = False,
) -> None:
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "test", "resources": {}}))
        if targets is not None:
            zf.writestr(
                "task/design_targets.yaml",
                yaml.safe_dump({"schema_version": "0.1", "targets": targets}, sort_keys=False),
            )
        if metrics is not None:
            zf.writestr("results/computed_metrics.json", json.dumps(metrics))
        if feature_graph:
            zf.writestr("graph/feature_graph.json", json.dumps({"features": []}))


def _client_project(
    tmp_path: Path,
    *,
    targets: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
    feature_graph: bool = False,
) -> tuple[TestClient, str, Path]:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("target-comparison"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "test.aieng"
    _make_package(pkg_path, targets=targets, metrics=metrics, feature_graph=feature_graph)
    project["aieng_file"] = "test.aieng"
    save_project(settings, project)
    return client, project_id, pkg_path


def _balanced_post():
    from aieng.simulation import deck_generator as dg

    # Give the small published post deck/FRD pair synthetic current-format provenance.
    source = _WORKSPACE_ROOT / "scripts/bench/agent_ab/step_handover/package_audit/post.aieng"
    with zipfile.ZipFile(source) as archive:
        files = {path: archive.read(path) for path in archive.namelist()}
        setup_hash = dg._setup_sha256(archive)
    prefix = "simulation/runs/run_002/"
    frd = prefix + "outputs/result.frd"

    def digest(path):
        return hashlib.sha256(files[path]).hexdigest()

    def update(path, **values):
        files[path] = json.dumps({**json.loads(files[path]), **values}).encode()

    # This old export lacks RF. Balance 80 N at z=48 with four synthetic
    # reactions at the base corners (y=+/-6), including the 3840 N mm couple.
    deck = prefix + "solver_input.inp"
    files[deck] = files[deck].replace(b"*NODE FILE\nU\n", b"*NODE FILE\nU,RF\n")
    field = files[frd].decode().split("    1PSTEP", 1)[1].split(" -3\n", 1)[0].splitlines(True)
    header = ("    1PSTEP" + "".join(field[:7])).replace("DISP", "FORC").replace(" D", " F")
    rows = []
    for line in field[7:]:
        node = int(line[3:13])
        y = -20 if node in (1, 3, 5, 7) else 0
        z = {1: -160, 3: 160, 5: -160, 7: 160}.get(node, 0)
        rows.append(f"{line[:13]}{0:12.5E}{y:12.5E}{z:12.5E}\n")
    files[frd] = files[frd].replace(b" 9999\n", (header + "".join(rows) + " -3\n 9999\n").encode())
    mesh = digest("simulation/mesh/mesh.inp")
    update(dg.MESH_METADATA_PATH, mesh_sha256=mesh, step_sha256=digest("geometry/normalized.step"))
    update(dg.SYNTH_MARKER_PATH, mesh_sha256=mesh, source_deck_sha256=digest(dg.SOURCE_DECK_PATH),
           input_hash=dg.source_deck_input_hash(files.get))
    update(prefix + "deck_provenance.json", setup_sha256=setup_hash,
           geometry_link=dg._geometry_link(files, files[prefix + "solver_input.inp"].decode()))
    update(prefix + "solver_run.json", artifact_sha256={
        path: digest(prefix + path) for path in ("solver_input.inp", "outputs/result.frd", "outputs/result.dat")})
    update("results/computed_metrics.json", force_balance={"status": "balanced"})
    return files, update, frd


@pytest.mark.parametrize("distance,matched,held", [
    (3, True, True), (3.001, True, False), (1, False, False), (None, True, False),
])
def test_stress_target_near_fold(tmp_path, distance, matched, held):
    from app.engineering_report import generate_engineering_report
    from app.target_comparison import acceptance_verdict
    from aieng.cae_result_summary import generate_cae_result_summary

    files, update, _ = _balanced_post()
    # Actual run_002 maximum: node 848 (-4.00363, -6, 2.13735), element size 3 mm.
    if distance is not None:
        update("simulation/mesh/mesh_metadata.json", quality=dict(verdict="warning", jacobian=dict(
            inverted_element_count=1, min_scaled_jacobian=-0.01,
            solver_points=dict(nonpositive_element_count=0, min_det_ratio=0.4,
                               folded_locations_mm=[[-4.00363, -6 + distance, 2.13735]]))))
    if not matched:
        update("simulation/runs/run_002/deck_provenance.json", geometry_link={"mesh_sha256": "other"})
    targets = [dict(target_id="stress", metric="max_von_mises_stress", operator="<=", value=20, unit="MPa"),
               dict(target_id="disp", metric="max_displacement", operator="<=", value=1, unit="mm")]
    files["task/design_targets.yaml"] = json.dumps(dict(schema_version="0.1", targets=targets))
    client, pid, package = _client_project(tmp_path)
    with zipfile.ZipFile(package, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    settings = client.app.state.settings
    # Previously saved extraction: no new qualification, no re-extraction by the user.
    comparison = client.get(f"/api/projects/{pid}/target-comparison").json()
    stress, disp = comparison["items"]
    assert disp["status"] == "pass"
    assert stress["status"] == ("unknown" if held else "pass")
    assert stress["actual"]["value"] == (None if held else 13.0561)
    compact = acceptance_verdict(settings, pid, package)
    assert compact["summary"]["pass"] == (1 if held else 2)
    if held:
        assert compact["not_passed"][0]["reason_code"] == "stress_peak_near_folded_element"
        assert "folded element" in stress["notes"]
        report = generate_engineering_report(settings, pid)
        assert "HOLD" in report["html"] and "folded element" in report["html"]
        assert report["analysis"]["margin"] is None
        assert report["credibility"]["result_evidence"]["key_results"]["max_von_mises_stress"] is None
    if not matched:
        return
    response = client.post("/api/runtime/runs", json={
        "message": "extract solver results", "project_id": pid,
        "tool_input": {"project_id": pid, "run_id": "run_002"},
    })
    result = response.json()["tool_results"][0]["output"]
    assert result["metrics"]["force_balance"]["status"] == "balanced"
    assert result["metrics"]["load_cases"][0]["metrics"]["max_von_mises_stress"]["value"] == 13.0561
    assert any("folded element" in w for w in result["metrics"]["warnings"]) == held
    assert result["acceptance_verdict"] == compact
    summary = generate_cae_result_summary(package)
    assert summary["targets"]["items"][0]["met"] == ("unknown" if held else True)


@pytest.mark.parametrize("variant", [
    "at_limit", "over", "stale", "tampered", "other_case", "force", "support", "material", "ambiguous",
])
def test_archived_nodal_context(tmp_path, variant, monkeypatch):
    from unittest.mock import Mock
    from aieng.simulation import deck_generator as dg, load_envelope
    from app.agent_context import build_agent_context
    from app.cae_load_cases import acceptance_to_design_targets

    files, update, frd = _balanced_post()
    # LOAD_001 nodes 183 and 186 tie for the largest absolute D2 in the DISP block.
    limit = 0.025 if variant == "over" else 0.0253804
    case = dict(name="load_case_001", analysis_type="static", material="Al6061-T6", fix="-Z",
                load=dict(at="+Z", force_n=80, direction=[0, 1, 0]), mesh_size_mm=4,
                resolved_when_authored=dict(fix=dict(face_pointers=["@face:face_005"]),
                                            load=dict(face_pointers=["@face:face_006"])),
                acceptance=dict(loaded_face_nodal_displacement=dict(component="Uy", max_abs_mm=limit)))
    files["task/design_targets.yaml"] = json.dumps(acceptance_to_design_targets(case))
    if variant == "stale":
        update(dg.REVALIDATION_STATUS_PATH, requires_revalidation=True)
    elif variant == "tampered":
        files[frd] += b"\n"
    elif variant == "other_case":
        case["name"] = "other"
    elif variant == "force":
        case["load"]["force_n"] = 81
    elif variant == "support":
        case["fix"] = "+Z"
    elif variant == "material":
        case["material"] = dict(youngs_modulus_mpa=70000, poisson_ratio=0.33, density_kg_m3=2700)
    files["task/cae_load_cases.json"] = json.dumps(dict(
        format_version="0.1", load_cases=[case, case] if variant == "ambiguous" else [case]))
    client, pid, package = _client_project(tmp_path)
    with zipfile.ZipFile(package, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    review = Mock(wraps=load_envelope.review_load_envelope)
    monkeypatch.setattr(load_envelope, "review_load_envelope", review)
    settings = client.app.state.settings
    context = build_agent_context(settings, pid)
    item, = context["target_comparison"]["items"]
    assert item["status"] == "not_evaluated" and item["actual"]["value"] is None
    if variant not in ("at_limit", "over"):
        assert "archived_nodal_comparison" not in item
        return
    comparison = item["archived_nodal_comparison"]
    face, = comparison["faces"]
    assert face["node"] in (183, 186)
    assert face["face_id"] == "face_006" and face["max_abs_mm"] == 0.0253804
    assert face["within_limit"] == (variant == "at_limit")
    assert comparison["within_limit"] == (variant == "at_limit")
    assert (comparison["run_id"], comparison["component"], comparison["limit_mm"]) == ("run_002", "Uy", limit)
    assert "Mesh mismatch" in item["notes"]
    if variant != "at_limit":
        return

    face["node"] = -1
    repeat, = build_agent_context(settings, pid)["target_comparison"]["items"]
    assert repeat["archived_nodal_comparison"]["faces"][0]["node"] in (183, 186)
    assert review.call_count == 1

    from app import materials_bridge
    from app.static_target_evidence import static_target_evidence

    targets = json.loads(files["task/design_targets.yaml"])["targets"]
    metrics = json.loads(files["results/computed_metrics.json"])
    assert not static_target_evidence(package, [dict(targets[0], value=1)], metrics)[1]
    assert not static_target_evidence(package, targets, dict(metrics, metrics_source={}))[1]
    with monkeypatch.context() as patch:
        properties = materials_bridge.get_material_details("Al6061-T6")["properties"]
        patch.setattr(materials_bridge, "get_material_details",
                      lambda name: {"properties": dict(properties, youngs_modulus_mpa=70000)})
        assert not build_agent_context(settings, pid)["target_comparison"]["items"][0].get("archived_nodal_comparison")

    size = package.stat().st_size
    files[frd] = files[frd].replace(b"2.53804E-02", b"2.53805E-02")
    with zipfile.ZipFile(package, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    assert package.stat().st_size == size
    changed, = build_agent_context(settings, pid)["target_comparison"]["items"]
    assert "archived_nodal_comparison" not in changed


def _metrics(stress: float = 187.4, displacement: float = 0.82) -> dict[str, Any]:
    return {
        "schema_version": "0.1",
        "load_cases": [
            {
                "load_case_id": "lc1",
                "metrics": {
                    "max_von_mises_stress": {"value": stress, "unit": "MPa"},
                    "max_displacement": {"value": displacement, "unit": "mm"},
                },
            }
        ],
    }


def test_target_comparison_endpoint_reports_pass_fail_unknown_and_missing_metric(tmp_path: Path) -> None:
    targets = [
        {"target_id": "stress_pass", "label": "Stress pass", "metric": "max_von_mises_stress", "operator": "<=", "value": 200, "unit": "MPa"},
        {"target_id": "disp_fail", "label": "Displacement fail", "metric": "max_displacement", "operator": "<=", "value": 0.5, "unit": "mm"},
        {"target_id": "range_unknown", "label": "Range", "target_type": "maximum_displacement", "comparator": "within_range", "unit": "mm"},
        {"target_id": "missing_metric", "label": "Safety", "metric": "minimum_safety_factor", "operator": ">=", "value": 1.5},
    ]
    client, project_id, pkg = _client_project(tmp_path, targets=targets, metrics=_metrics())

    before = hashlib.sha256(pkg.read_bytes()).hexdigest()
    resp = client.get(f"/api/projects/{project_id}/target-comparison")
    after = hashlib.sha256(pkg.read_bytes()).hexdigest()

    assert resp.status_code == 200, resp.text
    assert before == after
    body = resp.json()
    statuses = {item["target_id"]: item["status"] for item in body["items"]}
    reasons = {item["target_id"]: item.get("reason_code") for item in body["items"]}
    assert statuses["stress_pass"] == "pass"
    assert statuses["disp_fail"] == "fail"
    assert statuses["range_unknown"] == "unknown"
    assert statuses["missing_metric"] == "unknown"
    assert reasons["missing_metric"] == "missing_metric"
    assert body["summary"]["pass"] == 1
    assert body["summary"]["fail"] == 1
    assert body["summary"]["unknown"] == 2
    assert "does not certify" in body["claim_boundary"]


@pytest.mark.parametrize("balance,status", [
    ({"status": "unbalanced"}, "fail"), ({"status": "unknown"}, "unknown"), (None, "unknown"),
])
def test_static_acceptance_requires_equilibrium(tmp_path, balance, status):
    metrics = dict(_metrics(), metrics_source={"tool": "frd_parser_v1"}, force_balance=balance)
    targets = [{"target_id": "stress", "metric": "max_von_mises_stress",
                "operator": "<=", "value": 200, "unit": "MPa"}]
    client, project, _ = _client_project(tmp_path, targets=targets, metrics=metrics)
    report = client.get(f"/api/projects/{project}/target-comparison").json()
    assert report["summary"][status] == 1 and not report["summary"]["pass"]
    assert report["items"][0]["reason_code"] == "force_balance"


def test_target_comparison_endpoint_marks_ambiguous_load_case_metric_unknown(tmp_path: Path) -> None:
    targets = [
        {"target_id": "ambiguous", "label": "Stress", "metric": "max_von_mises_stress", "operator": "<=", "value": 200},
    ]
    metrics = {
        "schema_version": "0.1",
        "load_cases": [
            {"load_case_id": "lc1", "metrics": {"max_von_mises_stress": {"value": 100}}},
            {"load_case_id": "lc2", "metrics": {"max_von_mises_stress": {"value": 120}}},
        ],
    }
    client, project_id, _pkg = _client_project(tmp_path, targets=targets, metrics=metrics)

    body = client.get(f"/api/projects/{project_id}/target-comparison").json()

    assert body["items"][0]["status"] == "unknown"
    assert body["items"][0]["reason_code"] == "ambiguous"
    assert body["summary"]["unknown"] == 1


def test_target_comparison_evaluates_global_metrics_imported_by_ui(tmp_path: Path) -> None:
    targets = [
        {"target_id": "mass_pass", "label": "Mass", "metric": "mass", "operator": "<=", "value": 2.0, "unit": "kg"},
        {"target_id": "stress_range", "label": "Stress", "metric": "max_von_mises_stress", "operator": "within_range", "threshold_min": 100, "threshold_max": 200, "value": 200, "unit": "MPa"},
    ]
    metrics = {
        "schema_version": "0.1",
        "global_metrics": {
            "mass": {"value": 1.24, "unit": "kg"},
            "max_von_mises_stress": {"value": 187.4, "unit": "MPa"},
        },
    }
    client, project_id, _pkg = _client_project(tmp_path, targets=targets, metrics=metrics)

    body = client.get(f"/api/projects/{project_id}/target-comparison").json()
    statuses = {item["target_id"]: item["status"] for item in body["items"]}

    assert statuses == {"mass_pass": "pass", "stress_range": "pass"}
    assert body["summary"]["pass"] == 2


def test_save_design_targets_accepts_core_within_range_operator(tmp_path: Path) -> None:
    client, project_id, _pkg = _client_project(tmp_path)
    payload = [
        {
            "target_id": "range",
            "label": "Stress range",
            "metric": "max_von_mises_stress",
            "operator": "within_range",
            "threshold_min": 100,
            "threshold_max": 200,
            "value": 200,
        }
    ]

    resp = client.put(f"/api/projects/{project_id}/design-targets", json=payload)

    assert resp.status_code == 200, resp.text
    assert resp.json()["targets"][0]["operator"] == "within_range"


def test_project_health_surfaces_target_comparison_summary(tmp_path: Path) -> None:
    targets = [
        {"target_id": "stress", "label": "Stress", "metric": "max_von_mises_stress", "operator": "<=", "value": 200},
    ]
    client, project_id, _pkg = _client_project(tmp_path, targets=targets, metrics=_metrics(), feature_graph=True)

    body = client.get(f"/api/projects/{project_id}/health-check").json()
    check = next(c for c in body["checks"] if c["id"] == "target_comparison")

    assert check["status"] == "passed"
    assert "1 pass" in check["summary"]
    assert any("stress: pass" in detail for detail in check["details"])


def test_acceptance_verdict_lists_only_what_did_not_pass(monkeypatch) -> None:
    """The verdict cae.extract_solver_results returns: summary + the failures only."""
    from app import target_comparison

    monkeypatch.setattr(target_comparison, "compare_package_targets", lambda _s, _p: {
        "summary": {"total": 2, "pass": 1, "fail": 1, "unknown": 0, "not_evaluated": 0},
        "items": [
            {"target_type": "max_von_mises_stress", "status": "pass",
             "expected": {"value": 100}, "actual": {"value": 8.6}},
            {"target_type": "max_displacement", "status": "fail", "comparator": "<=",
             "expected": {"value": 0.001}, "actual": {"value": 0.0024}, "notes": "dropped"},
            {"target_type": "first_natural_frequency", "status": "unknown",
             "expected": {"value": 200}, "reason_code": "metric_missing"},
        ],
    })
    verdict = target_comparison.acceptance_verdict(None, "p1")

    assert verdict["summary"]["fail"] == 1
    assert verdict["not_passed"] == [
        {"target_type": "max_displacement", "comparator": "<=",
         "expected": {"value": 0.001}, "actual": {"value": 0.0024}, "status": "fail"},
        # reason_code tells the agent WHY it is unknown — kept, unlike free notes.
        {"target_type": "first_natural_frequency", "expected": {"value": 200},
         "status": "unknown", "reason_code": "metric_missing"},
    ]


def test_acceptance_verdict_is_omitted_for_a_package_other_than_the_projects(tmp_path, monkeypatch) -> None:
    """An explicit package override must not get the project package's verdict."""
    from app import target_comparison

    project_pkg, variant_pkg = tmp_path / "project.aieng", tmp_path / "variant.aieng"
    monkeypatch.setattr(target_comparison, "_resolve_package", lambda _s, _p: project_pkg)
    monkeypatch.setattr(target_comparison, "compare_package_targets", lambda _s, _p: {
        "summary": {"total": 1, "pass": 1}, "items": [{"status": "pass"}],
    })

    assert target_comparison.acceptance_verdict(None, "p1", variant_pkg) is None
    assert target_comparison.acceptance_verdict(None, "p1", project_pkg) == {
        "summary": {"total": 1, "pass": 1}, "not_passed": [],
    }


@pytest.mark.parametrize("comparison", [
    {"summary": {"total": 0}, "items": []},
    RuntimeError("package unreadable"),
])
def test_acceptance_verdict_is_absent_without_criteria_or_on_error(monkeypatch, comparison) -> None:
    """No criteria, or a failed comparison, must leave the extraction response unchanged."""
    from app import target_comparison

    def _compare(_s, _p):
        if isinstance(comparison, Exception):
            raise comparison
        return comparison

    monkeypatch.setattr(target_comparison, "compare_package_targets", _compare)
    assert target_comparison.acceptance_verdict(None, "p1") is None


@pytest.fixture
def fixed_comparator_clock(monkeypatch) -> None:
    """Keep generated timestamps deterministic for full-response equality."""
    from datetime import datetime, timezone
    from unittest.mock import Mock
    import aieng.cae_result_summary as core

    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 11, tzinfo=timezone.utc)
    monkeypatch.setattr(core, "datetime", clock)


@pytest.mark.usefixtures("fixed_comparator_clock")
@pytest.mark.parametrize("provided", ["both", "targets", "metrics"])
def test_comparison_reuses_supplied_responses_and_keeps_standalone_path(tmp_path, monkeypatch, provided) -> None:
    from copy import deepcopy
    from unittest.mock import Mock
    from app import target_comparison

    targets = [{"target_id": "mass", "label": "Mass", "metric": "mass", "operator": "<=", "value": 2}]
    metrics = {"global_metrics": {"mass": {"value": 1.24, "unit": "kg"}}}
    client, project_id, pkg = _client_project(tmp_path, targets=targets, metrics=metrics)
    settings = client.app.state.settings
    expected = target_comparison.compare_package_targets(settings, project_id)
    targets_response = target_comparison.get_design_targets(settings, project_id)
    metrics_response = target_comparison.get_computed_metrics(settings, project_id)
    before_inputs = deepcopy((targets_response, metrics_response))
    before_package = pkg.read_bytes()
    target_reader = Mock(wraps=target_comparison.get_design_targets)
    metric_reader = Mock(wraps=target_comparison.get_computed_metrics)
    monkeypatch.setattr(target_comparison, "get_design_targets", target_reader)
    monkeypatch.setattr(target_comparison, "get_computed_metrics", metric_reader)
    kwargs = {}
    if provided in {"both", "targets"}:
        kwargs["targets_response"] = targets_response
    if provided in {"both", "metrics"}:
        kwargs["metrics_response"] = metrics_response

    actual = target_comparison.compare_package_targets(settings, project_id, **kwargs)

    assert actual == expected
    assert actual["items"][0]["status"] == "pass"
    assert target_reader.call_count == (0 if "targets_response" in kwargs else 1)
    assert metric_reader.call_count == (0 if "metrics_response" in kwargs else 1)
    assert (targets_response, metrics_response) == before_inputs
    assert pkg.read_bytes() == before_package


@pytest.mark.parametrize("metrics_response", [{}, {"document": None}, {"ok": False, "document": None, "errors": ["invalid"]}])
def test_explicit_missing_or_error_response_is_not_reread(tmp_path, monkeypatch, metrics_response) -> None:
    from app import target_comparison

    targets = [{"target_id": "mass", "label": "Mass", "metric": "mass", "operator": "<=", "value": 2}]
    client, project_id, _pkg = _client_project(
        tmp_path, targets=targets, metrics={"global_metrics": {"mass": {"value": 1.24}}},
    )

    def unexpected_read(*args):
        pytest.fail("Explicitly supplied responses must not be reread")

    monkeypatch.setattr(target_comparison, "get_design_targets", unexpected_read)
    monkeypatch.setattr(target_comparison, "get_computed_metrics", unexpected_read)
    body = target_comparison.compare_package_targets(
        client.app.state.settings, project_id,
        targets_response={"targets": targets}, metrics_response=metrics_response,
    )
    assert body["items"][0]["status"] == "unknown"
    assert body["items"][0]["reason_code"] == "missing_metric"

    empty = target_comparison.compare_package_targets(
        client.app.state.settings, project_id, targets_response={}, metrics_response=metrics_response,
    )
    assert empty["items"][0]["status"] == "not_evaluated"


@pytest.mark.usefixtures("fixed_comparator_clock")
@pytest.mark.parametrize("case,saved_opens", [
    ("global", 3), ("ambiguous", 3), ("missing_metrics", 3), ("invalid_metrics", 3),
    ("empty_targets", 3), ("no_targets", 0), ("alternate_targets", 0),
    ("targets_error", 2), ("metrics_error", 1),
])
def test_context_reuse_preserves_response_and_reduces_archive_reads(tmp_path, monkeypatch, case, saved_opens) -> None:
    from app import computed_metrics, design_targets, target_comparison
    from app.agent_context import build_agent_context

    targets = [{"target_id": "stress", "label": "Stress", "metric": "max_von_mises_stress", "operator": "<=", "value": 200}]
    metrics = _metrics()
    if case == "global":
        targets += [{"target_id": "mass", "label": "Mass", "metric": "mass", "operator": "<=", "value": 2}]
        metrics = {"global_metrics": {"max_von_mises_stress": {"value": 187.4}, "mass": {"value": 1.24}},
                   "metrics_source": {"tool": "controlled", "run_id": "run_001", "source_files": ["result.frd"]}}
    elif case == "ambiguous":
        metrics["load_cases"].append({"load_case_id": "lc2", "metrics": {"max_von_mises_stress": {"value": 120}}})
    elif case == "missing_metrics":
        metrics = None
    elif case == "invalid_metrics":
        metrics = {"global_metrics": {"max_von_mises_stress": {"value": "bad"}}}
    elif case == "empty_targets":
        targets = []
    elif case in {"no_targets", "alternate_targets"}:
        targets = None
    client, project_id, pkg = _client_project(tmp_path, targets=targets, metrics=metrics)
    if case == "alternate_targets":
        with zipfile.ZipFile(pkg, "a") as archive:
            archive.writestr("task/design_targets.yml", yaml.safe_dump({"targets": [
                {"target_id": "mass", "metric": "mass", "operator": "<=", "value": 2},
            ]}))
    if case in {"targets_error", "metrics_error"}:
        def failed_initial_read(*args, **kwargs):
            raise OSError("controlled initial read failure")
        module, name = (design_targets, "get_design_targets") if case == "targets_error" else (computed_metrics, "get_computed_metrics")
        # Comparison's imported getter alias still works, preserving its retry path.
        monkeypatch.setattr(module, name, failed_initial_read)

    before_package = pkg.read_bytes()
    original_init = zipfile.ZipFile.__init__
    original_compare = target_comparison.compare_package_targets
    opens = []

    def counted_init(self, file, *args, **kwargs):
        if str(file) == str(pkg):
            opens.append(file)
        return original_init(self, file, *args, **kwargs)

    def standalone_comparison(settings, pid, **kwargs):
        return original_compare(settings, pid, diagnostics=kwargs.get("diagnostics"))

    monkeypatch.setattr(zipfile.ZipFile, "__init__", counted_init)
    with monkeypatch.context() as baseline_patch:
        baseline_patch.setattr(target_comparison, "compare_package_targets", standalone_comparison)
        baseline = build_agent_context(client.app.state.settings, project_id)
    baseline_opens = len(opens)
    opens.clear()
    reused = build_agent_context(client.app.state.settings, project_id)
    reused_opens = len(opens)
    baseline.pop("generated_at")
    reused.pop("generated_at")

    assert reused == baseline
    assert baseline_opens - reused_opens == saved_opens
    assert pkg.read_bytes() == before_package
    items = reused["target_comparison"]["items"]
    assert ("compare_targets" in {a["id"] for a in reused["available_actions"]}) is (not bool(items))
    if case == "global":
        assert {item["status"] for item in items} == {"pass"}
        assert reused["computed_metrics"]["global_metrics"]["mass"]["value"] == 1.24
    elif case == "ambiguous":
        assert items[0]["reason_code"] == "ambiguous"
    elif case == "missing_metrics":
        assert items[0]["reason_code"] == "missing_metric"
    elif case in {"targets_error", "metrics_error"}:
        assert items[0]["status"] == "pass"
        assert any("controlled initial read failure" in warning for warning in reused["warnings"])
    print(f"{case}: archive opens {baseline_opens} -> {reused_opens}")


@pytest.mark.usefixtures("fixed_comparator_clock")
@pytest.mark.parametrize("case", [
    "normal", "alternate_yaml", "alternate_json", "invalid_targets", "no_targets_array",
    "empty_targets", "missing_targets", "invalid_metrics", "malformed_metrics",
    "missing_metrics", "corrupt_package", "missing_package",
])
def test_context_shared_inspection_matches_standalone_reads(tmp_path, monkeypatch, case) -> None:
    from app import computed_metrics, design_targets
    from app.agent_context import build_agent_context
    from app.package_inspection import PackageReadCache

    client, project_id, pkg = _client_project(tmp_path)
    settings = client.app.state.settings
    target = {"target_id": "mass", "metric": "mass", "operator": "<=", "value": 2}
    target_path = {"alternate_yaml": "task/design_targets.yml",
                   "alternate_json": "targets/design_targets.json"}.get(case, "task/design_targets.yaml")
    target_text = yaml.safe_dump({"targets": [] if case == "empty_targets" else [target]})
    if case == "invalid_targets":
        target_text = "targets: ["
    elif case == "no_targets_array":
        target_text = "other: []"
    metrics = {"global_metrics": {"mass": {"value": "bad" if case == "invalid_metrics" else 1.24}}}
    with zipfile.ZipFile(pkg, "a") as archive:
        if case != "missing_targets":
            archive.writestr(target_path, target_text)
        if case == "no_targets_array":
            # The metrics reader falls through; the targets reader intentionally does not.
            archive.writestr("task/design_targets.yml", yaml.safe_dump({"targets": [target]}))
        if case != "missing_metrics":
            archive.writestr("results/computed_metrics.json", b"{bad" if case == "malformed_metrics" else json.dumps(metrics))
    if case == "corrupt_package":
        pkg.write_bytes(b"not a ZIP")
    elif case == "missing_package":
        pkg.unlink()
    before_package = pkg.read_bytes() if pkg.exists() else None
    metadata = pkg.parent / "metadata.json"
    before_metadata = metadata.read_bytes()
    opens = []
    original_init = zipfile.ZipFile.__init__

    def counted_init(self, *args, **kwargs):
        opens.append(args[0])
        return original_init(self, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "__init__", counted_init)
    target_reader = design_targets.get_design_targets
    metric_reader = computed_metrics.get_computed_metrics
    with monkeypatch.context() as baseline:
        baseline.setattr(design_targets, "get_design_targets", lambda s, p, **kwargs: target_reader(s, p))
        baseline.setattr(computed_metrics, "get_computed_metrics", lambda s, p, **kwargs: metric_reader(s, p))
        expected = build_agent_context(settings, project_id)
    baseline_opens = len(opens)
    opens.clear()
    actual = build_agent_context(settings, project_id)
    assert baseline_opens - len(opens) == (0 if case in {"corrupt_package", "missing_package"} else 3)
    expected.pop("generated_at")
    actual.pop("generated_at")
    assert actual == expected
    if case not in {"corrupt_package", "missing_package"}:
        expected_targets = target_reader(settings, project_id)
        expected_metrics = metric_reader(settings, project_id)
        with PackageReadCache(pkg) as reader:
            assert target_reader(settings, project_id, package_reader=reader) == expected_targets
            assert metric_reader(settings, project_id, package_reader=reader) == expected_metrics
            assert reader.read("manifest.json")  # Borrowed readers remain usable.
    assert (pkg.read_bytes() if pkg.exists() else None) == before_package
    assert metadata.read_bytes() == before_metadata


def test_inspection_reader_does_not_reuse_previous_request(tmp_path) -> None:
    from app.computed_metrics import get_computed_metrics
    from app.design_targets import get_design_targets
    from app.package_inspection import PackageReadCache

    targets = [{"target_id": "limit", "metric": "mass", "operator": "<=", "value": 2}]
    client, project_id, pkg = _client_project(tmp_path, targets=targets, metrics={"global_metrics": {"mass": 1}})
    settings = client.app.state.settings
    with PackageReadCache(pkg) as reader:
        assert get_design_targets(settings, project_id, package_reader=reader)["targets"][0]["metric"] == "mass"
        assert get_computed_metrics(settings, project_id, package_reader=reader)["target_mapping"][0]["status"] == "mapped"
    targets[0]["metric"] = "volume"
    _make_package(pkg, targets=targets, metrics={"global_metrics": {"mass": 1}})
    with PackageReadCache(pkg) as reader:
        assert get_design_targets(settings, project_id, package_reader=reader)["targets"][0]["metric"] == "volume"
        assert get_computed_metrics(settings, project_id, package_reader=reader)["target_mapping"][0]["status"] == "missing_metric"
