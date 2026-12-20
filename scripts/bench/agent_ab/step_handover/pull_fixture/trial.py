"""Run in fresh temp cwd: conda run -n aieng311 python -B <path>/trial.py --mesh or --solve."""
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blind_suite"))
import common

common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
import cadquery as cq
from aieng.geometry.backend import OCCGeometryBackend
from aieng.simulation.surface_loads import parse_mesh
from app import project_io, simulation_runner as sim
from app.mesh_convergence_runner import make_default_evaluate_size, run_mesh_convergence
from app.sizing_sweep_runner import screen_variant

ACCESS = {"tool_diameter_mm": 6, "directions": [[0, 0, 1], [0, 0, -1]]}

SIZES = [8, 5, 3.2]
DEPTHS = dict(stock=0, control=12, deep=7, moderate=4)
LIMITS = dict(max_displacement=0.015, max_von_mises_stress=60)
SETUP = dict(material_name="Al",
             materials=dict(Al=dict(youngs_modulus_mpa=69000, poisson_ratio=0.33, density_kg_m3=2700)),
             boundary_conditions=[dict(target_feature="base", type="fixed", dof_start=1, dof_end=3)],
             loads=[dict(target_feature="tip", type="force", value_n=6000, direction=[1, 0, 0])])


def block(x, length):
    return cq.Workplane("XY").box(length, 32, 24, centered=False).translate((x, 0, 0))


def prepare(settings, name, d):
    """Cut mirrored open side profiles with two tangent R10 arcs per transition."""
    part = block(0, 80)
    span = math.sqrt(40*d - d*d)
    if d:
        # Z through profile; monotone ramps, minimum concave radius 10 > tool radius 3.
        assert 0 < d < 20 and 70 - 2*span > 6 and 32 - 2*d > 0
        a = 10*math.sin(math.acos(1 - d/20)/2)
        b = 10 - math.sqrt(100 - a*a)
        left, right = 5 + span, 75 - span
        cut = (cq.Workplane("XY").moveTo(5, 0)
               .threePointArc((5+a, b), (5+span/2, d/2))
               .threePointArc((left-a, d-b), (left, d)).lineTo(right, d)
               .threePointArc((right+a, d-b), (75-span/2, d/2))
               .threePointArc((75-a, b), (75, 0))
               .lineTo(75, -2).lineTo(5, -2).close().extrude(24))
        part = part.cut(cut).cut(cut.mirror("XZ", (0, 16, 0)))
    path = settings.projects_root / (name + ".step")
    part.val().exportStep(str(path))
    solid, = cq.importers.importStep(str(path)).solids().vals()
    volume = (80*32 - 2*d*(70-span))*24
    assert solid.isValid() and math.isclose(solid.Volume(), volume)
    for x in (0, 75):
        assert math.isclose(solid.intersect(block(x, 5).val()).Volume(), 5*32*24)
    arcs = [f for f in solid.Faces() if f.geomType() == "CYLINDER"]
    assert len(arcs) == (8 if d else 0)
    assert all(math.isclose(f._geomAdaptor().Radius(), 10) for f in arcs)
    step = path.read_bytes()
    topology = OCCGeometryBackend().extract_topology(step)
    mappings = []
    for x, label, role in [(0, "base", "fixed_support"), (80, "tip", "load_application")]:
        face, = [e for e in topology["entities"] if e["type"] == "face"
                 and all(abs(v - x) < 1e-6 for v in e["bounding_box"][::3])]
        assert math.isclose(face["area"], 768)
        mappings.append(dict(cae_entity=label.upper(), face_ids=[face["id"]],
                             maps_to=dict(feature_id=label, role=role)))
    project = project_io.default_project(name)
    project["aieng_file"] = "packages/pull.aieng"
    project_io.save_project(settings, project)
    package = project_io.project_dir(settings, project["id"]) / project["aieng_file"]
    with ZipFile(package, "x") as archive:
        archive.writestr("manifest.json", json.dumps({"name": name}))
        archive.writestr("geometry/model.step", step)
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr("simulation/setup.yaml", json.dumps(SETUP))
        archive.writestr("simulation/cae_mapping.json", json.dumps(dict(mappings=mappings)))
    evidence = dict(depth_mm=d, neck_mm=32-2*d, mass_g=solid.Volume()*0.0027,
                    R10_faces=len(arcs), full_end_blocks=True, single_valid_solid=True)
    return path, project["id"], package, evidence


def screen(step):
    stl = step.with_suffix(".stl")
    cq.importers.importStep(str(step)).val().exportStl(str(stl))
    return screen_variant(stl.read_bytes(), ACCESS)["cnc_access"]


def preflight():
    with TemporaryDirectory() as tmp:
        settings = SimpleNamespace(projects_root=Path(tmp))
        for name, d in DEPTHS.items():
            path, _, _, evidence = prepare(settings, name, d)
            print(name, evidence)
            previous = None
            for h in SIZES[:1 if name == "control" else 3]:
                with TemporaryDirectory() as work:
                    quality = {}
                    mesh = sim._mesh_with_gmsh(path, Path(work), h, element_order=2, quality_out=quality)
                    nodes, tets, _ = parse_mesh(mesh.read_text())
                    band = sim.assess_mesh_accuracy(nodes, tets[0][1], h)["band"]
                    ratio = (len(tets)/previous)**(1/3) if previous else None
                    print(h, len(nodes), len(tets), band, ratio, quality["min_scaled_jacobian"])
                    previous = len(tets)


def check_deck(inp):
    deck = inp.read_text()
    assert "69000, 0.33" in deck and "BASE, 1, 3, 0.0" in deck
    nodes, tets, sets = parse_mesh(deck)
    assert tets and all(kind == "C3D10" for _, kind, _ in tets)
    base = {i for i, p in nodes.items() if abs(p[0]) < 1e-6}
    assert base and base == set(sets["BASE"])
    loads = {}
    for line in deck.split("*CLOAD")[1].split("*")[0].strip().splitlines():
        node, dof, force = line.split(",")
        i = int(node)
        assert int(dof) == 1 and math.isclose(nodes[i][0], 80) and i not in loads
        loads[i] = float(force)
    total = sum(loads.values())
    assert len(loads) > 3 and math.isclose(total, 6000, abs_tol=0.001)
    for axis, center in [(1, 16), (2, 12)]:
        assert math.isclose(sum(nodes[i][axis]*f for i, f in loads.items())/total, center,
                            abs_tol=0.001)
    return dict(fixed_nodes=len(base), loaded_nodes=len(loads), total_N=total, elements=len(tets))


def trial():
    """Screen all profiles; replay cached rows for project convergence without relaunching."""
    output = Path("result.json")
    common.require_empty()
    cases = {}
    attempts = []
    report = dict(stock_mm=[80, 32, 24], protected_end_mm=5, tool_diameter_mm=6,
                  machining="Open side profiles from +Z, through 24 mm; requires adequate flute length",
                  setup=SETUP, limits=LIMITS, units="mm, MPa", targets_mm=SIZES,
                  launch_cap=10, attempts=attempts, cases=cases, selected=None)
    launch = sim._run_calculix

    def save():
        output.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")

    def checked_launch(inp, *args, **kwargs):
        assert len(attempts) < 10
        record = dict(case=name, target_mm=h, **check_deck(inp))
        attempts.append(record)
        save()
        result = launch(inp, *args, **kwargs)
        record["exit_code"] = result[0]
        return result

    with TemporaryDirectory() as tmp, patch.object(sim, "_run_calculix", checked_launch):
        settings = SimpleNamespace(projects_root=Path(tmp))
        designs = {key: prepare(settings, key, d) for key, d in DEPTHS.items()}
        for name, (step, pid, package, case) in designs.items():
            cases[name] = case
            case["cnc_access"] = screen(step)
            if case["cnc_access"]["status"] != "clear":
                case["decision"] = "reject: access not clear"
                save()
                continue
            rows = case["solves"] = []
            evaluate = make_default_evaluate_size(package, timeout=180, inspect_stress_peak=True)
            for h in SIZES:
                row = evaluate(h)
                rows.append(row)
                print(name, h, row["solve_status"], row["metrics"], row.get("error"), flush=True)
                save()
                if row["solve_status"] != "success":
                    raise RuntimeError("Solve failed; inspect result.json")
                peak = row["stress_peak"]
                assert peak["examined"] and math.isclose(peak["value_mpa"],
                    row["metrics"]["max_von_mises_stress"], rel_tol=1e-5)
                assert row["mesh_accuracy"]["band"] == "reliable"
                failed = [k for k, limit in LIMITS.items() if not 0 < row["metrics"][k] <= limit]
                if failed:
                    case["decision"] = "reject: " + ", ".join(failed)
                    break
                if name == "control":
                    case["decision"] = "screen only; expected stiffness failure not reproduced"
                    break
            else:
                cached = {r["size"]: r for r in rows}
                study = run_mesh_convergence(settings, pid, mesh_sizes=SIZES,
                                             evaluate_value=cached.__getitem__, auto_local=False)
                for key in ("overall_verdict", "convergence", "stress_diagnosis"):
                    case[key] = study[key]
                case["decision"] = ("verified" if study["overall_verdict"] == "converged"
                                    else "hold: grid sequence exhausted without joint convergence")
            print(case["decision"], flush=True)
            save()
        if cases["stock"]["decision"] == "verified":
            eligible = [k for k in ("deep", "moderate") if cases[k]["decision"] == "verified"]
            if eligible:
                winner = min(eligible, key=lambda k: cases[k]["mass_g"])
                report["selected"] = winner
                Path("final.step").write_bytes(designs[winner][0].read_bytes())
        save()


if __name__ == "__main__":
    if __debug__ and sys.argv[1:] == ["--mesh"]:
        preflight()
    elif __debug__ and sys.argv[1:] == ["--solve"]:
        trial()
    else:
        raise SystemExit("Use --mesh or --solve with assertions enabled")
