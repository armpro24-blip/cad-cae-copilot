"""Run in aieng311. Supply input STEP and a fresh output JSON path."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import build123d as b
import gmsh
import numpy as np


def require(condition, message):
    if not condition:
        raise ValueError(message)


def geometry(step):
    part = b.import_step(step)
    require(part.is_valid and len(part.solids()) == len(part.shells()) == 1,
            "Expected one valid solid without inner shells")
    for filename, expected in [("stock.step", part.volume), ("protected.step", 7488)]:
        reference = b.import_step(Path(__file__).with_name(filename))
        common = part & reference
        require(common is not None and abs(common.volume - expected) < 1e-5,
                f"Intersection volume mismatch: {filename}")
    return part.volume


def prepare(step, directory):
    m = gmsh.model
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.option.setNumber("Mesh.MeshSizeMax", 3)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 22)
    gmsh.option.setNumber("Mesh.ElementOrder", 2)
    m.occ.importShapes(str(step))
    m.occ.synchronize()
    require(len(m.getEntities(3)) == 1, "Gmsh expected one volume")
    m.mesh.generate(3)
    require(list(m.mesh.getElementTypes(3)) == [11], "Expected only quadratic tetrahedra")
    ids, xyz, _ = m.mesh.getNodes()
    nodes = dict(zip(ids, xyz.reshape(-1, 3)))
    elements, conn = m.mesh.getElementsByType(11)
    require(len(elements) and set(conn) == set(ids), "Empty or unused nodes")
    jac = m.mesh.getElementQualities(elements, "minDetJac").min()
    require(np.isfinite(jac) and jac > 0, f"Bad minimum Jacobian {jac}")

    areas = np.zeros(3)  # left foot, right foot, pad
    supports = [set(), set()]
    loads = defaultdict(float)
    _, triangles = m.mesh.getElementsByType(9)
    for face in triangles.reshape(-1, 6):
        points = np.array([nodes[i] for i in face])
        if max(abs(points[:, 2])) < 1e-6:
            region = int(points[:, 0].mean() > 60)
            supports[region].update(face)
        elif max(abs(points[:, 2] - 53)) < 1e-6:
            region = 2
        else:
            continue
        a, c, d = points[:3]
        require(np.max(abs(points[3:] - np.array([a+c, c+d, d+a])/2)) < 1e-6,
                "Non-affine boundary triangle")
        area = np.linalg.norm(np.cross(c-a, d-a))/2
        areas[region] += area
        if region == 2:
            # Consistent quadratic traction: corners integrate to zero.
            for i in face[3:]:
                loads[i] -= 1000 * area / (576 * 3)
    fixed = supports[0] | supports[1]
    require(all(supports) and fixed == {i for i, p in nodes.items() if abs(p[2]) < 1e-6},
            "Incomplete supports")
    require(np.allclose(areas, [384, 384, 576], atol=1e-6, rtol=0), str(areas))
    require(abs(sum(loads.values()) + 1000) < 1e-7, "Bad resultant")

    with (directory / "job.inp").open("w") as deck:
        def line(*values):
            print(*values, sep=",", file=deck)

        line("*NODE,NSET=ALLN")
        for i, point in nodes.items():
            line(i, *(f"{v:.12g}" for v in point))
        line("*ELEMENT,TYPE=C3D10,ELSET=BODY")
        for i, row in zip(elements, conn.reshape(-1, 10)):
            line(i, *row[:8], row[9], row[8])  # CCX swaps last two midsides
        line("*NSET,NSET=FIX")
        for i in sorted(fixed):
            line(i)
        line("*MATERIAL,NAME=AL\n*ELASTIC\n69000.,0.33\n*DENSITY\n2.7E-9")
        line("*SOLID SECTION,ELSET=BODY,MATERIAL=AL\n*BOUNDARY\nFIX,1,3")
        line("*STEP\n*STATIC\n*CLOAD")
        for i, force in loads.items():
            line(i, 3, f"{force:.12g}")
        line("*NODE PRINT,NSET=ALLN\nU\n*NODE PRINT,NSET=FIX,TOTALS=ONLY\nRF\n*END STEP")
    return nodes, fixed, dict(gmsh=gmsh.__version__, target_mm=3, nodes=len(ids),
                             C3D10=len(elements), min_det_jac=jac,
                             foot_areas_mm2=areas[:2].tolist(), pad_area_mm2=areas[2],
                             fixed_nodes_by_foot=list(map(len, supports)),
                             load_z_N=sum(loads.values()))


def results(directory, nodes, fixed):
    raw = (directory / "ccx.log").read_bytes()
    log = raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf-8", errors="replace")
    require("Version 2.23" in log and "Job finished" in log and "*ERROR" not in log,
            "Check ccx.log for version or completion")
    lines = (directory / "job.dat").read_text().splitlines()
    start = next(i for i, s in enumerate(lines) if "displacements" in s)
    end = next(i for i, s in enumerate(lines) if "total force" in s)
    u = {}
    for line in lines[start+1:end]:
        if line.strip():
            node, x, y, z = line.split()
            u[int(node)] = np.array([x, y, z], dtype=float)
    require(u.keys() == nodes.keys() and np.isfinite(list(u.values())).all(),
            "Invalid displacement field")
    require(all(not u[i].any() for i in fixed), "Support moved")
    peak = max(u, key=lambda i: np.linalg.norm(u[i]))
    magnitude = np.linalg.norm(u[peak])
    require(np.isfinite(magnitude) and magnitude > 0, "Invalid peak")
    rf = np.array(next(s for s in lines[end+1:] if s.strip()).split(), dtype=float)
    require(rf.shape == (3,) and np.linalg.norm(rf - [0, 0, 1000]) < 0.001,
            f"Unbalanced reactions: {rf}")
    return dict(calculix="2.23", reaction_N=rf.tolist(), peak_mm=magnitude,
                peak_node=peak, peak_xyz_mm=nodes[peak].tolist(), peak_u_mm=u[peak].tolist())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["prepare", "finish"])
    parser.add_argument("step", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--baseline", type=Path, help="stock.json for candidate comparison")
    args = parser.parse_args()
    require(not args.output.exists(), "Use a fresh output path")
    directory = args.output.with_suffix(".work")
    metadata = directory / "mesh.json"
    digest = hashlib.sha256(args.step.read_bytes()).hexdigest()
    if args.stage == "prepare":
        directory.mkdir()
        volume = geometry(args.step)
        report = dict(step=args.step.name, sha256=digest, volume_mm3=volume, mass_g=volume * 0.0027)
        gmsh.initialize(readConfigFiles=False)
        try:
            nodes, fixed, mesh = prepare(args.step, directory)
        finally:
            gmsh.finalize()
        report.update(mesh)
        metadata.write_text(json.dumps([report, {int(i): p.tolist() for i, p in nodes.items()},
                                        list(map(int, fixed))], allow_nan=False))
        return
    report, coords, fixed = json.loads(metadata.read_text())
    require(report["sha256"] == digest, "STEP changed after meshing")
    nodes = {int(i): np.array(p) for i, p in coords.items()}
    report.update(results(directory, nodes, fixed))
    if args.baseline:
        stock = json.loads(args.baseline.read_text())
        ratio = report["peak_mm"] / stock["peak_mm"]
        report.update(peak_ratio=ratio, within_limit=bool(ratio <= 1.25),
                      mass_reduction_pct=100 * (1 - report["volume_mm3"] / stock["volume_mm3"]))
    output = json.dumps(report, indent=2, allow_nan=False)
    args.output.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
