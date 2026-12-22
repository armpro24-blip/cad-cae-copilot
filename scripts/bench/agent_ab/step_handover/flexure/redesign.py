"""Generate both Al6061-T6 flexure revisions in the working directory."""
from math import sqrt
from pathlib import Path

import cadquery as cq


def build(step: Path) -> None:
    """Export a symmetric 4 mm plate with the original bond and load faces (mm)."""
    # R5 shoulder runs out on the 32 mm base, tangent to the 25 mm web.
    shoulder_end = 20 + sqrt(5**2 - (12.5 + 5 - 16)**2)
    # Equal opposing arcs shift each side 2.5 mm over 60 mm, tangent at midspan.
    radius = (30**2 + 1.25**2) / (2 * 1.25)
    part = (cq.Workplane("XZ").moveTo(-16, 0).lineTo(16, 0)
            .lineTo(16, 20).radiusArc((12.5, shoulder_end), 5)
            .lineTo(12.5, 60).radiusArc((11.25, 90), -radius)
            .radiusArc((10, 120), radius).lineTo(10, 140)
            .lineTo(-10, 140).lineTo(-10, 120)
            .radiusArc((-11.25, 90), radius).radiusArc((-12.5, 60), -radius)
            .lineTo(-12.5, shoulder_end).radiusArc((-16, 20), 5)
            .lineTo(-16, 0).close().extrude(2, both=True))
    assert part.val().isValid()
    cq.exporters.export(part, str(step))


def build_tapered(step: Path, shoulder_radius: float = 13) -> None:
    """Blend the 32 mm base into a 22 mm web and taper to the 20 mm end."""
    shoulder_end = 12 + sqrt(shoulder_radius**2 - (shoulder_radius - 5)**2)
    # One shallow circular taper per side, tangent to the web at z=45.
    taper_radius = ((140 - 45)**2 + 1) / 2
    part = (cq.Workplane("XZ").moveTo(-16, 0).lineTo(16, 0)
            .lineTo(16, 12).radiusArc((11, shoulder_end), shoulder_radius)
            .lineTo(11, 45).radiusArc((10, 140), -taper_radius)
            .lineTo(-10, 140).radiusArc((-11, 45), -taper_radius)
            .lineTo(-11, shoulder_end).radiusArc((-16, 12), shoulder_radius)
            .lineTo(-16, 0).close().extrude(2, both=True))
    assert part.val().isValid()
    cq.exporters.export(part, str(step))


if __name__ == "__main__":
    build(Path("edited.step"))
    build_tapered(Path("tapered.step"))
