from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from app import action_selector
from app.app_factory import create_app
from app.config import Settings
from test_snapshots import recovery_project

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


def _make_project(settings: Settings, name: str, package: str | None) -> tuple[str, Path | None]:
    from app.main import default_project, project_dir, save_project

    project = save_project(settings, default_project(name))
    project_id = project["id"]
    pkg_path = None
    if package:
        pkg_path = project_dir(settings, project_id) / package
        project["aieng_file"] = package
        save_project(settings, project)
    return project_id, pkg_path


def test_external_import_discovery_lists_only_archived_inputs(tmp_path):
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "handoff", "part.aieng")
    with zipfile.ZipFile(package, "w") as out:
        out.writestr("manifest.json", "{}")
        out.writestr("simulation/external_study.json", '{"command":"untrusted"}')
        out.writestr("simulation/study.json", "{}")
    context = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})
    archived = context["package"]["external_import"]
    assert archived["scope"] == "original_import_only"
    assert archived["members"] == ["simulation/study.json", "simulation/external_study.json"]
    assert "untrusted" not in str(archived)
    assert context["claim_advancement"] == "none"


def test_multi_load_discovery_is_intent_only(tmp_path, monkeypatch):
    from app import cae_recipe, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "handoff", "part.aieng")
    member = "engineering_context/multi_load.json"
    load = dict(normal="+X", point_mm=[0, 0, 0], force_n=1, direction="-Z", component="Uz", limit_mm=1)
    draft = dict(material="untrusted", fix="left", mesh_size_mm=2, loads=[load, dict(load, normal="+Y")])
    data = json.dumps(dict(format="aieng.multi-load.v1", draft=draft, step_sha256="0"*64, properties_sha256="1"*64))

    def unexpected_preview(*args, **kwargs):
        raise AssertionError("Discovery must not prepare a preview")

    monkeypatch.setattr(cae_recipe, "_prepare", unexpected_preview)
    for content in (None, data, "{}", data + " " * 32768):
        with zipfile.ZipFile(package, "w") as out:
            out.writestr("manifest.json", "{}")
            out.writestr("geometry/topology_map.json", "{}")
            out.writestr("geometry/source.step", "unchecked")
            out.writestr("geometry/normalized.step", "unchecked")
            if content:
                out.writestr(member, content)
        original = package.read_bytes()
        context, summary = [runtime.invoke_tool(name, {"project_id": pid})
                            for name in ("aieng.agent_context", "aieng.inspect_package")]
        assert package.read_bytes() == original
        assert context["claim_advancement"] == "none"
        assert "saved_multi_load" not in context
        assert "pending_multi_load" not in context
        assert not context["design_targets"]["count"]
        assert not summary["cae"]["present"] and not summary["cae"]["results_available"]
        for result in (context, summary):
            if content is None:
                assert "inspection_plan" not in result["package"]
                continue
            plan = result["package"]["inspection_plan"]
            assert plan["member"] == member
            assert "untrusted" not in json.dumps(plan)
            if content == data:
                assert plan["status"] == "unverified"
                assert plan["next_action"] == {
                    "tool": "cae_preview_recipe", "read_only": True,
                    "arguments": {"project_id": pid, "imported": True, "solver_budget": 0},
                }
                focus = context["agent_brief"]["next_decision_focus"][0]
                assert "cae_preview_recipe" in focus and "solver_budget=0" in focus
                assert "can_undo" in plan["edit_guidance"] and plan["edit_guidance"] in focus
            else:
                assert plan["status"] == "invalid_or_unreadable"
                assert "next_action" not in plan
                assert "edit_guidance" not in plan


@pytest.mark.parametrize("case", ["generated", "normalized", "malformed", "duplicate_key", "oversize", "missing_source"])
def test_solved_multi_load_discovery_is_historical_only(recovery_project, case):
    from app import runtime

    settings, pid, package = recovery_project
    create_app(settings)
    args = {"project_id": pid}
    before = runtime.invoke_tool("aieng.agent_context", args)
    assert before["cae"]["simulation_run_summary"]["runs"]

    load = dict(normal="+X", point_mm=[3, 0, 0], force_n=10, direction="-Z", component="Uz", limit_mm=1)
    intent = dict(fix=dict(normal="-X", point_mm=[-3, 0, 0]), mesh_size_mm=2,
                  loads=[load, dict(load, normal="+Y", point_mm=[0, 4, 0])])
    if case == "normalized":
        intent["max_mass_g"] = 120
    draft = dict(intent, material="private-material")
    if case == "malformed":
        draft["fix"] = "untrusted-support"
    data = json.dumps(dict(format="aieng.multi-load.v1", draft=draft, step_sha256="0"*64, properties_sha256="1"*64))
    if case == "duplicate_key":
        data = '{"draft":{},' + data[1:]
    if case == "oversize":
        data += " " * 32768
    with zipfile.ZipFile(package, "a") as out:
        if case != "missing_source":
            out.writestr("geometry/source.step", "unchecked")
        if case == "normalized":
            out.writestr("geometry/normalized.step", "unchecked")
        out.writestr("engineering_context/multi_load.json", data)

    original = package.read_bytes()
    context = runtime.invoke_tool("aieng.agent_context", args)
    summary = runtime.invoke_tool("aieng.inspect_package", args)
    assert context["claim_advancement"] == "none"
    assert context["cae"] == before["cae"]
    assert not {"saved_multi_load", "pending_multi_load"}.intersection(context)
    preview = runtime.invoke_tool("cae.preview_recipe", dict(args, imported=True, solver_budget=0))
    assert preview["status"] == "blocked" and "minimal" in preview["message"]
    assert "token" not in preview
    assert package.read_bytes() == original
    for result in (context, summary):
        assert "private-material" not in json.dumps(result)
        assert "untrusted-support" not in json.dumps(result)
        plan = result["package"]["inspection_plan"]
        assert not {"next_action", "edit_guidance", "token"}.intersection(plan)
        if case in ("generated", "normalized"):
            assert plan["status"] == "embedded_unverified"
            assert plan["historical_intent"] == intent
        else:
            assert plan["status"] == "invalid_or_unreadable"
            assert "historical_intent" not in plan
    if case in ("generated", "normalized"):
        focus = " ".join(context["agent_brief"]["next_decision_focus"]).lower()
        assert all(term in focus for term in ("geometry", "material", "binding", "result"))
        assert "cae_preview_recipe" not in focus


def test_local_multi_load_discovery_is_separate_from_import(tmp_path, monkeypatch):
    from app import cae_recipe, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "local", "part.aieng")
    load = dict(normal="+X", point_mm=[0, 0, 0], force_n=1, direction="-Z", component="Uz", limit_mm=1)
    draft = dict(material="private-material", fix="left", mesh_size_mm=2, loads=[load, dict(load, normal="+Y")])
    with zipfile.ZipFile(package, "w") as out:
        out.writestr("manifest.json", "{}")
        out.writestr("geometry/topology_map.json", "{}")
        out.writestr("geometry/source.step", "unchecked")
        out.writestr("geometry/normalized.step", "unchecked")
        out.writestr("engineering_context/multi_load.json", json.dumps(dict(
            format="aieng.multi-load.v1", draft=draft, step_sha256="0"*64, properties_sha256="1"*64)))

    def forbidden(*args, **kwargs):
        raise AssertionError("Discovery must not prepare checks or read trial evidence")

    monkeypatch.setattr(cae_recipe, "_prepare", forbidden)
    monkeypatch.setattr(cae_recipe, "_previous_trial", forbidden)
    saved = package.parent / "static_recipe.json"
    record = dict(version=2, project_id=pid, bindings={"fix": {}}, draft=draft)
    record["intent_digest"] = cae_recipe._digest(record)
    pending = package.parent / "tested_recipe.json"
    pending.write_text("{")
    assert "pending_multi_load" not in runtime.invoke_tool("aieng.agent_context", {"project_id": pid})
    for path, state in ((pending, "pending"), (saved, "saved")):
        path.write_text(json.dumps(record))
        before = {p: p.read_bytes() for p in package.parent.iterdir() if p.is_file()}
        context = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})
        assert before == {p: p.read_bytes() for p in package.parent.iterdir() if p.is_file()}
        assert {"pending_multi_load", "saved_multi_load"}.intersection(context) == {f"{state}_multi_load"}
        hint = context[f"{state}_multi_load"]
        assert hint["status"] == "unverified" and "exclude" in hint["note"]
        assert hint["next_action"] == {"tool": "cae_preview_recipe", "read_only": True,
                                       "arguments": {"project_id": pid, "solver_budget": 0}}
        assert context["package"]["inspection_plan"]["next_action"]["arguments"]["imported"]
        focus = context["agent_brief"]["next_decision_focus"][0]
        assert state in focus and "cae_preview_recipe" in focus
        assert "solver_budget=0" in focus and "no draft or imported flag" in focus
        assert "private-material" not in json.dumps(context)
        assert context["claim_advancement"] == "none"
    for data in ("{", json.dumps(dict(record, intent_digest="wrong")), " " * (1024 * 1024) + json.dumps(record)):
        saved.write_text(data)
        context = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})
        assert "saved_multi_load" not in context and "pending_multi_load" not in context


def test_agent_context_brep_uses_current_topology_read_only(tmp_path: Path) -> None:
    from app import brep_graph, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "import", "part.aieng")
    assert package is not None
    topology = {"entities": [{"type": "face", "id": "F1"}, {"type": "edge", "id": "E1"}]}
    for cached in (False, True):
        with zipfile.ZipFile(package, "w") as out:
            out.writestr("manifest.json", "{}")
            out.writestr("geometry/source.step", "unchecked")
            out.writestr("geometry/normalized.step", "unchecked")
            out.writestr("geometry/topology_map.json", json.dumps(topology))
            if cached:
                out.writestr(brep_graph.BREP_GRAPH_MEMBER, '{"entities":{"faces":[],"edges":[]}}')
                out.writestr(brep_graph.BREP_DIGEST_MEMBER, "obsolete")
                out.writestr(brep_graph.ENTITY_INDEX_MEMBER, '{"obsolete":{}}')
        original = package.read_bytes()
        block = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})["brep_graph"]
        assert package.read_bytes() == original
        assert block["present"] is True
        assert (block["face_count"], block["edge_count"]) == (1, 1)
        assert "1 faces, 1 explicit edges" in block["digest"]
        assert "@face:F1" in block["digest"]
        assert block["pointer_syntax"]["edge"] == "@edge:<edge_id>"


@pytest.mark.parametrize("case", ["fresh", "single", "authored", "cae", "invalid", "saved"])
def test_step_solid_discovery(tmp_path, monkeypatch, case):
    from app import cad_acceptance, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, case, "part.aieng")
    count = 1 if case == "single" else 4
    topology = {
        "metadata": {"extraction_backend": "occ", "real_step_parsing": True},
        "entities": [{"type": "solid", "id": f"S{i}"} for i in range(count)],
    }
    with zipfile.ZipFile(package, "w") as out:
        out.writestr("manifest.json", "{}")
        out.writestr("geometry/source.step", "unchecked")
        out.writestr("geometry/normalized.step", "unchecked")
        out.writestr("geometry/topology_map.json", json.dumps(topology))
        # A normal STEP import records conversion status even without a CAE setup.
        out.writestr("validation/status.yaml", "solver_mesh_status: {solver_execution: not_run, mesh_generation: not_run}\n")
        if case == "authored":
            out.writestr("assembly/assembly_ir.json", '{"parts":[{},{}],"connections":[{}]}')
        if case == "cae":
            out.writestr("simulation/cae_mapping.json", '{"mappings":[{"face_ids":["F1"]}]}')
        if case in {"invalid", "saved"}:
            out.writestr(cad_acceptance.MEMBER, "{}")
        if case == "saved":
            monkeypatch.setattr(cad_acceptance, "inspect_acceptance", lambda reader: {
                "status": "unverified", "motion_id": "a" * 64, "guidance": "Use expected_motion_id",
            })

    original = package.read_bytes()
    context = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})
    assert package.read_bytes() == original
    assembly, brief = context["assembly"], context["agent_brief"]
    focus = brief["next_decision_focus"]
    assert context["cad"]["topology_references"]["solids"] == count
    if case == "single":
        assert assembly == {"present": False}
        assert "define material and FEA setup" in focus
    elif case == "authored":
        assert assembly["present"] and assembly["part_count"] == 2
        assert "Assembly IR: 2 part(s), 1 connection(s)" in brief["part_summary"]
    else:
        assert assembly["present"] is False and "part_count" not in assembly
        assert assembly["topology_solid_count"] == 4
        assert "4 solids" in brief["part_summary"] and "parts, mates or motion" in brief["part_summary"]
    if case == "fresh":
        assert all(term in focus[0] for term in (
            "read-only cad_validate_targets", "no_interference", "radial_fit_within", "starting pose only",
            "same ordered targets", "expected_acceptance_id", "top-level preview_motion", "continuous",
        ))
        assert "define material and FEA setup" not in focus
    elif case == "cae":
        assert "define material and FEA setup" in focus
    else:
        assert "preview_motion" not in json.dumps(brief)
        if case == "saved":
            assert "expected_motion_id" in brief["package_acceptance"]["guidance"]
        if case == "invalid":
            assert brief["package_acceptance"]["status"] == "invalid"


def test_agent_context_brep_unavailable_vs_empty(tmp_path: Path) -> None:
    from app import brep_graph, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "empty", "part.aieng")
    assert package is not None
    with zipfile.ZipFile(package, "w") as out:
        out.writestr("manifest.json", "{}")
        out.writestr(brep_graph.BREP_DIGEST_MEMBER, "obsolete")
    block = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})["brep_graph"]
    assert block["present"] is False
    assert block.get("face_count") is None and block.get("edge_count") is None
    assert block.get("digest") is None

    with zipfile.ZipFile(package, "a") as out:
        out.writestr(brep_graph.BREP_GRAPH_MEMBER, '{"entities":{"faces":[],"edges":[]}}')
    block = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})["brep_graph"]
    assert block["present"] is True
    assert (block["face_count"], block["edge_count"]) == (0, 0)
    assert "0 faces, 0 explicit edges" in block["digest"]


def _write_context_package(pkg: Path) -> None:
    fixture: dict[str, Any] = {
        "template_id": "cantilever_beam",
        "parameters": {
            "length_mm": 200.0,
            "width_mm": 20.0,
            "height_mm": 10.0,
            "material": "aluminum_6061_t6",
            "tip_load_N": 1200.0,
        },
        "geometry": {
            "geometry_kind": "cantilever_beam",
            "primitive": "rectangular_prism",
            "dimensions": {"length_mm": 200.0, "width_mm": 20.0, "height_mm": 10.0},
            "named_regions": [
                {"id": "fixed_root", "role": "fixed_support"},
                {"id": "tip_face", "role": "tip_load"},
            ],
            "material": {"id": "aluminum_6061_t6", "name": "Aluminum 6061-T6"},
        },
    }
    fea_setup = {
        "analysis_type": "linear_static",
        "material": {"name": "Aluminum 6061-T6"},
        "loads": [{"id": "tip_load", "region": "tip_face", "force_N": 1200.0}],
        "boundary_conditions": [{"id": "fixed_root", "region": "fixed_root", "type": "fixed"}],
    }
    targets = {
        "targets": [
            {
                "target_id": "stress_limit",
                "label": "Max stress",
                "metric": "max_von_mises_stress",
                "operator": "<=",
                "value": 150.0,
                "unit": "MPa",
            }
        ]
    }
    metrics = {
        "global_metrics": {
            "max_von_mises_stress": {"value": 172.5, "unit": "MPa", "source": "test"}
        },
        "load_cases": [],
    }

    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "agent-context-test"}))
        zf.writestr("geometry/template_cad_fixture.json", json.dumps(fixture))
        zf.writestr("task/fea_setup_draft.json", json.dumps(fea_setup))
        zf.writestr("task/design_targets.yaml", yaml.safe_dump(targets, sort_keys=False))
        zf.writestr("results/computed_metrics.json", json.dumps(metrics))


def test_cad_acceptance_discovery_is_project_local_and_read_only(tmp_path, monkeypatch):
    from app import cad_generation, runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "acceptance", "part.aieng")
    assert package is not None
    _write_context_package(package)
    sidecar = package.parent / "cad_brief.json"

    def forbidden(*args, **kwargs):
        raise AssertionError("Discovery must not check geometry")

    monkeypatch.setattr(cad_generation, "validate_targets", forbidden)

    def inspect():
        before = {p: p.read_bytes() for p in package.parent.rglob("*") if p.is_file()}
        context = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})
        assert before == {p: p.read_bytes() for p in package.parent.rglob("*") if p.is_file()}
        assert "private-" not in json.dumps(context)
        assert context["claim_advancement"] == "none"
        assert context["design_targets"]["count"] == 1
        assert context["agent_brief"]["target_status_summary"]["target_count"] == 1
        return context["agent_brief"]["cad_acceptance"]

    absent = inspect()
    assert absent["status"] == "absent" and absent["count"] == 0
    assert "not approval" in absent["guidance"]
    args = {"project_id": pid, "request": "private-request"}
    assert runtime.invoke_tool("cad.author_brief", args)["status"] == "ok"
    assert inspect() == dict(absent, status="empty")

    args.update(parts=[{"name": "private-part", "size_mm": [10, 20, 30]}], overall_size_mm=[10, 20, 30])
    assert runtime.invoke_tool("cad.author_brief", args)["status"] == "ok"
    saved = inspect()
    assert saved["scope"] == "project_local" and saved["status"] == "unverified"
    assert saved["count"] == 4
    assert all(term in saved["guidance"] for term in ("cad_get_brief", "cad_validate_targets", "only project_id"))

    brief = json.loads(sidecar.read_text(encoding="utf-8"))
    brief["warnings"] = ["dropped invalid validation_target: private-warning"]
    for data in (json.dumps(brief), '{"validation_targets":[{"kind":"private-invalid"}]}', "{"):
        sidecar.write_text(data, encoding="utf-8")
        blocked = inspect()
        assert blocked["status"] == "invalid" and "count" not in blocked
        assert "Do not rely" in blocked["guidance"] and "Confirm the original" in blocked["guidance"]


def test_agent_context_recovery_is_project_local_and_read_only(recovery_project) -> None:
    from app import snapshots
    from app.agent_context import build_agent_context

    settings, pid, package = recovery_project
    before = snapshots.list_snapshots(settings, pid)["snapshots"][0]
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("state/revalidation_status.json", '{"current_geometry_revision": 5}')
        archive.writestr("state/last_edit_diff.json", '{"regression_diff":{"verdict":"clean"}}')
    snapshots.record_undo(settings, pid, before)
    receiver, uploaded = _make_project(settings, "receiver", "copy.aieng")
    assert uploaded is not None
    uploaded.write_bytes(package.read_bytes())

    def files():
        return {p: p.read_bytes() if p.is_file() else None for p in settings.data_root.rglob("*")}

    def inspect(project_id):
        original = files()
        context = build_agent_context(settings, project_id)
        assert files() == original
        recovery = context["agent_brief"]["cad_recovery"]
        assert recovery["revision_id"] == context["revision_id"]
        assert recovery["scope"] == "project_local"
        assert "snapshot" not in json.dumps(recovery)
        return context, recovery

    _, undo = inspect(pid)
    assert undo["can_undo"] and not undo["can_redo"]
    assert undo["revision_id"] == "5" and "expected_revision_id" in undo["guidance"]
    copy, unavailable = inspect(receiver)
    assert copy["cad"]["last_edit"] and copy["cae"]["simulation_run_summary"]["runs"]
    assert unavailable["revision_id"] == "5"
    assert not unavailable["can_undo"] and not unavailable["can_redo"]
    assert "Do not attempt undo or redo" in unavailable["guidance"]
    assert "not restore points" in unavailable["guidance"]
    assert "original workbench project" in unavailable["guidance"]
    assert "owner to undo" in unavailable["guidance"]

    assert snapshots.undo(settings, pid, {"expected_revision_id": "5"})["status"] == "ok"
    restored, redo = inspect(pid)
    assert restored["edit_impact"]["stale"]
    assert redo["can_redo"] and not redo["can_undo"]
    assert redo["revision_id"] == "6" and "redo=true" in redo["guidance"]


def test_agent_context_endpoint_returns_cad_cae_understanding_package(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg = _make_project(settings, "agent-context", "p.aieng")
    assert pkg is not None
    _write_context_package(pkg)

    resp = client.get(f"/api/projects/{project_id}/agent-context")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["schema_version"] == "0.1"
    assert body["project_id"] == project_id
    assert body["claim_advancement"] == "none"
    assert body["package"]["exists"] is True
    assert body["cad"]["geometry_evidence_level"] == "metadata"
    assert body["cad"]["known_geometry"]["geometry_kind"] == "cantilever_beam"
    assert body["cae"]["fea_setup_draft"]["analysis_type"] == "linear_static"
    assert body["design_targets"]["count"] == 1
    assert body["computed_metrics"]["metrics_count"] == 1
    assert body["agent_brief"]["next_decision_focus"]
    assert any(action["id"] for action in body["available_actions"])
    assert all(action["execution_policy"]["candidate_only"] for action in body["available_actions"])


def test_agent_context_endpoint_handles_project_without_package(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, _pkg = _make_project(settings, "no-package", None)

    resp = client.get(f"/api/projects/{project_id}/agent-context")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["package"]["exists"] is False
    assert body["agent_brief"]["cad_recovery"] == {
        "scope": "project_local", "revision_id": None, "can_undo": False, "can_redo": False,
    }
    assert body["cad"]["status"] == "missing"
    assert body["design_targets"]["count"] == 0
    assert body["computed_metrics"]["metrics_count"] == 0
    assert "obtain real CAD geometry or live CAD snapshot" in body["agent_brief"]["next_decision_focus"]


def test_agent_context_is_registered_as_runtime_tool_and_executes(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg = _make_project(settings, "rt-context", "p.aieng")
    assert pkg is not None
    _write_context_package(pkg)

    tools_resp = client.get("/api/runtime/tools")
    assert tools_resp.status_code == 200
    tools = {tool["name"]: tool for tool in tools_resp.json()}
    assert "aieng.agent_context" in tools
    assert tools["aieng.agent_context"]["requires_approval"] is False

    run_resp = client.post(
        "/api/runtime/runs",
        json={"message": "read the agent context", "project_id": project_id},
    )
    assert run_resp.status_code == 200, run_resp.text
    run = run_resp.json()
    assert any(call["name"] == "aieng.agent_context" for call in run["tool_calls"])
    context_call = next(call for call in run["tool_calls"] if call["name"] == "aieng.agent_context")
    context_result = next(result for result in run["tool_results"] if result["id"] == context_call["id"])
    assert context_result["status"] == "success"
    assert context_result["output"]["agent_brief"]["next_decision_focus"]

