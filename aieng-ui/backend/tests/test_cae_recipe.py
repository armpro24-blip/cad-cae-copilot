"""Exercise recipe authoring through the agent registry without launching a solver."""
import json
import zipfile
from pathlib import Path

import pytest

from app import cae_recipe, runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project


@pytest.fixture
def recipe(tmp_path, monkeypatch):
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "x.step")
    create_app(settings)
    project = save_project(settings, {**default_project("press_fixture"), "aieng_file": "part.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / "part.aieng"
    topology = {"metadata": {"extraction_backend": "occ", "real_step_parsing": True},
                "entities": [{"type": "solid", "id": "beam"}] + [
                    {"type": "face", "id": name, "normal": [x, 0, 0], "area": 144,
                     "body_id": "beam", "surface_type": "plane", "edge_ids": [name + "_rim"]}
                    for name, x in (("clamp", -1), ("tip", 1))]
                + [{"type": "edge", "id": name + "_rim"} for name in ("clamp", "tip")]}
    monkeypatch.setattr(cae_recipe, "_step_topology", lambda step: topology)

    def revision(length, unit=".MILLI."):
        if length is not None:
            topology["entities"][0]["bounding_box"] = [0, 0, 0, length, 12, 12]
            for i, x in enumerate((0, length), 1):
                topology["entities"][i]["bounding_box"] = [x, 0, 0, x, 12, 12]
                topology["entities"][i + 2]["bounding_box"] = [x, 0, 0, x, 12, 12]
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("geometry/generated.step", f"{length} LENGTH_UNIT()SI_UNIT({unit},.METRE.)")
            z.writestr("geometry/topology_map.json", json.dumps(topology))
            z.writestr("results/old.json", '{"passed":true}')

    revision(40)
    draft = dict(material="Al6061-T6", fix="left", load_at="right", force_n=100, direction="-Z",
                 mesh_size_mm=2, checks=[dict(metric="fix_area_mm2", limit=144),
                                         dict(metric="max_displacement_mm", limit=0.1)])
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(simulation_runner, "solve_package_static", lambda *a, **k: pytest.fail("unexpected solve"))
    return dict(project_id=pid, draft=draft, solver_budget=1), package, topology, revision


def preview(**args):
    return runtime.invoke_tool("cae.preview_recipe", args)


def run(action, token, **args):
    return runtime.invoke_tool("cae.run_recipe", dict(action=action, token=token, **args))


def test_press_fixture_and_invalid_inputs_stop_before_compute(recipe):
    args, package, _, _ = recipe
    draft = args["draft"]
    metrics = ["loaded_face_vertical_displacement_mm", "near_load_pad_stress_mpa"]
    unsupported = dict(draft, targeted_refinement="load pad", checks=[dict(metric=m, limit=1) for m in metrics])
    out = preview(**{**args, "draft": unsupported})
    assert out["status"] == "blocked"
    assert all(name in str(out["errors"]) for name in metrics + ["targeted_refinement"])
    assert "budget exhausted" in preview(**{**args, "solver_budget": 0})["message"]
    for bad in ({"force_n": "100"}, {"mesh_size_mm": float("nan")}, {"code": "anything"},
                {"checks": [{"limit": 1}, draft["checks"][1]]}):
        assert preview(**{**args, "draft": {**draft, **bad}})["status"] == "blocked"
    draft["checks"][0]["limit"] = 145
    assert preview(**args)["checks"] == [dict(metric="fix_area_mm2", limit=145, actual=144, passed=False)]
    assert not (package.parent / "tested_recipe.json").exists()


def test_trial_save_revalidate_and_replay(recipe, monkeypatch):
    args, package, topology, revision = recipe
    initial = {p: p.read_bytes() for p in package.parent.iterdir() if p.is_file()}
    assert runtime._REGISTRY["cae.preview_recipe"]["read_only"]
    assert runtime._REGISTRY["cae.run_recipe"]["requires_approval"]
    token = preview(**args)["token"]
    assert initial == {p: p.read_bytes() for p in package.parent.iterdir() if p.is_file()}
    calls = []

    def solve(path, **kw):
        assert path != package and not kw["allow_crash_retry"]
        with zipfile.ZipFile(path) as z:
            assert "results/old.json" not in z.namelist()
            assert "simulation/cae_imports/parsed_loads.json" in z.namelist()
            calls.append(z.read("geometry/generated.step").split()[0])
        return {"solver_executed": True, "status": "success", "mesh_accuracy": {"band": "reliable"},
                "metrics": {"max_displacement": 0.1 * len(calls)}}

    monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
    trial = run("trial", token, **args)
    assert trial["passed"] and package.read_bytes() == initial[package]
    assert run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)["status"] == "saved"
    args.pop("draft")
    unchanged = preview(**args)["revalidation"]
    assert unchanged["fix"]["from"] == unchanged["fix"]["to"] == "clamp"
    assert unchanged["load"]["axial_shift_mm"] == 0
    topology["entities"][1]["id"] = "new_fix"
    topology["entities"][2]["id"] = "new_load"
    revision(50)
    assert "Preview changed" in run("replay", token, **args)["message"]
    token = preview(**args)["token"]
    replay = run("replay", token, **args)
    assert not replay["passed"] and replay["checks"][-1]["actual"] == 0.2
    rebound = replay["revalidation"]["load"]
    assert (rebound["from"], rebound["to"], rebound["axial_shift_mm"]) == ("tip", "new_load", 10)
    assert "boundary" in rebound["reason"]
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": False, "missing": ["ccx"]})
    assert "ccx" in run("replay", token, **args)["message"]
    topology["entities"][1]["edge_ids"] = ["new"]
    revision(60)
    assert "Topology" in run("replay", token, **args)["message"]
    assert calls == [b"40", b"50"]


@pytest.fixture
def approved(recipe, monkeypatch):
    args, package, topology, revision = recipe
    with monkeypatch.context() as m:
        m.setattr(simulation_runner, "solve_package_static", lambda *a, **k: {
            "solver_executed": True, "status": "success", "mesh_accuracy": {"band": "reliable"},
            "metrics": {"max_displacement": 0.02}})
        token = preview(**args)["token"]
        trial = run("trial", token, **args)
        saved = run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)
        assert saved["status"] == "saved"
    args.pop("draft")
    return args, package, topology["entities"], revision


@pytest.mark.parametrize(("change", "affected"), [
    ("split", "load"), ("equal", "load"), ("reversed", "fix"), ("missing", "fix"),
    ("units", "units"), ("moved", "load"), ("boundary", "fix"), ("interior", "load"),
])
def test_changed_region_blocks_before_solve(approved, change, affected):
    args, package, entities, revision = approved
    token = preview(**args)["token"]
    _, fix, load, rim, _ = entities
    if change == "split":
        load["area"] = 100
        entities.append(dict(load, id="split", area=44))
    elif change == "equal":
        entities.append(dict(load, id="replacement"))
    elif change == "reversed":
        fix["normal"] = [1, 0, 0]
    elif change == "missing":
        entities.remove(fix)
    elif change == "moved":
        load["bounding_box"][1] += 2
        load["bounding_box"][4] += 2
    elif change == "boundary":
        rim["bounding_box"][1] += 2
    elif change == "interior":
        for i in (2, 4):
            entities[i]["bounding_box"] = [36, 0, 0, 36, 12, 12]
    revision(None, "$" if change == "units" else ".MILLI.")
    out = run("replay", token, **args)
    assert out["status"] == "blocked" and affected in out["message"], out
    event = json.loads((package.parent / "recipe_runs.jsonl").read_text().splitlines()[-1])
    assert event["intervention"] == out["message"]
    assert event["solver_calls"] == out["solver_calls"] == 0


def test_midpoint_anchor_not_rigid_translation(approved):
    args, _, entities, revision = approved
    entities[0]["bounding_box"] = [-5, 0, 0, 45, 12, 12]
    for face, edge, x in ((1, 3, -5), (2, 4, 45)):
        for i in (face, edge):
            entities[i]["bounding_box"] = [x, 0, 0, x, 12, 12]
    revision(None)
    result = preview(**args)
    assert result["revalidation"]["fix"]["axial_shift_mm"] == -5
    entities[0]["bounding_box"][0] = 5
    for i in (1, 3):
        entities[i]["bounding_box"] = [5, 0, 0, 5, 12, 12]
    revision(None)
    assert "anchored" in run("replay", result["token"], **args)["message"]


def test_v1_and_changed_approval_need_new_trial(approved):
    args, package, _, _ = approved
    path = package.parent / "static_recipe.json"
    saved = json.loads(path.read_bytes())
    for changed in ({"version": 1, "draft": saved["draft"]},
                    {**saved, "draft": dict(saved["draft"], direction="+Z")}):
        path.write_text(json.dumps(changed))
        out = preview(**args)
        assert out["status"] == "blocked" and "fresh trial and save" in out["message"]
        assert json.loads(path.read_bytes()) == changed
