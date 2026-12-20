import gmsh
import numpy as np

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
