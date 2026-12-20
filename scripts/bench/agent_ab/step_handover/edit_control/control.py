"""From an empty temp cwd: conda run -n aieng311 python -B <path>/control.py --mesh or --solve."""
import asyncio
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blind_suite"))
import common

if not __debug__ or any(Path.cwd().iterdir()) or sys.argv[1:] not in (["--mesh"], ["--solve"]):
    raise SystemExit("Use --mesh or --solve in a fresh empty temp directory with assertions enabled")
common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
os.environ.update(AIENG_PLATFORM_DATA=str(Path.cwd() / "data"), AIENG_BACKEND_URL="",
                  AIENG_RUNTIME_STATE_DIR=str(Path.cwd() / "runs"),
                  AIENG_CCX_CMD="conda run -n calculix-env ccx", PYTHONDONTWRITEBYTECODE="1")

from app import cad_generation, edit_review as er, project_io, simulation_runner as sim
from app.config import Settings
from app.mcp_server import _build_mcp_server
from app.sizing_sweep_runner import make_default_evaluate_value, screen_variant
from aieng.simulation.surface_loads import parse_mesh
import build123d as bd

# Rectangular tie, with two perpendicular R15 clearance scallops at x=22.
# One-sided removal in both transverse directions concentrates axial bending
# at their convex intersection. Trim a separate R16 relief near the pulled end.
SOURCE = """from build123d import *
RELIEF = 1.0
tie = Box(64, 16, 16, align=(Align.MIN, Align.MIN, Align.MIN))
tie -= Pos(22, 26, 8) * Cylinder(15, 24)
tie -= Pos(22, 8, 26) * Rot(90, 0, 0) * Cylinder(15, 24)
tie -= Pos(48, 32 - RELIEF, 8) * Cylinder(16, 24)
tie.label = 'tie'
result = Compound(children=[tie])
"""
SETUP = dict(material_name="Al",
             materials=dict(Al=dict(youngs_modulus_mpa=69000, poisson_ratio=0.33, density_kg_m3=2700)),
             boundary_conditions=[dict(target_feature="base", type="fixed", dof_start=1, dof_end=3)],
             loads=[dict(target_feature="tip", type="force", value_n=1200, direction=[1, 0, 0])])
ACCESS = dict(tool_diameter_mm=6, directions=[[0, 0, 1], [0, 0, -1], [0, 1, 0], [0, -1, 0]])
ARGS = dict(featureId="trim", parameterName="RELIEF", values=[3.0], objective="min_mass",
            mesh_size_mm=4.8, stress_limit=200, safety_factor=2, displacement_limit=0.05,
            density=2700, cnc_access=ACCESS, verify_edits=True, timeout=300)


def prepare(settings):
    built = cad_generation._execute_build123d_cached(settings, SOURCE)
    assert not built["cache_hit"]
    topology = built["topo"]
    features = [dict(id="trim", type="cut", parameters=[
        dict(name="RELIEF", cad_parameter_name="RELIEF", current_value=1.0, min=1, max=3)])]
    mappings = []
    for x, label, role in [(0, "base", "fixed_support"), (64, "tip", "load_application")]:
        face, = [f for f in topology["entities"] if f["type"] == "face"
                 and all(abs(v-x) < 1e-6 for v in f["bounding_box"][::3])]
        assert math.isclose(face["area"], 256)
        ids = [face["id"]]
        mappings.append(dict(cae_entity=label.upper(), face_ids=ids,
                             maps_to=dict(feature_id=label, role=role)))
        features.append(dict(id=label, type="interface_face", protected=True, geometry_refs=dict(faces=ids)))
    project = project_io.default_project("tie")
    project["aieng_file"] = "packages/tie.aieng"
    project_io.save_project(settings, project)
    package = project_io.project_dir(settings, project["id"]) / project["aieng_file"]
    with ZipFile(package, "x") as archive:
        archive.writestr("manifest.json", json.dumps({"name": "tie"}))
        archive.writestr("geometry/generated.step", built["step_bytes"])
        archive.writestr("geometry/preview.stl", built["stl_bytes"])
        archive.writestr("geometry/source.py", SOURCE)
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr("graph/feature_graph.json", json.dumps(dict(features=features)))
        archive.writestr("simulation/setup.yaml", json.dumps(SETUP))
        archive.writestr("simulation/cae_mapping.json", json.dumps(dict(mappings=mappings)))
    return project["id"], package


def preflight(settings, package):
    contract = project_io._validate_cad_parameter_edit_contract(package, "trim", "RELIEF", None)
    protected = er._protection(package, contract, {})
    assert len(set(protected)) == 2
    rows = []

    def inspect(pkg, value, access):
        raw = er._package_record(pkg, value, access, protected, rows or None)
        row = dict(value=value, access=access, grids=[])
        er._screen(raw, None, row, 2700)
        if rows:
            assert row["interfaces"] == rows[0]["interfaces"] and row["mass_kg"] < rows[0]["mass_kg"]
        rows.append(row)
        path = Path.cwd() / f"tie{value}.step"
        with ZipFile(pkg) as archive:
            path.write_bytes(archive.read("geometry/generated.step"))
        solid, = bd.import_step(path).solids()
        assert solid.is_valid and math.isclose(solid.volume*2.7e-6, row["mass_kg"], rel_tol=1e-6)
        for x in (3, 61):
            end = bd.Pos(x, 8, 8) * bd.Box(6, 16, 16)
            assert math.isclose((solid & end).volume, 6*256)
        print(value, row["mass_kg"], access["status"], flush=True)
        for h in [ARGS["mesh_size_mm"] / 2**k for k in range(3)]:
            with TemporaryDirectory() as work:
                mesh = sim._SolveMesh(raw["topology"], raw["mapping"])
                inp = sim._mesh_with_gmsh(path, Path(work), h, sizing_patch=sim._SizingPatch(),
                                          solve_mesh=mesh)
                nodes, tets, _ = parse_mesh(inp.read_text())
                vertices = {i for _, _, ids in tets for i in ids[:4]}
                nearest = min(math.dist(nodes[i], (22, 11, 11)) for i in vertices)
                print("nearest neck corner vertex (mm)", nearest)
                band = sim.judge_mesh_accuracy(nodes, tets[0][1], h, raw["topology"])["band"]
                print(h, band, len(tets), mesh.quality, flush=True)
                previous = row["grids"][-1]["elements"] if row["grids"] else None
                assert not er.refinement_skip(len(tets), previous, er.MAX_ELEMENTS) and band == "reliable"
                row["grids"].append(dict(h=h, elements=len(tets), band=band, quality=mesh.quality))
        return row

    with ZipFile(package) as z:
        access = screen_variant(z.read("geometry/preview.stl"), ACCESS)
    inspect(package, 1, access["cnc_access"])
    evaluate = make_default_evaluate_value(settings, package, feature_id="trim", parameter_name="RELIEF",
                                           density=2700, mesh_size_mm=ARGS["mesh_size_mm"], timeout=300,
                                           cnc_access=ACCESS, review_variant=inspect)
    for value in ARGS["values"]:
        result = evaluate(value)
        assert result is rows[-1], result
    return rows


def deck_check(inp):
    deck = inp.read_text()
    nodes, tets, sets = parse_mesh(deck)
    assert tets and all(t == "C3D10" for _, t, _ in tets)
    fixed = {i for i, p in nodes.items() if abs(p[0]) < 1e-6}
    assert fixed and fixed == set(sets["BASE"]) and "BASE, 1, 3, 0.0" in deck
    loads = {}
    for line in deck.split("*CLOAD")[1].split("*")[0].strip().splitlines():
        node, dof, force = line.split(",")
        i = int(node)
        assert int(dof) == 1 and math.isclose(nodes[i][0], 64) and i not in loads
        loads[i] = float(force)
    total = sum(loads.values())
    assert len(loads) > 3 and math.isclose(total, 1200, abs_tol=0.001)
    for axis in (1, 2):
        centroid = sum(nodes[i][axis]*f for i, f in loads.items())/total
        assert math.isclose(centroid, 8, abs_tol=0.001)
    return dict(elements=len(tets), fixed_nodes=len(fixed), loaded_nodes=len(loads), total_N=total)


def trial(server, pid, package):
    original = package.read_bytes()
    args = dict(ARGS, project_id=pid)
    attempts = []
    report = dict(args=args, package_sha256=sha256(original).hexdigest(), attempts=attempts)
    launch = sim._run_calculix

    def save():
        Path("result.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")

    def counted(inp, *args, **kwargs):
        assert len(attempts) < 6
        attempt = deck_check(inp)
        attempts.append(attempt)
        save()
        start = perf_counter()
        code, log, frd = launch(inp, *args, **kwargs)
        lines = log.splitlines()
        warnings = [" ".join(lines[i:i+3]).strip() for i, line in enumerate(lines) if "*WARNING" in line.upper()]
        attempt.update(exit_code=code, seconds=perf_counter()-start, warnings=warnings)
        print(attempt, flush=True)
        return code, log, frd

    start = perf_counter()
    with patch.object(sim, "_run_calculix", counted):
        response = asyncio.run(server.call_tool("opt_sizing_sweep", args))
    report["mcp_seconds"] = perf_counter()-start
    result = json.loads(getattr(response, "content", response)[0].text)
    report["package_unchanged"] = package.read_bytes() == original
    save()
    assert "review_file" in result, result
    saved = json.loads((package.parent.parent / result["review_file"]).read_text(encoding="utf-8"))
    review = report["edit_review"] = saved["edit_review"]
    report["review_readback_matches"] = review == result["edit_review"]
    save()
    assert report["package_unchanged"] and report["review_readback_matches"]
    assert review["solve_count"] == len(attempts) == 6
    assert review["verified"] and review["recommended"]["value"] == ARGS["values"][0]
    for row in [review["baseline"], *review["proposals"]]:
        print(row["value"], row["reason"], row.get("metrics"))


if __name__ == "__main__":
    settings = Settings.from_env()
    server = _build_mcp_server(compact_surface=False)
    asyncio.run(server.call_tool("aieng_guide", {"topic": "cae"}))
    assert "opt_sizing_sweep" in [t.name for t in asyncio.run(server.list_tools())]
    pid, pkg = prepare(settings)
    if sys.argv[1] == "--mesh":
        preflight(settings, pkg)
    else:
        trial(server, pid, pkg)
