"""Bonds and couplings between nodes, as linear equations. Every solver here reads those the same way.

A row is ``{(node, axis): factor}`` and says that the sum of factor times displacement is zero.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

import numpy as np

Row = dict[tuple[Any, int], float]


def centroid_links(ref: Any, nodes: list) -> list[Row]:
    """Equal weights at the centroid: the rotation term cancels in the mean translation."""
    return [{(ref, i): 1.0, **{(n, i): -1 / len(nodes) for n in nodes}} for i in range(3)]


def side_shape(corners: int, straight: bool, r: np.ndarray, s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Shape functions of an element side and their two derivatives, each ``(nodes, points)``.

    A triangle uses the area coordinates of its second and third corner, a square runs from -1 to 1.
    """
    if corners == 3:
        a, b, one, zero = r, s, np.ones_like(r), np.zeros_like(r)
        c = 1 - a - b
        if straight:
            shape, dr, ds = [c, a, b], [-one, one, zero], [-one, zero, one]
        else:
            shape = [c * (2 * c - 1), a * (2 * a - 1), b * (2 * b - 1), 4 * a * c, 4 * a * b, 4 * b * c]
            dr = [1 - 4 * c, 4 * a - 1, zero, 4 * (c - a), 4 * b, -4 * b]
            ds = [1 - 4 * c, zero, 4 * b - 1, -4 * a, 4 * a, 4 * (c - b)]
    else:
        at = ((-1, -1), (1, -1), (1, 1), (-1, 1))
        if straight:
            shape = [(1 + i * r) * (1 + j * s) / 4 for i, j in at]
            dr = [i * (1 + j * s) / 4 for i, j in at]
            ds = [j * (1 + i * r) / 4 for i, j in at]
        else:
            shape = [(1 + i * r) * (1 + j * s) * (i * r + j * s - 1) / 4 for i, j in at]
            dr = [i * (1 + j * s) * (2 * i * r + j * s) / 4 for i, j in at]
            ds = [j * (1 + i * r) * (i * r + 2 * j * s) / 4 for i, j in at]
            shape += [(1 - r**2) * (1 - s) / 2, (1 + r) * (1 - s**2) / 2, (1 - r**2) * (1 + s) / 2, (1 - r) * (1 - s**2) / 2]
            dr += [-r * (1 - s), (1 - s**2) / 2, -r * (1 + s), -(1 - s**2) / 2]
            ds += [-(1 - r**2) / 2, -s * (1 + r), (1 - r**2) / 2, -s * (1 - r)]
    return np.array(shape), np.array(dr), np.array(ds)


def _nearest(xyz: np.ndarray, points: np.ndarray, corners: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For pairs of a side ``(pairs, nodes, 3)`` and a point: the shape functions at the closest spot, the distance,
    and the part of it along the surface, which is not zero for a point beside the side."""
    straight = xyz.shape[1] == corners
    r = s = np.full(len(points), 1 / 3 if corners == 3 else 0.0)
    for _ in range(12):
        shape, dr, ds = side_shape(corners, straight, r, s)
        miss = points - np.einsum("np,pnk->pk", shape, xyz)
        u, v = np.einsum("np,pnk->pk", dr, xyz), np.einsum("np,pnk->pk", ds, xyz)
        uu, uv, vv = (u * u).sum(1), (u * v).sum(1), (v * v).sum(1)
        um, vm = (u * miss).sum(1), (v * miss).sum(1)
        det = np.maximum(uu * vv - uv * uv, 1e-300)
        r, s = r + (vv * um - uv * vm) / det, s + (uu * vm - uv * um) / det
        if corners == 3:
            r, s = np.clip(r, 0, 1), np.clip(s, 0, 1)
            over = np.maximum(r + s, 1.0)
            r, s = r / over, s / over
        else:
            r, s = np.clip(r, -1, 1), np.clip(s, -1, 1)
    shape, dr, ds = side_shape(corners, straight, r, s)
    miss = points - np.einsum("np,pnk->pk", shape, xyz)
    normal = np.cross(np.einsum("np,pnk->pk", dr, xyz), np.einsum("np,pnk->pk", ds, xyz))
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-300)[:, None]
    beside = np.linalg.norm(miss - (miss * normal).sum(1)[:, None] * normal, axis=1)
    return shape.T, np.linalg.norm(miss, axis=1), beside


def bond(nodes: dict[Any, tuple], slaves: set, rings: list[tuple[list, int]], reach: float | None,
         share: float, over: float = np.inf) -> tuple[list[Row], int, float]:
    """Rows that make each slave node follow the master side it lies on.

    ``rings`` are ``(corner nodes then mid-side nodes, number of corners)``. A node farther away than ``reach``, or
    than ``share`` of the side's diagonal, stays free. So does one that lies beside all
    sides by more than ``over`` of the diagonal. Also returns how many did, and the largest gap that was bonded.
    """
    masters = {n for ring, _ in rings for n in ring}
    names = [n for n in slaves if n not in masters]  # a shared node is connected already
    points = np.array([nodes[n] for n in names], float).reshape(-1, 3)
    best: dict[int, tuple[float, list, np.ndarray]] = {}
    groups: dict[tuple[int, int], list[list]] = defaultdict(list)
    for ring, corners in rings:
        groups[len(ring), corners].append(ring)
    for (_, corners), members in groups.items():
        xyz = np.array([[nodes[n] for n in ring] for ring in members], float)
        low, high = xyz.min(1), xyz.max(1)
        size = np.linalg.norm(high - low, axis=1)
        limit = np.full(len(members), reach) if reach else share * size
        low, high = low - limit[:, None], high + limit[:, None]
        for start in range(0, len(names), 500):
            some = points[start:start + 500, None]
            who, where = np.nonzero(((some >= low) & (some <= high)).all(2))
            if not len(who):
                continue
            shape, gap, beside = _nearest(xyz[where], points[start + who], corners)
            for i in np.nonzero((gap <= limit[where]) & (beside <= over * size[where]))[0]:
                n = start + int(who[i])
                if n not in best or gap[i] < best[n][0] - 1e-12:
                    best[n] = (float(gap[i]), members[where[i]], shape[i])
    rows: list[Row] = []
    for i, (_, ring, shape) in sorted(best.items()):
        for axis in range(3):
            rows.append({(names[i], axis): 1.0} | {(n, axis): -float(w) for n, w in zip(ring, shape, strict=True) if abs(w) > 1e-9})
    return rows, len(names) - len(best), max((gap for gap, *_ in best.values()), default=0.0)


def independent(rows: list[Row], held: set[tuple[Any, int]]) -> list[Row]:
    """The same conditions, with each row's first entry in no other row and on no support.

    Solvers eliminate the first entry. They stop, or drop a condition, where it is held or was eliminated before.
    """
    rules: dict[tuple, dict[tuple, float]] = {}
    used_in: dict[tuple, set[tuple]] = defaultdict(set)
    for row in rows:
        total: dict[tuple, float] = defaultdict(float)
        for entry, factor in row.items():
            if entry in held:
                continue
            for other, part in rules[entry].items() if entry in rules else ((entry, 1.0),):
                total[other] += factor * part
        size = max(map(abs, row.values()), default=0.0)
        total = {k: v for k, v in total.items() if abs(v) > 1e-9 * size}
        if not total:
            continue  # already said by the supports and the rows before
        first = next(iter(row))
        lead = first if abs(total.get(first, 0.0)) > 1e-6 * size else max(total, key=lambda k: abs(total[k]))
        rule = {k: -v / total[lead] for k, v in total.items() if k != lead}
        for user in used_in.pop(lead, set()):
            factor = rules[user].pop(lead)
            for k, v in rule.items():
                rules[user][k] = rules[user].get(k, 0.0) + factor * v
                used_in[k].add(user)
        rules[lead] = rule
        for k in rule:
            used_in[k].add(lead)
    return [{lead: 1.0} | {k: -v for k, v in rule.items() if abs(v) > 1e-9} for lead, rule in rules.items()]
