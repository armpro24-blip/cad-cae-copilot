"""Tests for the self-contained engineering report export (#372)."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from html import unescape
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import Settings
from app.engineering_report import _html_report, _run_comparison_html, generate_engineering_report
from app.main import create_app, default_project, project_dir, save_project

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


def _make_project(settings: Settings) -> tuple[str, Path]:
    project = save_project(settings, default_project("engineering-report"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "report.aieng"
    project["aieng_file"] = "report.aieng"
    save_project(settings, project)
    return project_id, pkg_path


def _write_report_package(pkg_path: Path, *, source: dict | None = None, stress_limit: int = 200,
                          balance: str | None = None, bounds: list[float] | None = None) -> None:
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    solid: dict = {"id": "body_001", "type": "solid", "name": "machined_bracket"}
    if bounds is not None:
        solid["bounding_box"] = bounds
    feature_graph = {
        "format_version": "0.1.0",
        "features": [
            {
                "id": "feat_bracket",
                "type": "solid",
                "name": "machined_bracket",
                "canonical_type": "bracket",
                "material": "Aluminium 6061-T6",
                "parameters": {},
            },
            {
                "id": "feat_bolt_1",
                "type": "standard_part",
                "name": "mounting_bolt_M6",
                "canonical_type": "screw",
                "designation": "M6-1",
                "source_library": "bd_warehouse",
                "parameters": {},
            },
        ],
    }
    targets = {
        "schema_version": "0.1",
        "targets": [
            {
                "target_id": "stress_pass",
                "label": "Stress below yield",
                "metric": "max_von_mises_stress",
                "operator": "<=",
                "value": stress_limit,
                "unit": "MPa",
            }
        ],
    }
    metrics = {
        "schema_version": "0.1",
        "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX"},
        "load_cases": [
            {
                "load_case_id": "lc1",
                "metrics": {
                    "max_von_mises_stress": {"value": 87.4, "unit": "MPa"},
                    "max_displacement": {"value": 0.42, "unit": "mm"},
                },
            }
        ],
    }
    if balance:
        metrics["force_balance"] = {"status": balance}
    if source:
        metrics["metrics_source"].update(source)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "report-test", "resources": {}}))
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))
        zf.writestr(
            "geometry/topology_map.json",
            json.dumps({
                "format_version": "0.1",
                "entities": [
                    solid,
                    {"id": "face_001", "type": "face"},
                ],
            }),
        )
        zf.writestr("geometry/generated.step", "")
        zf.writestr("task/design_targets.yaml", yaml.safe_dump(targets, sort_keys=False))
        zf.writestr("results/computed_metrics.json", json.dumps(metrics))
        zf.writestr("simulation/runs/run_001/solver_input.inp", "*HEADING\nreport fixture\n")
        zf.writestr("simulation/runs/run_001/solver_run.json", json.dumps({
            "solver": "CalculiX",
            "status": "completed",
            "solved": True,
            "return_code": 0,
            "started_at": "2026-06-25T10:01:00Z",
            "finished_at": "2026-06-25T10:01:03Z",
        }))
        zf.writestr("simulation/runs/run_001/result.frd", "")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_engineering_report_endpoint_returns_self_contained_html_read_only(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    before = _digest(pkg_path)

    response = client.get(f"/api/projects/{project_id}/report")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert _digest(pkg_path) == before
    html = response.text
    assert "<!doctype html>" in html
    assert "Engineering Report" in html
    assert "Limits of this report" in html
    assert "does not certify design safety" in html
    assert "Evidence Status" in html  # the roll-up, no longer labelled a credibility stamp
    assert "Provenance" in html
    assert "<table>" in html
    assert "status-chip" in html
    assert "<pre>" not in html
    assert "max_von_mises_stress" in html
    assert "87.4" in html
    assert "simulation/runs/run_001/solver_input.inp" in html
    assert "simulation/runs/run_001/result.frd" in html
    assert "CalculiX" in html
    assert "Return code" in html
    assert "mounting_bolt_M6" in html
    assert "claim advancement" in html.lower()
    checks = html.split("Limits of this report")[0]
    assert "Current target checks" in checks
    assert "87.4 MPa" in checks and "&lt;= 200 MPa" in checks


@pytest.mark.parametrize(("status", "limit"), [("pass", 0.2), ("fail", 0.1)])
def test_report_distinguishes_face_check_from_global_result(status: str, limit: float) -> None:
    item = {
        "target_label": "Maximum absolute nodal Uy <loaded>",
        "actual": {"value": 0.157178, "unit": "mm"},
        "expected": {"comparator": "<=", "threshold": limit},
        "status": status,
        "evidence": {"run_id": "run_003", "governing_face_ids": ["face_1", "face_2"]},
        "notes": "Nodal samples only.",
    }
    credibility = {
        "design_targets": {"items": [item]},
        "result_evidence": {"key_results": {"max_displacement": {"value": 0.42, "unit": "mm"}}},
    }
    payload = {"project": {}, "report": {}, "review_packet": {}, "credibility": credibility}
    checks, details = _html_report(payload).split("Limits of this report", 1)
    assert status.upper() in checks and "Uy &lt;loaded&gt;" in checks
    assert "0.157178 mm" in checks and f"&lt;= {limit} mm" in checks
    assert "run_003" in checks and "face_1, face_2" in checks and "Nodal samples only." in checks
    assert "0.42" in details and "0.42" not in checks


def test_report_holds_conflicting_loads_and_escapes_reason() -> None:
    item = {
        "metric": "total_mass", "status": "unknown", "reason_code": "load_intent_conflict",
        "actual": {"value": None}, "notes": "Draft 95 N vs solved 60 N <script>",
    }
    html = _html_report({
        "project": {}, "report": {}, "review_packet": {},
        "credibility": {"design_targets": {"items": [item]}},
    })
    checks = html.split("Limits of this report")[0]
    assert "HOLD" in checks and "load intent conflict" in checks and "Unavailable" in checks
    assert "Draft 95 N vs solved 60 N &lt;script&gt;" in checks and "<script>" not in html


def _frd(disp: float, stress: float) -> str:
    def value(v: float) -> str:
        return f"{v:12.5E}"

    def node(nid: int, values: list[float]) -> str:
        return "    -1" + f"{nid:12d}" + "".join(value(v) for v in values)

    return "\n".join([
        "    1C                                                                         1",
        "    1UCUT.......................                                                2",
        "    -4  DISP        4    1",
        "    -5  D1          1    2    1    0",
        "    -5  D2          1    2    2    0",
        "    -5  D3          1    2    3    0",
        "    -5  ALL         1    2    0    1",
        node(1, [disp, 0.0, 0.0, disp]),
        "    -3",
        "    -4  S           6    1",
        "    -5  SXX         1    4    1    1",
        "    -5  SYY         1    4    2    1",
        "    -5  SZZ         1    4    3    1",
        "    -5  SXY         1    4    4    1",
        "    -5  SXZ         1    4    5    1",
        "    -5  SYZ         1    4    6    1",
        node(1, [stress, 0.0, 0.0, 0.0, 0.0, 0.0]),
        "    -3",
        " 9999",
    ]) + "\n"


def _add_second_run(pkg_path: Path, *, second_run_completed: bool = True, second_disp: float = 0.3) -> None:
    """Give the fixture the two runs a before/after actually needs.

    run_001 already has its `solver_run.json` from `_write_report_package`; only
    the second run's record is written here, so its completion can be varied.
    """
    with zipfile.ZipFile(pkg_path, "a") as zf:
        for run_id, disp, stress, revision in (
            ("run_001", 2.4, 140.0, 0),
            ("run_002", second_disp, 34.0, 1),
        ):
            zf.writestr(f"simulation/runs/{run_id}/outputs/result.frd", _frd(disp, stress))
            zf.writestr(f"simulation/runs/{run_id}/deck_provenance.json", json.dumps(
                {"run_id": run_id, "geometry_revision": revision}
            ))
        zf.writestr("simulation/runs/run_002/solver_run.json", json.dumps({
            "run_id": "run_002",
            "solver": "CalculiX",
            "state": "completed" if second_run_completed else "failed",
            "solved": second_run_completed,
            "analysis_type": "static",
        }))


def test_report_extracts_only_new_or_changed_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aieng import cae_run_comparison as runs
    from app import target_comparison

    def read_static_evidence(package, targets, metrics):
        # Exercise the same archived fields as the comparison without a full CAD handoff.
        with zipfile.ZipFile(package) as archive:
            root = "simulation/runs/run_002/"
            solver = json.loads(archive.read(root + "solver_run.json"))
            staged = runs._stage_frd(archive, root + "outputs/result.frd", tmp_path)
            runs._static_run_evidence(package, archive, "run_002", solver, staged)

    monkeypatch.setattr(target_comparison, "static_target_evidence", read_static_evidence)
    monkeypatch.setattr(runs, "_kept_metrics", {})

    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings)
    for disp, change, read in [(0.3, "-87.5%", ["run_001", "run_002"]), (1.2, "-50.0%", ["run_002"])]:
        _write_report_package(pkg_path, source={"run_id": "run_002"})
        _add_second_run(pkg_path, second_disp=disp)
        with patch.object(
            runs, "extract_computed_metrics", wraps=runs.extract_computed_metrics,
        ) as extract:
            response = client.get(f"/api/projects/{project_id}/report")

        assert response.status_code == 200, response.text
        assert change in response.text
        assert sorted(call.kwargs["run_id"] for call in extract.call_args_list) == read


def test_report_carries_the_before_after_comparison(tmp_path: Path) -> None:
    """The deliverable the promised task ends with, in the artifact a user is handed.

    Before this the report could only show where the design ENDED UP:
    `results/computed_metrics.json` is one fixed path, so the re-solve's
    extraction had already replaced the baseline's numbers. The section
    re-derives each column from its own run's FRD.
    """
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    _add_second_run(pkg_path)
    before = _digest(pkg_path)

    response = client.get(f"/api/projects/{project_id}/report")

    assert response.status_code == 200, response.text
    assert _digest(pkg_path) == before, "the report must not write into the package"
    html = response.text
    assert "Design Change (Before / After)" in html
    assert "geometry revision 0" in html and "geometry revision 1" in html
    assert "Active geometry revision: unknown. Revalidation: unknown." in html
    assert "geometry revision 1, relation to active revision unknown" in html
    assert "Static applied resultant (X, Y, Z): unknown. Force balance: unknown." in html
    assert "-87.5%" in html, "the displacement change should be reported as a percentage"
    assert "simulation/runs/run_001/outputs/result.frd" in html
    assert "simulation/runs/run_002/outputs/result.frd" in html


def test_comparison_pairs_each_resultant_with_its_run_and_revision() -> None:
    html = _run_comparison_html({
        "status": "ok", "active_geometry_revision": 1, "requires_revalidation": True,
        "geometry_changed": True,
        "baseline": {
            "run_id": "run_001", "geometry_revision": 0, "geometry_relation": "older",
            "analysis_type": "static",
            "force_balance": {"status": "balanced", "applied_n": [100, 0, 0]},
        },
        "current": {
            "run_id": "run_002", "geometry_revision": 1, "geometry_relation": "same_revision",
            "analysis_type": "static",
            "force_balance": {"status": "unbalanced", "applied_n": [0, -200, 3.5]},
        },
        "comparison": [{"metric": "stress", "before": 140, "after": 34}],
    })
    assert "Active geometry revision: 1. Revalidation: required." in html
    assert (
        "Before:</strong> run_001 (geometry revision 0, older than active). "
        "Static applied resultant (X, Y, Z): (100, 0, 0) N. Force balance: balanced."
    ) in html
    assert (
        "After:</strong> run_002 (geometry revision 1, active revision). "
        "Static applied resultant (X, Y, Z): (0, -200, 3.5) N. Force balance: unbalanced."
    ) in html
    assert "Equal resultants do not establish equivalent setups" in html
    assert html.index("unbalanced") < html.index("<td>stress</td>")


def test_nonstatic_comparison_omits_static_evidence() -> None:
    html = _run_comparison_html({
        "status": "ok", "active_geometry_revision": 0, "requires_revalidation": False,
        "baseline": {"analysis_type": "buckling"}, "current": {"analysis_type": "buckling"},
    })
    assert "Active geometry revision: 0. Revalidation: not required." in html
    assert "resultant" not in html and "balance" not in html


def test_report_identifies_default_pair_and_limits_key_results_to_extraction(tmp_path: Path) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    _add_second_run(pkg_path)
    with zipfile.ZipFile(pkg_path, "a") as zf:
        root = "simulation/runs/run_003"
        zf.writestr(f"{root}/outputs/result.frd", _frd(1.2, 70.0))
        zf.writestr(f"{root}/deck_provenance.json", json.dumps({"geometry_revision": 0}))
        zf.writestr(f"{root}/solver_run.json", json.dumps({"state": "completed", "solved": True}))

    args = {"project_id": project_id}
    default = _rt.invoke_tool("cae.compare_runs", args)
    previous = _rt.invoke_tool("cae.compare_runs", {**args, "baseline_run": "run_002"})
    assert default["baseline"]["run_id"] == "run_001"
    assert previous["baseline"]["run_id"] == "run_002"
    assert default["current"]["run_id"] == previous["current"]["run_id"] == "run_003"

    # A mistaken selector must never silently compare the first and last runs.
    for selectors in (
        {"baseline_run_id": "run_002", "current_run_id": "run_003"},
        {"current_run": "run_002", "baseline_run": ""},
        {"current_run": "run_002", "currentRun": "run_003"},
        {"load_case_id": None},
        {"run_ids": ["run_002", "run_003"]},
    ):
        rejected = _rt.invoke_tool("cae.compare_runs", {**args, **selectors})
        assert rejected.get("code") == "invalid_input", selectors
        assert "baseline" not in rejected and "current" not in rejected
    legacy = _rt.invoke_tool("cae.compare_runs", {**args, "baselineRun": "run_001", "currentRun": "run_002"})
    assert legacy["current"]["run_id"] == "run_002"

    report = _rt.invoke_tool("report.generate", {**args, "include_html": True})
    html = report["html"]
    assert "Before:</strong> run_001" in html and "After:</strong> run_003" in html
    assert "-50.0%" in html
    assert "near-zero" not in html and "SAME geometry" in html
    assert "first and last runs with results" in html
    assert "run ID order" not in html
    assert report["summary"]["run_comparison"] == {
        "baseline_run": "run_001", "current_run": "run_003",
    }
    scope = report["summary"]["results_scope"]
    assert "not a governing envelope" in scope and scope in html


@pytest.mark.parametrize("bad_run, source", [
    ("run_002", {"run_id": "run_002"}),
    ("run_002", {"source_files": ["simulation/runs/run_002/outputs/result.frd"]}),
    ("run_003", {"run_id": "run_002"}),
])
def test_report_checks_the_extraction_not_just_the_comparison_pair(
    tmp_path: Path, bad_run: str, source: dict,
) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path, source=source)
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps(
            {"materials": [{"name": "Al6061-T6", "yield_strength": 276.0}]}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", _frd(1.0, 100.0))
        for run in ("run_002", "run_003"):
            root = f"simulation/runs/{run}/"
            files = {"solver_input.inp": b"*HEADING\n", "outputs/result.frd": _frd(0.42, 87.4).encode()}
            hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
            if run == bad_run:
                files["outputs/result.frd"] = _frd(0.5, 120.0).encode()
            for name, data in files.items():
                zf.writestr(root + name, data)
            zf.writestr(root + "solver_run.json", json.dumps({
                "run_id": run, "state": "completed", "solved": True, "artifact_sha256": hashes,
            }))

    output = _rt.invoke_tool("report.generate", {"project_id": project_id, "include_html": True})
    summary = output["summary"]
    if bad_run == "run_002":
        assert summary["run_comparison"] == {"baseline_run": "run_001", "current_run": "run_003"}
        assert summary["claim_tier"] == "geometry_link_mismatch"
        assert summary["yield_margin"] is None
        assert "run_002: geometry link mismatch: Solver outputs/result.frd hash" in summary["results_scope"]
        assert "<strong>Claim tier</strong> geometry_link_mismatch" in output["html"]
        assert "yield 276 MPa / peak" not in output["html"]
    else:
        assert "run_003: geometry link mismatch" in output["html"]
        assert summary["claim_tier"] == "executed_solver_result"
        assert summary["yield_margin"] == pytest.approx(276.0 / 87.4)


def test_a_caveat_on_the_comparison_reaches_the_report_warnings(tmp_path: Path) -> None:
    """The delta is only worth as much as the runs behind it.

    Here the second solve did not finish. The numbers still parse out of the
    FRD it left behind, so the table renders — and rendering only the table
    would drop exactly the caveat that decides whether the change means
    anything. The comparison's own warnings join the report's.
    """
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    _add_second_run(pkg_path, second_run_completed=False)

    html = client.get(f"/api/projects/{project_id}/report").text

    assert "Design Change (Before / After)" in html
    assert "run_002 did not complete" in html


def test_report_with_one_run_says_there_is_nothing_to_compare(tmp_path: Path) -> None:
    """An empty section would read as "nothing changed"; the refusal is the answer."""
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)

    html = client.get(f"/api/projects/{project_id}/report").text

    assert "Design Change (Before / After)" in html
    assert "needs two runs with results" in html


def test_report_generate_runtime_tool_returns_html_without_claim_advancement(tmp_path: Path) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)

    original_build = _rt.build_plan
    _rt.build_plan = lambda _msg, pid: [
        {"name": "report.generate", "description": "engineering report", "input": {"project_id": pid}}
    ]
    try:
        response = client.post(
            "/api/runtime/runs",
            json={
                "message": "generate engineering report",
                "project_id": project_id,
                "tool_input": {"project_id": project_id},
            },
        )
    finally:
        _rt.build_plan = original_build

    assert response.status_code == 200, response.text
    run = response.json()
    assert run["status"] == "completed"
    output = run["tool_results"][0]["output"]
    assert output["ok"] is True
    assert output["tool"] == "report.generate"
    assert output["claim_advancement"] == "none"
    assert output["credibility_summary"]["result_evidence"] == "present"
    # Written to the project's reports/ folder, not returned inline: ~60 KB of
    # HTML overflowed Claude Code's MCP output cap.
    assert "html" not in output
    report = Path(output["report_path"])
    assert report.parent == pkg_path.parent / "reports"
    assert "Engineering Report" in report.read_text(encoding="utf-8")
    assert output["summary"]["claim_tier"] == "executed_solver_result"
    assert output["summary"]["run_comparison"] is None
    assert "step_load_cases" not in output["summary"]
    assert "cad_review" not in output["summary"]
    assert "CAD target checks" not in report.read_text(encoding="utf-8")
    assert "STEP load cases" not in report.read_text(encoding="utf-8")


@pytest.fixture
def report_project(tmp_path: Path) -> tuple[str, Path]:
    settings = _make_settings(tmp_path)
    create_app(settings)
    return _make_project(settings)


@pytest.mark.parametrize(("limit", "balance", "verdict"), [
    (200, "balanced", "pass"), (80, "balanced", "fail"), (200, None, "hold"),
])
def test_report_summary_checks_the_saved_reading_against_the_limit(report_project, limit, balance, verdict):
    from app import runtime

    project_id, package = report_project
    _write_report_package(package, stress_limit=limit, balance=balance)
    out = runtime.invoke_tool("report.generate", {"project_id": project_id})
    checks = out["summary"]["simulation_checks"]
    row, = checks["items"]
    assert checks["verdict"] == row["verdict"] == verdict
    assert row["quantity"] == "Stress below yield"
    assert row["actual"] == "87.4 MPa" and row["target"] == f"<= {limit} MPa"
    if balance is None:
        assert "force balance" in row["evidence"]


def test_summary_counts_failures_beyond_display_limit():
    from app.engineering_report import simulation_checks_summary

    items = [{"status": "pass"}] * 20 + [{"status": "fail"}]
    checks = simulation_checks_summary({"credibility": {"design_targets": {"items": items}}})
    assert checks["verdict"] == "fail"
    assert len(checks["items"]) == 20 and "omitted" in checks["notes"][-1]


def test_report_summary_withholds_reading_on_load_conflict(report_project):
    from app import runtime

    project_id, package = report_project
    _write_report_package(package)
    # Supply the static reader's conflict without requiring the CAD kernel.
    conflict = {
        "status": "unknown", "reason_code": "load_intent_conflict", "actual": {"value": None},
        "notes": "Draft 95 N vs solved 60 N", "evidence": {"run_id": "run_001"},
    }
    with patch("app.target_comparison.static_target_evidence", return_value=({"stress_pass": conflict}, {})):
        out = runtime.invoke_tool("report.generate", {"project_id": project_id})
    checks = out["summary"]["simulation_checks"]
    row, = checks["items"]
    assert checks["verdict"] == row["verdict"] == "hold"
    assert row["actual"] == "Unavailable" and "run_001" in row["evidence"]
    assert conflict["notes"] in checks["notes"]


def test_report_geometry_hold_explains_revalidation_in_both_views(report_project):
    from app import runtime

    project_id, package = report_project
    _write_report_package(package)
    with zipfile.ZipFile(package, "a") as zf:
        zf.writestr("state/revalidation_status.json", json.dumps({
            "requires_revalidation": True, "reason": "geometry_changed",
            "current_geometry_revision": 23, "last_validated_geometry_revision": 17,
        }))

    out = runtime.invoke_tool("report.generate", {"project_id": project_id, "include_html": True})
    checks = out["summary"]["simulation_checks"]
    assert checks["verdict"] == "hold" and checks["items"] == []
    section = out["html"].split("Limits of this report")[0]
    assert "87.4 MPa" not in section
    for message in (" ".join(checks["notes"]), section):
        assert all(term in message.lower() for term in ("geometry", "23", "17", "binding", "mesh", "rerun"))


@pytest.mark.parametrize("bad_id", ["shaft/hub; clearance passes", "x" * 129])
def test_report_cad_review_identifies_nonportable_id(tmp_path: Path, bad_id: str) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, pkg = _make_project(settings)
    _write_report_package(pkg)
    targets = [dict(kind="part_count", count=1), dict(kind="part_count", count=2, id=bad_id)]
    checked = runtime.invoke_tool("cad.validate_targets", dict(project_id=pid, targets=targets))
    review = dict(targets=targets, expected_acceptance_id=checked["acceptance_id"])
    result = runtime.invoke_tool("report.generate", dict(project_id=pid, cad_review=review))
    assert result["code"] == "report_error"
    assert "cad_review.targets[1].id" in result["message"]
    assert "128" in result["message"] and "cad_validate_targets" in result["message"]
    assert not list((pkg.parent / "reports").glob("*"))

    targets[1]["id"] = "shaft_fit".ljust(128, "x")
    checked = runtime.invoke_tool("cad.validate_targets", dict(project_id=pid, targets=targets))
    review = dict(targets=targets, expected_acceptance_id=checked["acceptance_id"])
    result = runtime.invoke_tool("report.generate", dict(project_id=pid, cad_review=review))
    assert result["status"] == "completed"


def test_report_cad_review_rejects_stale_or_forged_inputs_before_writing(tmp_path: Path) -> None:
    from app import runtime as rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, pkg = _make_project(settings)
    _write_report_package(pkg)
    targets = [dict(kind="part_count", count=1), dict(kind="part_count", count=2)]
    checked = rt.invoke_tool("cad.validate_targets", dict(project_id=pid, targets=targets))
    review = dict(targets=targets, expected_acceptance_id=checked["acceptance_id"])
    for bad in (
        None, dict(targets=targets), dict(review, targets=[]), dict(review, targets=targets[::-1]),
        dict(review, verdict="pass"), dict(review, measured=1), dict(review, extra=True),
        dict(review, preview_motion={}), dict(review, motion_criteria={}),
        dict(review, targets=[dict(targets[0], measured=1), targets[1]]),
    ):
        result = rt.invoke_tool("report.generate", dict(project_id=pid, cad_review=bad))
        assert result["status"] == "error", bad
        assert not list((pkg.parent / "reports").glob("*")), bad


def test_report_cad_review_dimensions(report_project):
    from app import runtime

    pid, pkg = report_project
    _write_report_package(pkg, balance="balanced", bounds=[0, 0, 0, 20, 40, 60])
    part = "machined_bracket"
    targets = [
        dict(id="envelope", kind="overall_size", size_mm=[20, 40, 60]),
        dict(id="stock", kind="part_size", part=part, size_mm=[20, 45, 52], tolerance_mm=2),
        dict(id="position", kind="part_center", part=part, center_mm=[6, 20, 30]),
    ]
    checked = runtime.invoke_tool("cad.validate_targets", dict(project_id=pid, targets=targets))
    review = dict(targets=targets, expected_acceptance_id=checked["acceptance_id"])
    out = runtime.invoke_tool("report.generate", dict(project_id=pid, cad_review=review, include_html=True))
    assert out["summary"]["simulation_checks"]["verdict"] == "pass"
    envelope, stock, position = out["summary"]["cad_review"]["items"]
    assert [row["status"] for row in (envelope, stock, position)] == ["pass", "fail", "fail"]
    html = unescape(out["html"])
    for row, target in zip((envelope, stock, position), targets):
        assert row["id"] == target["id"] and row["kind"] == target["kind"]
        for field in ("expected", "measured", "detail"):
            assert row[field] and row[field] in html
    assert re.search(r"X.*Y.*Z", stock["measured"]) and "mm" in stock["measured"]
    assert re.search(r"20.*40.*60", stock["measured"])
    assert re.search(r"20.*45.*52.*\b2\b", stock["expected"])
    assert re.search(r"\b1\b", position["expected"])
    assert part in stock["detail"] and part in position["detail"]
    # Signed measured minus expected, then excess beyond explicit 2 mm / default 1 mm.
    assert re.search(r"Y.*-5.*\b3\b", stock["detail"])
    assert re.search(r"Z.*\+8.*\b6\b", stock["detail"])
    assert re.search(r"X.*\+4.*\b3\b", position["detail"])


@pytest.mark.parametrize(("target", "verdict"), [
    (dict(kind="part_count", count=2), "fail"),
    # This package has no solid bounds.
    (dict(kind="overall_size", size_mm=[10, 20, 30]), "unknown"),
])
def test_report_cad_review_nonpass(tmp_path: Path, target: dict, verdict: str) -> None:
    from app import cad_generation, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, pkg = _make_project(settings)
    _write_report_package(pkg)
    targets = [dict(target, id="bracket-check")]
    checked = cad_generation.validate_targets(settings, pid, dict(targets=targets))
    review = dict(targets=targets, expected_acceptance_id=checked["acceptance_id"])
    result = runtime.invoke_tool("report.generate", dict(project_id=pid, cad_review=review))
    assert result["status"] == "completed"
    assert result["summary"]["cad_review"]["verdict"] == verdict
    row, = result["summary"]["cad_review"]["items"]
    assert row["status"] == verdict and checked["targets"][0]["detail"] in row["detail"]
    if verdict == "unknown":
        assert not re.search(r"[+-]\d", row["detail"])
    html = Path(result["report_path"]).read_text(encoding="utf-8")
    section, = [part for part in html.split("<h2>") if part.startswith("CAD target checks</h2>")]
    assert "starting pose" in section.lower() and verdict in section.lower()
    assert "bracket-check" in section and checked["targets"][0]["detail"] in section

    checked["targets"][0]["detail"] = "<script>alert(1)</script>"
    escaped = generate_engineering_report(settings, pid, cad_review=checked)["html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in escaped
    assert "<script>alert(1)</script>" not in escaped


@pytest.mark.parametrize("stress, verdict, label", [
    (100, "unverified", "Within limits on this mesh"),
    (125, "exceeds_limit", "Exceeds limit on this mesh"),
])
def test_named_screen_in_report_and_summary(tmp_path, monkeypatch, stress, verdict, label):
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings)
    _write_report_package(package)
    whole = {
        "stress_mpa": stress, "stress_case": "<pull>", "stress_margin_mpa": 100 - stress,
        "displacement_mm": 1.5, "displacement_case": "bend", "displacement_margin_mm": 0.5,
        "governing_case": "<pull>", "governing_metric": "stress", "verdict": verdict,
    }
    region = dict(whole, name="A&B", stress_mpa=50, stress_margin_mpa=50,
                  governing_case="bend", governing_metric="displacement", verdict="unverified")
    loads = [{"force_n": 10, "at": "<tip>"}, {"force_n": 15, "at": "end"}]
    reads = []

    def read(path):
        reads.append(path)
        return {
            "status": "ok", "verdict": verdict, "issues": [],
            "expected_cases": ["bend", "<pull>"], "evaluated_cases": ["<pull>", "bend"],
            "cases": {
                "<pull>": {"run_id": "run_001", "simultaneous_loads": loads, "stress_peak_singular": True},
                "bend": {"run_id": "run_002", "simultaneous_loads": loads[:1], "large_deformation": True},
            },
            "allowable_mpa": 100, "displacement_limit_mm": 2, "whole_part": whole, "regions": [region],
            "thinning_allowed": False, "convergence": "unverified_single_mesh",
            "units": {"stress": "MPa", "displacement": "mm"},
        }

    monkeypatch.setattr("app.engineering_report.read_case_screen", read)
    out = runtime.invoke_tool("report.generate", {"project_id": project_id, "include_html": True})
    assert reads == [package]
    page = out["html"]
    summary = out["summary"]["step_load_cases"]
    assert summary["decision"] == f"{label}: stress governs in <pull>"
    assert page.index(label + ": stress governs in &lt;pull&gt;") < page.index("Evidence Status")
    assert summary["scope"] in page and "no strength verification or permission to thin" in summary["scope"]
    assert "Historical named batch" in page and summary["thinning_allowed"] is False
    assert "last extraction" in out["summary"]["results_scope"] in page
    assert "Expected: bend, &lt;pull&gt;" in page and "Evaluated: &lt;pull&gt;, bend" in page
    assert "<pull>" not in page and "<tip>" not in page
    assert "&lt;pull&gt;: possible stress singularity" in page and "bend: large deformation" in page
    assert "simultaneously" in page and "10 N at &lt;tip&gt;" in page and "15 N at end" in page
    assert "A&amp;B" in page and "Governing: displacement in" in page
    assert f"{stress} MPa / 100 MPa" in page and f"{100-stress:+d} MPa" in page
    assert "1.5 mm / 2 mm" in page and "+0.5 mm" in page and ">75.0%<" in page
    assert summary["whole_part"]["stress_ratio"] == stress / 100
    assert summary["regions"][0]["displacement_ratio"] == 0.75
    for i, name in enumerate(["<pull>", "bend"]):
        run = summary["cases"][name]["run_id"]
        assert f'href="#case-{i}"' in page and f'id="case-{i}"' in page
        assert f"({run})</a>" in page and f"<code>{run}</code>" in page


def test_incomplete_named_screen_without_limits_or_results(tmp_path, monkeypatch):
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings)
    _write_report_package(package)
    screen = {
        "status": "incomplete", "verdict": "incomplete", "issues": ["Missing <record>"],
        "expected_cases": ["pull"], "evaluated_cases": [],
        "regions": [{"name": "tip", "missing_evidence": ["pull"]}],
    }
    monkeypatch.setattr("app.engineering_report.read_case_screen", lambda path: screen)
    out = runtime.invoke_tool("report.generate", {"project_id": project_id, "include_html": True})
    summary = out["summary"]["step_load_cases"]
    assert summary["decision"] == "Incomplete" and summary["issues"] == ["Missing <record>"]
    assert "STEP load cases: Incomplete" in out["html"]
    assert "Missing &lt;record&gt;" in out["html"] and "Missing evidence: pull" in out["html"]
    assert "Within limits" not in out["html"]


def test_report_generate_returns_the_html_inline_when_asked(tmp_path: Path) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    before = _digest(pkg_path)

    output = _rt.invoke_tool("report.generate", {"project_id": project_id, "include_html": True})

    assert "Engineering Report" in output["html"]
    assert "load_envelope" not in output["summary"]
    assert Path(output["report_path"]).is_file()
    assert _digest(pkg_path) == before   # never written into the package


def test_report_selected_loaded_faces(tmp_path: Path) -> None:
    from app.runtime import invoke_tool

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings)
    package.write_bytes((_WORKSPACE_ROOT / "scripts/bench/agent_ab/transfer_fork/redistributed.aieng").read_bytes())
    before = _digest(package)
    output = invoke_tool("report.generate", {
        "project_id": project_id, "include_html": True,
        "load_envelope": {"component": "Uz", "limit_mm": .10759,
                          "run_ids": ["run_001", "run_003", "run_999"]},
    })
    assert _digest(package) == before
    review = output["summary"]["load_envelope"]
    assert review["status"] == "fail"
    failed, uncertain, missing = review["runs"]
    assert failed["run_id"] == "run_001" and failed["status"] == "fail"
    assert uncertain["status"] == missing["status"] == "insufficient_evidence"
    assert not missing["faces"] and "Missing" in missing["reason"]
    assert any(f["sampled_max"] < .10759 < f["bernstein_upper_bound"] for f in uncertain["faces"])
    section = output["html"].split("Selected-run load envelope: fail")[1].split("</section>")[0]
    assert review["case_coverage"]["status"] == "unchecked" and "coverage: unchecked" in section
    assert "|Uz| ≤ 0.10759 mm" in section and "run_002" not in section
    assert missing["reason"] in unescape(section)
    assert "Requested limit" in section and "excess" in section and "current project" in section
    for row, loads in ((failed, [-20, -70]), (uncertain, [-55, -35])):
        assert [f["force_n"][2] for f in row["faces"]] == pytest.approx(loads)
        assert f'{row["run_id"]}: {row["status"]}' in section
        assert f'{row["recorded_target_element_size_mm"]} mm' in section
        for face in row["faces"]:
            assert face["nset"] in section and ", ".join(map(str, face["force_n"])) in section
            assert str(face["sampled_max"]) in section and str(face["bernstein_upper_bound"]) in section


def test_report_required_load_cases(tmp_path: Path) -> None:
    from app.runtime import invoke_tool

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings)
    package.write_bytes((_WORKSPACE_ROOT / "scripts/bench/agent_ab/transfer_fork/redistributed.aieng").read_bytes())
    case = {"face_014": [0, 0, -70], "face_015": [0, 0, -20]}
    reverse = {"face_014": [0, 0, 70], "face_015": [0, 0, 20]}

    def report(cases, **options):
        output = invoke_tool("report.generate", {
            "project_id": project_id, "include_html": True,
            "load_envelope": {"component": "Uz", "limit_mm": 1, "run_ids": ["run_001"],
                              "load_cases_n": cases, **options},
        })
        return output["summary"]["load_envelope"], output["html"]

    review, page = report([case], target_element_size_mm=3)
    assert review["status"] == "pass" and review["case_coverage"]["status"] == "complete"
    assert "Required recorded mesh target: 3 mm" in page
    review, page = report([case, reverse, {"face_014": [0, 0, -70]},
                           {**case, "face_015": [0, 0, -21]}, {**case, "face_015": [1, 0, -20]}])
    assert review["status"] == "insufficient_evidence"
    covered, *missing = review["case_coverage"]["cases"]
    assert covered["matched_run_ids"] == ["run_001"]
    assert all(c["status"] == "missing" and not c["matched_run_ids"] for c in missing)
    assert missing[0]["forces_n"] == reverse
    assert "coverage: incomplete" in page and "Matched runs: run_001" in page
    assert "Case 2: missing" in page and "face_014: [0, 0, 70]" in page
    wrong, _ = report([case], target_element_size_mm=4)
    assert wrong["status"] == "insufficient_evidence"
    assert not wrong["case_coverage"]["cases"][0]["matched_run_ids"]
    overlap, _ = report([case, {**case, "face_015": [0, 0, -20.0000001]}])
    assert overlap["status"] == "insufficient_evidence"
    assert overlap["case_coverage"]["ambiguous_run_ids"] == ["run_001"]
    failed, _ = report([case, reverse], limit_mm=.1)
    assert failed["status"] == failed["case_coverage"]["cases"][0]["status"] == "fail"
    assert failed["case_coverage"]["status"] == "incomplete"


def _write_face_archive(package: Path, run: str) -> None:
    # One quadratic tetrahedron, uniform traction on the z=0 face.
    nodes = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1), (.5, 0, 0),
             (.5, .5, 0), (0, .5, 0), (0, 0, .5), (.5, 0, .5), (0, .5, .5)]
    deck = "*NODE\n" + "".join(f"{i},{x},{y},{z}\n" for i, (x, y, z) in enumerate(nodes, 1))
    deck += """*ELEMENT,TYPE=C3D10,ELSET=EALL
1,1,2,3,4,5,6,7,8,9,10
*NSET,NSET=BASE
1,2,4,5,8,9
*NSET,NSET=LOAD_001
1,2,3,5,6,7
*BOUNDARY
BASE,1,3,0
*STEP
*STATIC
*CLOAD
5,3,-1
6,3,-1
7,3,-1
*END STEP
"""

    def rows(values):
        return "".join(f" -1{i:10d}{x:12.5E}{y:12.5E}{z:12.5E}\n"
                       for i, (x, y, z) in enumerate(values, 1)) + " -3\n"

    frd = "    2C                        10     1\n" + rows(nodes)
    frd += "    3C 1 1\n -1 1 6 0 1\n -2 1 2 3 4 5 6 7 8 9 10\n -3\n"
    header = "  100CL  101 1.000000000          10                     0    1           1\n"
    frd += header + " -4  DISP        3    1\n -5  D1\n -5  D2\n -5  D3\n"
    frd += rows((0, 0, -.2 * y) for _, y, _ in nodes)
    frd += header + " -4  FORC        3    1\n -5  F1\n -5  F2\n -5  F3\n"
    frd += rows([(0, 1, 1), (0, 0, 1), (0, 0, 0), (0, -1, 1),
                 (0, 0, -1), (0, 0, -1), (0, 0, -1)] + [(0, 0, 0)] * 3) + " 9999\n"
    prefix = f"simulation/runs/{run}/"
    artifacts = {"solver_input.inp": deck, "outputs/result.frd": frd}
    hashes = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in artifacts.items()}
    records = {
        "manifest.json": {"units": {"length": "mm", "force": "N", "stress": "MPa"}},
        "state/revalidation_status.json": {
            "current_geometry_revision": 1, "last_validated_geometry_revision": 1,
            "requires_revalidation": False, "geometry_modified": False, "validated_by_run_id": run},
        "simulation/cae_mapping.json": {"mappings": [
            {"cae_entity": "LOAD_001", "cae_target_id": "load", "face_ids": ["face_001"],
             "mapping_status": "mapped"}]},
        "geometry/topology_map.json": {"entities": [
            {"type": "face", "id": "face_001", "bounding_box": [0, 0, 0, 1, 1, 0]}]},
        prefix + "deck_provenance.json": {
            "run_id": run, "geometry_revision": 1, "solver_input": prefix + "solver_input.inp",
            "setup_bindings": {"load": ["face_001"]}, "setup_nsets": {"LOAD_001": ["load"]},
            "geometry_link": {"step_sha256": hashlib.sha256(b"step").hexdigest(),
                              "mesh_sha256": hashlib.sha256(b"mesh").hexdigest(),
                              "solver_input_sha256": hashes["solver_input.inp"]}},
        prefix + "solver_run.json": {
            "run_id": run, "solver": "CalculiX", "analysis_type": "static", "return_code": 0,
            "state": "completed", "solved": True, "input_files": [prefix + "solver_input.inp"],
            "output_files": [prefix + "outputs/result.frd"], "artifact_sha256": hashes},
    }
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/source.step", "step")
        for key, value in records.items():
            archive.writestr(key, json.dumps(value))
        for key, value in artifacts.items():
            archive.writestr(prefix + key, value)


@pytest.mark.parametrize("run", ["run_001", "tubecheck", "A-" + "z" * 62])
def test_archived_face_run_ids(tmp_path: Path, run: str) -> None:
    from app.runtime import invoke_tool

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings)
    _write_face_archive(package, run)
    request = {"component": "Uz", "limit_mm": .3, "run_ids": [run]}
    args = {"project_id": project_id, "load_envelope": request}
    review = invoke_tool("cae.compare_runs", args)
    assert review["status"] == "pass", review
    assert review["governing"]["run_id"] == run
    report = invoke_tool("report.generate", args)["summary"]["load_envelope"]
    for result in (review, report):
        assert result["runs"][0]["faces"][0]["sampled_max"] == .2
    missing = invoke_tool("cae.compare_runs", {**args, "load_envelope": {**request, "run_ids": ["refined"]}})
    assert missing["status"] == "insufficient_evidence" and not missing["runs"][0]["faces"]


def test_report_rejects_invalid_load_envelopes(tmp_path: Path) -> None:
    from app.runtime import invoke_tool

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, package = _make_project(settings)
    _write_report_package(package)
    base = {"component": "Uz", "limit_mm": .1, "run_ids": ["run_001"]}
    case = {"face_001": [1, 0, 0]}
    for ids in ([""], ["../run"], ["a\\b"], ["a b"], ["a\n"], ["é"], ["a" * 65], [1], ["a", "a"]):
        args = {"project_id": project_id, "load_envelope": {**base, "run_ids": ids}}
        assert invoke_tool("cae.compare_runs", args)["code"] == "invalid_input", ids
        assert invoke_tool("report.generate", args)["status"] == "error", ids
    for request in (
        None, {"component": "Uz", "limit_mm": .1},
        {**base, "run_ids": None}, {**base, "run_ids": []}, {**base, "component": "magnitude"},
        {**base, "limit_mm": True}, {**base, "limit_mm": float("inf")}, {**base, "limit_mm": 0},
        {**base, "redistribute_force_n": [0, 0, -90]}, {**base, "status": "pass"},
        {**base, "target_element_size_mm": 3},
        *({**base, "load_cases_n": [case], "target_element_size_mm": x}
          for x in (0, True, float("nan"), float("inf"))),
        *({**base, "load_cases_n": cases} for cases in (
            [], [case, case], [{}], [{"bad id": [1, 0, 0]}], [{"face_001": [1, 2]}],
            *([{"face_001": [0, x, 0]}] for x in (0, True, float("nan"), float("inf"))),
        )),
    ):
        output = invoke_tool("report.generate", {"project_id": project_id, "load_envelope": request})
        assert output["status"] == "error" and "load_envelope" in output["message"], request
    assert not list((package.parent / "reports").glob("*.html"))


def test_report_generate_tool_is_registered() -> None:
    from app.runtime import registered_tools_info

    tools = {tool["name"]: tool for tool in registered_tools_info()}
    assert "report.generate" in tools
    # It writes the report file into the project's reports/ folder, so it is no
    # longer "read-only" — but it never touches the .aieng package.
    assert "never writes into the .aieng package" in tools["report.generate"]["description"]


def test_the_report_states_what_a_reviewer_needs_to_judge_the_numbers(tmp_path: Path) -> None:
    """Found by a cold-agent trial: the report said "Credibility: unknown" for an
    executed solver result, called the solver's metrics a user import, listed a
    hole pattern as a part, and omitted the setup, mesh, convergence, peaks and
    margin. Every one of those is read from the package."""
    settings = _make_settings(tmp_path)
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({
            "element_type": "C3D10", "element_count": 1234, "target_size_mm": 2.5,
            "accuracy": {"band": "reliable", "reason": "2 elements through the wall"},
        }))
        zf.writestr("analysis/mesh_convergence_report.json", json.dumps({
            "overall_verdict": "not_converged", "mesh_sizes": [4.0, 2.8, 2.0],
            "verdicts": {"max_von_mises_stress": "oscillatory_not_converged"},
        }))
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps(
            {"materials": [{"name": "Al6061-T6", "yield_strength": 276.0}]}))
        zf.writestr("results/field_regions.json", json.dumps({
            "source_frd": "simulation/runs/run_001/outputs/result.frd",
            "clusters": [{"id": "cluster_001", "magnitude": {"value": 87.4, "unit": "MPa"},
                          "location": {"x": 0, "y": 0, "z": 0},
                          "peak_location": {"node_id": 7, "x": 30.0, "y": 2.5, "z": 37.0},
                          "node_count": 3, "feature_ref": None, "cae_target_ref": "load_001"}],
        }))

    out = generate_engineering_report(settings, project_id)

    html = out["html"]
    assert "<strong>Claim tier</strong> executed_solver_result" in html
    assert out["provenance"]["metrics_source"] == {"tool": "frd_parser_v1", "software": "CalculiX"}
    assert "Analysis Setup and Result Quality" in html
    assert "oscillatory_not_converged" in html and "1234 elements" in html
    assert "(30.0, 2.5, 37.0)" in html and "load_001" in html
    assert out["analysis"]["margin"]["ratio"] == pytest.approx(276.0 / 87.4)
    assert "No data available" not in html
    assert len(out["report"]["warnings"]) == len(set(out["report"]["warnings"]))
    assert str(pkg_path) not in " ".join(out["report"]["warnings"])


def test_archived_static_readings_keep_missing_link_target_note(tmp_path: Path) -> None:
    from app.cae_load_cases import FORMAT_VERSION, acceptance_to_design_targets

    settings = _make_settings(tmp_path)
    project_id, package = _make_project(settings)
    package.write_bytes((_WORKSPACE_ROOT / "scripts/bench/agent_ab/transfer_fork/fork.aieng").read_bytes())
    case = {
        "name": "load_case_001", "analysis_type": "static", "material": "Al", "fix": "-X",
        "load": {"at": "end face", "force_n": 90, "direction": "-Z"},
        "acceptance": {"max_displacement_mm": 0.2},
    }
    with zipfile.ZipFile(package, "a") as zf:
        zf.writestr("task/cae_load_cases.json", json.dumps({"format_version": FORMAT_VERSION, "load_cases": [case]}))
        zf.writestr("task/design_targets.yaml", yaml.safe_dump(acceptance_to_design_targets(case)))

    out = generate_engineering_report(settings, project_id)
    assert "Missing evidence linking the archived run" in out["html"]
    assert "Archived Key Results" in out["html"]
    assert out["analysis"]["claim_tier"] != "geometry_link_mismatch"
    assert out["analysis"]["margin"] is None


@pytest.mark.parametrize(("deck_revision", "changed"), [(1, True), (0, True), (1, False)])
def test_report_reopened_with_load_requirements(tmp_path: Path, deck_revision: int, changed: bool) -> None:
    from app.cae_load_cases import FORMAT_VERSION

    settings = _make_settings(tmp_path)
    project_id, package = _make_project(settings)
    _write_report_package(package, source={"run_id": "run_001"})
    service = {
        "name": "service <pull>", "material": "Al6061-T6", "fix": "bottom",
        "load": {"at": "end face", "force_n": 315, "direction": "-Z"},
        "acceptance": {"max_displacement_mm": 0.65},
    }
    peak = {
        **service, "name": "peak combination",
        "load": [service["load"], {"at": "rib top", "force_n": 175, "direction": "-Y"}],
        "acceptance": {"max_displacement_mm": 0.85},
    }
    with zipfile.ZipFile(package, "a") as zf:
        zf.writestr("state/revalidation_status.json", json.dumps({
            "requires_revalidation": changed, "geometry_modified": False,
            "reason": "setup_changed" if changed else "validated",
            "current_geometry_revision": 1, "last_validated_geometry_revision": 1,
        }))
        zf.writestr("simulation/runs/run_001/deck_provenance.json", json.dumps(
            {"run_id": "run_001", "geometry_revision": deck_revision}))
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps(
            {"materials": [{"name": "Al6061-T6", "yield_strength": 276.0}]}))
        zf.writestr("task/cae_load_cases.json", json.dumps(
            {"format_version": FORMAT_VERSION, "load_cases": [service, peak]}))
        zf.writestr("simulation/runs/run_002/solver_input.inp", "*HEADING\nprepared\n")

    out = generate_engineering_report(settings, project_id)
    html = out["html"]
    checks = html.split("Limits of this report")[0].lower()
    if not changed:
        assert "peak combination" in html and "0.85 mm" in html
        assert "The analysis setup changed" not in html
        assert out["analysis"]["claim_tier"] == "executed_solver_result"
        assert out["analysis"]["margin"] is None
        assert "yield 276 MPa / peak" not in html
        return
    assert "hold" in checks
    if deck_revision == 0:
        assert "stale" in checks and "geometry" in checks
        assert out["analysis"]["claim_tier"] == "stale_geometry"
        assert out["analysis"]["margin"] is None
        return

    assert "setup" in checks and "stale or mismatched geometry" not in checks
    assert out["analysis"]["margin"] is None
    assert "archiv" in html.lower() and "87.4" in html
    assert "<pull>" not in html and "service &lt;pull&gt;" in html
    service_text, peak_name, peak_text = html.partition("service &lt;pull&gt;")[2].partition("peak combination")
    assert peak_name
    assert "315 N" in service_text and "0.65 mm" in service_text
    for field in ("315 N", "end face", "-Z", "175 N", "rib top", "-Y", "0.85 mm"):
        assert field in peak_text
    assert "run_002" in html
    assert "prepared" in html.lower() or "input only" in html.lower().replace("-", " ")


def test_the_report_checks_each_fact_against_the_current_geometry(tmp_path: Path) -> None:
    """Independent review of #559: facts were shown without checking that they
    describe the current geometry, and a local temp path reached Provenance."""
    settings = _make_settings(tmp_path)
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    metrics = {
        "schema_version": "0.1",
        "metrics_source": {"tool": "frd_parser_v1",
                           "source_files": ["C:/Users/someone/AppData/Local/Temp/x/solver_input.frd"]},
        "load_cases": [{"load_case_id": "lc1",
                        "metrics": {"max_von_mises_stress": {"value": 87.4, "unit": "MPa"}}}],
    }
    members = {}
    with zipfile.ZipFile(pkg_path) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members["results/computed_metrics.json"] = json.dumps(metrics).encode()
    members["state/revalidation_status.json"] = json.dumps({"current_geometry_revision": 2}).encode()
    members["simulation/runs/run_001/deck_provenance.json"] = json.dumps(
        {"run_id": "run_001", "geometry_revision": 0}).encode()
    members["simulation/mesh/mesh_metadata.json"] = json.dumps(
        {"element_type": "C3D4", "element_count": 10, "geometry_revision": 1}).encode()
    members["analysis/mesh_convergence_report.json"] = json.dumps(
        {"overall_verdict": "converged", "verdicts": {}, "geometry_revision": 0}).encode()
    members["simulation/cae_imports/parsed_materials.json"] = json.dumps(
        {"materials": [{"name": "Al6061-T6", "yield_strength": 276.0}]}).encode()
    members["results/field_regions.json"] = json.dumps({"source_frd": "tmp5qds4fh3.frd", "clusters": [
        {"id": "c1", "magnitude": {"value": 87.4, "unit": "MPa"}, "location": {"x": 0, "y": 0, "z": 0},
         "node_count": 2, "feature_ref": None}]}).encode()
    with zipfile.ZipFile(pkg_path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    out = generate_engineering_report(settings, project_id)
    html = out["html"]

    assert "someone" not in html and "AppData" not in html
    assert "solver_input.frd (local path, not a package member)" in html
    assert "built for geometry revision 1" in html                 # stale mesh flagged
    assert "not recorded (mesh predates accuracy bands)" in html   # not "not judged"
    assert "studied geometry revision 0" in html                   # old study not applied
    assert "cannot tie to a run" in html                            # temp-name regions
    assert out["analysis"]["margin"] is None                       # solved before the edit
    assert "claim tier is <code>stale_geometry</code>" in html
    checks = html.split("Limits of this report")[0]
    assert "HOLD" in checks and "Stale" in checks and "87.4 MPa" not in checks


def test_report_generate_summary_is_exact_and_each_call_keeps_its_file(tmp_path: Path) -> None:
    """Review of #560: two calls in one second shared a file name; the summary's
    convergence verdict carried no scope; the yield ratio was rounded."""
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings)
    _write_report_package(pkg_path)
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps(
            {"materials": [{"name": "Al6061-T6", "yield_strength": 87.4 * 0.9996}]}))
        zf.writestr("analysis/mesh_convergence_report.json", json.dumps(
            {"overall_verdict": "converged", "verdicts": {}, "geometry_revision": 1}))
        # The design's revision stated explicitly (absent, it is 0 by the shared
        # "no edit recorded" convention).
        zf.writestr("state/revalidation_status.json",
                    json.dumps({"current_geometry_revision": 1}))

    first = _rt.invoke_tool("report.generate", {"project_id": project_id})
    second = _rt.invoke_tool("report.generate", {"project_id": project_id})

    assert first["report_path"] != second["report_path"]
    assert Path(first["report_path"]).is_file() and Path(second["report_path"]).is_file()
    summary = first["summary"]
    assert summary["yield_margin"] == pytest.approx(0.9996) and summary["yield_margin"] < 1
    assert summary["convergence_scope"] == {
        "study_revision": 1, "current_revision": 1, "status": "current"}


def _first_page(verdict: str = "hold", items: list | None = None, results: dict | None = None, **analysis) -> str:
    from app.report_summary import summary_html

    facts = {"claim_tier": "executed_solver_result", "margin": None, **analysis}
    credibility = {"result_evidence": {"key_results": results or {}}}
    return summary_html({"analysis": facts, "credibility": credibility},
                        {"verdict": verdict, "items": items or []}, "<figure></figure>")


@pytest.mark.parametrize("peak, answer, factor", [
    (76.53, "The part stays below yield", "3.07"),
    (235.05, "The part yields", "0.99"),  # never rounded up to 1.00
])
def test_the_first_page_compares_the_peak_with_yield(peak: float, answer: str, factor: str) -> None:
    page = _first_page(margin={"material": "S235", "yield_mpa": 235.0, "peak_von_mises_mpa": peak, "ratio": 235.0 / peak},
                       results={"max_displacement": {"value": 0.09031, "unit": "mm"}})
    assert answer in page and f"<td>{factor}</td>" in page and "0.0903 mm" in page
    assert "does not say pass or fail" in page and "does not cover fatigue" in page and "<figure>" in page


@pytest.mark.parametrize("factor, answer", [
    (2.933, "A perfectly straight part would buckle at 2.93 times this load."),
    (1204.0, "would buckle at 1 204 times this load."),
    (0.8, "The part buckles under this load"),
])
def test_the_first_page_says_what_a_buckling_factor_leaves_out(tmp_path: Path, factor: float, answer: str) -> None:
    from app.report_summary import other_results

    package = tmp_path / "column.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("results/computed_metrics.json", json.dumps({"load_cases": [{"metrics": {
            "lowest_buckling_factor": {"value": -5.0}, "lowest_positive_buckling_factor": {"value": factor}}}]}))
    page = _first_page(other_results=other_results(package))
    assert answer in page.replace("\u00a0", " ") and "A real part buckles earlier" in page
    assert "higher stress" not in page and "-5" not in page


@pytest.mark.parametrize("verdict, statuses, answer", [
    ("pass", ["pass", "pass"], "The part meets all 2 required limits."),
    ("fail", ["pass", "fail"], "The part does not meet the required limits."),
    ("hold", ["pass", "hold"], "1 of 2 required limits are met."),
])
def test_the_first_page_answers_with_the_recorded_limits(verdict: str, statuses: list[str], answer: str) -> None:
    page = _first_page(verdict, [{"verdict": status} for status in statuses])
    assert answer in page and "does not say pass or fail" not in page


@pytest.mark.parametrize("facts", [
    {"claim_tier": "unreliable_mesh"}, {"claim_tier": "stale_geometry"}, {"claim_tier": "geometry_link_mismatch"},
    {"hold": "setup"}, {"claim_tier": "missing_or_unknown"},
])
def test_the_first_page_withholds_numbers_it_cannot_stand_behind(facts: dict) -> None:
    page = _first_page(results={"max_von_mises_stress": {"value": 87.4, "unit": "MPa"}}, **facts)
    assert "87.4" not in page and "<figure>" not in page
    assert "Do not use" in page or "no completed strength calculation" in page


def test_the_first_page_states_the_setup_in_plain_words(tmp_path: Path) -> None:
    """A force shared by two faces is one force; a torque stored once per face is one torque."""
    from app.report_summary import setup_in_words

    force = {"type": "force", "value_n": 100.0, "direction": [0, 0, -1]}
    torque = {"type": "torque", "torque_n_m": 5.0, "direction": [0, 0, 1], "load_group": "g"}
    with zipfile.ZipFile(tmp_path / "p.aieng", "w") as zf:
        zf.writestr("simulation/cae_imports/parsed_loads.json", json.dumps({"loads": [force, force, torque, torque]}))
        zf.writestr("simulation/cae_imports/parsed_boundary_conditions.json",
                    json.dumps({"boundary_conditions": [{"type": "fixed", "dof_start": 1, "dof_end": 3}] * 4}))
    words = setup_in_words(tmp_path / "p.aieng")
    assert words["loads"] == ["200 N towards \u2212Z on 2 faces", "Torque 5 N\u00b7m about +Z (right-hand rule), on 2 faces"]
    assert words["supports"] == ["Fixed on 4 faces"] and words["materials"] == []


def test_a_calculation_needs_no_geometry(tmp_path: Path) -> None:
    from app import runtime as rt

    create_app(_make_settings(tmp_path))
    pid = rt.invoke_tool("aieng.create_project", {"name": "cover bolts"})["id"]
    made = rt.invoke_tool("report.generate", {"project_id": pid, "calculation": "# Bolts of the cover\n\n**T = 128 Nm**"})
    assert made["status"] == "completed", made
    page = Path(made["report_path"]).read_text("utf-8")
    assert "<h1>Bolts of the cover</h1>" in page and "<strong>T = 128 Nm</strong>" in page
    assert "No program checked them" in page and "<img" not in page
    assert rt.invoke_tool("report.generate", {"project_id": pid})["code"] == "missing_package"


def test_a_table_goes_to_excel_with_its_numbers(tmp_path: Path) -> None:
    import zipfile

    from app import runtime as rt

    create_app(_make_settings(tmp_path))
    pid = rt.invoke_tool("aieng.create_project", {"name": "quotation"})["id"]
    wanted = tmp_path / "offer.xlsx"
    text = ("# Quotation\n\nValid for 30 days\n\n| Item | Part no. | Qty | Price |\n|---|---|---:|---:|\n| Base & rib | 007 | 4 | 12.50 |\n"
            "| **Total** | | | 50,00 |\n\n| Bend | Angle |\n|---|---|\n| 1 | -90.5 |")
    made = rt.invoke_tool("report.generate", {"project_id": pid, "calculation": text, "output_path": str(wanted)})
    assert made["status"] == "completed" and made["user_files"] == [str(wanted)], made
    sheet = zipfile.ZipFile(wanted).read("xl/worksheets/sheet1.xml").decode()
    cells = dict(re.findall(r'<c r="(\w+)"[^>]*>(?:<is><t[^>]*>|<v>)([^<]*)<', sheet))
    assert cells["A1"] == "Quotation" and cells["A3"] == "Valid for 30 days" and cells["A6"] == "Base &amp; rib"
    assert '<c r="C6" s="1"><v>4</v>' in sheet and '<c r="D6" s="4"><v>12.5</v>' in sheet and '<c r="D7" s="4"><v>50.0</v>' in sheet
    assert cells["B6"] == "007" and '<c r="B6" s="1" t="inlineStr">' in sheet and cells["A7"] == "Total" and '<v>-90.5</v>' in sheet
    refused = rt.invoke_tool("report.generate", {"project_id": pid, "output_path": str(wanted)})
    assert refused["status"] == "error" and "calculation" in refused["message"]


def test_the_report_shows_each_overlap_with_its_parts(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app import runtime as rt

    create_app(_make_settings(tmp_path))
    pid = rt.invoke_tool("aieng.create_project", {"name": "overlap"})["id"]
    code = """from build123d import *
plate = Box(40, 40, 10); plate.label = "plate"
pin = Pos(0, 0, 9) * Cylinder(5, 10); pin.label = "pin"
far = Pos(40, 0, 0) * Box(10, 10, 10); far.label = "far"
result = Compound(children=[plate, pin, far])"""
    assert rt.invoke_tool("cad.execute_build123d", {"project_id": pid, "code": code, "thumbnail": False}).get("status") != "error"
    targets = [{"kind": "no_interference", "part_a": "plate", "part_b": other} for other in ("pin", "far")]
    checked = rt.invoke_tool("cad.validate_targets", {"project_id": pid, "targets": targets})
    made = rt.invoke_tool("report.generate", {"project_id": pid, "cad_review": {
        "targets": targets, "expected_acceptance_id": checked["acceptance_id"]}})
    page = Path(made["report_path"]).read_text("utf-8")
    assert "1 of 2 checked pairs of parts overlap." in page
    # A pin of 10 mm stands 1 mm deep in the plate: 25 pi mm3.
    assert "1. plate and pin</strong>, 78.5 mm³<br>X -5 to 5, Y -5 to 5, Z 4 to 5 mm" in page
    assert page.count('alt="Overlap ') == 1 and "plate and far" in page


def test_a_list_item_keeps_its_second_line() -> None:
    """A sprocket calculation showed its results above the formulas they belong to."""
    from app.engineering_report import _render_markdown_subset

    shown = _render_markdown_subset("Given\n- X = 2a/p + 42\n  = 106.4 links\n- a = 2*3*4, *about* 24 mm\nDone", "<br>")
    assert shown.split("\n") == ["<p>Given</p>", "<ul><li>X = 2a/p + 42<br>= 106.4 links</li><li>a = 2*3*4, <em>about</em> 24 mm</li></ul>",
                                 "<p>Done</p>"]


OFFER = """# Quotation

| Rate | Value | Unit |
|---|---|---|
| Machine rate | 75 | EUR/h |
| Pieces | 50 | |
| **Overhead** | 10 | % |

| Operation | Time | Set-up | Cost |
|---|---|---|---|
| 10 Milling | 9.2 | 90 | =([@Time]+[@Set-up]/[Pieces])/60*[Machine rate] |
| 20 Drilling | 2.8 | 60 | =([@Time] + [@Set-up] / [Pieces]) / 60 * [Machine rate] |
| Each piece | =SUM([Time]) | | =SUM([Cost])*(1+[Overhead]%) |
| Whole order | | | =ROUNDUP([Each piece][Cost]*[Pieces]; 0) |
| Dear? | | | =IF([Whole order]>800,"yes","no") |
| Bolt | = 1962/27.5 [MPa] | = 200 x 9.81 | -12.5 |
"""


def test_a_price_in_excel_follows_its_rates(tmp_path: Path) -> None:
    """A quotation whose rates the customer changes came with fixed numbers."""
    import zipfile

    from app import runtime as rt

    create_app(_make_settings(tmp_path))
    pid = rt.invoke_tool("aieng.create_project", {"name": "quotation"})["id"]

    def sheet(text: str, name: str = "offer.xlsx"):
        return rt.invoke_tool("report.generate", {"project_id": pid, "calculation": text, "output_path": str(tmp_path / name)})

    made = sheet(OFFER)
    # (9.2 + 90/50)/60*75 = 13.75 and (2.8 + 60/50)/60*75 = 5.00; with 10 % 20.625 each, 1031.25 for 50.
    assert made["calculated"] == {"10 Milling / Cost": 13.75, "20 Drilling / Cost": 5.0, "Each piece / Time": 12.0,
                                  "Each piece / Cost": 20.625, "Whole order / Cost": 1032.0, "Dear? / Cost": "yes"}, made
    cells = zipfile.ZipFile(tmp_path / "offer.xlsx").read("xl/worksheets/sheet1.xml").decode()
    assert "<f>(B9+C9/B5)/60*B4</f><v>13.75</v>" in cells and "<f>SUM(B9:B10)</f>" in cells
    assert "<f>SUM(D9:D10)*(1+B6%)</f>" in cells and "<f>ROUNDUP(D11*B5,0)</f>" in cells
    assert "= 1962/27.5 [MPa]" in cells and "= 200 x 9.81" in cells

    for wrong, said in (("=[Machine rat]*2", "no row or column"), ("=[Each piece][Cots]", "no such column"), ("=[Machine rate][Unit]*2", "holds the text"),
                        ("=[Dear now]+1", "no row or column"), ("=1/0", "division by zero"), ("=D14", "refers to itself")):
        refused = sheet(OFFER.replace("| -12.5 |", f"| {wrong} |"))
        assert refused["status"] == "error" and said in refused["message"], (wrong, refused)
    assert "in an .xlsx only" in sheet(OFFER, "offer.pdf")["message"]
    assert "fixed" in sheet("| A | B |\n|---|---|\n| x | 2 |")["calculated"]
    assert sheet("| A | B |\n|---|---|\n| x | =2*FOO([x]) |")["stayed_text"] == ["=2*FOO([x])"]
