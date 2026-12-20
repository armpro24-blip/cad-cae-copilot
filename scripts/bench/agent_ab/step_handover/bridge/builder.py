"""Run with Python and CadQuery 2.7 in an empty output directory (mm)."""
from pathlib import Path
import cadquery as cq

# (X center, Z center, overall length, angle from X toward Z, depth per side)
SLOTS = [(8, 25, 38, 90, 6.7), (112, 25, 38, 90, 6.7), (60, 38, 84, 0, 4)]
DIAMETER = 10

def stock():
    """Extrude the complete XZ outline toward +Y."""
    profile = [(0, 0), (16, 0), (16, 28), (104, 28), (104, 0), (120, 0),
               (120, 48), (72, 48), (72, 53), (48, 53), (48, 48), (0, 48)]
    return cq.Workplane("XZ").polyline(profile).close().extrude(-24)

def first():
    """Cut paired open pockets with a straight D10 mill."""
    part = stock()
    for x, z, length, angle, depth in SLOTS:
        for y, distance in [(0, -depth), (24, depth)]:
            pocket = (cq.Workplane("XZ", origin=(x, y, z))
                      .slot2D(length, DIAMETER, angle).extrude(distance))
            part = part.cut(pocket)
    return part.val()

def final():
    """Cut 12 mm wide end channels and 14 mm high side channels."""
    part = stock()
    for x in (0, 115):
        part = part.cut(cq.Solid.makeBox(5, 12, 42, (x, 6, 6)))
    for y in (0, 21):
        part = part.cut(cq.Solid.makeBox(120, 3, 14, (0, y, 31)))
    return part.val()

if __name__ == "__main__":
    if Path("first.step").exists() or Path("final.step").exists():
        raise FileExistsError("Use a fresh output directory")
    first().exportStep("first.step")
    final().exportStep("final.step")
