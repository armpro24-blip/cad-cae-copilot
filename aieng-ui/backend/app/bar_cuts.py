"""What the saw needs to know about a straight bar: profile, tip-to-tip length and end angles."""
from __future__ import annotations

import math
from itertools import combinations
from typing import Any

PARALLEL = 1e-3  # sine of the angle, about 0.06 degrees
STOCK = 3  # a solid block is bar stock once it is this many times longer than wide


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _unit(a) -> tuple[float, ...] | None:
    size = math.hypot(*a)
    return tuple(x / size for x in a) if size > PARALLEL else None


def _cross(a, b) -> tuple[float, ...] | None:
    return _unit((a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]))


def _middle(box) -> tuple[float, ...]:
    return tuple((box[i] + box[i + 3]) / 2 for i in range(3))


def bar_cuts(topology: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The saw data by body id, for every body that is a straight bar with two flat ends."""
    faces: dict[str, list[dict]] = {}
    lines: list[dict] = []
    for item in (topology or {}).get("entities") or []:
        box = item.get("bounding_box") if isinstance(item, dict) else None
        if not box:
            continue
        if item.get("type") == "face" and item.get("body_id") and item.get("area"):
            faces.setdefault(item["body_id"], []).append(item)
        elif item.get("type") == "edge":
            lines.append(item)
    own_faces = {body: {face["id"] for face in own} for body, own in faces.items()}
    edges: dict[str, list[list[float]]] = {}
    for line in lines:
        # Built and imported models name the neighbours differently.
        beside = set(line.get("face_ids") or line.get("adjacent_faces") or [])
        own = own_faces.get(line.get("body_id"))
        if own and not beside <= own:
            beside = own  # An older package, where renumbered faces left the links behind: place them by position.
        for face in beside:
            edges.setdefault(face, []).append(line["bounding_box"])
    found = {body: _bar(own, edges) for body, own in faces.items() if len(own) <= 200}
    return {body: bar for body, bar in found.items() if bar}


def _bar(faces: list[dict], edges: dict[str, list[list[float]]]) -> dict[str, Any] | None:
    flats = [(f, tuple(f["normal"])) for f in faces if f.get("surface_type") == "plane" and f.get("normal")]
    rounds = [f for f in faces if f.get("surface_type") == "cylinder" and f.get("axis") and f.get("radius")]
    if len(flats) < 2 or len(flats) + len(rounds) < len(faces):
        return None
    axis = _axis(flats, rounds)
    ends = [(f, n) for f, n in flats if axis and abs(_dot(n, axis)) >= PARALLEL]
    if len(ends) != 2 or _dot(ends[0][1], axis) * _dot(ends[1][1], axis) > 0:
        return None
    section, other = (f["area"] * abs(_dot(n, axis)) for f, n in ends)
    if abs(section - other) > 0.01 * section:
        return None  # notched, or a wedge
    angles = [math.degrees(math.acos(min(1.0, abs(_dot(n, axis))))) for _, n in ends]
    slopes = [_unit([x - _dot(n, axis) * a for x, a in zip(n, axis)]) for _, n in ends]

    sides = []
    for face, normal in flats:
        if abs(_dot(normal, axis)) >= PARALLEL:
            continue
        lines = [box for box in edges.get(face["id"], []) if _along(box, axis) and _inside(box, face["bounding_box"])]
        if lines:
            sides.append((normal, lines))
    if sides:
        shape = _flat_sided(sides, axis)
        if shape is None:
            return None
        spans = [(_dot(_middle(box), axis), math.dist(box[:3], box[3:]) / 2) for _, lines in sides for box in lines]
        length = max(m + half for m, half in spans) - min(m - half for m, half in spans)
        kind, size, reach = shape
        widest = max(width for _, width in reach)
        over = [next((width for way, width in reach if slope and abs(_dot(slope, way)) > 1 - PARALLEL), None) for slope in slopes]
    else:
        bores = [2 * f["radius"] for f in rounds if abs(_dot(f["axis"], axis)) > 1 - PARALLEL]
        if not bores:
            return None
        outer = widest = max(bores)
        wall = round((outer - min(bores)) / 2, 2)
        ring = math.pi / 4 * (outer ** 2 - (min(bores) ** 2 if wall else 0))
        if abs(section - ring) > 0.01 * ring:
            return None  # a flange: one of its bolt holes is not the bore of a tube
        kind, size = ("tube", f"Ø{outer:g} x {wall:g}") if wall else ("solid", f"Ø{outer:g}")
        centres = [_dot(_middle(f["bounding_box"]), axis) for f, _ in ends]
        length = abs(centres[1] - centres[0]) + sum(outer / 2 * math.tan(math.radians(a)) for a in angles)
        over = [outer, outer]
    if kind == "solid" and length < STOCK * widest:
        return None

    bar = {"profile": size if kind != "profile" else f"{size} profile, {section:.0f} mm²",
           "length_mm": round(length, 1)}
    # Two equal bars may list their ends the other way round.
    order = sorted((0, 1), key=lambda i: (-round(angles[i], 1), over[i] or 0))
    angles, slopes, over = ([values[i] for i in order] for values in (angles, slopes, over))
    bar["ends_off_square_deg"] = [round(a, 1) for a in angles]
    if all(slopes):
        turn = math.degrees(math.acos(max(-1.0, min(1.0, _dot(*slopes)))))
        if turn < 0.1 and all(over):
            bar["cuts"] = "opposed"
            bar["short_side_mm"] = round(length - sum(w * math.tan(math.radians(a)) for w, a in zip(over, angles)), 1)
        else:
            bar["cuts"] = "parallel" if turn > 179.9 else f"turned {turn:.0f}°"
    if any(slopes):
        bar["angle_over_mm"] = [width if slope else None for width, slope in zip(over, slopes)]
        # Turning the bar over makes a left-hand cut of a right-hand one only in a symmetric profile.
        if kind == "profile" or None in [w for w, s in zip(over, slopes) if s] or bar.get("cuts", "").startswith("turned"):
            bar["left_and_right_differ"] = True
    return bar


def end_angles(bar: dict[str, Any]) -> str:
    """The ends as one cell of a list: ``45° over 60 / 0°``."""
    over = bar.get("angle_over_mm") or [None, None]
    text = " / ".join(f"{angle:g}°" + (f" over {width:g}" if width else "")
                      for angle, width in zip(bar["ends_off_square_deg"], over))
    return ", ".join(filter(None, [text, bar.get("cuts"), "left and right differ" if bar.get("left_and_right_differ") else ""]))


def saw_line(bar: dict[str, Any]) -> str:
    """Profile, length and angles for the parts table of a drawing."""
    angles = [f"{a:g}°" for a in bar["ends_off_square_deg"]]
    return f"{bar['profile']}, L={bar['length_mm']:g}" + (f", {'/'.join(angles)}" if any(bar["ends_off_square_deg"]) else "")


def _axis(flats: list[tuple], rounds: list[dict]) -> tuple[float, ...] | None:
    """The direction most of the surface runs along."""
    directions: list[tuple[float, ...]] = []
    for _, normal in sorted(flats, key=lambda item: -item[0]["area"]):
        if all(_cross(normal, other) for other in directions):
            directions.append(normal)
    axes = [_cross(a, b) for a, b in combinations(directions[:6], 2)] + [_unit(f["axis"]) for f in rounds]

    def area(axis) -> float:
        return (sum(f["area"] for f, n in flats if abs(_dot(n, axis)) < PARALLEL)
                + sum(f["area"] for f in rounds if abs(_dot(f["axis"], axis)) > 1 - PARALLEL))

    return max(filter(None, axes), key=area, default=None)


def _along(box: list[float], axis) -> bool:
    """A box only tells the size of each step, which is enough for a line known to lie on a side of the bar."""
    size = math.dist(box[:3], box[3:])
    return size > 0.01 and all(abs((box[i + 3] - box[i]) / size - abs(axis[i])) < PARALLEL for i in range(3))


def _inside(box: list[float], outer: list[float]) -> bool:
    return all(box[i] >= outer[i] - 0.01 and box[i + 3] <= outer[i + 3] + 0.01 for i in range(3))


def _flat_sided(sides: list[tuple], axis) -> tuple[str, str, list[tuple]] | None:
    across = sides[0][0]
    ways = (across, _cross(axis, across))
    planes = [sorted((_dot(_middle(lines[0]), way), _dot(n, way) > 0) for n, lines in sides
                     if abs(_dot(n, way)) > 1 - PARALLEL) for way in ways]
    if min(map(len, planes)) < 2 or sum(map(len, planes)) != len(sides):
        return None
    reach = [(way, round(p[-1][0] - p[0][0], 2)) for way, p in zip(ways, planes)]
    size = " x ".join(f"{width:g}" for width in sorted((width for _, width in reach), reverse=True))
    if all([out for _, out in p] == [False, True, False, True] for p in planes):
        walls = [p[i + 1][0] - p[i][0] for p in planes for i in (0, 2)]
        if max(walls) - min(walls) < 0.02:
            return "tube", f"{size} x {round(walls[0], 2):g}", reach
    return ("solid" if len(sides) == 4 else "profile"), size, reach
