"""An analysis file rewritten for another program: same mesh, material, supports and loads.

Read back before delivery. Only an explicitly approved shell comparison creates a second mesh and solves.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from .analysis_import import (
    SUFFIXES, _ANSYS, _MAX_BYTES, _abaqus_cards, _nastran_cards, _real,
    _CORNERS, _EDGES, _SIDES, AnalysisImportError, _File, _read_abaqus, _read_nastran, read_file)
from . import sheet_metal
from .cad_convert import CadConvertError, page, plain_name, to_freecad, to_step
from .mesh_links import centroid_links, independent, side_shape
from .software_handoff import HandoffError, _nastran_deck, _wide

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
    notes += file.told
    if not model["held"] and not model["moving"] and not model["springs"]:
        notes.append("The source holds nothing. Add supports before you solve.")
    if not model["modes"] and not (model["moving"] or model["forces"] or model["pressures"] or model["gravity"]):
        notes.append("The source has no load.")
    if target == "ansys":
        notes.append("Add an External Model system in Workbench, choose this file and set its unit system." + (
            " Connect it to a Modal system: the analysis type in the file is ignored." if model["modes"] else ""))
    return notes


# Shells share node counts with solids but have ordered faces and rotational supports.
class _Shells:
    def __init__(self):
        self.nodes = {}
        self.elements = {}
        self.elastic = {}
        self.section = {}  # element -> (material, thickness, node offset from midsurface / thickness)
        self.held = set()
        self.pressure = {}  # positive along the ordered face normal
        self.forces = {}
        self.unused = set()
        self.explicit_static = False

    def check(self, *, generated_s6=False):
        if not self.elements or self.elements.keys() != self.section.keys():
            raise AnalysisImportError("Every shell needs a single isotropic section with thickness.")
        used = set()
        for e, ids in self.elements.items():
            mat, t, offset = self.section[e]
            if mat not in self.elastic or t <= 0 or abs(offset) > .5 + 1e-9:
                raise AnalysisImportError(f"Shell {e} needs elastic data, positive thickness and offset within the section.")
            if len(ids) not in ((6,) if generated_s6 else (3, 4, 8)) or len(set(ids)) != len(ids):
                raise AnalysisImportError(f"Check shell {e} connectivity.")
            used.update(ids)
        if used != self.nodes.keys() or any(not 0 < n <= 99999999 for n in used | self.elements.keys()):
            raise AnalysisImportError("Use only connected shell nodes and positive IDs of at most eight digits.")
        if not self.pressure.keys() <= self.elements.keys() or any(
                n not in used or not 1 <= i <= end for table, end in [(self.held, 6), (self.forces, 3)] for n, i in table):
            raise AnalysisImportError("Check shell load and support IDs and degrees of freedom.")
        if any(e <= 0 or not -1 < nu < .5 or rho < 0 for e, nu, rho in self.elastic.values()):
            raise AnalysisImportError("Check shell modulus, Poisson ratio and density.")
        if any(not math.isfinite(x) for row in self.values() for x in row):
            raise AnalysisImportError("Shell values must be finite.")

    def values(self):
        for n in sorted(self.nodes):
            yield self.nodes[n]
        for e in sorted(self.elements):
            mat, t, offset = self.section[e]
            yield (*self.elastic[mat], t, offset)
        for loads in (self.pressure, self.forces):
            yield [loads[k] for k in sorted(loads)]


def _unique(table, key, value):
    if key in table:
        raise AnalysisImportError(f"Repeated shell entry for {key}.")
    table[key] = value


def _shell_inp(text, *, generated_s6=False):
    # _abaqus_cards strips quotes and folds case, merging distinct quoted names.
    for line in text.splitlines():
        if not line.lstrip().startswith("**") and re.search(r'(?:^|\b(?:NSET|ELSET|NAME|MATERIAL)\s*=)\s*"', line, re.I):
            raise AnalysisImportError("Use unquoted shell set and material names distinct ignoring case.")
    m = _Shells()
    nodes, elements = defaultdict(set), defaultdict(set)
    densities = {}
    material = None
    procedure = []
    valid_step = True

    def members(token, sets):
        if token.isdigit():
            return [int(token)]
        if not sets.get(token.upper()):
            raise AnalysisImportError(f"Unknown shell set {token}.")
        return sets[token.upper()]

    options = {"NODE": {"NSET"}, "ELEMENT": {"TYPE", "ELSET"}, "MATERIAL": {"NAME"},
               "SHELL SECTION": {"MATERIAL", "ELSET", "OFFSET"}, "NSET": {"NSET"}, "ELSET": {"ELSET"}}
    for key, opt, rows in _abaqus_cards(text):
        if key in {"STEP", "STATIC", "END STEP"}:
            procedure.append(key)
            if rows:
                valid_step = False
        if key in {"DLOAD", "CLOAD"} and rows and procedure != ["STEP", "STATIC"]:
            valid_step = False
        if key in {"HEADING", "PREPRINT", "OUTPUT", "NODE FILE", "EL FILE", "NODE PRINT", "NODE OUTPUT", "ELEMENT OUTPUT"}:
            continue
        if key == "STEP" and opt.get("NLGEOM") == "NO":
            del opt["NLGEOM"]
        if key == "STATIC" and opt.get("SOLVER") == "PARDISO":
            del opt["SOLVER"]
        if key in {"BOUNDARY", "CLOAD", "DLOAD"} and opt == {"OP": "NEW"} and not rows:
            if not {"BOUNDARY": m.held, "CLOAD": m.forces, "DLOAD": m.pressure}[key]:
                continue
        if key in {"EXPANSION", "CONDUCTIVITY", "SPECIFIC HEAT"} and not opt.keys() - {"ZERO"}:
            # Thermal loads and temperature fields are rejected separately.
            m.unused.add(f"*{key} of material {material}")
            continue
        if extra := opt.keys() - options.get(key, set()):
            raise AnalysisImportError(f"Shell *{key} does not support {sorted(extra)}.")
        if key == "NODE":
            for n, x, y, z in rows:
                _unique(m.nodes, int(n), tuple(map(float, (x, y, z))))
                if "NSET" in opt:
                    nodes[opt["NSET"]].add(int(n))
        elif key == "ELEMENT":
            kind = opt["TYPE"]
            if kind not in ({"S6"} if generated_s6 else {"S3", "S4", "S8"}):
                raise AnalysisImportError(f"Shell conversion does not support {kind}; use S3, S4 or S8 only.")
            for e, *ids in rows:
                if len(ids) != int(kind[1]):
                    raise AnalysisImportError(f"Check {kind} element {e}.")
                _unique(m.elements, int(e), tuple(map(int, ids)))
                if "ELSET" in opt:
                    elements[opt["ELSET"]].add(int(e))
        elif key in ("NSET", "ELSET"):
            sets = nodes if key == "NSET" else elements
            sets[opt[key]].update(int(x) for row in rows for x in row if x)
        elif key == "MATERIAL":
            material = opt["NAME"]
        elif key == "ELASTIC":
            [(young, nu)] = rows
            _unique(m.elastic, material, (float(young), float(nu), 0.))
        elif key == "DENSITY":
            [row] = rows
            [rho] = [float(x) for x in row if x]
            _unique(densities, material, rho)
        elif key == "SHELL SECTION":
            [row] = rows
            if any(row[1:]):
                raise AnalysisImportError("Only constant shell thickness and default integration are supported.")
            t = float(row[0])
            offset = opt.get("OFFSET", "0")
            for e in members(opt["ELSET"], elements):
                _unique(m.section, e, (opt["MATERIAL"], t, float({"SPOS": ".5", "SNEG": "-.5"}.get(offset, offset))))
        elif key == "BOUNDARY":
            for token, first, *rest in rows:
                if len(rest) > 2 or (len(rest) == 2 and float(rest[1] or 0)):
                    raise AnalysisImportError("Only zero shell restraints are supported.")
                last = (rest and rest[0]) or first
                if first.upper() == "ENCASTRE" and not rest:
                    first, last = "1", "6"
                if not 1 <= int(first) <= int(last) <= 6:
                    raise AnalysisImportError("Shell support DOFs must be 1 through 6.")
                m.held.update((n, i) for n in members(token, nodes) for i in range(int(first), int(last) + 1))
        elif key == "DLOAD":
            for token, label, p in rows:
                if label.upper() != "P":
                    raise AnalysisImportError("Only shell pressure *DLOAD, label P is supported.")
                for e in members(token, elements):
                    _unique(m.pressure, e, float(p))
        elif key == "CLOAD":
            for token, axis, f in rows:
                for n in members(token, nodes):
                    _unique(m.forces, (n, int(axis)), float(f))
        elif key == "STEP":
            if procedure.count("STEP") > 1:
                raise AnalysisImportError("Use one linear static shell step.")
        elif key not in {"STATIC", "END STEP"}:
            raise AnalysisImportError(f"Unsupported shell keyword *{key}.")
    for mat, rho in densities.items():
        m.elastic[mat] = (*m.elastic[mat][:2], rho)
    m.explicit_static = valid_step and procedure == ["STEP", "STATIC", "END STEP"]
    return m


def _write_shell_inp(m, target):
    lines = ["*HEADING", "Linear shells", "*NODE"]
    lines.extend(f"{n}, {x}, {y}, {z}" for n, (x, y, z) in m.nodes.items())
    materials = {mat: i for i, mat in enumerate(m.elastic, 1)}
    for mat, (young, nu, rho) in m.elastic.items():
        lines.extend([f"*MATERIAL, NAME=M{materials[mat]}", "*ELASTIC", f"{young}, {nu}"])
        if rho:
            lines.extend(["*DENSITY", str(rho)])
    groups = defaultdict(list)
    for e, ids in m.elements.items():
        groups[len(ids), *m.section[e]].append(e)
    for i, ((count, mat, t, offset), members) in enumerate(groups.items(), 1):
        if target == "abaqus" and count == 8:
            raise AnalysisImportError("Abaqus S8R is not a direct S8 mapping. No formulation was substituted.")
        lines.append(f"*ELEMENT, TYPE=S{count}, ELSET=E{i}")
        lines.extend(", ".join(map(str, (e, *m.elements[e]))) for e in members)
        lines.extend([f"*SHELL SECTION, ELSET=E{i}, MATERIAL=M{materials[mat]}, OFFSET={offset}", str(t)])
    if m.held:
        lines.append("*BOUNDARY")
        lines.extend(f"{n}, {axis}, {axis}" for n, axis in sorted(m.held))
    lines.extend(["*STEP", "*STATIC"])
    if m.pressure:
        lines.append("*DLOAD")
        lines.extend(f"{e}, P, {p}" for e, p in m.pressure.items())
    if m.forces:
        lines.append("*CLOAD")
        lines.extend(f"{n}, {axis}, {f}" for (n, axis), f in m.forces.items())
    lines.extend(["*NODE FILE", "U, RF"] if target == "calculix" else ["*OUTPUT, FIELD, VARIABLE=PRESELECT"])
    return "\n".join([*lines, "*END STEP", ""])


def _shell_case(lines, case):
    common, cases = {}, {}
    here = common
    for line in lines:
        line = line.strip()
        if not line or line in {"SOL 1", "SOL 101", "CEND", "BEGIN BULK"} or re.match(
                r"ID\s+|(?:TITLE|ECHO|SET\s+\d+|DISP(?:LACEMENT)?|SPCFORCES?|ELFORCE|GPFORCE|"
                r"MPCFORCE|OLOAD|STRESS|STRAIN|ELDATA)\s*(?:\([^)]*\))?\s*=", line):
            continue
        if match := re.fullmatch(r"SUBCASE\s+(\d+)", line):
            here = {}
            _unique(cases, int(match[1]), here)
        elif match := re.fullmatch(r"(LOAD|SPC)\s*=\s*(\d+)", line):
            _unique(here, match[1], int(match[2]))
        elif match := re.fullmatch(r"LABEL\s*=\s*(.+)", line):
            here["title"] = match[1]
        else:
            raise AnalysisImportError(f"Unsupported shell case control: {line}.")
    if not cases:
        cases[1] = {}
    if case is None and len(cases) == 1:
        case = next(iter(cases))
    if case not in cases:
        choices = [{"id": n, "title": c.get("title", "")} for n, c in cases.items()]
        listed = ", ".join(f"{n} ({c['title']})" if "title" in c else str(n) for n, c in cases.items())
        raise AnalysisImportError(f"The file has these load cases: {listed}. Name one with file_case.", choices)
    return common | cases[case], {key: {c.get(key, common.get(key)) for c in cases.values()} for key in ("LOAD", "SPC")}


def _shell_bdf(text, case=None):
    m = _Shells()
    props, pending = {}, {}
    lines = [line.partition("$")[0].rstrip().upper() for line in text.splitlines()]
    for i, line in enumerate(lines):
        if re.match(r"^\s*ENDDATA\b", line):
            if line.strip() != "ENDDATA" or any(lines[i+1:]):
                raise AnalysisImportError("Remove non-comment content after shell ENDDATA.")
            break
    start = next((i + 1 for i, line in enumerate(lines) if line.strip() == "BEGIN BULK"), 0)
    selected, referenced = _shell_case(lines[:start], case)
    m.explicit_static = sum(line.strip() in {"SOL 1", "SOL 101"} for line in lines[:start]) == 1
    for line in lines[start:]:
        if "," in line and any(line.split(",")[5 if line.split(",")[0].strip().endswith("*") else 9:]):
            raise AnalysisImportError("Use at most eight shell fields per Nastran line.")
    for name, f in _nastran_cards(lines[start:]):
        if name == "ENDDATA" or (name == "PARAM" and f[0] in {"SOLLIB", "GRDPNT", "POST"} and not any(f[2:])):
            continue
        if name == "DEBUG" and f[:2] in (["192", "2"], ["200", "1"]) and not any(f[2:]):
            continue
        if name == "GRID" and not any(f[5:]) and not _real(f[1]):
            _unique(m.nodes, int(f[0]), tuple(map(_real, f[2:5])))
        elif name == "MAT1" and not any(f[5:8] + f[11:]) and f[3]:
            young, nu = _real(f[1]), _real(f[3])
            if f[2] and not math.isclose(2 * _real(f[2]) * (1 + nu), young):
                raise AnalysisImportError(f"Inconsistent isotropic shear modulus on MAT1 {f[0]}.")
            if any(f[8:11]):
                m.unused.add(f"MAT1 {f[0]} stress allowables (ST, SC, SS)")
            _unique(m.elastic, f[0], (young, nu, _real(f[4]) if len(f) > 4 else 0.))
        elif name == "PSHELL":
            f += [""] * 8
            if (not f[1] or f[1] != f[3] or f[5] != f[1] or any(f[8:]) or
                    (f[4] and _real(f[4]) != 1) or (f[6] and not math.isclose(_real(f[6]), 5 / 6, rel_tol=1e-5))):
                raise AnalysisImportError("Use one PSHELL material for membrane, bending and shear with default factors.")
            if _real(f[7]):
                m.unused.add(f"PSHELL {f[0]} nonstructural mass per area (NSM={f[7]})")
            _unique(props, f[0], (f[1], _real(f[2])))
        elif name in {"CTRIA3", "CQUAD4"}:
            end = 5 if name == "CTRIA3" else 6
            f += [""] * 8
            if any(f[end+2:]) or f[end]:
                raise AnalysisImportError(f"Unsupported shell orientation or corner thickness on {name}.")
            e = int(f[0])
            _unique(m.elements, e, tuple(map(int, f[2:end])))
            pending[e] = f[1], _real(f[end+1])
        elif name in {"SPC1", "SPC", "PLOAD4", "PLOAD2", "FORCE"}:
            control = "SPC" if name.startswith("SPC") else "LOAD"
            if selected.get(control) != int(f[0]):
                if int(f[0]) in referenced[control]:
                    continue
                raise AnalysisImportError(f"Select one shell {control} set in case control.")
            if name == "SPC1":
                m.held.update((int(n), int(i)) for n in f[2:] if n for i in f[1])
            elif name == "SPC" and not any(f[4:]) and not _real(f[3]):
                m.held.update((int(f[1]), int(i)) for i in f[2])
            elif name == "PLOAD4" and not any(f[6:]) and all(not x or _real(x) == _real(f[2]) for x in f[3:6]):
                _unique(m.pressure, int(f[1]), _real(f[2]))
            elif name == "PLOAD2":
                for e in f[2:]:
                    if e:
                        _unique(m.pressure, int(e), _real(f[1]))
            elif name == "FORCE" and not _real(f[2]) and not any(f[7:]):
                for i, x in enumerate(f[4:7], 1):
                    if x:
                        _unique(m.forces, (int(f[1]), i), _real(x) * _real(f[3]))
            else:
                raise AnalysisImportError(f"Unsupported shell load or restraint: {name}.")
        else:
            raise AnalysisImportError(f"Unsupported shell card or fields: {name}.")
    if m.unused and not m.explicit_static:
        raise AnalysisImportError("Shell mass or stress allowables require an explicit static solution (SOL 1 or 101).")
    if ("SPC" in selected and not m.held) or ("LOAD" in selected and not (m.pressure or m.forces)):
        raise AnalysisImportError("Selected shell SPC or LOAD set is empty.")
    for e, (pid, z) in pending.items():
        mat, t = props[pid]
        # ZOFFS measures from the grid to the midsurface, opposite to *SHELL SECTION.
        m.section[e] = mat, t, -z / t
    return m


def _write_shell_bdf(m):
    lines = ["SOL 101", "CEND"]
    if m.held:
        lines.append("SPC = 1")
    if m.pressure or m.forces:
        lines.append("LOAD = 2")
    lines.extend(["DISPLACEMENT = ALL", "SPCFORCES = ALL", "BEGIN BULK"])
    lines.extend(_wide("GRID", n, "", *xyz) for n, xyz in m.nodes.items())
    materials = {mat: i for i, mat in enumerate(m.elastic, 1)}
    for mat, (young, nu, rho) in m.elastic.items():
        lines.append(_wide("MAT1", materials[mat], young, "", nu, rho))
    props = {}
    for e, ids in m.elements.items():
        if len(ids) == 8:
            raise AnalysisImportError("S8 needs eight nodes; Nastran CQUAD4 would lose midside nodes.")
        mat, t, offset = m.section[e]
        mid = materials[mat]
        if (mid, t) not in props:
            props[mid, t] = len(props) + 1
            lines.append(_wide("PSHELL", props[mid, t], mid, t, mid, "", mid))
        lines.append(_wide("CTRIA3" if len(ids) == 3 else "CQUAD4", e, props[mid, t], *ids, "", -offset*t if offset else ""))
    lines.extend(f"SPC1,1,{axis},{n}" for n, axis in sorted(m.held))
    lines.extend(_wide("PLOAD4", 2, e, p) for e, p in m.pressure.items())
    for n in sorted({n for n, _ in m.forces}):
        lines.append(_wide("FORCE", 2, n, "", 1., *(m.forces.get((n, i), "") for i in range(1, 4))))
    return "\n".join([*lines, "ENDDATA", ""])


_SHELL_AXES = ("UX", "UY", "UZ", "ROTX", "ROTY", "ROTZ")


def _shell_cdb(text):
    from .ansys_import import _Reader, _ints, _widths

    if not re.search(r"^\s*SECTYPE\s*,", text, re.I | re.M):
        raise AnalysisImportError("Missing shell section. Supply SECTYPE and thickness, and isotropic material data.")
    if re.search(r"^\s*ET\s*,\s*\d+\s*,\s*(SURF)?156\b", text, re.I | re.M):
        raise AnalysisImportError("SURF156 edge loads are not shell face pressures.")
    reader = _Reader(text)
    m = _Shells()
    types, props, offsets, pending = {}, {}, {}, {}
    elastic = defaultdict(dict)
    section = None

    def pressure(e, side, p):
        if side not in (1, 2):
            raise AnalysisImportError("Only SHELL181/281 face pressure is supported.")
        _unique(m.pressure, e, p if side == 1 else -p)

    while reader.row < len(reader.lines):
        line = reader.form().partition("!")[0].strip().upper()
        cmd, *a = [x.strip() for x in line.split(",")]
        while a and not a[-1]:
            a.pop()
        if "$" in line:
            raise AnalysisImportError("Separate shell commands onto individual lines.")
        if cmd in {"", "/PREP7", "/COM", "/TITLE", "/NOPR", "/GO", "FINISH", "NUMOFF", "DOF",
                   "*SET", "*DIM", "EXTOPT", "EQSLV", "NLDIAG", "DMPOPT", "OUTRES", "NSUBST",
                   "KUSE", "TIME", "CRPLIM", "NCNV", "NEQIT", "ERESX", "TREF", "TOFFST", "MPTEMP"}:
            continue
        if line.replace(" ", "").rstrip(",") == "*IF,_CDRDOFF,EQ,1,THEN":
            while True:
                token = reader.form().partition("!")[0].strip().upper().split(",")[0]
                if token == "*ENDIF":
                    break
                if token not in {"_CDRDOFF=", "*ELSE", "NUMOFF"}:
                    raise AnalysisImportError(f"Conditional shell command {token} is not supported.")
            continue
        if cmd == "ANTYPE" and a in (["0"], ["STATIC"]):
            m.explicit_static = True
            continue
        if line.replace(" ", "").rstrip(",") in {"BFUNIF,TEMP,_TINY",
                                                  "N,UNBL,LOC,-1", "SFE,END,LOC,-1"}:
            continue
        if cmd == "*PREAD" and a == ["_VZ", "1"]:
            list(map(float, reader.form().split()))
            if reader.form().strip().upper() != "END PREAD":
                raise AnalysisImportError("Unsupported shell parameter block.")
        elif cmd in {"IRLF", "ACEL", "OMEGA", "DOMEGA", "CGLOC", "CGOMEGA", "DCGOMG",
                     "ALPHAD", "BETAD", "DMPRAT", "DMPSTR"} and not any(map(float, a)):
            continue
        elif cmd == "ET" and len(a) == 2 and a[1] in {"181", "281", "SHELL181", "SHELL281"}:
            _unique(types, int(a[0]), 8 if a[1].endswith("281") else 4)
        elif cmd in {"KEYOP", "KEYOPT", "KEYO"} and a[1:] in (["3", "2"], ["1", "0"]):
            continue
        elif cmd == "NBLOCK" and not reader.file.nodes:
            reader.read_nodes(a)
            if reader.file.unread or len(reader.file.nodes) != int(a[-1]):
                raise AnalysisImportError("Check shell NBLOCK count and nodal coordinate systems.")
            m.nodes = reader.file.nodes
        elif cmd == "EBLOCK" and a[1] == "SOLID":
            width = _widths(reader.form())
            for row in reader.block():
                f = _ints(row, width)
                e, ids = f[10], tuple(f[11:])
                if any(f[5:8]) or f[9]:
                    raise AnalysisImportError(f"Unsupported shell EBLOCK flags (fields 6-8 or 10) on element {e}.")
                if f[4] or types[f[1]] != len(ids) or f[8] != len(ids):
                    raise AnalysisImportError(f"Check SHELL181/281 axes and nodes on element {e}.")
                if len(ids) == 4 and ids[2] == ids[3]:
                    ids = ids[:3]
                _unique(m.elements, e, ids)
                pending[e] = f[0], f[3]
        elif cmd in {"MPDATA", "MP"}:
            if cmd == "MPDATA":
                if a[2] in {"UMID", "UVID"}:
                    continue
                if a[:2] != ["UNBL", "1"] or a[4] != "1":
                    raise AnalysisImportError(f"Unsupported MPDATA for {a[2]}.")
                a = a[2:4] + a[5:]
            label, mat, value = a
            if label in {"EX", "PRXY", "NUXY", "DENS"}:
                _unique(elastic[int(mat)], "PRXY" if label == "NUXY" else label, float(value))
            elif label not in {"KXX", "ALPX", "RSVX", "C", "MURX"}:
                raise AnalysisImportError(f"Unsupported shell material property {label}.")
            else:
                m.unused.add(f"{label} of material {mat}")
        elif cmd == "SECTYPE" and a[1:] == ["SHELL"]:
            section = int(a[0])
        elif cmd in {"SECBLOCK", "SECDATA"}:
            if cmd == "SECBLOCK" and a == ["1"]:
                a = [x.strip() for x in reader.form().split(",")]
            elif cmd != "SECDATA":
                raise AnalysisImportError("Only single-layer shells are supported.")
            t, mid, angle, points = (a + [""] * 3)[:4]
            if len(a) > 4 or float(angle or 0) or int(points or 3) != 3:
                raise AnalysisImportError("Use isotropic shell sections with default integration.")
            _unique(props, section, (float(t), int(mid or 0)))
        elif cmd in {"SECOFFSET", "SECOFF"} and len(a) == 1:
            _unique(offsets, section, {"TOP": .5, "BOT": -.5, "MID": 0.}[a[0]])
        elif cmd == "SECCONTROL" and [float(x or 0) for x in a] == [0]*4 + [1]*4 + [0]*4:
            continue
        elif cmd == "D" and not any(map(float, a[2:])) and len(a) <= 4:
            axes = range(1, 7) if a[1] == "ALL" else [_SHELL_AXES.index(a[1]) + 1]
            m.held.update((int(a[0]), i) for i in axes)
        elif cmd == "F" and len(a) == 3:
            _unique(m.forces, (int(a[0]), ("FX", "FY", "FZ").index(a[1]) + 1), float(a[2]))
        elif cmd == "SFE" and len(a) == 5 and a[2:4] == ["PRES", "1"]:
            pressure(int(a[0]), int(a[1]), float(a[4]))
        elif cmd == "SFEBLOCK" and a[:2] == ["4", "PRES"]:
            if reader.form().upper() != "(I9,I4,I4,6(PG20.9))":
                raise AnalysisImportError("Unsupported SFEBLOCK format.")
            for row in reader.block():
                e, side, mode, *values = row.split()
                if mode == "2" and not any(map(float, values)):
                    continue
                if mode != "1" or len(values) != 4 or len(set(map(float, values))) != 1:
                    raise AnalysisImportError(f"Only uniform real shell pressure is supported on {e}.")
                pressure(int(e), int(side), float(values[0]))
        else:
            raise AnalysisImportError(f"Unsupported shell command or fields: {cmd}.")
    for mat, values in elastic.items():
        m.elastic[mat] = values["EX"], values["PRXY"], values.get("DENS", 0.)
    for e, (mat, sid) in pending.items():
        if sid not in props:
            raise AnalysisImportError(f"Missing shell thickness for section {sid}.")
        t, mid = props[sid]
        m.section[e] = mid or mat, t, offsets.get(sid, 0.)
    return m


def _write_shell_cdb(m):
    lines = ["/PREP7", "ET,1,181", "ET,2,281", f"NBLOCK,6,SOLID,{max(m.nodes)},{len(m.nodes)}", "(3i9,6e21.13e3)"]
    lines.extend(f"{n:9}{0:9}{0:9}" + "".join(f"{x:21.13E}" for x in xyz) for n, xyz in m.nodes.items())
    lines.append("N,UNBL,LOC,-1,")
    materials = {mat: i for i, mat in enumerate(m.elastic, 1)}
    for mat, (young, nu, rho) in m.elastic.items():
        mid = materials[mat]
        lines.extend([f"MP,EX,{mid},{young}", f"MP,PRXY,{mid},{nu}"])
        if rho:
            lines.append(f"MP,DENS,{mid},{rho}")
    sections = {}
    for prop in m.section.values():
        if prop not in sections:
            mat, t, offset = prop
            if offset not in (-.5, 0, .5):
                raise AnalysisImportError("Ansys shell offsets must be TOP, MID or BOT.")
            sections[prop] = len(sections) + 1
            face = {-.5: "BOT", 0: "MID", .5: "TOP"}[offset]
            lines.extend([f"SECTYPE,{len(sections)},SHELL", f"SECDATA,{t},{materials[mat]}", f"SECOFFSET,{face}"])
    lines.extend([f"EBLOCK,19,SOLID,{max(m.elements)},{len(m.elements)}", "(19i10)"])
    for e, ids in m.elements.items():
        if len(ids) == 3:
            ids = (*ids, ids[-1])
        prop = m.section[e]
        fields = (materials[prop[0]], len(ids)//4, 0, sections[prop], 0, 0, 0, 0, len(ids), 0, e, *ids)
        lines.append("".join(f"{x:10}" for x in fields))
    lines.append("        -1")
    lines.extend(f"D,{n},{_SHELL_AXES[i-1]},0" for n, i in sorted(m.held))
    lines.extend(f"F,{n},F{'XYZ'[i-1]},{v}" for (n, i), v in m.forces.items())
    lines.extend(f"SFE,{e},1,PRES,1,{v}" for e, v in m.pressure.items())
    return "\n".join([*lines, "FINISH", ""])


def _check_shell_copy(m, copy, *, exact=False, generated_s6=False):
    copy.check(generated_s6=generated_s6)
    if (m.nodes.keys() != copy.nodes.keys() or m.elements != copy.elements or m.held != copy.held
            or m.pressure.keys() != copy.pressure.keys() or m.forces.keys() != copy.forces.keys() or any(
                not np.allclose(a, b, rtol=0 if exact else 1e-8, atol=0)
                for a, b in zip(m.values(), copy.values(), strict=True))):
        raise AnalysisImportError("Shell connectivity, properties, supports or loads changed on readback.")


def _triangle_edges(ids):
    a, b, c = ids
    return (a, b), (b, c), (c, a)


def _s6_plan(m: _Shells):
    """Screen for bending risk and build the shared-edge map, without changing the linear deck."""
    if not m.explicit_static:
        raise ValueError("Specify one default *STATIC step (*STEP through *END STEP), SOL 1/101 or ANTYPE,STATIC.")
    if any(len(ids) != 3 for ids in m.elements.values()):
        raise ValueError("Use S3 triangles only.")
    if len(m.elements) > 512 or max(m.elements) > 4096 or max(m.nodes) > 4096:
        raise ValueError("Comparison limited to 512 triangles and source IDs through 4096.")
    if len(set(m.section.values())) != 1 or any(offset for _, _, offset in m.section.values()):
        raise ValueError("Use one uniform section with zero offset.")
    if (m.forces or m.pressure.keys() != m.elements.keys() or len(set(m.pressure.values())) != 1
            or not all(m.pressure.values())):
        raise ValueError("Use uniform nonzero transverse pressure on every triangle and no nodal loads.")

    nodes = list(m.nodes)
    xyz = np.array(list(m.nodes.values()))
    if len(set(m.nodes.values())) != len(nodes) or np.max(np.abs(xyz)) > 1e40:
        raise ValueError("Check coincident nodes or extreme coordinate scales.")
    index = {n: i for i, n in enumerate(nodes)}
    a, b, c = (xyz[[index[ids[i]] for ids in m.elements.values()]] for i in range(3))
    cross = np.cross(b - a, c - a)
    span = float(np.linalg.norm(np.ptp(xyz, axis=0)))
    tol = 1e-10 * span
    if span < 1e-40 or np.min(np.linalg.norm(cross, axis=1)) <= tol * span:
        raise ValueError("Check degenerate triangles or extreme mesh scales.")
    normal = cross[0] / np.linalg.norm(cross[0])
    twice_area = cross @ normal
    if np.min(twice_area) <= tol * span or np.max(np.abs((xyz - a[0]) @ normal)) > tol:
        raise ValueError("Use one planar plate with consistent triangle normals.")

    # Positive oriented faces with paired interior edges and one simple convex
    # boundary cover the plate once. Reject skipped vertices along a boundary.
    directed = [edge for ids in m.elements.values() for edge in _triangle_edges(ids)]
    edges = set(directed)
    rim = {(i, j) for i, j in edges if (j, i) not in edges}
    successor = dict(rim)
    topology = "Use one conforming convex plate without holes, overlaps or hanging nodes."
    if (len(edges) != len(directed) or not rim or len(successor) != len(rim)
            or set(successor) != set(successor.values())):
        raise ValueError(topology)
    start = i = next(iter(successor))
    sides = []
    while i in successor:
        j = successor.pop(i)
        edge = xyz[index[j]] - xyz[index[i]]
        along = edge / np.linalg.norm(edge)
        relative = xyz - xyz[index[i]]
        distance = relative @ np.cross(normal, along)
        projected = relative @ along
        on_line = np.abs(distance) <= tol
        if np.min(distance) < -tol or np.count_nonzero(
                on_line & (projected >= -tol) & (projected <= np.linalg.norm(edge) + tol)) != 2:
            raise ValueError(topology)
        sides.append(({nodes[k] for k in np.flatnonzero(on_line)}, float(distance.max())))
        i = j
    if successor or i != start:
        raise ValueError(topology)

    fixed = {n for n, _ in m.held}
    widths = [width for side, width in sides if side == fixed]
    perimeter = fixed == {n for n, _ in rim}
    if len(m.held) != 6 * len(fixed) or fixed == set(nodes) or not (widths or perimeter):
        raise ValueError("Fully clamp one complete straight side or the perimeter only (DOFs 1-6); leave free nodes.")
    thickness = next(iter(m.section.values()))[1]
    ratio = min(width for _, width in sides) / thickness
    if not math.isfinite(ratio) or ratio < 20:
        raise ValueError("Minimum plate width / thickness must be at least 20.")

    mid = {edge: n for n, edge in enumerate(sorted({tuple(sorted(e)) for e in edges}), max(nodes) + 1)}
    coordinates = set(m.nodes.values())
    midpoints = {}
    for (i, j), n in mid.items():
        left, right = m.nodes[i], m.nodes[j]
        point = tuple((x + y) / 2 for x, y in zip(left, right, strict=True))
        # Compare half-edge vectors, not absolute coordinates at a distant origin.
        error = math.dist([p - x for p, x in zip(point, left)], [y - p for y, p in zip(right, point)])
        if point in coordinates or error > 1e-10 * math.dist(left, right):
            raise ValueError("Cannot represent distinct edge midpoints accurately. Recenter the mesh near the origin.")
        coordinates.add(point)
        midpoints[n] = point
    held = fixed | {mid[tuple(sorted((i, j)))] for i, j in rim if i in fixed and j in fixed}
    # Uniform pressure integrates to 1/3 per S3 corner or S6 midside, zero per S6 corner.
    shares = twice_area * (next(iter(m.pressure.values())) / 2)
    applied = float(shares.sum())
    if not math.isfinite(applied) or not applied:
        raise ValueError("Rescale the plate or pressure for a finite nonzero resultant.")
    held_s3 = held_s6 = 0.
    for ids, force in zip(m.elements.values(), shares, strict=True):
        held_s3 += float(force) / 3 * sum(n in fixed for n in ids)
        held_s6 += float(force) / 3 * sum(mid[tuple(sorted(e))] in held for e in _triangle_edges(ids))
    args = dict(node_ids=nodes, normal=tuple(map(float, normal)), clamped=sorted(held),
                applied=applied, held_s3=held_s3, held_s6=held_s6)
    reason = (f"Planar S3 under transverse pressure; minimum width/thickness {ratio:.4g} >= 20. "
              "Linear triangles may be too stiff in bending; this heuristic is not proof of error or convergence.")
    where = "perimeter" if perimeter else f"side through nodes {sorted(fixed)}"
    question = (f"Treat the {where} as fully clamped (DOFs 1-6 on {len(held)-len(fixed)} new boundary midpoints), "
                f"keep S3, add S6 and run both in CalculiX ({len(m.elements)} triangles each, "
                f"{len(nodes)} vs {len(nodes)+len(mid)} nodes; S6 may need more time and memory)?")
    return reason, question, mid, midpoints, args


def _compare_s6(linear: str) -> tuple[str, dict]:
    from .shell_compare import compare

    m = _shell_inp(linear)
    _, _, mid, midpoints, args = _s6_plan(m)
    m.nodes.update(midpoints)
    for e, ids in m.elements.items():
        m.elements[e] = (*ids, *(mid[tuple(sorted(edge))] for edge in _triangle_edges(ids)))
    m.held.update((n, axis) for n in args["clamped"] for axis in range(1, 7))
    quadratic = _write_shell_inp(m, "calculix")
    _check_shell_copy(m, _shell_inp(quadratic, generated_s6=True), exact=True, generated_s6=True)
    return quadratic, compare(linear, quadratic, **args)


def _convert_shells(source, target, case, accept, mesh_only):
    kind = SUFFIXES.get(source.suffix.lower())
    if not kind or not source.is_absolute() or not source.is_file() or source.stat().st_size > _MAX_BYTES:
        return None
    raw = source.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    if _ANSYS.search(text):
        kind = "ansys"
    markers = {"abaqus": r'\*SHELL\s+SECTION\b|\*ELEMENT\s*,(?:\r?\n?[^,\r\n]*,)*\s*TYPE\s*=\s*"?S[3468]',
               "ansys": r"ET\s*,\s*\d+\s*,\s*(SHELL)?(181|281)\b",
               "nastran": r"(CTRIA3|CQUAD4|PSHELL)\b"}
    if not re.search(r"^\s*(?:" + markers[kind] + ")", text, re.I | re.M):
        return None
    if mesh_only:
        raise AnalysisImportError("mesh_only is not supported for shells. Supply a complete shell model.")
    if kind != "nastran" and case not in (None, 1):
        raise AnalysisImportError("Only one static shell case is supported.")
    readers = {"abaqus": _shell_inp, "calculix": _shell_inp, "ansys": _shell_cdb, "nastran": _shell_bdf}
    try:
        m = _shell_bdf(text, case) if kind == "nastran" else readers[kind](text)
        m.check()
        record = dict(source=source.name, source_format=kind, target=target, not_read=sorted(m.unused),
                      opened_in_target=False)
        if case is not None:
            record["file_case"] = case
        if m.unused and accept != record["not_read"]:
            return "", "", record
        if target == "nastran":
            ext, output = "bdf", _write_shell_bdf(m)
        elif target == "ansys":
            ext, output = "cdb", _write_shell_cdb(m)
        else:
            ext, output = "inp", _write_shell_inp(m, target)
        _check_shell_copy(m, readers[target](output), exact=target == "calculix")
    except AnalysisImportError:
        raise
    except (ValueError, KeyError, IndexError, HandoffError, ZeroDivisionError, OverflowError) as exc:
        raise AnalysisImportError(f"Check shell fields and referenced IDs: {exc}.") from exc
    notes = ["Ordered shell nodes define the positive pressure normal. Units are unchanged. "
             "Solver shell formulations and integration differ; compare bending and reactions before use.",
             "Set names, output requests, solver and diagnostic settings are not transferred."]
    if any(len(ids) == 3 for ids in m.elements.values()):
        notes.append("Thin triangular shells can give very different bending displacements across solvers.")
        if target == "calculix":
            try:
                reason, question, *_ = _s6_plan(m)
            except ValueError as exc:
                notes.append(f"No S6 comparison: {exc}")
            else:
                plan = ["S3-S6-v1", str(source), case, target, reason, question, hashlib.sha256(raw).hexdigest()]
                digest = hashlib.sha256(json.dumps(plan).encode()).hexdigest()
                record["s6_proposal"] = dict(reason=reason, question=question, digest=digest)
    if not m.held:
        notes.append("The source holds nothing. Add supports before you solve.")
    if not m.forces and not m.pressure:
        notes.append("The source has no load.")
    checks = [{"check": name, "value": len(items)} for name, items in [
        ("Nodes", m.nodes), ("Shells with ordered nodes, material, thickness and offset", m.elements),
        ("Restrained degrees of freedom", m.held), ("Shell pressures", m.pressure), ("Force components", m.forces)]]
    record.update(warnings=[], surface_checks=[], notes=notes, checks=checks)
    return f"{source.stem}.{ext}", output, record


def convert(source: Path, target: str, case: int | None = None,
            accept: list[str] | None = None, *, mesh_only: bool = False) -> tuple[str, str, dict[str, Any]]:
    """``(file name, text, record)`` of the file for ``target``. Writes nothing."""
    if target not in TARGETS:
        raise AnalysisImportError(f"Use one of {', '.join(TARGETS)}.")
    if shells := _convert_shells(source, target, case, accept, mesh_only):
        return shells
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
    if "comparison" in record:
        result = record["comparison"]
        lines += ["", "## Approved CalculiX comparison", "", record["s6_file"] + " adds shared edge midpoints.",
                  record["s6_proposal"]["reason"], "Approved: " + record["s6_proposal"]["question"],
                  "", f"Normal displacement at original node {result['probe_node']} "
                  "(largest absolute S6 response among original corners). Values use source units.", "",
                  "| Mesh | Displacement | Support reaction | Applied force |",
                  "|---|---:|---:|---:|"]
        for key in ("s3", "s6"):
            row = result[key]
            lines.append(f"| {key.upper()} | {row['probe_displacement']:.7g} | "
                         f"{row['reaction']:.7g} | {result['applied']:.7g} |")
        lines += ["", f"S6 minus S3: {result['displacement_delta']:.7g}. "
                  "This compares element orders. Check mesh convergence before relying on either result."]
    lines += ["", "## Good to know", "", *(f"- {note}" for note in record["notes"])]
    if record["target"] != "calculix":
        lines += ["", f"This file has not been opened in {TARGETS[record['target']]}. Compare supports, loads and one result before you rely on it."]
    return "\n".join(lines) + "\n"


def _deliver(source: Path, target: str, name: str, data: bytes, write_page: Callable[[str, dict[str, Any]], str],
             record: dict[str, Any], *, s6: str | None = None) -> dict[str, Any]:
    stem, number = plain_name(source).stem, 1
    folder = source.with_name(f"{stem}-for-{target}")
    while folder.exists():
        number += 1
        folder = source.with_name(f"{stem}-for-{target}-{number}")
    page_text = write_page(name, record)
    files = {name: data}
    if s6 is not None:
        files[record["s6_file"]] = s6.encode("ascii")
    folder.mkdir()
    try:
        for filename, payload in files.items():
            (folder / filename).write_bytes(payload)
        (folder / "README.md").write_text(page_text, encoding="utf-8")
    except OSError:
        (folder / "README.md").unlink(missing_ok=True)
        for filename in files:
            (folder / filename).unlink(missing_ok=True)
        folder.rmdir()
        raise
    return {"status": "completed", "path": str(folder), "files": [*files, "README.md"], **record}


def convert_file(inp: dict[str, Any]) -> dict[str, Any]:
    """Write the converted file and its page into a new folder beside the source."""
    source, target = Path(str(inp.get("source_path") or "")), str(inp.get("target") or "")
    try:
        mesh_only = inp.get("mesh_only", False)
        if "confirm_s6" in inp and (target != "calculix" or mesh_only or not isinstance(inp["confirm_s6"], str)):
            raise AnalysisImportError("confirm_s6 requires a CalculiX shell proposal digest, not mesh_only.")
        if not isinstance(mesh_only, bool) or mesh_only and target not in TARGETS:
            raise AnalysisImportError("mesh_only must be a boolean for an analysis target.")
        if target == "freecad":
            data, record = to_freecad(source)
            ext = "FCStd" if record["target"] == "freecad" else "step"
            return _deliver(source, target, f"{source.stem}.{ext}", data, page, record)
        if target == "flat":
            data, record = sheet_metal.to_flat(source, inp.get("k_factor"))
            return _deliver(source, target, f"{plain_name(source).stem}-flat.dxf", data, sheet_metal.page, record)
        if target == "step":
            data, record = to_step(source)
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
        s6 = None
        if "confirm_s6" in inp:
            if inp["confirm_s6"] != record.get("s6_proposal", {}).get("digest"):
                raise AnalysisImportError("Invalid or stale confirm_s6. Retry without it and ask for fresh approval.")
            try:
                s6, result = _compare_s6(text)
            except (ValueError, KeyError, IndexError, OverflowError) as exc:
                raise AnalysisImportError(f"S6 comparison failed. Nothing written: {exc}") from exc
            record.update(s6_file=f"{source.stem}-S6.inp", comparison=result, opened_in_target=True)
            del record["s6_proposal"]["digest"]
        return _deliver(source, target, name, text.encode("ascii", errors="replace"), _page, record, s6=s6)
    except CadConvertError as exc:
        return {"status": "error", "code": exc.code, "message": str(exc), **exc.details}
    except AnalysisImportError as exc:
        if exc.cases:
            return {"status": "needs_user_input", "code": "choose_case", "message": str(exc), "cases": exc.cases}
        return {"status": "error", "code": "not_converted", "message": str(exc).replace("from_file must be", "source_path must be")}
    except OSError as exc:
        return {"status": "error", "code": "not_written", "message": str(exc)}
