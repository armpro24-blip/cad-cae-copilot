"""Rebuild the four relieved faces from pedestal stock.step (mm, build123d 0.10)."""
import argparse
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from build123d import Edge, Face, Rot, Wire, export_step, extrude, import_step


def relief():
    # D10 swept parallel to local Y. The tangent line extrapolates to
    # X21 at Z10 and X12 at Z92; a cutter-radius arc returns under the cap.
    slope = 9 / 82
    norm = math.hypot(1, slope)
    cx = 12 + 5 * (slope + norm)
    start = (21, -25, 10)
    tangent = (cx - 5 / norm, -25, 87 - 5 * slope / norm)
    throat = (cx - 5, -25, 87)
    end = (cx, -25, 92)
    points = [end, (30, -25, 92), (30, -25, 10), start]
    edges = [Edge.make_line(start, tangent),
             Edge.make_three_point_arc(tangent, throat, end)]
    edges.extend(Edge.make_line(a, b) for a, b in zip(points, points[1:]))
    return extrude(Face(Wire(edges)), amount=50, dir=(0, 1, 0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    part = import_step(str(args.stock))
    cut = relief()
    for angle in range(45, 360, 90):
        part = part - Rot(Z=angle) * cut
    if not part.is_valid or len(part.solids()) != 1:
        raise ValueError("invalid result")
    with TemporaryDirectory(dir=args.output.parent) as tmp:
        step = Path(tmp) / "cnc.step"
        export_step(part, str(step))
        try:
            with args.output.open("xb") as out:
                out.write(step.read_bytes())
        except FileExistsError:
            parser.error(f"refusing to overwrite {args.output}")


if __name__ == "__main__":
    main()
