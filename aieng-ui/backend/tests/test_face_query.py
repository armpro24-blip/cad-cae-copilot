import json
from zipfile import ZipFile

import pytest

from app import runtime
from app.app_factory import create_app
from app.project_io import REVALIDATION_STATUS_PATH, compute_topology_hash
from test_agent_context import _make_project, _make_settings


@pytest.fixture
def project(tmp_path):
    settings = _make_settings(tmp_path)
    create_app(settings)
    return _make_project(settings, "faces", "part.aieng")


def _write(package, topology, revision=3):
    with ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", "{}")
        if topology is not None:
            archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr(REVALIDATION_STATUS_PATH, json.dumps({"current_geometry_revision": revision}))


def _inspect(pid, **args):
    return runtime.invoke_tool("aieng.inspect_package", {"project_id": pid, **args})


def test_face_pages_and_summary(project):
    pid, package = project
    metadata = dict(extraction_backend="mock", extraction_mode="mock_generated", real_step_parsing=False)
    cylinder = dict(id="c1", body_id="a", surface_type="cylinder", area=30, radius=2,
                    bounding_box=[0, 0, 1, 4, 4, 6], axis=[0, 0, 1], axis_point=[2, 2, -10],
                    cylinder_facing="inward", sweep_radians=3.0)
    plane = dict(id="p", surface_type="plane", center=[1, 2, 3], normal=[0, 0, 1])
    topology = {"metadata": dict(metadata, unrelated="ignored"), "entities": [
        dict(cylinder, type="edge"), dict(plane, type="face"), dict(cylinder, type="face", body_id="b", id="b1"),
        dict(cylinder, type="face", edge_ids=["e"], adjacent_face_ids=["p"]),
        dict(type="face", id="unclassified", body_id="a"), dict(type="face", id="unknown", surface_type="unknown"),
        dict(cylinder, type="face", id="c2"),
    ]}
    _write(package, topology)
    original = package.read_bytes()
    query = dict(body_id="a", surface_type="cylinder", limit=1)
    expected = dict(geometry_id=compute_topology_hash(topology), revision_id="3", provenance=metadata,
                    unknown_surface_count=1, total=2)
    assert _inspect(pid, face_query=query) == dict(expected, next_offset=1, faces=[cylinder])
    assert _inspect(pid, face_query=dict(query, offset=1)) == dict(
        expected, next_offset=None, faces=[dict(cylinder, id="c2")])
    all_faces = _inspect(pid, face_query={})
    assert all_faces["total"] == 6 and all_faces["unknown_surface_count"] == 2
    assert all_faces["faces"][0] == plane
    assert _inspect(pid, face_query={"surface_type": "Cylinder"})["total"] == 0
    summary = _inspect(pid)
    assert summary["project"]["id"] == pid and "cae" in summary and "faces" not in summary
    assert package.read_bytes() == original


def test_page_limits_and_changed_snapshot(project):
    pid, package = project
    topology = {"entities": [dict(type="face", id=str(i)) for i in range(101)]}
    _write(package, topology)
    page = _inspect(pid, face_query={})
    assert len(page["faces"]) == page["next_offset"] == 50
    assert page["provenance"]["real_step_parsing"] is None
    assert len(_inspect(pid, face_query={"limit": 100})["faces"]) == 100
    topology["entities"].pop()
    _write(package, topology, revision=4)
    end = _inspect(pid, face_query={"offset": 100})
    assert end["total"] == 100 and not end["faces"] and end["next_offset"] is None
    assert end["geometry_id"] != page["geometry_id"] and end["revision_id"] == "4"


def test_invalid_queries_and_missing_data(project):
    pid, package = project
    for query in (None, [], False, {"path": "file"}, {"body_id": " "}, {"surface_type": ""},
                  {"body_id": None}, {"surface_type": 1}, {"offset": -1}, {"offset": False},
                  {"limit": True}, {"limit": 0}, {"limit": 101}, {"limit": 1.0}, {"offset": "0"}):
        error = _inspect(pid, face_query=query)
        assert error["status"] == "error" and "face_query" in error["message"], query
    assert _inspect(pid, face_query={})["status"] == "error"
    for topology, revision in [(None, 0), ({"entities": {}}, 0), ({"entities": []}, True)]:
        _write(package, topology, revision)
        assert _inspect(pid, face_query={})["status"] == "error"
