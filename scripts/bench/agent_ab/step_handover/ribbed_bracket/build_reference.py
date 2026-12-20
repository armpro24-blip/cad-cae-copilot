"""Build the two reference STEP files beside this script (mm)."""
from pathlib import Path
import math
import build123d as b

BORES = [(x, y) for x in (12, 48) for y in (10, 74)]
PAD_VOLUME = 24 * 10 * 4
PROTECTED = PAD_VOLUME + 4 * math.pi * (9**2 - 6**2) * 10
STOCK = 120 * 84 * 10 + 2 * 120 * 10 * 30 + PAD_VOLUME - 4 * math.pi * 6**2 * 10


def main():
    corner = (b.Align.MIN,) * 3
    stock = b.Box(120, 84, 10, align=corner)
    for y in (22, 52):
        stock += b.Pos(0, y, 10) * b.Box(120, 10, 30, align=corner)
    pad = b.Pos(96, 22, 40) * b.Box(24, 10, 4, align=corner)
    stock += pad
    protected = [pad]
    for x, y in BORES:
        center = b.Pos(x, y, 5)
        bore = center * b.Cylinder(6, 10)
        stock -= bore
        protected.append(center * b.Cylinder(9, 10) - bore)
    for name, shape, expected in [
        ("stock.step", stock, STOCK),
        ("protected.step", b.Compound(children=protected), PROTECTED),
    ]:
        path = Path(__file__).with_name(name)
        if path.exists():
            raise FileExistsError(path)
        if not shape.is_valid or abs(shape.volume - expected) > 1e-6:
            raise ValueError(name)
        if not b.export_step(shape, path):
            raise RuntimeError(name)


if __name__ == "__main__":
    main()
