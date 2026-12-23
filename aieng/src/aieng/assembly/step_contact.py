"""Generate independent solid meshes and unilateral planar contact from STEP."""
from __future__ import annotations

import math
import tempfile
from itertools import combinations, product
from pathlib import Path

import cadquery as cq
import gmsh
import numpy as np
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TColStd import TColStd_SequenceOfAsciiString

_TOL = 1e-6  # mm


def _read(path: Path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise ValueError("Invalid STEP")
    units = [TColStd_SequenceOfAsciiString() for _ in range(3)]
    reader.FileUnits(*units)
    lengths = units[0]
    if {lengths.Value(i+1).ToCString().lower() for i in range(lengths.Length())} != {"millimetre"}:
        raise ValueError("Require explicit millimetre STEP units")
    if not all(reader.TransferRoot(i+1) for i in range(reader.NbRootsForTransfer())):
        raise ValueError("Incomplete STEP transfer")
    shape = cq.Shape.cast(reader.OneShape())
    solids = shape.Solids()
    if (len(solids) < 2 or not shape.isValid() or any(s.Volume() <= 0 for s in solids)
            or sum(len(s.Faces()) for s in solids) != len(shape.Faces())):
        raise ValueError("Require separate valid STEP solids")
    return solids


def _planes(solid, part):
    for index, face in enumerate(solid.Faces(), 1):
        if face.geomType() == "PLANE":
            yield face, dict(part=part, face=index, center_mm=face.Center().toTuple(),
                             normal=face.normalAt().toTuple(), area_mm2=face.Area(),
                             surface=f"P{part}F{index}")


def _identify(solids, max_gap):
    pairs = []
    for (i, a), (j, b) in combinations(enumerate(solids, 1), 2):
        if a.intersect(b).Solids():
            raise ValueError(f"Interference between solids {i}, {j}")
        for (fa, left), (fb, right) in product(_planes(a, i), _planes(b, j)):
            axis = fa.normalAt()
            if (axis + fb.normalAt()).Length > 1e-9:
                continue
            gap = (fb.Center() - fa.Center()).dot(axis)
            if gap < -_TOL or gap > max_gap + _TOL:
                continue
            patch = fa.intersect(fb.translate(axis * -gap))
            overlap = patch.Area()
            if overlap <= _TOL * max(1., math.sqrt(fa.Area()), math.sqrt(fb.Area())):
                continue
            if gap > _TOL:
                for region in patch.Faces():
                    corridor = cq.Solid.extrudeLinear(
                        region.outerWire(), region.innerWires(), axis * gap)
                    if any(corridor.intersect(s).Solids() for s in solids):
                        raise ValueError("Obstructed contact path")
            pairs.append(dict(a=left, b=right, gap_mm=max(0., gap), overlap_mm2=overlap))
    names = [pair[k]["surface"] for pair in pairs for k in ("a", "b")]
    if len(set(names)) != len(names):
        raise ValueError("Ambiguous: one face has several possible counterparts")
    return pairs


def _surface_tag(side):
    occ = gmsh.model.occ
    matches = [tag for _, tag in gmsh.model.getEntities(2)
               if gmsh.model.getType(2, tag) == "Plane"
               and math.dist(occ.getCenterOfMass(2, tag), side["center_mm"]) < _TOL
               and math.isclose(occ.getMass(2, tag), side["area_mm2"], rel_tol=1e-8)]
    if len(matches) != 1:
        raise ValueError("Ambiguous CAD to mesh face mapping")
    return matches[0]


# CalculiX C3D4 local faces, zero-based.
_SIDES = ((0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3))


def _mesh(solids, pairs, h, selected, bolt):
    triangles_by_face = {}
    contacts = {p[k]["surface"]: p[k] for p in pairs for k in ("a", "b")}
    faces = contacts | {side["surface"]: side for side in selected}
    nodes, facets, xyz_by_node = {}, {}, {}
    if gmsh.isInitialized():
        raise RuntimeError("Run contact generation in a fresh Gmsh process")
    lines = []
    node_base = element_base = 0
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        with tempfile.TemporaryDirectory() as tmp:
            for part, solid in enumerate(solids, 1):
                path = str(Path(tmp) / f"{part}.brep")
                solid.exportBrep(path)
                gmsh.model.add(str(part))
                volume, = gmsh.model.occ.importShapes(path)
                gmsh.model.occ.synchronize()
                mesh = gmsh.model.mesh
                mesh.generate(3)
                ids, coords, _ = mesh.getNodes()
                numbers = {n: i for i, n in enumerate(ids, node_base+1)}
                lines.append("*NODE")
                for n, xyz in zip(ids, coords.reshape(-1, 3)):
                    xyz_by_node[numbers[n]] = xyz
                    lines.append(str(numbers[n]) + "," + ",".join(f"{x:.12g}" for x in xyz))
                if bolt and part == bolt["part"]:
                    lines += ["*NSET,NSET=BOLT,GENERATE", f"{node_base+1},{node_base+len(ids)},1"]
                    bolt["elements"] = {}
                node_base += len(ids)
                types, _, connectivity = mesh.getElements(*volume)
                if list(types) != [4]:
                    raise ValueError("Expected first order tetrahedra")
                lines.append(f"*ELEMENT,TYPE=C3D4,ELSET=PART{part}")
                boundary = {}
                for tet in connectivity[0].reshape(-1, 4):
                    element_base += 1
                    lines.append(",".join(map(str, [element_base, *(numbers[n] for n in tet)])))
                    if bolt and part == bolt["part"]:
                        bolt["elements"][element_base] = [numbers[n] for n in tet]
                    for side, local in enumerate(_SIDES, 1):
                        key = tuple(sorted(tet[i] for i in local))
                        if key in boundary:
                            del boundary[key]
                        else:
                            boundary[key] = f"{element_base},S{side}"
                for side in faces.values():
                    if side["part"] != part:
                        continue
                    name = side["surface"]
                    types, _, triangles = mesh.getElements(2, _surface_tag(side))
                    if list(types) != [2]:
                        raise ValueError("Expected linear surface triangles")
                    nodes[name] = sorted({numbers[n] for n in triangles[0]})
                    triangles_by_face[name] = [[numbers[n] for n in tri]
                                               for tri in triangles[0].reshape(-1, 3)]
                    if name in contacts:
                        lines.append(f"*SURFACE,NAME={name},TYPE=ELEMENT")
                        for tri in triangles[0].reshape(-1, 3):
                            facet = boundary.pop(tuple(sorted(tri)))
                            facets[facet] = name
                            lines.append(facet)
                gmsh.model.remove()
    finally:
        gmsh.finalize()
    return lines, nodes, facets, xyz_by_node, triangles_by_face


def step_contact(path: Path, *, max_gap_mm: float, mesh_mm: float,
                 penalty_n_mm3: float) -> tuple[dict, str]:
    """Return a planar pair report and CalculiX model include (mm, N); no loads or BCs."""
    report, solids = _prepare(path, max_gap_mm, mesh_mm, penalty_n_mm3)
    if not report["pairs"]:
        return report, ""
    return report, _model(solids, report, [])[0]


def _prepare(path, max_gap_mm, mesh_mm, penalty_n_mm3):
    for x in (max_gap_mm, mesh_mm, penalty_n_mm3):
        if type(x) not in (int, float) or not math.isfinite(x) or x < 0:
            raise ValueError("Require finite nonnegative gap, mesh size and penalty")
    if not mesh_mm or not penalty_n_mm3:
        raise ValueError("Mesh size and penalty must be positive")
    solids = _read(path)
    pairs = _identify(solids, max_gap_mm)
    report = dict(parts=len(solids), pairs=pairs, max_gap_mm=max_gap_mm,
                  mesh_mm=mesh_mm, penalty_n_mm3=penalty_n_mm3,
                  scope="planar frictionless candidates only")
    return report, solids


def _tie(lines, slave, master, nodes, triangles, xyz):
    # Project each slave node onto a master triangle in the undeformed plane.
    faces = np.array(triangles[master])
    pts = np.array([[xyz[n] for n in tri] for tri in faces])
    basis = (pts[:, 1:] - pts[:, :1]).transpose(0, 2, 1)
    inverse = np.linalg.pinv(basis)
    for node in nodes[slave]:
        uv = np.einsum("ijk,ik->ij", inverse, xyz[node] - pts[:, 0])
        weights = np.column_stack((1 - uv.sum(axis=1), uv))
        i = weights.min(axis=1).argmax()
        if min(weights[i]) < -1e-8:
            raise ValueError("Bond slave extends outside master mesh")
        for axis in (1, 2, 3):
            terms = [f"{node},{axis},1."]
            terms.extend(f"{n},{axis},{-w:.12g}" for n, w in zip(faces[i], weights[i]) if abs(w) > 1e-12)
            lines.extend(["*EQUATION", str(len(terms)), ",".join(terms)])


def _model(solids, report, selected, bolt=None):
    pairs = report["pairs"]
    penalty_n_mm3 = report["penalty_n_mm3"]
    lines, nodes, facets, xyz, triangles = _mesh(solids, pairs, report["mesh_mm"], selected, bolt)
    lines += ["*SURFACE INTERACTION,NAME=PLANAR",
              "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR", f"{penalty_n_mm3:.12g}"]
    for pair in pairs:
        if "bond_slave" in pair:
            _tie(lines, pair["bond_slave"], pair["bond_master"], nodes, triangles, xyz)
            continue
        slave, master = sorted((pair["a"], pair["b"]), key=lambda s: s["area_mm2"])
        lines += ["*CONTACT PAIR,INTERACTION=PLANAR,TYPE=SURFACE TO SURFACE",
                  f"{slave['surface']},{master['surface']}"]
    return "\n".join(lines) + "\n", nodes, facets, xyz
