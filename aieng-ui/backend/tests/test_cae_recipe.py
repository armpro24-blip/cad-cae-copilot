"""Exercise recipe authoring through the agent registry without launching a solver."""
import json
import zipfile
from pathlib import Path

import pytest

from app import runtime, simulation_runner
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
                     "body_id": "beam", "surface_type": "plane"}
                    for name, x in (("clamp", -1), ("tip", 1))]}

    def revision(length):
        with zipfile.ZipFile(package, "w") as z:
            z.writestr("geometry/generated.step", str(length))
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
            calls.append(z.read("geometry/generated.step"))
        return {"solver_executed": True, "status": "success", "mesh_accuracy": {"band": "reliable"},
                "metrics": {"max_displacement": 0.1 * len(calls)}}

    monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
    trial = run("trial", token, **args)
    assert trial["passed"] and package.read_bytes() == initial[package]
    assert run("save", trial["tested_token"], project_id=args["project_id"], solver_budget=0)["status"] == "saved"
    args.pop("draft")
    revision(50)
    assert "Preview changed" in run("replay", token, **args)["message"]
    token = preview(**args)["token"]
    replay = run("replay", token, **args)
    assert not replay["passed"] and replay["checks"][-1]["actual"] == 0.2
    monkeypatch.setattr(simulation_runner, "check_simulation_tools", lambda: {"ready": False, "missing": ["ccx"]})
    assert "ccx" in run("replay", token, **args)["message"]
    topology["entities"][1]["edge_ids"] = ["new"]
    revision(60)
    assert "Topology" in run("replay", token, **args)["message"]
    assert calls == [b"40", b"50"]
