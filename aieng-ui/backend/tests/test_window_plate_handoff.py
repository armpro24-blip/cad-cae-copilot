"""Exercise the published window plate handoff, never a locally regenerated export."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import cae_recipe, recipe_deck, runtime, simulation_runner
from app.app_factory import create_app
from app.config import Settings
from app.project_io import default_project, project_dir, save_project

ROOT = Path(__file__).resolve().parents[3]
PLATES = ROOT / "scripts/bench/agent_ab/step_handover/window_plate"


@pytest.fixture(params=["A", "B"])
def plate(request, monkeypatch):
    def unexpected_solve(*args, **kwargs):
        pytest.fail("Window plate inspection must not solve")

    monkeypatch.setattr(simulation_runner, "solve_package_static", unexpected_solve)
    monkeypatch.setattr(simulation_runner, "_run_calculix", unexpected_solve)
    return request.param


def test_imported_plan_is_inspection_only(plate, tmp_path):
    pytest.importorskip("OCP", reason="Imported STEP validation requires Open CASCADE")
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=ROOT / "aieng", sample_step=tmp_path / "unused.step")
    client = TestClient(create_app(settings))
    pid = save_project(settings, default_project("recipient"))["id"]
    package = PLATES / f"{plate}.aieng"
    contents = package.read_bytes()
    upload = client.post(f"/api/projects/{pid}/upload", files={"file": (package.name, contents)})
    assert upload.status_code == 200, upload.text
    base = project_dir(settings, pid)
    args = dict(project_id=pid, solver_budget=0)
    preview = runtime.invoke_tool("cae.preview_recipe", dict(args, imported=True))
    assert preview["status"] == "inspection_only", preview
    assert preview["imported"] and preview["solver_budget"] == preview["solver_calls"] == 0
    assert "token" not in preview and "mesh_sensitivity" not in preview
    assert preview["project_multi_load_slots_consumed"] == 0
    local = runtime.invoke_tool("cae.preview_recipe", args)
    assert local["status"] == "blocked" and "No saved recipe" in local["message"]
    assert not list(base.glob("*recipe*"))
    assert (base / upload.json()["aieng_file"]).read_bytes() == contents

    step = (PLATES / f"{plate}.step").read_bytes()
    published = {
        "A": "6c98736b1cf574cc100b933f7646f27c9251565469762d284607e70afdce95bf",
        "B": "22c2d4a217654f43b16d9896ff8e18c1274d6bcc492f498ff43eb53bb26d93c3",
    }
    assert preview["step_sha256"] == hashlib.sha256(step).hexdigest() == published[plate]
    assert preview["draft"] == dict(
        material="Al6082-T6", mesh_size_mm=4, max_mass_g=165,
        fix=dict(normal="-X", point_mm=[0, 0, -6]),
        loads=[
            dict(normal="+X", point_mm=[100, 0, -6], force_n=120, direction="-Z", component="Uz", limit_mm=0.2),
            dict(normal="+Y", point_mm=[50, 30, -6], force_n=60, direction="-Z", component="Uz", limit_mm=0.2),
        ],
    )
    assert preview["fixed_dofs"] == [1, 2, 3]
    for key, value in dict(youngs_modulus_mpa=70000, poisson_ratio=0.33, density_kg_m3=2700).items():
        assert preview["properties"][key] == value
    mass, = preview["checks"]
    assert mass["metric"] == "mass_g" and mass["passed"] and mass["limit"] == 165
    assert mass["actual"] == pytest.approx({"A": 130.248, "B": 119.556}[plate])
    for role, bbox in {
        "fix": [0, -30, -12, 0, 30, 0],
        "load_001": [100, -30, -12, 100, 30, 0],
        "load_002": [0, 30, -12, 100, 30, 0],
    }.items():
        assert preview["bindings"][role]["bbox"] == pytest.approx(bbox, abs=1e-6)


def test_archived_4mm_results(plate, tmp_path):
    # Stored topology lets the offline reader run even without the CAD kernel.
    with ZipFile(PLATES / f"{plate}.aieng") as package:
        draft = json.loads(package.read("engineering_context/multi_load.json"))["draft"]
        topology = json.loads(package.read("geometry/topology_map.json"))
    bindings, _ = cae_recipe._bind(topology, cae_recipe._MultiDraft(**draft))
    with ZipFile(PLATES / "results.zip") as archive:
        deck = archive.read(f"{plate}.inp").decode().splitlines()
        frd = Path(archive.extract(f"{plate}.frd", tmp_path))
        dat = Path(archive.extract(f"{plate}.dat", tmp_path))
    deck = "\n".join(deck)
    assert "*MATERIAL, NAME=AL6082-T6\n*ELASTIC\n70000, 0.33\n*DENSITY\n2.7e-09" in deck
    assert "*BOUNDARY\nBC_001, 1, 3, 0" in deck
    surfaces = recipe_deck._LoadSurfaces(deck)
    for role, face in bindings.items():
        recipe_deck._verify_face(surfaces, "BC_001" if role == "fix" else role.upper(), face)

    evidence = {"resultant_n": [0, 0, -180]}
    intent = dict(draft=draft, bindings=bindings, evidence=evidence)
    recipe_deck.read_results(intent, deck, frd, dat)
    for role in ("load_001", "load_002"):
        sample = evidence["loads"][role]
        assert sample["component"] == "Uz" and sample["unit"] == "mm"
        assert sample["sampled_max"] == pytest.approx({"A": 0.157178, "B": 0.199234}[plate], abs=5e-7)
        assert tuple(sample["sampled_location_mm"]) in ((100, 30, -12), (100, 30, 0))

    # DAT and FRD reactions must both exclude load applied directly to the clamp.
    assert evidence["reaction_n"] == pytest.approx([0, 0, 180], abs=1e-4)
    balance = evidence["nodal_balance"]
    assert balance["status"] == "balanced"
    assert balance["applied_n"] == pytest.approx([0, 0, -180], abs=1e-4)
    assert balance["reaction_n"] == pytest.approx([0, 0, 180], abs=0.01)
    # Face centroids give (-60*30, 120*100 + 60*50, 0) about the global origin.
    x, y, _ = balance["moment_origin_mm"]
    moment = [-1800 + 180*y, 15000 - 180*x, 0]
    assert balance["applied_moment_n_mm"] == pytest.approx(moment, abs=0.01)
    assert balance["reaction_moment_n_mm"] == pytest.approx([-m for m in moment], abs=1)
    assert balance["moment_residual_n_mm"] <= balance["moment_tolerance_n_mm"]
