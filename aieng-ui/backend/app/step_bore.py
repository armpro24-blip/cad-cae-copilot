"""Conservative comparison of measured STEP wall sites, not feature identities."""

import math
from collections import defaultdict

from aieng.geometry.backend import _build_entities_ocp

from .cylinder_changes import _walls


def _join_halves(faces: dict) -> None:
    """Reconstruct a wall only from two semicylinders sharing both seams."""
    groups = defaultdict(list)
    for face in faces.values():
        if (not face.get("bounding_box") or not face.get("cylinder_facing")
                or not math.isclose(face.get("sweep_radians", 0), math.pi, abs_tol=1e-6)):
            continue
        axis = [round(abs(v), 5) for v in face["axis"]]
        if sorted(axis) != [0, 0, 1]:
            continue
        i = axis.index(1)
        center = tuple(round(v, 4) for j, v in enumerate(face["axis_point"]) if j != i)
        box = face["bounding_box"]
        low, high = round(box[i], 4), round(box[i + 3], 4)
        expected = math.pi * face["radius"] * (high - low)
        if math.isclose(face.get("area", 0), expected, abs_tol=1e-5):
            groups[face["body_id"], face.get("cylinder_facing"), i, center,
                   face["radius"], low, high].append(face)
    for halves in groups.values():
        if len(halves) != 2:
            continue
        a, b = halves
        if len(set(a.get("edge_ids", ())).intersection(b.get("edge_ids", ()))) != 2:
            continue
        a["bounding_box"] = [(min if j < 3 else max)(u, v) for j, (u, v) in
                             enumerate(zip(a["bounding_box"], b["bounding_box"]))]
        a["area"] += b["area"]
        a["sweep_radians"] = math.tau
        del faces[b["id"]]


def solid_faces(solids) -> dict:
    """Normalize occurrence IDs, radii and split walls for STEP comparisons."""
    faces = {}
    for i, solid in enumerate(solids):
        for face in _build_entities_ocp(solid):
            if face["type"] != "face":
                continue
            # Compare world sites across all occurrences, never STEP traversal order.
            face["id"] = f'{i}:{face["id"]}'
            face["body_id"] = i
            if "radius" in face:
                face["radius"] = round(2 * face["radius"], 4) / 2
            faces[face["id"]] = face
    _join_halves(faces)
    return faces


def _sites(faces: dict) -> set:
    sites = set()
    for key, face in _walls(faces)[0].items():
        if len(key) != 4 or key[0] != "inward":
            continue
        _, (i, center), low, high = key
        diameter = 2 * face["radius"]
        # A cross-cut can leave a full angular sweep but remove wall area.
        if math.isclose(face.get("area", 0), math.pi * diameter * (high - low), abs_tol=1e-5):
            sites.add((i, diameter, low, high, center))
    return sites


def _frame(faces: dict, site: tuple) -> tuple:
    i, diameter, low, high, center = site
    midpoint = list(center)
    midpoint.insert(i, (low + high) / 2)
    boxes, distances = [], []
    for face in faces.values():
        if face.get("surface_type") != "plane":
            continue
        box = tuple(round(v, 4) for v in face["bounding_box"])
        point = [(a + b) / 2 for a, b in zip(box, box[3:])]
        # A disk at either limit may belong to the site, not the fixed frame.
        if (point[i] in (low, high) and tuple(point[:i] + point[i+1:]) == center
                and math.isclose(face.get("area", 0), math.pi * diameter**2 / 4, abs_tol=1e-5)):
            continue
        boxes.append(box)
        distances.append(round(math.dist(midpoint, point), 4))
    return sorted(boxes), sorted(distances)


def bore_site_difference(before: dict, after: dict) -> dict | None:
    """Return one unmatched pair of complete inward wall sites in a fixed frame."""
    for faces in (before, after):
        if (len(faces) > 1024 or {f["body_id"] for f in faces.values()} != {0}
                or any(not f.get("bounding_box") for f in faces.values())):
            return None
    old, new = _sites(before), _sites(after)
    removed, added = old - new, new - old
    # Require exactly one possible fixed-diameter pair before discounting
    # resizes. Matching by center first could hide swaps or competing offsets.
    shared = {s[:-1] for s in removed} & {s[:-1] for s in added}
    starts = [s for s in removed if s[:-1] in shared]
    ends = [s for s in added if s[:-1] in shared]
    if len(starts) != 1 or len(ends) != 1:
        return None
    a, b = starts[0], ends[0]

    def locations(sites):
        return {(i, low, high, center) for i, _, low, high, center in sites}

    if locations(removed - {a}) != locations(added - {b}):
        return None
    frame, distances = _frame(before, a)
    edited, other = _frame(after, b)
    # Reject translations and possible rotations that permute symmetric planes.
    if len(frame) < 2 or frame != edited or distances == other:
        return None
    i, diameter, low, high, start = a
    axis = "XYZ"[i]
    axes = "XYZ".replace(axis, "")
    offset = [round(y - x, 4) for x, y in zip(start, b[-1])]
    return dict(axis=axis, diameter_mm=diameter, axial_span_mm=[low, high],
                original_mm=dict(zip(axes, start)), edited_mm=dict(zip(axes, b[-1])),
                offset_mm=dict(zip(axes, offset)), distance_mm=round(math.hypot(*offset), 4))
