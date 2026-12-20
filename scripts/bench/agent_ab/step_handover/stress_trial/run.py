"""In an empty temp directory: conda run -n aieng311 python -B <path>/run.py --solve.

Configure AIENG_CCX_CMD if ccx is not on PATH. Use --mesh for a solver-free
preflight. Append --thick to either mode for the 6 mm follow-up (thick.json).
Use --solve --automatic for the thick plates with production local decisions.
Compare equal-depth edge cuts
under axial tension. A 270-degree material corner should concentrate singular
stress; a semicircle has finite root radius. Neither predicts a numeric peak.
"""
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blind_suite"))
import common

common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
import cadquery as cq
from aieng.converters.mesh_convergence import MIN_RECOMMENDED_REFINEMENT_RATIO
from aieng.geometry.backend import OCCGeometryBackend
from aieng.simulation.surface_loads import parse_mesh
from app import project_io, simulation_runner as sim

METRIC = "max_von_mises_stress"


def prepare(settings, cut, thickness, force_n, *, strength=False):
    """Make one STEP solid and bind both full end faces in a fresh project."""
    plate = cq.Workplane("XY").moveTo(0, 0).lineTo(48, 0).lineTo(48, 22).lineTo(31, 22)
    if cut == "sharp":
        plate = plate.lineTo(24, 15).lineTo(17, 22)
        removed = 49
    else:
        plate = plate.threePointArc((24, 15), (17, 22))
        removed = math.pi * 49 / 2
    path = settings.projects_root / (cut + ".step")
    plate.lineTo(0, 22).close().extrude(thickness).val().exportStep(str(path))
    step = path.read_bytes()
    topology = OCCGeometryBackend().extract_topology(step)
    solid, = [e for e in topology["entities"] if e["type"] == "solid"]
    assert math.isclose(solid["volume"], (48 * 22 - removed) * thickness, rel_tol=1e-6)

    mappings = []
    for x, name, role in [(0, "base", "fixed_support"), (48, "tip", "load_application")]:
        face, = [e for e in topology["entities"] if e["type"] == "face"
                 and all(abs(v - x) < 1e-6 for v in e["bounding_box"][::3])]
        assert math.isclose(face["area"], 22 * thickness)
        mappings.append(dict(cae_entity=name.upper(), face_ids=[face["id"]],
                             maps_to=dict(feature_id=name, role=role)))
    setup = dict(material_name="Al",
                 materials=dict(Al=dict(youngs_modulus_mpa=69000, poisson_ratio=0.33, density_kg_m3=2700)),
                 boundary_conditions=[dict(target_feature="base", type="fixed", dof_start=1, dof_end=3)],
                 loads=[dict(target_feature="tip", type="force", value_n=force_n, direction=[1, 0, 0])])
    if strength:
        root, = [e for e in topology["entities"] if e.get("surface_type") == "cylinder"]
        mappings.append(dict(cae_entity="ROOT", face_ids=[root["id"]],
                             maps_to=dict(feature_id="notch", role="analysis_region")))
        setup["materials"]["Al"]["yield_strength_mpa"] = 75  # Hypothetical test input.
    project = project_io.default_project(cut)
    project["aieng_file"] = "packages/plate.aieng"
    project_io.save_project(settings, project)
    package = project_io.project_dir(settings, project["id"]) / project["aieng_file"]
    with ZipFile(package, "x") as archive:
        archive.writestr("manifest.json", json.dumps({"name": cut}))
        if strength:
            archive.writestr("graph/feature_graph.json", json.dumps({"features": [
                {"id": "notch", "geometry_refs": {"faces": [root["id"]]}},
            ]}))
            archive.writestr("task/design_targets.yaml", json.dumps({"targets": [
                {"target_id": "floor", "target_type": "minimum_safety_factor", "threshold": 1.5},
                {"target_id": "mass", "target_type": "mass_reduction_percent", "threshold": 5},
            ]}))
        archive.writestr("geometry/model.step", step)
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr("simulation/setup.yaml", json.dumps(setup))
        mapping = dict(mappings=mappings)
        if strength:
            from aieng.simulation.cae_mapping_writer import finalize_cae_mapping, METHOD_POINTER
            mapping = finalize_cae_mapping(mapping, method=METHOD_POINTER)
        archive.writestr("simulation/cae_mapping.json", json.dumps(mapping))
    return project["id"], path, package


def study(settings, project_id, package, sizes, force_n, *, automatic=False):
    from app.mesh_convergence_runner import run_mesh_convergence

    attempts = []
    launch = sim._run_calculix

    def checked_launch(inp, *args, **kwargs):
        assert len(attempts) < (5 if automatic else 3), "launch cap including retries"
        deck = inp.read_text()
        assert "69000, 0.33" in deck and "BASE, 1, 3, 0.0" in deck
        nodes, tets, sets = parse_mesh(deck)
        assert tets and all(kind == "C3D10" for _, kind, _ in tets)
        assert sets["BASE"] and all(abs(nodes[i][0]) < 1e-6 for i in sets["BASE"])
        forces = []
        for line in deck.split("*CLOAD")[1].split("*")[0].strip().splitlines():
            node, dof, force = line.split(",")
            assert int(dof) == 1 and math.isclose(nodes[int(node)][0], 48)
            forces.append(float(force))
        assert math.isclose(sum(forces), force_n, abs_tol=0.001)
        record = dict(c3d10=len(tets), loaded_nodes=len(forces), force_x_N=sum(forces))
        attempts.append(record)
        result = launch(inp, *args, **kwargs)
        record["exit_code"] = result[0]
        return result

    sim._run_calculix = checked_launch
    try:
        options = {} if automatic else {"auto_local": False}
        report = run_mesh_convergence(settings, project_id, mesh_sizes=sizes, metrics=[METRIC], **options)
    finally:
        sim._run_calculix = launch
    rows = []
    for solve in report["solves"]:
        peak = solve.get("stress_peak")
        stress = solve["metrics"].get(METRIC)
        row = {k: solve[k] for k in ("size", "solve_status", "node_count", "element_count", "assumed_properties")}
        row.update(peak_mpa=stress, stress_peak=peak, warning_count=len(solve["warnings"]),
                   band=(solve.get("mesh_accuracy") or {}).get("band"))
        if peak and peak.get("location_mm"):
            x, y, z = peak["location_mm"]
            row["distance_to_root_line_mm"] = math.hypot(x - 24, y - 15)
            row["matches_metric"] = math.isclose(stress, peak["value_mpa"], rel_tol=1e-5)
        rows.append(row)
    analysis = report["convergence"][METRIC]
    with ZipFile(package) as archive:
        saved = json.loads(archive.read(report["artifact_path"]))
        assert saved["stress_diagnosis"] == report["stress_diagnosis"]
        if automatic:
            assert saved["local_probe"] == report["local_probe"]
            assert report["stress_diagnosis"]["withhold_reinforcement"] is True
            assert len(analysis["levels"]) == 3
    extra = {"local_probe": report["local_probe"]} if automatic else {}
    return dict(**extra, attempts=attempts, solves=rows, overall_verdict=report["overall_verdict"],
                convergence={k: analysis.get(k) for k in (
                    "verdict", "asymptotic_range", "non_monotonic", "gci_fine_percent")},
                stress_diagnosis=report.get("stress_diagnosis"))


def main():
    automatic = sys.argv[2:] == ["--automatic"]
    thick = automatic or sys.argv[2:] == ["--thick"]
    output = Path("automatic.json" if automatic else "thick.json" if thick else "result.json")
    if (not __debug__ or sys.argv[1:2] not in (["--mesh"], ["--solve"])
            or (sys.argv[2:] and not thick) or os.path.lexists(output)):
        raise SystemExit("Use (--mesh | --solve) [--thick | --automatic] in an empty directory with assertions enabled")
    thickness, sizes = (6, [3.8, 2.9, 1.55]) if thick else (1.2, [2.45, 1.52, 0.9])
    force_n = 10 * 22 * thickness  # 10 MPa gross axial stress
    results = {}
    with TemporaryDirectory() as tmp:
        settings = SimpleNamespace(projects_root=Path(tmp))
        for cut in ("sharp", "round"):
            project_id, path, package = prepare(settings, cut, thickness, force_n)
            if sys.argv[1] == "--mesh":
                previous = None
                for size in sizes:
                    with TemporaryDirectory() as work:
                        mesh = sim._mesh_with_gmsh(path, Path(work), size)
                        nodes, tets, _ = parse_mesh(mesh.read_text())
                        band = sim.assess_mesh_accuracy(nodes, tets[0][1], size)["band"]
                        ratio = (len(tets) / previous) ** (1 / 3) if previous else None
                        print(cut, size, len(nodes), len(tets), tets[0][1], band, ratio)
                        if thick:
                            assert band == "reliable"
                            assert ratio is None or ratio >= MIN_RECOMMENDED_REFINEMENT_RATIO
                        previous = len(tets)
            else:
                results[cut] = study(settings, project_id, package, sizes, force_n, automatic=automatic)
    if results:
        with output.open("x", encoding="utf-8") as out:
            json.dump(results, out, indent=2, allow_nan=False)
            out.write("\n")


if __name__ == "__main__":
    main()
