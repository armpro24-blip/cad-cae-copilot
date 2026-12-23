"""Measured changes between persisted CAD topology maps."""

import math
from collections import defaultdict
from typing import Any

from .project_io import compute_topology_hash
from .topology_identity import _exact_key, _faces


def _parts(topology: dict[str, Any] | None) -> dict[str, tuple[dict, dict]]:
    if not topology or topology.get("units", "mm") != "mm":
        return {}
    solids = [e for e in topology["entities"] if e.get("type") == "solid" and not e.get("assembly")]
    names = {s["id"]: s.get("name") or s["id"] for s in solids}
    if not names or len(set(names.values())) != len(solids):
        return {}
    parts = {names[s["id"]]: (s, {}) for s in solids}
    seen = set()
    for face in _faces(topology):
        if face.get("body_id") not in names or face["id"] in seen:
            return {}
        seen.add(face["id"])
        parts[names[face["body_id"]]][1][face["id"]] = face
    # A solid-only import doesn't establish that faces were added or removed.
    return parts if all(faces for _, faces in parts.values()) else {}


def _position_and_shape(solid: dict, faces: dict) -> tuple[list[float], tuple] | None:
    """Measure box center and compare every face in part-relative coordinates."""
    box = solid.get("bounding_box", [])
    if (not str(solid.get("name") or "").strip() or len(box) != 6 or not all(map(math.isfinite, box))
            or len(faces) < 3 or not 0 < (solid.get("volume") or 0) < math.inf):
        return None
    size = tuple(round(hi - lo, 4) for lo, hi in zip(box, box[3:]))
    if min(size) <= 0:
        return None
    center = [round((hi + lo) / 2, 5) for lo, hi in zip(box, box[3:])]
    keys = set()
    for face in faces.values():
        bounds = face.get("bounding_box", [])
        if (len(bounds) != 6 or not all(map(math.isfinite, bounds))
                or not 0 < face.get("area", 0) < math.inf
                or face.get("surface_type") not in ("plane", "cylinder")):
            return None
        local = [value - box[i % 3] for i, value in enumerate(bounds)]
        key = _exact_key({**face, "bounding_box": local})
        if key is None or not key[1]:
            return None
        keys.add((key, face.get("radius"), face.get("cylinder_facing"), face.get("sweep_radians")))
    # Missing walls could hide a moved bore. Areas are rounded to 4 decimals
    # individually, so allow half a last digit per face and one for the solid.
    area = math.fsum(f["area"] for f in faces.values())
    if len(keys) != len(faces) or not math.isclose(
        area, solid.get("area") or 0, rel_tol=0, abs_tol=(len(faces) + 1) * 0.00005,
    ):
        return None
    return center, (size, solid["volume"], solid["area"], keys)


def _bores(faces: dict[str, Any]) -> dict[tuple, dict[str, Any]]:
    # Stabilization can retire every id in a resized pattern. Compare only
    # complete inward walls at unambiguous, stationary sites, never by order.
    sites = defaultdict(list)
    for face in faces.values():
        if (face.get("surface_type") == "cylinder"
                and face.get("cylinder_facing") == "inward"
                and face.get("sweep_radians", 0) >= math.tau - 1e-6
                and 0 < face.get("radius", 0) < math.inf
                and len(face.get("bounding_box", [])) == 6 and len(face.get("axis", [])) == 3):
            # An imported STEP records no face center, and its box differs by 1e-7.
            box = face["bounding_box"]
            center = tuple(round((lo + hi) / 2, 4) for lo, hi in zip(box, box[3:]))
            # A recut bore can point its axis the other way.
            axis = tuple(round(v, 5) for v in face["axis"])
            sites[center, max(axis, tuple(-v for v in axis))].append(face)
    return {site: group[0] for site, group in sites.items() if len(group) == 1}


def _changes(
    before: dict[str, Any] | None, after: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[str], int]:
    old, new = _parts(before), _parts(after)
    facts, changed, removed = [], set(), 0
    if not old or not new:
        return facts, [], removed
    if len(old) == len(new) == 1 and old.keys() != new.keys():
        # Naming an imported part (or undoing that) doesn't replace it.
        (was, before_part), (now, after_part) = *old.items(), *new.items()
        unnamed = not (before_part[0].get("name") and after_part[0].get("name"))
        kept = {_exact_key(f) for f in before_part[1].values()} & {_exact_key(f) for f in after_part[1].values()}
        if unnamed and kept - {None}:
            old = {now: before_part}
    for part in sorted(old.keys() | new.keys()):
        old_solid, a = old.get(part, ({}, {}))
        new_solid, b = new.get(part, ({}, {}))
        # A retired id isn't a removed face. Report only net loss per part.
        removed += max(0, len(a) - len(b))
        changed.update(fid for fid, face in b.items()
                       if fid not in a or _exact_key(face) != _exact_key(a[fid]))
        if part not in old or part not in new:
            facts.append({
                "kind": "part_added" if part in new else "part_removed",
                "part": part, "count": 1, "before": int(part in old),
                "after": int(part in new), "unit": None, "face_ids": sorted(b),
            })
            continue
        start = _position_and_shape(old_solid, a)
        end = _position_and_shape(new_solid, b)
        if start and end and start[0] != end[0] and start[1] == end[1]:
            changed.update(b)
            facts.append({
                "kind": "position", "part": part, "count": 1,
                "before": start[0], "after": end[0], "unit": "mm", "face_ids": sorted(b),
            })
            continue
        prior = _bores(a)
        groups = defaultdict(list)
        for site, face in _bores(b).items():
            if site in prior and prior[site]["radius"] != face["radius"]:
                groups[prior[site]["radius"], face["radius"]].append(face["id"])
        for (r1, r2), ids in groups.items():
            changed.update(ids)
            facts.append({
                "kind": "diameter", "part": part, "count": len(ids),
                "before": 2 * r1, "after": 2 * r2, "unit": "mm", "face_ids": sorted(ids),
            })
    return facts, sorted(changed), removed


def compute_last_edit_diff(
    before_topo: dict[str, Any] | None,
    after_topo: dict[str, Any] | None,
    *,
    tool: str,
    from_revision_id: int,
    to_revision_id: int,
    regression_diff: dict[str, Any] | None = None,
    critique_diff: dict[str, Any] | None = None,
    geometry_verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare persisted maps without remapping ids or claiming exhaustive coverage."""
    try:
        facts, changed, removed = _changes(before_topo, after_topo)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        # Absent or incomplete topology (e.g. imported STEP) isn't a no-op.
        facts, changed, removed = [], [], 0
    return {
        "format": "aieng.last_edit_diff.v1", "tool": tool,
        "from_geometry_id": compute_topology_hash(before_topo),
        "to_geometry_id": compute_topology_hash(after_topo),
        "from_revision_id": str(from_revision_id), "to_revision_id": str(to_revision_id),
        "certainty": "partial" if facts or changed or removed else "unknown",
        "facts": facts, "changed_face_ids": changed, "removed_face_count": removed,
        "unexpected_parts": (regression_diff or {}).get("collateral_parts", []),
        "regression_diff": regression_diff, "critique_diff": critique_diff,
        "geometry_verification": geometry_verification,
    }
