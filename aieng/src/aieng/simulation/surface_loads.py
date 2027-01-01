"""Distributed loads on solid-element faces: traction-consistent nodal forces and pressure.

A load the setup states as a TOTAL force on a face is a uniform traction
``t = F / A`` over that face. Turning it into nodal forces is not a matter of
dividing by the node count. For a uniform traction on a flat triangle of area
``A`` the work-equivalent ("consistent") nodal forces are (Zienkiewicz & Taylor,
*The Finite Element Method*, Vol. 1, 6th ed., 2005, consistent load vector
``f = ∫ N^T t dA`` evaluated for the linear and quadratic triangle):

- 3-node face (C3D4):  ``A/3`` at each corner;
- 6-node face (C3D10): ``0`` at each corner, ``A/3`` at each mid-side node —
  when the face is flat; a face curved onto a hole or fillet is integrated on
  its actual quadratic geometry instead.

Dividing the total equally over every node of a quadratic face puts roughly
four times too much force on each corner and too little on each mid-side node:
the load is still in equilibrium, but it is a lumpy, wrong traction. Measured
through the product path on a uniform-tension bar (an exact patch test whose
stress is ``F/A`` everywhere) that produced the model's peak stress at the
loaded face. This module computes the consistent distribution instead, from the
mesh's own free faces, so it needs no knowledge of how the node set was built.

Pressure (a load that follows the surface normal, e.g. NAFEMS LE1's 10 MPa on
an elliptical edge) cannot be expressed as one force direction at all; it is
emitted as CalculiX ``*DLOAD`` ``P<n>`` face loads, which ccx integrates itself.

Only tetrahedra are handled — the product mesher (gmsh) emits C3D4/C3D10. A node
set on another element type returns no facets, and callers fall back to the
equal split *with a warning*, which is what an imported hex deck always got.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator

import numpy as np

from .parse_once import parse_once

#: CalculiX face numbering for tetrahedra (ccx manual, element C3D4/C3D10 face
#: definitions used by *DLOAD/*SURFACE): face 1 = 1-2-3, 2 = 1-4-2, 3 = 2-4-3,
#: 4 = 3-4-1 (1-based corner numbers). Mid-side nodes of C3D10 follow the
#: Abaqus/CalculiX order 5:(1-2) 6:(2-3) 7:(3-1) 8:(1-4) 9:(2-4) 10:(3-4).
_TET_FACE_CORNERS: tuple[tuple[int, int, int], ...] = ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0))
_TET10_EDGE_MIDSIDE: dict[frozenset[int], int] = {
    frozenset((0, 1)): 4,
    frozenset((1, 2)): 5,
    frozenset((2, 0)): 6,
    frozenset((0, 3)): 7,
    frozenset((1, 3)): 8,
    frozenset((2, 3)): 9,
}
_TET_TYPES = {"C3D4": 4, "C3D10": 10}

Vec = tuple[float, float, float]
_Mesh = tuple[dict[int, Vec], list[tuple[int, str, list[int]]], dict[str, list[int]]]

#: The element set of the whole part, for gravity and for convection on every free face.
WHOLE_PART = "EALL"
#: Load types that are not one uniform traction in one direction.
BODY_AND_RESULTANT_LOADS = ("gravity", "torque", "remote_force", "point_force", "bearing", "mass")
#: What puts heat into a part or takes it out.
HEAT_LOADS = ("heat", "convection")


@dataclass(frozen=True)
class Facet:
    """One free (boundary) face of a solid tetrahedron."""

    element_id: int
    face_number: int  # CalculiX face label, 1..4
    corners: tuple[int, int, int]
    midsides: tuple[int, ...]  # empty for C3D4
    opposite: int  # the element's fourth corner — fixes the outward side


def parse_mesh(
    text: str, *, strict_nsets: bool = False,
) -> _Mesh:
    """``(nodes, solid_tets, nsets)`` from CalculiX deck text.

    Tolerates gmsh's comma-attached lowercase headers and Abaqus continuation
    lines (a data line ending in ``,``). Non-tetrahedral element blocks are
    skipped; ``*NSET`` lists are read verbatim (``GENERATE`` ranges expanded).
    Strict mode rejects malformed sets rather than measuring partial regions.
    """
    try:
        nodes, elements, nsets = parse_once(_parse_mesh_strict, text)
    except ValueError:
        if strict_nsets:
            raise
        nodes, elements, nsets = _parse_mesh(text, strict_nsets=False)
    return dict(nodes), list(elements), {name: list(ids) for name, ids in nsets.items()}


def _parse_mesh_strict(text: str) -> _Mesh:
    return _parse_mesh(text, strict_nsets=True)


def _parse_mesh(text: str, *, strict_nsets: bool) -> _Mesh:
    nodes: dict[int, Vec] = {}
    elements: list[tuple[int, str, list[int]]] = []
    nsets: dict[str, list[int]] = {}
    section: str | None = None
    etype = ""
    element_size = 0
    nset_name = ""
    generate = False
    pending: list[str] = []

    def _flush_element(tokens: list[str]) -> None:
        values = [int(t) for t in tokens if t.strip()]
        if len(values) == element_size:
            elements.append((values[0], etype, values[1:]))

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line[0] == "*":
            if line.startswith("**"):
                continue
            pending = []
            head = line.upper().replace(" ", "")
            params = {
                p.split("=", 1)[0]: p.split("=", 1)[1] if "=" in p else ""
                for p in line.replace(" ", "").split(",")[1:]
            }
            upper_params = {k.upper(): v for k, v in params.items()}
            keyword = head.split(",")[0]
            section = None
            if keyword == "*NODE" and not any(k in head for k in ("FILE", "PRINT", "OUTPUT")):
                section = "node"
            elif keyword == "*ELEMENT":
                etype = upper_params.get("TYPE", "").upper()
                section = "element" if etype in _TET_TYPES else None
                element_size = _TET_TYPES.get(etype, 0) + 1
            elif keyword == "*NSET":
                nset_name = upper_params.get("NSET", "")
                generate = "GENERATE" in upper_params
                if nset_name:
                    nsets.setdefault(nset_name, [])
                    section = "nset"
            continue
        if section == "node":
            parts = line.split(",")
            if len(parts) >= 4:
                try:
                    nodes[int(parts[0])] = (float(parts[1]), float(parts[2]), float(parts[3]))
                except ValueError:
                    pass
        elif section == "element":
            if not pending:
                try:
                    values = list(map(int, line.split(",")))
                except ValueError:
                    pass  # Blank tokens or a continued line: read it below.
                else:
                    if len(values) == element_size:
                        elements.append((values[0], etype, values[1:]))
                    continue
            pending.extend(t for t in line.split(",") if t.strip())
            if not line.endswith(","):
                try:
                    _flush_element(pending)
                except ValueError:
                    pass
                pending = []
        elif section == "nset":
            ids = [t.strip() for t in line.split(",") if t.strip()]
            try:
                if strict_nsets and generate and len(ids) not in (2, 3):
                    raise ValueError("invalid generated NSET")
                if generate and len(ids) >= 2:
                    start, stop = int(ids[0]), int(ids[1])
                    step = int(ids[2]) if len(ids) > 2 else 1
                    if strict_nsets and (step <= 0 or stop < start or (stop - start) // step >= len(nodes)):
                        raise ValueError("invalid NSET range")
                    nsets[nset_name].extend(range(start, stop + 1, step))
                else:
                    nsets[nset_name].extend(int(i) for i in ids)
            except ValueError:
                if strict_nsets:
                    raise
    return nodes, elements, nsets


def free_facets(elements: Iterable[tuple[int, str, list[int]]]) -> list[Facet]:
    """Tetrahedron faces that belong to exactly one element — the model boundary.

    A face shared by two elements is interior. That includes the glued
    interface between two bodies after gmsh's OCC fragment, so a load can never
    land on a surface that is inside the material.
    """
    elements = list(elements)
    if not elements:
        return []
    corners = np.array([conn[:4] for _, _, conn in elements])
    faces = np.sort(corners[:, _TET_FACE_CORNERS].reshape(-1, 3), axis=1)
    _, first, counts = np.unique(faces, axis=0, return_index=True, return_counts=True)
    facets = []
    for index in np.sort(first[counts == 1]).tolist():
        eid, etype, conn = elements[index // 4]
        a, b, c = _TET_FACE_CORNERS[index % 4]
        mids: tuple[int, ...] = ()
        if etype == "C3D10":
            mids = tuple(
                conn[_TET10_EDGE_MIDSIDE[frozenset(pair)]] for pair in ((a, b), (b, c), (c, a))
            )
        facets.append(Facet(
            element_id=eid,
            face_number=index % 4 + 1,
            corners=(conn[a], conn[b], conn[c]),
            midsides=mids,
            opposite=conn[6 - a - b - c],
        ))
    return facets


def facets_within(facets: Iterable[Facet], node_ids: Iterable[int]) -> list[Facet]:
    """Free facets whose every node is in ``node_ids``."""
    members = set(node_ids)
    return [
        f for f in facets
        if all(n in members for n in f.corners) and all(n in members for n in f.midsides)
    ]


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def facet_area(facet: Facet, nodes: dict[int, Vec]) -> float:
    """Flat-triangle area through the facet's corners."""
    p0, p1, p2 = (nodes[n] for n in facet.corners)
    cx, cy, cz = _cross(_sub(p1, p0), _sub(p2, p0))
    return 0.5 * (cx * cx + cy * cy + cz * cz) ** 0.5


def outward_normal(facet: Facet, nodes: dict[int, Vec]) -> Vec:
    """Unit normal of the facet pointing away from its element."""
    p0, p1, p2 = (nodes[n] for n in facet.corners)
    n = _cross(_sub(p1, p0), _sub(p2, p0))
    d = _sub(nodes[facet.opposite], p0)
    if n[0] * d[0] + n[1] * d[1] + n[2] * d[2] > 0:
        n = (-n[0], -n[1], -n[2])
    mag = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5 or 1.0
    return (n[0] / mag, n[1] / mag, n[2] / mag)


# Dunavant (1985) degree-5, 7-point rule on the unit triangle: barycentric
# points and weights (weights sum to 1; multiply by the reference area 1/2).
_DUNAVANT7: tuple[tuple[tuple[float, float, float], float], ...] = (
    ((1 / 3, 1 / 3, 1 / 3), 0.225),
    ((0.059715871789770, 0.470142064105115, 0.470142064105115), 0.132394152788506),
    ((0.470142064105115, 0.059715871789770, 0.470142064105115), 0.132394152788506),
    ((0.470142064105115, 0.470142064105115, 0.059715871789770), 0.132394152788506),
    ((0.797426985353087, 0.101286507323456, 0.101286507323456), 0.125939180544827),
    ((0.101286507323456, 0.797426985353087, 0.101286507323456), 0.125939180544827),
    ((0.101286507323456, 0.101286507323456, 0.797426985353087), 0.125939180544827),
)


# dL/dξ, dL/dη for L1 = 1 - ξ - η, L2 = ξ, L3 = η
_DL = ((-1.0, -1.0), (1.0, 0.0), (0.0, 1.0))
_T6_EDGES = ((0, 1), (1, 2), (2, 0))


def _t6_shape(lam: Vec) -> tuple[list[float], list[tuple[float, float]]]:
    """Shape values and their (ξ, η) derivatives of the 6-node face at ``lam``."""
    shape = [lam[k] * (2 * lam[k] - 1) for k in range(3)]
    shape += [4 * lam[i] * lam[j] for i, j in _T6_EDGES]
    grads = [
        ((4 * lam[k] - 1) * _DL[k][0], (4 * lam[k] - 1) * _DL[k][1]) for k in range(3)
    ] + [
        (4 * (lam[j] * _DL[i][0] + lam[i] * _DL[j][0]),
         4 * (lam[j] * _DL[i][1] + lam[i] * _DL[j][1]))
        for i, j in _T6_EDGES
    ]
    return shape, grads


_T6_RULE = tuple((*_t6_shape(lam), weight) for lam, weight in _DUNAVANT7)
_T3_RULE = tuple((list(lam), list(_DL), weight) for lam, weight in _DUNAVANT7)


def _quadrature(facet: Facet, nodes: dict[int, Vec]) -> Iterator[tuple[tuple[int, ...], list[float], Vec, Vec]]:
    """``(node ids, shape values, point, normal * dA)`` at each quadrature point.

    Evaluated on the face's ACTUAL (possibly curved) geometry: gmsh places
    quadratic mid-side nodes on the CAD surface, so a face on a hole or fillet
    is curved. ``normal * dA`` points out of the element.
    """
    ids = facet.corners + facet.midsides  # mids on edges 12, 23, 31
    xyz = [nodes[n] for n in ids]
    outward = outward_normal(facet, nodes)
    for shape, grads, weight in _T6_RULE if facet.midsides else _T3_RULE:
        point = tuple(sum(s * p[c] for s, p in zip(shape, xyz)) for c in range(3))
        dx_dxi = tuple(sum(g[0] * p[c] for g, p in zip(grads, xyz)) for c in range(3))
        dx_deta = tuple(sum(g[1] * p[c] for g, p in zip(grads, xyz)) for c in range(3))
        area = _cross(dx_dxi, dx_deta)  # type: ignore[arg-type]
        side = 0.5 * weight * (1.0 if sum(a * b for a, b in zip(area, outward)) >= 0 else -1.0)
        yield ids, shape, point, tuple(side * a for a in area)  # type: ignore[misc]


def quadratic_faces_area(xyz: np.ndarray) -> float:
    """Area of 6-node faces, ``xyz`` shaped (faces, 6, 3), on their curved geometry."""
    grads = np.array([rule[1] for rule in _T6_RULE])  # (points, 6, 2)
    weights = np.array([rule[2] for rule in _T6_RULE])
    tangents = np.einsum("qna,fnc->afqc", grads, xyz)
    normals = np.cross(tangents[0], tangents[1])
    return float(0.5 * (np.linalg.norm(normals, axis=2) @ weights).sum())


def _t6_nodal_integrals(facet: Facet, nodes: dict[int, Vec]) -> dict[int, float]:
    """``∫ N_i dA`` over a 6-node face; ``0 / A/3`` when it is flat."""
    out: dict[int, float] = {}
    for ids, shape, _point, area in _quadrature(facet, nodes):
        size = sum(a * a for a in area) ** 0.5
        for node, value in zip(ids, shape):
            out[node] = out.get(node, 0.0) + value * size
    return out


def consistent_weights(facets: Iterable[Facet], nodes: dict[int, Vec]) -> dict[int, float]:
    """Per-node share of a uniform traction over ``facets``; shares sum to 1.

    3-node faces: ``A/3`` per corner. 6-node faces: ``∫ N_i dA`` on the actual
    quadratic surface (see :func:`_t6_nodal_integrals`) — ``0 / A/3`` when flat.
    Empty when the facets carry no area (a node set that is a point or a line
    is a concentrated load, not a traction — the caller keeps the equal split).
    """
    raw: dict[int, float] = {}
    for facet in facets:
        if facet_area(facet, nodes) <= 0.0:
            continue
        if facet.midsides:
            contributions = _t6_nodal_integrals(facet, nodes)
        else:
            third = facet_area(facet, nodes) / 3.0
            contributions = {n: third for n in facet.corners}
        for node, value in contributions.items():
            raw[node] = raw.get(node, 0.0) + value
    total = sum(raw.values())
    if total <= 0.0:
        return {}
    # Tiny round-off shares on flat faces (corners of a 0 / A/3 face) are
    # dropped so the deck does not carry 1e-17 N lines.
    return {node: share / total for node, share in raw.items() if abs(share) > 1e-12 * total}


def surface_area(facets: Iterable[Facet], nodes: dict[int, Vec]) -> float:
    return sum(facet_area(f, nodes) for f in facets)


class _SampledSurface:
    """The quadrature points of a loaded surface as arrays, one row per point."""

    def __init__(self, facets: Iterable[Facet], nodes: dict[int, Vec]) -> None:
        rows = [row for facet in facets for row in _quadrature(facet, nodes)]
        self.ids = [row[0] for row in rows]
        self.shape = [row[1] for row in rows]
        self.points = np.array([row[2] for row in rows], dtype=float).reshape(-1, 3)
        normals = np.array([row[3] for row in rows], dtype=float).reshape(-1, 3)
        self.area = np.linalg.norm(normals, axis=1)
        self.normals = normals / np.where(self.area > 0, self.area, 1.0)[:, None]

    def nodal_forces(self, traction: np.ndarray) -> dict[int, np.ndarray]:
        """Work-equivalent nodal forces ``∫ N_i t dA`` of a traction per point.

        ``Σ N_i = 1`` and ``Σ N_i x_i = x`` at every point, so the nodal forces
        carry exactly the traction's total force and moment.
        """
        out: dict[int, np.ndarray] = {}
        for ids, shape, force in zip(self.ids, self.shape, traction * self.area[:, None]):
            for node, value in zip(ids, shape):
                out[node] = out.get(node, 0.0) + value * force
        return out


def resultant_forces(
    facets: Iterable[Facet], nodes: dict[int, Vec],
    force: Iterable[float], moment: Iterable[float], point: Iterable[float] | None = None,
) -> dict[int, np.ndarray]:
    """Nodal forces on a surface that add up to ``force`` acting at ``point`` plus ``moment``.

    The traction is ``a + b × (x - c)`` about the surface's centroid ``c``: the
    distribution of an RBE3 / distributing coupling, which transmits the
    resultant without stiffening the surface. For a pure torque on a round
    section it is the Saint-Venant shear, proportional to the radius. ``point``
    None applies the force at the centroid.
    """
    surface = _SampledSurface(facets, nodes)
    total = surface.area.sum()
    if not total > 0:
        raise ValueError("the target covers no surface")
    force, moment = np.array(list(force), dtype=float), np.array(list(moment), dtype=float)
    centroid = surface.area @ surface.points / total
    if point is not None:
        moment = moment + np.cross(np.array(list(point), dtype=float) - centroid, force)
    arm = surface.points - centroid
    second = np.einsum("q,qi,qj->ij", surface.area, arm, arm)
    rotation = np.linalg.solve(np.trace(second) * np.eye(3) - second, moment)
    return surface.nodal_forces(force / total + np.cross(rotation, arm))


#: Nodes of a face that carry an added mass. Each one couples with every other, so all nodes of a large face cost minutes.
_MASS_NODES = 200


def added_mass_cards(
    facets: Iterable[Facet], nodes: dict[int, Vec], mass: float, point: Iterable[float], name: str,
    first_node: int, element: int,
) -> list[str]:
    """A body of ``mass`` (tonnes) with its centre at ``point``, carried by a surface that it does not stiffen.

    The body is a tetrahedron of 2 mm. Each of its corners moves with the surface's average motion and turn: the
    transpose of the distribution in :func:`resultant_forces`. CalculiX 2.24 loses the coupling between the surface
    nodes when a MASS element sits on such a dependent node, so a solid element carries the mass.
    """
    weights = {n: w for n, w in consistent_weights(facets, nodes).items() if w > 1e-9}
    if len(weights) < 3:
        raise ValueError("the target covers no surface")
    ids = np.array(sorted(weights))
    places, share = np.array([nodes[n] for n in ids]), np.array([weights[n] for n in ids])
    if len(ids) > _MASS_NODES:
        picked, far = [0], np.full(len(ids), np.inf)
        nearest = np.zeros(len(ids), dtype=int)
        while True:
            away = np.linalg.norm(places - places[picked[-1]], axis=1)
            nearest[away < far] = len(picked) - 1
            far = np.minimum(far, away)
            if len(picked) == _MASS_NODES:
                break
            picked.append(int(far.argmax()))
        share = np.bincount(nearest, share, len(picked))
        ids, places = ids[picked], places[picked]
    share = share / share.sum()
    middle = share @ places
    arm = places - middle
    second = np.einsum("n,ni,nj->ij", share, arm, arm)
    turn = np.linalg.inv(np.trace(second) * np.eye(3) - second)
    corners = np.array(list(point), dtype=float) + np.array([(1, 1, 1), (-1, 1, -1), (1, -1, -1), (-1, -1, 1)])
    out = ["*NODE", *(f"{first_node + i}, {', '.join(f'{c:.10g}' for c in corner)}" for i, corner in enumerate(corners)),
           f"*ELEMENT, TYPE=C3D4, ELSET={name}", ", ".join(map(str, (element, *range(first_node, first_node + 4)))),
           f"*MATERIAL, NAME={name}", "*ELASTIC", "1., 0.", "*DENSITY", f"{mass / (8 / 3):.9g}",
           f"*SOLID SECTION, ELSET={name}, MATERIAL={name}"]
    for i, corner in enumerate(corners):
        for axis, unit in enumerate(np.eye(3)):
            pull = share[:, None] * (unit + np.cross(turn @ np.cross(corner - middle, unit), arm))
            terms = [(first_node + i, axis + 1, 1.0)] + [
                (int(n), dof, -c) for n, row in zip(ids, pull) for dof, c in enumerate(row, start=1) if abs(c) > 1e-12]
            out += ["*EQUATION", str(len(terms))]
            out += [", ".join(f"{n}, {dof}, {c:.12g}" for n, dof, c in terms[k:k + 4]) for k in range(0, len(terms), 4)]
    return out


def point_forces(
    facets: Iterable[Facet], nodes: dict[int, Vec], force: Iterable[float], point: Iterable[float],
) -> dict[int, np.ndarray]:
    """Nodal forces of ``force`` acting at one ``point`` of the surface.

    The work-equivalent forces are ``N_i(point) F`` on the element face that holds
    the point, so the total force and moment are exact and the mesh needs no node there.
    """
    target, force = np.array(list(point), dtype=float), np.array(list(force), dtype=float)
    # The face holding the point is among those whose corners are nearest for their size.
    ranked = []
    for facet in facets:
        xyz = np.array([nodes[n] for n in facet.corners])
        centre = xyz.mean(axis=0)
        ranked.append((np.linalg.norm(target - centre) / np.linalg.norm(xyz - centre, axis=1).max(), facet))
    ranked.sort(key=lambda item: item[0])
    best = None
    for ratio, facet in ranked:
        if ratio > 1.2 and best is not None:
            break
        ids = facet.corners + facet.midsides
        xyz = np.array([nodes[n] for n in ids])
        lam = np.full(3, 1 / 3)
        for _ in range(20):  # Gauss-Newton: the face may be curved
            shape, grads = _t6_shape(tuple(lam)) if facet.midsides else (list(lam), list(_DL))
            step = np.linalg.lstsq((np.array(grads).T @ xyz).T, target - np.array(shape) @ xyz, rcond=None)[0]
            lam = lam + np.array([-step.sum(), *step])
            if np.abs(step).max() < 1e-12:
                break
        lam = np.clip(lam, 0.0, None)
        lam /= lam.sum()
        shape = _t6_shape(tuple(lam))[0] if facet.midsides else list(lam)
        gap = float(np.linalg.norm(target - np.array(shape) @ xyz))
        if best is None or gap < best[0]:
            best = (gap, ids, shape, float(np.ptp(xyz, axis=0).max()))
    if best is None:
        raise ValueError("the target covers no surface")
    gap, ids, shape, size = best
    if gap > 0.05 * size:  # a coarse mesh leaves a curved face by this much
        raise ValueError(f"point_mm lies {gap:.4g} mm off the loaded surface; give a point on it")
    return {node: value * force for node, value in zip(ids, shape) if abs(value) > 1e-9}


def bearing_forces(
    facets: Iterable[Facet], nodes: dict[int, Vec], force: Iterable[float]
) -> dict[int, np.ndarray]:
    """Nodal forces of a pin or shaft pressing ``force`` onto a cylindrical surface.

    Pressure varies with the cosine of the angle to the force and acts only
    where the pin pushes INTO the material; the other side is unloaded.
    """
    surface = _SampledSurface(facets, nodes)
    force = np.array(list(force), dtype=float)
    direction = force / np.linalg.norm(force)
    pressure = np.maximum(0.0, -surface.normals @ direction)
    traction = -surface.normals * pressure[:, None]
    along = float(surface.area @ (traction @ direction))
    if not along > 0:
        raise ValueError("no part of the surface faces the force")
    traction *= np.linalg.norm(force) / along
    missing = force - surface.area @ traction
    if np.linalg.norm(missing) > 0.05 * np.linalg.norm(force):
        raise ValueError(
            "pressure on this surface cannot carry the force in that direction; a bearing "
            "load must act across the cylinder's axis, onto a side the surface covers evenly"
        )
    # What is left comes from the mesh not being symmetric about the force.
    return surface.nodal_forces(traction + missing / surface.area.sum())
