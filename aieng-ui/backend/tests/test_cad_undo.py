"""One-step undo/redo across runtime, HTTP and MCP."""
import asyncio
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import runtime, snapshots
from app.app_factory import create_app
from app.project_io import compute_topology_hash, get_project, require_project_package
from test_snapshots import _imported_snapshot, _make_project, _make_settings, _topology_bbox_x, recovery_project


@pytest.mark.parametrize("redo", [False, True])
def test_package_without_local_undo_record(recovery_project, redo):
    settings, pid, package = recovery_project
    before = package.read_bytes()
    reply = snapshots.undo(settings, pid, {"expected_revision_id": "0", "redo": redo})
    assert reply["code"] == "restore_failed"
    assert "previous .aieng" in reply["message"]
    assert "undo.json" not in reply["message"]
    assert package.read_bytes() == before


def test_parameter_roundtrip(tmp_path):
    pytest.importorskip("build123d")
    from app import agent_activity
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    pid = _make_project(settings, "Undo")
    built = execute_build123d_code(settings, pid, {
        "code": (
            "from build123d import *\nBODY_LENGTH = 120\nBODY_WIDTH = 80\nBODY_HEIGHT = 8\n"
            "body = Box(BODY_LENGTH, BODY_WIDTH, BODY_HEIGHT); body.label = 'base_plate'\n"
            "result = Compound(children=[body])\n"
        ),
        "thumbnail": False,
    })
    assert built["status"] == "ok", built
    feature = next(f for f in built["feature_graph"]["features"] if "length_mm" in (f.get("parameters") or {}))
    package = require_project_package(settings, pid)

    def geometry_id():
        with zipfile.ZipFile(package) as archive:
            return compute_topology_hash(json.loads(archive.read("geometry/topology_map.json")))

    original_id = geometry_id()

    def edit(length):
        edited = runtime.invoke_tool("cad.edit_parameter", {
            "project_id": pid, "featureId": feature["id"], "parameterName": "length_mm",
            "newValue": length, "thumbnail": False,
        })
        assert edited["status"] == "ok", edited
        with zipfile.ZipFile(package) as archive:
            return str(json.loads(archive.read("state/revalidation_status.json"))["current_geometry_revision"])

    revision = edit(200)
    edited_id = geometry_id()
    assert edited_id != original_id
    assert _topology_bbox_x(settings, pid) == pytest.approx(200, abs=0.1)
    assert snapshots.history_flags(settings, pid) == {"can_undo": True, "can_redo": False}
    updated = get_project(settings, pid)["updated_at"]

    def changes():
        return [e for e in agent_activity.recent(pid) if e["type"] == "project_changed"]

    prior = len(changes())
    url = f"/api/projects/{pid}/undo"
    undone = client.post(url, json={"expected_revision_id": revision}).json()
    assert undone["status"] == "ok" and undone["undone"] and undone["can_redo"]
    latest = client.get(f"/api/projects/{pid}/edit-diff").json()
    assert latest["available"] and latest["can_redo"] and not latest["can_undo"]
    assert latest["revision_id"] == latest["to_revision_id"] == undone["revision_id"]
    assert latest["from_revision_id"] == revision
    assert latest["geometry_id"] == latest["to_geometry_id"] == undone["geometry_id"]
    assert latest["facts"] == undone["change"]["facts"]
    assert undone["geometry_id"] == original_id and undone["revision_id"] == str(int(revision) + 1)
    assert undone["unbound"] == []
    assert _topology_bbox_x(settings, pid) == pytest.approx(120, abs=0.1)
    assert get_project(settings, pid)["updated_at"] > updated
    assert len(changes()) > prior
    prior = len(changes())
    saved = package.read_bytes()
    assert client.post(url, json={"expected_revision_id": revision}).json()["code"] == "revision_changed"
    assert package.read_bytes() == saved
    redone = runtime.invoke_tool("cad.undo", {
        "project_id": pid, "expected_revision_id": undone["revision_id"], "redo": True,
    })
    assert redone["status"] == "ok" and not redone["undone"] and redone["can_undo"]
    assert redone["geometry_id"] == edited_id and len(changes()) > prior
    assert _topology_bbox_x(settings, pid) == pytest.approx(200, abs=0.1)
    assert client.post(url, json={"expected_revision_id": redone["revision_id"]}).json()["undone"]
    revision = edit(150)
    assert not snapshots.history_flags(settings, pid)["can_redo"]
    assert client.post(url, json={"expected_revision_id": revision, "redo": True}).json()["status"] == "error"
    assert _topology_bbox_x(settings, pid) == pytest.approx(150, abs=0.1)


@pytest.fixture
def history(recovery_project):
    settings, pid, package = recovery_project
    before = snapshots.list_snapshots(settings, pid)["snapshots"][0]
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("state/revalidation_status.json", '{"current_geometry_revision": 5}')
    snapshots.record_undo(settings, pid, before)
    return settings, pid, package


def test_undo_retains_analysis_and_flags_faces(history):
    settings, pid, package = history
    with zipfile.ZipFile(package) as archive:
        evidence = {k: archive.read(k) for k in archive.namelist()
                    if k.startswith(("simulation/runs/", "results/", "simulation/setup.yaml"))}
    for rev, redo in [("5", False), ("6", True)]:
        result = snapshots.undo(settings, pid, {"expected_revision_id": rev, "redo": redo})
        assert result["status"] == "ok" and result["requires_revalidation"]
        if not redo:
            assert result["missing_face_ids"] == ["face_2"]
        with zipfile.ZipFile(package) as archive:
            assert {k: archive.read(k) for k in evidence} == evidence
            assert json.loads(archive.read("simulation/cae_mapping.json"))["stale"]
            state = json.loads(archive.read("state/revalidation_status.json"))
            assert state["triggering_tool"] == ("cad.redo" if redo else "cad.undo")


def test_unbound_names_only_affected_load_and_support(recovery_project):
    from app.cad_generation import _replace_member

    settings, pid, package = recovery_project
    snapshot = package.parent / "snapshots/snap_0001.aieng"
    for path, normal in [(snapshot, [-1, 0, 0]), (package, [1, 0, 0])]:
        faces = [
            {"type": "face", "id": "end", "surface_type": "plane", "normal": normal},
            {"type": "face", "id": "base", "surface_type": "plane", "normal": [0, 0, 1]},
        ]
        if path == package:
            faces.append({"type": "face", "id": "tip", "surface_type": "cylinder"})
        _replace_member(path, "geometry/topology_map.json", json.dumps({"entities": faces}).encode())
    _replace_member(package, "simulation/setup.yaml", b"""
loads: [{name: Thrust, target_face_ids: [tip]}]
boundary_conditions:
  - {id: clamp, target_feature: mounting}
  - {id: verified, target_face_ids: [base]}
""")
    mappings = [
        {"maps_to": {"cae_target_id": "mounting"}, "face_ids": ["end"],
         "face_signatures": {"end": {"surface_type": "plane", "normal": [1, 0, 0]}}},
        {"face_ids": ["tip", "base"], "face_signatures": {
            "tip": {"surface_type": "cylinder"}, "base": {"surface_type": "plane", "normal": [0, 0, 1]},
        }},
    ]
    _replace_member(package, "simulation/cae_mapping.json", json.dumps({"mappings": mappings}).encode())
    snapshots.record_undo(settings, pid, snapshots.list_snapshots(settings, pid)["snapshots"][0])
    undo = snapshots.undo(settings, pid, {"expected_revision_id": "0"})
    assert undo["missing_face_ids"] == ["tip"]
    assert [row["face_id"] for row in undo["face_character_mismatches"]] == ["end"]
    assert sorted(undo["unbound"]) == ["Thrust", "clamp"]
    redo = snapshots.undo(settings, pid, {"expected_revision_id": undo["revision_id"], "redo": True})
    assert redo["unbound"] == [] and redo["requires_revalidation"]


def test_unknown_setup_keeps_mapping_ids_and_revalidation(history):
    from app.cad_generation import _replace_member

    settings, pid, package = history
    _replace_member(package, "simulation/setup.yaml", b"loads: [")
    _replace_member(package, "simulation/cae_mapping.json", json.dumps({"mappings": [
        {"maps_to": {"feature_id": key}, "face_ids": ["face_2"]} for key in ["force", "fixture"]
    ]}).encode())
    result = snapshots.undo(settings, pid, {"expected_revision_id": "5"})
    assert result["unbound"] == ["force", "fixture"] and result["requires_revalidation"]


def test_refusals_preserve_current(history, monkeypatch):
    settings, pid, package = history
    original = package.read_bytes()
    for payload in [
        {}, {"expected_revision_id": "05"}, {"expected_revision_id": 5},
        {"expected_revision_id": "5", "redo": True}, {"expected_revision_id": "5", "redo": "false"},
        {"expected_revision_id": "5", "snapshot_id": "snap_0001"},
    ]:
        assert snapshots.undo(settings, pid, payload)["status"] == "error", payload
    assert snapshots.undo(settings, pid, {"expected_revision_id": "0"})["code"] == "revision_changed"
    monkeypatch.setattr(snapshots, "record_snapshot", lambda *args: None)
    assert snapshots.undo(settings, pid, {"expected_revision_id": "5"})["code"] == "cannot_save_current"
    (package.parent / "snapshots/snap_0001.aieng").write_bytes(original)
    assert not snapshots.history_flags(settings, pid)["can_undo"]
    assert snapshots.undo(settings, pid, {"expected_revision_id": "5"})["status"] == "error"
    assert package.read_bytes() == original


@pytest.mark.parametrize("graphless", [False, True])
def test_undo_to_step_at_revision_zero(recovery_project, monkeypatch, graphless):
    from app import agent_activity

    settings, pid, package = recovery_project
    if graphless:
        plate = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover/window_plate/A.aieng"
        (package.parent / "snapshots/snap_0001.aieng").write_bytes(plate.read_bytes())
        with zipfile.ZipFile(plate) as archive:
            step = archive.read("geometry/source.step")
            normalized = archive.read("geometry/normalized.step")
    else:
        step = normalized = _imported_snapshot(package, {})
    before = snapshots.list_snapshots(settings, pid)["snapshots"][0]
    snapshots.record_undo(settings, pid, before)
    events = []
    monkeypatch.setattr(agent_activity, "publish", events.append)
    result = snapshots.undo(settings, pid, {"expected_revision_id": "0"})
    assert result["status"] == "ok" and result["revision_id"] == "6"
    assert any(e["type"] == "project_changed" and e["project_id"] == pid for e in events)
    with zipfile.ZipFile(package) as archive:
        assert archive.read("geometry/source.step") == step
        assert archive.read("geometry/normalized.step") == normalized
        assert ("graph/feature_graph.json" not in archive.namelist()) == graphless
        assert "geometry/generated.step" not in archive.namelist()
    assert snapshots.history_flags(settings, pid)["can_redo"]
    result = snapshots.undo(settings, pid, {"expected_revision_id": "6", "redo": True})
    assert result["status"] == "ok"
    with zipfile.ZipFile(package) as archive:
        assert archive.read("geometry/source.py") == b"length = 2"
        assert json.loads(archive.read("graph/feature_graph.json"))["features"][0]["parameters"]["length"] == 2
        assert archive.read("simulation/runs/run_002/outputs/result.frd") == b"run_002"
    assert snapshots.history_flags(settings, pid)["can_undo"]


def test_changed_target_refused(history, monkeypatch):
    from app.project_io import save_project

    settings, pid, package = history
    original = package.read_bytes()
    record = snapshots.record_snapshot

    def switch_package(*args):
        backup = record(*args)
        save_project(settings, {**get_project(settings, pid), "aieng_file": "new.aieng"})
        return backup

    monkeypatch.setattr(snapshots, "record_snapshot", switch_package)
    assert snapshots.undo(settings, pid, {"expected_revision_id": "5"})["status"] == "error"
    assert package.read_bytes() == original and get_project(settings, pid)["aieng_file"] == "new.aieng"


def test_commit_failure_preserves_undo(history, monkeypatch):
    settings, pid, package = history
    original = package.read_bytes()
    replace = Path.replace

    def fail_commit(self, dest):
        if dest == package:
            raise OSError("cannot commit")
        return replace(self, dest)

    monkeypatch.setattr(Path, "replace", fail_commit)
    assert snapshots.undo(settings, pid, {"expected_revision_id": "5"})["status"] == "error"
    assert package.read_bytes() == original and snapshots.history_flags(settings, pid)["can_undo"]


def test_mcp_block_and_restore_approval(tmp_path, monkeypatch):
    from app import app_factory, mcp_server

    monkeypatch.setenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", "1")
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setattr(app_factory, "create_app", lambda: create_app(_make_settings(tmp_path)))
    server = mcp_server._build_mcp_server(compact_surface=False)
    info = {tool["name"]: tool for tool in runtime.registered_tools_info()}
    assert info["cad.restore_snapshot"]["requires_approval"]
    assert not info["cad.undo"]["requires_approval"] and not info["cad.undo"]["read_only"]
    result = asyncio.run(server.call_tool("cad_undo", {"project_id": "p1", "expected_revision_id": "0"}))
    assert "approval_blocked" in getattr(result, "content", result)[0].text


def test_imported_step_is_edited_from_the_package(tmp_path):
    b3d = pytest.importorskip("build123d")
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    pid = _make_project(settings, "Imported")
    step = tmp_path / "vendor.step"
    holes = [b3d.Pos(x, 0, 0) * b3d.Cylinder(3, 10) for x in (-30, 30)]
    b3d.export_step(b3d.Box(100, 40, 10) - holes, str(step))
    assert runtime.invoke_tool("aieng.convert", {"project_id": pid, "source_path": str(step)})["status"] != "error"
    step.unlink()
    package = require_project_package(settings, pid)

    def feature_graph():
        with zipfile.ZipFile(package) as archive:
            if "graph/feature_graph.json" in archive.namelist():
                return json.loads(archive.read("graph/feature_graph.json"))

    def diameters():
        with zipfile.ZipFile(package) as archive:
            topology = json.loads(archive.read("geometry/topology_map.json"))
        return sorted(round(2 * e["radius"], 3) for e in topology["entities"] if e.get("surface_type") == "cylinder")

    def build(code):
        out = runtime.invoke_tool("cad.execute_build123d", {
            "project_id": pid, "mode": "append", "code": code, "thumbnail": False,
        })
        assert out["status"] == "ok", out
        return out

    def step_history(action, expected):
        with zipfile.ZipFile(package) as archive:
            revision = json.loads(archive.read("state/revalidation_status.json"))["current_geometry_revision"]
        out = client.post(f"/api/projects/{pid}/undo", json={"expected_revision_id": str(revision), "redo": action == "redo"})
        assert out.status_code == 200, out.text
        assert diameters() == expected

    assert diameters() == [6, 6]
    imported_graph = feature_graph()
    assert runtime.invoke_tool("cad.get_source", {"project_id": pid})["has_base"] is True

    build("HOLE_DIAMETER = 8.0\nresult = previous_result - Pos(30, 0, 0) * Cylinder(HOLE_DIAMETER / 2, 10)\n"
          "result.label = 'bracket'\n")
    assert diameters() == [6, 8]
    edited_graph = feature_graph()
    assert edited_graph["features"] and edited_graph != imported_graph
    facts = client.get(f"/api/projects/{pid}/edit-diff").json()["facts"]
    assert [(f["kind"], f["count"], f["before"], f["after"]) for f in facts] == [("diameter", 1, 6.0, 8.0)]
    step_history("undo", [6, 6])
    assert feature_graph() == imported_graph
    step_history("redo", [6, 8])
    assert feature_graph() == edited_graph

    contract = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": pid})["parameters"][0]
    edited = runtime.invoke_tool("cad.edit_parameter", {
        "project_id": pid, "featureId": contract["featureId"], "parameterName": contract["parameterName"],
        "newValue": 9.0, "confirmScopeRisk": True, "thumbnail": False,
    })
    assert edited["status"] == "ok", edited
    assert diameters() == [6, 9]

    step_history("undo", [6, 8])
    # The restored edit still has the import it builds on.
    build("result = previous_result - Pos(-30, 0, 0) * Cylinder(5, 10)\n")
    assert diameters() == [8, 10]
