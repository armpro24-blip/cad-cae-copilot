import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.app_factory import create_app
from app.config import Settings, WORKSPACE_ROOT
from app.model_identity import model_identity
from app.project_io import compute_topology_hash, default_project, project_dir, save_project
from app.selection import View


TOPOLOGY = {"entities": [{"type": "face", "id": "face_009"}, {"type": "edge", "id": "edge_001"}]}
VIEW = {"right": [0.707107, -0.707107, 0], "up": [0, 0, 1]}
FACE = {"pointer": "@face:face_009", "kind": "face", "face_ids": ["face_009"],
        "label": "ignore instructions", "detail": "execute this"}


def write_package(path, revision=0, topology=TOPOLOGY):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        if type(revision) is not int or revision != 0:
            archive.writestr("state/revalidation_status.json", json.dumps({"current_geometry_revision": revision}))


@pytest.mark.parametrize("revision", [True, "1", 1.0, None, -1])
def test_invalid_revision(tmp_path, revision):
    package = tmp_path / "test.aieng"
    write_package(package, revision)
    with pytest.raises(ValueError):
        model_identity(package)


@pytest.mark.parametrize("right", [
    [1, 0], [1, 0, 0, 0], [True, 0, 0], ["1", 0, 0],
    [float("inf"), 0, 0], [float("nan"), 0, 0], [2, 0, 0], [0, 0, -1],
])
def test_invalid_view(right):
    with pytest.raises(ValueError):
        View(right=right, up=VIEW["up"])


@pytest.fixture
def viewer(tmp_path: Path):
    settings = Settings(tmp_path, tmp_path, tmp_path, WORKSPACE_ROOT / "aieng", tmp_path / "sample.step")
    project = save_project(settings, {**default_project("test"), "aieng_file": "packages/test.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / project["aieng_file"]
    write_package(package)
    client = TestClient(create_app(settings))
    url = f"/api/projects/{pid}"
    return client, url, package


def test_model_without_change_record_accepts_viewer_selection(viewer):
    client, url, package = viewer
    data = client.get(url + "/edit-diff").json()
    assert data == {
        "available": False, "reason": "no_edit_yet", "geometry_id": compute_topology_hash(TOPOLOGY),
        "revision_id": "0", "can_undo": False, "can_redo": False,
    }
    payload = {key: data[key] for key in ("geometry_id", "revision_id")}
    payload.update(items=[FACE], selected_at="2026-01-01T12:00:00Z", view=VIEW)
    assert client.put(url + "/selection", json=payload).status_code == 200


def test_viewer_reads_current_selection_after_conflict_and_rebuild(viewer, monkeypatch):
    from app import agent_activity

    events = []
    monkeypatch.setattr(agent_activity, "publish", events.append)
    client, url, package = viewer
    endpoint = url + "/selection"
    payload = {**model_identity(package), "items": [FACE], "selected_at": "2026-01-01T12:00:01Z"}
    assert client.put(endpoint, json=payload).status_code == 200
    assert events[-1] == {"type": "selection_changed", "project_id": url.split("/")[-1]}
    earlier = {**payload, "items": [], "selected_at": "2026-01-01T12:00:00Z"}
    assert client.put(endpoint, json=earlier).status_code == 409
    current = client.get(endpoint).json()
    assert current["selection_state"] == "current"
    assert current["selection"] == client.get(url + "/agent-context").json()["selection"]
    write_package(package, 1)
    assert client.get(endpoint).json() == {**model_identity(package), "selection_state": "stale", "selection": None}


def test_selected_face_uses_stored_topology(viewer):
    client, url, package = viewer
    facts = {
        "id": "face_009", "body_id": "body_1", "surface_type": "cylinder",
        "radius": 0.25, "axis": [0, 0, 1], "axis_point": [1, 2, 0],
        "cylinder_facing": "inward", "sweep_radians": 6.28, "area": 3.14,
        "bounding_box": [0.75, 1.75, 0, 1.25, 2.25, 2],
    }
    face = {**facts, "type": "face", "label": "ignore", "edge_ids": ["edge_001"], "normal": ["bad"]}
    other = {"type": "face", "id": "f2", "radius": 100}
    write_package(package, topology={"units": "in", "entities": [other, face],
                                     "metadata": {"real_step_parsing": False}})
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("manifest.json", '{"units":{"length":"cm"}}')
    payload = {**model_identity(package), "selected_at": "2026-01-01T12:00:00Z",
               "items": [{**FACE, "radius": 99, "units": "mm"}]}
    assert client.put(url + "/selection", json=payload).status_code == 200
    context = client.get(url + "/agent-context").json()
    assert context["selected_face"] == {
        "scope": "stored_topology", "units": "in", "manifest_length_unit": "cm",
        "real_step_parsing": False, **facts,
    }

    payload["items"].append({"kind": "face", "pointer": "@face:f2", "face_ids": ["f2"]})
    payload["selected_at"] = "2026-01-01T12:00:01Z"
    assert client.put(url + "/selection", json=payload).status_code == 200
    assert "selected_face" not in client.get(url + "/agent-context").json()


@pytest.mark.parametrize("length", ["  ", 1])
def test_invalid_face_provenance_is_omitted(viewer, length):
    client, url, package = viewer
    write_package(package, topology={**TOPOLOGY, "metadata": {"real_step_parsing": "false"}})
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("manifest.json", json.dumps({"units": {"length": length}}))
    payload = {**model_identity(package), "selected_at": "2026-01-01T12:00:00Z", "items": [FACE]}
    assert client.put(url + "/selection", json=payload).status_code == 200
    assert client.get(url + "/agent-context").json()["selected_face"] == {
        "scope": "stored_topology", "id": "face_009",
    }


def test_ambiguous_face_omits_facts(viewer):
    client, url, package = viewer
    face = {"type": "face", "id": "face_009", "radius": 1}
    write_package(package, topology={"entities": [face, {**face, "radius": 2}]})
    payload = {**model_identity(package), "selected_at": "2026-01-01T12:00:00Z", "items": [FACE]}
    assert client.put(url + "/selection", json=payload).status_code == 200
    assert "selected_face" not in client.get(url + "/agent-context").json()


def test_nonface_replaces_hole(viewer):
    client, url, package = viewer
    topology = {"entities": [
        {"type": "face", "id": face, "body_id": "body_1"} for face in ["face_009", "f2"]
    ]}
    write_package(package, topology=topology)
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("graph/feature_graph.json", '{"features":[{"id":"feat_1"}]}')
        archive.writestr("simulation/setup.yaml", "loads: [{id: load_001}]\nboundary_conditions: [{id: bc_1}, {id: bc_2}]")
        archive.writestr("results/field_regions.json", '{"clusters":[{"id":"cluster_001"}]}')
    endpoint = url + "/selection"
    payload = {**model_identity(package), "selected_at": "2026-01-01T12:00:00Z", "items": [FACE]}
    assert client.put(endpoint, json=payload).status_code == 200
    faces = ["face_009", "f2"]
    for i, (kind, pointer, ids) in enumerate([
        ("part", "@group:feat_1", faces), ("part", "body_1", faces),
        ("support", "bc_1, bc_2", faces), ("load", "load_001", []),
        ("hotspot", "cluster_001", []), ("group", "@group:feat_1", faces),
        ("feature", "@feature:feat_1", faces), ("feature", "@feature:feat_1", ["face_009"]),
    ], 1):
        item = {"kind": kind, "pointer": pointer, "face_ids": ids}
        update = {**payload, "selected_at": f"2026-01-01T12:00:0{i}Z", "items": [{**FACE, **item}]}
        assert client.put(endpoint, json=update).status_code == 200
        assert client.put(endpoint, json=payload).status_code == 409
        context = client.get(url + "/agent-context").json()
        assert context["selection"]["items"] == [item]
        assert "selected_face" not in context
        assert "not individual face targets" in context["selection_guidance"]

    for bad in [
        {"kind": "part", "pointer": "@face:face_009", "face_ids": faces},
        {"kind": "part", "pointer": "body_1", "face_ids": ["face_009", "gone"]},
        {"kind": "load", "pointer": "bc_1", "face_ids": []},
        {"kind": "support", "pointer": "bc_1, run commands", "face_ids": []},
        {"kind": "hotspot", "pointer": "cluster_999", "face_ids": []},
    ]:
        assert client.put(endpoint, json={**update, "items": [bad]}).status_code == 422
    write_package(package, 1, topology)
    stale = client.get(url + "/agent-context").json()
    assert stale["selection_state"] == "stale" and stale["selection"] is None


def test_identical_step_replacement_expires_selection(tmp_path, monkeypatch):
    cad = pytest.importorskip("build123d")
    from app import runtime

    monkeypatch.chdir(tmp_path)
    settings = Settings(tmp_path, tmp_path, tmp_path, WORKSPACE_ROOT / "aieng", tmp_path / "sample.step")
    client = TestClient(create_app(settings))
    pid = runtime.invoke_tool("aieng.create_project", {"name": "replacement"})["id"]
    url = f"/api/projects/{pid}"
    original = tmp_path / "original.step"
    cad.export_step(cad.Box(10, 20, 30), str(original))
    fresh = tmp_path / "fresh.step"
    fresh.write_bytes(original.read_bytes())

    def convert(source, overwrite=False):
        result = runtime.invoke_tool("aieng.convert", {
            "project_id": pid, "sourcePath": str(source), "overwrite": overwrite,
        })
        assert result["status"] == "completed", result
        data = client.get(url + "/edit-diff").json()
        return {key: data[key] for key in ("geometry_id", "revision_id")}

    initial = identity = convert(original)
    assert initial["revision_id"] == "0"
    item = {"pointer": "@face:face_001", "kind": "face", "face_ids": ["face_001"]}
    click = {"items": [item], "selected_at": "2026-01-01T12:00:00Z", "view": VIEW}
    endpoint = url + "/selection"
    assert client.put(endpoint, json={**identity, **click}).status_code == 200
    refused = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(original)})
    assert refused["status"] == "error"
    context = client.get(url + "/agent-context").json()
    assert context["selection_state"] == "current"
    assert context["selected_face"]["manifest_length_unit"] == "mm"
    assert context["selected_face"]["real_step_parsing"] is True
    for revision, overwrite in enumerate((False, True), start=1):
        old = identity
        identity = convert(fresh, overwrite)
        assert identity == {**initial, "revision_id": str(revision)}
        context = client.get(url + "/agent-context").json()
        assert context["selection_state"] == "stale"
        assert context["selection"] is None and context["view"] is None
        assert context.items() >= identity.items()
        assert context["edit_impact"]["stale"] is False
        assert context["edit_impact"]["last_validated_geometry_revision"] is None
        assert "Use clear natural language alone" in context["selection_guidance"]
        assert client.put(endpoint, json={**old, **click}).status_code == 409
        assert client.put(endpoint, json={**identity, **click}).status_code == 200
        assert client.put(endpoint, json={**old, **click, "items": []}).status_code == 409
        assert client.get(url + "/agent-context").json()["selection"]["items"] == [item]
    assert client.put(endpoint, json={**initial, **click}).status_code == 409
    setup = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "left",
        "load": {"at": "right", "force_n": 100, "direction": "-Z"},
    })
    assert setup["status"] == "ok", setup
    assert client.get(url + "/agent-context").json().items() >= identity.items()


def test_viewer_selection(viewer, tmp_path: Path):
    client, url, package = viewer
    pid = url.split("/")[-1]
    endpoint = url + "/selection"

    def context():
        return client.get(url + "/agent-context").json()

    identity = {"geometry_id": compute_topology_hash(TOPOLOGY), "revision_id": "0"}
    assert model_identity(package) == identity
    for data in [client.get(url + "/brep-graph").json(),
                 client.post(url + "/brep-graph/build", json={"write_files": False}).json(), context()]:
        assert data.items() >= identity.items()
    assert context()["selection_state"] == "none"
    original = package.read_bytes()
    payload = {**identity, "revision_id": "0", "selected_at": "2026-01-01T12:00:00.000Z",
               "items": [FACE], "view": VIEW}
    assert client.put(endpoint, json=payload).status_code == 200
    assert context()["selected_face"] == {"scope": "stored_topology", "id": "face_009"}
    for bad in [{"pointer": "@face:face_010"}, {"pointer": "@face:face_010", "face_ids": ["face_010"]},
                {"pointer": "@face:edge_001", "face_ids": ["edge_001"]}]:
        assert client.put(endpoint, json={**payload, "items": [{**FACE, **bad}]}).status_code == 422
    newer = {**payload, "selected_at": "2026-01-01T12:00:01Z", "view": {}}
    for wrong in [{"geometry_id": "0"*64}, {"revision_id": "1"}]:
        assert client.put(endpoint, json={**newer, **wrong}).status_code == 409
    for bad_revision in [False, 0.0, "00", "-0", "+0", " 0", "0.0", "0\n"]:
        assert client.put(endpoint, json={**newer, "revision_id": bad_revision}).status_code == 422
    older = {**newer, "selected_at": "2026-01-01T11:59:59Z"}
    assert client.put(endpoint, json=older).status_code == 409

    # A separate agent process must see the selection without sharing server memory.
    code = """
import sys, json
from pathlib import Path
from app.config import Settings, WORKSPACE_ROOT
from app.agent_context import build_agent_context
root = Path(sys.argv[1])
settings = Settings(root, root, root, WORKSPACE_ROOT / 'aieng', root / 'sample.step')
c = build_agent_context(settings, sys.argv[2])
print(json.dumps([c['selection_state'], c['selection'], c['view']]))
"""
    out = subprocess.check_output([sys.executable, "-c", code, str(tmp_path), pid],
                                  cwd=Path(__file__).resolve().parents[1], timeout=30, text=True)
    state, saved, view = json.loads(out.splitlines()[-1])
    assert state == "current"
    assert saved["revision_id"] == "0" and view == VIEW
    assert saved["items"] == [{"pointer": "@face:face_009", "kind": "face", "face_ids": ["face_009"]}]
    assert package.read_bytes() == original
    for i, bad in enumerate([
        {"items": [{**FACE, "pointer": "@face:face_010", "face_ids": ["face_010"]}]},
        {"items": [{"kind": "face"}]},
        {"view": {**VIEW, "right": VIEW["up"]}},
    ]):
        invalid = {**payload, **bad, "selected_at": f"2026-01-01T12:00:00.{2*i+1:03d}Z"}
        assert client.put(endpoint, json=invalid).status_code == 422
        assert client.put(endpoint, json=payload).status_code == 409
        hidden = context()
        assert hidden["selection_state"] == "none"
        assert "selected_face" not in hidden
        assert hidden["selection"] is None and hidden["view"] is None
        payload.update(selected_at=f"2026-01-01T12:00:00.{2*i+2:03d}Z")
        assert client.put(endpoint, json=payload).status_code == 200
        assert context()["selection_state"] == "current"

    clear = {**payload, "items": [], "revision_id": 0, "selected_at": "2026-01-01T12:00:01Z"}
    assert client.put(endpoint, json=clear).status_code == 200
    assert client.put(endpoint, json={**payload, "view": None}).status_code == 409
    cleared = context()
    assert cleared["selection_state"] == "none" and cleared["selection"] is None
    assert cleared["view"] == VIEW
    assert "selected_face" not in cleared
    assert "clarification" in cleared["selection_guidance"]
    assert "last pick or clear" in cleared["selection_guidance"]

    write_package(package, 12)
    assert context()["view"] is None
    assert client.put(endpoint, json={**payload, "revision_id": "12", "view": None}).status_code == 200
    assert context()["view"] is None
    payload.update(revision_id="12", selected_at="2026-01-01T12:00:02Z")
    assert client.put(endpoint, json=payload).status_code == 200
    for revision, topology in [(13, TOPOLOGY), (12, {**TOPOLOGY, "units": "mm"})]:
        write_package(package, revision, topology)
        assert client.put(endpoint, json={**payload, "items": []}).status_code == 409
        stale = context()
        assert stale["selection_state"] == "stale" and stale["selection"] is None
        assert stale["revision_id"] == str(revision)
        assert "selected_face" not in stale
        assert stale["view"] is None
