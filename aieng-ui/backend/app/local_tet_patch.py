"""Conservative interior edge splits for live quadratic tetrahedral meshes."""

from typing import Any

import numpy as np


_LIMIT = 0.1
# Gmsh type 11 midside order.
_EDGES = ((0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1))


def _edge(a, b):
    return min(a, b), max(a, b)


def _positive(mesh, tags, metric):
    values = mesh.getElementQualities(tags, metric)
    return len(values) == len(tags) and np.isfinite(values).all() and min(values) > 0


def _valid(mesh, tags, floor):
    sj = mesh.getElementQualities(tags, "minSJ")
    sicn = mesh.getElementQualities(tags, "minSICN")
    return (
        len(sj) == len(sicn) == len(tags)
        and np.isfinite(sj).all() and min(sj) >= _LIMIT
        and np.isfinite(sicn).all() and min(sicn) >= floor
        and _positive(mesh, tags, "minDetJac")
    )


def _split(cells, pair, center, xyz, first_node):
    # Promote the old edge midpoint to a corner. Splitting every incident
    # cell in its original winding preserves all outer six-node faces.
    mids = {}
    ring = {}
    for row in cells:
        if len(set(row)) != 10 or not set(pair).issubset(row[:4]):
            return
        a, b = sorted(set(row[:4]) - set(pair))
        ring.setdefault(a, set()).add(b)
        ring.setdefault(b, set()).add(a)
        for (i, j), node in zip(_EDGES, row[4:]):
            if mids.setdefault(_edge(row[i], row[j]), node) != node:
                return
    if mids[pair] != center or len(set(mids.values())) != len(mids):
        return
    if len(ring) != len(cells) or any(len(adj) != 2 for adj in ring.values()):
        return
    seen = set()
    todo = [next(iter(ring))]
    while todo:
        n = todo.pop()
        seen.add(n)
        todo.extend(ring[n] - seen)
    if len(seen) != len(ring):
        return

    corners = sorted([*ring, *pair])
    if set(corners).intersection(mids.values()):
        return
    # Try straight spokes first, then blend in local boundary curvature.
    offsets = {n: np.zeros(3) for n in corners}
    for (a, b), node in mids.items():
        deviation = xyz[node] - (xyz[a] + xyz[b]) / 2
        offsets[a] += deviation
        offsets[b] += deviation
    for i, n in enumerate(corners):
        mids[_edge(n, center)] = first_node + i

    rows = []
    for row in cells:
        for end in pair:
            r = [center if n == end else n for n in row[:4]]
            x = np.array([xyz[n] for n in r])
            if not np.linalg.det(x[1:] - x[0]) > 0:
                return
            rows.append(r + [mids[_edge(r[i], r[j])] for i, j in _EDGES])
    for weight in (0, 0.125, 0.25):
        points = [(xyz[n] + xyz[center]) / 2 + weight * offsets[n] for n in corners]
        yield rows, points


def _plan(model, detected, cells, xyz, sicn):
    mesh = model.mesh
    # Only interior midside nodes are eligible. Collect their full stars,
    # including any lower-dimensional uses that would prevent a split.
    stars = {n: [] for tag in detected for n in cells[tag][4:]}
    for dim in (1, 2):
        for nodes in mesh.getElements(dim)[2]:
            for n in nodes:
                stars.pop(n, None)
    for tag, row in cells.items():
        for n in stars.keys() & set(row):
            stars[n].append(tag)
    owners = {}
    for _, volume in model.getEntities(3):
        owners.update(dict.fromkeys(mesh.getElementsByType(11, volume)[0], volume))
    interiors = {n: mesh.getNode(n)[2:] for n in stars}
    first_node = max(xyz) + 1
    first = int(mesh.getMaxElementTag()) + 1
    original = model.getCurrent()
    names = model.list()
    if names.count(original) != 1:
        return []
    trial = "_tet_patch"
    while trial in names:
        trial += "_"

    patches = []
    used = set()
    model.add(trial)
    try:
        volume = model.addDiscreteEntity(3)
        for tag in detected:
            if tag in used:
                continue
            row = cells[tag]
            owner = owners[tag]
            for (i, j), center in zip(_EDGES, row[4:]):
                if interiors.get(center) != (3, owner):
                    continue
                removed = stars[center]
                if used.intersection(removed) or any(owners[t] != owner for t in removed):
                    continue
                pair = _edge(row[i], row[j])
                old = [cells[t] for t in removed]
                nodes = sorted(set().union(*old))
                added = list(range(first, first + 2 * len(old)))
                floor = min(sicn[t] for t in removed)
                for rows, points in _split(old, pair, center, xyz, first_node):
                    new = list(range(first_node, first_node + len(points)))
                    mesh.clear()
                    mesh.addNodes(3, volume, nodes + new, np.ravel([xyz[n] for n in nodes] + points))
                    mesh.addElementsByType(volume, 11, added, np.ravel(rows))
                    if _valid(mesh, added, floor):
                        patches.append((owner, new, points, removed, added, rows))
                        used.update(removed)
                        first_node += len(new)
                        first += len(added)
                        break
                if tag in used:
                    break
            else:
                return []
        return patches
    finally:
        model.remove()
        model.setCurrent(original)


def _apply(mesh, patches):
    volumes = {patch[0] for patch in patches}
    backup = {v: (mesh.getNodes(3, v), mesh.getElementsByType(11, v)) for v in volumes}
    try:
        for volume, new, points, removed, added, rows in patches:
            mesh.addNodes(3, volume, new, np.ravel(points))
            mesh.addElementsByType(volume, 11, added, np.ravel(rows))
            mesh.removeElements(3, volume, removed)
    except BaseException:
        # Gmsh has no removeNode: restore only the affected volume interiors.
        for volume, (nodes, elements) in backup.items():
            mesh.clear([(3, volume)])
            mesh.addNodes(3, volume, *nodes)
            mesh.addElementsByType(volume, 11, *elements)
        raise


def reconstruct(gmsh: Any) -> dict[str, Any]:
    """Split disjoint Tet10 stars only if every low positive minSJ is repaired."""
    model = gmsh.model
    mesh = model.mesh
    result = dict(status="unresolved", detected_ids=[], removed_ids=[], added_ids=[])
    if list(mesh.getElementTypes(3)) != [11]:
        return result
    tags, connectivity = mesh.getElementsByType(11)
    sj = mesh.getElementQualities(tags, "minSJ")
    detected = [int(t) for t, s in zip(tags, sj) if 0 < s < _LIMIT]
    result["detected_ids"] = detected
    sicn = mesh.getElementQualities(tags, "minSICN")
    if (not len(tags) or len(sj) != len(tags) or len(sicn) != len(tags)
            or not np.isfinite(sj).all() or min(sj) <= 0
            or not np.isfinite(sicn).all() or min(sicn) <= 0
            or not _positive(mesh, tags, "minDetJac")):
        return result
    if not detected:
        result["status"] = "unchanged"
        return result

    ids, coords, _ = mesh.getNodes()
    xyz = dict(zip(ids.tolist(), coords.reshape(-1, 3)))
    cells = dict(zip(tags.tolist(), connectivity.reshape(-1, 10).tolist()))
    patches = _plan(model, detected, cells, xyz, dict(zip(tags, sicn)))
    if patches:
        _apply(mesh, patches)
        result.update(status="repaired",
                      removed_ids=[t for patch in patches for t in patch[3]],
                      added_ids=[t for patch in patches for t in patch[4]])
    return result
