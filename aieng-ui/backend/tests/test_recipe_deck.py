"""Exercise authored setup and real deck generation with a synthetic prism and no solver."""
import json
import zipfile
from pathlib import Path

import pytest

from app import materials_bridge, runtime, simulation_runner as sr
from app.app_factory import create_app
from app.config import Settings


MESH = """*NODE
1,0,0,0
2,0,1,0
3,0,0,1
4,4,0,0
5,4,1,0
6,4,0,1
*ELEMENT,TYPE=CPS3,ELSET=Surface1
1,1,2,3
*ELEMENT,TYPE=CPS3,ELSET=Surface2
2,4,5,6
*ELEMENT,TYPE=C3D4,ELSET=Volume1
3,1,2,3,4
4,2,3,4,5
5,3,4,5,6
"""


@pytest.fixture
def case(tmp_path, monkeypatch):
    create_app(Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "x.step"))
    path = tmp_path / "trial.aieng"
    bindings = {}
    entities = [dict(type="solid", id="beam")]
    for role, face, x, sign in [("fix", "clamp", 0, -1), ("load", "tip", 4, 1)]:
        bbox = [x, 0, 0, x, 1, 1]
        normal = [sign, 0, 0]
        bindings[role] = dict(id=face, area_mm2=0.5, bbox=bbox, normal=normal)
        entities.append(dict(type="face", id=face, normal=normal, area=0.5,
                             body_id="beam", surface_type="plane", bounding_box=bbox))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("geometry/generated.step", "dummy")
        z.writestr("geometry/topology_map.json", json.dumps(dict(entities=entities)))
    draft = dict(material="Al6061-T6", fix="left", load_at="right", force_n=100, direction="-Z", mesh_size_mm=2)
    result = runtime.invoke_tool("cae.setup_static", dict(package_path=str(path), material=draft["material"],
                                 fix="left", load=dict(at="right", force_n=100, direction="-Z")))
    assert result["status"] == "ok", result
    evidence = {"solver_calls": 0}
    intent = dict(draft=draft, properties=materials_bridge.get_material_details(draft["material"])["properties"],
                  bindings=bindings, evidence=evidence)
    calls = []

    def mesh(step, work, *args, **kwargs):
        inp = work / "mesh.inp"
        inp.write_text(MESH)
        return inp

    def solve(inp, work, timeout):
        calls.append(inp.read_text())
        inp.with_suffix(".dat").write_text("total force (fx,fy,fz) for set BC_001 and time 1.0\n\n1e-8 0 100\n")
        return 0, "", inp.with_suffix(".frd")

    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(sr, "_mesh_with_gmsh", mesh)
    monkeypatch.setattr(sr, "_run_calculix", solve)
    monkeypatch.setattr(sr, "_extract_metrics", lambda path: {})
    return lambda: sr.solve_package_static(path, mesh_size_mm=2, recipe_intent=intent), evidence, calls, intent


def test_verified_recipe(case):
    run, evidence, calls, _ = case
    result = run()
    assert result["status"] == "success", result
    assert len(calls) == evidence["solver_calls"] == 1
    assert "*NODE PRINT,NSET=BC_001,TOTALS=ONLY\nRF\n*END STEP" in calls[0]
    assert evidence["deck_verified"] and evidence["reaction_n"] == [1e-8, 0, 100]
    assert evidence["resultant_n"] == pytest.approx([0, 0, -100])


@pytest.mark.parametrize("old,new", [
    ("BC_001, 1, 3", "BC_001, 1, 2"),
    ("BC_001, 1, 3", "LOAD_001, 1, 3"),
    ("4, 3, -33.333333", "1, 3, -33.333333"),
    ("4, 3, -33.333333", "4, 2, -33.333333"),
    ("-33.333333", "33.333333"),
    ("-33.333333", "-3.333333"),
    ("69000,", "69000000000,"),
    ("2.7e-09", "2700"),
    ("*BOUNDARY", "*TRANSFORM,NSET=LOAD_001\n1,0,0,0,1,0\n*BOUNDARY"),
    ("4,4,0,0", "4,40,0,0"),
    ("LOAD_001\n4, 5, 6", "LOAD_001\n1, 2, 3"),
])
def test_changed_deck_never_launched(case, monkeypatch, old, new):
    run, evidence, calls, _ = case
    build = sr._build_core_solver_deck_from_mesh

    def altered(*args, **kwargs):
        deck, *rest = build(*args, **kwargs)
        if old not in deck:
            pytest.fail(f"Mutation missed: {old}")
        return deck.replace(old, new), *rest

    monkeypatch.setattr(sr, "_build_core_solver_deck_from_mesh", altered)
    result = run()
    assert "Recipe deck" in result["error"], result
    assert not calls and not evidence["solver_calls"] and not evidence["deck_verified"]


def test_wrong_physical_binding(case):
    run, evidence, calls, intent = case
    intent["bindings"]["fix"]["bbox"] = intent["bindings"]["load"]["bbox"]
    assert "physical face" in run()["error"]
    assert not calls and not evidence["solver_calls"]


def test_setup_does_not_match_approval(case):
    run, evidence, calls, intent = case
    intent["draft"]["direction"] = "+X"
    assert "loads differ" in run()["error"]
    assert not calls and not evidence["solver_calls"]


def test_missing_reaction_fails_without_retry(case, monkeypatch):
    run, evidence, calls, _ = case

    def missing_dat(inp, work, timeout):
        calls.append(inp)
        return 0, "", inp.with_suffix(".frd")

    monkeypatch.setattr(sr, "_run_calculix", missing_dat)
    result = run()
    assert result["status"] == "solve_error" and ".dat" in result["error"]
    assert len(calls) == evidence["solver_calls"] == 1
    assert evidence["reaction_n"] is None


def test_recipe_crash_never_retried(case, monkeypatch):
    run, evidence, calls, _ = case

    def crash(inp, work, timeout):
        calls.append(inp)
        return 1, "", None

    monkeypatch.setattr(sr, "_run_calculix", crash)
    assert run()["status"] == "solver_error"
    assert len(calls) == evidence["solver_calls"] == 1
