"""CadQuery 2.7.0; python builder.py writes final.step and final.stl in mm."""
from pathlib import Path
import cadquery as cq

RIB_START = 12
TRIM = 66
R = 7


def box(x, y, z, dx, dy, dz):
    return cq.Solid.makeBox(dx, dy, dz, (x, y, z))


def blank():
    """Machined blank, including bores."""
    part = box(0, 0, 0, 120, 84, 10)
    for y in (22, 52):
        part = part.fuse(box(0, y, 10, 120, 10, 30))
    part = part.fuse(box(96, 22, 40, 24, 10, 4))
    for x in (12, 48):
        for y in (10, 74):
            part = part.cut(cq.Solid.makeCylinder(6, 12, (x, y, -1)))
    return part.clean()


def design():
    """Remove rib tails and outer base flanges beyond the mounting zone."""
    part = blank().cut(box(-2, -2, 10, RIB_START + 2, 88, 36))
    trim = (cq.Workplane("XY", origin=(0, 0, -1))
            .moveTo(TRIM, -2).lineTo(TRIM, 22-R)
            .radiusArc((TRIM+R, 22), R)
            .lineTo(122, 22).lineTo(122, -2).close().extrude(48).val())
    return part.cut(trim).cut(trim.mirror("XZ", (0, 42, 0))).clean()


def save(stem):
    """Write STEP before binary STL."""
    part = design()
    part.exportStep(str(Path(stem).with_suffix(".step")))
    if not part.exportStl(str(Path(stem).with_suffix(".stl")), tolerance=0.02,
                          angularTolerance=0.18, relative=False):
        raise RuntimeError("STL export failed")


if __name__ == "__main__":
    save("final")
