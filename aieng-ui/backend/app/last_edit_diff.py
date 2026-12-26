"""Measured changes between persisted CAD topology maps."""

import math
from collections import defaultdict
from typing import Any

from .cylinder_changes import cylinder_changes
from .project_io import compute_topology_hash
from .topology_identity import _exact_key, _faces, _unique_matches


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
    if (len(box) != 6 or not all(map(math.isfinite, box))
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
        # Match the runner's four decimals before _exact_key rounds to three:
        # double rounding otherwise makes unchanged STEP faces look different.
        area = round(face["area"], 4)
        key = _exact_key({**face, "bounding_box": local, "area": area})
        if key is None or not key[1]:
            return None
        keys.add((key, area, face.get("radius"), face.get("cylinder_facing"), face.get("sweep_radians")))
    # Missing walls could hide a moved bore. Areas are rounded to 4 decimals
    # individually, so allow half a last digit per face and one for the solid.
    area = math.fsum(f["area"] for f in faces.values())
    if len(keys) != len(faces) or not math.isclose(
        area, solid.get("area") or 0, rel_tol=0, abs_tol=(len(faces) + 1) * 0.00005,
    ):
        return None
    return center, (size, solid["volume"], solid["area"], frozenset(keys))


def _by_shape(parts: dict) -> dict:
    groups = defaultdict(dict)
    for name, part in parts.items():
        measurement = _position_and_shape(*part)
        if measurement:
            center, shape = measurement
            groups[shape][name] = center
    return groups


def _pair_import_edit(old: dict, new: dict) -> None:
    # Only consider a lone unmatched pair after exact shape and motion matches.
    lost, gained = old.keys() - new.keys(), new.keys() - old.keys()
    if len(lost) != 1 or len(gained) != 1:
        return
    was, now = lost.pop(), gained.pop()
    before, a = old[was]
    after, b = new[now]
    if (before.get("name") and after.get("name")) or len(a) != len(b):
        return
    facts = cylinder_changes(now, a, b)
    if len(facts) != 1 or facts[0]["kind"] != "diameter" or facts[0]["count"] != 1:
        return
    # Require independent stationary anchors unique across the assembly.
    # Resizing one wall can also change the two faces at its ends.
    matches = _unique_matches(
        [f for _, faces in old.values() for f in faces.values()],
        [f for _, faces in new.values() for f in faces.values()],
        _exact_key,
    )
    kept = sum(matches.get(fid) in a for fid in b)
    if kept >= 2 and len(b) - kept <= 3:
        old[now] = old.pop(was)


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
    # Import and rebuild can use different labels. Keep established names,
    # and never identify repeated shapes by their order in the STEP file.
    starts, ends = _by_shape(old), _by_shape(new)
    positions, ambiguous = {}, set()
    for shape in starts.keys() & ends.keys():
        left, right = starts[shape], ends[shape]
        if len(left) != 1 or len(right) != 1:
            lost, gained = left.keys() - new.keys(), right.keys() - old.keys()
            if lost and gained:
                ambiguous.update(lost | gained)
            continue
        (was, start), (now, end) = *left.items(), *right.items()
        if was != now:
            if was in new or now in old:
                continue
            old[now] = old.pop(was)
        if was != now or start != end:
            positions[now] = start, end
    if not ambiguous and len(old) > 1:
        _pair_import_edit(old, new)
    for part in sorted((old.keys() | new.keys()) - ambiguous):
        _, a = old.get(part, ({}, {}))
        _, b = new.get(part, ({}, {}))
        if part in positions:
            start, end = positions[part]
            if start != end:
                changed.update(b)
                facts.append({
                    "kind": "position", "part": part, "count": 1,
                    "before": start, "after": end, "unit": "mm", "face_ids": sorted(b),
                })
            continue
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
        for fact in cylinder_changes(part, a, b):
            changed.update(fact["face_ids"])
            facts.append(fact)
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
