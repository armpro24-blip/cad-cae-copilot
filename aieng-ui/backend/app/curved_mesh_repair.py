"""Opt-in local repair for a live Gmsh quadratic tetrahedral mesh."""

import math
from collections.abc import Iterable
from typing import Any


_LIMIT = 0.1
_METRICS = ("minSJ", "minSICN", "minDetJac")
# Corner pairs for Gmsh type 11 nodes 4..9.
_EDGES = ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1))


def _qualities(mesh, tags):
    return {
        name: list(map(float, mesh.getElementQualities(tags, name)))
        for name in _METRICS
    }


def _trials(model, xyz, u, curve, length):
    lo, hi = model.getParametrizationBounds(1, curve)
    speed = math.hypot(*model.getDerivative(1, curve, [u]))
    if not speed:
        return
    for fraction in (0.005, 0.01, 0.025, 0.045):
        for direction in (-1, 1):
            v = u + direction * fraction * length / speed
            if lo[0] < v < hi[0]:
                point = model.getValue(1, curve, [v])
                if 0 < math.dist(xyz, point) <= 0.05 * length:
                    yield point, [v]


def repair_curved_tets(gmsh: Any, protected_nodes: Iterable[int]) -> dict[str, Any]:
    """Try one bounded relocation per unprotected CAD curve midside node.

    Target positive minSJ below 0.1. Return initial and residual element IDs
    and the incident quality minima for each accepted move. On error restore
    all changed nodes, including their original curve parameters.
    """
    model = gmsh.model
    mesh = model.mesh
    protected = set(protected_nodes)
    tags, connectivity = mesh.getElementsByType(11)
    rows = connectivity.reshape(-1, 10)
    detected = []
    edges = {}
    if len(tags):
        for tag, row, sj in zip(tags, rows, mesh.getElementQualities(tags, "minSJ")):
            if 0 < sj < _LIMIT:
                detected.append(int(tag))
                for mid, (a, b) in zip(row[4:], _EDGES):
                    if mid not in protected and mid not in edges:
                        xyz, uv, dim, curve = mesh.getNode(int(mid))
                        if dim == 1 and len(uv) == 1:
                            length = math.dist(
                                mesh.getNode(int(row[a]))[0], mesh.getNode(int(row[b]))[0]
                            )
                            edges[int(mid)] = xyz, uv, curve, length

    patches = {node: [] for node in edges}
    if patches:
        for tag, row in zip(tags, rows):
            for node in patches.keys() & set(row):
                patches[node].append(int(tag))

    moves = []
    originals = {}
    try:
        for node, (xyz, uv, curve, length) in edges.items():
            patch = patches[node]
            before = _qualities(mesh, patch)
            worst = min(before["minSJ"])
            if not 0 < worst < _LIMIT:
                continue
            originals[node] = xyz, uv
            best = None
            for point, param in _trials(model, xyz, uv[0], curve, length):
                mesh.setNode(node, point, param)
                after = _qualities(mesh, patch)
                mesh.setNode(node, xyz, uv)
                if min(after["minSJ"]) > worst and all(
                    math.isfinite(old) and math.isfinite(new) and new > 0 and new >= old
                    for metric in _METRICS
                    for old, new in zip(before[metric], after[metric], strict=True)
                ):
                    best = point, param, after
                    worst = min(after["minSJ"])
                    if worst >= _LIMIT:
                        break
            if best is None:
                del originals[node]
                continue
            point, param, after = best
            mesh.setNode(node, point, param)
            moves.append({
                "node_id": node, "curve_id": int(curve),
                "distance": math.dist(xyz, point), "edge_length": length,
                "incident_element_ids": patch,
                "before": {k: min(v) for k, v in before.items()},
                "after": {k: min(v) for k, v in after.items()},
            })

        final = mesh.getElementQualities(detected, "minSJ") if detected else []
        return {
            "detected_element_ids": detected,
            "unresolved_element_ids": [t for t, sj in zip(detected, final) if sj < _LIMIT],
            "moved_node_ids": list(originals),
            "moves": moves,
        }
    except BaseException:
        for node, (xyz, uv) in originals.items():
            mesh.setNode(node, xyz, uv)
        raise
