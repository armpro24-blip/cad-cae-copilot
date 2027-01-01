"""Where welds can go between the parts of a weldment, and how long they are.

Two parts that touch on flat faces share a contact. Along its outer border, one part usually goes on beyond the other:
that corner takes a fillet weld. Where both end flush, as in a mitre, the weld is a butt weld. A joint with both kinds,
such as a rail on a leg of the same width, is one fillet weld with a flush part. A border inside a tube, or one that a
third part covers, takes none. Runs inside the drawing subprocess.
"""
from __future__ import annotations

from dataclasses import dataclass

NEAR = 0.1  # mm between two faces that still count as touching
STEP = 0.5  # mm beside the border where the neighbours are looked for


@dataclass
class Seam:
    parts: tuple[int, int]  # places in the list of solids
    kind: str  # "fillet" or "butt"
    length: float
    flush: float  # mm of it where both parts end flush
    points: list[tuple]  # the middle of each run, fillets first
    around: bool  # along the whole border


def find(solids: list) -> tuple[list[Seam], list[tuple[int, int]]]:
    """The seams of every pair of touching solids, and the pairs that touch only on a curved face."""
    from build123d import GeomType

    boxes = [s.bounding_box() for s in solids]
    flats = [[(f, tuple(f.normal_at()), f.bounding_box()) for f in s.faces().filter_by(GeomType.PLANE)] for s in solids]
    seams, curved = [], []
    for i in range(len(solids)):
        for j in range(i + 1, len(solids)):
            if not _meet(boxes[i], boxes[j]):
                continue
            runs: dict[str, list[tuple[float, tuple]]] = {"fillet": [], "butt": []}
            open_border, touching = 0.0, False
            others = [s for n, s in enumerate(solids) if n not in (i, j) and _meet(boxes[n], boxes[i]) and _meet(boxes[n], boxes[j])]
            for one, normal, box in flats[i]:
                for two, other_normal, other_box in flats[j]:
                    if sum(a * b for a, b in zip(normal, other_normal)) > -0.9999 or not _meet(box, other_box):
                        continue
                    for contact in _shared(one, two, normal):
                        touching = True
                        for edge in contact.outer_wire().edges():
                            kind, at = _kind(edge, contact, normal, solids[i], solids[j], others)
                            if kind:
                                runs[kind].append((edge.length, at))
                            else:
                                open_border += edge.length
            if found := [*sorted(runs["fillet"], reverse=True), *sorted(runs["butt"], reverse=True)]:
                seams.append(Seam((i, j), "fillet" if runs["fillet"] else "butt", sum(length for length, _ in found),
                                  sum(length for length, _ in runs["butt"]), [at for _, at in found], open_border < 0.01))
            if not touching and any(f.geom_type != GeomType.PLANE and f.distance_to(other) < NEAR
                                        for one, other in ((solids[i], solids[j]), (solids[j], solids[i])) for f in one.faces()):
                curved.append((i, j))
    return seams, curved


def _meet(a, b) -> bool:
    return all(lo <= hi + NEAR for lo, hi in zip((*a.min, *b.min), (*b.max, *a.max)))


def _shared(one, two, normal) -> list:
    """The faces that two opposed flat faces have in common."""
    from build123d import Vector

    gap = (two.center() - one.center()).dot(Vector(*normal))
    if abs(gap) > NEAR:
        return []
    common = one & (two.translate(Vector(*normal) * -gap))
    faces = common.faces() if common is not None and hasattr(common, "faces") else [
        face for shape in common or [] for face in shape.faces()]
    return [face for face in faces if face.area > 0.5]


def _kind(edge, contact, normal, one, two, others: list) -> tuple[str | None, tuple]:
    from build123d import Vector

    middle = edge.position_at(0.5)
    out = edge.tangent_at(0.5).cross(Vector(*normal)).normalized()
    if contact.is_inside(middle + out * STEP / 5):
        out = out * -1
    into_two = Vector(*normal)  # the first face looks at the second part
    at_one, at_two = middle + out * STEP - into_two * STEP, middle + out * STEP + into_two * STEP
    goes_on = one.is_inside(at_one, 1e-3), two.is_inside(at_two, 1e-3)
    if all(goes_on) or any(s.is_inside(p, 1e-3) for s in others for p, full in ((at_one, goes_on[0]), (at_two, goes_on[1])) if not full):
        return None, tuple(middle)
    return ("fillet" if any(goes_on) else "butt"), tuple(middle)
