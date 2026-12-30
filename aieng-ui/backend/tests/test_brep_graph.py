import json
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.app_factory import create_app
from app.brep_graph import (
    BREP_DIGEST_MEMBER,
    BREP_GRAPH_MEMBER,
    ENTITY_INDEX_MEMBER,
    build_brep_graph_from_topology,
    load_or_build_digest,
)
from app.config import Settings
from app.model_identity import model_identity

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


def _sample_topology() -> dict:
    return {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {
                "id": "face_001",
                "type": "face",
                "surface_type": "plane",
                "area": 5000,
                "normal": [0, 0, -1],
                "center": [50, 25, 0],
                "bounding_box": [0, 0, 0, 100, 50, 0],
                "body_id": "body_001",
            },
            {
                "id": "face_002",
                "type": "face",
                "surface_type": "plane",
                "area": 5000,
                "normal": [0, 0, 1],
                "center": [50, 25, 10],
                "bounding_box": [0, 0, 10, 100, 50, 10],
                "body_id": "body_001",
            },
            {
                "id": "face_003",
                "type": "face",
                "surface_type": "plane",
                "area": 500,
                "normal": [1, 0, 0],
                "center": [100, 25, 5],
                "bounding_box": [100, 0, 0, 100, 50, 10],
                "body_id": "body_001",
            },
            {
                "id": "face_004",
                "type": "face",
                "surface_type": "cylinder",
                "area": 120,
                "radius": 3.2,
                "center": [25, 15, 5],
                "bounding_box": [21.8, 11.8, 0, 28.2, 18.2, 10],
                "body_id": "body_001",
            },
            {
                "id": "face_005",
                "type": "face",
                "surface_type": "cylinder",
                "area": 120,
                "radius": 3.2,
                "center": [75, 15, 5],
                "bounding_box": [71.8, 11.8, 0, 78.2, 18.2, 10],
                "body_id": "body_001",
            },
        ],
    }


def _feature_graph() -> dict:
    return {
        "features": [
            {
                "id": "feat_holes",
                "type": "mounting_hole_pattern",
                "name": "Two mounting holes",
                "geometry_refs": {"faces": ["face_004", "face_005"]},
            }
        ]
    }


def _standard_part_topology() -> dict:
    return {
        "format_version": "0.1",
        "entities": [
            {
                "id": "body_screw",
                "type": "solid",
                "name": "mounting_bolt_M6",
                "bounding_box": [-4, -4, 0, 4, 4, 12],
                "standard_part": True,
                "source_library": "bd_warehouse",
                "source_module": "bd_warehouse.fastener",
                "source_class": "SocketHeadCapScrew",
                "canonical_type": "screw",
                "designation": "M6-1",
                "detection_method": "bd_warehouse_type",
                "confidence": "high",
            },
            {
                "id": "face_screw_top",
                "type": "face",
                "surface_type": "plane",
                "area": 50,
                "normal": [0, 0, 1],
                "center": [0, 0, 12],
                "bounding_box": [-4, -4, 12, 4, 4, 12],
                "body_id": "body_screw",
            },
            {
                "id": "face_screw_shank",
                "type": "face",
                "surface_type": "cylinder",
                "area": 226,
                "radius": 3,
                "center": [0, 0, 4.5],
                "bounding_box": [-3, -3, 0, 3, 3, 9],
                "body_id": "body_screw",
            },
        ],
    }


def _standard_part_feature_graph() -> dict:
    return {
        "features": [
            {
                "id": "feat_body_screw",
                "type": "standard_part",
                "name": "mounting_bolt_M6",
                "standard_part": True,
                "source_library": "bd_warehouse",
                "canonical_type": "screw",
                "designation": "M6-1",
                "geometry_refs": {
                    "body": "body_screw",
                    "faces": ["face_screw_top", "face_screw_shank"],
                },
            }
        ]
    }


def _make_project_with_package(settings: Settings, pkg_members: dict[str, bytes]) -> tuple[str, Path]:
    from app.project_io import default_project, project_dir, save_project

    project = save_project(settings, default_project("BRep graph test"))
    pkg_path = project_dir(settings, project["id"]) / "packages" / "model.aieng"
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in pkg_members.items():
            zf.writestr(name, content)
    project["aieng_file"] = "packages/model.aieng"
    save_project(settings, project)
    return project["id"], pkg_path


def test_build_brep_graph_from_topology_has_pointers_and_roles() -> None:
    result = build_brep_graph_from_topology(_sample_topology(), feature_graph=_feature_graph())

    graph = result["brep_graph"]
    index = result["entity_index"]
    digest = result["digest"]

    assert graph["entities"]["faces"][0]["pointer"] == "@face:face_001"
    assert index["face_001"]["pointer"] == "@face:face_001"
    assert "support_candidate" in index["face_001"]["roles"]
    assert "load_candidate" in index["face_002"]["roles"]
    assert "mounting_candidate" in index["face_004"]["roles"]
    assert "feat_holes" in index
    assert "@face:face_001" in digest
    assert "Pointer syntax" in digest


def test_digest_shows_recorded_cylinder_lines_only() -> None:
    topology = _sample_topology()
    plane, tilted, vertical = topology["entities"][-3:]
    plane.update(axis_point=[1, 2, 3], axis=[0, 0, 1])
    tilted.update(radius=3.2345, axis_point=[-12.3456, 0, 7], axis=[0.707107, -0.707107, 0])
    vertical.update(axis_point=[0, 0, 0], axis=[0, 0, 1])

    digest = build_brep_graph_from_topology(topology)["digest"]
    lines = [line for line in digest.splitlines() if "axis_point=" in line]
    assert len(lines) == 2
    assert "@face:face_004" in lines[0]
    assert "radius=3.2345mm" in lines[0]
    assert "axis_point=[-12.3456,0,7]mm axis=[0.707107,-0.707107,0]" in lines[0]
    assert "@face:face_005" in lines[1]
    assert "axis_point=[0,0,0]mm axis=[0,0,1]" in lines[1]


def test_digest_balances_ranked_planes_and_inward_cylinders_within_limit() -> None:
    plane = dict(_sample_topology()["entities"][1], area=5000)
    bore = dict(_sample_topology()["entities"][-1], axis=[0, 0, 1], cylinder_facing="inward")
    for area in (100, 10000):
        topology = {"entities": [
            *(dict(plane, id=f"p{i}", area=5000 - i) for i in range(4)),
            *(dict(bore, id=f"b{i}", area=area - i, axis_point=[i, 0, 0]) for i in range(4)),
        ]}
        digest = build_brep_graph_from_topology(topology, digest_limit=4)["digest"]
        rows = digest.split("Important faces:\n")[1].split("\n\n")[0].splitlines()
        assert len(rows) == 4
        assert {row.split()[1] for row in rows} == {"@face:p0", "@face:p1", "@face:b0", "@face:b1"}
        assert sum("axis_point=" in row for row in rows) == 2
        assert "Entities: 8 faces" in digest


def test_digest_omits_missing_or_invalid_cylinder_lines() -> None:
    topology = _sample_topology()
    cylinder = topology["entities"][-1]
    for point, axis in [
        (None, [0, 0, 1]),
        ([1, 2, 3], None),
        ([1, 2], [0, 0, 1]),
        ([1, 2, 3], [0, 0, 0]),
        ([1, float("nan"), 3], [0, 0, 1]),
        ([1, 2, 3], [0, "bad", 1]),
    ]:
        cylinder.update(axis_point=point, axis=axis)
        digest = build_brep_graph_from_topology(topology)["digest"]
        assert "axis_point=" not in digest and "axis=" not in digest
        assert "radius=3.2mm" in digest


def test_brep_graph_preserves_standard_part_face_context() -> None:
    result = build_brep_graph_from_topology(
        _standard_part_topology(),
        feature_graph=_standard_part_feature_graph(),
    )

    graph = result["brep_graph"]
    index = result["entity_index"]
    faces = {face["id"]: face for face in graph["entities"]["faces"]}

    top = faces["face_screw_top"]
    assert top["standard_part"]["source_library"] == "bd_warehouse"
    assert top["standard_part"]["canonical_type"] == "screw"
    assert top["face_role_hint"] == "head_top"
    assert "standard_part_face" in top["roles"]
    assert "mounting_candidate" not in faces["face_screw_shank"]["roles"]
    assert faces["face_screw_shank"]["face_role_hint"] == "shank_side"
    assert index["face_screw_top"]["standard_part"]["canonical_type"] == "screw"
    assert index["face_screw_top"]["face_role_hint"] == "head_top"
    assert index["face_screw_top"]["label"].startswith("screw standard part head_top")
    group = index["feat_body_screw"]
    assert group["roles"] == ["standard_part"]
    assert group["standard_part"]["source_library"] == "bd_warehouse"


def test_pick_face_returns_standard_part_context(tmp_path: Path) -> None:
    from app.brep_graph import pick_face_at_point

    settings = _make_settings(tmp_path)
    _project_id, pkg_path = _make_project_with_package(
        settings,
        {
            "geometry/topology_map.json": json.dumps(_standard_part_topology()).encode(),
            "graph/feature_graph.json": json.dumps(_standard_part_feature_graph()).encode(),
        },
    )

    picked = pick_face_at_point(pkg_path, 0, 0, 12)

    assert picked is not None
    assert picked["pointer"] == "@face:face_screw_top"
    assert picked["standard_part"]["canonical_type"] == "screw"
    assert picked["source_library"] == "bd_warehouse"
    assert picked["face_role_hint"] == "head_top"
    assert picked["parent_body_id"] == "body_screw"


def test_build_brep_graph_infers_face_adjacency() -> None:
    result = build_brep_graph_from_topology(_sample_topology())
    relations = result["brep_graph"]["relations"]

    assert any(
        r["type"] == "face_adjacent_face"
        and {r["from"], r["to"]} == {"face_001", "face_003"}
        and r["virtual"] is True
        for r in relations
    )


@pytest.mark.parametrize("metadata,persisted", [
    ({"extraction_backend": "mock"}, False),
    ({"real_step_parsing": False}, True),
])
def test_placeholder_step_is_not_viewer_or_agent_geometry(tmp_path, metadata, persisted):
    settings = _make_settings(tmp_path)
    topology = dict(_sample_topology(), metadata=metadata)
    pid, package = _make_project_with_package(settings, {
        "geometry/source.step": b"source",
        "simulation/setup.yaml": b"loads: [{id: load_001, target_face_ids: [face_001]}]",
        "geometry/topology_map.json": json.dumps(topology).encode(),
        "graph/feature_graph.json": json.dumps(_feature_graph()).encode(),
    })
    identity = model_identity(package)
    if persisted:
        old = build_brep_graph_from_topology(topology)
        with zipfile.ZipFile(package, "a") as archive:
            archive.writestr(BREP_GRAPH_MEMBER, json.dumps(dict(old["brep_graph"], **identity)))
            archive.writestr(ENTITY_INDEX_MEMBER, json.dumps(old["entity_index"]))
            archive.writestr(BREP_DIGEST_MEMBER, old["digest"])
    selection = dict(identity, selected_at="2026-01-01T00:00:00Z",
                     items=[dict(kind="face", pointer="@face:face_001", face_ids=["face_001"])])
    (package.parent.parent / "selection.json").write_text(json.dumps(selection))
    original = package.read_bytes()
    client = TestClient(create_app(settings))
    url = f"/api/projects/{pid}"
    response = client.get(url + "/brep-graph")
    assert response.status_code == 200
    data = response.json()
    assert data["topology_unavailable"] and data["geometry_id"] == identity["geometry_id"]
    assert not any(data["brep_graph"]["entities"].values())
    assert not data["entity_index"] and not data["digest"] and not data["brep_graph"]["selection_groups"]
    for route in ("/geometry-report", "/cae-setup-overlay"):
        overlay = client.get(url + route).json()
        assert not overlay["available"] and overlay["reason"] == "placeholder_topology"
    assert client.post(url + "/brep-graph/build", json={}).status_code == 422
    assert client.post(url + "/brep/pick-face", json={"x": 50, "y": 25, "z": 0}).status_code == 404
    assert load_or_build_digest(package) is None
    context = client.get(url + "/agent-context").json()
    assert not context["brep_graph"]["present"] and not context["brep_graph"].get("digest")
    assert context["cad"]["geometry_report_summary"] is None
    assert not context["cad"]["topology_references"]["feature_ids"]
    assert not context["selection"] and "selected_face" not in context
    assert any("STEP" in w and "OCP" in w for w in context["warnings"])
    assert package.read_bytes() == original


def test_brep_graph_endpoint_writes_artifacts(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg_path = _make_project_with_package(
        settings,
        {
            "geometry/topology_map.json": json.dumps(_sample_topology()).encode(),
            "graph/feature_graph.json": json.dumps(_feature_graph()).encode(),
        },
    )
    client = TestClient(create_app(settings))

    resp = client.post(f"/api/projects/{project_id}/brep-graph/build", json={})

    assert resp.status_code == 200
    data = resp.json()
    assert BREP_GRAPH_MEMBER in data["written_artifacts"]
    assert ENTITY_INDEX_MEMBER in data["written_artifacts"]
    assert BREP_DIGEST_MEMBER in data["written_artifacts"]
    with zipfile.ZipFile(pkg_path) as zf:
        assert BREP_GRAPH_MEMBER in zf.namelist()
        assert ENTITY_INDEX_MEMBER in zf.namelist()
        assert BREP_DIGEST_MEMBER in zf.namelist()

    get_resp = client.get(f"/api/projects/{project_id}/brep-graph")
    assert get_resp.status_code == 200
    assert get_resp.json()["entity_index"]["face_001"]["pointer"] == "@face:face_001"


def test_brep_graph_and_pick_face_build_on_demand_without_persisted_graph(tmp_path: Path) -> None:
    # Agent-built CAD writes topology + feature_graph but NOT the B-Rep graph.
    # GET brep-graph and pick-face must build it on demand (not 404), so the
    # viewer's face highlight + apply-load/support popup work on fresh geometry.
    settings = _make_settings(tmp_path)
    project_id, pkg_path = _make_project_with_package(
        settings,
        {
            "geometry/topology_map.json": json.dumps(_sample_topology()).encode(),
            "graph/feature_graph.json": json.dumps(_feature_graph()).encode(),
        },
    )
    client = TestClient(create_app(settings))

    # No persisted graph member exists yet.
    with zipfile.ZipFile(pkg_path) as zf:
        assert BREP_GRAPH_MEMBER not in zf.namelist()

    # GET resolves a graph on demand (feeds the highlight's brepSnapshot).
    get_resp = client.get(f"/api/projects/{project_id}/brep-graph")
    assert get_resp.status_code == 200
    assert get_resp.json()["entity_index"]["face_001"]["pointer"] == "@face:face_001"

    # pick-face resolves a face on demand (drives the apply-load/support popup).
    pick_resp = client.post(
        f"/api/projects/{project_id}/brep/pick-face",
        json={"x": 50, "y": 25, "z": 0},
    )
    assert pick_resp.status_code == 200
    assert pick_resp.json()["pointer"] == "@face:face_001"
