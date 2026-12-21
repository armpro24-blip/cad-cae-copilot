"""Run with Python, editable aieng, numpy, gmsh 4.15.2 and a ccx executable argument.

Exit 0 only for both numerical checks verified; 2 for unresolved.
Study plan D-20261221-140218-69ed3c76e104077c, fixed before solves.
"""
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import gmsh
import numpy as np
from aieng.converters.mesh_convergence import analyze_mesh_convergence

STEP = Path(__file__).with_name("bridge.step")
DIGEST = "6b5b64ee96f7b11b2d803fd2f77c3d300d98dc9b5b8a96d684c131a064f6988f"
SIZES = (6., 4., 3., 2.2)
LIMITS = {"uz_upper_mm": .120, "vm_mpa": 100.}
EDGES = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def decide(rows):
    """Apply the rolling three-grid guard independently to each brief metric."""
    grids = rows[-3:]
    ratios = [(b["element_count"]/a["element_count"])**(1/3)
              for a, b in zip(grids, grids[1:])]
    # Equivalent sites under reflections in the two symmetry planes only.
    peaks = [np.abs(r["peak_mm"]) for r in grids]
    drift = max(np.linalg.norm(a-b) for a, b in itertools.combinations(peaks, 2))
    result = {"ratios": ratios, "folded_drift_mm": drift}
    for key, limit in LIMITS.items():
        report = analyze_mesh_convergence([
            dict(size=r["size"], element_count=r["element_count"], value=r[key])
            for r in grids])
        metric = {k: report.get(k) for k in (
            "verdict", "apparent_order", "gci_fine_percent", "asymptotic_range")}
        gci, p = metric["gci_fine_percent"], metric["apparent_order"]
        fine = grids[-1][key]
        change = abs(fine-grids[-2][key])
        # Do not let a high fitted order erase the last observed change.
        upper = fine + max(change, fine*gci/100) if gci is not None else None
        metric.update(limit=limit, last_change=change, guarded_upper=upper, verified=bool(
            len(grids) == 3 and min(ratios) >= 1.3 and
            metric["verdict"] == "converged" and metric["asymptotic_range"]
            and p and 0 < p <= 4 and gci and 0 < gci <= 5 and upper <= limit
            and all(0 < r[key] <= limit for r in grids)
            and (key != "vm_mpa" or drift <= grids[-1]["size"])))
        result[key] = metric
    return result


def support_distance(points):
    """Distance to planar rounded ends minus bore interiors (disjoint cutouts)."""
    x, y, z = np.abs(points.T)
    corner = np.hypot(np.maximum(x-84, 0), np.maximum(y-18, 0))-6
    hole = 4.5-np.hypot(x-75, y-12)
    return np.sqrt(z*z + np.maximum(60-x, 0)**2 + np.maximum(corner, 0)**2
                   + np.maximum(hole, 0)**2)


def shape(t):
    return np.r_[t*(2*t-1), [4*t[i]*t[j] for i, j in EDGES[:3 if len(t) == 3 else 6]]]


def pressure(x, faces):
    """Degree-five triangle quadrature integrates quadratic shape times planar Jacobian."""
    weights = np.zeros(len(x))
    xy = x[faces, :2]
    d = np.array([[-1,-1], [1,0], [0,1]])
    for p, w in [(1/3, .225/3), (.470142064105115, .132394152788506),
                 (.101286507323456, .125939180544827)]:
        for t in np.eye(3)*(1-3*p)+p:
            grad = np.vstack([d*(4*t[:, None]-1),
                              [4*(t[i]*d[j]+t[j]*d[i]) for i,j in EDGES[:3]]])
            jac = np.abs(np.linalg.det(grad.T @ xy))
            np.add.at(weights, faces, w*jac[:, None]*shape(t)/2)
    area = weights.sum()
    require(abs(area/(np.pi*18**2)-1) < .001, "incomplete pad")
    return area, -4000*weights/area


def mesh(h, *, size_field=None):
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        m = gmsh.model
        m.occ.importShapes(str(STEP.resolve()))
        m.occ.synchronize()
        require(len(m.getEntities(3)) == 1, "expected one solid")
        for key, value in [("MeshSizeMax", h), ("MeshSizeMin", h/8),
                           ("MeshSizeFromCurvature", 36/h), ("Algorithm3D", 1)]:
            gmsh.option.setNumber("Mesh."+key, value)
        if size_field is not None:
            size_field(m.mesh.field)
        m.mesh.generate(3)
        m.mesh.setOrder(2)
        types, (ids,), (nodes,) = m.mesh.getElements(3)
        require(types[0] == 11 and 0 < len(ids) <= 110000, "invalid mesh or mesh budget")
        quality = m.mesh.getElementQualities(ids, "minSJ").min()
        require(quality >= .1, "poor Jacobian")
        tags, coords, _ = m.mesh.getNodes()
        x = np.full((len(tags)+1, 3), np.nan)
        x[tags] = coords.reshape(-1, 3)
        require(np.isfinite(x[1:]).all(), "node indexing")
        # Gmsh reverses the last two midsides relative to CalculiX.
        tet = nodes.reshape(-1, 10)[:, [0,1,2,3,4,5,6,7,9,8]]
        tri = m.mesh.getElementsByType(9)[1].reshape(-1, 6)
        faces = tri[(np.abs(x[tri, 2]-30) < 1e-7).all(axis=1)]
        fixed = np.flatnonzero(support_distance(x) < 1e-7)
        require(len(fixed) and np.all(abs(x[fixed, 0]) >= 60-1e-7), "support")
        return x, tet, faces, fixed, quality
    finally:
        gmsh.finalize()


def deck(path, x, tet, fixed, force, faces):
    with path.open("w", encoding="ascii") as f:
        print("*NODE", file=f)
        np.savetxt(f, np.c_[np.arange(1, len(x)), x[1:]], fmt="%d,%.13g,%.13g,%.13g")
        print("*ELEMENT,TYPE=C3D10,ELSET=ALLT", file=f)
        np.savetxt(f, np.c_[np.arange(1, len(tet)+1), tet], fmt="%d", delimiter=",")
        print("*MATERIAL,NAME=AL\n*ELASTIC\n69000.,0.33\n*DENSITY\n2.7E-9\n"
              "*SOLID SECTION,ELSET=ALLT,MATERIAL=AL\n*BOUNDARY", file=f)
        for node in fixed:
            print(f"{node},1,3", file=f)
        print("*NSET,NSET=PAD", file=f)
        for node in np.unique(faces):
            print(node, file=f)
        print("*STEP\n*STATIC\n*CLOAD", file=f)
        for node in np.flatnonzero(force):
            print(f"{node},3,{force[node]:.14g}", file=f)
        print("*NODE PRINT,NSET=PAD\nU\n*EL PRINT,ELSET=ALLT\nS\n*END STEP", file=f)


def bounds(u):
    """Nodal lower and Bernstein convex-hull upper for |Uz| on all six-node faces."""
    lower = abs(u).max()
    controls = 2*u[:, 3:] - (u[:, :3]+u[:, [1,2,0]])/2
    return lower, max(lower, abs(controls).max())


def extract(path, x, tet, faces):
    data = path.read_text(encoding="ascii")
    disp, stress = data.split(" stresses (elem, integ.pnt.")
    values = np.loadtxt(io.StringIO(disp.split("displacements (")[-1]), skiprows=1)
    u = np.full(len(x), np.nan)
    u[values[:, 0].astype(int)] = values[:, 3]
    require(np.isfinite(u[faces]).all(), "missing pad displacements")
    lower, upper = bounds(u[faces])
    s = np.loadtxt(io.StringIO(stress), skiprows=1).reshape(len(tet), 4, 8)
    require(np.isfinite(s).all() and (s[:,:,0] == np.arange(1,len(tet)+1)[:,None]).all()
            and (s[:,:,1] == np.arange(1,5)).all(), "missing or unordered stresses")
    a,b,c,d,e,f = s[:,:,2:].reshape(-1,6).T
    vm = np.sqrt(((a-b)**2+(b-c)**2+(c-a)**2)/2 + 3*(d*d+e*e+f*f))
    t = np.eye(4)*np.sqrt(.2)+(1-np.sqrt(.2))/4
    points = (np.array([shape(row) for row in t]) @ x[tet]).reshape(-1,3)
    distance = support_distance(points)
    eligible = distance >= 5
    require(eligible.any() and np.isfinite(vm).all() and lower > 0, "invalid response")
    i = np.where(eligible, vm, -1).argmax()
    return dict(uz_lower_mm=lower, uz_upper_mm=upper, vm_mpa=vm[i],
                peak_mm=points[i].tolist(), distance_mm=distance[i],
                eligible=int(eligible.sum()), element=int(i//4+1), ip=int(i%4+1))


def solve(ccx, h):
    return solve_mesh(ccx, h, mesh(h))


def solve_mesh(ccx, h, grid):
    """Solve an already inspected mesh using the original brief and outputs."""
    x, tet, faces, fixed, quality = grid
    area, force = pressure(x, faces)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        deck(path/"study.inp", x, tet, fixed, force, faces)
        run = subprocess.run([ccx, "study"], cwd=tmp, capture_output=True, timeout=600,
                             env=dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1"))
        require(run.returncode == 0 and b"Job finished" in run.stdout
                and b"*ERROR" not in run.stdout, f"ccx failed: {run.stdout[-400:]!r}")
        result = extract(path/"study.dat", x, tet, faces)
    return dict(size=h, element_count=len(tet), nodes=len(x)-1, minSJ=quality,
                fixed=len(fixed), pad_faces=len(faces), area_mm2=area,
                force_z_N=force.sum(), **result)


def main(ccx):
    require(hashlib.sha256(STEP.read_bytes()).hexdigest() == DIGEST, "wrong STEP")
    rows, trace = [], []
    verified = False
    for h in SIZES:
        try:
            rows.append(solve(ccx, h))
            if len(rows) >= 3:
                trace.append(decide(rows))
                if all(trace[-1][key]["verified"] for key in LIMITS):
                    verified = True
                    break
        except Exception as exc:
            print(f"Unresolved at {h} mm: {exc}", file=sys.stderr)
            trace.append({"stop": "invalid or unavailable evidence", "size": h})
            break
    print(json.dumps(dict(step_sha256=DIGEST, gmsh=gmsh.__version__, rows=rows,
                          trace=trace, verified=verified), indent=2, allow_nan=False))
    return 0 if verified else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
