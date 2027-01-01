"""An analysis file rewritten for another program: same mesh, material, supports and loads.

No CAD part, new mesh or solve is involved. What the reader could not follow stops the conversion, and the written
file is read back and compared before it is delivered. No other program has opened it, and the notes say so.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from .analysis_import import (
    _CORNERS, _EDGES, _SIDES, AnalysisImportError, _File, _read_abaqus, _read_nastran, read_file)
from . import sheet_metal
from .cad_convert import HANDOFFS, CadConvertError, page, plain_name, step_handoff, to_envelope, to_freecad, to_step
from .mesh_links import centroid_links, independent, side_shape
from .software_handoff import HandoffError, _nastran_deck

TARGETS = {"abaqus": "Abaqus", "calculix": "CalculiX", "ansys": "Ansys Mechanical", "nastran": "Nastran"}
_MISSING = "Material is missing. This mesh cannot be solved directly."
# Bending elements where the source names no formulation.
_TYPES = {4: "C3D4", 10: "C3D10", 5: "C3D5", 6: "C3D6", 15: "C3D15", 8: "C3D8I", 20: "C3D20R"}
_CALCULIX = {"C3D4", "C3D10", "C3D10T", "C3D6", "C3D15", "C3D8", "C3D8R", "C3D8I", "C3D20", "C3D20R"}


@lru_cache(maxsize=4)
def _quadrature(corners: int, straight: bool):
    g, w = np.polynomial.legendre.leggauss(4)
    r, s = (v.ravel() for v in np.meshgrid(g, g))
    weight = np.outer(w, w).ravel()
    if corners == 3:  # the square folded onto the triangle
        weight = weight * (1 - s) / 8
        r, s = (1 + r) * (1 - s) / 4, (1 + s) / 2
    return (*side_shape(corners, straight, r, s), weight)


def _side_shares(xyz: np.ndarray, corners: int) -> tuple[np.ndarray, np.ndarray]:
    """Integral of each node's shape function over one element side, by area and by area vector."""
    shape, da, db, weight = _quadrature(corners, len(xyz) == corners)
    normal = np.cross(da.T @ xyz, db.T @ xyz) * weight[:, None]
    return shape @ np.linalg.norm(normal, axis=1), shape @ normal


def _model(file: _File, *, mesh_only: bool = False) -> dict[str, Any]:
    """The file with plain numbers for nodes and elements, one load per node and per side."""
    if not file.elements:
        raise AnalysisImportError("The file has no solid elements.")
    used = {n for ids in file.elements.values() for n in ids}
    if mesh_only:
        if file.materials:
            raise AnalysisImportError("mesh_only cannot discard existing material data.")
        if file.unread:
            raise AnalysisImportError("Mesh-only transfer cannot carry: " + "; ".join(file.unread))
        if any(n not in file.nodes for n, _ in file.held):
            raise AnalysisImportError("A restraint refers to a missing node.")
        used.update(file.nodes)  # Keep isolated nodes, including those in named components.
    constraints = list(file.links)
    refs = file.rigid.keys() | file.distributed.keys()
    attached = set()
    if refs or file.springs:
        attached = {n for n, _ in file.held | file.moving.keys()} | {n for row in constraints for n, _ in row}
    if refs & (attached | used):
        raise AnalysisImportError("A coupling reference must be free and separate from the solids.")
    for ref, nodes in (file.rigid | file.distributed).items():
        if not set(nodes) <= used or attached.intersection(nodes):
            raise AnalysisImportError("Couplings need distinct, unconstrained solid nodes.")
        attached.update(nodes)
        if ref in file.distributed:
            constraints.extend(centroid_links(ref, nodes))
    for n, axis, k in file.springs.values():
        if n not in used or n in attached or not 0 < k < math.inf:
            raise AnalysisImportError("Grounded springs need positive finite stiffness on unconstrained solid nodes.")
    used.update(refs)
    used.update(n for row in constraints for n, _ in row)
    if missing := used - file.nodes.keys():
        raise AnalysisImportError(f"{len(missing)} nodes used by elements are not in the file.")
    if any(any(f) for g in file.forces for n, f in g.items() if n not in used):
        raise AnalysisImportError("The file has a force on a node that belongs to no solid element.")
    if any(n not in used for n, _ in file.moving):
        raise AnalysisImportError("A prescribed displacement lies outside the solid elements.")
    if any(file.moving.keys() & row.keys() for row in file.links):
        raise AnalysisImportError("An equation uses a prescribed displacement. Only homogeneous equations are written.")

    def numbers(keys: Any) -> dict[Any, int]:
        own = {k: k[1] if isinstance(k, tuple) else int(k) for k in keys}
        kept = len(set(own.values())) == len(own) and 0 < min(own.values()) and max(own.values()) <= 99_999_999
        return own if kept else {k: i for i, k in enumerate(own, 1)}

    node, element = numbers(n for n in file.nodes if n in used), numbers([*file.elements, *file.springs])
    sets = {}
    if mesh_only:
        for (kind, label), ids in file.sets.items():
            mapping = node if kind == "NSET" else element
            if not re.fullmatch("[A-Z][A-Z0-9_-]{0,79}", label) or not ids or not ids <= mapping.keys():
                raise AnalysisImportError(f"Cannot transfer {kind} {label}: unsupported name, empty set or missing members.")
            sets[kind, label] = sorted(mapping[i] for i in ids)
    names: dict[str, str] = {}
    assignments = {} if mesh_only else {element[e]: file.material_of.get(e, "") for e in file.elements}
    for given in dict.fromkeys(assignments.values()):
        values = file.materials.get(given, {})
        if not {"modulus", "poisson"} <= values.keys():
            raise AnalysisImportError("Some elements have no linear elastic material that could be read.")
        if (file.gravity or file.modes) and not values.get("density"):
            raise AnalysisImportError(f"The file uses gravity or asks for frequencies, but material {given} has no density.")
        name = re.sub(r"[^A-Za-z0-9_]", "_", given if re.match("[A-Za-z]", given) else f"MATERIAL_{given}")[:70]
        names[given] = name if name not in names.values() else f"{name}_{len(names)}"
    held: Counter = Counter()
    for n, axis in file.held:
        if n in used:
            held[node[n]] |= 1 << axis
    links = independent([{(node[n], i): v for (n, i), v in row.items()} for row in constraints],
                        {(n, i) for n, bits in held.items() for i in range(3) if bits >> i & 1})
    for row in links:
        if len(row) == 1:  # it follows only nodes that are held, so it is held too
            for n, axis in row:
                held[n] |= 1 << axis
    side_of, sides = {}, {}
    pressed: dict[frozenset, float] = defaultdict(float)
    for load in file.pressures:
        for side, value in load.items():
            pressed[side] += value
    pulled: dict[frozenset, np.ndarray] = {}
    for where, vector in file.tractions:
        for side in where:
            pulled[side] = pulled.get(side, 0.0) + np.array(vector)
    for e, ids in file.elements.items():
        corners = _CORNERS[len(ids)]
        for i, ring in enumerate(_SIDES[corners]):
            key = frozenset(ids[j] for j in ring)
            if key in pressed or key in pulled:
                side_of[key] = (element[e], i + 1)
                between = dict(zip(map(frozenset, _EDGES[corners]), ids[corners:], strict=False))
                mids = [between[frozenset(p)] for p in zip(ring, ring[1:] + ring[:1], strict=True)] if between else []
                sides[key] = ([ids[j] for j in ring], mids)
    forces: dict[Any, np.ndarray] = {}
    for load in file.forces:
        for n, force in load.items():
            forces[n] = forces.get(n, 0.0) + np.array(force)
    point_axes = {(node[n], i) for n, f in forces.items() for i in range(3) if f[i]}
    for key, vector in pulled.items():
        ring, mids = sides[key]
        for n, share in zip(ring + mids, _side_shares(np.array([file.nodes[n] for n in ring + mids]), len(ring))[0], strict=True):
            forces[n] = forces.get(n, 0.0) + share * vector
    return {
        "nodes": {node[n]: file.nodes[n] for n in file.nodes if n in used},
        "elements": [(element[e], file.kinds.get(e, _TYPES.get(len(ids), "")), [node[n] for n in ids])
                     for e, ids in file.elements.items()],
        "materials": {names[g]: file.materials[g] for g in names},
        "material_of": {eid: names[given] for eid, given in assignments.items()},
        "mesh_only": mesh_only, "sets": sets,
        "held": dict(held),
        "moving": {(node[n], i): value for (n, i), value in file.moving.items()},
        "forces": {(node[n], i): float(f[i]) for n, f in forces.items() for i in range(3) if f[i]},
        "point_axes": point_axes,
        "tractions": {side_of[k]: v for k, v in pulled.items() if v.any()},
        "pressures": {side_of[k]: v for k, v in pressed.items() if v},
        "rings": {side_of[k]: [node[n] for n in sides[k][0]] for k, v in pressed.items() if v},
        "links": [row for row in links if len(row) > 1],
        "rigid": {node[r]: sorted(node[n] for n in ids) for r, ids in file.rigid.items()},
        "springs": {(element[e], node[n], i): k for e, (n, i, k) in file.springs.items()},
        "gravity": [g for g in file.gravity if any(g)], "modes": file.modes, "ties": [],
        "renumbered": any((k[1] if isinstance(k, tuple) else k) != v for k, v in node.items()),
    }


def _inp(model: dict[str, Any], target: str) -> str:
    """One static or modal step in the keywords Abaqus and CalculiX share."""
    def rows(values: Any, width: int = 12) -> list[str]:
        values = list(map(str, values))
        return [", ".join(values[i:i + width]) for i in range(0, len(values), width)]

    lines = ["*HEADING", "Written by CAD-CAE-Copilot", "*NODE"]
    if model["mesh_only"]:
        lines[1] = _MISSING
    lines += [f"{n}, " + ", ".join(f"{float(v):.12G}" for v in p) for n, p in model["nodes"].items()]
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for eid, kind, ids in model["elements"]:
        groups[kind, model["material_of"].get(eid, "")].append((eid, ids))
    for i, ((kind, _), members) in enumerate(groups.items(), 1):
        group = f", ELSET=PART_{i}" if not model["mesh_only"] or model["gravity"] else ""
        lines.append(f"*ELEMENT, TYPE={kind}{group}")
        for eid, ids in members:
            lines += ",\n".join(rows([eid, *ids])).split("\n")
    for (eid, n, axis), k in model["springs"].items():
        lines += [f"*ELEMENT, TYPE=SPRING1, ELSET=GROUND_{eid}", f"{eid}, {n}",
                  f"*SPRING, ELSET=GROUND_{eid}", str(axis + 1), f"{k:.12E}"]
    for ref, ids in model["rigid"].items():
        lines += [f"*NSET, NSET=RIGID_{ref}", *rows(ids), f"*RIGID BODY, NSET=RIGID_{ref}, REF NODE={ref}"]
    for name, values in model["materials"].items():
        lines += [f"*MATERIAL, NAME={name}", "*ELASTIC", f"{values['modulus']:.12G}, {values['poisson']:.12G}"]
        lines += ["*DENSITY", f"{values['density']:.12G}"] if values.get("density") else []
    lines += [f"*SOLID SECTION, ELSET=PART_{i}, MATERIAL={name}" for i, (_, name) in enumerate(groups, 1) if name]
    for (kind, label), ids in model["sets"].items():
        lines += [f"*{kind}, {kind}={label}", *rows(ids)]
    pushed: dict[float, list] = defaultdict(list)
    for where, value in model["pressures"].items():
        pushed[value].append(where)
    for i, members in enumerate(pushed.values(), 1):
        for side in sorted({s for _, s in members}):
            lines += [f"*ELSET, ELSET=LOADED_{i}_S{side}", *rows(e for e, s in members if s == side)]
        lines += [f"*SURFACE, NAME=LOADED_{i}, TYPE=ELEMENT",
                  *(f"LOADED_{i}_S{side}, S{side}" for side in sorted({s for _, s in members}))]
    boundary = []
    for bits in sorted(set(model["held"].values())):
        axes = [i + 1 for i in range(3) if bits >> i & 1]
        name = "HELD_" + "".join("XYZ"[i - 1] for i in axes)
        lines += [f"*NSET, NSET={name}", *rows(n for n, b in model["held"].items() if b == bits)]
        boundary += [f"{name}, {i}, {i}" for i in axes]
    for row in model["links"]:
        terms = [f"{n}, {axis + 1}, {factor:.12G}" for (n, axis), factor in row.items()]
        lines += ["*EQUATION", str(len(terms)), *(", ".join(terms[i:i + 4]) for i in range(0, len(terms), 4))]
    lines += ["*BOUNDARY", *boundary] if boundary else []
    lines += ["*STEP", *(["*FREQUENCY", str(model["modes"])] if model["modes"] else ["*STATIC"])]
    if model["moving"]:
        lines += ["*BOUNDARY", *(f"{n}, {i + 1}, {i + 1}, {value:.12G}" for (n, i), value in model["moving"].items())]
    if model["forces"] and not model["modes"]:
        lines += ["*CLOAD", *(f"{n}, {axis + 1}, {value:.12G}" for (n, axis), value in model["forces"].items())]
    if not model["modes"]:
        if pushed:
            lines += ["*DSLOAD", *(f"LOADED_{i}, P, {value:.12G}" for i, value in enumerate(pushed, 1))]
        for vector in model["gravity"]:
            size = float(np.linalg.norm(vector))
            lines += ["*DLOAD", *(f"PART_{i}, GRAV, {size:.12G}, " + ", ".join(f"{v / size:.12G}" for v in vector)
                                  for i in range(1, len(groups) + 1))]
    if target == "calculix":
        lines += ["*NODE FILE", "U", "*EL FILE", "S"]
    elif target == "abaqus":
        lines.append("*OUTPUT, FIELD, VARIABLE=PRESELECT")
    return "\n".join([*lines, "*END STEP"]) + "\n"


def _compare(model: dict[str, Any], written: str, target: str) -> list[dict[str, Any]]:
    """Read the written file as if it came from someone else. Any difference stops the conversion."""
    back = _model((_read_nastran if target == "nastran" else _read_abaqus)(written), mesh_only=model["mesh_only"])
    size = max(max(map(abs, p)) for p in model["nodes"].values()) or 1.0

    def near(a: dict, b: dict) -> bool:
        scale = max(map(abs, a.values()), default=0.0)
        return a.keys() == b.keys() and all(abs(v - b[k]) <= 1e-8 * scale for k, v in a.items())

    def total(m: dict[str, Any]) -> list[float]:
        return [round(math.fsum(v for (_, i), v in m["forces"].items() if i == axis), 6) for axis in range(3)]

    def materials(m: dict[str, Any]) -> dict:
        by_name = {name: tuple(f"{v.get(k, 0):.8G}" for k in ("modulus", "poisson", "density")) for name, v in m["materials"].items()}
        return {e: by_name[name] for e, name in m["material_of"].items()}

    def rows(m: dict[str, Any]) -> dict:
        return {(next(iter(row)), entry): factor for row in m["links"] for entry, factor in row.items()}

    found = [
        ("nodes", len(back["nodes"]), back["nodes"].keys() == model["nodes"].keys() and all(
            math.dist(p, back["nodes"][n]) <= 1e-8 * size for n, p in model["nodes"].items())),
        ("elements", len(back["elements"]),
         {e: ids for e, _, ids in back["elements"]} == {e: ids for e, _, ids in model["elements"]}),
        ("equations between nodes", len(back["links"]), near(rows(model), rows(back))),
        ("connected pieces of mesh", max(_pieces(back).values()), _pieces(back) == _pieces(model)),
        ("materials", len(model["materials"]), materials(back) == materials(model)),
        ("held nodes", len(back["held"]), back["held"] == model["held"]),
    ]
    if model["mesh_only"]:
        found.append(("named sets", len(model["sets"]), all(
            back["sets"].get(key) == ids for key, ids in model["sets"].items())))
    if model["rigid"] or back["rigid"]:
        found.append(("rigid bodies", len(back["rigid"]), model["rigid"] == back["rigid"]))
    if model["springs"] or back["springs"]:
        a, b = model["springs"], back["springs"]
        found.append(("grounded springs", len(b), a.keys() == b.keys() and all(
            math.isclose(value, b[key], rel_tol=1e-8) for key, value in a.items())))
    if model["moving"] or back["moving"]:
        a, b = model["moving"], back["moving"]
        found.append(("prescribed displacements", len(b), a.keys() == b.keys() and all(
            math.isclose(value, b[key], rel_tol=1e-8) for key, value in a.items())))
    if model["modes"]:
        found.append(("frequencies asked for", back["modes"], back["modes"] == model["modes"]))
    else:
        gravity = [np.sum(m["gravity"] or [[0.0] * 3], axis=0) for m in (model, back)]
        found += [
            ("total of the forces on nodes", total(back), near(model["forces"], back["forces"])),
            ("element sides under pressure", len(back["pressures"]), near(
                {frozenset(model["rings"][k]): v for k, v in model["pressures"].items()},
                {frozenset(back["rings"][k]): v for k, v in back["pressures"].items()})),
            ("gravity", gravity[1].round(6).tolist(), bool(np.allclose(*gravity, rtol=1e-8, atol=0))),
        ]
    if wrong := [name for name, _, same in found if not same]:
        raise AnalysisImportError(f"The written file does not say the same as the source ({', '.join(wrong)}). Nothing was written.")
    return [{"check": name, "value": value} for name, value, _ in found]


def _pieces(model: dict[str, Any]) -> dict[int, int]:
    """Which piece of the mesh each node belongs to. Elements hang together only through nodes they share."""
    parent = {n: n for n in model["nodes"]}

    def root(n: int) -> int:
        while parent[n] != n:
            parent[n] = n = parent[parent[n]]
        return n

    for _, _, ids in model["elements"]:
        first = root(ids[0])
        for n in ids[1:]:
            parent[root(n)] = first
    for ref, ids in model["rigid"].items():
        for n in ids:
            parent[root(n)] = root(ref)
    along: dict[frozenset, set[int]] = defaultdict(set)
    for row in model["links"]:
        axes = {axis for _, axis in row}
        first, *others = (root(n) for n, _ in row)
        for other in others:
            along[frozenset((first, other))] |= axes
    for pair, axes in along.items():
        if len(pair) == 2 and len(axes) == 3:  # joined along one axis only, they can still slide
            a, b = map(root, pair)
            parent[a] = b
    order: dict[int, int] = {}
    return {n: order.setdefault(root(n), len(order) + 1) for n in parent}


def _loose(model: dict[str, Any]) -> list[str]:
    """Where the model comes apart, although it may look connected on the screen."""
    from scipy.spatial import cKDTree

    piece = _pieces(model)
    count = max(piece.values())
    if count == 1:
        return []
    nodes = list(model["nodes"])
    points = np.array([model["nodes"][n] for n in nodes], float)
    label = np.array([piece[n] for n in nodes])
    pairs = cKDTree(points).query_pairs(1e-6 * float(np.ptp(points, axis=0).max()), output_type="ndarray")
    apart = int((label[pairs[:, 0]] != label[pairs[:, 1]]).sum())
    found = [f"The mesh has {count} separate pieces. No shared node or equation in the written file connects them."]
    if apart:
        found.append(f"{apart} pairs of nodes of different pieces lie at the same place without being connected. "
                     "The pieces touch there but move independently.")
    free = sorted(set(piece.values()) - {piece[n] for n in model["held"]} - {piece[n] for n, _ in model["moving"]}
                  - {piece[n] for _, n, _ in model["springs"]})
    if free and not model["modes"]:
        at = {p: points[label == p].mean(0).round(3).tolist() for p in free[:5]}
        found.append(f"{len(free)} of the pieces have no support of their own, centred at "
                     f"{', '.join(map(str, at.values()))}{' and others' if len(free) > 5 else ''}.")
    return found


def _surface_checks(model: dict[str, Any]) -> list[str]:
    """Source mesh evidence only: whole boundary sides, connected through complete edges."""
    nodes = model["nodes"]
    held = {(n, i) for n, bits in model["held"].items() for i in range(3) if bits >> i & 1}
    constraints = {"Held": held, "Prescribed displacement": set(model["moving"])}
    remaining = {label: keys.copy() for label, keys in constraints.items()}
    loads = {} if model["modes"] else model["pressures"]
    tractions = {} if model["modes"] else model["tractions"]
    candidates = set(model["held"]) | {n for n, _ in model["moving"]}
    loaded = {e for e, _ in loads.keys() | tractions.keys()}
    # Count both owners even when only one element carries a load.
    for e, _, ids in model["elements"]:
        if e in loaded:
            candidates.update(ids)
    boundary = {}
    for e, _, ids in model["elements"]:
        corners = _CORNERS[len(ids)]
        if not candidates.intersection(ids):
            continue
        between = dict(zip(map(frozenset, _EDGES[corners]), ids[corners:], strict=False))
        for side, ring in enumerate(_SIDES[corners], 1):
            face = [ids[j] for j in ring]
            key = frozenset(face)
            if not key <= candidates:
                continue
            if key in boundary:
                boundary[key] = None
                continue
            if between:
                face += [between[frozenset(p)] for p in zip(ring, ring[1:] + ring[:1], strict=True)]
            boundary[key] = ((e, side), face)

    def position(ids: set[int]) -> str:
        xyz = np.array([nodes[n] for n in ids])
        return ", ".join(f"{axis}={a:.9g}" if a == b else f"{axis}={a:.9g} to {b:.9g}"
                         for axis, a, b in zip("XYZ", xyz.min(0), xyz.max(0), strict=True))

    groups: dict[str, list] = defaultdict(list)
    lines = []
    seen = set()
    for key, entry in boundary.items():
        if entry is None:
            continue
        where, face = entry
        labels = []
        for label, keys in constraints.items():
            axes = [i for i in range(3) if all((n, i) in keys for n in face)]
            if axes:
                labels.append(label + " " + "".join("XYZ"[i] for i in axes))
                remaining[label].difference_update((n, i) for n in face for i in axes)
        xyz = np.array([nodes[n] for n in face])
        if where in loads:
            normal = "".join(axis for axis, span in zip("XYZ", np.ptp(xyz, axis=0), strict=True) if not span)
            labels.append("Pressure (normal" + (f" along {normal}" if len(normal) == 1 else "") + ")")
        if where in tractions:
            labels.append("Traction " + "".join("XYZ"[i] for i, v in enumerate(tractions[where]) if v))
        if not labels:
            continue
        seen.add(where)
        area = float(_side_shares(xyz - xyz[0], len(key))[0].sum())
        for label in labels:
            groups[label].append((face, len(key), area))

    for label, faces in groups.items():
        for patch, areas in _patches(faces):
            estimate = f"approximately {sum(areas):.9g}" if all(0 < a < math.inf for a in areas) else "not verifiable"
            count = "1 mesh side" if len(areas) == 1 else f"{len(areas)} mesh sides"
            lines.append(f"{label}: {count}; {position(patch)}; area {estimate}.")
    for label, sides in (("Pressure", loads), ("Traction", tractions)):
        if missing := sides.keys() - seen:
            count = "1 side" if len(missing) == 1 else f"{len(missing)} sides"
            lines.append(f"{label}: {count} without a unique boundary face; area not verifiable.")
    if not model["modes"]:
        remaining["Nodal force"] = model["point_axes"]
    for label, keys in remaining.items():
        for i, axis in enumerate("XYZ"):
            if ids := {n for n, a in keys if a == i}:
                count = "1 node" if len(ids) == 1 else f"{len(ids)} nodes"
                lines.append(f"{label} {axis}: {count}; {position(ids)}; surface area not verifiable.")
    return lines


def _patches(faces: list):
    """Sides meeting at a point or sharing only part of a quadratic edge stay separate."""
    neighbors: dict[frozenset, list[int]] = defaultdict(list)
    edges = []
    for j, (face, count, _) in enumerate(faces):
        ring, mids = face[:count], face[count:]
        edges.append([])
        for i, n in enumerate(ring):
            edge = frozenset([n, ring[(i + 1) % count], *mids[i:i + 1]])
            edges[j].append(edge)
            neighbors[edge].append(j)
    todo = set(range(len(faces)))
    while todo:
        stack = [todo.pop()]
        patch, areas = set(), []
        while stack:
            j = stack.pop()
            face, _, area = faces[j]
            patch.update(face)
            areas.append(area)
            for edge in edges[j]:
                for other in neighbors.pop(edge, []):
                    if other in todo:
                        todo.remove(other)
                        stack.append(other)
        yield patch, areas


def _notes(file: _File, model: dict[str, Any], kind: str, target: str) -> list[str]:
    notes = ["Names of sets and surfaces, output requests and material values that a linear analysis does not use are left out."]
    if model["mesh_only"]:
        notes = [_MISSING, "Source output requests are not transferred."]
        if file.used - {""}:
            notes.append("Unresolved material references are not assigned: " + ", ".join(sorted(file.used - {""})) + ".")
    if file.unit_comment:
        notes.append(f"Source unit comment (unverified): {file.unit_comment}. Numbers unchanged.")
    else:
        notes.append(f"The numbers are in {file.unit}, as in the source." if file.unit else
                     "The numbers are unchanged and the source names no unit. Use the unit system of the source.")
    if model["renumbered"]:
        notes.append("Nodes and elements were numbered anew, because several parts used the same numbers.")
    if file.tractions:
        notes.append("Loads per area along a direction are written as the equal forces on nodes.")
    kinds = sorted({k for _, k, _ in model["elements"]} - {"C3D4", "C3D10"})
    if kinds and target == "nastran":
        notes.append(("The source used " + ", ".join(kinds) + ". " if kind == "abaqus" else "") + "Each solver has its own "
                     "formulation for bricks and wedges, so results can differ on a coarse mesh.")
    elif kinds and kind != "abaqus":
        notes.append(f"Bricks and wedges are written as {', '.join(kinds)}. Results can differ from the source program's on a coarse mesh.")
    if model["links"]:
        notes.append("Bonded surfaces and coupled nodes are written as equations between nodes, which every solver here reads. "
                     "They act node by node, so a source program that spreads a bond over the surface can give slightly different results. "
                     "The stress right at a bond can be uneven.")
    if not model["mesh_only"] and file.sets:
        notes.append("Named sets omitted: " + ", ".join(f"{k} {label}" for k, label in sorted(file.sets)) + ".")
    if file.element_surfaces:
        count = len(file.element_surfaces)
        labels = []
        for name in file.element_surfaces[:16]:
            label = "".join(c if c.isprintable() and c != "`" else "?" for c in name[:80])
            labels.append(f"`{label}{'...' if len(name) > 80 else ''}`")
        if count > len(labels):
            labels.append(f"and {count - len(labels)} more")
        notes.append(f"Named element surface definitions omitted ({count}): " + ", ".join(labels) + ".")
        if not model["modes"] and model["pressures"]:
            notes.append("Pressure loads are preserved on element sides without the original surface names.")
    if file.thermal_properties:
        notes.append("Thermal properties omitted: " + ", ".join(f"`*{p}`" for p in sorted(file.thermal_properties)) + ".")
    notes += file.told
    if not model["held"] and not model["moving"] and not model["springs"]:
        notes.append("The source holds nothing. Add supports before you solve.")
    if not model["modes"] and not (model["moving"] or model["forces"] or model["pressures"] or model["gravity"]):
        notes.append("The source has no load.")
    if target == "ansys":
        notes.append("Add an External Model system in Workbench, choose this file and set its unit system." + (
            " Connect it to a Modal system: the analysis type in the file is ignored." if model["modes"] else ""))
    return notes


def convert(source: Path, target: str, case: int | None = None,
            accept: list[str] | None = None, *, mesh_only: bool = False) -> tuple[str, str, dict[str, Any]]:
    """``(file name, text, record)`` of the file for ``target``. Writes nothing."""
    if target not in TARGETS:
        raise AnalysisImportError(f"Use one of {', '.join(TARGETS)}.")
    file, kind = read_file(source, case)
    if file.moving and target not in ("calculix", "nastran"):
        raise AnalysisImportError("Prescribed displacements are written only for CalculiX and Nastran.")
    inside = {n for ids in file.elements.values() for n in ids}
    if any(n not in inside for row in file.links for n, _ in row):
        file.skip("nodes coupled to a point outside the solid elements")
        file.links = [row for row in file.links if all(n in inside for n, _ in row)]
    unread = [*file.unread, *(f"the plastic curve of material {name}" for name in sorted(file.used)
                              if "yield" in file.materials.get(name, {}))]
    record: dict[str, Any] = {"source": source.name, "source_format": kind, "target": target, "not_read": unread,
                              "opened_in_target": False}
    if case is not None:
        record["file_case"] = case
    missing = bool(file.elements) and not file.materials
    if mesh_only or missing:
        issues = [*unread, *file.mesh_issues]
        if file.materials:
            issues.append("existing material data")
        if len({file.material_of.get(e, "") for e in file.elements}) > 1:
            issues.append("multiple material assignments")
        if target == "nastran":
            issues.extend(f"{k} {label}" for k, label in file.sets)
        if file.modes and (file.forces or file.pressures or file.tractions or file.gravity):
            issues.append("loads in a modal analysis")
        if issues:
            record["not_read"] = list(dict.fromkeys(issues))
            record["message"] = "Mesh-only transfer cannot carry: " + "; ".join(record["not_read"]) + ". Nothing was written."
            return "", "", record
    if (file.rigid or file.distributed or file.springs) and (target != "calculix" or file.modes or unread):
        details = f" Not read: {'; '.join(unread)}." if unread else ""
        raise AnalysisImportError("Rigid bodies, distributing couplings and grounded springs require a fully read "
                                  "static model and CalculiX." + details)
    if set(unread) - set(accept or []):
        return "", "", record
    model = _model(file, mesh_only=missing)
    counts = {len(ids) for _, _, ids in model["elements"]}
    if 13 in counts and target != "nastran" or 5 in counts and target == "calculix":
        raise AnalysisImportError(f"The mesh has pyramids with {'13' if 13 in counts else '5'} nodes, which {TARGETS[target]} does not have.")
    if target == "nastran" and any(len(ids) in (5, 13) for e, _, ids in model["elements"] if any(e == s[0] for s in model["pressures"])):
        raise AnalysisImportError("Pressure on pyramids is not written for Nastran.")
    changed = set()
    if target == "calculix":
        changed = {(k, _TYPES[len(ids)]) for _, k, ids in model["elements"] if k not in _CALCULIX}
        if missing and changed:
            raise AnalysisImportError("CalculiX does not support: " + ", ".join(sorted(k for k, _ in changed)))
        model["elements"] = [(e, k if k in _CALCULIX else _TYPES[len(ids)], ids) for e, k, ids in model["elements"]]
    if missing and mesh_only is not True:
        record["message"] = (f"{_MISSING} Transfer the mesh without material data? Nothing was written. "
                             "Ask in chat and retry with mesh_only=true only after confirmation.")
        return "", "", record
    if mesh_only:
        record["mesh_only"] = True
    unit = f" in {file.unit}" if file.unit else ""
    try:
        title = _MISSING if mesh_only else f"Written by CAD-CAE-Copilot{unit}"
        text = _nastran_deck({**model, "title": title}) if target == "nastran" else _inp(model, target)
    except HandoffError as exc:
        raise AnalysisImportError(str(exc)) from exc
    if file.unit_comment:
        marker = "$" if target == "nastran" else "**"
        text = f"{marker} {file.unit_comment}\n" + text
    record.update(checks=_compare(model, text, target), warnings=_loose(model), notes=_notes(file, model, kind, target))
    record["surface_checks"] = _surface_checks(model)
    record["notes"] += [f"CalculiX has no element {old}, so {new} is used." for old, new in sorted(changed)]
    return f"{source.stem}.{'bdf' if target == 'nastran' else 'inp'}", text, record


def _page(name: str, record: dict[str, Any]) -> str:
    step = f", step or subcase {record['file_case']}" if "file_case" in record else ""
    lines = [f"# {name} for {TARGETS[record['target']]}", "", f"Converted from `{record['source']}`{step}. The mesh is the same.", "",
             "## Carried over and read back", "", *(f"- {c['check']}: {c['value']}" for c in record["checks"])]
    if record.get("surface_checks"):
        lines += ["", "## Loads and restraints on the source mesh", "",
                  "Positions are node ranges in source length units. Areas are in squared source length units, "
                  "integrated over mesh sides including midside nodes. Restraints cover a side only where all its "
                  "nodes share the indicated axes.", "", *(f"- {line}" for line in record["surface_checks"])]
    if record["not_read"]:
        lines += ["", "## Left out", "", *(f"- {item}" for item in record["not_read"])]
    if record["warnings"]:
        lines += ["", "## Check these connections", "", *(f"- {item}" for item in record["warnings"])]
    lines += ["", "## Good to know", "", *(f"- {note}" for note in record["notes"])]
    if record["target"] != "calculix":
        lines += ["", f"This file has not been opened in {TARGETS[record['target']]}. Compare supports, loads and one result before you rely on it."]
    return "\n".join(lines) + "\n"


def _deliver(source: Path, target: str, name: str, data: bytes, write_page: Callable[[str, dict[str, Any]], str],
             record: dict[str, Any]) -> dict[str, Any]:
    stem, number = plain_name(source).stem, 1
    folder = source.with_name(f"{stem}-for-{target}")
    while folder.exists():
        number += 1
        folder = source.with_name(f"{stem}-for-{target}-{number}")
    page_text = write_page(name, record)
    folder.mkdir()
    try:
        (folder / name).write_bytes(data)
        (folder / "README.md").write_text(page_text, encoding="utf-8")
    except OSError:
        (folder / "README.md").unlink(missing_ok=True)
        (folder / name).unlink(missing_ok=True)
        folder.rmdir()
        raise
    return {"status": "completed", "path": str(folder), "files": [name, "README.md"], **record}


def convert_file(inp: dict[str, Any]) -> dict[str, Any]:
    """Write the converted file and its page into a new folder beside the source."""
    source, target = Path(str(inp.get("source_path") or "")), str(inp.get("target") or "")
    try:
        handoff = inp.get("handoff")
        if "handoff" in inp and (target != "step" or not isinstance(handoff, str) or handoff not in HANDOFFS):
            raise CadConvertError("bad_input", f"handoff requires target step and one of: {', '.join(HANDOFFS)}.")
        if target == "envelope":
            if set(inp) != {"source_path", "target"} or not isinstance(inp["source_path"], str):
                raise CadConvertError("bad_input", "For envelope, supply only source_path and target.")
            data, record = to_envelope(source)
            return _deliver(source, target, "envelope.step", data, page, record)
        mesh_only = inp.get("mesh_only", False)
        if not isinstance(mesh_only, bool) or mesh_only and target not in TARGETS:
            raise AnalysisImportError("mesh_only must be a boolean for an analysis target.")
        if "parts_projection" in inp and (target != "parts" or inp["parts_projection"] not in ("first_angle", "third_angle")):
            raise CadConvertError("bad_input", "parts_projection requires target parts and first_angle or third_angle.")
        previous, revision = inp.get("previous_step"), inp.get("revision")
        if "previous_step" in inp or "revision" in inp:
            if target != "parts" or not isinstance(previous, str) or not isinstance(revision, str):
                raise CadConvertError("bad_input", "Supply previous_step and revision together for parts only.")
        if "supplier_parts" in inp and (target != "parts" or not isinstance(inp["supplier_parts"], list)
                                        or not 1 <= len(inp["supplier_parts"]) <= 64):
            raise CadConvertError("bad_input", "For target parts, supply supplier_parts as a list of 1–64 mappings.")
        if target == "parts":
            from . import parts_delivery

            if any(inp.get(key) is not None for key in ("k_factor", "file_case")) or inp.get("accept_not_read"):
                raise CadConvertError("bad_input", "For parts, omit k_factor, file_case and accept_not_read.")
            data, record = parts_delivery.package(source, inp.get("parts_projection"), inp.get("supplier_parts"),
                                                  previous_step=previous, revision=revision)
            name = f"parts-{revision}.zip" if revision else "parts.zip"
            return _deliver(source, target, name, data, parts_delivery.page, record)
        if target == "freecad":
            data, record = to_freecad(source)
            ext = "FCStd" if record["target"] == "freecad" else "step"
            return _deliver(source, target, f"{source.stem}.{ext}", data, page, record)
        if target == "flat":
            data, record = sheet_metal.to_flat(source, inp.get("k_factor"))
            return _deliver(source, target, f"{plain_name(source).stem}-flat.dxf", data, sheet_metal.page, record)
        if target == "step":
            data, record = to_step(source)
            if handoff:
                record["handoff"] = step_handoff(handoff, record)
            return _deliver(source, target, f"{plain_name(source).stem}.step", data, page, record)
        name, text, record = convert(source, target, inp.get("file_case"), inp.get("accept_not_read"), mesh_only=mesh_only)
        if not text:
            if "message" in record:
                status = "error" if record["not_read"] else "needs_user_input"
                return {"status": status, "code": "not_converted", **record}
            return {"status": "needs_user_input", "code": "not_read", **record, "message":
                    "Nothing was written, because the file holds content that cannot be carried over: "
                    f"{'; '.join(record['not_read'])}. Show this to the user. If they agree to leave it out, call again "
                    "with accept_not_read set to this list."}
        return _deliver(source, target, name, text.encode("ascii", errors="replace"), _page, record)
    except CadConvertError as exc:
        message = str(exc)
        if handoff and exc.code != "bad_input" and plain_name(source).suffix.lower() == ".prt":
            message += " The .prt extension alone cannot distinguish NX from Creo. Confirm the source program and request its STEP export."
        return {"status": "error", "code": exc.code, "message": message, **exc.details}
    except AnalysisImportError as exc:
        if exc.cases:
            return {"status": "needs_user_input", "code": "choose_case", "message": str(exc), "cases": exc.cases}
        return {"status": "error", "code": "not_converted", "message": str(exc).replace("from_file must be", "source_path must be")}
    except OSError as exc:
        return {"status": "error", "code": "not_written", "message": str(exc)}
