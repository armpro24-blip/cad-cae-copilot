"""Does a part made for another part touch it, collide with it, and meet its holes?"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

TOUCH_MM = 0.01
ALIGNED_MM = 0.1
FACING_MM = 10.0
COLLISION_MM3 = 0.1  # below it lies the rounding of two faces in contact
MAX_ROWS = 40


def check_fit(part_step: bytes, other_step: bytes, part_bodies: list[dict] | None = None,
              other_bodies: list[dict] | None = None, *, timeout: float = 90) -> dict[str, Any]:
    """Compare both files where they stand. ``*_bodies`` are the topology solids, in file order;
    ``chosen: False`` leaves one out."""
    from .cad_generation import _resource_limits_from_env
    from .process_limits import MemoryCapExceeded, run_limited

    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / name for name in ("part.step", "other.step")]
        for path, content in zip(paths, (part_step, other_step)):
            path.write_bytes(content)
        request = Path(tmp) / "request.json"
        request.write_text(json.dumps([[str(path) for path in paths], [part_bodies, other_bodies]]), encoding="utf-8")
        try:
            run = run_limited([sys.executable, "-I", str(Path(__file__).resolve()), str(request)], text=True, timeout=timeout,
                              memory_mb=_resource_limits_from_env(timeout).max_memory_mb, label="Fit check",
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ))
        except (MemoryCapExceeded, subprocess.TimeoutExpired) as exc:
            return {"verdict": "unknown", "reason": f"The fit check did not finish: {exc}"[:300]}
    if run.returncode:
        return {"verdict": "unknown", "reason": (run.stderr or "The fit check failed.").strip()[-300:]}
    return json.loads(run.stdout.strip().splitlines()[-1])


def problems(fit: dict[str, Any]) -> list[str]:
    """What stops the part from being mounted, in words."""
    if fit["verdict"] == "unknown":
        return [f"fit not checked: {fit['reason']}"]
    found = [f"{row['part']} cuts {row['volume_mm3']} mm3 into {row['other']}" for row in fit["overlaps"]]
    if fit["verdict"] == "does_not_touch":
        seat = next(iter(fit.get("nearest_facing_flats", [])), None)
        found.append(f"{fit['nearest']['part']} does not touch {fit['nearest']['other']}, gap {fit['nearest']['gap_mm']} mm"
                     + (f"; the nearest flat seat is {seat['other']}, {seat['gap_mm']} mm away along {seat['direction']}" if seat else ""))
    found += [f"hole {row['diameter_mm']} mm at {row['centre_mm']} is {row['meets']['offset_mm']} mm off the "
              f"{row['meets']['is']} of {row['meets']['other']}" for row in fit["misaligned_holes"]]
    return found


def _solids(path: str, bodies: list[dict] | None) -> list[tuple[str, Any]]:
    from build123d import import_step

    solids = [(f"body_{i:03d}", solid) for i, solid in enumerate(import_step(path).solids(), start=1)]
    if not solids:
        raise SystemExit("One of the two files has no readable solid.")
    if bodies is None:
        return solids
    if len(bodies) != len(solids) or any(
            not math.isclose(body.get("volume") or 0, solid.volume, rel_tol=1e-3) for body, (_, solid) in zip(bodies, solids)):
        raise SystemExit("The project's list of solids does not match its STEP file. Rebuild or import it again.")
    return [(body.get("name") or body["id"], solid) for body, (_, solid) in zip(bodies, solids) if body.get("chosen", True)]


def _box(shape: Any) -> tuple[float, ...]:
    bounds = shape.bounding_box()
    return (*bounds.min, *bounds.max)


def _box_gap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return math.hypot(*(max(0.0, a[i] - b[i + 3], b[i] - a[i + 3]) for i in range(3)))


def _rounds(solid: Any) -> list[dict[str, Any]]:
    """Complete cylinders, bores and pins alike. Slot ends and rounded corners are not."""
    from build123d import GeomType, Vector
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_REVERSED

    found: list[dict[str, Any]] = []
    for face in solid.faces().filter_by(GeomType.CYLINDER):
        axis, radius = face.axis_of_rotation, face.radius
        surface = BRepAdaptor_Surface(face.wrapped, True)
        foot = axis.position - axis.direction * axis.position.dot(axis.direction)
        along = [vertex.to_tuple() for vertex in face.vertices()] or [tuple(face.center())]
        heights = [Vector(*point).dot(axis.direction) for point in along]
        turn = surface.LastUParameter() - surface.FirstUParameter()
        bore = (face.wrapped.Orientation() == TopAbs_REVERSED) == surface.Cylinder().Position().Direct()
        for item in found:
            facing = item["direction"].dot(axis.direction)
            if (abs(item["radius"] - radius) < 1e-4 and item["bore"] == bore and abs(facing) > 1 - 1e-9
                    and (item["foot"] - foot).length < 1e-3):
                span = [h * math.copysign(1, facing) for h in heights]
                if min(span) <= item["hi"] + TOUCH_MM and max(span) >= item["lo"] - TOUCH_MM:
                    item.update(lo=min(item["lo"], *span), hi=max(item["hi"], *span), turn=item["turn"] + turn)
                    break
        else:
            found.append({"direction": axis.direction, "foot": foot, "radius": radius, "bore": bore,
                          "lo": min(heights), "hi": max(heights), "turn": turn})
    return [item for item in found if item["turn"] > math.tau * 0.99 and item["hi"] > item["lo"]]


def _flats(solid: Any) -> list[tuple[Any, Any, float, tuple[float, ...]]]:
    from build123d import GeomType

    flats = []
    for face in solid.faces().filter_by(GeomType.PLANE):
        normal = face.normal_at()
        flats.append((face, normal, face.center().dot(normal), _box(face)))
    return flats


def _facing(part: list, other: list) -> list[dict[str, Any]]:
    """Flat faces that look at each other, with the gap between them and the area they share."""
    from build123d import Location

    rows = []
    for name_a, solid_a in part:
        for face, normal, height, box in _flats(solid_a):
            for name_b, solid_b in other:
                if _box_gap(box, _box(solid_b)) > FACING_MM:
                    continue
                for seat, seat_normal, seat_height, seat_box in _flats(solid_b):
                    gap = -seat_height - height
                    if normal.dot(seat_normal) > -0.99999 or not -TOUCH_MM <= gap <= FACING_MM:
                        continue
                    if _box_gap(box, seat_box) > gap + TOUCH_MM:
                        continue
                    shared = face.moved(Location(normal * gap)).intersect(seat)
                    pieces = shared if isinstance(shared, (list, tuple)) else [shared] if shared else []
                    area = sum(piece.area for piece in pieces)
                    if area > 1:
                        rows.append({"part": name_a, "other": name_b, "gap_mm": round(max(gap, 0.0), 3),
                                     "area_mm2": round(area, 1), "direction": [round(v, 3) + 0.0 for v in normal]})
    return rows


def _holes(part: list, other: list) -> list[dict[str, Any]]:
    """For each hole in the part, the nearest hole or pin of the other on a parallel axis."""
    others = [(name, item) for name, solid in other for item in _rounds(solid)]
    rows = []
    for name, solid in part:
        for hole in _rounds(solid):
            if not hole["bore"]:
                continue
            best = None
            for other_name, item in others:
                facing = hole["direction"].dot(item["direction"])
                if abs(facing) < 0.99999:
                    continue
                offset = (hole["foot"] - item["foot"]).length
                lo, hi = sorted(math.copysign(1, facing) * item[end] for end in ("lo", "hi"))
                apart = max(0.0, lo - hole["hi"], hole["lo"] - hi)
                if offset > hole["radius"] or apart > max(FACING_MM, 4 * hole["radius"]):
                    continue
                rank = (round(offset, 2), round(apart, 2), item["radius"])
                if best is None or rank < best[0]:
                    best = (rank, {"other": other_name, "is": "hole" if item["bore"] else "pin",
                                   "diameter_mm": round(2 * item["radius"], 3), "offset_mm": round(offset, 3),
                                   "distance_along_axis_mm": round(apart, 2)})
            centre = hole["foot"] + hole["direction"] * ((hole["lo"] + hole["hi"]) / 2)
            rows.append({"part": name, "diameter_mm": round(2 * hole["radius"], 3),
                         "centre_mm": [round(v, 2) + 0.0 for v in centre], "meets": best and best[1]})
    return rows


def compare(part: list[tuple[str, Any]], other: list[tuple[str, Any]]) -> dict[str, Any]:
    pairs = sorted(((_box_gap(_box(a), _box(b)), i, j) for i, (_, a) in enumerate(part) for j, (_, b) in enumerate(other)))
    nearest, overlaps = None, []
    for box_gap, i, j in pairs:
        if nearest and box_gap > max(nearest["gap_mm"], TOUCH_MM):
            break
        (name_a, a), (name_b, b) = part[i], other[j]
        gap = a.distance_to(b)
        if nearest is None or gap < nearest["gap_mm"]:
            nearest = {"gap_mm": round(gap, 3), "part": name_a, "other": name_b}
        if gap <= TOUCH_MM:
            common = a.intersect(b)
            pieces = common if isinstance(common, (list, tuple)) else [common] if common else []
            volume = sum(piece.volume for piece in pieces)
            if volume > COLLISION_MM3:
                overlaps.append({"part": name_a, "other": name_b, "volume_mm3": round(volume, 2)})
    facing = _facing(part, other)
    contact = [row for row in facing if row["gap_mm"] <= TOUCH_MM]
    near = sorted((row for row in facing if row["gap_mm"] > TOUCH_MM), key=lambda row: (row["gap_mm"], -row["area_mm2"]))
    holes = _holes(part, other)
    touches = nearest is not None and nearest["gap_mm"] <= TOUCH_MM
    result = {
        "verdict": "collides" if overlaps else "touches" if touches else "does_not_touch",
        "nearest": nearest, "overlaps": overlaps[:MAX_ROWS],
        "flat_contact_mm2": round(sum(row["area_mm2"] for row in contact), 1),
        "misaligned_holes": [row for row in holes if row["meets"] and row["meets"]["offset_mm"] > ALIGNED_MM][:MAX_ROWS],
        "aligned_holes": [row for row in holes if row["meets"] and row["meets"]["offset_mm"] <= ALIGNED_MM][:MAX_ROWS],
        "holes_meeting_nothing": [row for row in holes if not row["meets"]][:MAX_ROWS],
        "note": "Both parts are compared where their files place them. Slots and overlaps below 0.1 mm3 are not reported.",
    }
    if not contact and near:
        result["nearest_facing_flats"] = near[:3]
    return result


if __name__ == "__main__":
    files, bodies = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(compare(*(_solids(path, wanted) for path, wanted in zip(files, bodies)))))
