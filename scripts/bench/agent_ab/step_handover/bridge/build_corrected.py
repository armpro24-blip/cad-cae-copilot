"""Build the corrected frame in mm with CadQuery 2.7."""
from pathlib import Path
import cadquery as cq


def stock():
    """Extrude the complete bridge outline in +Y."""
    profile = [(0, 0), (16, 0), (16, 28), (104, 28), (104, 0), (120, 0),
               (120, 48), (72, 48), (72, 53), (48, 53), (48, 48), (0, 48)]
    return cq.Workplane("XZ").polyline(profile).close().extrude(-24).val()


def build():
    """Open the end cuts across Y so a flat mill can reach the foot ledges."""
    part = stock()
    for x in (0, 118.5):
        part = part.cut(cq.Solid.makeBox(1.5, 24, 42, (x, 0, 6)))
    for y in (0, 21):
        part = part.cut(cq.Solid.makeBox(120, 3, 14, (0, y, 31)))
    return part


if __name__ == "__main__":
    if Path("corrected.step").exists():
        raise FileExistsError("Use a fresh output directory")
    build().exportStep("corrected.step")
