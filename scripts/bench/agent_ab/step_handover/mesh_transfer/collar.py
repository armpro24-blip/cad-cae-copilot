"""Reproduce the thrust-collar negative control with Gmsh 4.15.2."""
import json
from pathlib import Path

import gmsh
import numpy as np

from app.curved_mesh_repair import repair_curved_tets
from app.simulation_runner import _validate_element_jacobians


SIZES = [5, 4, 6, 3, 7, 3.5, 4.5, 5.5, 6.5, 2.5, 3.25, 3.75, 4.25, 4.75, 5.25, 5.75]


def collar(size, algorithm):
    gmsh.clear()
    model = gmsh.model
    model.add("collar")
    occ = model.occ
    disk = occ.addCylinder(0, 0, 0, 0, 0, 8, 50)
    hub = occ.addCylinder(0, 0, 8, 0, 0, 16, 20)
    body, _ = occ.fuse([(3, disk)], [(3, hub)])
    bore = occ.addCylinder(0, 0, -1, 0, 0, 26, 10)
    body, _ = occ.cut(body, [(3, bore)])
    occ.synchronize()
    blend = [i for _, i in model.getEntities(1)
             if np.allclose(occ.getBoundingBox(1, i), [-20, -20, 8, 20, 20, 8], atol=1e-5)]
    assert len(blend) == len(body) == 1
    occ.fillet([body[0][1]], blend, [3])
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMin", size if algorithm == 1 else size / 4)
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.option.setNumber("Mesh.Algorithm3D", algorithm)
    mesh = model.mesh
    mesh.generate(3)
    mesh.setOrder(2)
    protected = set()
    for box in ([-10, -10, 0, 10, 10, 24], [-50, -50, 8, 50, 50, 8]):
        face, = [i for _, i in model.getEntities(2)
                 if np.allclose(occ.getBoundingBox(2, i), box, atol=1e-5)]
        nodes = set(map(int, mesh.getNodes(2, face, True)[0]))
        assert nodes and not nodes.intersection(protected)
        protected.update(nodes)
    return protected


def screen(size, algorithm):
    protected = collar(size, algorithm)
    mesh = gmsh.model.mesh
    tags, conn = mesh.getElementsByType(11)
    raw = mesh.getElementQualities(tags, "minSJ")
    _validate_element_jacobians(gmsh)
    before = mesh.getElementQualities(tags, "minSJ")
    ids, coords, _ = mesh.getNodes()
    report = repair_curved_tets(gmsh, protected)
    after = mesh.getElementQualities(tags, "minSJ")
    new_ids, xyz, _ = mesh.getNodes()
    mask = np.isin(ids, list(protected))
    assert np.array_equal(ids, new_ids)
    assert np.array_equal(coords.reshape(-1, 3)[mask], xyz.reshape(-1, 3)[mask])
    marginal = (before > 0) & (before < 0.1)
    midsides = np.unique(conn.reshape(-1, 10)[marginal, 4:])
    curves = {int(i) for i in midsides if mesh.getNode(int(i))[2] == 1}
    return dict(size_mm=size, algorithm=algorithm, elements=len(tags), raw=float(raw.min()),
                after_inversion_stage=float(before.min()), marginal=int(marginal.sum()),
                curve_nodes=len(curves), protected_curve_nodes=len(curves & protected),
                moves=len(report["moves"]), final=float(after.min()),
                unresolved=len(report["unresolved_element_ids"]))


if __name__ == "__main__":
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        records = [screen(h, a) for a in (1, 4) for h in SIZES]
        with Path("collar.json").open("x") as stream:
            json.dump(dict(gmsh=gmsh.__version__, trials=records), stream, indent=2, allow_nan=False)
    finally:
        gmsh.finalize()
