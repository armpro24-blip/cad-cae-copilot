"""Run-local geometry provenance through mesh persistence, synthesis and assembly."""
import json
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest

from aieng.simulation import deck_generator as dg
from app import simulation_runner as sr

STEP = "geometry/normalized.step"
MESH = sr.CANONICAL_MESH_INP_PATH


@pytest.fixture
def package(tmp_path: Path, monkeypatch) -> Path:
    def mesh(step_path, work, size, **kwargs):
        kwargs["quality_out"].update(inverted_element_count=0, min_scaled_jacobian=1.0, element_count=1)
        out = work / "mesh.inp"
        out.write_bytes(
            f"*Heading\r\n {out}\r\n".encode() + b"** " + step_path.read_bytes() +
            b"*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n*ELEMENT,TYPE=C3D4\n1,1,2,3,4\n"
        )
        return out

    monkeypatch.setattr(sr, "_gmsh_available", lambda: True)
    monkeypatch.setattr(sr, "_mesh_with_gmsh", mesh)
    pkg = tmp_path / "model.aieng"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("manifest.json", "{}")
        z.writestr(STEP, b"first\r\n")
        z.writestr("geometry/source.step", b"unselected")
        z.writestr(dg.PARSED_MATERIALS_PATH, json.dumps({"materials": [
            {"name": "steel", "elastic": {"youngs_modulus": 200000, "poisson_ratio": 0.3}}
        ]}))
        z.writestr(dg.PARSED_BCS_PATH, json.dumps({"boundary_conditions": [
            {"id": "bc", "target": "1", "dof_start": 1, "dof_end": 3, "value": 0}
        ]}))
        z.writestr(dg.PARSED_LOADS_PATH, json.dumps({"loads": [
            {"id": "tip", "target": "4", "dof": 3, "value": -50}
        ]}))
    _synthesize(pkg)
    return pkg


def _synthesize(pkg):
    assert sr.generate_mesh_for_package(pkg, mesh_size_mm=1, element_order=1)["status"] == "success"
    assert sr.ensure_source_deck_from_mesh(pkg)["created"]


@pytest.mark.parametrize("replacement", [None, b"C3D10", b"1,1,3,2,4"])
def test_staged_mesh_reuse(package, replacement, monkeypatch):
    from unittest.mock import patch
    from app import runtime, runtime_tool_registry
    from app.main import create_app
    from _api_support import _make_patch_settings

    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (["fake"], "stub"))
    monkeypatch.setattr(runtime_tool_registry, "_resolve_ccx_cmd", lambda: ["fake"])
    create_app(_make_patch_settings(package.parent))
    sr._write_members_to_package(package, {
        dg.SOLVER_SETTINGS_PATH: b'{"analysis_type":"static"}',
        "geometry/topology_map.json": b'{"entities":[{"type":"face","id":"1"},{"type":"face","id":"4"}]}',
    })
    sr.ensure_source_deck_from_mesh(package)
    dg.generate_solver_input_package(package, run_id="baseline")
    archived = sr._read_member(package, "simulation/runs/baseline/solver_input.inp")
    assert archived
    if replacement:
        source = sr._read_member(package, dg.SOURCE_DECK_PATH)
        old = b"C3D4" if replacement == b"C3D10" else b"1,1,2,3,4"
        assert old in source
        sr._write_members_to_package(package, {dg.SOURCE_DECK_PATH: source.replace(old, replacement)})
    result = runtime.invoke_tool("cae.generate_solver_input", {"package_path": str(package)})
    assert sr._read_member(package, "simulation/runs/baseline/solver_input.inp") == archived
    selected = {"package_path": str(package), "run_id": "run_001",
                "input_deck_path": "simulation/runs/run_001/solver_input.inp"}
    plan = runtime.invoke_tool("cae.prepare_solver_run", selected)
    if replacement:
        assert not result["ok"] and result["code"] == "mesh_validation_failed", result
        assert "connectivity" in result["message"] and not result["solver_execution_performed"]
        with patch("subprocess.run", side_effect=AssertionError("unexpected solver launch")) as launch:
            refusal = runtime.invoke_tool("cae.run_solver", selected)
            assert (plan["ready_to_run"], launch.call_count) == (False, 0)
        assert refusal["code"] == "input_deck_not_found" and not refusal["solver_execution_performed"]
    else:
        assert result["ok"], result
        assert plan["ready_to_run"], plan["preflight"]["missing_items"]
        evidence = result["mesh_validation"]
        assert evidence["connectivity_verified"] and evidence["element_type"] == "C3D4"
        assert evidence["element_order"] == evidence["target_size_mm"] == 1
        assert "bending" in evidence["limitation"]


@pytest.mark.parametrize("analysis", ["static", "modal"])
def test_link_survives_remesh(package, analysis):
    sr._write_members_to_package(package, {
        dg.SOLVER_SETTINGS_PATH: json.dumps({"analysis_type": analysis}).encode()
    })
    assert sr.ensure_source_deck_from_mesh(package)["reason"] == "up_to_date"
    for run, step in (("before", b"first\r\n"), ("after", b"second\n")):
        if run == "after":
            sr._write_members_to_package(package, {
                STEP: step, dg.REVALIDATION_STATUS_PATH: b'{"current_geometry_revision":1}'
            })
            _synthesize(package)
        dg.generate_solver_input_package(package, run_id=run)
        with zipfile.ZipFile(package) as z:
            provenance = z.read(dg.DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=run))
            mesh = z.read(MESH)
            assert mesh.startswith(f"*Heading\r\n {MESH}\r\n** ".encode() + step)
            assert json.loads(provenance)["geometry_link"] == {
                "step_sha256": sha256(step).hexdigest(),
                "mesh_sha256": sha256(mesh).hexdigest(),
                "solver_input_sha256": sha256(z.read(f"simulation/runs/{run}/solver_input.inp")).hexdigest(),
            }
            if run == "before":
                original = provenance
            else:
                assert z.read("simulation/runs/before/deck_provenance.json") == original


@pytest.mark.parametrize("member", [
    STEP, MESH, dg.SOURCE_DECK_PATH, dg.SYNTH_MARKER_PATH, dg.MESH_METADATA_PATH,
    dg.PARSED_LOADS_PATH, dg.SOLVER_SETTINGS_PATH,
])
def test_unverified_or_unsupported_deck_has_no_link(package, member):
    replacement = {
        dg.SYNTH_MARKER_PATH: b"",
        dg.MESH_METADATA_PATH: b'{"geometry_revision":0,"generator":"gmsh"}',
        dg.SOLVER_SETTINGS_PATH: b'{"analysis_type":"buckling"}',
    }.get(member)
    if replacement is None:
        replacement = sr._read_member(package, member) + b" "
    sr._write_members_to_package(package, {member: replacement})
    if member in (MESH, dg.SOURCE_DECK_PATH, dg.SYNTH_MARKER_PATH):
        sr.ensure_source_deck_from_mesh(package)
    dg.generate_solver_input_package(package)
    with zipfile.ZipFile(package) as z:
        assert "geometry_link" not in json.loads(z.read("simulation/runs/run_001/deck_provenance.json"))


@pytest.mark.parametrize("sibling", ["current", "absent", "completed", "tampered"])
def test_preflight_after_load_edit(package, monkeypatch, sibling):
    from app import runtime, runtime_tool_registry
    from app.main import create_app
    from _api_support import _make_patch_settings

    create_app(_make_patch_settings(package.parent))
    monkeypatch.setattr(runtime_tool_registry, "resolve_ccx_command", lambda: (["fake"], "stub"))
    sr._write_members_to_package(package, {
        dg.SOLVER_SETTINGS_PATH: b'{"analysis_type":"static"}',
        "geometry/topology_map.json": b'{"entities":[{"type":"face","id":"1"},{"type":"face","id":"4"}]}',
    })
    sr.ensure_source_deck_from_mesh(package)
    dg.generate_solver_input_package(package)
    loads = sr._read_member(package, dg.PARSED_LOADS_PATH).replace(b"-50", b"-60")
    sr._write_members_to_package(package, {dg.PARSED_LOADS_PATH: loads})
    sr.ensure_source_deck_from_mesh(package)
    if sibling != "absent":
        dg.generate_solver_input_package(package, run_id="run_002")
    prefix = "simulation/runs/run_002/"
    if sibling == "completed":
        sr._write_members_to_package(package, {prefix + "solver_run.json": b'{"state":"completed","solved":true}'})
    if sibling == "tampered":
        sr._write_members_to_package(package, {prefix + "solver_input.inp": b"** changed"})

    tool = "cae.prepare_solver_run"
    args = {"package_path": str(package), "load_case_id": "custom_case"}
    before = package.read_bytes()
    result = runtime.invoke_tool(tool, args)
    assert package.read_bytes() == before
    assert result["run_id"] == "run_001" and not result["ready_to_run"]
    assert result["preflight"]["stale_deck"] and result["blocked_reason_codes"] == ["deck_not_prepared"]
    assert result["requires_approval"] and not result["solver_execution_performed"]
    call, = result["recommended_next_calls"]
    if sibling == "current":
        assert call["tool"] == tool
        assert call["input"] == {**args, "run_id": "run_002"}
        plan = runtime.invoke_tool(tool, call["input"])
        assert plan["ready_to_run"] and plan["requires_approval"]
    else:
        assert call["tool"] == "cae.generate_solver_input"
        assert call["input"]["run_id"] == ("run_002" if sibling == "absent" else "run_003")

    if sibling == "tampered":
        from unittest.mock import patch

        selected = {**args, "run_id": "run_002", "input_deck_path": prefix + "solver_input.inp"}
        plan = runtime.invoke_tool(tool, selected)
        assert not plan["ready_to_run"] and plan["preflight"]["stale_deck"]
        assert "differs from the recorded solver input" in str(plan["preflight"]["missing_items"])
        with patch("subprocess.run") as launch:
            refusal = runtime.invoke_tool("cae.run_solver", selected)
            launch.assert_not_called()
        assert refusal["code"] == "stale_deck" and not refusal["solver_execution_performed"]
        assert package.read_bytes() == before


@pytest.fixture
def failed_run(package):
    from app.main import create_app
    from _api_support import _make_patch_settings

    create_app(_make_patch_settings(package.parent))
    dg.generate_solver_input_package(package, run_id="run_013")
    prefix = "simulation/runs/run_013/"
    sr._write_members_to_package(package, {
        prefix + "solver_run.json": json.dumps({
            "run_id": "run_013", "state": "failed", "solved": False,
            "input_files": [prefix + "solver_input.inp"],
        }).encode(),
        prefix + "solver_log.txt": b"failed",
        prefix + "outputs/result.dat": b"partial",
    })
    return {"package_path": str(package), "retry_from_run_id": "run_013", "run_id": "run_014"}


def test_retry_exact_input_only(package, failed_run):
    import shutil
    from app import runtime
    from app.main import default_project, project_dir, save_project
    from _api_support import _make_patch_settings

    settings = _make_patch_settings(package.parent)
    project = save_project(settings, default_project("retry"))
    project["aieng_file"] = package.name
    package = Path(shutil.copy(package, project_dir(settings, project["id"])))
    save_project(settings, project)
    del failed_run["package_path"]
    failed_run["project_id"] = project["id"]

    tool = "cae.generate_solver_input"
    assert "retry_from_run_id" in runtime.registered_tool_metadata(tool)["input_schema"]["properties"]
    assert runtime.registered_tool_metadata("cae.run_solver")["requires_approval"]
    with zipfile.ZipFile(package) as z:
        history = {n: z.read(n) for n in z.namelist() if n.startswith("simulation/runs/")}
    result = runtime.invoke_tool(tool, failed_run)
    assert result["ok"] and not result["solver_execution_performed"], result
    old, new = "simulation/runs/run_013/", "simulation/runs/run_014/"
    with zipfile.ZipFile(package) as z:
        assert all(z.read(n) == data for n, data in history.items())
        assert {n for n in z.namelist() if n.startswith(new) and not n.endswith("/")} == {
            new + "solver_input.inp", new + "deck_provenance.json",
        }
        assert z.read(result["out_path"]) == history[old + "solver_input.inp"]
        assert json.loads(z.read(new + "deck_provenance.json")) == {
            **json.loads(history[old + "deck_provenance.json"]), "run_id": "run_014",
            "retry_from_run_id": "run_013", "solver_input": new + "solver_input.inp",
        }
        runs = json.loads(z.read("manifest.json"))["resources"]["simulation"]["runs"]
        assert runs["run_014"]["solver_input"] == result["out_path"]
    plan = runtime.invoke_tool("cae.prepare_solver_run", {
        "project_id": project["id"], "run_id": "run_014", "input_deck_path": result["out_path"],
    })
    assert plan["preflight"]["has_input_deck"]
    assert not any("run_id_conflict" in item for item in plan["preflight"]["missing_items"])
    before = package.read_bytes()
    assert runtime.invoke_tool(tool, failed_run)["code"] == "retry_refused"
    assert package.read_bytes() == before


@pytest.mark.parametrize("changes", [
    {"run_id": None}, {"run_id": "run_013"}, {"run_id": "../x"}, {"runId": "other"},
    {"overwrite": True}, {"retry_from_run_id": "unknown"}, {"retry_from_run_id": "run_013\n"},
])
def test_refuse_unsafe_retry(package, failed_run, changes):
    from app import runtime

    before = package.read_bytes()
    assert runtime.invoke_tool("cae.generate_solver_input", {**failed_run, **changes})["code"] == "retry_refused"
    assert package.read_bytes() == before


@pytest.mark.parametrize("member", [
    STEP, MESH, dg.PARSED_LOADS_PATH, dg.REVALIDATION_STATUS_PATH,
    "simulation/runs/run_013/solver_input.inp", "simulation/runs/run_013/deck_provenance.json",
    "simulation/runs/run_013/solver_run.json", "simulation/runs/run_014/outputs/result.dat",
])
def test_refuse_unverified_retry(package, failed_run, member):
    from app import runtime

    if member.endswith("solver_run.json"):
        data = json.loads(sr._read_member(package, member))
        data.update(state="completed", solved=True)
        changed = json.dumps(data).encode()
    elif member == dg.REVALIDATION_STATUS_PATH:
        changed = b'{"current_geometry_revision":1}'
    elif member == dg.PARSED_LOADS_PATH:
        changed = sr._read_member(package, member).replace(b"-50", b"-60")
    else:
        changed = b"{}"
    sr._write_members_to_package(package, {member: changed})
    before = package.read_bytes()
    assert runtime.invoke_tool("cae.generate_solver_input", failed_run)["code"] == "retry_refused"
    assert package.read_bytes() == before
