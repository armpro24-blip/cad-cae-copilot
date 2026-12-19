"""Export the stock pedestal or its two protected zones in millimetres."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from build123d import Align, Compound, Cylinder, Pos, export_step


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--protected", action="store_true", help="export only the protected zones")
    args = parser.parse_args()
    align = (Align.CENTER, Align.CENTER, Align.MIN)
    base = Cylinder(36, 10, align=align)
    if args.protected:
        cap = Pos(Z=92) * Cylinder(20, 8, align=align)
        shape = Compound([base, cap])
    else:
        shape = base + Pos(Z=10) * Cylinder(20, 90, align=align)

    with TemporaryDirectory(dir=args.output.parent) as tmp:
        step = Path(tmp) / "part.step"
        export_step(shape, step)
        try:
            with args.output.open("xb") as out:
                out.write(step.read_bytes())
        except FileExistsError:
            parser.error(f"refusing to overwrite {args.output}")


if __name__ == "__main__":
    main()
