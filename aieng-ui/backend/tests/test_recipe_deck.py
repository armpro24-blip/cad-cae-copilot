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


def test_multi_load_requires_balanced_couple(tmp_path):
    from app.recipe_deck import read_results

    # One quadratic tetrahedron. Both loaded faces share midside node 5.
    xyz = [(0, 0, 0), (0, 1, 0), (0, 0, 1), (1, 0, 0), (0, .5, 0),
           (0, .5, .5), (0, 0, .5), (.5, 0, 0), (.5, .5, 0), (.5, 0, .5)]
    deck = "*NODE\n" + "".join(f"{i},{x},{y},{z}\n" for i, (x, y, z) in enumerate(xyz, 1))
    deck += """*ELEMENT,TYPE=C3D10,ELSET=EALL
1,1,2,3,4,5,6,7,8,9,10
*NSET,NSET=BC_001
1,3,4,7,8,10
*NSET,NSET=LOAD_001
1,2,3,5,6,7
*NSET,NSET=LOAD_002
1,2,4,5,8,9
*BOUNDARY
BC_001,1,3,0
*STEP
*STATIC
1.,1.
*CLOAD
5,3,-1
6,3,-1
7,3,-1
5,3,-1
8,3,-1
9,3,-1
*END STEP
"""
    dat, frd = tmp_path / "result.dat", tmp_path / "result.frd"
    # Nodes 7 and 8 each carry -1 N at the clamp, so raw RF sums to +4 N.
    dat.write_text("total force (fx,fy,fz) for set BC_001 and time 1.0\n0 0 4\n")

    def rows(values):
        return "".join(f" -1{i:10}{x:12.5E}{y:12.5E}{z:12.5E}\n"
                       for i, (x, y, z) in enumerate(values, 1)) + " -3\n"

    def read(couple):
        # Applied moment (-2,1,0) N mm; only the opposed Y pair balances Mx.
        forces = [(0, couple, 5), (0, 0, 0), (0, -couple, 0), (0, 0, 1),
                  (0, 0, -2)] + [(0, 0, -1)] * 4 + [(0, 0, 0)]
        header = "  100CL  101 1.00000E+00          10                     0    1           1\n"
        frd.write_text("    2C 10 1\n" + rows(xyz)
                       + header + " -4  DISP 3\n -5  D1\n -5  D2\n -5  D3\n" + rows([(0, 0, 0)] * 10)
                       + header + " -4  FORC 3\n -5  F1\n -5  F2\n -5  F3\n" + rows(forces) + " 9999\n")
        intent = dict(draft=dict(loads=[dict(force_n=3, component="Uz")] * 2),
                      bindings={k: dict(id=k) for k in ("fix", "load_001", "load_002")},
                      evidence=dict(resultant_n=[0, 0, -6]))
        read_results(intent, deck, frd, dat)
        return intent["evidence"]

    evidence = read(2)
    assert evidence["reaction_n"] == [0, 0, 6]
    assert evidence["nodal_balance"]["status"] == "balanced"
    assert evidence["nodal_balance"]["moment_residual_n_mm"] == pytest.approx(0)
    with pytest.raises(ValueError, match="moment balance"):
        read(0)
    dat.write_text("total force (fx,fy,fz) for set BC_001 and time 1.0\n0 0 4.0001\n")
    with pytest.raises(ValueError, match="support reactions"):
        read(2)
