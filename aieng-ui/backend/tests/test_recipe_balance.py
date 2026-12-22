"""#656: compare saved recipe replay with an explicit end-face setup (three real solves)."""
import json
import math
import os
import zipfile
from pathlib import Path

import pytest

from app import runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project


def _beam(package: Path, length: int) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package

    step = package.with_suffix(".step")
    writer = STEPControl_Writer()
    writer.Transfer(BRepPrimAPI_MakeBox(length, 12, 12).Shape(), STEPControl_AsIs)
    assert writer.Write(str(step)) == IFSelect_RetDone
    import_step_package(step, package, overwrite=True)
    extract_topology_package(package, backend="occ")


@pytest.mark.skipif(os.getenv("AIENG_RUN_RECIPE_BALANCE") != "1",
                    reason="Set AIENG_RUN_RECIPE_BALANCE=1 for three real CalculiX solves.")
def test_edited_recipe_balance(tmp_path):
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "x.step")
    create_app(settings)
    project = save_project(settings, {**default_project("beam"), "aieng_file": "beam.aieng"})
    pid = project["id"]
    package = project_dir(settings, pid) / "beam.aieng"
    draft = dict(material="Al6061-T6", fix="left", load_at="right", force_n=100, direction="-Z",
                 mesh_size_mm=2, checks=[dict(metric="fix_area_mm2", limit=144),
                                         dict(metric="max_displacement_mm", limit=0.1)])

    def run(action, **kwargs):
        args = dict(project_id=pid, solver_budget=1, **kwargs)
        preview = runtime.invoke_tool("cae.preview_recipe", args)
        assert preview["status"] == "ready", preview
        result = runtime.invoke_tool("cae.run_recipe", dict(action=action, token=preview["token"], **args))
        assert result["status"] == "completed" and result["passed"], result
        assert result["solver_calls"] == 1
        return result

    _beam(package, 40)
    trial = run("trial", draft=draft)
    saved = runtime.invoke_tool("cae.run_recipe", dict(project_id=pid, action="save",
                                                       token=trial["tested_token"], solver_budget=0))
    assert saved["status"] == "saved" and saved["solver_calls"] == 0, saved
    _beam(package, 50)
    replay = run("replay")

    # Pick the end planes by coordinate, without using recipe selectors or bindings.
    with zipfile.ZipFile(package) as z:
        faces = json.loads(z.read("geometry/topology_map.json"))["entities"]

    def end(x):
        face, = (f for f in faces if f["type"] == "face"
                 and f["bounding_box"][0::3] == pytest.approx([x, x], abs=1e-6))
        return "@face:" + face["id"]

    explicit = dict(material="Al6061-T6", fix=end(0), load=dict(at=end(50), force_n=100, direction="-Z"))
    setup = runtime.invoke_tool("cae.setup_static", dict(package_path=str(package), **explicit))
    assert setup["status"] == "ok", setup
    direct = simulation_runner.solve_package_static(package, mesh_size_mm=2, allow_crash_retry=False,
                                                     refinement_counts=(None, 30000))
    assert direct["status"] == "success" and direct["solver_executed"], direct
    log = package.parent / "recipe_runs.jsonl"
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [event["action"] for event in events] == ["trial", "save", "replay"]
    residuals = {}
    for event, result in ((events[0], trial), (events[2], replay)):
        reaction = event["evidence"]["reaction_n"]
        assert reaction == result["evidence"]["reaction_n"]
        residuals[event["action"]] = math.dist(reaction, (0, 0, 100))

    trial_mm = trial["checks"][-1]["actual"]
    replay_mm = replay["checks"][-1]["actual"]
    direct_mm = direct["metrics"]["max_displacement"]
    comparison = dict(explicit_setup=explicit, trial_mm=trial_mm, replay_mm=replay_mm, direct_mm=direct_mm,
                      displacement_rtol=0.01, residuals_n=residuals, balance_atol_n=1)
    evidence = package.parent / "recipe_comparison.json"
    evidence.write_text(json.dumps(comparison, indent=2, allow_nan=False), encoding="utf-8")
    print(evidence, comparison)
    assert 0 < trial_mm < replay_mm
    assert replay_mm == pytest.approx(direct_mm, rel=comparison["displacement_rtol"])
    assert max(residuals.values()) <= comparison["balance_atol_n"]
