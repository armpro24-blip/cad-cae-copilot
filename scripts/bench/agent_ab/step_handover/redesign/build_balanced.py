"""Build the balanced plate from demo t8.step. Units: mm. Requires build123d."""
import argparse
from pathlib import Path
import build123d as b


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("output must differ from source")
    part = b.import_step(str(args.source))

    # Two open cuts at z=2..6 preserve the 6 mm web and the hole boss.
    boss = b.Pos(75, 20, 4) * b.Cylinder(9, 10)
    for y in (8, 32):
        pocket = b.Pos(60, y, 4) * b.Box(110, 18, 4)
        part = part - (pocket - boss)

    # Narrow the flanges to 10 mm at the loaded pad.
    wedge = b.Polygon((80, 0), (115, 15), (115, -1), (80, -1), align=None)
    trim = b.extrude(wedge, amount=10, dir=(0, 0, 1)).translate((0, 0, -1))
    part = part - trim - b.mirror(trim, about=b.Plane.XZ.offset(-20))
    if not b.export_step(part, str(args.output)):
        raise RuntimeError("STEP export failed")


if __name__ == "__main__":
    main()
