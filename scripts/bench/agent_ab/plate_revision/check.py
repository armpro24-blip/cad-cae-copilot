"""Read-only STEP acceptance for plate_revision. Pass any subset of A/B/R/D/E.step."""

import argparse
from math import cos, pi, sin
from pathlib import Path

from build123d import Axis, Box, Cylinder, Pos, fillet, import_step

LENGTH_TOL = 1e-5  # mm
VOLUME_TOL = 1e-3  # mm^3


def reference(case: str):
    """Build the nominal solid and independently calculate its volume in mm^3."""
    if case in ("A", "B", "R"):
        width, radius = (120, 3) if case == "B" else (100, 0)
        height = 8
        part = Box(width, 60, height)
        if radius:
            part = fillet(part.edges().filter_by(Axis.Z), radius)
        x = width / 2 - 10
        holes = [(i, j) for i in (-x, x) for j in (-20, 20)]
        area = width * 60 - (4 - pi) * radius**2
    else:
        pitch = 27 if case == "D" else 29
        height = 10
        part = Cylinder(40, height) - Cylinder(10, height + 2)
        holes = [(pitch * cos(i * pi / 3), pitch * sin(i * pi / 3)) for i in range(6)]
        area = pi * (40**2 - 10**2)

    bore = Cylinder(3, height + 2)
    nominal = part.cut(*(Pos(x, y) * bore for x, y in holes))
    return nominal, (area - len(holes) * pi * 3**2) * height


def check(path: Path) -> list[str]:
    """Compare B-reps in both directions so equal-volume feature moves cannot pass."""
    case = path.stem.upper()
    if case not in ("A", "B", "R", "D", "E") or path.suffix.lower() not in (".step", ".stp"):
        return ["expected A, B, R, D or E with .step or .stp extension"]
    actual = import_step(path)
    if not actual.is_valid or len(actual.solids()) != 1:
        return ["expected one valid solid"]

    nominal, volume = reference(case)
    box = actual.bounding_box()
    errors = []
    for axis, measured, expected in zip("XYZ", box.size, nominal.bounding_box().size):
        if abs(measured - expected) > LENGTH_TOL:
            errors.append(f"{axis} span {measured:g} mm, expected {expected:g}")
    center = box.center()
    if max(abs(center.X), abs(center.Y)) > LENGTH_TOL:
        errors.append(f"expected XY center (0, 0), got ({center.X:g}, {center.Y:g}) mm")
    if abs(actual.volume - volume) > VOLUME_TOL:
        errors.append(f"volume {actual.volume:.6f} mm^3, expected {volume:.6f}")
    if not errors:
        nominal = Pos(Z=center.Z) * nominal
        for label, remainder in (("missing", nominal.cut(actual)), ("extra", actual.cut(nominal))):
            if not remainder.is_valid or abs(remainder.volume) > VOLUME_TOL:
                errors.append(f"{label} material: {remainder.volume:.6f} mm^3 (check bores and outline)")
    return errors


def main() -> int:
    """Check all supplied files, including those after a failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    failed = False
    for path in parser.parse_args().files:
        try:
            errors = check(path)
        except Exception as exc:
            errors = [f"{type(exc).__name__}: {exc}"]
        print(f"{path}: " + ("FAIL: " + "; ".join(errors) if errors else "PASS"))
        failed |= bool(errors)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
