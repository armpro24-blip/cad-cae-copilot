"""Run python repair.py in a fresh copy beside the supplied files (aieng311)."""
import json
from pathlib import Path
import sys
from unittest.mock import patch

import gmsh
import numpy as np

import judge

model = gmsh.model
mesh = model.mesh
generate = mesh.generate
report = {}


def measure(tags, cells, xyz, affected):
    summary = {}
    for key in ("minDetJac", "minSJ", "minSICN", "minSIGE", "gamma"):
        q = mesh.getElementQualities(tags, key)
        judge.require(np.isfinite(q).all() and q.min() > 0, key)
        summary[key] = dict(
            min=float(q.min()), worst_id=int(tags[q.argmin()]),
            p01_percent_p1_percent_p5_percent_median=np.percentile(q, [.1, 1, 5, 50]).tolist(),
            affected=q[affected].tolist(), unaffected_min=float(np.delete(q, affected).min()))
        if key in ("minSJ", "minSICN"):
            summary[key]["below"] = {str(t): int((q < t).sum()) for t in (.01, .05, .1, .2, .3)}
    # Sample the entire affected six-node cylinder face including all edges.
    uv = np.array([(i, j) for i in range(101) for j in range(101-i)]) / 100
    a, b = uv.T
    c = 1-a-b
    shape = np.column_stack([a*(2*a-1), b*(2*b-1), c*(2*c-1), 4*a*b, 4*b*c, 4*c*a])
    _, triangles = mesh.getElementsByType(9)
    faces = triangles.reshape(-1, 6)
    errors = []
    for i in affected:
        pts = xyz[cells[i]]
        center = [73, 15 if pts[:, 1].mean() < 42 else 69]
        for face in faces[np.isin(faces, cells[i]).all(axis=1)]:
            xy = xyz[face, :2]
            if np.allclose(np.linalg.norm(xy-center, axis=1), 7, atol=1e-8, rtol=0):
                errors.append(float(abs(np.linalg.norm(shape @ xy-center, axis=1)-7).max()))
    judge.require(len(errors) == 2, "Unexpected cylinder patch")
    summary["max_sampled_radial_error_mm_by_face"] = errors
    summary["gmsh_volume_mm3_not_integrated_C3D10"] = float(mesh.getElementQualities(tags, "volume").sum())
    return summary


def repair(dim):
    generate(dim)
    tags, conn = mesh.getElementsByType(11)
    cells = conn.reshape(-1, 10)
    ids, coords, _ = mesh.getNodes()
    xyz = np.zeros((int(ids.max())+1, 3))
    xyz[ids] = coords.reshape(-1, 3)
    lines = Path("baseline.inp").read_text().splitlines()
    _, el, fix = [i for i, line in enumerate(lines) if line.startswith("*")][:3]
    nodes = np.loadtxt(lines[1:el], delimiter=",")
    elems = np.loadtxt(lines[el+1:fix], delimiter=",", dtype=int)
    judge.require(np.array_equal(nodes[:, 0], ids) and
                  np.allclose(nodes[:, 1:], xyz[ids], atol=1e-9, rtol=0) and
                  np.array_equal(elems, np.column_stack([tags, cells[:, :8], cells[:, 9], cells[:, 8]])),
                  "Gmsh regeneration differs from supplied mesh")
    affected = np.flatnonzero(mesh.getElementQualities(tags, "minSICN") < .01)
    judge.require(len(affected) == 2, "Expected two tangent tips")
    report.update(nodes=len(ids), C3D10=len(tags), affected_ids=tags[affected].tolist(),
                  corner_centroids_mm=xyz[cells[affected, :4]].mean(axis=1).tolist(),
                  before=measure(tags, cells, xyz, affected), moves=[])
    # Only the top circular edge of each tip. Gmsh type 11 edge order.
    edges = [(0,1), (1,2), (2,0), (0,3), (2,3), (1,3)]
    for i in affected:
        cell = cells[i]
        for mid, pair in zip(cell[4:], edges):
            _, param, d, curve = mesh.getNode(mid)
            if d != 1 or model.getType(d, curve) != "Circle":
                continue
            ends = xyz[cell[list(pair)]]
            tip = ends[ends[:, 0].argmax()]
            judge.require(np.allclose(tip, [73, 22 if tip[1] < 42 else 62, 10]) and
                          np.count_nonzero(cells == mid) == 1, "Unexpected arc")
            start = model.getParametrization(1, curve, tip)
            # Shift from 50% to 58% of this arc, away from tangency.
            u = start + 1.16*(param-start)
            point = model.getValue(1, curve, u)
            report["moves"].append(dict(node=int(mid), tip_mm=tip.tolist(),
                                        old_mm=xyz[mid].tolist(), new_mm=point.tolist()))
            mesh.setNode(mid, point, u)
            xyz[mid] = point
    judge.require(len(report["moves"]) == 2, "Expected two arc nodes")
    report["after"] = measure(tags, cells, xyz, affected)


if __name__ == "__main__":
    with patch.object(mesh, "generate", repair), patch.object(
            sys, "argv", ["judge.py", "prepare", "final.step", "improved.json"]):
        judge.main()
    old = Path("baseline.inp").read_text().splitlines()
    new = Path("improved.work/job.inp").read_text().splitlines()
    changed = [int(y.split(",")[0]) for x, y in zip(old, new, strict=True) if x != y]
    judge.require(sorted(changed) == sorted(move["node"] for move in report["moves"]),
                  "Unexpected deck changes")
    meta, coords, fixed = json.loads(Path("improved.work/mesh.json").read_text())
    judge.require(len(coords) == report["nodes"] and len(fixed) == sum(meta["fixed_nodes_by_bore"])
                  and meta["min_det_jac"] == report["after"]["minDetJac"]["min"], "Bad metadata")
    report.update(gmsh=gmsh.__version__, step_sha256=meta["sha256"],
                  changed_deck_node_lines=changed, delta_nodes=0, delta_elements=0,
                  steps="In fresh supplied directory run python repair.py (aieng311). judge.prepare with two CAD arc midsides shifted to 58% from tangent tips. Only two coordinate lines differ.",
                  limits="Gmsh metrics before deck rounding. Radial errors sampled at 1/100 barycentric spacing. CAD exact at nodes; polynomial faces approximate circles and tip tangents. No FEA.")
    with Path("quality.json").open("x") as out:
        json.dump(report, out, indent=2, allow_nan=False)
