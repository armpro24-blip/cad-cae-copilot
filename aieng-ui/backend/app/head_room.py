"""Screw holes of a part whose own walls leave no room for the screw head or the nut."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

MAX_HOLES = 300
_ABOVE = 1.5  # mm over the face, where a fillet at the foot of a wall no longer counts
# Clearance holes, fine and medium (ISO 273), and the head of a socket screw (ISO 4762). A nut needs as much or more.
_HEADS = {"M3": ((3.2, 3.4), 5.5), "M4": ((4.3, 4.5), 7), "M5": ((5.3, 5.5), 8.5), "M6": ((6.4, 6.6), 10), "M8": ((8.4, 9), 13),
          "M10": ((10.5, 11), 16), "M12": ((13, 13.5), 18), "M16": ((17, 17.5), 24), "M20": ((21, 22), 30)}


def tight_holes(shape: Any, other_diameters: list[float] = ()) -> list[dict[str, Any]]:
    """Each such hole size with its places. ``other_diameters`` are holes for no screw head, such as tapped ones."""
    from build123d import GeomType
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    found, seen = defaultdict(list), 0
    for solid in shape.solids():
        classifier = BRepClass3d_SolidClassifier(solid.wrapped)

        def solid_at(p) -> bool:
            classifier.Perform(gp_Pnt(p.X, p.Y, p.Z), 1e-6)
            return classifier.State() == TopAbs_IN

        for face in solid.faces().filter_by(GeomType.PLANE):
            rims = defaultdict(list)  # a wall that the hole cuts into interrupts the rim
            for edge in face.edges().filter_by(GeomType.CIRCLE):
                rims[round(edge.radius, 2), tuple(round(c, 2) for c in edge.arc_center)].append(edge)
            for edges in rims.values():
                r, middle = edges[0].radius, edges[0].arc_center
                if sum(e.length for e in edges) < math.pi * r:
                    continue
                size = next((name for name, (holes, _) in _HEADS.items() if any(abs(2 * r - d) < 0.03 for d in holes)), None)
                if not size or any(abs(2 * r - d) < 0.03 for d in other_diameters):
                    continue
                seen += 1
                if seen > MAX_HOLES:
                    return []
                head, up = _HEADS[size][1] / 2, face.normal_at(edges[0].position_at(0.5))
                across = edges[0].position_at(0.5) - middle
                across = across / across.length
                if solid_at(middle + across * (r - 0.1) - up * 0.1) or not solid_at(middle + across * (r + 0.1) - up * 0.1):
                    continue  # a pin, not a hole
                beside = up.cross(across)
                for i in range(48):
                    out = (r + head) / 2 if i % 2 else head - 0.1
                    turn = math.tau * i / 48
                    p = middle + up * _ABOVE + (across * math.cos(turn) + beside * math.sin(turn)) * out
                    if solid_at(p):
                        found[size, round(2 * r, 2), 2 * head].append([round(c, 2) + 0.0 for c in middle])
                        break
    return [{"screw": size, "hole_mm": hole, "head_mm": head, "at_mm": places} for (size, hole, head), places in sorted(found.items())]


def in_words(tight: list[dict[str, Any]]) -> list[str]:
    return [f"No room for an {one['screw']} screw head or nut (Ø{one['head_mm']:g}) at {len(one['at_mm'])} of the Ø{one['hole_mm']:g} holes: the part itself "
            f"is in the way, at {'; '.join('X {:g}, Y {:g}, Z {:g}'.format(*at) for at in one['at_mm'][:4])}. "
            "If a screw goes there, move the holes or the wall beside them; else tell the user." for one in tight]
