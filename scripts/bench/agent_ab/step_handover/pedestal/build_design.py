"""Build the tapered pedestal in mm with build123d 0.10.0."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import build123d as b


def build():
    """Cut two opposed tapered flats, leaving the full foot and cap."""
    foot = b.Pos(Z=5) * b.Cylinder(36, 10)
    post = b.Pos(Z=55) * b.Cylinder(20, 90)
    profile = b.Plane.YZ * b.Polygon((15, 10), (25, 10), (25, 92), (8, 92), align=None)
    tool = b.extrude(profile, amount=25, both=True)
    return (foot + post) - tool - b.mirror(tool, about=b.Plane.XZ)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New STEP path")
    path = parser.parse_args().output
    if path.exists():
        parser.error(f"Output already exists: {path}")
    with TemporaryDirectory(dir=path.parent) as tmp:
        step = Path(tmp) / "part.step"
        if not b.export_step(build(), str(step)):
            raise RuntimeError("STEP export failed")
        with path.open("xb") as out:
            out.write(step.read_bytes())
