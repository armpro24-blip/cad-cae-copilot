"""One authorized parameter group is one native CAD revision."""
import asyncio
import json
import zipfile

import pytest

from app import app_factory, cad_generation, runtime, snapshots
from app.project_io import require_project_package
from test_parametric_edit_proposal import _find_parameter, _make_project, _make_settings

TOOL = "cad.edit_parameters"
EDITS = [
    {"parameterName": "PITCH_X", "newValue": 112},
    {"parameterName": "PITCH_Y", "newValue": 50},
    {"parameterName": "THICKNESS", "newValue": 16},
]


def test_whole_request_requires_approval(tmp_path, monkeypatch):
    from app import mcp_server
    from app.agent_autopilot.agentic_approval import scope_eligible

    create = app_factory.create_app
    monkeypatch.setattr(app_factory, "create_app", lambda settings=None: create(_make_settings(tmp_path)))
    monkeypatch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
    monkeypatch.setenv("AIENG_MCP_MANAGED_APPROVAL", "1")
    monkeypatch.delenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", raising=False)
    monkeypatch.setattr(mcp_server, "_BACKEND_URL", "")
    seen = []

    def deny(name, args, **kwargs):
        seen.append((name, args))
        return {"behavior": "deny"}

    monkeypatch.setattr(mcp_server, "_agentic_permission_decision", deny)
    server = mcp_server._build_mcp_server(compact_surface=True)
    args = {"project_id": "p1", "featureId": "plate", "expected_revision_id": "0", "edits": EDITS}
    assert not scope_eligible(TOOL, args, "p1")
    result = asyncio.run(server.call_tool("cad_edit_parameters", args))
    assert "approval_denied" in getattr(result, "content", result)[0].text
    assert seen == [(TOOL, args)]
    assert not runtime.registered_tool_metadata("cad.edit_parameter")["requires_approval"]


def test_group_round_trip_and_refusals(tmp_path, monkeypatch):
    pytest.importorskip("build123d")
    settings = _make_settings(tmp_path)
    app_factory.create_app(settings)
    pid = _make_project(settings, "plate")
    built = cad_generation.execute_build123d_code(settings, pid, {"thumbnail": False, "code": """
from build123d import *
PITCH_X = 100
PITCH_Y = 60
THICKNESS = 12
require(PITCH_X + PITCH_Y <= 165, "pitch sum")
with BuildPart() as bp:
    Box(140, 90, THICKNESS)
    with GridLocations(PITCH_X, PITCH_Y, 2, 2):
        Hole(radius=3)
plate = bp.part
plate.label = 'plate'
result = Compound(children=[plate])
"""})
    assert built["status"] == "ok", built
    fid, alias = _find_parameter(built["feature_graph"], "PITCH_X")
    assert alias != "PITCH_X"
    pkg = require_project_package(settings, pid)
    with zipfile.ZipFile(pkg, "a") as archive:
        archive.writestr("results/history.txt", "retained")

    def state():
        with zipfile.ZipFile(pkg) as archive:
            assert archive.read("results/history.txt") == b"retained"
            return tuple(archive.read(k) for k in (
                "geometry/source.py", "graph/feature_graph.json", "geometry/generated.step",
            ))

    def count():
        return snapshots.list_snapshots(settings, pid)["count"]

    start = state()
    initial_count = count()
    args = {"project_id": pid, "featureId": fid, "expected_revision_id": "0", "edits": EDITS}
    calls = []
    execute = cad_generation._execute_build123d_cached

    def track(settings, source, **kwargs):
        calls.append(source)
        return execute(settings, source, **kwargs)

    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", track)
    result = runtime.invoke_tool(TOOL, args)
    assert result["status"] == "ok", result
    assert len(calls) == 1
    assert result["revision_id"] == "1"
    assert result["can_undo"] is True
    assert "regression_diff" in result["affected_parts_basis"]
    assert result["affected_parts"] == ["plate"]
    assert [(e["cad_parameter_name"], e["previous_value"], e["new_value"]) for e in result["edits"]] == [
        ("PITCH_X", 100, 112), ("PITCH_Y", 60, 50), ("THICKNESS", 12, 16),
    ]
    assert count() == initial_count + 1
    with zipfile.ZipFile(pkg) as archive:
        audit = [json.loads(line) for line in archive.read("audit_log.jsonl").splitlines()]
    assert result["snapshot_id"]
    rows = [row for row in audit if row.get("snapshot_id") == result["snapshot_id"]]
    assert [{key: row[key] for key in result["edits"][0]} for row in rows] == result["edits"]
    final = state()
    assert final[2] != start[2]
    assert all(f"{e['cad_parameter_name']} = {e['new_value']}".encode() in final[0] for e in result["edits"])
    before = pkg.read_bytes()
    current = {**args, "expected_revision_id": "1"}
    for patch, code in [
        ({"expected_revision_id": "0"}, "stale_revision"),
        ({"expected_revision_id": None}, "invalid_request"),
        ({"proposal_id": "single"}, "invalid_request"),
        ({"parameterName": alias, "newValue": 111}, "invalid_request"),
        ({"edits": EDITS + [{"parameterName": alias, "newValue": 110}]}, "duplicate_parameter"),
        ({"edits": [EDITS[0], {"parameterName": "unknown", "newValue": 20}]}, "invalid_contract"),
        ({"edits": [EDITS[0], {"parameterName": "THICKNESS", "newValue": True}]}, "invalid_request"),
        ({"edits": [EDITS[0], {"parameterName": "THICKNESS", "newValue": -1}]}, "invalid_contract"),
        ({"featureId": "another_part"}, "scope_mismatch"),
    ]:
        rejected = runtime.invoke_tool(TOOL, {**current, **patch})
        assert rejected["code"] == code, rejected
    assert runtime.invoke_tool("cad.edit_parameter", {
        **current, "parameterName": alias, "newValue": 110,
    })["code"] == "invalid_request"
    assert len(calls) == 1
    failed = runtime.invoke_tool(TOOL, {**current, "edits": [
        {"parameterName": "PITCH_X", "newValue": 115}, {"parameterName": "PITCH_Y", "newValue": 55},
    ]})
    assert failed["code"] == "design_rule_violation", failed
    assert failed["design_rule"]["message"] == "pitch sum"
    assert [(e["cad_parameter_name"], e["new_value"]) for e in failed["edits"]] == [
        ("PITCH_X", 115), ("PITCH_Y", 55),
    ]
    assert not {"cad_parameter_name", "previous_value", "new_value"} & failed.keys()
    assert len(calls) == 2

    def fail_build(*args, **kwargs):
        raise RuntimeError("geometry failure")

    with monkeypatch.context() as patch:
        patch.setattr(cad_generation, "_execute_build123d_cached", fail_build)
        failed = runtime.invoke_tool(TOOL, current)
        assert failed["code"] == "execution_failed"
        assert "geometry failure" in failed["message"] and "112" not in failed["message"]
        assert len(failed["edits"]) == 3 and "cad_parameter_name" not in failed
    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "record_snapshot", lambda *args: None)
        assert runtime.invoke_tool(TOOL, current)["code"] == "snapshot_failed"
    assert pkg.read_bytes() == before and count() == initial_count + 1
    for revision, redo, expected in [("1", False, start), ("2", True, final)]:
        restored = runtime.invoke_tool("cad.undo", {
            "project_id": pid, "expected_revision_id": revision, "redo": redo,
        })
        assert restored["status"] == "ok", restored
        assert state() == expected

    # A same-path package replacement during the build also invalidates the approval.
    def replace_package(*args, **kwargs):
        rebuilt = execute(*args, **kwargs)
        replacement = pkg.with_suffix(".replacement")
        replacement.write_bytes(pkg.read_bytes())
        replacement.replace(pkg)
        return rebuilt

    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", replace_package)
    before = pkg.read_bytes()
    rejected = runtime.invoke_tool(TOOL, {**args, "expected_revision_id": "3"})
    assert rejected["code"] == "stale_revision"
    assert pkg.read_bytes() == before

    # A writable snapshot directory cannot make incomplete CAD recoverable.
    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", execute)
    with zipfile.ZipFile(pkg) as archive:
        members = {k: archive.read(k) for k in archive.namelist() if k != "geometry/generated.step"}
    with zipfile.ZipFile(pkg, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    before = pkg.read_bytes()
    snapshots_before = count()
    rejected = runtime.invoke_tool(TOOL, {**args, "expected_revision_id": "3"})
    assert rejected["code"] == "snapshot_failed"
    assert pkg.read_bytes() == before and count() == snapshots_before

    # Corrupted metadata cannot be treated as a fresh model at revision zero.
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("state/revalidation_status.json", '{"current_geometry_revision": false}')
    before = pkg.read_bytes()
    assert runtime.invoke_tool(TOOL, args)["code"] == "stale_revision"
    assert pkg.read_bytes() == before


def test_shared_group_requires_explicit_scope_confirmation(tmp_path, monkeypatch):
    pytest.importorskip("build123d")
    settings = _make_settings(tmp_path)
    app_factory.create_app(settings)
    pid = _make_project(settings, "shared")
    built = cad_generation.execute_build123d_code(settings, pid, {"thumbnail": False, "code": """
from build123d import *
BODY_LENGTH = 100
BODY_WIDTH = 60
a = Box(BODY_LENGTH, BODY_WIDTH, 8); a.label = 'base'
b = Box(BODY_LENGTH, BODY_WIDTH, 4).translate((0, 0, 20)); b.label = 'lid'
result = Compound(children=[a, b])
"""})
    assert built["status"] == "ok", built
    fid, _ = _find_parameter(built["feature_graph"], "BODY_LENGTH")
    args = {"project_id": pid, "featureId": fid, "expected_revision_id": "0", "edits": [
        {"parameterName": "BODY_LENGTH", "newValue": 120},
        {"parameterName": "BODY_WIDTH", "newValue": 55},
    ]}
    assert runtime.invoke_tool(TOOL, args)["code"] == "scope_risk_confirmation_required"
    assert runtime.invoke_tool(TOOL, {**args, "confirmScopeRisk": "false"})["code"] == "invalid_request"
    # Native history binding is best-effort after commit.
    monkeypatch.setattr(cad_generation, "record_undo", lambda *args: None)
    result = runtime.invoke_tool(TOOL, {**args, "confirmScopeRisk": True})
    assert result["can_undo"] is False
    assert result["status"] == "ok", result
    assert result["affected_parts"] == ["base", "lid"]
