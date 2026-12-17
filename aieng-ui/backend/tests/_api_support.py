"""Helpers shared by the test_api_*.py files."""

import json
import zipfile
from pathlib import Path
from typing import Any

from app.main import AUDIT_EVENTS_PATH, Settings, _write_revalidation_status


# Resolve workspace root relative to this test file
# _api_support.py -> backend/tests -> backend -> aieng-ui -> workspace_aieng
_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _make_runtime_settings(tmp_path: Path) -> Settings:
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )


def _make_patch_settings(tmp_path: Path):
    from app.main import Settings
    workspace = tmp_path / "workspace"
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )


def _make_setup_package(pkg_path: Path, extra: dict | None = None) -> None:
    """Create a minimal .aieng package suitable for setup-patch tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    solver_settings = {"solver": "CalculiX", "n_cpus": 4, "time_limit_s": 3600}
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "patch-test", "resources": {}}))
        zf.writestr("simulation/solver_settings.json", json.dumps(solver_settings))
        zf.writestr(
            "simulation/cae_imports/parsed_loads.json",
            json.dumps({"loads": [{"id": "load_001", "kind": "force", "magnitude": 1000.0}]}),
        )
        if extra:
            for name, content in extra.items():
                zf.writestr(name, json.dumps(content) if isinstance(content, dict) else content)


def _frd_value(v: float) -> str:
    return f"{v:12.5E}"


def _frd_node_line(node_id: int, values: list) -> str:
    return "    -1" + f"{node_id:12d}" + "".join(_frd_value(v) for v in values)


def _make_test_frd(
    disp_nodes: dict | None,
    stress_nodes: dict | None,
) -> str:
    lines = ["    1C                                                                         1"]
    if disp_nodes is not None:
        lines += [
            "    -4  DISP        4    1",
            "    -5  D1          1    2    1    0",
            "    -5  D2          1    2    2    0",
            "    -5  D3          1    2    3    0",
            "    -5  ALL         1    2    0    1",
        ]
        for nid, vals in disp_nodes.items():
            lines.append(_frd_node_line(nid, vals))
        lines.append("    -3")
    if stress_nodes is not None:
        lines += [
            "    -4  S           6    1",
            "    -5  SXX         1    4    1    1",
            "    -5  SYY         1    4    2    1",
            "    -5  SZZ         1    4    3    1",
            "    -5  SXY         1    4    4    1",
            "    -5  SXZ         1    4    5    1",
            "    -5  SYZ         1    4    6    1",
        ]
        for nid, vals in stress_nodes.items():
            lines.append(_frd_node_line(nid, vals))
        lines.append("    -3")
    lines.append(" 9999")
    return "\n".join(lines) + "\n"


def _make_test_frd_with_coords(
    coords: dict[int, tuple[float, float, float]],
    disp_nodes: dict | None = None,
    stress_nodes: dict | None = None,
) -> str:
    """Build an FRD with mesh coordinates followed by field data."""
    lines = ["    1C                                                                         1"]
    for nid, (x, y, z) in coords.items():
        lines.append(_frd_node_line(nid, [x, y, z]))
    if disp_nodes is not None:
        lines += [
            "    -4  DISP        4    1",
            "    -5  D1          1    2    1    0",
            "    -5  D2          1    2    2    0",
            "    -5  D3          1    2    3    0",
            "    -5  ALL         1    2    0    1",
        ]
        for nid, vals in disp_nodes.items():
            lines.append(_frd_node_line(nid, vals))
        lines.append("    -3")
    if stress_nodes is not None:
        lines += [
            "    -4  S           6    1",
            "    -5  SXX         1    4    1    1",
            "    -5  SYY         1    4    2    1",
            "    -5  SZZ         1    4    3    1",
            "    -5  SXY         1    4    4    1",
            "    -5  SXZ         1    4    5    1",
            "    -5  SYZ         1    4    6    1",
        ]
        for nid, vals in stress_nodes.items():
            lines.append(_frd_node_line(nid, vals))
        lines.append("    -3")
    lines.append(" 9999")
    return "\n".join(lines) + "\n"


def _make_test_multistep_frd_with_coords(
    coords: dict[int, tuple[float, float, float]],
    steps: list[dict[str, dict[int, list[float]]]],
) -> str:
    """Build an FRD with mesh coordinates followed by multiple field steps."""
    lines = ["    1C                                                                         1"]
    for nid, (x, y, z) in coords.items():
        lines.append(_frd_node_line(nid, [x, y, z]))
    for step in steps:
        disp_nodes = step.get("disp")
        stress_nodes = step.get("stress")
        if disp_nodes is not None:
            lines += [
                "    -4  DISP        4    1",
                "    -5  D1          1    2    1    0",
                "    -5  D2          1    2    2    0",
                "    -5  D3          1    2    3    0",
                "    -5  ALL         1    2    0    1",
            ]
            for nid, vals in disp_nodes.items():
                lines.append(_frd_node_line(nid, vals))
            lines.append("    -3")
        if stress_nodes is not None:
            lines += [
                "    -4  S           6    1",
                "    -5  SXX         1    4    1    1",
                "    -5  SYY         1    4    2    1",
                "    -5  SZZ         1    4    3    1",
                "    -5  SXY         1    4    4    1",
                "    -5  SXZ         1    4    5    1",
                "    -5  SYZ         1    4    6    1",
            ]
            for nid, vals in stress_nodes.items():
                lines.append(_frd_node_line(nid, vals))
            lines.append("    -3")
    lines.append(" 9999")
    return "\n".join(lines) + "\n"


def _make_preflight_package(pkg_path: Path, *, mesh: bool = True, solver_settings: bool = True,
                             load_case: bool = True, input_deck: bool = False,
                             load_case_id: str = "load_case_001", run_id: str = "run_001") -> None:
    """Create a .aieng package for preflight tests with selectable artifact presence."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "preflight-test", "resources": {}}))
        if mesh:
            zf.writestr("simulation/mesh/mesh.inp", "*NODE\n1,0,0,0\n*ELEMENT, TYPE=C3D4, ELSET=EALL\n")
            zf.writestr("simulation/mesh/mesh_metadata.json", json.dumps({"elements": 4000, "nodes": 800}))
        if solver_settings:
            zf.writestr("simulation/solver_settings.json", json.dumps({"solver": "CalculiX", "n_cpus": 4}))
        if load_case:
            zf.writestr(
                f"simulation/load_cases/{load_case_id}.json",
                json.dumps({"id": load_case_id, "loads": []}),
            )
        if input_deck:
            zf.writestr(
                f"simulation/runs/{run_id}/solver_input.inp",
                "** CalculiX input deck placeholder\n",
            )


def _execute_run_solver(client, project_id, tool_input):
    """Start a solver run via the runtime endpoint and auto-approve if gated."""
    resp = client.post("/api/runtime/runs", json={
        "message": "execute solver run",
        "project_id": project_id,
        "tool_input": tool_input,
    })
    assert resp.status_code == 200
    data = resp.json()
    if data["status"] == "awaiting_approval":
        run_id = data["run_id"]
        approve_resp = client.post(f"/api/runtime/runs/{run_id}/approve")
        assert approve_resp.status_code == 200
        data = approve_resp.json()
    return data


def _make_computed_metrics_pkg(pkg_path: Path, disp_val: float, stress_val: float) -> None:
    """Write a minimal .aieng package containing results/computed_metrics.json."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    cm = {
        "schema_version": "0.1",
        "metrics_source": {"tool": "frd_parser_v1", "software": "CalculiX", "source_files": []},
        "load_cases": [
            {
                "id": "load_case_001",
                "metrics": {
                    "max_displacement": {"value": disp_val, "unit": "mm"},
                    "max_von_mises_stress": {"value": stress_val, "unit": "MPa"},
                },
            }
        ],
        "warnings": [],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "field-summary-test", "resources": {}}))
        zf.writestr("results/computed_metrics.json", json.dumps(cm))


def _make_manifest_pkg(pkg_path: Path) -> None:
    """Create a minimal .aieng package with a variety of classified artifact types."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "manifest-test", "resources": {}}))
        zf.writestr("results/result_summary.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("results/evidence_index.json", json.dumps({"evidence_type": "cae_artifacts", "entries": []}))
        zf.writestr("results/fields/displacement.summary.json", json.dumps({"field_name": "displacement"}))
        zf.writestr("results/fields/stress.summary.json", json.dumps({"field_name": "stress"}))
        zf.writestr("results/computed_metrics.json", json.dumps({"schema_version": "0.1", "load_cases": []}))
        zf.writestr("simulation/runs/run_001/solver_run.json", json.dumps({"run_id": "run_001"}))
        zf.writestr("simulation/runs/run_001/outputs/result.frd", b"FRD")


def _make_consistency_pkg(
    pkg_path: Path,
    *,
    with_evidence_index: bool = True,
    evidence_path_exists: bool = True,
    with_audit_events: bool = False,
    audit_ref_exists: bool = True,
    with_field_summaries: bool = False,
    field_source_exists: bool = True,
    with_revalidation: dict[str, Any] | None = None,
    with_claim_map: bool = False,
) -> None:
    """Create a .aieng package for consistency-check tests."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    cm_path = "results/computed_metrics.json"
    members: dict[str, str] = {
        "manifest.json": json.dumps({"model_id": "consistency-test"}),
        cm_path: json.dumps({"schema_version": "0.1", "load_cases": []}),
    }

    if with_evidence_index:
        indexed_path = cm_path if evidence_path_exists else "nonexistent/artifact.json"
        members["results/evidence_index.json"] = json.dumps({
            "evidence_type": "cae_artifacts",
            "entries": [
                {
                    "id": "test_entry",
                    "path": indexed_path,
                    "kind": "result",
                    "role": "test_evidence",
                    "exists": True,
                    "supports": ["audit"],
                }
            ],
        })

    if with_audit_events:
        ref_path = cm_path if audit_ref_exists else "nonexistent/from_audit.json"
        members[AUDIT_EVENTS_PATH] = (
            json.dumps({
                "schema_version": "0.1",
                "event_id": "evt_consistency_001",
                "timestamp": "2026-01-01T00:00:00+00:00",
                "tool": "cae.run_solver",
                "event_type": "solver_run_completed",
                "status": "completed",
                "artifacts_written": [ref_path],
                "evidence_created": [],
                "state_changes": {},
                "geometry_revision": None,
                "revalidation_status": None,
                "claim_advancement": "none",
            }, separators=(",", ":")) + "\n"
        )

    if with_field_summaries:
        src_path = cm_path if field_source_exists else "nonexistent/metrics.json"
        for field in ("displacement", "stress"):
            members[f"results/fields/{field}.summary.json"] = json.dumps({
                "schema_version": "0.1",
                "field_name": field,
                "unit": "mm" if field == "displacement" else "MPa",
                "source": {
                    "source_type": "computed_metrics",
                    "computed_metrics_path": src_path,
                },
                "stats": {"max_value": 0.42},
                "evidence_role": f"{field}_extrema",
                "claim_advancement": "none",
            })

    if with_claim_map:
        members["ai/claim_map.json"] = json.dumps({"claims": []})

    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)

    if with_revalidation is not None:
        _write_revalidation_status(
            pkg_path,
            requires_revalidation=with_revalidation.get("requires_revalidation", False),
            reason=with_revalidation.get("reason", "test"),
            triggering_tool=with_revalidation.get("triggering_tool", "cad.edit_parameter"),
            affected_artifacts=with_revalidation.get("affected_artifacts", []),
            current_geometry_revision=with_revalidation.get("current_geometry_revision"),
            last_validated_geometry_revision=with_revalidation.get(
                "last_validated_geometry_revision"
            ),
        )
