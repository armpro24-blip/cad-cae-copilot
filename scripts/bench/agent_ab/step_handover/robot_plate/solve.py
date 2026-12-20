"""One screened STEP, one quadratic tetrahedral mesh, one static CCX launch."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys

import gmsh
import numpy as np
from aieng.simulation.frd_result_extractor import parse_frd


def wall(x, y, r, xyz):
    m = gmsh.model
    bbox = [x-r, y-r, 0, x+r, y+r, 12]
    tag, = [t for d, t in m.getEntities(2)
            if m.getType(d, t) == "Cylinder" and np.allclose(m.getBoundingBox(d, t), bbox, atol=1e-5)]
    assert np.isclose(m.occ.getMass(2, tag), 24*np.pi*r)
    _, ids = m.mesh.getElementsByType(9, tag)
    triangles = ids.reshape(-1, 6)
    nodes = np.unique(ids)
    assert np.allclose(np.linalg.norm(xyz[nodes, :2]-[x,y], axis=1), r)
    # Consistent quadratic nodal forces using three-point quadrature on curved faces.
    pts, weights = m.mesh.getIntegrationPoints(9, "Gauss2")
    _, basis, _ = m.mesh.getBasisFunctions(9, pts, "Lagrange")
    _, jac, _ = m.mesh.getJacobians(9, pts, tag)
    areas = (jac.reshape(len(triangles), -1)*weights) @ basis.reshape(-1, 6)
    shares = np.zeros(len(xyz))
    np.add.at(shares, triangles, areas)
    assert abs(shares.sum()/(24*np.pi*r)-1) < .005
    return nodes, shares[nodes]


def prepare(path, h, geometry, deck):
    m = gmsh.model
    m.occ.importShapes(str(path))
    m.occ.synchronize()
    assert len(m.getEntities(3)) == 1
    for name, value in [("General.Terminal", 0), ("General.NumThreads", 1),
                        ("Mesh.MeshSizeMax", h), ("Mesh.MinimumCirclePoints", 14)]:
        gmsh.option.setNumber(name, value)
    mesh = m.mesh
    mesh.generate(3)
    mesh.setOrder(2)
    ids, coords, _ = mesh.getNodes()
    xyz = np.zeros((int(ids.max())+1, 3))
    xyz[ids] = coords.reshape(-1, 3)
    eids, nodes = mesh.getElementsByType(11)
    assert np.array_equal(np.unique(nodes), np.sort(ids))
    quality = {key: float(mesh.getElementQualities(eids, key).min())
               for key in ["minDetJac", "minSICN"]}
    print(len(ids), len(eids), quality, flush=True)
    assert min(quality.values()) > 0
    info = dict(h_mm=h, nodes=len(ids), C3D10=len(eids), minimum=quality, walls=[],
                step_sha256=geometry["after"]["sha256"], E_MPa=69000, nu=0.33)
    with deck.open("x") as f:
        print("*NODE", file=f)
        for i in ids:
            print(i, *(f"{v:.10g}" for v in xyz[i]), sep=",", file=f)
        print("*ELEMENT,TYPE=C3D10,ELSET=BODY", file=f)
        for i, row in zip(eids, nodes.reshape(-1, 10)):
            # Gmsh orders the final two midside nodes opposite to CCX.
            print(i, *row[:8], row[9], row[8], sep=",", file=f)
        print("*MATERIAL,NAME=AL\n*ELASTIC\n69000.,0.33\n*DENSITY\n2.7E-9", file=f)
        print("*SOLID SECTION,ELSET=BODY,MATERIAL=AL", file=f)
        for x, y, r, _ in geometry["bores_xy_r_keep_mm"]:
            group, areas = wall(x, y, r, xyz)
            force = -200 if x > 0 else -100 if x < 0 else 0
            info["walls"].append(dict(x=x, y=y, count=len(group), area_mm2=areas.sum(), Fz_N=force))
            if not x:
                print("*NSET,NSET=HUB", *group, "*BOUNDARY", "HUB,1,3",
                      "*STEP", "*STATIC", "*CLOAD", sep="\n", file=f)
            else:
                for i, load in zip(group, force*areas/areas.sum()):
                    print(f"{i},3,{load:.10g}", file=f)
        print("*NODE FILE\nU\n*NODE PRINT,NSET=HUB,TOTALS=ONLY\nRF\n*END STEP", file=f)
    return info, xyz


def solve(root, ccx, h):
    geometry = json.loads((root / "geometry.json").read_text())
    path = root / "after.step"
    assert geometry["screen"]["status"] == "clear"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == geometry["after"]["sha256"]
    out = root / f"h{h:g}"
    out.mkdir()
    gmsh.initialize()
    try:
        info, xyz = prepare(path, h, geometry, out / "plate.inp")
    finally:
        gmsh.finalize()
    env = dict(os.environ, OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="1")
    arpack = ccx.parents[1] / "mingw-w64/bin"
    env["PATH"] = os.pathsep.join([str(ccx.parent), str(arpack), env["PATH"]])
    with (out / "ccx.log").open("w") as log:
        subprocess.run([ccx, "-i", "plate"], cwd=out, env=env, stdout=log,
                       stderr=subprocess.STDOUT, check=True)
    summarize(out, info, xyz)


def summarize(out, info, xyz):
    field = parse_frd(out / "plate.frd")["DISP"]
    assert field["components"][:3] == ["D1", "D2", "D3"]
    u = {i: v[:3] for i, v in field["node_data"].items()}
    assert len(u) == info["nodes"]
    peak = max(u, key=lambda i: np.linalg.norm(u[i]))
    info.update(peak_mm=float(np.linalg.norm(u[peak])), peak_node=peak,
                peak_xyz_mm=xyz[peak].tolist(), peak_u_mm=u[peak])
    report = json.dumps(info, indent=2)
    (out / "result.json").write_text(report)
    print(report)


if __name__ == "__main__":
    solve(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), float(sys.argv[3]))
