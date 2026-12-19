"""Build the vented pedestal (mm) with build123d."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from build123d import Align, Cone, Cylinder, Pos, Rot, export_step


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    target = parser.parse_args().output
    align = (Align.CENTER, Align.CENTER, Align.MIN)
    stock = Cylinder(36, 10, align=align) + Pos(Z=10) * Cylinder(20, 90, align=align)
    core = Pos(Z=10) * Cone(8.5, 15.5, 82, align=align)
    vent = Pos(Z=84) * Rot(Z=45) * Rot(Y=90) * Cylinder(2.5, 24, align=align)
    part = stock - (core + vent)
    with TemporaryDirectory(dir=target.parent) as tmp:
        step = Path(tmp) / "dual.step"
        export_step(part, step)
        try:
            with target.open("xb") as out:
                out.write(step.read_bytes())
        except FileExistsError:
            parser.error(f"refusing to overwrite {target}")


if __name__ == "__main__":
    main()
