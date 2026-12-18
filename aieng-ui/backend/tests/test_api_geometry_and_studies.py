"""Projects, object registry, Shape IR patch, topology optimization, assembly and design-study endpoints."""

import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import (
    Settings,
    create_app,
    default_project,
    get_project,
    project_dir,
    save_project,
)

from _api_support import _make_patch_settings, _make_runtime_settings


# ---------------------------------------------------------------------------
# Decision Review Workbench v0.4 — export-review endpoint
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Decision Review Workbench v0.4 — demo seed endpoint
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Demo Release Candidate v0.5 — idempotent seed, reset, link-out export,
# capped embedded reports, and end-to-end smoke test
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Demo Release Candidate v0.5 — full demo smoke chain
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Demo Health Check v0.6 — smoke-check endpoint
# ---------------------------------------------------------------------------


def test_local_agent_capabilities_endpoint(tmp_path: Path) -> None:
    settings = _make_runtime_settings(tmp_path)
    client = TestClient(create_app(settings))

    resp = client.get("/api/local-agents/capabilities")

    assert resp.status_code == 200
    data = resp.json()
    assert "adapters" in data
    assert {item["adapter_id"] for item in data["adapters"]} >= {"claude-code", "codex-cli"}


def test_delete_project_removes_dir_and_chat(tmp_path: Path) -> None:
    """DELETE /api/projects/{id} removes the project dir and purges its chat data."""
    from app.main import create_app, default_project, project_dir, save_project

    settings = Settings(
        platform_root=tmp_path / "platform",
        workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data",
        aieng_root=tmp_path / "workspace" / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    project = save_project(settings, default_project("to-delete"))
    pid = project["id"]
    client = TestClient(create_app(settings))

    assert client.get(f"/api/projects/{pid}").status_code == 200
    # agent runs write chat rows; confirm deleting the project purges them
    from app import db
    db_path = settings.data_root / "aieng.db"
    db.create_chat_session(db_path, project_id=pid, title="s")
    assert db.get_chat_sessions(db_path, pid)

    resp = client.delete(f"/api/projects/{pid}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] is True and body["project_id"] == pid

    assert not project_dir(settings, pid).exists()
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert db.get_chat_sessions(db_path, pid) == []
    # deleting an unknown project 404s
    assert client.delete("/api/projects/nonexistent123456").status_code == 404


def _make_shape_ir_package(settings, pid: str, members: dict) -> None:
    """Write a Shape IR .aieng into the project dir + populate verification +
    object registry, and point the project at it."""
    import json as _json, zipfile as _zip
    from app.main import project_dir, get_project, save_project
    from aieng.converters.shape_ir_verification import write_shape_ir_verification
    from aieng.converters.shape_ir_object_registry import write_shape_ir_object_registry

    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    with _zip.ZipFile(pkg, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content if isinstance(content, (bytes, str)) else _json.dumps(content))
    write_shape_ir_verification(pkg)
    write_shape_ir_object_registry(pkg)
    proj = get_project(settings, pid)
    proj["aieng_file"] = f"{pid}.aieng"
    save_project(settings, proj)


def _ir_manifest(representation: str, *, backend="build123d", geometry_kind="brep", executed=True) -> dict:
    m = {"source": {"source_document_metadata": {
            "representation": representation, "requested_representation": representation,
            "compile_runtime": backend, "representation_fallback": False}},
         "achieved_capability_levels": [{"level": n} for n in (0, 1, 2, 3)]}
    if executed:
        m["geometry_execution"] = {"executed": True, "backend": backend, "geometry_kind": geometry_kind}
    return m


def test_object_registry_endpoint_brep(tmp_path: Path) -> None:
    from app.main import create_app, default_project, save_project
    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("brep-reg"))["id"]
    _make_shape_ir_package(settings, pid, {
        "geometry/shape_ir.json": {"parts": [
            {"id": "plate", "type": "box", "parameters": {"LENGTH": 10}},
            {"id": "post", "type": "cylinder"},
        ]},
        "geometry/source.py": "# Shape IR node: plate\n# Shape IR node: post\n",
        "geometry/generated.step": "ISO-10303-21;\n",
        "geometry/preview.glb": b"glTF",
        "geometry/topology_map.json": {"metadata": {"extractor": "build123d"}, "entities": [
            {"id": "body_001", "type": "solid", "name": "plate", "face_ids": ["face_001", "face_002"]},
            {"id": "body_002", "type": "solid", "name": "post", "face_ids": ["face_003"]},
            {"id": "face_001", "type": "face", "body_id": "body_001", "surface_type": "plane"},
            {"id": "face_002", "type": "face", "body_id": "body_001", "surface_type": "plane"},
            {"id": "face_003", "type": "face", "body_id": "body_002", "surface_type": "cylinder"},
        ]},
        "provenance/conversion_manifest.json": _ir_manifest("brep_build123d"),
    })
    client = TestClient(create_app(settings))
    resp = client.get(f"/api/projects/{pid}/object-registry")
    assert resp.status_code == 200
    data = resp.json()
    objs = {o["node_id"]: o for o in data["object_registry"]["objects"]}
    assert set(objs) == {"plate", "post"}
    assert objs["plate"]["linkage"] == "name_match"
    assert set(objs["plate"]["viewer_selectable_ids"]) == {"face_001", "face_002"}
    assert objs["plate"]["editable_parameters"] == {"LENGTH": 10}
    assert objs["plate"]["cad_editable"] is True
    assert data["verification"]["representation_kind"] == "brep"


def test_object_registry_endpoint_mesh_object_level(tmp_path: Path) -> None:
    from app.main import create_app, default_project, save_project
    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("mesh-reg"))["id"]
    _make_shape_ir_package(settings, pid, {
        "geometry/shape_ir.json": {"representation": "implicit_sdf", "parts": [
            {"id": "a", "type": "sphere"}, {"id": "b", "type": "sphere"}]},
        "geometry/sdf_source.py": "# Shape IR node: a\n# Shape IR node: b\n",
        "geometry/preview.glb": b"glTF",
        "geometry/topology_map.json": {"metadata": {
            "extractor": "SDFRunner", "extraction_mode": "marching_cubes_mesh", "real_step_parsing": False},
            "entities": [
                {"id": "body_001", "type": "solid", "name": "sdf_body", "face_ids": ["face_001"]},
                {"id": "face_001", "type": "face", "body_id": "body_001", "surface_type": "freeform"}]},
        "provenance/conversion_manifest.json": _ir_manifest("implicit_sdf", backend="sdf", geometry_kind="mesh"),
    })
    client = TestClient(create_app(settings))
    resp = client.get(f"/api/projects/{pid}/object-registry")
    assert resp.status_code == 200
    data = resp.json()
    objs = {o["node_id"]: o for o in data["object_registry"]["objects"]}
    # object-level (fused) selection: every node resolves to the single mesh body/region
    for nid in ("a", "b"):
        assert objs[nid]["linkage"] == "fused_mesh"
        assert objs[nid]["viewer_selectable_ids"] == ["face_001"]
        assert objs[nid]["representation_kind"] == "implicit_field"
        assert objs[nid]["cad_editable"] is False


def test_object_registry_endpoint_404_without_registry(tmp_path: Path) -> None:
    from app.main import create_app, default_project, save_project
    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("empty"))["id"]
    client = TestClient(create_app(settings))
    assert client.get(f"/api/projects/{pid}/object-registry").status_code == 404


def test_shape_ir_patch_endpoint_dry_run_and_reject(tmp_path: Path) -> None:
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project

    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("patch"))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    shape_ir = {"parts": [{"id": "plate", "type": "box", "parameters": {"RADIUS": 4}}]}
    with _zip.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/shape_ir.json", _json.dumps(shape_ir))
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)
    client = TestClient(create_app(settings))

    # dry-run: report ok, shape_ir.json unchanged, no patch report written
    resp = client.post(f"/api/projects/{pid}/shape-ir-patch", json={
        "dry_run": True,
        "patch": {"operations": [{"op": "set_parameter", "target": "plate", "parameter": "RADIUS", "value": 12}]},
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok" and data["dry_run"] is True
    assert data["patch_report"]["applied_count"] == 1 and data["recompile"] is None
    with _zip.ZipFile(pkg) as zf:
        assert _json.loads(zf.read("geometry/shape_ir.json"))["parts"][0]["parameters"]["RADIUS"] == 4
        assert "diagnostics/shape_ir_patch_report.json" not in zf.namelist()

    # invalid patch (missing target) -> rejected, atomic (no change)
    bad = client.post(f"/api/projects/{pid}/shape-ir-patch", json={
        "patch": {"operations": [{"op": "set_parameter", "target": "ghost", "parameter": "X", "value": 1}]},
    })
    assert bad.status_code == 200 and bad.json()["status"] == "rejected"
    with _zip.ZipFile(pkg) as zf:
        assert _json.loads(zf.read("geometry/shape_ir.json"))["parts"][0]["parameters"]["RADIUS"] == 4


def test_cae_result_map_endpoint(tmp_path: Path) -> None:
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project

    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("cae-map"))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    members = {
        "geometry/topology_map.json": {"entities": [
            {"id": "body_001", "type": "solid", "name": "plate", "bounding_box": [-20, -15, 0, 20, 15, 6], "face_ids": ["face_001"]},
            {"id": "body_002", "type": "solid", "name": "post", "bounding_box": [10, -3, 6, 16, 3, 26], "face_ids": ["face_010"]},
        ]},
        "registry/object_registry.json": {"objects": [
            {"node_id": "plate", "topology_entities": ["body_001", "face_001"], "linkage": "name_match"},
            {"node_id": "post", "topology_entities": ["body_002", "face_010"], "linkage": "name_match"},
        ]},
        "results/computed_metrics.json": {"load_cases": [{"id": "lc1", "metrics": {
            "max_von_mises_stress": {"value": 245.0, "unit": "MPa"}}}]},
        "results/field_regions.json": {"field": "S", "clusters": [
            {"id": "cluster_001", "location": {"x": 13, "y": 0, "z": 18}, "magnitude": {"value": 245.0, "unit": "MPa"}, "node_count": 40}]},
    }
    with _zip.ZipFile(pkg, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, _json.dumps(content))
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)

    client = TestClient(create_app(settings))
    resp = client.get(f"/api/projects/{pid}/cae-result-map")
    assert resp.status_code == 200
    data = resp.json()
    hot = next(m for m in data["mapped_results"] if m["result_type"] == "stress")
    assert hot["source_ir_node"] == "post" and hot["confidence"] == "high"
    assert data["summary"]["resolved_to_node"] == 1
    with _zip.ZipFile(pkg) as zf:
        assert "analysis/cae_result_map.json" in zf.namelist()

    # a project with no CAE results -> 404
    pid2 = save_project(settings, default_project("no-cae"))["id"]
    pkg2 = project_dir(settings, pid2) / f"{pid2}.aieng"
    with _zip.ZipFile(pkg2, "w") as zf:
        zf.writestr("geometry/topology_map.json", _json.dumps({"entities": []}))
    proj2 = get_project(settings, pid2); proj2["aieng_file"] = f"{pid2}.aieng"; save_project(settings, proj2)
    assert client.get(f"/api/projects/{pid2}/cae-result-map").status_code == 404


def test_topology_optimization_endpoint(tmp_path: Path) -> None:
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project

    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("topopt"))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    with _zip.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/shape_ir.json", _json.dumps({"parts": [{"id": "bracket", "type": "box"}]}))
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)
    client = TestClient(create_app(settings))

    resp = client.post(f"/api/projects/{pid}/topology-optimization", json={
        "problem": {"grid": {"nelx": 16, "nely": 8}, "volfrac": 0.5, "max_iters": 8,
                    "bcs": {"preset": "cantilever"}, "design_space_node": "bracket"}})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    topo = data["topology_optimization"]
    assert topo["optimizer"]["name"] == "simp_2d"
    assert topo["result"]["compliance_history"][-1] < topo["result"]["compliance_history"][0]
    assert topo["provenance"]["design_space_node"] == "bracket"
    with _zip.ZipFile(pkg) as zf:
        assert "analysis/topology_optimization.json" in zf.namelist()

    # writeback (voxels): author the optimization result back into Shape IR + recompile
    wb = client.post(f"/api/projects/{pid}/topology-optimization/writeback",
                     json={"representation": "manifold_mesh", "method": "voxels",
                           "cell_size": [2.0, 2.0], "thickness": 4.0})
    assert wb.status_code == 200
    wbd = wb.json()
    # shape_ir.json is rewritten before recompile, so it carries the density_voxels node
    with _zip.ZipFile(pkg) as zf:
        sir = _json.loads(zf.read("geometry/shape_ir.json"))
    assert sir["representation"] == "manifold_mesh"
    (node,) = sir["parts"]
    assert node["type"] == "density_voxels"
    assert sir["provenance"]["design_space_node"] == "bracket"
    if wbd["status"] == "ok":
        assert wbd["recompile"] is not None

    # writeback (contour, the default): smooth boundary -> an extruded_region node
    wb2 = client.post(f"/api/projects/{pid}/topology-optimization/writeback", json={})
    assert wb2.status_code == 200
    with _zip.ZipFile(pkg) as zf:
        sir2 = _json.loads(zf.read("geometry/shape_ir.json"))
    (node2,) = sir2["parts"]
    if node2["type"] == "extruded_region":
        assert node2["polygons"]
    else:
        # Contour extraction uses optional scikit-image. Without it, writeback
        # must preserve the result honestly as voxels instead of claiming a
        # contour was generated.
        assert node2["type"] == "density_voxels"
        assert "contour_fallback" in node2["source_optimization"]


def test_topology_optimization_derive_from_cae_endpoint(tmp_path: Path) -> None:
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project

    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("topopt_derive"))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    topo = {"entities": [
        {"id": "body_plate", "type": "solid", "source_ir_node": "plate",
         "bounding_box": [0, 0, 0, 120, 80, 10]},
        {"id": "face_left", "type": "face", "bounding_box": [0, 0, 0, 0, 80, 10]},
        {"id": "face_right", "type": "face", "bounding_box": [120, 0, 0, 120, 80, 10]},
    ]}
    cae_map = {"mappings": [
        {"maps_to": {"feature_id": "feat_fix"}, "face_ids": ["face_left"]},
        {"maps_to": {"feature_id": "feat_load"}, "face_ids": ["face_right"]},
    ]}
    setup = ("boundary_conditions:\n  - {id: bc1, target_feature: feat_fix, type: fixed}\n"
             "loads:\n  - {id: ld1, target_feature: feat_load, type: force, value_n: 500.0, "
             "direction: [0.0, -1.0, 0.0]}\n")
    with _zip.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", _json.dumps(topo))
        zf.writestr("simulation/cae_mapping.json", _json.dumps(cae_map))
        zf.writestr("simulation/setup.yaml", setup)
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)
    client = TestClient(create_app(settings))

    # read-only derive
    d = client.post(f"/api/projects/{pid}/topology-optimization/derive", json={"resolution": 32})
    assert d.status_code == 200 and d.json()["status"] == "ok"
    prob = d.json()["problem"]
    assert prob["derivation"]["derived"] is True
    assert prob["derivation"]["plane"]["u_axis"] == "x"
    assert prob["bcs"]["loads"][0]["fy"] == -500.0

    # auto_derive run path: no problem in body -> derived + solved + bcs_source explicit
    r = client.post(f"/api/projects/{pid}/topology-optimization", json={"auto_derive": True})
    assert r.status_code == 200 and r.json()["status"] == "ok"
    topo_res = r.json()["topology_optimization"]
    assert topo_res["problem"]["bcs_source"] == "explicit"
    assert topo_res["result"]["compliance_history"][-1] < topo_res["result"]["compliance_history"][0]


def test_topology_optimization_3d_endpoint(tmp_path: Path) -> None:
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project

    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("topopt3d"))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    topo = {"entities": [
        {"id": "body_blk", "type": "solid", "source_ir_node": "blk",
         "bounding_box": [0, 0, 0, 60, 40, 30]},
        {"id": "face_left", "type": "face", "bounding_box": [0, 0, 0, 0, 40, 30]},
        {"id": "face_right", "type": "face", "bounding_box": [60, 0, 0, 60, 40, 30]},
    ]}
    cae_map = {"mappings": [
        {"maps_to": {"feature_id": "feat_fix"}, "face_ids": ["face_left"]},
        {"maps_to": {"feature_id": "feat_load"}, "face_ids": ["face_right"]},
    ]}
    setup = ("boundary_conditions:\n  - {id: bc1, target_feature: feat_fix, type: fixed}\n"
             "loads:\n  - {id: ld1, target_feature: feat_load, type: force, value_n: 800.0, "
             "direction: [0.0, 0.0, -1.0]}\n")
    with _zip.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", _json.dumps(topo))
        zf.writestr("simulation/cae_mapping.json", _json.dumps(cae_map))
        zf.writestr("simulation/setup.yaml", setup)
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)
    client = TestClient(create_app(settings))

    # 3D derive: full 3D, support on x=0 layer, load with full -Z vector
    d = client.post(f"/api/projects/{pid}/topology-optimization/derive",
                    json={"dimension": "3d", "resolution_3d": 10})
    assert d.status_code == 200 and d.json()["status"] == "ok"
    prob = d.json()["problem"]
    assert prob["dimension"] == "3d" and prob["frame"]["w_axis"] == "z"
    assert prob["bcs"]["loads"][0]["fz"] == -800.0

    # 3D run via optimizer=simp_3d (implies 3D derivation)
    r = client.post(f"/api/projects/{pid}/topology-optimization",
                    json={"auto_derive": True, "optimizer": "simp_3d",
                          "problem": {"max_iters": 8, "volume_fraction": 0.4}})
    assert r.status_code == 200 and r.json()["status"] == "ok"
    res = r.json()["topology_optimization"]
    assert res["dimension"] == "3d"
    assert res["optimizer"]["capability"]["production_ready"] is False
    assert res["result"]["density_grid_3d"]["nx"] >= 2 and res["result"]["solid_voxel_count"] >= 0
    assert res["result"]["compliance_history"][-1] < res["result"]["compliance_history"][0]

    # 3D writeback default -> smooth marching-cubes surface mesh (manifold), viewer refreshes
    wb = client.post(f"/api/projects/{pid}/topology-optimization/writeback", json={})
    assert wb.status_code == 200 and wb.json()["status"] == "ok"
    wb_body = wb.json()
    sir = wb_body["shape_ir"]
    assert sir["representation"] == "manifold_mesh"          # 3D defaults to mesh, not B-Rep
    node = sir["parts"][0]
    if node["type"] == "density_voxels":
        # Marching cubes is optional. The endpoint must report the fallback
        # explicitly rather than mislabel a voxel body as a smooth mesh.
        assert node["dimension"] == 3
        assert "surface_fallback" in node["source_optimization"]
        assert node["preview_only"] is True and node["cad_editable"] is False
        return
    assert node["type"] == "smooth_mesh_proxy" and node["dimension"] == 3   # default = smooth mesh proxy
    assert node["preview_only"] is True and node["cad_editable"] is False
    assert node["triangle_count"] > 0 and "not_production_cad" in node["tags"]
    recompile = wb_body.get("recompile") or {}
    if recompile.get("executed") is False:
        assert "manifold3d" in str(recompile.get("error") or "")
        ge = _read_geom_exec(pkg)
        assert ge["executed"] is False
        assert ge["geometry_kind"] == "none"
        assert ge["real_geometry"] is False
        assert (project_dir(settings, pid) / "viewer" / "model.glb").exists() is False
        return
    assert recompile.get("executed") is True
    assert (project_dir(settings, pid) / "viewer" / "model.glb").exists()
    # smooth-mesh reconstruction diagnostics + honest mesh evidence (registry + verification)
    from aieng.converters.shape_ir_verification import verify_shape_ir_package
    with _zip.ZipFile(pkg) as zf:
        names = zf.namelist()
        assert "diagnostics/smooth_mesh_reconstruction.json" in names
        recon = _json.loads(zf.read("diagnostics/smooth_mesh_reconstruction.json"))
        reg = _json.loads(zf.read("registry/object_registry.json"))
    assert recon["method"] == "marching_cubes" and recon["geometry_kind"] == "mesh"
    assert recon["cad_editable"] is False and recon["frame_placement_applied"] is True
    obj = reg["objects"][0]
    assert obj["linkage"] == "fused_mesh" and obj["representation_kind"] == "mesh"
    assert obj["cad_editable"] is False               # not pretending B-Rep faces
    vr = verify_shape_ir_package(pkg)
    assert vr["geometry_kind"] == "mesh" and vr["representation_kind"] == "mesh"
    # mesh recompile auto-builds the solver-neutral region graph (observational, not B-Rep)
    with _zip.ZipFile(pkg) as zf:
        nm = zf.namelist()
        assert "graph/mesh_region_graph.json" in nm
        mrg = _json.loads(zf.read("graph/mesh_region_graph.json"))
        assert "diagnostics/mesh_region_segmentation.json" in nm
        # analytic plane fitting auto-runs on the mesh regions (planes only, not B-Rep)
        assert "graph/mesh_surface_fit.json" in nm
        msf = _json.loads(zf.read("graph/mesh_surface_fit.json"))
        assert "diagnostics/mesh_surface_fitting.json" in nm
        # reconstruction readiness auto-runs (analysis only, not B-Rep)
        assert "diagnostics/mesh_reconstruction_readiness.json" in nm
        rr = _json.loads(zf.read("diagnostics/mesh_reconstruction_readiness.json"))
        assert "graph/mesh_reconstruction_plan.json" in nm
        # partial B-Rep PLANNING auto-runs (face candidates only; no solid/STEP)
        assert "geometry/partial_brep_surfaces.json" in nm
        pbs = _json.loads(zf.read("geometry/partial_brep_surfaces.json"))
        assert "graph/mesh_brep_reconstruction_plan.json" in nm
        # OCC face GENERATION auto-runs (validated faces, intermediate; no stitch/solid/STEP)
        assert "geometry/partial_brep_faces.json" in nm
        pbf = _json.loads(zf.read("geometry/partial_brep_faces.json"))
        assert "diagnostics/partial_brep_face_generation.json" in nm
        # stitching readiness + edge matching auto-runs (plan only; no sew/shell/STEP)
        assert "graph/mesh_brep_stitching_plan.json" in nm
        sps = _json.loads(zf.read("graph/mesh_brep_stitching_plan.json"))
        assert "diagnostics/mesh_brep_stitching_readiness.json" in nm
        # conservative OCC sewing/solidification auto-runs after PR34 artifacts.
        assert "diagnostics/mesh_brep_sewing.json" in nm
        sewing = _json.loads(zf.read("diagnostics/mesh_brep_sewing.json"))
        assert "diagnostics/mesh_brep_step_export.json" in nm
        step_export = _json.loads(zf.read("diagnostics/mesh_brep_step_export.json"))
        assert "diagnostics/mesh_brep_roundtrip_verification.json" in nm
        roundtrip = _json.loads(zf.read("diagnostics/mesh_brep_roundtrip_verification.json"))
        assert not any(n.lower().endswith((".step", ".stp")) for n in nm)   # no STEP exported
    assert mrg["regions"] and mrg["provenance"]["is_brep"] is False
    assert mrg["provenance"]["representation_kind"] == "mesh"
    assert msf["provenance"]["is_brep"] is False and msf["provenance"]["cad_editable"] is False
    assert all(s["surface_type"] == "plane" and s["is_brep"] is False for s in msf["surfaces"])
    assert rr["provenance"]["is_brep"] is False and rr["provenance"]["cad_editable"] is False
    assert rr["readiness"]["recommended_next_action"] in (
        "partial_brep_reconstruction", "freeform_surface_fitting", "mesh_cleanup", "insufficient_data")
    assert pbs["provenance"]["full_solid"] is False and pbs["provenance"]["watertight"] is False
    assert pbs["provenance"]["step_exported"] is False
    assert all(fc["reconstruction_status"] == "candidate" for fc in pbs["face_candidates"])
    assert pbf["provenance"]["faces_stitched"] is False and pbf["provenance"]["step_exported"] is False
    assert pbf["summary"]["generated_face_count"] >= 1     # planar regions -> validated OCC faces
    assert all(f["geometry_validation"]["valid"] for f in pbf["faces"] if f["status"] == "generated")
    assert sps["provenance"]["shell_created"] is False and sps["provenance"]["solid_created"] is False
    assert sps["provenance"]["step_exported"] is False and sps["provenance"]["stitching_plan_only"] is True
    assert sewing["provenance"]["production_ready"] is False
    assert step_export["step_exported"] is False
    assert roundtrip["status"] in ("warning", "failed")

    # explicit method=voxels -> blocky density_voxels
    wbv = client.post(f"/api/projects/{pid}/topology-optimization/writeback", json={"method": "voxels"})
    assert wbv.status_code == 200 and wbv.json()["status"] == "ok"
    nodev = wbv.json()["shape_ir"]["parts"][0]
    assert nodev["type"] == "density_voxels" and "voxelized" in nodev["tags"]


def test_topology_optimization_3d_needs_user_input(tmp_path: Path) -> None:
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project

    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid = save_project(settings, default_project("topopt3dbare"))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    with _zip.ZipFile(pkg, "w") as zf:   # geometry only, no CAE setup
        zf.writestr("geometry/topology_map.json", _json.dumps(
            {"entities": [{"id": "b", "type": "solid", "bounding_box": [0, 0, 0, 30, 20, 10]}]}))
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)
    client = TestClient(create_app(settings))

    d = client.post(f"/api/projects/{pid}/topology-optimization/derive", json={"dimension": "3d"})
    assert d.status_code == 200
    body = d.json()
    assert body["status"] == "needs_user_input" and body["diagnostics"]


def _topopt_project_with_setup(settings, name, *, load_dir):
    """Create a project (120x80x10 plate) with a CAE setup, return (pid, pkg, client)."""
    import json as _json, zipfile as _zip
    from app.main import create_app, default_project, project_dir, save_project, get_project
    pid = save_project(settings, default_project(name))["id"]
    pkg = project_dir(settings, pid) / f"{pid}.aieng"
    topo = {"entities": [
        {"id": "body_plate", "type": "solid", "source_ir_node": "plate", "bounding_box": [0, 0, 0, 120, 80, 10]},
        {"id": "face_left", "type": "face", "bounding_box": [0, 0, 0, 0, 80, 10]},
        {"id": "face_right", "type": "face", "bounding_box": [120, 0, 0, 120, 80, 10]}]}
    cae_map = {"mappings": [
        {"maps_to": {"feature_id": "feat_fix"}, "face_ids": ["face_left"]},
        {"maps_to": {"feature_id": "feat_load"}, "face_ids": ["face_right"]}]}
    setup = ("boundary_conditions:\n  - {id: bc1, target_feature: feat_fix, type: fixed}\n"
             f"loads:\n  - {{id: ld1, target_feature: feat_load, type: force, value_n: 500.0, direction: {load_dir}}}\n")
    with _zip.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", _json.dumps(topo))
        zf.writestr("simulation/cae_mapping.json", _json.dumps(cae_map))
        zf.writestr("simulation/setup.yaml", setup)
    proj = get_project(settings, pid); proj["aieng_file"] = f"{pid}.aieng"; save_project(settings, proj)
    client = TestClient(create_app(settings))
    return pid, pkg, client


def _read_geom_exec(pkg):
    import json as _json, zipfile as _zip
    with _zip.ZipFile(pkg) as zf:
        assert "provenance/conversion_manifest.json" in zf.namelist(), "no conversion manifest written"
        return _json.loads(zf.read("provenance/conversion_manifest.json")).get("geometry_execution") or {}


def _is_missing_manifold3d_execution(record: dict) -> bool:
    errors = " ".join(str(e) for e in (record.get("errors") or []))
    return (
        record.get("executed") is False
        and record.get("actual_runtime") == "manifold"
        and "manifold3d" in errors
    )


def test_geometry_execution_manifest_across_paths(tmp_path: Path) -> None:
    """recompile/writeback/patch paths write a normalized geometry_execution manifest;
    verification reads it (no false geometry_kind:none for a real mesh writeback)."""
    from aieng.converters.shape_ir_verification import verify_shape_ir_package
    settings = Settings(platform_root=tmp_path / "p", workspace_root=tmp_path / "w",
                        data_root=tmp_path / "d", aieng_root=tmp_path / "w" / "aieng",
                        sample_step=tmp_path / "w" / "s.step")
    pid, pkg, client = _topopt_project_with_setup(settings, "geomexec", load_dir="[0.0, -1.0, 0.0]")

    # run 2D SIMP (auto-derive)
    r = client.post(f"/api/projects/{pid}/topology-optimization", json={"auto_derive": True})
    assert r.status_code == 200 and r.json()["status"] == "ok"

    # (1) manifold_mesh writeback -> executed:true, geometry_kind:mesh
    wb = client.post(f"/api/projects/{pid}/topology-optimization/writeback",
                     json={"representation": "manifold_mesh", "method": "voxels"})
    assert wb.status_code == 200 and wb.json()["status"] == "ok"
    ge = _read_geom_exec(pkg)
    if _is_missing_manifold3d_execution(ge):
        assert ge["geometry_kind"] == "none"
        assert ge["real_geometry"] is False
        assert ge["representation_kind"] == "mesh"
        assert "geometry/preview.glb" not in ge["artifacts"]
        vr = verify_shape_ir_package(pkg)
        assert vr["geometry_kind"] == "none"
    else:
        assert ge["executed"] is True and ge["geometry_kind"] == "mesh"
        assert ge["representation_kind"] == "mesh" and ge["actual_runtime"] == "manifold"
        assert "geometry/preview.glb" in ge["artifacts"] and ge["source_shape_ir"] == "geometry/shape_ir.json"
        assert "fallback" in ge and isinstance(ge["fallback"]["used"], bool)
        vr = verify_shape_ir_package(pkg)
        assert vr["geometry_kind"] == "mesh"          # no longer falsely "none" for a real mesh writeback

    # (2) brep_build123d writeback -> geometry_kind:brep + generated.step
    wb2 = client.post(f"/api/projects/{pid}/topology-optimization/writeback",
                      json={"representation": "brep_build123d", "method": "contour", "boundary": "polygon"})
    assert wb2.status_code == 200 and wb2.json()["status"] == "ok"
    ge2 = _read_geom_exec(pkg)
    if _is_missing_manifold3d_execution(ge2):
        assert ge2["geometry_kind"] == "none"
        assert ge2["real_geometry"] is False
    else:
        assert ge2["executed"] is True and ge2["geometry_kind"] == "brep"
        assert ge2["representation_kind"] == "brep" and "geometry/generated.step" in ge2["artifacts"]
        assert verify_shape_ir_package(pkg)["geometry_kind"] == "brep"

    # (3) the shared recompile path (used by apply_shape_ir_patch AND writeback) writes
    # the manifest — call it directly to prove the patch path is covered too.
    from app import cad_generation
    rec = cad_generation.recompile_shape_ir_package(pkg)
    ge3 = _read_geom_exec(pkg)
    if rec["executed"] is False:
        assert ge3["executed"] is False
        assert ge3["geometry_kind"] == "none"
        assert "manifold3d" in str(rec.get("error") or "")
    else:
        assert rec["executed"] is True
        assert ge3["executed"] is True and ge3["geometry_kind"] in ("brep", "mesh")


def test_geometry_execution_manifest_missing_degrades_honestly(tmp_path: Path) -> None:
    """A package with NO manifest verifies honestly: not executed, geometry_kind none."""
    import json as _json, zipfile as _zip
    from aieng.converters.shape_ir_verification import verify_shape_ir_package
    pkg = tmp_path / "bare.aieng"
    with _zip.ZipFile(pkg, "w") as zf:   # shape_ir only, no manifest, no geometry artifacts
        zf.writestr("geometry/shape_ir.json", _json.dumps(
            {"representation": "manifold_mesh", "parts": [{"id": "x", "type": "box"}]}))
    vr = verify_shape_ir_package(pkg)
    assert vr["geometry_kind"] == "none"             # honest: nothing was generated


def test_assembly_process_endpoint(tmp_path: Path) -> None:
    """POST /assembly/process writes validation + registry + connection graph + CAE draft
    for a package carrying assembly/assembly_ir.json — and runs no solver."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("asm-demo"))
    project_id = project["id"]
    pkg = project_dir(settings, project_id) / "asm.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    assembly = {
        "format": "aieng.assembly_ir", "schema_version": "0.1", "unit": "mm",
        "parts": [
            {"id": "bracket", "role": "design_part", "geometry_ref": "geometry/bracket.step",
             "transform": {"translation": [0, 0, 0], "unit": "mm"}, "material": "AlSi10Mg"},
            {"id": "wall", "role": "reference_part", "geometry_ref": "geometry/wall.step",
             "transform": {"translation": [0, 0, -5], "unit": "mm"}},
        ],
        "interfaces": [
            {"id": "if_a", "part_id": "bracket", "semantic_role": "mounting_face"},
            {"id": "if_b", "part_id": "wall", "semantic_role": "support_face"},
        ],
        "connections": [
            {"id": "c1", "type": "bolted_proxy", "part_a": "bracket", "part_b": "wall",
             "interface_a": "if_a", "interface_b": "if_b", "behavior": ["load_transfer"],
             "limitations": ["no preload"]},
        ],
        "analysis_intent": {"design_parts": ["bracket"], "frozen_parts": ["wall"]},
    }
    # per-part topology so interface resolution + geometry validation can run
    face_a = {"id": "a_top", "type": "face", "bounding_box": [0, 0, 10, 5, 5, 10],
              "normal": [0, 0, 1.0], "area": 25.0}
    face_b = {"id": "b_bot", "type": "face", "bounding_box": [0, 0, 0, 5, 5, 0],
              "normal": [0, 0, -1.0], "area": 25.0}
    assembly["interfaces"][0]["topology_refs"] = {"face_ids": ["a_top"]}
    assembly["interfaces"][1]["topology_refs"] = {"face_ids": ["b_bot"]}
    assembly["parts"][1]["transform"] = {"translation": [0, 0, 10], "unit": "mm"}
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "asm-demo", "resources": {}}))
        zf.writestr("assembly/assembly_ir.json", json.dumps(assembly))
        zf.writestr("parts/bracket/topology_map.json",
                    json.dumps({"format_version": "0.1.0", "entities": [face_a]}))
        zf.writestr("parts/wall/topology_map.json",
                    json.dumps({"format_version": "0.1.0", "entities": [face_b]}))
    project["aieng_file"] = "asm.aieng"
    save_project(settings, project)

    resp = client.post(f"/api/projects/{project_id}/assembly/process", json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["assembly_present"] is True and data["validation_status"] == "passed"
    assert data["interface_resolution"]["resolved"] == 2
    assert data["connection_geometry"]["connection_count"] == 1
    assert data["assembly_cae_model_status"] == "ready"
    assert data["solver_deck_status"] == "skipped"
    assert data["solver_execution_status"] == "skipped"

    with zipfile.ZipFile(pkg) as zf:
        names = set(zf.namelist())
        for art in ("diagnostics/assembly_validation.json", "assembly/part_registry.json",
                    "assembly/connection_graph.json", "simulation/assembly_cae_setup_draft.json",
                    "assembly/interface_resolution.json",
                    "diagnostics/assembly_connection_geometry.json",
                    "simulation/assembly_cae_model.json",
                    "diagnostics/assembly_cae_model_diagnostics.json",
                    "diagnostics/assembly_solver_deck_generation.json",
                    "diagnostics/assembly_solver_execution.json",
                    "diagnostics/assembly_result_mapping.json"):
            assert art in names
        assert not any(n.lower().endswith((".inp", ".frd", ".step", ".stp")) for n in names)


def test_assembly_process_endpoint_no_assembly(tmp_path: Path) -> None:
    """A package without assembly/assembly_ir.json is left untouched (assembly_present false)."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("no-asm"))
    project_id = project["id"]
    pkg = project_dir(settings, project_id) / "p.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "no-asm", "resources": {}}))
    project["aieng_file"] = "p.aieng"
    save_project(settings, project)

    resp = client.post(f"/api/projects/{project_id}/assembly/process", json={})
    assert resp.status_code == 200
    assert resp.json()["assembly_present"] is False


def test_assembly_topology_optimization_run_endpoint_is_explicit_and_part_scoped(tmp_path: Path) -> None:
    """Explicit endpoint runs selected-part assembly topopt and writes only part-level artifacts."""
    from app.main import create_app, default_project, project_dir, save_project
    from aieng.converters.assembly_cae import ASSEMBLY_CAE_MODEL_PATH, build_assembly_cae_model
    from aieng.converters.assembly_interface_resolution import (
        ASSEMBLY_CONNECTION_GEOMETRY_PATH,
        INTERFACE_RESOLUTION_PATH,
        resolve_assembly_interfaces,
        validate_connection_geometry,
    )
    from aieng.converters.assembly_ir import (
        ASSEMBLY_CAE_DRAFT_PATH,
        ASSEMBLY_IR_PATH,
        CONNECTION_GRAPH_PATH,
        CONVERSION_MANIFEST_PATH,
        PART_REGISTRY_PATH,
        build_assembly_cae_setup_draft,
        build_connection_graph,
        build_part_registry,
    )
    from aieng.converters.assembly_topopt import (
        ASSEMBLY_DESIGN_RECOMMENDATIONS_PATH,
        ASSEMBLY_NEXT_ACTIONS_PATH,
        ASSEMBLY_POSTPROCESS_REPORT_PATH,
        write_assembly_topopt_problem,
    )
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("asm-topopt"))
    project_id = project["id"]
    pkg = project_dir(settings, project_id) / "asm-topopt.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    assembly = {
        "format": "aieng.assembly_ir", "schema_version": "0.1", "unit": "mm",
        "parts": [
            {"id": "bracket", "role": "design_part", "geometry_ref": "geometry/bracket.step",
             "topology_ref": "parts/bracket/topology_map.json", "source_ir_node": "node_bracket"},
            {"id": "wall", "role": "reference_part", "geometry_ref": "geometry/wall.step",
             "topology_ref": "parts/wall/topology_map.json", "source_ir_node": "node_wall"},
            {"id": "load_jig", "role": "load_source", "geometry_ref": "geometry/load_jig.step",
             "topology_ref": "parts/load_jig/topology_map.json", "source_ir_node": "node_load_jig"},
        ],
        "interfaces": [
            {"id": "if_mount", "part_id": "bracket", "semantic_role": "mounting_face",
             "topology_refs": {"face_ids": ["face_mount"]}},
            {"id": "if_wall", "part_id": "wall", "semantic_role": "support_face",
             "topology_refs": {"face_ids": ["face_wall"]}},
            {"id": "if_load", "part_id": "bracket", "semantic_role": "load_face",
             "topology_refs": {"face_ids": ["face_load"]}},
            {"id": "if_jig", "part_id": "load_jig", "semantic_role": "load_face",
             "topology_refs": {"face_ids": ["face_jig"]}},
        ],
        "connections": [
            {"id": "c_mount", "type": "rigid_tie", "part_a": "bracket", "part_b": "wall",
             "interface_a": "if_mount", "interface_b": "if_wall", "behavior": ["load_transfer"]},
            {"id": "c_load", "type": "bolted_proxy", "part_a": "bracket", "part_b": "load_jig",
             "interface_a": "if_load", "interface_b": "if_jig", "behavior": ["load_transfer"]},
        ],
        "analysis_intent": {"design_parts": ["bracket"], "frozen_parts": ["wall", "load_jig"]},
    }
    topo = {
        "bracket": {
            "entities": [
                {"id": "bracket", "type": "solid", "body_id": "bracket",
                 "bounding_box": [0, 0, 0, 60, 12, 6]},
                {"id": "face_mount", "type": "face", "body_id": "bracket",
                 "bounding_box": [0, 0, 0, 0, 12, 6], "normal": [-1, 0, 0], "area": 72},
                {"id": "face_load", "type": "face", "body_id": "bracket",
                 "bounding_box": [60, 3, 0, 60, 9, 6], "normal": [1, 0, 0], "area": 36},
            ]
        },
        "wall": {"entities": [
            {"id": "face_wall", "type": "face", "body_id": "wall",
             "bounding_box": [0, 0, 0, 0, 12, 6], "normal": [1, 0, 0], "area": 72},
        ]},
        "load_jig": {"entities": [
            {"id": "face_jig", "type": "face", "body_id": "load_jig",
             "bounding_box": [60, 3, 0, 60, 9, 6], "normal": [-1, 0, 0], "area": 36},
        ]},
    }
    topo_by_part = {pid: {e["id"]: e for e in doc["entities"]} for pid, doc in topo.items()}
    resolution = resolve_assembly_interfaces(assembly, topo_by_part)
    geometry = validate_connection_geometry(assembly, resolution)
    registry = build_part_registry(assembly)
    graph = build_connection_graph(assembly)
    draft = build_assembly_cae_setup_draft(assembly)
    model, _diag = build_assembly_cae_model(
        assembly=assembly,
        part_registry=registry,
        connection_graph=graph,
        interface_resolution=resolution,
        connection_geometry=geometry,
        setup_draft=draft,
    )
    for load in model.get("boundary_conditions", {}).get("loads", []):
        if load.get("interface_id") == "if_load":
            load["direction"] = [0.0, -1.0, 0.0]
            load["value_n"] = 10.0
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "asm-topopt", "resources": {}}))
        zf.writestr(ASSEMBLY_IR_PATH, json.dumps(assembly))
        zf.writestr(PART_REGISTRY_PATH, json.dumps(registry))
        zf.writestr(CONNECTION_GRAPH_PATH, json.dumps(graph))
        zf.writestr(INTERFACE_RESOLUTION_PATH, json.dumps(resolution))
        zf.writestr(ASSEMBLY_CONNECTION_GEOMETRY_PATH, json.dumps(geometry))
        zf.writestr(ASSEMBLY_CAE_DRAFT_PATH, json.dumps(draft))
        zf.writestr(ASSEMBLY_CAE_MODEL_PATH, json.dumps(model))
        zf.writestr(CONVERSION_MANIFEST_PATH, json.dumps({"format": "aieng.conversion_manifest"}))
        for pid, doc in topo.items():
            zf.writestr(f"parts/{pid}/topology_map.json", json.dumps(doc))
    project["aieng_file"] = "asm-topopt.aieng"
    save_project(settings, project)
    setup = write_assembly_topopt_problem(pkg, resolution=10, max_iters=4)
    assert setup["status"] == "ready"

    resp = client.post(
        f"/api/projects/{project_id}/assembly/topology-optimization/run",
        json={"method": "voxels", "representation": "manifold_mesh"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["tool"] == "opt.run_assembly_topology_optimization"
    assert data["status"] == "derived_part_artifact_written"
    assert data["assembly_topology_optimization"]["recommendation_status"] == "accept"
    with zipfile.ZipFile(pkg) as zf:
        names = set(zf.namelist())
        assert "analysis/assembly_topology_optimization.json" in names
        assert "diagnostics/assembly_topopt_execution.json" in names
        assert ASSEMBLY_DESIGN_RECOMMENDATIONS_PATH in names
        assert ASSEMBLY_POSTPROCESS_REPORT_PATH in names
        assert ASSEMBLY_NEXT_ACTIONS_PATH in names
        assert "parts/bracket/analysis/topology_optimization.json" in names
        assert "parts/bracket/geometry/optimized_shape_ir.json" in names
        assert "parts/wall/geometry/optimized_shape_ir.json" not in names
        assert "geometry/shape_ir.json" not in names


def test_design_study_summary_endpoint_returns_readonly_artifact_envelope(tmp_path: Path) -> None:
    """GET /design-study/summary aggregates panel artifacts without mutating."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("design-study-summary"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "summary.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    ranking = {
        "format": "aieng.design_study_candidate_ranking",
        "candidates": [{"candidate_id": "c1", "rank": 1, "feasibility": "feasible"}],
        "best_candidate_id": "c1",
    }
    recommendation = {
        "format": "aieng.optimization_recommendation",
        "recommended_candidate_id": "c1",
        "advisory_only": True,
    }
    convergence = {
        "format": "aieng.optimization_iterations",
        "iterations": [{"index": 1, "incumbent_candidate_id": "c1", "incumbent_objective": 1.0}],
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "design-study-summary"}))
        zf.writestr("analysis/design_study_candidate_ranking.json", json.dumps(ranking))
        zf.writestr("analysis/optimization_recommendation.json", json.dumps(recommendation))
        zf.writestr("analysis/optimization_iterations.json", json.dumps(convergence))
    project["aieng_file"] = "summary.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/design-study/summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["available_artifacts"] == ["convergence", "ranking", "recommendation"]
    assert data["artifacts"]["ranking"]["path"] == "analysis/design_study_candidate_ranking.json"
    assert data["artifacts"]["ranking"]["report"]["best_candidate_id"] == "c1"
    assert data["artifacts"]["report"]["available"] is False
    assert data["artifacts"]["report"]["reason"] == "not_found"
    assert "does not mean a candidate was accepted" in data["honesty"]


def test_opt_design_study_summary_tool_returns_readonly_artifact_envelope(tmp_path: Path) -> None:
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("design-study-summary-tool"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "summary-tool.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    ranking = {
        "format": "aieng.design_study_candidate_ranking",
        "best_candidate_id": "c1",
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "design-study-summary-tool"}))
        zf.writestr("analysis/design_study_candidate_ranking.json", json.dumps(ranking))
    project["aieng_file"] = "summary-tool.aieng"
    save_project(settings, project)

    resp = client.post(
        "/api/agent/invoke-tool",
        json={"tool": "opt.design_study_summary", "input": {"project_id": project_id}},
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["tool"] == "opt.design_study_summary"
    assert data["available"] is True
    assert data["available_artifacts"] == ["ranking"]
    assert data["artifacts"]["ranking"]["report"]["best_candidate_id"] == "c1"
    assert data["artifacts"]["recommendation"]["available"] is False
    assert data["claim_advancement"] == "none"
    assert "does not mean a candidate was accepted" in data["honesty"]


def test_design_study_validate_endpoint(tmp_path: Path) -> None:
    """POST /design-study/validate validates the problem + candidate patches and writes
    diagnostics — contract + validation only, no patch applied, baseline untouched."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("design-study"))
    project_id = project["id"]
    pkg = project_dir(settings, project_id) / "ds.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    problem = {
        "format": "aieng.design_study_problem", "schema_version": "0.1",
        "variables": [
            {"id": "wall_t", "path": "params/WALL_THICKNESS", "type": "continuous",
             "current_value": 3.0, "min_value": 2.0, "max_value": 8.0, "unit": "mm",
             "safe_to_modify": True, "semantic_role": "wall_thickness"},
            {"id": "bolt_dia", "path": "params/BOLT_DIA", "type": "discrete",
             "current_value": 6, "allowed_values": [4, 5, 6, 8], "unit": "mm",
             "safe_to_modify": False, "semantic_role": "bolt_hole"},
        ],
        "settings": {"max_variables_per_candidate": 2, "require_reasoning": True},
    }
    good = {"format": "aieng.design_candidate_patch", "candidate_id": "cand_ok",
            "reasoning": "thin the wall to cut mass",
            "variable_changes": [{"variable_id": "wall_t", "new_value": 4.0}]}
    bad = {"format": "aieng.design_candidate_patch", "candidate_id": "cand_bad",
           "reasoning": "touch the bolt", "variable_changes": [{"variable_id": "bolt_dia", "new_value": 8}]}
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "design-study", "resources": {}}))
        zf.writestr("geometry/shape_ir.json", json.dumps({"representation": "brep_build123d"}))
        zf.writestr("analysis/design_study_problem.json", json.dumps(problem))
        zf.writestr("patches/design_candidates/cand_ok.json", json.dumps(good))
        zf.writestr("patches/design_candidates/cand_bad.json", json.dumps(bad))
    project["aieng_file"] = "ds.aieng"
    save_project(settings, project)

    resp = client.post(f"/api/projects/{project_id}/design-study/validate", json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["design_study_present"] is True and data["problem_status"] == "passed"
    assert data["candidate_count"] == 2

    with zipfile.ZipFile(pkg) as zf:
        names = set(zf.namelist())
        assert "diagnostics/design_study_problem_diagnostics.json" in names
        assert "diagnostics/design_study_candidate_validation.json" in names
        # baseline geometry untouched
        assert json.loads(zf.read("geometry/shape_ir.json"))["representation"] == "brep_build123d"
        diag = json.loads(zf.read("diagnostics/design_study_candidate_validation.json"))
        by_id = {c["candidate_id"]: c for c in diag["candidates"]}
        assert by_id["cand_ok"]["status"] == "valid" and by_id["cand_ok"]["applied"] is False
        assert by_id["cand_bad"]["status"] == "rejected"


def test_design_study_validate_endpoint_no_study(tmp_path: Path) -> None:
    """A package without analysis/design_study_problem.json is untouched (present false)."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = save_project(settings, default_project("no-ds"))
    project_id = project["id"]
    pkg = project_dir(settings, project_id) / "p.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "no-ds", "resources": {}}))
    project["aieng_file"] = "p.aieng"
    save_project(settings, project)

    resp = client.post(f"/api/projects/{project_id}/design-study/validate", json={})
    assert resp.status_code == 200
    assert resp.json()["design_study_present"] is False


def _design_study_run_project(settings, name):
    """A project with a box Shape IR baseline + a design study problem + one valid candidate."""
    from app.main import default_project, project_dir, save_project
    project = save_project(settings, default_project(name))
    project_id = project["id"]
    pkg = project_dir(settings, project_id) / "ds.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    baseline = {"representation": "brep_build123d",
                "parts": [{"id": "blk", "type": "box",
                           "parameters": {"length": 20.0, "width": 20.0, "height": 10.0}}]}
    problem = {
        "format": "aieng.design_study_problem", "schema_version": "0.1",
        "variables": [
            {"id": "h", "path": "parts/0/parameters/height", "type": "continuous",
             "current_value": 10.0, "min_value": 5.0, "max_value": 30.0, "unit": "mm",
             "safe_to_modify": True, "semantic_role": "height"},
        ],
        "settings": {"max_variables_per_candidate": 1, "require_reasoning": True},
    }
    cand = {"format": "aieng.design_candidate_patch", "candidate_id": "taller",
            "reasoning": "raise the part", "variable_changes": [{"variable_id": "h", "new_value": 18.0}]}
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": name, "resources": {}}))
        zf.writestr("geometry/shape_ir.json", json.dumps(baseline))
        zf.writestr("analysis/design_study_problem.json", json.dumps(problem))
        zf.writestr("patches/design_candidates/taller.json", json.dumps(cand))
    project["aieng_file"] = "ds.aieng"
    save_project(settings, project)
    return project_id, pkg, baseline


def test_design_study_run_candidate_endpoint_no_compile(tmp_path: Path) -> None:
    """Explicit candidate run with compile disabled: derived workspace written, baseline
    Shape IR untouched, evaluation honestly partial."""
    from app.main import create_app
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg, baseline = _design_study_run_project(settings, "ds-run")

    resp = client.post(
        f"/api/projects/{project_id}/design-study/candidates/taller/run", json={"compile": False})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["execution_status"] == "patch_applied"
    assert data["recommendation"] == "needs_more_evaluation"
    assert data["baseline_modified"] is False

    with zipfile.ZipFile(pkg) as zf:
        names = set(zf.namelist())
        assert "candidates/taller/geometry/shape_ir.json" in names
        assert "analysis/design_study_iterations.json" in names
        assert "diagnostics/design_study_report.json" in names
        # baseline untouched
        assert json.loads(zf.read("geometry/shape_ir.json")) == baseline
        derived = json.loads(zf.read("candidates/taller/geometry/shape_ir.json"))
        assert derived["parts"][0]["parameters"]["height"] == 18.0
        # no candidate generated.step leaked into the global baseline paths
        assert "candidates/taller/geometry/generated.step" not in names
        assert "geometry/generated.step" not in names


def test_design_study_run_candidate_endpoint_real_compile(tmp_path: Path) -> None:
    """With compile enabled (default), the candidate compiles in a throwaway copy; the baseline
    package's geometry artifacts are never created/overwritten by the candidate run."""
    import pytest
    pytest.importorskip("build123d")
    from app.main import create_app
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg, baseline = _design_study_run_project(settings, "ds-run-real")

    resp = client.post(f"/api/projects/{project_id}/design-study/candidates/taller/run", json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["execution_status"] in ("evaluation_complete", "compile_succeeded")
    assert data["recommendation"] in ("refine_candidate", "needs_more_evaluation")
    assert data["baseline_modified"] is False

    with zipfile.ZipFile(pkg) as zf:
        names = set(zf.namelist())
        # candidate compile artifacts live ONLY under the candidate workspace
        assert "candidates/taller/provenance/geometry_execution_manifest.json" in names
        # baseline Shape IR + (absence of) baseline generated geometry preserved
        assert json.loads(zf.read("geometry/shape_ir.json")) == baseline
        assert "geometry/generated.step" not in names
        # no throwaway temp package left behind
    assert not list(pkg.parent.glob("*.tmp.aieng"))
    assert not list(pkg.parent.glob("*.dscand_*.aieng"))


def test_geometry_report_endpoint_surfaces_floating_symmetry_and_spatial_issues(tmp_path: Path) -> None:
    """GET /geometry-report returns floating parts, symmetry, spatial issues, and boxes."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("assembly-check"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "assembly.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "torso", "bounding_box": [-30, -15, 100, 30, 15, 300]},
        {"type": "solid", "id": "b2", "name": "arm_L", "bounding_box": [-50, -10, 150, -30, 10, 290]},
        {"type": "solid", "id": "b3", "name": "arm_R", "bounding_box": [30, -10, 150, 50, 10, 250]},
        {"type": "solid", "id": "b4", "name": "foot_FL", "bounding_box": [-200, -10, -20, -180, 10, 0]},
        {"type": "solid", "id": "b5", "name": "buried_insert", "bounding_box": [-5, -5, 150, 5, 5, 160]},
    ]}
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "assembly-check", "resources": {}}))
        zf.writestr("geometry/topology_map.json", json.dumps(topo))
    project["aieng_file"] = "assembly.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/geometry-report")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert "foot_FL" in data["floating_parts"]
    # per-part boxes for every named solid, each a 6-number bbox
    assert set(data["part_boxes"]) == {"torso", "arm_L", "arm_R", "foot_FL", "buried_insert"}
    assert len(data["part_boxes"]["arm_L"]) == 6
    # the arm pair is flagged asymmetric
    arm = next(s for s in data["symmetry"] if s.get("pair") == ["arm_L", "arm_R"])
    assert arm["ok"] is False
    assert data["spatial_summary"]["containments"] >= 1
    assert any(
        rel.get("status") == "contained" and set(rel.get("parts", [])) == {"torso", "buried_insert"}
        for rel in data["spatial_relationships"]
    )


def test_geometry_report_endpoint_no_package_is_graceful(tmp_path: Path) -> None:
    """No package / unknown project → 200 with available=False, not a 404."""
    from app.main import create_app, default_project, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project_id = save_project(settings, default_project("no-geo"))["id"]
    resp = client.get(f"/api/projects/{project_id}/geometry-report")
    assert resp.status_code == 200
    assert resp.json()["available"] is False

    unknown = client.get("/api/projects/doesnotexist99/geometry-report")
    assert unknown.status_code == 200
    assert unknown.json()["available"] is False


def test_tolerance_stackup_report_endpoint_reads_existing_artifact(tmp_path: Path) -> None:
    """GET /tolerance-stackup-report only exposes a persisted read-only report."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("tolerance-report"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "tolerance.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "ok",
        "tool": "cad.tolerance_stackup",
        "nominal_total": 60.0,
        "contributors": [{"name": "link", "nominal": 60.0, "plus": 0.2, "minus": 0.2}],
        "worst_case": {"min": 59.8, "max": 60.2, "plus_total": 0.2, "minus_total": 0.2},
        "rss": {"confidence_level": 0.95, "min": 59.9, "max": 60.1},
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "tolerance-report", "resources": {}}))
        zf.writestr("analysis/tolerance_stackup_report.json", json.dumps(report))
    project["aieng_file"] = "tolerance.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/tolerance-stackup-report")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["artifact_path"] == "analysis/tolerance_stackup_report.json"
    assert data["report"]["tool"] == "cad.tolerance_stackup"
    assert data["report"]["nominal_total"] == 60.0


def test_tolerance_stackup_report_endpoint_missing_is_graceful(tmp_path: Path) -> None:
    """No tolerance report returns available=False instead of interrupting the UI."""
    from app.main import create_app, default_project, project_dir, save_project
    from starlette.testclient import TestClient

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))

    project = save_project(settings, default_project("no-tolerance"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "empty.aieng"
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "no-tolerance", "resources": {}}))
    project["aieng_file"] = "empty.aieng"
    save_project(settings, project)

    resp = client.get(f"/api/projects/{project_id}/tolerance-stackup-report")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is False
    assert "analysis/tolerance_stackup_report.json" in data["searched_paths"]
