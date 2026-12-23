"""Check a 6 mm to 8 mm through-bore edit against the original STEP solid."""

import argparse
import json
from math import isclose, pi
from pathlib import Path

from build123d import Compound, GeomType, Plane, Solid, Vector, import_step

LENGTH_TOL = 1e-5  # mm
VOLUME_TOL = 1e-3  # mm^3


def _check_volume(label, actual, expected=0):
    if not isclose(actual, expected, abs_tol=VOLUME_TOL, rel_tol=0):
        raise ValueError(f"{label}: {actual:.9g} mm^3, expected {expected:.9g}")


def _load(path):
    shape = import_step(path)
    while isinstance(shape, Compound) and len(parts := list(shape)) == 1:
        shape = parts[0]
    if not isinstance(shape, Solid) or not shape.is_valid:
        raise ValueError(f"{path}: expected one valid solid")
    return Compound([shape])  # Keep empty and multi-solid cut results as compounds.


def _check_wall(part, center, direction, depth, diameter):
    # Allow the cylindrical wall to be split across multiple faces.
    walls = []
    for face in part.faces():
        if face.geom_type != GeomType.CYLINDER:
            continue
        axis = face.axis_of_rotation
        if (
            abs(2 * face.radius - diameter) <= LENGTH_TOL
            and direction.cross(axis.direction).length <= 1e-7
            and (axis.position - center).cross(direction).length <= LENGTH_TOL
        ):
            walls.append(face)
    heights = [(v.center() - center).dot(direction) for f in walls for v in f.vertices()]
    if not (
        heights
        and abs(min(heights)) <= LENGTH_TOL
        and abs(max(heights) - depth) <= LENGTH_TOL
        and isclose(sum(f.area for f in walls), pi * diameter * depth, abs_tol=1e-4)
    ):
        raise ValueError(f"expected a {diameter} mm through bore at {center}, depth {depth}")


def _difference(left, right):
    result = left.cut(right)
    if not result.is_valid:
        raise ValueError("invalid BRep difference")
    return sum(abs(s.volume) for s in result.solids())


def _check(ref, source, edited):
    original, candidate = _load(source), _load(edited)
    _check_volume("source", original.volume, ref["volume"])
    depth = ref["thickness"]
    direction = Vector(ref["direction_global"]).normalized()
    tools = []
    for point in ref["centers_global"]:
        center = Vector(point)
        _check_wall(original, center, direction, depth, ref["diameter"])
        _check_wall(candidate, center, direction, depth, 8)
        plane = Plane(origin=center - direction, z_dir=direction)
        tools.append(Solid.make_cylinder(4, depth + 2, plane))

    nominal = original.cut(*tools)
    if not nominal.is_valid or len(nominal.solids()) != 1:
        raise ValueError("invalid nominal cut")
    removed = len(tools) * pi * (8**2 - ref["diameter"]**2) * depth / 4
    _check_volume("net removed", original.volume - candidate.volume, removed)
    _check_volume("removed", _difference(original, candidate), removed)
    _check_volume("added", _difference(candidate, original))
    _check_volume("missing from edit", _difference(nominal, candidate))
    _check_volume("excess in edit", _difference(candidate, nominal))
    print(f"PASS: {len(tools)} through bores, removed {removed:.6f} mm^3")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["first", "second"])
    parser.add_argument("source", type=Path)
    parser.add_argument("edited", type=Path)
    parser.add_argument("--reference", type=Path, default=Path(__file__).with_name("reference.json"))
    args = parser.parse_args()
    try:
        _check(json.loads(args.reference.read_text(encoding="utf-8"))[args.case], args.source, args.edited)
    except Exception as error:
        parser.exit(1, f"FAIL: {error}\n")
