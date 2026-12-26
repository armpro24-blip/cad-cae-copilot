"""Compare complete cylindrical walls without relying on stable face IDs."""

import math
from collections import defaultdict
from typing import NamedTuple


class _Wall(NamedTuple):
    low: float
    high: float
    diameter: float
    face_id: str

    @property
    def depth(self) -> float:
        return round(self.high - self.low, 4)


def _walls(faces: dict) -> tuple[dict, dict]:
    sites = defaultdict(list)
    profiles = defaultdict(list)
    interrupted = set()
    for face in faces.values():
        facing = face.get("cylinder_facing")
        if face.get("surface_type") != "cylinder" or facing not in ("inward", "outward"):
            continue
        box, axis = face.get("bounding_box"), face.get("axis")
        if (not box or len(box) != 6 or not all(map(math.isfinite, box))
                or not axis or len(axis) != 3 or not math.isclose(math.hypot(*axis), 1, abs_tol=1e-6)):
            continue
        # STEP boxes have ~1e-7 padding; a recut can reverse the axis.
        center = tuple(round((lo + hi) / 2, 4) for lo, hi in zip(box, box[3:]))
        axis = tuple(round(v, 5) for v in axis)
        axis = max(axis, tuple(-v for v in axis))
        radius = face.get("radius") or 0
        if not (0 < radius < math.inf and math.isclose(
                face.get("sweep_radians") or 0, math.tau, abs_tol=1e-6)):
            continue
        if 1 not in axis or axis.count(0) != 2:
            # For oblique cylinders keep the original center match only.
            sites[facing, axis, center].append(face)
            continue
        i = axis.index(1)
        line = (i, center[:i] + center[i + 1:])
        wall = _Wall(round(box[i], 4), round(box[i + 3], 4), 2 * radius, face["id"])
        if wall.depth <= 0:
            continue
        sites[facing, line, wall.low, wall.high].append(face)
        profiles[facing, line].append(wall)
        if facing == "inward":
            # Even a full angular sweep may be interrupted by another cut.
            if "area" in face and not math.isclose(
                    face["area"], math.pi * wall.diameter * wall.depth,
                    abs_tol=0.0001 + math.pi * (wall.diameter + wall.depth) * 0.0001):
                interrupted.add(line)
    stacks = {}
    for (facing, line), walls in profiles.items():
        walls.sort()
        if any(a.high > b.low for a, b in zip(walls, walls[1:])):
            for wall in walls:
                sites.pop((facing, line, wall.low, wall.high), None)
        elif facing == "inward" and line not in interrupted and len(walls) >= 2:
            if all(a.high == b.low for a, b in zip(walls, walls[1:])):
                stacks[line] = walls
    return {key: fs[0] for key, fs in sites.items() if len(fs) == 1}, stacks


def _depths(old: list[_Wall], new: list[_Wall]):
    # Only the two ends of a continuous, stationary stack can be mouths.
    if old[0].low != new[0].low or old[-1].high != new[-1].high:
        return
    for step in (1, -1):
        a, b = old[::step], new[::step]
        first, last = a[0], b[0]
        if first.diameter != last.diameter or first.depth == last.depth:
            continue
        short, long = (a, b) if first.depth < last.depth else (b, a)
        pilot = long[1]
        if pilot.diameter >= first.diameter:
            continue
        shoulder = None
        if len(short) == len(long) + 1:
            if not (pilot.diameter < short[1].diameter < first.diameter
                    and round(short[0].depth + short[1].depth, 4) == long[0].depth):
                continue
            shoulder = "removed_shoulder" if short is a else "added_shoulder"
            short = short[1:]
        if (len(short) == len(long) and short[1].diameter == pilot.diameter
                and (short[1].high if step == 1 else short[1].low)
                == (pilot.high if step == 1 else pilot.low)):
            yield first, last, shoulder


def cylinder_changes(part: str, before_faces: dict, after_faces: dict) -> list[dict]:
    """Group measured diameter and counterbore depth changes by after-face IDs."""
    old, before = _walls(before_faces)
    new, after = _walls(after_faces)
    groups = defaultdict(list)
    for site, face in new.items():
        prior = old.get(site)
        if prior and prior["radius"] != face["radius"]:
            groups["diameter", 2 * prior["radius"], 2 * face["radius"],
                   site[0] == "outward", None].append(face["id"])
    for line, stack in after.items():
        if line in before:
            for a, b, shoulder in _depths(before[line], stack):
                groups["counterbore_depth", a.depth, b.depth, b.diameter, shoulder].append(b.face_id)

    facts = []
    for (kind, start, end, detail, shoulder), ids in groups.items():
        fact = {"kind": kind, "part": part, "before": start, "after": end,
                "unit": "mm", "count": len(ids), "face_ids": sorted(ids)}
        if kind == "counterbore_depth":
            fact["diameter_mm"] = detail
            if shoulder:
                fact[shoulder] = True
        elif detail:
            fact["surface"] = "outer"
        facts.append(fact)
    return facts
