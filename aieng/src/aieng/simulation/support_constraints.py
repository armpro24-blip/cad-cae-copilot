"""Sliding, symmetry and hinge supports as CalculiX constraints.

A support that lets the part move ALONG a surface fixes one direction per node:
the plane's normal, or a cylinder's radius. When that direction is a coordinate
axis it is an ordinary ``*BOUNDARY`` degree of freedom. Otherwise it is a linear
relation between the node's three displacements, written here as ``*EQUATION``.

``*TRANSFORM`` would state the same thing in fewer lines, but it also rotates
every ``*CLOAD`` on those nodes, which silently turns a load that shares an edge
with the support.

Each such support carries ``surface``: ``{"normal": [...]}`` for a plane, or
``{"axis": [...], "axis_point": [...]}`` for a cylinder, taken from the CAD face.
The radius must be exact: a direction read off the mesh facets instead would
stop a hinge from turning.
"""
from __future__ import annotations

from typing import Any

import numpy as np

SURFACE_SUPPORTS = ("sliding", "symmetry", "hinge")
#: Relative size below which a direction or motion counts as zero.
_TOLERANCE = 1e-6


def _unit(vector: Any) -> np.ndarray:
    array = np.array(vector, dtype=float)
    length = np.linalg.norm(array)
    if array.shape != (3,) or not np.isfinite(length) or length == 0:
        raise ValueError(f"{vector!r} is not a direction")
    return array / length


def fixed_axis(surface: dict[str, Any]) -> int:
    """The DOF (1-3) a plane fixes when its normal is a coordinate axis, else 0."""
    if "normal" not in surface:
        return 0
    normal = np.abs(_unit(surface["normal"]))
    return int(normal.argmax()) + 1 if normal.max() > 1 - 1e-9 else 0


def _directions(bc: dict[str, Any], position: np.ndarray) -> list[np.ndarray]:
    """The directions this support stops at one node."""
    surface = bc["surface"]
    if "normal" in surface:
        return [_unit(surface["normal"])]
    axis = _unit(surface["axis"])
    arm = position - np.array(surface["axis_point"], dtype=float)
    radial = _unit(arm - (arm @ axis) * axis)
    return [radial, axis] if bc["type"] == "hinge" else [radial]


def _reduce(rows: np.ndarray) -> list[np.ndarray]:
    """Independent relations, each led by a DOF that appears in no other one.

    CalculiX accepts a DOF as the dependent term of one equation only, and not
    if it is also prescribed. Nodes on an edge shared by two supports would
    otherwise break that rule.
    """
    rows, done = rows.copy(), []
    while len(rows):
        row, column = np.unravel_index(np.abs(rows).argmax(), rows.shape)
        if abs(rows[row, column]) < _TOLERANCE:
            break
        lead = rows[row] / rows[row, column]
        rows = np.delete(rows, row, axis=0)
        rows = rows - np.outer(rows[:, column], lead)
        done = [other - other[column] * lead for other in done] + [lead]
    return done


def _motions(space: np.ndarray, verb: str) -> str:
    """Name the directions spanned by the orthonormal rows of ``space``."""
    def show(vector: np.ndarray) -> str:
        vector = vector * (1 if vector[np.abs(vector).argmax()] > 0 else -1)
        return "[" + ", ".join(f"{c + 0.0:.2g}" for c in np.round(vector, 3)) + "]"

    if len(space) == 1:
        return f"{verb} {show(space[0])}"
    if len(space) == 2:
        return f"{verb} any direction perpendicular to {show(np.cross(*space))}"
    return f"{verb} any direction"


def _null_space(rows: np.ndarray) -> np.ndarray:
    _, sizes, vectors = np.linalg.svd(rows.T @ rows)
    return vectors[sizes <= _TOLERANCE**2 * max(sizes[0], 1e-300)]


def free_motion(points: np.ndarray, directions: np.ndarray) -> str | None:
    """Name the rigid motion these restraints still allow, or None."""
    if not len(points):
        return "it is not held at all"
    arm = points - points.mean(axis=0)
    arm = arm / (np.sqrt((arm**2).sum(axis=1).mean()) or 1.0)
    free = _null_space(np.hstack([directions, np.cross(arm, directions)]))
    if not len(free):
        return None
    slides = _null_space(directions)
    named = [_motions(slides, "slide along")] if len(slides) else []
    if len(free) > len(slides):
        _, _, turns = np.linalg.svd(free[:, 3:])
        named.append(_motions(turns[: len(free) - len(slides)], "turn about"))
    return "it can still " + " and ".join(named)


def _bodies(nodes: dict[int, Any], elements: list[tuple[int, str, list[int]]]) -> dict[int, int]:
    """``{node: body}``: elements that share no node with each other are separate bodies."""
    from scipy.sparse import coo_array
    from scipy.sparse.csgraph import connected_components

    # Corner nodes are enough: tetrahedra that touch share at least one of them.
    corners = np.array([members[:4] for _, _, members in elements])
    ids, index = np.unique(corners, return_inverse=True)
    index = index.reshape(corners.shape)
    links = coo_array((np.ones(3 * len(index)), (np.repeat(index[:, 0], 3), index[:, 1:].ravel())),
                      shape=(len(ids), len(ids)))
    _, body = connected_components(links, directed=False)
    of_corner = dict(zip(ids.tolist(), body.tolist()))
    return {node: of_corner[members[0]] for _, _, members in elements for node in members if node in nodes}


def _check_held(
    nodes: dict[int, Any],
    body_of: dict[int, int],
    held_nodes: list[int],
    directions: list[np.ndarray],
    part_boxes: dict[str, Any],
) -> None:
    """Raise ``ValueError`` when any separate body of the mesh is free to move."""
    count = max(body_of.values(), default=0) + 1
    restraints: list[list[int]] = [[] for _ in range(count)]
    for row, node in enumerate(held_nodes):
        if (body := body_of.get(node, None if body_of else 0)) is not None:
            restraints[body].append(row)
    points = np.array([nodes[node] for node in held_nodes], dtype=float).reshape(-1, 3)
    stops = np.array(directions, dtype=float).reshape(-1, 3)
    free = {body: motion for body, rows in enumerate(restraints) if (motion := free_motion(points[rows], stops[rows]))}
    if not free:
        return
    if count == 1:
        raise ValueError(
            f"The supports do not hold the part: {free[0]}. Add a support that stops this "
            "(for example a sliding or fixed face)."
        )
    described = []
    for body in list(free)[:5]:
        box = np.array([nodes[node] for node, owner in body_of.items() if owner == body])
        low, high = box.min(axis=0), box.max(axis=0)
        slack = 1e-3 * np.linalg.norm(high - low)
        names = [name for name, b in part_boxes.items()
                 if (np.array(b[:3]) >= low - slack).all() and (np.array(b[3:]) <= high + slack).all()]
        where = ", ".join(names) or "the body from {} to {} mm".format(
            *("[" + ", ".join(f"{c:.4g}" for c in corner) + "]" for corner in (low, high)))
        described.append(f"{where}: {free[body]}")
    more = f"; and {len(free) - 5} more" if len(free) > 5 else ""
    raise ValueError(
        f"The mesh has {count} separate bodies that do not touch, and the supports do not hold "
        f"{len(free)} of them ({'; '.join(described)}{more}). Loads pass only between parts that touch. "
        "Close the gap in the geometry, or add a support to each separate body."
    )


def constraint_lines(
    boundary_conditions: list[dict[str, Any]],
    nodes: dict[int, Any],
    nsets: dict[str, list[int]],
    *,
    require_held: bool,
    elements: list[tuple[int, str, list[int]]] | None = None,
    part_boxes: dict[str, Any] | None = None,
) -> list[str]:
    """``*BOUNDARY`` / ``*EQUATION`` lines for supports that are not plain DOFs.

    Raises ``ValueError`` when the supports conflict with a prescribed movement
    or, with ``require_held``, when they leave the part free to move: CalculiX
    does not reliably stop on that and can return a huge displacement instead.
    ``elements`` lets that check find bodies that are not connected to the rest;
    ``part_boxes`` (``{name: [x0, y0, z0, x1, y1, z1]}``) names them.
    """
    body_of = _bodies(nodes, elements) if require_held and elements else {}
    # Whole-DOF supports on a single body are left to the caller and the solver.
    if not any("surface" in bc for bc in boundary_conditions) and not any(body_of.values()):
        return []
    prescribed: dict[int, dict[int, float]] = {}
    rows: dict[int, list[np.ndarray]] = {}
    held_nodes: list[int] = []
    held: list[np.ndarray] = []
    for bc in boundary_conditions:
        members = nsets.get(str(bc.get("target"))) or []
        plain = [d for d in range(int(bc.get("dof_start", 1)), int(bc.get("dof_end", 3)) + 1) if 1 <= d <= 3]
        value = float(bc.get("value") or 0.0)
        for node in members:
            position = np.array(nodes[node], dtype=float)
            if plain:
                for dof in plain:
                    prescribed.setdefault(node, {})[dof] = value
                directions = [np.eye(3)[dof - 1] for dof in plain]
            elif "surface" in bc:
                directions = _directions(bc, position)
                rows.setdefault(node, []).extend(directions)
            else:
                continue
            held.extend(directions)
            held_nodes.extend([node] * len(directions))
    if require_held:
        _check_held(nodes, body_of, held_nodes, held, part_boxes or {})

    boundary: list[str] = []
    equations: list[str] = []
    for node in sorted(rows):
        known = prescribed.get(node, {})
        if any(known.values()):
            raise ValueError(
                f"node {node} has both a prescribed movement and a sliding, symmetry or hinge "
                "support; apply them to faces that do not touch."
            )
        matrix = np.array(rows[node])
        matrix[:, [dof - 1 for dof in known]] = 0.0
        for row in _reduce(matrix):
            order = sorted((i for i in range(3) if abs(row[i]) > 1e-9), key=lambda i: row[i] != 1.0)
            if len(order) == 1:
                boundary.append(f"{node}, {order[0] + 1}, {order[0] + 1}, 0")
            else:
                equations += ["*EQUATION", str(len(order)),
                              ", ".join(f"{node}, {i + 1}, {row[i]:.12g}" for i in order)]
    return (["*BOUNDARY", *boundary] if boundary else []) + equations
