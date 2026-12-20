"""In an empty directory: conda run -n aieng311 python -B <path>/order_probe.py --probe."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import common

common.single_thread()
from build123d import Align, Box, export_step
from aieng.geometry.backend import OCCGeometryBackend
from aieng.simulation.surface_loads import parse_mesh
from app.adaptive_convergence import refinement_skip
from app.simulation_runner import _mesh_with_gmsh

# Frozen before consulting the selector. Only the force direction changes.
DIMENSIONS = (80, 16, 16)
SIZES = [4, 2.6, 1.65]
CAP = 90000
SOLVES = 6
FORCE = 100
DIRECTIONS = {"axial": [1, 0, 0], "transverse": [0, 0, -1]}
AL = {"youngs_modulus_mpa": 69000, "poisson_ratio": 0.33, "density_kg_m3": 2700}


def end_mapping(topology):
    """Match the two complete end faces in the imported STEP."""
    mappings = []
    for name, x, role in (("base", 0, "fixed_support"), ("tip", DIMENSIONS[0], "load_application")):
        face, = (e for e in topology["entities"] if e["type"] == "face"
                 and e["area"] == DIMENSIONS[1] * DIMENSIONS[2]
                 and all(abs(v - x) < 1e-6 for v in e["bounding_box"][::3]))
        mappings.append({"cae_entity": name.upper(), "face_ids": [face["id"]],
                         "maps_to": {"feature_id": name, "role": role}})
    return {"mappings": mappings}


def mesh_counts(step):
    """Check all linear refinements and measure quadratic cost on the first grid."""
    rows = []
    previous = None
    for order, kind, sizes in [(1, "C3D4", SIZES), (2, "C3D10", SIZES[:1])]:
        for size in sizes:
            quality = {}
            mesh = _mesh_with_gmsh(step, step.parent, size, element_order=order, quality_out=quality)
            nodes, tets, _ = parse_mesh(mesh.read_text())
            assert 0 < len(tets) == quality["element_count"] <= CAP
            assert not quality["inverted_element_count"] and quality["min_scaled_jacobian"] > 0
            assert all(t == kind for _, t, _ in tets)
            if order == 1:
                assert not refinement_skip(len(tets), previous, CAP)
                previous = len(tets)
            rows.append(dict(size_mm=size, element_type=kind, elements=len(tets), nodes=len(nodes)))
    return rows


def main():
    if sys.argv[1:] != ["--probe"] or not __debug__ or any(Path.cwd().iterdir()):
        raise SystemExit("Use --probe in an empty directory with assertions enabled")
    cases = {}
    with TemporaryDirectory() as tmp:
        step = Path(tmp) / "bar.step"
        export_step(Box(*DIMENSIONS, align=(Align.MIN, Align.CENTER, Align.CENTER)), step)
        data = step.read_bytes()
        topology = OCCGeometryBackend().extract_topology(data)
        mapping = end_mapping(topology)
        meshes = mesh_counts(step)
        from app.initial_order import choose_initial_order

        for name, direction in DIRECTIONS.items():
            setup = {
                "material_name": "Al", "materials": {"Al": AL},
                "boundary_conditions": [{"target_feature": "base", "type": "fixed",
                                         "dof_start": 1, "dof_end": 3}],
                "loads": [{"target_feature": "tip", "type": "force",
                           "value_n": FORCE, "direction": direction}],
            }
            pkg = step.with_name(name + ".aieng")
            with ZipFile(pkg, "x") as archive:
                archive.writestr("geometry/model.step", data)
                archive.writestr("geometry/topology_map.json", json.dumps(topology))
                archive.writestr("simulation/setup.yaml", json.dumps(setup))
                archive.writestr("simulation/cae_mapping.json", json.dumps(mapping))
            choice = choose_initial_order(pkg, SIZES.copy(), max_elements=CAP, max_solves=SOLVES)
            assert choice["element_order"] in (1, 2) and choice["reason"]
            cases[name] = dict(direction=direction, element_order=choice["element_order"],
                               reason=choice["reason"])

    report = dict(dimensions_xyz_mm=DIMENSIONS, aluminum=AL, force_N=FORCE,
                  support="Fixed XYZ on x=0 centered at origin; force distributed on opposite face.",
                  schedule_mm=SIZES, max_elements=CAP, max_solves=SOLVES, meshes=meshes, cases=cases,
                  limitations="Pre-solve only. Node counts proxy cost, not timings. "
                              "No accuracy or convergence claim; only C3D4 refinement checked.")
    with Path("order_probe.json").open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, allow_nan=False)
        out.write("\n")


if __name__ == "__main__":
    main()
