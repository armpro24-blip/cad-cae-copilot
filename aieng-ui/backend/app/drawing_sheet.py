"""One workshop drawing sheet from a STEP file: three views, dimensions, hole callouts, title block.

build123d projects the edges; ezdxf writes real DIMENSION entities and renders the same
document to PDF, so the DXF and the PDF cannot disagree. Model space is 1:1 in mm and the
sheet frame is scaled instead, so a length measured in the DXF is the true length.

Run as a script by ``app.drawings``: geometry projection can be slow, and a killed
subprocess cannot take the server with it.
"""
from __future__ import annotations

import itertools
import json
import math
import re
import sys
import tempfile
import textwrap
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

SHEETS = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594)}
SCALES = (10, 5, 2, 1, 0.5, 0.4, 0.25, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005, 0.002, 0.001)  # ISO 5455, and 1:2.5 and 1:4 before a step down to 1:5
TEXT, ROW, MAX_ROWS = 3.5, 8.0, 8  # paper mm, paper mm, dimensions per view side
FIRST = 8.0  # paper mm from the outline to the first dimension line
TITLE_W, TITLE_H = 180.0, 40.0
FRAME, FRAME_LEFT = 10.0, 20.0
PARTS_ONLY = "holes, radii and shapes of the single parts"
OUTSIDE_ONLY = "everything that is not seen from outside, and the shapes of the single parts"
MAX_CUT = 40  # mm; a thicker plate is hardly cut to shape by laser or waterjet
# ISO 228-1: smallest inside and largest outside diameter in mm, which ISO 7-1 shares at its gauge plane.
PIPE_THREADS = {"1/8": (8.566, 9.728), "1/4": (11.445, 13.157), "3/8": (14.950, 16.662), "1/2": (18.631, 20.955), "3/4": (24.117, 26.441),
                "1": (30.291, 33.249), "1 1/4": (38.952, 41.910), "1 1/2": (44.845, 47.803), "2": (56.656, 59.614)}
MAX_ROUNDS = 40  # cylindrical walls of an assembly that are still sized on its sheet
PART_ROW, BALLOON = 5.5, 4.0  # paper mm: height of a parts-list row, radius of an item number
TAG = 2.5  # paper mm: radius of the number of a size, for the inspection sheet
PART_COLUMNS = (("Item", 11), ("Qty", 11), ("Part", 63), ("Size (mm)", 43), ("Material", 32), ("kg each", 20))
HOLE_COLUMNS = (("Hole", 16), ("View", 16), ("X", 24), ("Y", 24), ("Size (mm)", 100))
SMALLEST = 1.8  # mm; a text that would have to be smaller to fit its field goes into the notes
FONT = "DejaVuSans.ttf"  # ships with matplotlib, so every machine draws the same sheet
CJK_FONTS = ("msyh.ttc", "NotoSansCJK-Regular.ttc", "NotoSansSC-Regular.otf", "simhei.ttf", "PingFang.ttc",
             "wqy-microhei.ttc")
TOL = 1e-3

# name: (viewing direction, up). The horizontal axis is direction x up.
FRONT, TOP = ((0, 1, 0), (0, 0, 1)), ((0, 0, -1), (0, 1, 0))
FROM_LEFT, FROM_RIGHT = ((1, 0, 0), (0, 0, 1)), ((-1, 0, 0), (0, 0, 1))
OPPOSITE = {"front": "VIEW FROM BEHIND", "top": "VIEW FROM BELOW", "side": "VIEW FROM THE OTHER SIDE"}


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _use_bundled_font() -> None:
    import matplotlib
    from ezdxf.fonts import fonts

    if not fonts.font_manager.has_font(FONT):
        fonts.font_manager.scan_folder(Path(matplotlib.get_data_path()) / "fonts" / "ttf")


def _num(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


_inch = False  # set for each sheet by draw()


def _len(mm: float) -> str:
    """A length as the sheet shows it; decimal inches have three places and no zero before the point (ASME Y14.5)."""
    if not _inch:
        return _num(mm)
    text = f"{mm / 25.4:.3f}"
    return text[1:] if text.startswith("0.") else text


@dataclass
class Round:
    """Cylinder or cone patches sharing one axis line; ``lo``/``hi`` run along it."""

    axis: int
    centre: tuple[float, float, float]
    lo: float
    hi: float
    r_lo: float
    r_hi: float
    concave: bool
    turn: float
    mark: tuple[float, float, float]  # a point on the surface
    area: float
    faces: int = 1

    @property
    def complete(self) -> bool:
        # UV bounds still span 360 degrees when a side cut trims the wall.
        slant = math.hypot(self.hi - self.lo, self.r_hi - self.r_lo)
        return math.isclose(self.area, math.pi * (self.r_lo + self.r_hi) * slant, rel_tol=1e-6)

    @property
    def r(self) -> float:
        return max(self.r_lo, self.r_hi)

    @property
    def is_cone(self) -> bool:
        return abs(self.r_lo - self.r_hi) > TOL


@dataclass
class Callout:
    text: str
    points: list[tuple[float, float, float]]
    r: float
    mark: tuple[float, float, float] | None = None  # where an arc is touched; None for full circles
    circle: tuple[tuple[float, float, float], float] | None = None  # bolt circle: centre and radius
    weld: bool | None = None  # a weld symbol; True when it runs all around
    tag: int = 0

    @property
    def lines(self) -> list[str]:
        """The text, a long one in two lines: one 200 mm line halved the scale of a whole sheet."""
        breaks = [m.start() for m in re.finditer(r"(?<=,) | (?=ON %%c)", self.text)] if len(self.text) > 45 and self.weld is None else []
        if not breaks:
            return [self.text]
        at = min(breaks, key=lambda i: abs(2 * i - len(self.text)))
        return [self.text[:at], self.text[at + 1:]]

    @property
    def rise(self) -> float:
        """Paper mm from its line to the next callout's."""
        return len(self.lines) * (TEXT + 3) - 1.5 * (len(self.lines) - 1)


@dataclass(frozen=True)
class Size:
    """A dimension along one model axis, in mm from the low end of the part."""
    lo: float
    hi: float
    tolerance: str = ""
    count: int = 1
    steps: int = 1  # equal steps between the first and the last place of a row

    @property
    def long(self) -> float:
        return round(self.hi - self.lo, 3)

    @property
    def text(self) -> str:
        if self.steps > 1:
            return self.shown.replace("<>", _len(self.long))
        return (f"{self.count}x " if self.count > 1 else "") + _len(self.long) + (f" {self.tolerance}" if self.tolerance else "")

    @property
    def shown(self) -> str:
        """The text of the dimension entity; <> is the length it measures."""
        if self.steps > 1:
            return f"{self.steps}x {_len(self.long / self.steps)} (= <>)"
        return self.text if self.tolerance or self.count > 1 else "<>"


def _in_rows(places: set[float], room: int) -> tuple[set[float], list[Size]]:
    """Equally spaced places become one size each row, from the first to the last, until all sizes fit in ``room``.

    The first place of a row stays among the single places."""
    left, rows = set(places), []
    firsts: set[float] = set()
    while len(left) + len(rows) > room:
        best: list[float] = []
        free = sorted(left - firsts)
        for i, a in enumerate(free):
            for b in free[i + 1:]:
                row = [a, b]
                while (after := next((p for p in free if abs(p - a - len(row) * (row[-1] - a) / (len(row) - 1)) < 0.006), None)) is not None:
                    row.append(after)
                if len(row) > len(best):
                    best = row
        if len(best) < 4:
            break
        left -= set(best[1:])
        firsts.add(best[0])
        rows.append(Size(best[0], best[-1], steps=len(best) - 1))
    return left, rows


@dataclass
class View:
    name: str
    direction: tuple
    up: tuple
    origin: tuple = ()
    x_dims: list[Size] = field(default_factory=list)
    y_dims: list[Size] = field(default_factory=list)
    callouts: list[Callout] = field(default_factory=list)
    holes: list[dict] = field(default_factory=list)  # with a hole table: label, point, r, x, y, size
    corner: tuple = ()  # and the corner that X and Y start from
    rings: list[tuple] = field(default_factory=list)  # with a hole table: the holes on a bolt circle, its centre and radius
    lo: tuple = ()
    hi: tuple = ()
    at: tuple = (0.0, 0.0)
    tags: dict[tuple[str, Size], int] = field(default_factory=dict)  # numbers of the x and y dimensions
    notes: list[str] = field(default_factory=list)
    to_middles: str = ""  # the axis along which the sizes go to the middle of the parts
    first: tuple = (FIRST, FIRST)  # paper mm to the first dimension line below and to the left
    axes: list[tuple] = field(default_factory=list)  # both ends of the axis of a turned part

    @property
    def right(self):
        return _cross(self.direction, self.up)

    @property
    def axis(self) -> int:
        return max(range(3), key=lambda i: abs(self.direction[i]))

    def flat(self, p) -> tuple[float, float]:
        d = [a - b for a, b in zip(p, self.origin)]
        return _dot(d, self.right), _dot(d, self.up)

    def place(self, uv) -> tuple[float, float]:
        return uv[0] - self.lo[0] + self.at[0], uv[1] - self.lo[1] + self.at[1]


def _rounds(shape) -> tuple[list[Round], int]:
    """Axis-parallel cylinders and cones, STEP seams merged; and how many curved faces are neither."""
    from build123d import GeomType
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    patches, skipped = defaultdict(list), 0
    for face in shape.faces():
        if face.geom_type == GeomType.PLANE:
            continue
        if face.geom_type not in (GeomType.CYLINDER, GeomType.CONE):
            skipped += 1
            continue
        surface = BRepAdaptor_Surface(face.wrapped)
        cone = face.geom_type == GeomType.CONE
        body = surface.Cone() if cone else surface.Cylinder()
        line = body.Axis()
        d = (line.Direction().X(), line.Direction().Y(), line.Direction().Z())
        axis = max(range(3), key=lambda i: abs(d[i]))
        if abs(d[axis]) < 1 - 1e-6:
            skipped += 1
            continue
        p = (line.Location().X(), line.Location().Y(), line.Location().Z())
        ends = []
        for v in (surface.FirstVParameter(), surface.LastVParameter()):
            along, radius = v, None
            if cone:
                along = v * math.cos(body.SemiAngle())
                radius = abs(body.RefRadius() + v * math.sin(body.SemiAngle()))
            ends.append((p[axis] + along * d[axis], body.Radius() if radius is None else radius))
        (lo, r_lo), (hi, r_hi) = sorted(ends)
        u = (surface.FirstUParameter() + surface.LastUParameter()) / 2
        v = (surface.FirstVParameter() + surface.LastVParameter()) / 2
        at = surface.Value(u, v)
        at = (at.X(), at.Y(), at.Z())
        normal = face.normal_at(at)
        outward = [0.0 if i == axis else at[i] - p[i] for i in range(3)]
        concave = _dot(outward, (normal.X, normal.Y, normal.Z)) < 0
        centre = tuple(0.0 if i == axis else round(p[i], 4) + 0.0 for i in range(3))
        key = (axis, centre, concave, cone, 0 if cone else round(r_lo, 4))
        patches[key].append([lo, hi, r_lo, r_hi, surface.LastUParameter() - surface.FirstUParameter(), at, face.area])
    found = []
    for (axis, centre, concave, _cone, _r), items in patches.items():
        merged: list[list[float]] = []
        for item in sorted(items, key=lambda i: i[:2]):
            last = merged[-1] if merged else None
            if last and _cone and abs(item[0] - last[0]) < TOL and abs(item[1] - last[1]) < TOL:
                last[4] += item[4]
                last[6] += item[6]
                last[7] += 1
            elif last and not _cone and item[0] <= last[1] + TOL:
                last[1] = max(last[1], item[1])
                last[4] += item[4]
                last[6] += item[6]
                last[7] += 1
            else:
                merged.append([*item, 1])
        found += [Round(axis, centre, a, b, c, e, concave, t, at, area, faces) for a, b, c, e, t, at, area, faces in merged]
    return found, skipped


def _slots(rounds: list[Round]) -> list[tuple[Round, Round]]:
    """The two half-round ends of each slot, such as a keyway."""
    ends = [r for r in rounds if r.concave and not r.is_cone and math.pi * 0.99 <= r.turn <= math.pi * 1.01]
    found = []
    while ends:
        one = ends.pop(0)

        def faces(other: Round) -> bool:
            way = [b - a for a, b in zip(one.centre, other.centre)]
            return (other.axis == one.axis and sum(abs(d) > TOL for d in way) == 1
                    and abs(one.r - other.r) < TOL and min(one.hi, other.hi) > max(one.lo, other.lo)
                    # The floor is level; on a round shaft the mouth of each end may reach another step.
                    and (abs(one.lo - other.lo) < TOL or abs(one.hi - other.hi) < TOL)
                    and all(_dot(way, [0.0 if i == one.axis else (m - c) * sign for i, (m, c) in enumerate(zip(r.mark, r.centre))]) < 0
                            for r, sign in ((one, 1), (other, -1))))

        if other := min(filter(faces, ends), key=lambda r: math.dist(r.centre, one.centre), default=None):
            ends.remove(other)
            found.append((min(one, other, key=lambda r: r.centre), max(one, other, key=lambda r: r.centre)))
    return found


def _shoulder_radii(shape) -> list[tuple[int, tuple, float, float, float, int]]:
    """Fillets running round the outside of a turned part.

    Each is its axis, centre, position along the axis, distance from it, radius and face count.
    """
    from build123d import GeomType
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    patches = defaultdict(list)
    for face in shape.faces():
        if face.geom_type != GeomType.TORUS:
            continue
        surface = BRepAdaptor_Surface(face.wrapped)
        ring = surface.Torus()
        line = ring.Axis()
        d = (line.Direction().X(), line.Direction().Y(), line.Direction().Z())
        axis = max(range(3), key=lambda i: abs(d[i]))
        v0, v1 = surface.FirstVParameter(), surface.LastVParameter()
        if abs(d[axis]) < 1 - 1e-6 or v1 - v0 > math.pi / 2 + 1e-6:
            continue
        p = (ring.Location().X(), ring.Location().Y(), ring.Location().Z())
        at = surface.Value((surface.FirstUParameter() + surface.LastUParameter()) / 2, (v0 + v1) / 2)
        at = (at.X(), at.Y(), at.Z())
        normal = face.normal_at(at)
        outward = [0.0 if i == axis else at[i] - p[i] for i in range(3)]
        if _dot(outward, (normal.X, normal.Y, normal.Z)) <= 0:
            continue  # inside a bore, where no outside view shows it
        centre = tuple(0.0 if i == axis else round(p[i], 4) + 0.0 for i in range(3))
        key = (axis, centre, round(at[axis], 3), round(math.hypot(*outward), 3), round(ring.MinorRadius(), 4))
        patches[key].append(surface.LastUParameter() - surface.FirstUParameter())
    return [(*key, len(turns)) for key, turns in patches.items() if sum(turns) >= math.tau * 0.99]


def _chamfer(cone: Round, rounds: list[Round]) -> str | None:
    """Length and angle of a small outside cone that starts at a dimensioned diameter."""
    long, deep = cone.hi - cone.lo, abs(cone.r_hi - cone.r_lo)
    shafts = [r for r in rounds if not (r.concave or r.is_cone) and r.turn >= math.tau * 0.99
              and (r.axis, r.centre) == (cone.axis, cone.centre)]
    below = any(abs(r.hi - cone.lo) < TOL and abs(r.r - cone.r_lo) < TOL for r in shafts)
    above = any(abs(r.lo - cone.hi) < TOL and abs(r.r - cone.r_hi) < TOL for r in shafts)
    angle = math.degrees(math.atan2(deep, long))
    if cone.concave or cone.turn < math.tau * 0.99 or not (below or above) or max(long, deep) > cone.r / 2:
        return None
    if below and above and angle > 60:  # the flank of a belt groove, not a broken edge
        return None
    return f"{_len(long)} x {_num(angle)}%%d"


def _belt_grooves(rounds: list[Round], low: tuple, ends: tuple[str, ...]) -> tuple[dict[tuple, list[tuple[float, float]]], set[int], list[str]]:
    """V grooves round a pulley or a roller: (axis, centre, text) -> where each bottom lies along and away from the axis.

    Also the ids of their faces, which then need no dimension of their own, and a note for each kind of groove with
    its widths and place. ``ends`` names the low end of each axis."""
    found: dict[tuple, list[tuple[float, float]]] = defaultdict(list)
    used: set[int] = set()
    outside = [r for r in rounds if not r.concave and r.turn >= math.tau * 0.99]
    for down in (r for r in outside if r.is_cone and r.r_lo > r.r_hi):
        up = min((r for r in outside if r.is_cone and (r.axis, r.centre) == (down.axis, down.centre) and r.lo > down.hi - TOL),
                 key=lambda r: r.lo, default=None)
        if not up or max(abs(up.r_lo - down.r_hi), abs(up.r_hi - down.r_lo), abs((up.hi - up.lo) - (down.hi - down.lo))) > TOL:
            continue
        floor = [r for r in outside if not r.is_cone and (r.axis, r.centre) == (down.axis, down.centre)
                 and abs(r.lo - down.hi) < TOL and abs(r.hi - up.lo) < TOL]
        if up.lo - down.hi > TOL and not floor:
            continue
        flare = 2 * math.degrees(math.atan2(down.hi - down.lo, down.r_lo - down.r_hi))
        if flare > 90:  # a shallow neck, not a groove for a belt
            continue
        text = f"{_num(round(flare, 1))}%%d: {_len(up.hi - down.lo)} wide at %%c{_len(2 * down.r_lo)}, " + (
            f"{_len(up.lo - down.hi)} at %%c{_len(2 * down.r_hi)}" if floor else f"sharp at %%c{_len(2 * down.r_hi)}")
        found[down.axis, down.centre, text].append(((down.hi + up.lo) / 2, down.r_hi))
        used |= {id(r) for r in (down, up, *floor)}
    named, notes = {}, []
    for (axis, centre, text), at in found.items():
        places = [_len(along - low[axis]) for along, _ in sorted(at)]
        gaps = {round(b[0] - a[0], 2) for a, b in zip(sorted(at), sorted(at)[1:])}
        even = len(gaps) == 1
        notes.append(f"V groove {text}. {'First middle' if even else 'Middle'} {places[0] if even else ' / '.join(places)} from the {ends[axis]} end.")
        label = f"V GROOVE {text.split(':')[0]}" + (f", {_len(gaps.pop())} APART" if even else "")
        named[axis, centre, label if (axis, centre, label) not in named else f"{label} ({len(notes)})"] = at
    return named, used, notes


def _half_bore(r: Round) -> bool:
    """One side of a split bore, as in a pipe clamp or a bearing cap."""
    return r.concave and not r.is_cone and math.pi * 0.8 < r.turn <= math.pi * 1.01


def _thread(diameter: float, threads: list[dict]) -> str:
    """The thread the user gave for holes drilled at this diameter, as the callout starts."""
    named = next((t["thread"] for t in threads if abs(t["hole_diameter_mm"] - diameter) < 0.01), None)
    return f"{named}, DRILL " if named else ""


def _thread_limits(thread: str) -> tuple[float, float] | None:
    """Smallest sensible drill and the outside diameter of a metric or pipe thread; None for another kind."""
    if metric := re.match(r"M(\d+(?:\.\d+)?)", thread):
        return 0.7 * float(metric[1]), float(metric[1])
    pipe = re.match(r"(?:G|Rp|Rc|R)\s*(\d[ -]\d/\d|\d/\d|\d)", thread)
    minor, major = PIPE_THREADS.get(pipe[1].replace("-", " ") if pipe else "", (0, 0))
    return (minor - 0.8, major) if major else None  # the drill of a taper thread is a little smaller


def _outside_threads(threads: list[dict], rounds: list[Round]) -> dict[float, str]:
    """Threads on the outside of a round length, by its diameter: the thread has the size of the round itself."""
    found = {}
    for wanted in threads:
        d, limits = wanted["hole_diameter_mm"], _thread_limits(wanted["thread"])
        on = {r.concave for r in rounds if not r.is_cone and r.turn > math.pi * 1.01 and abs(2 * r.r - d) < 0.01}
        if False in on and (0.96 < d / limits[1] < 1.02 if limits else True not in on):
            found[round(d, 2)] = wanted["thread"]
    return found


def _fit_applies(fit: dict, diameter: float, concave: bool) -> bool:
    """ISO 286 writes hole classes in capitals (H7) and shaft classes in small letters (k5)."""
    letter = fit["tolerance"][:1]
    return bool(letter) and abs(fit["diameter_mm"] - diameter) < 0.01 and (not letter.isalpha() or letter.isupper() == concave)


def _diameter(diameter: float, concave: bool, fits: list[dict]) -> str:
    """The diameter with the tolerance the user gave for it."""
    text = f"%%c{_len(diameter)}"
    for fit in fits:
        if _fit_applies(fit, diameter, concave):
            text += f" {fit['tolerance']}"
            break
    return text


def _keyway(shape, bore: Round) -> tuple[float, float, list[tuple[int, float]]] | None:
    """Width of the one keyway along a bore, its floor to the far wall of the bore, and where its flat faces lie."""
    from build123d import Face, GeomType, Plane, section

    for share in (0.5, 0.2, 0.8):  # a set screw may cut one of these
        at = list(bore.centre)
        at[bore.axis] = bore.lo + share * (bore.hi - bore.lo)
        cut = section(shape, Plane(origin=tuple(at), z_dir=tuple(int(i == bore.axis) for i in range(3))), clean=False)
        for wire in (w for f in cut.faces() for w in f.inner_wires() if Face(w).is_inside(tuple(at))):
            lines = []
            for edge in wire.edges().filter_by(GeomType.LINE):
                a, b = tuple(edge @ 0), tuple(edge @ 1)
                along = [(q - p) / edge.length for p, q in zip(a, b)]
                away = [p - c for p, c in zip(a, at)]
                out = [d - _dot(away, along) * t for d, t in zip(away, along)]
                lines.append((along, out, [(i, a[i]) for i in range(3) if i != bore.axis and abs(a[i] - b[i]) < TOL]))
            if len(lines) != 3:
                continue
            floor, one, other = sorted(lines, key=lambda line: -math.hypot(*line[1]))
            width = math.dist(one[1], other[1])
            centred = abs(math.hypot(*one[1]) - width / 2) < TOL and abs(math.hypot(*other[1]) - width / 2) < TOL
            if centred and abs(_dot(floor[0], one[0])) < 1e-6 and abs(_dot(one[0], other[0])) > 1 - 1e-6:
                return width, bore.r + math.hypot(*floor[1]), [place for line in lines for place in line[2]]
    return None


def _holes(shape, rounds: list[Round], threads: list[dict] = (), fits: list[dict] = (), from_low: tuple = (True,) * 3,
           keyways: dict[int, tuple] = {}) -> tuple[list[tuple[list[Round], str, int]], int]:
    """Coaxial, touching concave rounds as one hole with its callout text.

    ``from_low`` tells for each axis whether its view looks from the low side; ``keyways`` is what ``_keyway``
    gave for a bore, by the bore's id."""
    from build123d import Compound, Edge, Face, GeomType, Plane, section

    # A planar inner rim is an opening; a whole disk is a blind floor.
    rims = []
    for face in shape.faces():
        if face.geom_type != GeomType.PLANE:
            continue
        inner = face.inner_wires()
        for wire in inner or [face.outer_wire()]:
            edges = wire.edges()
            if not all(e.geom_type == GeomType.CIRCLE for e in edges):
                continue
            radius = edges[0].radius
            if math.isclose(wire.length, math.tau * radius, rel_tol=1e-6) and all(
                abs(e.radius - radius) < TOL and (e.arc_center - edges[0].arc_center).length < TOL for e in edges
            ):
                rims.append((tuple(edges[0].arc_center), radius, bool(inner)))

    lines = defaultdict(list)
    for r in rounds:
        if r.concave:
            lines[r.axis, r.centre].append(r)
    # A recess round a hub shares the axis of the bore in the hub, and both exist at the same height.
    nested = []
    for key, members in lines.items():
        chains: list[list[Round]] = []
        for r in sorted(members, key=lambda r: r.r):
            home = next((c for c in chains if all(r.hi <= o.lo + TOL or r.lo >= o.hi - TOL for o in c)), None)
            if home is None:
                chains.append(home := [])
            home.append(r)
        nested += [(key, chain, i > 0) for i, chain in enumerate(chains)]
    holes, unclear = [], 0
    bounds = shape.bounding_box()
    walls = [(f, tuple(b.min), tuple(b.max)) for f in shape.faces() for b in (f.bounding_box(),)]
    cuts: dict[tuple[int, float], list] = {}  # the gaps in a cut across the part, which the holes of a plate share

    def in_air(ends: list[tuple]) -> bool:
        """No material on a line along an axis whose one end is outside the material."""
        near = [f for f, lo, hi in walls if all(
            lo[i] - TOL <= max(a, b) and hi[i] + TOL >= min(a, b) for i, (a, b) in enumerate(zip(*ends)))]
        return not near or Compound(near).distance_to(Edge.make_line(*ends)) > TOL

    for (axis, centre), members, round_hub in nested:
        if not any(r.turn > math.pi * 1.01 for r in members if not r.is_cone or r.turn >= math.tau * 0.99):
            continue  # ordinary arcs, not bores

        def enclosed(z: float) -> bool:
            if not tuple(bounds.min)[axis] < z < tuple(bounds.max)[axis]:
                return False
            point = list(centre)
            point[axis] = z
            if (axis, round(z, 6)) not in cuts:
                plane = Plane(origin=tuple(point), z_dir=tuple(int(j == axis) for j in range(3)))
                cuts[axis, round(z, 6)] = [Face(w) for f in section(shape, plane, clean=False).faces() for w in f.inner_wires()]
            return any(gap.is_inside(tuple(point)) for gap in cuts[axis, round(z, 6)])

        def clear(a: float, b: float) -> bool:
            """No material on the axis between two places."""
            return in_air([tuple(z if i == axis else c for i, c in enumerate(centre)) for z in (a, b)])

        outside = tuple(bounds.min)[axis] - 1, tuple(bounds.max)[axis] + 1

        def recess(stack: list[Round]) -> tuple[str, int] | None:
            """A round pocket with something standing in it, open to one side."""
            one = stack[0]
            if len(stack) > 1 or one.is_cone or not one.complete:
                return None
            for way, mouth, end in ((-1, one.lo, outside[0]), (1, one.hi, outside[1])):
                beside = [c + (one.r - 10 * TOL if i == (axis + 1) % 3 else 0) for i, c in enumerate(centre)]
                ends = [tuple(z if i == axis else c for i, c in enumerate(beside)) for z in (mouth + way * 10 * TOL, end)]
                if in_air(ends):
                    ring = any(not r.concave and r.complete and (r.axis, r.centre) == (axis, centre) and one.r / 2 < r.r < one.r
                               and r.lo < one.lo + TOL and r.hi > one.hi - TOL for r in rounds)
                    return f"{'GROOVE ' if ring else ''}{_diameter(2 * one.r, True, fits)} x {_len(one.hi - one.lo)} DEEP", way
            return None

        def in_order(stack: list[Round], from_lo: bool) -> str:
            """Every diameter and cone of a stepped bore, from one side to the other."""
            steps = []
            for r in stack if from_lo else stack[::-1]:
                long, near, last = r.hi - r.lo, *((r.r_lo, r.r_hi) if from_lo else (r.r_hi, r.r_lo))
                if not r.is_cone:
                    steps.append(f"{_thread(2 * r.r, threads)}{_diameter(2 * r.r, True, fits)} x {_len(long)}")
                elif last < TOL:
                    steps.append("DRILL TIP")
                elif max(long, abs(near - last)) <= r.r / 4:
                    steps.append(f"{_len(long)} x {_num(math.degrees(math.atan2(abs(near - last), long)))}%%d")
                else:
                    steps.append(f"CONE %%c{_len(2 * near)} TO %%c{_len(2 * last)} x {_len(long)}")
            return ", ".join(steps)

        def through(stack: list[Round]) -> str:
            """A bore one can look through."""
            bores = [r for r in stack if not r.is_cone]
            key = next((keyways[id(r)] for r in bores if id(r) in keyways), None)
            keyed = (f", KEYWAY {_diameter(key[0], True, fits).removeprefix('%%c')}, {_len(key[1])} OVER BORE") if key else ""
            ends = [r for r in stack if r.is_cone]
            same = len(ends) == 2 and ends[0] is stack[0] and ends[1] is stack[-1] and all(
                abs(a - b) < TOL for a, b in ((ends[0].hi - ends[0].lo, ends[1].hi - ends[1].lo),
                                              (ends[0].r_lo, ends[1].r_hi), (ends[0].r_hi, ends[1].r_lo)))
            if len(bores) == 1 and (same and ends[0].r_lo > bores[0].r or not ends):
                chamfers = f", {in_order(ends[:1], True)} BOTH ENDS" if ends else ""
                return f"{_thread(2 * bores[0].r, threads)}{_diameter(2 * bores[0].r, True, fits)} THRU{chamfers}{keyed}"
            return f"FROM THIS SIDE: {in_order(stack, from_low[axis])}{keyed}"

        def into_cross_hole(stack: list[Round]) -> tuple[str, int] | None:
            """A passage drilled from one side until it meets another one, as in a valve block."""
            for way, inward in ((-1, stack), (1, stack[::-1])):
                mouth, face = inward[0], inward[0].lo if way < 0 else inward[0].hi
                end = inward[-1].hi if way < 0 else inward[-1].lo
                tip = [end if i == axis else v for i, v in enumerate(centre)]
                if (any(r.is_cone for r in stack) or any(a.r < b.r + TOL for a, b in zip(inward, inward[1:]))
                        or not any(math.dist(c, [face if i == axis else v for i, v in enumerate(centre)]) < TOL
                                   and abs(radius - mouth.r) < TOL and opened for c, radius, opened in rims)
                        or not clear(face + way, end + way * 10 * TOL) or enclosed(face + way * TOL)
                        or not any(r.concave and r.axis != axis and r.lo - TOL <= tip[r.axis] <= r.hi + TOL
                                   and math.dist([v for i, v in enumerate(tip) if i != r.axis],
                                                 [v for i, v in enumerate(r.centre) if i != r.axis]) <= r.r + TOL for r in rounds)):
                    continue
                sizes = [f"{_thread(2 * r.r, threads)}{_diameter(2 * r.r, True, fits)} x {_len(abs((r.hi if way < 0 else r.lo) - face))} DEEP"
                         for r in inward]
                return f"{', '.join(sizes)} INTO CROSS HOLE", way
            return None

        stacks: list[list[Round]] = []
        for r in sorted(members, key=lambda r: r.lo):
            if stacks and r.lo <= max(m.hi for m in stacks[-1]) + TOL:
                stacks[-1].append(r)
            else:
                stacks.append([r])
        if round_hub:
            for stack in stacks:
                if found := recess(stack):
                    holes.append((stack, *found))
                else:
                    unclear += 1
            continue
        # An enclosed passage between stacks is not evidence that either
        # diameter continues through it. A solid web or open air separates holes.
        interrupted = set()
        for i, (lower, upper) in enumerate(zip(stacks, stacks[1:])):
            if enclosed((max(r.hi for r in lower) + upper[0].lo) / 2):
                interrupted.update((i, i + 1))
        if interrupted:
            # Holes in the walls of a housing. Each is known from the side on which it opens to the outside.
            plain = [len(s) == 1 and not s[0].is_cone and s[0].complete for s in stacks]
            if all(plain) and max(s[0].r for s in stacks) - min(s[0].r for s in stacks) < TOL and clear(*outside):
                one = stacks[0][0]
                holes.append(([s[0] for s in stacks], f"{_thread(2 * one.r, threads)}{_diameter(2 * one.r, True, fits)} THRU "
                              f"{'BOTH' if len(stacks) == 2 else 'ALL'} WALLS", 0))
                continue
            for i in interrupted:
                one, way = stacks[i][0], -1 if i == 0 else 1
                if plain[i] and i in (0, len(stacks) - 1) and clear(*((outside[0], one.hi) if way < 0 else (one.lo, outside[1]))):
                    holes.append((stacks[i], f"{_thread(2 * one.r, threads)}{_diameter(2 * one.r, True, fits)} THRU ONE WALL", way))
                else:
                    unclear += 1
        if (len(stacks) > 1 and not interrupted and not all(r.complete for s in stacks for r in s) and all(len(s) == 1 and not s[0].is_cone for s in stacks)
                and max(s[0].r for s in stacks) - min(s[0].r for s in stacks) < TOL and clear(*outside)):
            # The pin hole of a fork made from a round bar: its ends lie on the round, so no wall is whole.
            one = stacks[0][0]
            holes.append(([s[0] for s in stacks], f"{_thread(2 * one.r, threads)}{_diameter(2 * one.r, True, fits)} THRU "
                          f"{'BOTH' if len(stacks) == 2 else 'ALL'} WALLS", 0))
            continue
        for i, stack in enumerate(stacks):
            if i in interrupted:
                continue
            lo, hi = min(r.lo for r in stack), max(r.hi for r in stack)

            def opening(z: float, radius: float) -> bool | None:
                if radius < TOL:  # drill point
                    return False
                p = list(centre)
                p[axis] = z
                return next((opened for c, rad, opened in rims
                             if abs(rad - radius) < TOL and math.dist(c, p) < TOL), None)

            if any(abs(a.hi - b.lo) > TOL for a, b in zip(stack, stack[1:])):
                unclear += 1
                continue
            bores = [r for r in stack if not r.is_cone]

            def look_through() -> bool:
                return len(stacks) == 1 and bool(bores) and clear(*outside)

            if not all(r.complete for r in stack):
                # Cut by a keyway, a slit or a cross hole, or ending on a round face.
                open_ends = [clear(lo - 0.05, outside[1]), clear(outside[0], hi + 0.05)]
                if look_through():
                    holes.append((stack, through(stack), 0))
                elif len(stack) == len(bores) == 1 and (i == len(stacks) - 1 and open_ends[0] or i == 0 and open_ends[1]):
                    one = bores[0]
                    holes.append((stack, f"{_thread(2 * one.r, threads)}{_diameter(2 * one.r, True, fits)} THRU ONE WALL",
                                  1 if i == len(stacks) - 1 and open_ends[0] else -1))
                elif crossed := into_cross_hole(stack):
                    holes.append((stack, *crossed))
                else:
                    unclear += 1
                continue
            open_lo, open_hi = opening(lo, stack[0].r_lo), opening(hi, stack[-1].r_hi)
            cylinders = sorted((r for r in stack if not r.is_cone), key=lambda r: r.r)
            if not cylinders or None in (open_lo, open_hi) or not (open_lo or open_hi):
                if found := recess(stack):
                    holes.append((stack, *found))
                elif None not in (open_lo, open_hi) and (open_lo or open_hi) and clear(
                        outside[0] if open_lo else lo, outside[1] if open_hi else hi):  # the drafted hole of a casting
                    near = from_low[axis] if open_lo and open_hi else open_lo
                    holes.append((stack, f"FROM {'THIS' if near == from_low[axis] else 'FAR'} SIDE: {in_order(stack, near)}"
                                  + (" THRU" if open_lo and open_hi else " DEEP"), 0))
                else:
                    unclear += 1
                continue
            # A rim inside a pocket is an opening when one can look into it from outside; inside a closed housing it is not.
            seen_lo = not open_lo or not enclosed(lo - TOL) or clear(outside[0], lo)
            seen_hi = not open_hi or not enclosed(hi + TOL) or clear(hi, outside[1])
            if not (seen_lo and seen_hi):
                if open_lo and open_hi and len(stack) == 1 and (seen_lo or seen_hi):
                    one = stack[0]
                    holes.append((stack, f"{_thread(2 * one.r, threads)}{_diameter(2 * one.r, True, fits)} THRU ONE WALL",
                                  1 if seen_hi else -1))
                else:
                    unclear += 1
                continue
            # Only a mouth counterbore/countersink or a blind drill tip
            # has an unambiguous depth in this callout format.
            drill = cylinders[0]

            def supported(r: Round) -> bool:
                if r is drill:
                    return True
                if r is stack[0]:
                    outer, inner, opened = r.r_lo, r.r_hi, open_lo
                elif r is stack[-1]:
                    outer, inner, opened = r.r_hi, r.r_lo, open_hi
                else:
                    return False
                if r.is_cone and abs(inner - drill.r) > TOL:
                    return False
                return outer > drill.r + TOL if opened else outer < TOL

            if not all(map(supported, stack)) or (open_lo and open_hi and len(stack) > 2):
                if look_through():
                    holes.append((stack, through(stack), 0))
                elif open_lo != open_hi:
                    side = "THIS" if open_lo == from_low[axis] else "FAR"
                    holes.append((stack, f"FROM {side} SIDE: {in_order(stack, open_lo)}", 0))
                else:
                    unclear += 1
                continue

            def depth(r: Round) -> float:
                if open_lo and open_hi:
                    return r.hi - r.lo
                return r.hi - lo if open_lo else hi - r.lo

            text = f"{_thread(2 * drill.r, threads)}{_diameter(2 * drill.r, True, fits)} " + (
                "THRU" if open_lo and open_hi else f"x {_len(depth(drill))} DEEP")
            for bore in cylinders[1:]:
                text += f", {_thread(2 * bore.r, threads) or 'CBORE '}{_diameter(2 * bore.r, True, fits)} x {_len(depth(bore))} DEEP"
            for cone in (r for r in stack if r.is_cone and r.r > drill.r + TOL):
                angle = 2 * math.degrees(math.atan2(abs(cone.r_hi - cone.r_lo), cone.hi - cone.lo))
                text += f", CSK %%c{_len(2 * cone.r)} x {_num(angle)}%%d"
            # Which way it opens where that matters: along its axis, against it, or 0 for a plain through hole.
            mouth = 0 if open_lo and open_hi and len(stack) == 1 else (
                1 if (stack[-1].r_hi > drill.r + TOL if open_lo and open_hi else open_hi) else -1)
            holes.append((stack, text, mouth))
    return holes, unclear


def _levels(shape, rounds: list[Round], box, outlined: bool = False) -> tuple[list[dict[float, float]], int]:
    """Per axis: offset from the datum side -> face area, for each flat step. Plus slanted faces."""
    from build123d import GeomType

    levels: list[dict[float, float]] = [{}, {}, {}]
    slanted = sloping = 0
    ends: list[set[float]] = [set(), set(), set()]  # of slanted faces that a view shows as a line
    for face in shape.faces():
        if face.geom_type != GeomType.PLANE:
            continue
        n = face.normal_at()
        n = (n.X, n.Y, n.Z)
        axis = max(range(3), key=lambda i: abs(n[i]))
        if abs(n[axis]) < 1 - 1e-6:
            slanted += 1
            b = face.bounding_box()
            spots = [] if min(map(abs, n)) > 1e-6 else [
                (i, at - box[0][i]) for i in range(3) if abs(n[i]) > 1e-6 for at in (tuple(b.min)[i], tuple(b.max)[i])]
            if spots and all(abs(o - round(o, 1)) < 0.006 for _, o in spots):  # else it ends at a rounding or an angle
                slanted -= 1
                for i, o in spots:
                    ends[i].add(round(o, 3))
                sloping += 1
            continue
        c = face.center()
        c = (c.X, c.Y, c.Z)
        # The floor of a hole is given by the hole's depth.
        rim = [e for e in face.outer_wire().edges()]
        if all(e.geom_type == GeomType.CIRCLE for e in rim) and any(
            r.concave and r.axis == axis and abs(r.r - rim[0].radius) < TOL
            and r.lo - TOL <= c[axis] <= r.hi + TOL
            and all(abs(r.centre[i] - c[i]) < 1e-2 for i in range(3) if i != axis)
            for r in rounds
        ):
            continue
        offset = round(c[axis] - box[0][axis], 3)
        levels[axis][offset] = levels[axis].get(offset, 0.0) + face.area
    if outlined or any(len(spots - levels[i].keys()) > 4 for i, spots in enumerate(ends)):
        return levels, slanted + sloping
    for i, spots in enumerate(ends):  # the places where a slanted face starts and ends define it
        for spot in spots:
            levels[i].setdefault(spot, 0.0)
    return levels, slanted


def _flats_on_shaft(shape, rounds: list[Round], box, axes: set[tuple]) -> list[tuple[int, Size]]:
    """Keyway floors and flats on a thinner step of a shaft: across the flats, or from the round side opposite.

    The depth of a keyway is checked with a micrometer on its own diameter, not from the thickest step."""
    from build123d import GeomType

    places: dict[tuple, set[float]] = defaultdict(set)
    for face in shape.faces() if len({axis for axis, _ in axes}) == 1 else []:
        if face.geom_type != GeomType.PLANE:
            continue
        n, c = tuple(face.normal_at()), tuple(face.center())
        i = max(range(3), key=lambda j: abs(n[j]))
        here = [r for r in rounds if (r.axis, r.centre) in axes and i != r.axis and not r.concave and not r.is_cone
                and r.turn > math.pi and r.lo < c[r.axis] < r.hi and abs(c[i] - r.centre[i]) < r.r]
        if abs(n[i]) < 1 - 1e-6 or not here:
            continue
        r = min(here, key=lambda r: r.r)
        if (c[i] - r.centre[i]) * n[i] > TOL:
            middle = round(r.centre[i] - box[0][i], 3)
            places[i, middle, r.r, round(c[r.axis], 2)].add(round(c[i] - box[0][i] - middle, 3))
    found = set()
    for (i, middle, radius, _), offsets in places.items():
        for o in offsets:
            if -o not in offsets and 2 * radius > box[1][i] - box[0][i] - TOL:
                continue  # one flat on the thickest step: its place from the edge says the same
            other = -o if -o in offsets else -math.copysign(radius, o)
            found.add((i, Size(*(round(middle + x, 3) for x in sorted((o, other))))))
    return sorted(found, key=lambda f: (f[0], f[1].lo, f[1].hi))


def _thread_fits(wanted: dict, callouts: list[str]) -> bool:
    limits = _thread_limits(wanted["thread"])
    return any(f"{wanted['thread']}, DRILL " in text for text in callouts) and (
        limits is None or limits[0] < wanted["hole_diameter_mm"] < limits[1])


def _bolt_circle(points: list[tuple], centres: set[tuple], view: View, square_too: set[tuple], uneven: bool = False
                 ) -> tuple[tuple, float, float | None] | None:
    """Centre, radius and first angle of holes evenly spaced round one of ``centres``.
    With ``uneven``, holes on one circle count too; their first angle is None.

    Four holes round a centre outside ``square_too`` are a square pattern, which a plate gives by its sides.
    """
    n = len(points)
    for c in centres:
        if n < 3 or n == 4 and c not in square_too:
            continue
        at = view.flat(c)
        arms = [(u - at[0], v - at[1]) for u, v in map(view.flat, points)]
        radius = math.hypot(*arms[0])
        turns = sorted(math.degrees(math.atan2(v, u)) % 360 for u, v in arms)
        steps = [(b - a) % 360 for a, b in zip(turns, turns[1:] + turns[:1])]
        if (radius > TOL and all(abs(math.hypot(*arm) - radius) < 1e-2 for arm in arms)
                and all(abs(step - 360 / n) < 0.01 for step in steps)):
            first = turns[0] % (360 / n)
            return c, radius, 0.0 if min(first, 360 / n - first) < 0.01 else first
    if uneven and n > 2:
        for c in centres:
            arms = [math.dist(view.flat(c), view.flat(p)) for p in points]
            if arms[0] > TOL and max(arms) - min(arms) < 1e-2:
                return c, arms[0], None
    return None


def _fill_views(shape, views: list[View], box, threads: list[dict] = (), fits: list[dict] = (),
                outlines: list[tuple] = (), corner: str | None = None, seen_rims: set[tuple] | None = None,
                sheet: dict | None = None) -> list[str]:
    """Put every dimension in one view; return what carries no dimension.

    ``outlines`` are the boxes of an assembly's parts: then only where each part starts and ends is given,
    and holes and radii only while there are few; they belong on the drawings of the parts.
    ``seen_rims`` are the circles these views show; given for a machine, whose inside belongs on other drawings.
    ``sheet`` is the record of a flat pattern on the same page, which says everything about the bends."""
    rounds, freeform = _rounds(shape)
    if seen_rims is not None:
        by = {v.axis: v for v in views}
        rounds = [r for r in rounds if r.turn > math.tau * 0.99 and not r.is_cone
                  and _rim(by[r.axis].name, by[r.axis].flat(r.centre), r.r) in seen_rims]
        places = defaultdict(set)
        for r in rounds:
            places[r.concave, round(r.r, 2)].add(r.centre)
        rounds = [r for r in rounds if r.concave or len(places[False, round(r.r, 2)]) == 1]  # no screw heads
    if sheet:
        thick, radii = sheet["sheet"]["thickness_mm"], {b["inner_radius_mm"] for b in sheet["bends"]}
        rounds = [r for r in rounds if r.hi - r.lo < thick * 1.01 or r.turn > math.pi * 1.01
                  or not any(abs(r.r - bend - t) < 0.01 for bend in radii for t in (0, thick))]
    bare = len(rounds) > MAX_ROUNDS and bool(outlines) and not threads and not fits
    if bare:
        rounds = []
    keyways = {id(r): key for r in rounds if r.concave and not r.is_cone and math.pi * 1.01 < r.turn < math.tau * 0.99
               and (key := _keyway(shape, r))}
    from_low = tuple(next(v.direction[v.axis] > 0 for v in views if v.axis == i) for i in range(3))
    outside = _outside_threads(threads, rounds)
    threads = [t for t in threads if outside.get(round(t["hole_diameter_mm"], 2)) != t["thread"]]
    holes, unclear = _holes(shape, rounds, threads, fits, from_low, keyways)
    drilled = [r.r for stack, *_ in holes for r in stack if not r.is_cone]
    for wanted in threads:
        if not _thread_fits(wanted, [text for _, text, _ in holes]):
            sizes = ", ".join(sorted({_num(2 * r) for r in drilled})) or "none"
            raise ValueError(f"No hole fits {wanted['thread']} at {_num(wanted['hole_diameter_mm'])} mm. Hole diameters here: {sizes}. "
                             "Give the drilled diameter, which is smaller than the thread; for an outside thread, the diameter of the "
                             "round it is cut on, modelled at the size of the thread.")
    slanted_keys = 3 * sum(not flats for *_, flats in keyways.values())  # said in the callout instead
    in_hole = {id(r) for stack, *_ in holes for r in stack}
    sized = [(2 * r.r, r.concave) for r in rounds if not r.is_cone
             and (id(r) in in_hole or _half_bore(r) if r.concave else r.turn > math.pi * 1.01)]
    sized += [(width, True) for width, *_ in keyways.values()]
    slots = _slots(rounds)
    sized += [(2 * one.r, True) for one, _ in slots]
    lengths = []
    for fit in fits:
        if "ra_um" in fit:
            raise ValueError("fits takes diameter_mm and tolerance only. Write a roughness in notes, naming its surface.")
        if fit.get("axis") or not any(_fit_applies(fit, *at) for at in sized):
            if fit.get("axis") or not fit["tolerance"][:1].isalpha():
                lengths.append(fit)
                continue
            listed = {kind: ", ".join(_num(d) for d in sorted({d for d, concave in sized if concave == hole})) or "none"
                      for kind, hole in (("Shaft", False), ("Hole", True))}
            raise ValueError(f"No diameter on this drawing takes {fit['tolerance']} at {_num(fit['diameter_mm'])} mm. "
                             f"Shaft diameters here: {listed['Shaft']}. Hole diameters here: {listed['Hole']}. "
                             "Hole classes are written in capitals (H7), shaft classes in small letters (k5).")
    fits = [fit for fit in fits if fit["tolerance"]]
    levels, slanted = _levels(shape, rounds, box, bool(outlines))
    size = [b - a for a, b in zip(*box)]
    # A round part's own axis is its datum; giving its distance from the edge repeats the radius.
    round_centres = {
        (r.axis, r.centre) for r in rounds
        if not r.concave and r.turn >= 2 * math.pi * 0.99
        and all(abs(2 * r.r - size[i]) < TOL for i in range(3) if i != r.axis)
    }
    rows = 12 if not outlines and any(size[axis] >= 2 * max(s for i, s in enumerate(size) if i != axis) for axis, _ in round_centres) else MAX_ROWS
    flats = [] if outlines else _flats_on_shaft(shape, rounds, box, round_centres)
    toleranced = [_length(fit, [
        {0.0, round(size[i], 3), *levels[i], *(o for axis, s in flats if axis == i for o in (s.lo, s.hi)), *(round(r.centre[i] - box[0][i], 3) for r in rounds if r.axis != i and r.turn > math.pi * 0.99)}
        for i in range(3)], _facing(shape, box)) for fit in lengths]
    slanted = max(0, slanted - slanted_keys)
    if sheet:  # outside sizes only: no second side of the sheet, no end of a bend
        for i, level in enumerate(levels):
            bend = thick + max(radii) + 0.01
            for o in sorted(level):
                if 0 < o < bend or size[i] - bend < o < size[i] - TOL or any(abs(o - thick - other) < 0.01 for other in level):
                    del level[o]
    if outlines:
        levels = [{o: a for o, a in level.items() if any(
            abs(o - (b[i + side] - box[0][i])) < 0.01 for b in outlines for side in (0, 3))} for i, level in enumerate(levels)]
    # The straight sides of a slot follow from its end radius and position.
    for r in rounds:
        if r.concave and math.pi * 0.99 <= r.turn <= math.pi * 1.01:
            for i in (i for i in range(3) if i != r.axis):
                for edge in (r.centre[i] - r.r, r.centre[i] + r.r):
                    levels[i].pop(round(edge - box[0][i], 3), None)
    for *_, sides in keyways.values():
        for i, place in sides:
            levels[i].pop(round(place - box[0][i], 3), None)
    by_axis = {v.axis: v for v in views}
    front, top, side = views
    missing = []

    specs: dict[tuple, list[tuple[Round, str]]] = defaultdict(list)
    if corner:
        _number_holes(holes, views, corner, {(r.axis, r.centre) for r in rounds if r.turn >= math.tau * 0.99}, round_centres)
    for stack, text, mouth in [] if corner else holes:
        text += _far(by_axis[stack[0].axis], mouth)
        specs[stack[0].axis, text].append((min([r for r in stack if not r.is_cone] or stack, key=lambda r: r.r), text))
    cones = 0
    # Seen from the side: text -> where each chamfer or fillet sits along and away from its axis.
    breaks: dict[tuple, list[tuple[float, float]]] = defaultdict(list)
    for axis, centre, along, away, radius, faces in [] if bare or seen_rims is not None else _shoulder_radii(shape):
        breaks[axis, centre, f"R{_len(radius)}"].append((along, away))
        freeform -= faces
    ends = []
    for i in range(3):
        long = front if i != front.axis else side
        ends.append(("left" if long.right[i] > 0 else "right") if abs(long.right[i]) > 0.5 else "lower" if long.up[i] > 0 else "upper")
    belts, in_groove, front.notes = ({}, set(), []) if outlines else _belt_grooves(rounds, box[0], tuple(ends))
    breaks |= belts
    for one, other in slots:
        width = _diameter(2 * one.r, True, fits).removeprefix("%%c")
        specs[one.axis, f"SLOT {width} x {_len(math.dist(one.centre, other.centre) + 2 * one.r)}"].append((one, ""))
    in_slot = {id(r) for pair in slots for r in pair}
    rims = [r for r in rounds if r.faces >= 6 and not r.concave and not r.is_cone]  # the tips and roots of teeth
    teeth = {max((o for o in rims if (o.axis, o.centre) == (r.axis, r.centre)), key=lambda o: o.r).faces for r in rims}
    for r in rounds:
        if id(r) in in_hole | in_slot | in_groove:
            continue
        if r.is_cone:
            if text := _chamfer(r, rounds):
                breaks[r.axis, r.centre, text].append(((r.lo + r.hi) / 2, (r.r_lo + r.r_hi) / 2))
            elif r.complete and not r.concave:
                specs[r.axis, f"CONE %%c{_len(2 * r.r)} TO %%c{_len(2 * min(r.r_lo, r.r_hi))} x {_len(r.hi - r.lo)}"].append((r, ""))
            else:
                cones += 1
        elif r.turn > math.pi * 1.01:
            if not r.concave:
                thread = outside.get(round(2 * r.r, 2))
                specs[r.axis, (f"{thread}, OUTSIDE " if thread else "") + _diameter(2 * r.r, False, fits)].append((r, ""))
        elif r in rims:
            tip = all(r.r >= o.r for o in rims if (o.axis, o.centre) == (r.axis, r.centre))
            specs[r.axis, f"%%c{_len(2 * r.r)}" + (f" OVER {r.faces} TEETH" if tip else "")].append((r, ""))
        elif _half_bore(r) and any(_fit_applies(fit, 2 * r.r, True) for fit in fits):
            specs[r.axis, _diameter(2 * r.r, True, fits)].append((r, ""))
        else:
            specs[r.axis, f"R{_len(r.r)}"].append((r, ""))

    if outlines and not threads and not fits:  # a stack of turned parts: its sizes stand in the parts list
        around: dict[tuple, list[tuple]] = defaultdict(list)
        for key, group in specs.items():
            if len({r.centre for r, _ in group}) == 1:
                around[key[0], group[0][0].centre].append(key)
        for keys in (keys for keys in around.values() if len(keys) > 3):
            widest = max(keys, key=lambda key: max(r.r for r, _ in specs[key]))
            unclear += len(keys) - 1
            for key in keys:
                if key != widest:
                    del specs[key]

    centres: dict[int, set] = defaultdict(set)
    turned = {(r.axis, r.centre): [q for q in rounds if (q.axis, q.centre) == (r.axis, r.centre) and not q.concave and not q.is_cone]
              for r in rounds if (r.axis, r.centre) in round_centres and not outlines}
    for (axis, centre), stack in turned.items():
        ends = [tuple(box[side][axis] if i == axis else c for i, c in enumerate(centre)) for side in (0, 1)]
        for view in views:
            if view.axis != axis:
                view.axes.append(tuple(ends))
        # As on any turning drawing the diameters stand on the long view; the widest stays on the end view.
        widest = max((r.r for r in stack), default=0.0)
        seats = {key: group for key, group in specs.items() if key[0] == axis and all(r in stack and r.r < widest - TOL for r, _ in group)}
        if len(seats) > 1 or seats and belts:
            for key, group in seats.items():
                breaks[axis, centre, key[1]] += [(_seen_at(shape, r, side if axis == front.axis else front), r.r) for r, _ in group]
                del specs[key]
    for (axis, text), group in specs.items():
        view = by_axis[axis]
        points = sorted({r.centre for r, _ in group})
        count = f"{len(group)}x " if len(group) > 1 else ""
        mark = max((r.mark for r, _ in group), key=lambda m: view.flat(m)[1]) if text.startswith(("R", "SLOT")) or _half_bore(group[0][0]) or group[0][0] in rims else None
        round_things = {r.centre for (a, _), g in specs.items() if a == axis for r, _ in g if r.turn >= math.tau * 0.99}
        on = _bolt_circle(points, round_things - set(points), view, {c for a, c in round_centres if a == axis}, seen_rims is not None
                          ) if group[0][0].concave and group[0][0].turn >= math.tau * 0.99 and len(points) == len(group) else None
        if not on and text.startswith("R") and len(points) == len(group) > 4:  # the gaps of a sprocket, the lobes of a knob
            ring = _bolt_circle(points, round_things - set(points), view, set())
            on = ring and (*ring[:2], None)
        if on:
            text += f" ON %%c{_len(2 * on[1])}" + (" BOLT CIRCLE" if on[2] is not None else "") + (f", FIRST AT {_num(on[2])}%%d" if on[2] else "")
        view.callouts.append(Callout(count + text, points, group[0][0].r, mark, on and on[:2]))
        if on:
            continue  # the circle locates them
        # One end of a slot is located like a hole; its length gives the other.
        located = {r.centre for r, _ in group if r.turn >= math.pi * 0.99 and (r.concave or r.turn > math.pi * 1.98)}
        centres[axis] |= {p for p in located if (axis, p) not in round_centres}

    for (axis, centre, text), places in breaks.items():
        view = side if axis == front.axis else front
        out = view.up if abs(view.right[axis]) > 0.5 else view.right
        marks = [tuple(along if i == axis else centre[i] + away * out[i] for i in range(3)) for along, away in places]
        mark = max(marks, key=view.flat)
        count = f"{len(marks)}x " if len(marks) > 1 else ""
        view.callouts.append(Callout(count + text, [mark], 0.0, mark))

    def _home(s: Size, axis: int) -> View:
        """The view that shows both holes round, else the one that gives the lengths."""
        at = [{r.axis for r in rounds if r.axis != axis and r.turn > math.pi * 0.99 and abs(r.centre[axis] - box[0][axis] - end) < 0.006}
              for end in (s.lo, s.hi)]
        both = at[0] & at[1]
        return by_axis[min(both)] if both else front if axis != front.axis else side

    def offsets(view: View, horizontal: bool, flat: bool) -> list[Size]:
        direction = view.right if horizontal else view.up
        axis = max(range(3), key=lambda i: abs(direction[i]))
        given = any(a != axis for a, _ in round_centres)  # the diameter already says it
        wanted = {round(size[axis], 3)} if flat and not given else set()
        spots = {round(p[axis] - box[0][axis], 3) for p in centres[view.axis]}
        steps = {o: a for o, a in levels[axis].items() if TOL < o < size[axis] - TOL} if flat else {}
        across = {s for i, s in flats if i == axis and flat}
        for o in {o for s in across for o in (s.lo, s.hi)}:
            steps.pop(o, None)
        ranked = sorted(spots) + sorted(steps, key=lambda o: -steps[o])
        room = rows - len(wanted)
        kept = list(dict.fromkeys(ranked))
        own = [(s, pairs) for i, s, pairs in toleranced if i == axis and _home(s, axis) is view]
        evenly: list[Size] = []
        if len(kept) > room and not own:
            single, evenly = _in_rows(set(kept), room)
            if outlines and len(single) + len(evenly) > room:
                drilled_at = {round(p[axis] - box[0][axis], 3) for points in centres.values() for p in points}
                middles = {round((b[axis] + b[axis + 3]) / 2 - box[0][axis], 3) for b in outlines
                           if b[axis + 3] - b[axis] < size[axis] / 2} - drilled_at if steps else set()
                for places in (spots | middles, spots):
                    single, evenly = _in_rows(places, room)
                    if fits_here := len(single) + len(evenly) <= room:
                        view.to_middles = "XYZ"[axis] if places - spots else ""
                        break
                if middles and not view.to_middles:
                    # At least the large faces, such as the treads of steps: the higher of those that lie close together.
                    large: list[float] = []
                    biggest = max(steps.values(), default=0.0)
                    _, alike = _in_rows({o for o, a in steps.items() if a > 0.9 * biggest}, 2)
                    row = max(alike, key=lambda s: s.lo) if 0 < len(alike) < 3 else None  # the tops, not the undersides
                    if fits_here and row and len(single) + len(evenly) + 2 <= room:
                        evenly.append(row)
                        single.add(row.lo)
                        large = [row.lo, *steps]  # no more of them
                    else:
                        row = None
                    for o in sorted(steps, key=lambda o: -steps[o]):
                        o = o if horizontal else max(p for p in steps if 0 <= p - o <= size[axis] / 20)
                        if len(large) < room // 2 and all(abs(o - p) > size[axis] / 20 for p in [*large, 0.0, size[axis]]):
                            large.append(o)
                    if fits_here and not row and len(single) + len(evenly) + len(large) <= room:
                        single |= set(large)
                    missing.append(f"{'other ' if single & set(large) else ''}places of parts along {'XYZ'[axis]} in the {view.name} view")
                if not fits_here:
                    missing.append(f"places of holes along {'XYZ'[axis]} in the {view.name} view")
                    single, evenly = set(), []
            kept = [o for o in dict.fromkeys([*kept, *sorted(single)]) if o in single]
            room -= len(evenly)
        if outlines and flat and not evenly:  # the pitch of equal parts, such as the rollers of a conveyor
            alike: dict[tuple, set[float]] = defaultdict(set)
            for b in outlines:
                alike[tuple(round(b[i + 3] - b[i], 1) for i in range(3))].add(round((b[axis] + b[axis + 3]) / 2 - box[0][axis], 3))
            pitched = [row for middles in alike.values() if len(middles) > 4
                       for left, found in [_in_rows(middles, 1)] if len(left) == 1 for row in found]
            if pitched:
                evenly.append(max(pitched, key=lambda s: s.steps))
                kept.insert(0, evenly[0].lo)
                room += 1
        if len(kept) > room:
            missing.append(f"{len(kept) - room} position(s) along {'XYZ'[axis]} in the {view.name} view")
        sizes = {s for s, _ in own} | set(evenly)
        # A place that the toleranced lengths already fix gets no second dimension: the chain must stay open.
        fixed = {0.0}
        for o in sorted(set(kept[:room]) - wanted) + [None]:
            while more := {p for _, pairs in own for pair in pairs if fixed & set(pair) for p in pair} - fixed:
                fixed |= more
            if o is not None and o not in fixed:
                sizes.add(Size(0.0, o))
                fixed.add(o)
        sizes |= {s for s in across if not any((s.lo, s.hi) == (o.lo, o.hi) for o in sizes)}
        sizes |= {Size(0.0, o) for o in wanted if not any(s.lo == 0 and s.hi == o for s in sizes)}
        return sorted(sizes, key=lambda s: (s.long, s.lo))

    front.x_dims, front.y_dims = offsets(front, True, True), offsets(front, False, True)
    side.x_dims, side.y_dims = offsets(side, True, True), offsets(side, False, False)
    top.x_dims, top.y_dims = offsets(top, True, False), offsets(top, False, False)

    if bare:
        return [PARTS_ONLY]
    if seen_rims is not None:
        return [OUTSIDE_ONLY]
    flanks = freeform or slanted
    if teeth and flanks and not (freeform % min(teeth) or slanted % min(teeth)):
        missing.append(f"the shape of the {' and '.join(map(str, sorted(teeth)))} teeth; for a gear, give its module in the notes")
        slanted = freeform = 0
    for count, what in ((slanted, "slanted flat face(s)"), (cones, "conical face(s)"),
                        (freeform, "free-form, spherical, toroidal or tilted round face(s)"),
                        (unclear, "round size(s) of single parts, which their own drawings give" if outlines else
                         "enclosed or irregular hole(s)")):
        if count:
            missing.append(f"{count} {what}")
    return missing


def _seen_at(shape, r: Round, view: View) -> float:
    """Where along a step of a shaft its outline is really there, and no keyway."""
    out = view.up if abs(view.right[r.axis]) > 0.5 else view.right
    from build123d import Vector

    def gap(part: float) -> float:
        along = r.lo + part * (r.hi - r.lo)
        return shape.distance_to(Vector(*(along if i == r.axis else r.centre[i] + r.r * out[i] for i in range(3))))

    return r.lo + next((p for p in (0.5, 0.9, 0.1, 0.97, 0.03) if gap(p) < TOL), 0.5) * (r.hi - r.lo)


def _rim(view: str, at: tuple[float, float], radius: float) -> tuple:
    return view, *(round(x * 10) for x in (*at, radius))


def _circles(name: str, edges) -> set[tuple]:
    """Every circle among the edges that a view shows, whichever kind of curve the projection made of it."""
    found = set()
    for edge in edges:
        (ax, ay, _), (bx, by, _), (cx, cy, _) = (tuple(edge.position_at(t)) for t in (0.1, 0.4, 0.8))
        d = 2 * ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax))
        if abs(d) < 1e-6:
            continue
        b, c = (bx - ax) ** 2 + (by - ay) ** 2, (cx - ax) ** 2 + (cy - ay) ** 2
        u, v = ((cy - ay) * b - (by - ay) * c) / d, ((bx - ax) * c - (cx - ax) * b) / d
        found.add(_rim(name, (ax + u, ay + v), math.hypot(u, v)))
    return found


def _facing(shape, box) -> set[tuple[int, float, bool]]:
    """Axis, place and side of every flat step: True where the material ends going up the axis."""
    found = set()
    for face in shape.faces():
        if face.geom_type.name == "PLANE":
            n, c = tuple(face.normal_at()), tuple(face.center())
            axis = max(range(3), key=lambda i: abs(n[i]))
            if abs(n[axis]) > 1 - 1e-6:
                found.add((axis, round(c[axis] - box[0][axis], 3), n[axis] > 0))
    return found


def _length(fit: dict, places: list[set[float]], facing: set[tuple[int, float, bool]]) -> tuple[int, Size, list]:
    """The one distance between two flat steps or hole centres that a tolerance was given for: its axis, the size and all its places.

    The same distance between neighbours, as for two equal grooves, is given once with its count."""
    long, named = fit["diameter_mm"], str(fit.get("axis") or "")
    found = [(i, a, b) for i, spots in enumerate(places) if named in ("", "XYZ"[i])
             for a in sorted(spots) for b in sorted(spots) if abs(b - a - long) < 0.006]
    gaps = [f for f in found if (f[0], f[1], True) in facing and (f[0], f[2], False) in facing]
    ends = [float(n) for n in re.findall(r"[+-]\d+(?:\.\d+)?", fit["tolerance"]) if float(n)]
    if gaps and len(gaps) < len(found) and len(ends) == 1:
        # A groove takes +0.1/0 and a collar 0/-0.1, so an equal collar beside the groove stays out of it.
        found = gaps if ends[0] > 0 else [f for f in found if f not in gaps]
    mixed = 0 < len([f for f in found if f in gaps]) < len(found)
    near = [(i, a, b) for i, a, b in found if not any(a < p < b for p in places[i])]
    if len({i for i, *_ in found}) == 1 and not mixed and (len(found) == 1 or len(near) == len(found)):
        axis, lo, hi = found[0]
        return axis, Size(lo, hi, fit["tolerance"], len(found)), [(a, b) for _, a, b in found]
    if not found:
        raise ValueError(f"No diameter and no distance between flat steps or hole centres{f' along {named}' if named else ''} "
                         f"is {_num(long)} mm, so {fit['tolerance'] or 'it'} has no place.")
    where = "; ".join(f"{'XYZ'[i]} {_num(a)} to {_num(b)}" for i, a, b in found[:6])
    raise ValueError(f"{_num(long)} mm stands more than once: {where} (mm from the low end). "
                     f"{'Add axis to that entry of fits. ' if len({i for i, *_ in found}) > 1 else ''}Or write the tolerance in notes, naming the place.")


def _far(view: View, mouth: int) -> str:
    return ", FROM FAR SIDE" if mouth * view.direction[view.axis] > 0 else ""


def _lines_of_holes(at: list[tuple]) -> list[list[tuple]]:
    """Four or more holes of one size at equal steps along X or Y stay together, every other hole is alone."""
    found = []
    for way in (0, 1):
        lines, groups = defaultdict(list), []
        for hole in at:
            lines[round(hole[0][1 - way], 2)].append(hole)
        for line in lines.values():
            line.sort(key=lambda h: h[0][way])
            gaps = [b[0][way] - a[0][way] for a, b in zip(line, line[1:])]
            i = 0
            while i < len(line):
                j = i
                while j < len(gaps) and gaps[i] > TOL and abs(gaps[j] - gaps[i]) < 0.01:
                    j += 1
                end = j + 1 if j - i >= 3 else i + 1
                groups.append(line[i:end])
                i = end
        found.append(groups)
    return min(found, key=len)


def _number_holes(holes: list[tuple], views: list[View], corner: str, centres: set[tuple], round_centres: set[tuple]) -> None:
    """Letter for each size, number for each hole, and its place from the corner as that view shows it."""
    letters = iter("ABCDEFGHJKLMNPQRSTUVWXYZ")
    for view in views:
        view.corner = (view.lo[0] if corner.endswith("left") else view.hi[0],
                       view.lo[1] if corner.startswith("lower") else view.hi[1])
        sizes = defaultdict(list)
        for stack, text, mouth in holes:
            if stack[0].axis == view.axis:
                far = _far(view, mouth)
                sizes[text + far].append((stack, bool(far)))
        for size, group in sizes.items():
            letter = next(letters, None)
            if letter is None:
                raise ValueError("The part has more than 24 kinds of holes. Draw it without hole_table.")
            points = [stack[0].centre for stack, _ in group]
            if ring := _bolt_circle(points, {c for a, c in centres if a == view.axis} - set(points), view,
                                    {c for a, c in round_centres if a == view.axis}):
                view.rings.append((f"{letter}1 to {letter}{len(group)}", *ring[:2]))
            at = [(view.flat(stack[0].centre), stack, far) for stack, far in group]
            lines = _lines_of_holes(at)
            lines.sort(key=lambda line: (round(line[0][0][0] - view.corner[0], 3), round(line[0][0][1] - view.corner[1], 3)))
            row = [(n, len(line)) for n, line in enumerate(lines) for _ in line]
            for i, ((u, v), stack, far) in enumerate([hole for line in lines for hole in line], 1):
                view.holes.append({
                    "hole": f"{letter}{i}", "view": view.name, "x_mm": round(u - view.corner[0], 3) + 0.0,
                    "y_mm": round(v - view.corner[1], 3) + 0.0, "size": size, "from_far_side": far,
                    "point": (u, v), "r": max(r.r for r in stack), "row": (letter, *row[i - 1])})


def _hole_rows(holes: list[dict]) -> list[tuple]:
    """Rows of the hole table; equally spaced holes in a line share one."""
    rows = []
    for _, line in itertools.groupby(holes, key=lambda h: h["row"]):
        line = list(line)
        first, last = line[0], line[-1]
        name, size, places = first["hole"], first["size"], [_place(first["x_mm"]), _place(first["y_mm"])]
        if len(line) > 1:
            name = f"{name}-{last['hole']}"
            for i, key in enumerate(("x_mm", "y_mm")):
                if abs(last[key] - first[key]) > 0.01:
                    places[i] += f" to {_place(last[key])}"
                    step = abs(last[key] - first[key]) / (len(line) - 1)
            size = f"{len(line)}x {size}, PITCH {_len(step)}"
        rows.append((name, first["view"], *places, size))
    return rows


def _size_table(wanted: list[list]) -> tuple[tuple, list[tuple]]:
    """A table that the caller gives, heads first, as columns and rows for ``_table``."""
    wide = max(len(row) for row in wanted)
    cells = [tuple(str(cell) for cell in [*row, *[""] * (wide - len(row))]) for row in wanted]
    need = [max(_text_width(row[i]) for row in cells) + 5 for i in range(wide)]
    return tuple((head, TITLE_W * n / sum(need)) for head, n in zip(cells[0], need)), cells[:0:-1]


def _text_width(text: str) -> float:
    from ezdxf.fonts import fonts

    _use_bundled_font()
    # The font has no Chinese; such a character is as wide as a W.
    return fonts.make_font(FONT, TEXT).text_width(re.sub(r"[\u2e80-\uffff]", "W", text.replace("%%c", "Ø").replace("%%d", "°")))


def _outside_width(size: Size, k: float, tagged: bool = False) -> float:
    """Room beside the witness lines for a size that does not fit between them, or 0."""
    width, tag = _text_width(size.text) + 4, 2 * TAG + 1 if tagged else 0
    return width + tag if size.long < (width + 2 * tag) * k else 0


def _number_sizes(views: list[View], box) -> list[dict]:
    """Number every dimension and callout, view by view; say what each measures."""
    found: list[dict] = []
    for view in views:
        for way, sizes, direction in (("x", view.x_dims, view.right), ("y", view.y_dims, view.up)):
            axis = max(range(3), key=lambda i: abs(direction[i]))
            edge = "lower" if way == "y" else "left" if direction[axis] > 0 else "right"
            for size in sizes:
                whole = abs(size.long - (box[1][axis] - box[0][axis])) < TOL
                view.tags[way, size] = len(found) + 1
                found.append({"no": len(found) + 1, "view": view.name, "size": round(size.long, 2), "tolerance": size.tolerance,
                              "count": size.count, "what": f"Overall size along {'XYZ'[axis]}" if whole else
                              f"Length along {'XYZ'[axis]}, {_num(size.lo)} to {_num(size.hi)}"
                              + (f", in {size.steps} equal steps" if size.steps > 1 else "") if size.lo else
                              f"Distance from the {edge} edge"})
        for callout in view.callouts:
            callout.tag = len(found) + 1
            found.append({"no": callout.tag, "view": view.name, "text": _plain(callout.text)})
    return found


def _plain(text: str) -> str:
    return text.replace("%%c", "Ø").replace("%%d", "°")


def _cut_place(wanted: str, views: list[View], shape, centre) -> tuple[View, float]:
    """The view a section is parallel to and where it cuts: where asked, else along the largest bores."""
    name, _, at = wanted.partition(" ")
    view = next((v for v in views if v.name == name), None)
    if view is None or (at and not re.fullmatch(r"-?\d+(\.\d+)?", at)):
        raise ValueError('section is a view, "front", "top" or "side", or a view and where to cut: "front 12.5" (mm on the model axis).')
    if at:
        return view, float(at)
    bores: dict[float, float] = defaultdict(float)
    for r in _rounds(shape)[0]:
        if r.concave and r.axis != view.axis:
            bores[round(r.centre[view.axis], 2)] += r.r * (r.hi - r.lo)
    middle = centre[view.axis]
    return view, max(bores, key=lambda c: (round(bores[c], 2), -abs(c - middle)), default=middle)


def _section(shape, view: View, at: float, reach: float) -> tuple[list, list[list[list[tuple[float, float]]]]]:
    """Visible edges of what lies behind the cut, and the outlines of each cut face, both as ``view`` shows them."""
    from build123d import Compound, Keep, Plane

    origin = tuple(at if i == view.axis else c for i, c in enumerate(view.origin))
    behind, cuts = [], []
    for solid in shape.solids():
        kept = solid.split(Plane(origin, z_dir=view.direction), keep=Keep.TOP)
        behind += kept.solids() if kept else []
    if not behind:
        raise ValueError(f"The section at {_num(at)} mm does not meet the part.")
    for i, solid in enumerate(behind):
        for face in solid.faces():
            if face.geom_type.name != "PLANE" or abs(face.center().to_tuple()[view.axis] - at) > 1e-4 \
                    or _dot(tuple(face.normal_at()), view.direction) > -0.999:
                continue
            loops = []
            for wire in (face.outer_wire(), *face.inner_wires()):
                runs = [[view.flat(tuple(p)) for p in e.positions([0, 1] if e.geom_type.name == "LINE" else [j / 32 for j in range(33)])]
                        for e in wire.order_edges()]
                if len(runs) > 1 and min(math.dist(runs[0][0], p) for p in (runs[1][0], runs[1][-1])) < TOL:
                    runs[0].reverse()
                loop = list(runs[0])
                for run in runs[1:]:
                    loop += run if math.dist(loop[-1], run[0]) < math.dist(loop[-1], run[-1]) else run[::-1]
                loops.append(loop)
            cuts.append((i, loops))
    if not cuts:
        raise ValueError(f"The section at {_num(at)} mm does not cut the part.")
    eye = tuple(c - reach * d for c, d in zip(view.origin, view.direction))
    return list(Compound(children=behind).project_to_viewport(eye, view.up, view.origin)[0]), cuts


def _other_side(shape, views: list[View], projected: list, box, reach: float) -> tuple[View, tuple] | None:
    """For a machine: the view from the opposite side that shows the most holes which no other view shows."""
    rounds = [r for r in _rounds(shape)[0] if r.concave and not r.is_cone and r.turn > math.tau * 0.99]
    best = None
    for view, (visible, _) in zip(views, projected):
        seen = _circles(view.name, visible)
        unseen = [r for r in rounds if r.axis == view.axis and _rim(view.name, view.flat(r.centre), r.r) not in seen]
        if not unseen or best and len(unseen) <= best[0]:
            continue
        other = View(view.name, tuple(-d for d in view.direction), tuple(-d for d in view.up) if view.name == "top" else view.up, view.origin)
        flat = [other.flat(p) for p in (box[0], box[1])]
        other.lo, other.hi = (tuple(f(p[i] for p in flat) for i in (0, 1)) for f in (min, max))
        edges = shape.project_to_viewport(tuple(c - reach * d for c, d in zip(other.origin, other.direction)), other.up, other.origin)
        rims = _circles(view.name, edges[0])
        found = {_rim(view.name, other.flat(r.centre), r.r) for r in unseen} & rims
        if found and (best is None or len(found) > best[0]):
            both = {_rim(view.name, other.flat(r.centre), r.r) for r in _rounds(shape)[0]
                    if r.axis == view.axis and _rim(view.name, view.flat(r.centre), r.r) in seen}
            best = len(found), other, edges, rims - both
    if best is None:
        return None
    _, other, edges, rims = best
    _fill_views(shape, [other if v.name == other.name else replace(v, callouts=[], holes=[], axes=[]) for v in views], box,
                outlines=[(*box[0], *box[1])], seen_rims=rims)
    return other, edges


def _weld_callouts(shape, parts: list[dict], wanted: list[dict], views: list[View]) -> tuple[list[dict], list[str]]:
    """Put a weld symbol (ISO 2553, system A) at one joint of each kind; return the list of welds and the joints left out."""
    from build123d import Axis, Vector

    try:
        from . import weld_seams
    except ImportError:  # run as a script
        import weld_seams
    rows = [i for i, part in enumerate(parts) if not part.get("bought") for _ in part["boxes"]]
    solids = [_the_part(shape, box) for i, part in enumerate(parts) if not part.get("bought") for box in part["boxes"]]
    names = [{n.strip().casefold() for n in (part["name"], *part["bodies"], *part["name"].split(", "))} for part in parts]
    for weld in wanted:
        for name in weld.get("parts") or []:
            if not any(name.strip().casefold() in known for known in names):
                raise ValueError(f"No part is called {name}. Parts here: {', '.join(part['name'] for part in parts)}.")

    def size(pair: tuple[int, int]) -> float | None:
        """An entry without parts holds for all joints, one part for all its joints, more for those between them. The closest one wins, then the last."""
        found, close = None, 0
        for weld in wanted:
            asked = {name.strip().casefold() for name in weld.get("parts") or []}
            hits = [bool(asked & names[i]) for i in pair]
            named = min(sum(bool(asked & known) for known in names), 2)
            if named >= close and (not asked or (any(hits) if named == 1 else all(hits))):
                found, close = weld["throat_mm"], named
        return found

    seams, curved = weld_seams.find(solids)
    groups: dict[tuple, list] = defaultdict(list)
    for seam in seams:
        pair = tuple(sorted(rows[i] for i in seam.parts))
        if throat := size(pair):
            groups[pair, seam.kind, throat, round(seam.length, 1), round(seam.flush, 1), seam.around].append(seam)
    listed = []
    for (pair, kind, throat, length, flush, around), found in sorted(groups.items()):
        text = f"a{_num(throat)} ◺ {_num(length)}" if kind == "fillet" else f"‖ {_num(length)}"
        count = f"{len(found)}x " if len(found) > 1 else ""
        points = [p for seam in found for p in seam.points[:4]]

        def seen(view: View, point: tuple) -> bool:
            back = Vector(*view.direction) * -1
            start = Vector(*point) + back * 0.05
            return not any((p - start).dot(back) > 0.1 for s in solids for p, _ in s.find_intersection_points(Axis(start, back)))

        places = [(len(view.callouts), i, view, p) for i, view in enumerate(views) for p in points if seen(view, p)]
        _, _, view, mark = min(places, key=lambda p: (p[0], p[1], -p[2].flat(p[3])[1]), default=(0, 0, views[0], points[0]))
        view.callouts.append(Callout(count + text, [mark], 0.0, mark, weld=around))
        listed.append({"joint": " / ".join(parts[i]["name"] for i in pair), "kind": kind, **({"throat_mm": throat} if kind == "fillet" else {}),
                       **({"flush_mm": flush} if flush and kind == "fillet" else {}),
                       "places": len(found), "length_mm": length, "total_mm": round(length * len(found), 1)})
    left = {tuple(sorted(rows[i] for i in pair)) for pair in curved}
    return listed, [" / ".join(parts[i]["name"] for i in pair) for pair in sorted(left) if size(pair)]


def _flat_pattern(step: Path, shape, k_factor: float, alone: bool) -> tuple[dict, Any] | None:
    """Record and drawing of a sheet laid flat, which a plate already is; None for any other part."""
    import ezdxf
    from build123d import export_step

    try:
        from . import flat_pattern
    except ImportError:  # run as a script
        import flat_pattern
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "flat.dxf"
        if alone:
            step = Path(folder) / "part.step"
            export_step(shape, str(step))
        try:
            record = flat_pattern.unfold(str(step), str(target), k_factor)
        except Exception:  # noqa: BLE001 - most parts are no bent sheet, and the sheet is complete without it
            return None
        return record, ezdxf.readfile(target)


def _centre_of_gravity(shape, weights: list[dict]) -> tuple[list[float], float | None]:
    """Where the parts balance and what they weigh; without any weight, the centre of their volume."""
    from build123d import CenterOf

    bodies = []
    for solid in shape.solids():
        b = solid.bounding_box()
        box = (*tuple(b.min), *tuple(b.max))
        part = next((i for i, w in enumerate(weights) if any(max(abs(p - q) for p, q in zip(box, own)) < 0.05 for own in w["boxes"])), None)
        bodies.append((part, solid.volume, tuple(solid.center(CenterOf.MASS))))
    known = any(w["weight_kg"] for w in weights)
    if known and (without := sorted({weights[i]["name"] if i is not None else "a body without a name" for i, *_ in bodies
                                     if i is None or not weights[i]["weight_kg"]})):
        raise ValueError(f"The centre of gravity needs the material of every part. Without one: {', '.join(without)}. "
                         "Set it with set_part_material.")
    of_part = defaultdict(float)
    for part, volume, _ in bodies:
        of_part[part] += volume
    masses = [volume / of_part[part] * weights[part]["weight_kg"] * weights[part]["quantity"] if known else volume for part, volume, _ in bodies]
    return [sum(m * c[i] for m, (_, _, c) in zip(masses, bodies)) / sum(masses) for i in range(3)], sum(masses) if known else None


def _tight_heads(shape, threads: list[dict]) -> list[str]:
    try:
        from . import head_room
    except ImportError:  # run as a script
        import head_room
    return head_room.in_words(head_room.tight_holes(shape, [t["hole_diameter_mm"] for t in threads]))


def _section_scale(view: View, room: tuple, scale: float) -> float | None:
    """Largest standard scale, up to that of the sheet, at which the section fits in ``room``."""
    k = 1 / scale
    fit = min((room[2] - room[0] - 16 * k) / (view.hi[0] - view.lo[0]), (room[3] - room[1] - 20 * k) / (view.hi[1] - view.lo[1]))
    return next((s for s in SCALES if s <= scale and s <= scale * fit), None)


def _layout(views: list[View], sheet: str, third_angle: bool, notes: float, cut: View | None = None, other: View | None = None,
            small: bool = False, least: tuple[float, float] = (25, 0)) -> tuple[float, tuple]:
    """Largest standard scale at which everything fits; ``notes`` is the height above the title block.

    ``cut`` takes the room of the picture; ``other`` stands at its left at the scale of the sheet, or smaller if ``small``.
    ``least`` is the paper mm that the longest and the second longest side need before a larger sheet is better."""
    front, top, side = views
    width, height = SHEETS[sheet]
    if TITLE_H + notes > height - 2 * FRAME:
        raise ValueError(f"The tables and notes are taller than an {sheet} sheet; use a larger sheet"
                         + (", or leave out hole_table." if sheet == "A1" else "."))
    for scale in SCALES:
        k = 1 / scale  # model mm per paper mm

        def pads(v: View) -> tuple[float, float, float, float]:
            left = (len(v.y_dims) * ROW + v.first[1] if v.y_dims else v.first[1] - 4) * k
            below = (len(v.x_dims) * ROW + v.first[0] if v.x_dims else v.first[0] - 4) * k
            above = (sum(c.rise for c in v.callouts) + 5) * k
            for o in v.y_dims:
                below = max(below, (_outside_width(o, k, bool(v.tags)) + 2) * k)
            spare = max((_outside_width(o, k, bool(v.tags)) * k for o in v.x_dims), default=0.0)
            for c in v.callouts:
                u = max(v.flat(p)[0] for p in c.points) - v.lo[0]
                spare = max(spare, u + (max(map(_text_width, c.lines)) + 2 * TAG * bool(c.tag)) * k - (v.hi[0] - v.lo[0]))
            return left, below, above, spare + 4 * k

        box = {id(v): pads(v) for v in views}
        w = {id(v): v.hi[0] - v.lo[0] for v in views}
        h = {id(v): v.hi[1] - v.lo[1] for v in views}
        fl, fb, fa, fr = box[id(front)]
        tl, tb, ta, tr = box[id(top)]
        sl, sb, sa, sr = box[id(side)]
        left = max(fl, tl)
        column = w[id(front)] + max(fr, tr)
        total_w = left + column + sl + w[id(side)] + sr
        row = h[id(front)]
        total_h = max(fa, sa) + row + max(fb, sb) + ta + h[id(top)] + tb
        x0, y0 = FRAME_LEFT * k, FRAME * k
        x1, y1 = (width - FRAME) * k, (height - FRAME) * k
        free_x = x0 + left + column
        if total_w > x1 - x0 or total_h > y1 - y0:
            continue
        # Spread the views a little when the sheet has room.
        spread = min((x1 - x0 - total_w) / 4, 25 * k)
        x0, free_x = x0 + spread / 2, free_x + spread
        if third_angle:
            front.at = (x0 + left, y0 + max(fb, sb))
            top.at = (x0 + left, front.at[1] + row + max(fa, sa) + tb)
        else:
            front.at = (x0 + left, y1 - max(fa, sa) - row)
            top.at = (x0 + left, front.at[1] - max(fb, sb) - ta - h[id(top)])
        side.at = (free_x + sl, front.at[1])
        title_x, title_y = x1 - TITLE_W * k, y0 + (TITLE_H + notes) * k
        # Callouts reach further right than their view, but stand above it.
        lift = max((title_y - v.at[1] + box[id(v)][1] for v in views
                    if v.at[0] + w[id(v)] + (4 * k if v.at[1] + h[id(v)] > title_y else box[id(v)][3]) > title_x),
                   default=0)
        if lift > 0:
            if not third_angle or total_h + lift > y1 - y0:
                continue
            for v in views:
                v.at = (v.at[0], v.at[1] + lift)
        # What is left beside the top view holds the picture.
        if third_angle:
            picture = (free_x, side.at[1] + h[id(side)] + sa, x1, y1)
        else:
            picture = (free_x, title_y, x1, side.at[1] - sb)
        beside = (side.at[0] + w[id(side)] + sr, title_y, x1, y1)  # a long table leaves more room there
        if not other and min(beside[2] - beside[0], beside[3] - beside[1]) > 1.2 * min(picture[2] - picture[0], picture[3] - picture[1]):
            picture = beside
        # A section a little smaller than the views still reads; a tiny one does not.
        if cut and (_section_scale(cut, picture, scale) or 0) < 0.4 * scale:
            continue
        if other and small:  # the flat pattern, and the picture beside it
            room = (*picture[:2], picture[0] + 0.62 * (picture[2] - picture[0]), picture[3])
            if (_section_scale(other, _inside_dims(room, k), scale) or 0) < 0.2 * scale:
                continue
        elif other:
            ol, ob, oa, o_r = pads(other)
            ob += 7 * k
            if ol + other.hi[0] - other.lo[0] + o_r > picture[2] - picture[0] or ob + oa + other.hi[1] - other.lo[1] > picture[3] - picture[1]:
                continue
            other.at = (picture[0] + ol, picture[3] - oa - (other.hi[1] - other.lo[1]))
            picture = (other.at[0] + other.hi[0] - other.lo[0] + o_r, *picture[1:])
        sides = sorted((w[id(front)], h[id(front)], w[id(side)]), reverse=True)
        if scale < 1 and sheet != "A1" and any(side_mm * scale < need for side_mm, need in zip(sides, least)):
            break  # the sheet is full of text and the part a speck
        return scale, picture
    raise ValueError(f"The part does not fit an {sheet} sheet with its dimensions; use a larger sheet.")


def _inside_dims(room: tuple, k: float) -> tuple:
    """Room for the outline of a flat pattern whose two overall sizes stand left and below."""
    return room[0] + 6 * k, room[1] + 8 * k, room[2] + 6 * k, room[3]


def _extent(shape) -> tuple[tuple, tuple]:
    """Low and high corner. The kernel's box of a trimmed free-form face can reach past the face, where no material is."""
    from build123d import GeomType

    bounds = shape.bounding_box()
    low, high = list(bounds.min), list(bounds.max)
    if any(f.geom_type in (GeomType.BSPLINE, GeomType.BEZIER, GeomType.EXTRUSION, GeomType.REVOLUTION, GeomType.OFFSET, GeomType.OTHER)
           for f in shape.faces()):
        fine = max(0.01, 1e-4 * max(b - a for a, b in zip(low, high)))
        points = [tuple(p) for p in shape.tessellate(fine)[0]]
        for i, along in enumerate(zip(*points)):
            if min(along) - low[i] > 5 * fine:
                low[i] = min(along)
            if high[i] - max(along) > 5 * fine:
                high[i] = max(along)
    return tuple(low), tuple(high)


def _uncovered(visible: list, hidden: list) -> list:
    """The hidden edges without the stretches where a visible edge, or a hidden one before them, already lies."""
    from build123d import Edge

    lines: dict[tuple[int, int], list[tuple[float, float]]] = {}
    curves: set[tuple[float, ...]] = set()
    kept = []
    for edge, is_hidden in [*((e, False) for e in visible), *((e, True) for e in hidden)]:
        points = [edge.position_at(t) for t in (0, 0.25, 0.5, 0.75, 1)]
        (ax, ay), (bx, by) = (points[0].X, points[0].Y), (points[-1].X, points[-1].Y)
        xs, ys = [p.X for p in points], [p.Y for p in points]
        wide, high = max(xs) - min(xs), max(ys) - min(ys)
        if math.hypot(wide, high) < 1e-3:
            continue
        # A circle seen from the side is a curve that runs along a line, perhaps there and back.
        across = (ax, ay, bx, by) if math.hypot(bx - ax, by - ay) > 1e-3 else (ax, ay, points[2].X, points[2].Y)
        size = math.hypot(across[2] - across[0], across[3] - across[1])
        dx, dy = ((across[2] - across[0]) / size, (across[3] - across[1]) / size) if size > 1e-3 else (1.0, 0.0)
        if size < 1e-3 or any(abs((x - ax) * dy - (y - ay) * dx) > 2e-3 for x, y in zip(xs, ys)):
            same = tuple(sorted((round(p.X, 2), round(p.Y, 2)) for p in points))
            if is_hidden and same not in curves:
                kept.append(edge)
            curves.add(same)
            continue
        if dx < -1e-4 or (abs(dx) <= 1e-4 and dy < 0):
            dx, dy = -dx, -dy
        offset, along = ax * dy - ay * dx, [x * dx + y * dy for x, y in zip(xs, ys)]
        key = (round(math.atan2(dy, dx) * 2000), round(offset * 50))
        taken = sorted(span for i in (-1, 0, 1) for j in (-1, 0, 1) for span in lines.get((key[0] + i, key[1] + j), []))
        start, end = min(along), max(along)
        lines.setdefault(key, []).append((start, end))
        if not is_hidden:
            continue
        free = []
        for low, high_ in taken:
            if low - start > 0.01:
                free.append((start, min(low, end)))
            start = max(start, high_)
            if start >= end:
                break
        if end - start > 0.01:
            free.append((start, end))
        foot = (offset * dy, -offset * dx)
        kept += [Edge.make_line((foot[0] + a * dx, foot[1] + a * dy), (foot[0] + b * dx, foot[1] + b * dy))
                 for a, b in free if b - a > 0.01]
    return kept


def _lay_flat(msp, text, bent: tuple, flat: View, room: tuple, k: float, own: float, scale: float, on: dict) -> None:
    """The flat pattern with its bends named on their lines, its two overall sizes and its own scale."""
    from ezdxf.bbox import extents
    from ezdxf.math import Matrix44

    record, doc = bent
    ratio = own / scale
    cut = [e for e in doc.modelspace() if e.dxf.layer == "CUT"]
    low = extents(cut).extmin
    at = (room[0], room[3] - 9 * k - flat.hi[1] * ratio)
    move = Matrix44.translate(-low.x, -low.y, 0) @ Matrix44.scale(ratio, ratio, 1) @ Matrix44.translate(*at, 0)
    middle = (at[0] + flat.hi[0] * ratio / 2, at[1] + flat.hi[1] * ratio / 2)
    lines = iter(record["bends"])
    for entity in doc.modelspace():
        bend = entity.dxf.layer != "CUT"
        new = entity.copy()
        new.dxf.layer = "CENTRE" if bend else "VISIBLE"
        for name in ("color", "linetype"):
            new.dxf.discard(name)
        msp.add_foreign_entity(new, copy=False)
        new.transform(move)
        if not bend:
            continue
        said = next(lines)
        label = f"{said['direction'].upper()} {_num(said['angle_deg'])}%%d R{_len(said['inner_radius_mm'])}"
        a, b = new.dxf.start, new.dxf.end
        if math.dist(a, b) < (_text_width(label) * 2.5 / TEXT + 2) * k:
            continue
        turn = math.degrees(math.atan2(b.y - a.y, b.x - a.x)) % 180
        turn -= 180 * (turn > 90.5)
        centre = ((a.x + b.x) / 2, (a.y + b.y) / 2)
        up = (-math.sin(math.radians(turn)), math.cos(math.radians(turn)))
        inwards = _dot(up, (middle[0] - centre[0], middle[1] - centre[1])) >= 0
        off = (0.8 if inwards else -3.3) * k
        text((centre[0] + off * up[0], centre[1] + off * up[1]), label, 2.5, layer="DIMENSIONS", align="CENTER", turn=turn)
    size = {"dimlfac": (1 / 25.4 if _inch else 1) / ratio}
    far = tuple(c + s * ratio for c, s in zip(at, flat.hi))
    msp.add_linear_dim(base=(at[0], at[1] - 6 * k), p1=at, p2=(far[0], at[1]), dimstyle="WORKSHOP", override=size, dxfattribs=on).render()
    msp.add_linear_dim(base=(at[0] - 6 * k, at[1]), p1=at, p2=(at[0], far[1]), angle=90, dimstyle="WORKSHOP", override=size, dxfattribs=on).render()
    text((middle[0], far[1] + 3 * k), "FLAT PATTERN" + (f" ({_num(own)}:1)" if own > 1 else f" (1:{_num(1 / own)})"), align="CENTER")


def draw(step: Path, dxf: Path, pdf: Path, info: dict) -> dict:
    """Write the sheet as DXF and PDF; return its scale, dimensions and what it leaves out."""
    import ezdxf
    from build123d import Axis, ExportDXF, LineType, Location, import_step

    from .sheet_metal import resolve_k_factor

    global _inch
    k_factor = resolve_k_factor(info.get("k_factor"))
    _inch = info.get("units") == "inch"
    unit = "in" if _inch else "mm"
    if _inch and (info.get("inspection") or info.get("welds")):
        raise ValueError("The test sheet and weld symbols are in mm. Leave out units, or inspection and welds.")
    shape = import_step(step)
    if not shape.solids():
        raise ValueError("The geometry has no solid to draw.")
    if info.get("part"):
        shape = _squared(_the_part(shape, info["part"]["box"]))
    box = _extent(shape)
    lying = not info.get("parts") and not info.get("hole_table") and _stands_on_end(shape, box)
    if lying:  # a turned part is drawn as it lies in the lathe
        # The side view shows the end that was on top.
        shape = shape.rotate(Axis.Y, 90 if info.get("projection") == "third_angle" else -90)
        box = _extent(shape)
        swap = {"X": "Z", "Z": "X"}
        info = {**info, "fits": [{**fit, "axis": swap.get(fit["axis"], fit["axis"])} if fit.get("axis") else fit for fit in info.get("fits") or []]}
    info = {**info, "fits": [{"tolerance": "", **fit} for fit in info.get("fits") or []]}
    centre = tuple((a + b) / 2 for a, b in zip(*box))
    parts = info.get("parts") or []
    if parts and info.get("hole_table"):
        raise ValueError("hole_table is for one part. For a part of this assembly give part instead of parts_list.")
    if parts and info.get("section"):
        raise ValueError("A section takes the place of the picture with the item numbers. Make two drawings, or give part.")
    third_angle = info.get("projection") == "third_angle"
    views = [View("front", *FRONT), View("top", *TOP), View("side", *(FROM_RIGHT if third_angle else FROM_LEFT))]
    reach = 10 * max(b - a for a, b in zip(*box))
    corners = [tuple(box[i][a] for a, i in enumerate(pick)) for pick in
               ((i, j, k) for i in (0, 1) for j in (0, 1) for k in (0, 1))]
    projected = []
    for view in views:
        view.origin = centre
        flat = [view.flat(p) for p in corners]
        view.lo = tuple(min(p[i] for p in flat) for i in (0, 1))
        view.hi = tuple(max(p[i] for p in flat) for i in (0, 1))
        eye = tuple(c - reach * d for c, d in zip(centre, view.direction))
        projected.append(shape.project_to_viewport(eye, view.up, centre))
    solids = shape.solids()
    machine = not parts and len(solids) > 1 and len(_rounds(shape)[0]) > MAX_ROUNDS
    outlines = [(*tuple(b.min), *tuple(b.max)) for b in (s.bounding_box() for s in solids)] if machine else [
        b for part in parts for b in part["boxes"]]
    other = _other_side(shape, views, projected, box, reach) if machine else None
    if machine and info.get("hole_table"):
        raise ValueError("hole_table is for one part. Leave it out: the views then give the holes that are seen from outside.")
    bent = plate = None
    if len(solids) == 1 and not parts and not info.get("section") and not machine:
        bent = _flat_pattern(step, shape, k_factor, bool(info.get("part")))
        if bent and not bent[0]["bends"]:
            bent, plate = None, bent[0]["sheet"]
    missing = _fill_views(shape, views, box, info.get("threads") or [], info.get("fits") or [], outlines, info.get("hole_table"),
                          set().union(*(_circles(v.name, visible) for v, (visible, _) in zip(views, projected))) if machine else None,
                          bent and bent[0])
    welds, no_length = _weld_callouts(shape, parts, info["welds"], views) if info.get("welds") else ([], [])
    weld_total = {kind: round(sum(w["total_mm"] for w in welds if w["kind"] == kind), 1) for kind in ("fillet", "butt") if any(
        w["kind"] == kind for w in welds)}
    holes = [hole for view in views for hole in view.holes]
    if info.get("hole_table") and not holes:
        raise ValueError("The part has no hole along X, Y or Z to list. Leave hole_table out.")
    numbered = _number_sizes(views, box) if info.get("inspection") else []
    balance = None
    if info.get("centre_of_gravity"):
        balance, weight = _centre_of_gravity(shape, info.get("weights") or [])
        for view, dims in ((views[0], "x_dims"), (views[0], "y_dims"), (views[1], "y_dims")):
            way = view.right if dims == "x_dims" else view.up
            i = max(range(3), key=lambda j: abs(way[j]))
            setattr(view, dims, sorted([*getattr(view, dims), Size(0.0, round(balance[i] - box[0][i], 2), "CG")], key=lambda s: (s.long, s.lo)))
    cut, cut_at = _cut_place(info["section"], views, shape, centre) if info.get("section") else (None, 0.0)
    if cut:  # the line of the cut crosses another view; its arrows stand between the outline and the dimensions
        across = views[0] if cut is not views[0] else views[1]
        across.first = (FIRST, FIRST + 5) if abs(across.up[cut.axis]) > 0.5 else (FIRST + 5, FIRST)
    columns, rows = PART_COLUMNS, [
        (i, p["quantity"], p["name"], not _inch and p.get("saw") or ("Ø" if p.get("round_mm") else "") + " x ".join(
            _len(s) if _inch else f"{s:g}" for s in p.get("round_mm") or p["size_mm"]), p["material"],
         "" if p["weight_kg"] is None else f"{p['weight_kg']:.3g}") for i, p in enumerate(parts, 1)]
    if holes:
        columns, rows = HOLE_COLUMNS, _hole_rows(holes)[::-1]
    sizes = _size_table(info["size_table"]) if info.get("size_table") else ((), [])
    under = PART_ROW * (len(rows) + 1) + 3 if rows and sizes[1] else 0.0  # of the table of sizes
    table = under + PART_ROW * (len(sizes[1] or rows) + 1) if sizes[1] or rows else 0.0
    spelled: dict[str, tuple[str, list[int]]] = {}
    fields = {key: _or_note(info.get(key), 70, label, spelled) for key, label in (("material", "Material"), ("general_tolerance", "General tolerance"))}
    if parts:
        rows = [(i, n, *(_or_note(v, wide, name, spelled, i) for v, (name, wide) in zip(rest, columns[2:]))) for i, n, *rest in rows]
    spelled_out = [f"{label}{' of item ' if items else ''}{', '.join(map(str, items))}: {value}" for value, (label, items) in spelled.items()]
    lines = [line for note in [*(info.get("notes") or []), *spelled_out]
             for line in _wrapped(note)]
    if holes:
        lines.append(f"Holes: X to the right and Y up from the {info['hole_table'].replace('_', ' ')} corner of each view.")
        for view in views:
            for names, middle, radius in view.rings:
                x, y = (_place(round(a - b, 3)) for a, b in zip(view.flat(middle), view.corner))
                lines.append(f"{names}: evenly spaced on a %%c{_len(2 * radius)} bolt circle round X {x}, Y {y}.")
    if not _inch and any("°" in (p.get("saw") or "") for p in parts):
        lines.append("Saw angles are measured off a square cut, lengths from tip to tip.")
    if info.get("part"):
        lines.append(f"Quantity: {info['part']['quantity']}")
    if welds:
        lines.append("Welds, length in all: " + ", ".join(f"{kind} {_num(total)} mm" for kind, total in weld_total.items())
                     + ". Symbols: places, throat a, length of each.")
    if balance:
        lines.append("Centre of gravity (CG): " + ", ".join(f"{'XYZ'[i]} {_len(round(balance[i] - box[0][i], 2))}" for i in range(3))
                     + f" {unit} from the lowest corner. " + (f"Weight {weight:.3g} kg." if weight else "All parts taken as equally dense."))
    for view in views:
        lines += view.notes
        if view.to_middles:
            lines.append(f"Sizes along {view.to_middles} in the {view.name} view go to the middle of the parts.")
    flat = None
    if bent:
        said = bent[0]["sheet"]
        lines.append(f"Sheet {_len(said['thickness_mm'])} {unit} thick. Flat pattern with K factor {said['k_factor']:g}; UP is towards the reader.")
        flat = View("flat", *TOP)
        flat.lo, flat.hi = (0.0, 0.0), tuple(said["size_mm"])
    lines += ["Without a dimension on this sheet:", *missing] if missing else []
    for sheet in [info["sheet"]] if info.get("sheet") else ["A3", "A2", "A1"]:
        try:
            scale, picture = _layout(views, sheet, third_angle, (3.6 * len(lines) + 4 if lines else 2) + table, cut,
                                     flat or (other and other[0]), bool(flat), (50, 12) if parts and not info.get("sheet") else (25, 0))
            break
        except ValueError:
            if info.get("sheet") or sheet == "A1":
                raise
    if other:
        views.append(other[0])
        projected.append(other[1])
    k = 1 / scale

    exporter = ExportDXF()
    exporter.add_layer("VISIBLE", line_weight=0.5)
    exporter.add_layer("HIDDEN", line_weight=0.25, line_type=LineType.DASHED)
    exporter.add_layer("PICTURE", line_weight=0.25)
    for view, (visible, hidden) in zip(views, projected):
        move = Location((view.at[0] - view.lo[0], view.at[1] - view.lo[1], 0))
        # Inside a machine, and in an assembly drawn very small, hidden lines cover each other.
        for layer, edges in (("VISIBLE", visible), ("HIDDEN", [] if missing in ([PARTS_ONLY], [OUTSIDE_ONLY]) or parts and scale <= 0.1 else _uncovered(visible, hidden))):
            for edge in edges:
                exporter.add_shape(edge.moved(move), layer=layer)
    k_cut, cut_faces = 0.0, []
    if cut:
        k_cut = _section_scale(cut, picture, scale)
        ratio = k_cut / scale
        shift = tuple((picture[i] + picture[i + 2]) / 2 - ratio * (cut.lo[i] + cut.hi[i]) / 2 - (4 * k if i else 0) for i in (0, 1))
        edges, cut_faces = _section(shape, cut, cut_at, reach)
        cut_faces = [(i, [[(u * ratio + shift[0], v * ratio + shift[1]) for u, v in loop] for loop in loops]) for i, loops in cut_faces]
        for edge in edges:
            exporter.add_shape(edge.scale(ratio).moved(Location((*shift, 0))), layer="VISIBLE")
    if flat:
        room = _inside_dims((*picture[:2], picture[0] + 0.62 * (picture[2] - picture[0]), picture[3]), 1 / scale)
        k_flat = _section_scale(flat, room, scale)
        picture = (room[0] + flat.hi[0] * k_flat / scale + 8 * k, *picture[1:])
    eye = tuple(c + reach * d for c, d in zip(centre, (-1, -1, 0.8) if not third_angle else (1, -1, 0.8)))
    seen, _ = shape.project_to_viewport(eye, (0, 0, 1), centre)
    from build123d import Compound

    iso = Compound(children=list(seen))
    ib = iso.bounding_box()
    pad = 8 * k
    beside = 4 * BALLOON * k if parts else 0  # the item numbers stand left and right of the picture
    balloons = []
    fit = min((picture[2] - picture[0] - 2 * (pad + beside)) / ib.size.X, (picture[3] - picture[1] - 2 * pad) / ib.size.Y, 1.0)
    if not cut and fit * scale * max(ib.size.X, ib.size.Y) > 15:  # smaller than this it shows nothing
        iso = iso.moved(Location((-ib.center().X, -ib.center().Y, 0))).scale(fit)
        mid = Location(((picture[0] + picture[2]) / 2, (picture[1] + picture[3]) / 2, 0))
        for edge in iso.moved(mid).edges():
            exporter.add_shape(edge, layer="PICTURE")
        balloons = _balloons(shape, parts, eye, centre, lambda u, v: (
            mid.position.X + (u - ib.center().X) * fit, mid.position.Y + (v - ib.center().Y) * fit),
            ib.size.X * fit / 2 + 3 * BALLOON * k, mid.position, picture, k)
    with tempfile.TemporaryDirectory() as folder:
        raw = Path(folder) / "views.dxf"
        exporter.write(str(raw))
        doc = ezdxf.readfile(raw)

    doc.header["$INSUNITS"] = 4
    doc.header["$LTSCALE"] = 0.25 * k
    _use_bundled_font()
    doc.styles.add("NOTE", font=FONT)
    words = " ".join(str(info.get(key) or "") for key in
                     ("title", "drawing_number", "material", "general_tolerance", "drawn_by")) + " ".join(lines) + " ".join(
        f"{part['name']}{part['material'] or ''}" for part in parts) + " ".join(
        str(cell) for row in info.get("size_table") or [] for cell in row)
    warnings, cjk = [], None
    broken = {name: 2 * r.r for r in _rounds(shape)[0] if r.concave and not r.is_cone and r.turn < 0.98 * math.tau
              and (name := _thread(2 * r.r, info.get("threads") or []))} if info.get("threads") else {}
    for name, drill in broken.items():
        warnings.append(f"{name.split(',')[0]} breaks out of the part: its %%c{_num(drill)} hole is open along the side. "
                        "Tell the user; it needs a thicker part or a smaller thread.".replace("%%c", "Ø"))
    warnings += _tight_heads(shape, info.get("threads") or [])
    if no_length:
        warnings.append(f"Not in the weld list, because these parts do not touch on a flat face: {', '.join(no_length)}.")
    if unseen := [str(i) for i, _ in enumerate(parts, 1) if i not in {item for item, *_ in balloons}]:
        warnings.append(f"No item number in the picture, because the part is hidden or the picture too small: {', '.join(unseen)}.")
    if any(ord(c) > 0x2E7F for c in words):
        from ezdxf.fonts import fonts

        cjk = next((f for f in CJK_FONTS if fonts.font_manager.has_font(f)), None)
        if cjk:
            doc.styles.add("NOTE_CJK", font=cjk)
        else:
            warnings.append("No font on this machine has the characters used in the title block.")
    doc.layers.add("DIMENSIONS", lineweight=18, color=5)
    if "CENTER" not in doc.linetypes:
        doc.linetypes.add("CENTER", [50.8, 31.75, -6.35, 6.35, -6.35], description="Long dash, short dash")
    doc.layers.add("CENTRE", lineweight=18, color=1, linetype="CENTER")
    doc.layers.add("SHEET", lineweight=35)
    msp = doc.modelspace()
    dimstyle = doc.dimstyles.add("WORKSHOP")
    dimstyle.update_dxf_attribs(dict(
        dimtxsty="NOTE", dimtxt=TEXT, dimasz=3.0, dimexe=1.5, dimexo=1.0, dimgap=1.0, dimscale=k,
        dimtad=1, dimdec=3 if _inch else 2, dimzin=4 if _inch else 8, dimlfac=1 / 25.4 if _inch else 1, dimdsep=ord("."), dimtih=0, dimtoh=0, dimlwd=18, dimlwe=18))
    on = {"layer": "DIMENSIONS"}

    def text(at, value, height=TEXT, layer="SHEET", align="LEFT", turn=0.0):
        from ezdxf.enums import TextEntityAlignment

        style = "NOTE_CJK" if cjk and any(ord(c) > 0x2E7F for c in value) else "NOTE"
        msp.add_text(value, height=height * k, dxfattribs={"layer": layer, "style": style, "rotation": turn}).set_placement(
            at, align=TextEntityAlignment[align])

    def tag(at, number: int) -> None:
        from ezdxf.enums import TextEntityAlignment

        msp.add_circle(at, TAG * k, dxfattribs=on)
        msp.add_text(str(number), height=(2.5 if number < 100 else 1.8) * k,
                     dxfattribs={"layer": "DIMENSIONS", "style": "NOTE"}).set_placement(at, align=TextEntityAlignment.MIDDLE_CENTER)

    if cut:
        doc.layers.add("SECTION", lineweight=13)
        for i, loops in cut_faces:
            hatch = msp.add_hatch(dxfattribs={"layer": "SECTION"})
            hatch.set_pattern_fill("ANSI31", scale=k * 0.8, angle=90 * (i % 2))
            for j, loop in enumerate(loops):
                hatch.paths.add_polyline_path(loop, is_closed=True, flags=1 if not j else 16)
        name = "A-A" + (f" ({_num(k_cut)}:1)" if k_cut > 1 else f" (1:{_num(1 / k_cut)})") * (k_cut != scale)
        text(((picture[0] + picture[2]) / 2, shift[1] + ratio * cut.hi[1] + 5 * k), name, 5, align="CENTER")
        # The cut as a line across a view that looks along it, with arrows the way the section is seen.
        ends = [[centre[i] if i != cut.axis else cut_at for i in range(3)] for _ in (0, 1)]
        along = 3 - cut.axis - across.axis
        ends[0][along], ends[1][along] = box[0][along], box[1][along]
        a, b = (across.place(across.flat(tuple(p))) for p in ends)
        run = tuple((q - p) / math.dist(a, b) for p, q in zip(a, b))
        seen_way = (_dot(cut.direction, across.right), _dot(cut.direction, across.up))
        msp.add_line(a, b, dxfattribs={"layer": "CENTRE"})
        for end, out in ((a, -1), (b, 1)):
            tip = tuple(e + out * 4 * k * r for e, r in zip(end, run))
            tail = tuple(t - 7 * k * s for t, s in zip(tip, seen_way))
            msp.add_line(end, tip, dxfattribs={"layer": "VISIBLE", "lineweight": 50})
            msp.add_leader([tip, tail], dimstyle="WORKSHOP", dxfattribs=on)
            at = tuple(t - 3 * k * s for t, s in zip(tail, seen_way))
            text((at[0], at[1] - TEXT / 2 * k), "A", align="CENTER")

    if other:
        x, y = other[0].at
        text((x + (other[0].hi[0] - other[0].lo[0]) / 2, y - (5 + FIRST + ROW * len(other[0].x_dims)) * k),
             OPPOSITE[other[0].name], align="CENTER")
    if flat:
        _lay_flat(msp, text, bent, flat, room, k, k_flat, scale, on)
    beside_text = 1 + TAG  # paper mm
    measured = defaultdict(list)
    for view in views:
        x, y = view.at
        w, h = view.hi[0] - view.lo[0], view.hi[1] - view.lo[1]
        # Offsets run from the low end of the model axis, which a view may show on its right.
        flip = sum(view.right) < 0
        for i, size in enumerate(view.x_dims):
            a, b = (x + w - size.hi, x + w - size.lo) if flip else (x + size.lo, x + size.hi)
            line = y - (view.first[0] + ROW * i) * k
            dim = msp.add_linear_dim(base=(x, line), p1=(a, y), p2=(b, y), text=size.shown,
                                     dimstyle="WORKSHOP", dxfattribs=on)
            number, half = view.tags.get(("x", size)), _text_width(size.text) / 2
            middle = (a + b) / 2
            if width := _outside_width(size, k, bool(number)):
                # In the first gap between the longer dimensions' witness lines, else beyond them.
                edge = b
                for end in sorted(x + (w - e if flip else e) for s in view.x_dims[i + 1:] for e in (s.lo, s.hi)):
                    if edge - TOL < end < edge + (width + 1) * k:
                        edge = end
                middle = edge + (2 + half) * k
                # Renderer-only placement: keep the measured WORKSHOP dimension unmodified.
                dim["user_location"] = (middle, line + (1 + TEXT / 2) * k)
            dim.render()
            if number:
                tag((middle + (half + beside_text) * k, line + (1 + TEXT / 2) * k), number)
            if width:
                dim.dimension.get_geometry_block().add_line((b, line), (edge + width * k, line))
            measured[view.name].append(size.long)
        for i, size in enumerate(view.y_dims):
            line = x - (view.first[1] + ROW * i) * k
            a, b = y + size.lo, y + size.hi
            dim = msp.add_linear_dim(base=(line, y), p1=(x, a), p2=(x, b), angle=90, text=size.shown,
                                     dimstyle="WORKSHOP", dxfattribs=on)
            number, half = view.tags.get(("y", size)), _text_width(size.text) / 2
            middle, onward = (a + b) / 2, 1
            if width := _outside_width(size, k, bool(number)):
                edge = a
                for end in sorted((y + e for s in view.y_dims[i + 1:] for e in (s.lo, s.hi)), reverse=True):
                    if edge - (width + 1) * k < end < edge + TOL:
                        edge = end
                middle, onward = edge - (2 + half) * k, -1
                dim["user_location"] = (line - (1 + TEXT / 2) * k, middle)
            dim.render()
            if number:
                tag((line - (1 + TEXT / 2) * k, middle + onward * (half + beside_text) * k), number)
            if width:
                dim.dimension.get_geometry_block().add_line((line, a), (line, edge - width * k))
            measured[view.name].append(size.long)
        named = [list(line) for _, line in itertools.groupby(view.holes, key=lambda h: h["row"])]
        ends = {line[i]["hole"] for line in named for i in (0, -1)}  # a row of holes is named at its ends
        for hole in view.holes:
            (cx, cy), arm = view.place(hole["point"]), hole["r"] + 2 * k
            msp.add_line((cx - arm, cy), (cx + arm, cy), dxfattribs={"layer": "CENTRE"})
            msp.add_line((cx, cy - arm), (cx, cy + arm), dxfattribs={"layer": "CENTRE"})
            off = hole["r"] * 0.71 + 0.8 * k
            if hole["hole"] not in ends:
                continue
            here = [h["hole"] for h in view.holes if h["hole"] in ends and math.dist(h["point"], hole["point"]) < k]  # one behind another
            if here[0] == hole["hole"]:
                text((cx + off, cy + off), " ".join(here), 2.5, layer="DIMENSIONS")
        for _, middle, radius in view.rings:
            msp.add_circle(view.place(view.flat(tuple(centre[i] if i == view.axis else c for i, c in enumerate(middle)))), radius,
                           dxfattribs={"layer": "CENTRE"})
        if view.holes:
            cx, cy = view.place(view.corner)
            msp.add_circle((cx, cy), 1.5 * k, dxfattribs=on)
            for dx, dy, name in ((9, 0, "X"), (0, 9, "Y")):
                msp.add_leader([(cx + dx * k, cy + dy * k), (cx, cy)], dimstyle="WORKSHOP", dxfattribs=on)
                text((cx + (dx + 0.8) * k, cy + (dy + 0.8) * k), name, 2.5, layer="DIMENSIONS")
        if balance and view in views[:3]:
            at, r = view.place(view.flat(tuple(balance))), 2.5 * k
            msp.add_circle(at, r, dxfattribs={"layer": "VISIBLE"})
            for start in (0, 180):
                quarter = msp.add_hatch(color=7, dxfattribs={"layer": "VISIBLE"}).paths.add_edge_path()
                a, b = (tuple(c + r * f(math.radians(t)) for c, f in zip(at, (math.cos, math.sin))) for t in (start, start + 90))
                quarter.add_line(at, a)
                quarter.add_arc(at, r, start, start + 90)
                quarter.add_line(b, at)
        for ends in view.axes:
            a, b = (view.place(view.flat(tuple(centre[i] if i == view.axis else c for i, c in enumerate(p)))) for p in ends)
            run = tuple((q - p) / math.dist(a, b) * 3 * k for p, q in zip(a, b))
            msp.add_line((a[0] - run[0], a[1] - run[1]), (b[0] + run[0], b[1] + run[1]), dxfattribs={"layer": "CENTRE"})
        spots = []
        for callout in view.callouts:
            points = [view.place(view.flat(tuple(
                centre[i] if i == view.axis else c for i, c in enumerate(p)))) for p in callout.points]
            target = max(points, key=lambda p: (round(p[1], 3), p[0]))
            if callout.mark:
                target = view.place(view.flat(tuple(
                    centre[i] if i == view.axis else c for i, c in enumerate(callout.mark))))
            spots.append((target, callout))
            if callout.circle:
                hub = view.place(view.flat(tuple(
                    centre[i] if i == view.axis else c for i, c in enumerate(callout.circle[0]))))
                msp.add_circle(hub, callout.circle[1], dxfattribs={"layer": "CENTRE"})
            if not callout.mark:
                arm = callout.r + 2 * k
                for cx, cy in points:
                    msp.add_line((cx - arm, cy), (cx + arm, cy), dxfattribs={"layer": "CENTRE"})
                    msp.add_line((cx, cy - arm), (cx, cy + arm), dxfattribs={"layer": "CENTRE"})
        # Rightmost first and each elbow further left, so no leader crosses another's text.
        elbow, level = math.inf, y + h + 5 * k
        spots.sort(key=lambda s: (-s[0][0], -s[1].r))
        for i, ((cx, cy), callout) in enumerate(spots):
            crowded = i + 1 < len(spots) and cx - spots[i + 1][0][0] < ROW * k
            elbow = min(cx + (2 * k if crowded else 0), elbow - ROW * k)
            aim = math.atan2(level - cy, elbow - cx)
            reach_out = 0 if callout.mark else callout.r
            rim = (cx + reach_out * math.cos(aim), cy + reach_out * math.sin(aim))
            end = elbow + (max(map(_text_width, callout.lines)) + 1) * k
            msp.add_leader([rim, (elbow, level), (end, level)], dimstyle="WORKSHOP", dxfattribs=on)
            for up, line in enumerate(reversed(callout.lines)):
                text((elbow + k, level + (0.8 + up * (TEXT + 1.5)) * k), line, layer="DIMENSIONS")
            if callout.weld is not None:
                msp.add_line((elbow, level - 1.2 * k), (end, level - 1.2 * k), dxfattribs={"layer": "DIMENSIONS", "linetype": "DASHED"})
                if callout.weld:
                    msp.add_circle((elbow, level), 1.5 * k, dxfattribs=on)
            if callout.tag:
                tag((end + TAG * k, level), callout.tag)
            level += callout.rise * k

    from ezdxf.enums import TextEntityAlignment

    for item, tip, spot in balloons:
        turn = math.atan2(tip[1] - spot[1], tip[0] - spot[0])
        rim = (spot[0] + BALLOON * k * math.cos(turn), spot[1] + BALLOON * k * math.sin(turn))
        msp.add_leader([tip, rim], dimstyle="WORKSHOP", dxfattribs=on)
        msp.add_circle(spot, BALLOON * k, dxfattribs=on)
        msp.add_text(str(item), height=TEXT * k, dxfattribs={"layer": "DIMENSIONS", "style": "NOTE"}).set_placement(
            spot, align=TextEntityAlignment.MIDDLE_CENTER)
    columns = tuple((head.replace("(mm)", f"({unit})"), wide) for head, wide in columns)
    _table(msp, text, sheet, k, columns, rows)
    _table(msp, text, sheet, k, *sizes, under)
    _title_block(msp, text, sheet, k, {**info, **fields}, scale, third_angle, lines, table)
    doc.saveas(dxf)
    _write_pdf(doc, pdf, SHEETS[sheet], k)
    return {
        "scale": f"{_num(scale)}:1" if scale >= 1 else f"1:{_num(k)}",
        "sheet": sheet,
        "projection": "third_angle" if third_angle else "first_angle",
        **({"units": "inch: callouts and the sheet; fields ending in _mm stay mm"} if _inch else {}),
        "overall_size_mm": [round(b - a, 3) for a, b in zip(*box)],
        "dimensions_mm": dict(measured),
        "callouts": [_plain(c.text) for v in views for c in v.callouts],
        **({"welds": welds, "weld_length_mm": weld_total} if welds else {}),
        **({"extra_view": OPPOSITE[other[0].name].lower()} if other else {}),
        **({"flat_pattern": {**{key: bent[0]["sheet"][key] for key in ("thickness_mm", "size_mm", "k_factor")}, "bends": bent[0]["bends"]}}
           if bent else {}),
        **({"flat_plate": {key: plate[key] for key in ("thickness_mm", "size_mm")}} if plate and plate["thickness_mm"] <= MAX_CUT else {}),
        **({"lies_along": "X: the turned part stands along Z in the model, so Z there is X on this sheet"} if lying else {}),
        **({"centre_of_gravity": {"model_xyz_mm": [round(c, 2) + 0.0 for c in balance], "weight_kg": weight and round(weight, 4)}}
           if balance and not lying else {}),
        "not_dimensioned": missing,
        **({"toleranced_lengths": lengths} if (lengths := [
            {"length": s.text, "view": v.name, "from_mm": s.lo, "to_mm": s.hi} for v in views for s in (*v.x_dims, *v.y_dims) if s.tolerance not in ("", "CG")])
           else {}),
        **({"section": {"parallel_to": cut.name, "at_mm": round(cut_at, 3), "axis": "XYZ"[cut.axis]}} if cut else {}),
        **({"parts_list": [{"item": i, "name": p["name"], "quantity": p["quantity"]} for i, p in enumerate(parts, 1)]}
           if parts else {}),
        **({"hole_table": [{**{key: h[key] for key in ("hole", "view", "x_mm", "y_mm", "from_far_side")},
                            "size": _plain(h["size"])} for h in holes]} if holes else {}),
        **({"numbered": numbered} if numbered else {}),
        "warnings": warnings,
    }


def _the_part(shape, box: list[float]):
    def off(solid) -> float:
        own = solid.bounding_box()
        return max(abs(a - b) for a, b in zip((*own.min, *own.max), box))

    solid = min(shape.solids(), key=off)
    if off(solid) > 0.05:  # a part of several solids is a branch of the assembly
        solid = min(shape.descendants or [solid], key=off)
    if off(solid) > 0.05:
        raise ValueError("The part was not found in the geometry. Rebuild the model and draw it again.")
    return solid


def _stands_on_end(shape, box) -> bool:
    """A long turned part along Z: its outside is a cylinder round the middle."""
    size = [b - a for a, b in zip(*box)]
    if len(shape.solids()) != 1 or size[2] < 2 * max(size[:2]) or abs(size[0] - size[1]) > TOL:
        return False
    middle = [(a + b) / 2 for a, b in zip(*box)]
    return any(r.axis == 2 and not r.concave and not r.is_cone and abs(2 * r.r - size[0]) < TOL
               and all(abs(r.centre[i] - middle[i]) < TOL for i in (0, 1)) for r in _rounds(shape)[0])


def _squared(solid):
    """Turn a part that lies askew in its assembly, such as a brace, square to the views."""
    from build123d import GeomType, Plane, Vector

    areas: list[list] = []
    for face in solid.faces().filter_by(GeomType.PLANE):
        normal = tuple(face.normal_at())
        same = next((item for item in areas if abs(_dot(item[1], normal)) > 1 - 1e-9), None)
        if same:
            same[0] += face.area
        else:
            areas.append([face.area, normal])
    areas.sort(key=lambda item: -item[0])
    first = areas[0][1] if areas else None
    second = next((n for _, n in areas if abs(_dot(n, first)) < 1e-6), None)
    if second is None or all(max(map(abs, n)) > 1 - 1e-9 for n in (first, second)):
        return solid
    return Plane((0, 0, 0), x_dir=Vector(*_cross(first, second)), z_dir=Vector(*first)).to_local_coords(solid)


def _wrapped(note: str) -> list[str]:
    """Lines as wide as the title block; a Chinese character takes the room of almost two letters."""
    return textwrap.wrap(note, 50 if sum(ord(c) > 0x2E7F for c in note) > len(note) / 3 else 80)


def _place(value: float) -> str:
    return _len(value) if _inch else f"{value:.3f}".rstrip("0").rstrip(".")


def _balloons(shape, parts: list[dict], eye, centre, on_sheet, aside: float, middle, picture, k: float) -> list[tuple]:
    """Item number, the point it names, and its place beside the picture. Parts that nobody sees get none."""
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

    towards = [c - e for c, e in zip(centre, eye)]
    far = math.hypot(*towards)
    towards = [t / far for t in towards]
    right = _cross(towards, (0, 0, 1))
    right = [r / math.hypot(*right) for r in right]
    up = _cross(right, towards)
    sight = IntCurvesFace_ShapeIntersector()
    sight.Load(shape.wrapped, 1e-4)
    bodies = []
    for solid in [*shape.solids(), *shape.descendants]:
        b = solid.bounding_box()
        bodies.append((solid, (*b.min, *b.max)))

    def seen(solid):
        for face in sorted(solid.faces(), key=lambda f: -f.area)[:12]:
            for uv in ((0.5, 0.5), (0.25, 0.25), (0.75, 0.75), (0.25, 0.75), (0.75, 0.25)):
                p = tuple(face.position_at(*uv))
                depth = _dot([a - c for a, c in zip(p, centre)], towards)
                start = [a - t * (far + depth) for a, t in zip(p, towards)]
                sight.PerformNearest(gp_Lin(gp_Pnt(*start), gp_Dir(*towards)), 0, 4 * far)
                if sight.NbPnt() and abs(sight.WParameter(1) - far - depth) < 1e-2:
                    return p
        return None

    found = []
    for item, part in enumerate(parts, 1):
        mine = [s for s, own in bodies if any(max(abs(a - b) for a, b in zip(own, box)) < 0.05 for box in part["boxes"])]
        if point := next((p for p in map(seen, mine[:6]) if p), None):
            d = [a - c for a, c in zip(point, centre)]
            found.append((item, on_sheet(_dot(d, right), _dot(d, up))))
    placed = []
    for side in (-1, 1):
        group, x = [f for f in found if (f[1][0] > middle.X) == (side > 0)], middle.X + side * aside
        step = max(2.1 * BALLOON * k, min(4 * BALLOON * k, (picture[3] - picture[1]) / max(len(group), 1)))
        for i, (item, tip) in enumerate(sorted(group, key=lambda f: -f[1][1])):
            placed.append((item, tip, (x, middle.Y + ((len(group) - 1) / 2 - i) * step)))
    return sorted(placed)


def _or_note(value: str | None, wide: float, label: str, notes: dict[str, tuple[str, list[int]]],
             item: int | None = None) -> str | None:
    """The value of a field, or "See notes" where it would be too small to read there. ``notes`` gets each such value once."""
    if not value or TEXT * (wide - 3) / max(_text_width(value), 1) >= SMALLEST:
        return value
    _, items = notes.setdefault(value, (label, [item] if item else []))
    if items and item not in items:  # without items it is a field of the title block, which holds for every row
        items.append(item)
    return "See notes"


def _table(msp, text, sheet: str, k: float, columns: tuple, rows: list[tuple], above: float = 0.0) -> None:
    """A table ``above`` paper mm on top of the title block, first row at the bottom as ISO 7573 has it for a parts list."""
    if not rows:
        return
    on = {"layer": "SHEET"}
    left, bottom, row = (SHEETS[sheet][0] - FRAME - TITLE_W) * k, (FRAME + TITLE_H + above) * k, PART_ROW * k
    height = (len(rows) + 1) * row
    msp.add_lwpolyline([(left, bottom), (left, bottom + height), (left + TITLE_W * k, bottom + height)], dxfattribs=on)
    for i, cells in enumerate([*rows, [name for name, _ in columns]]):
        x, y = left, bottom + i * row
        msp.add_line((left, y), (left + TITLE_W * k, y), dxfattribs=on)
        for value, (_, wide) in zip(cells, columns):
            if x > left:
                msp.add_line((x, y), (x, y + row), dxfattribs=on)
            value = str(value or "-")
            text((x + 1.5 * k, y + 1.6 * k), value, min(2.5, TEXT * (wide - 3) / max(_text_width(value), 1)))
            x += wide * k


def _title_block(msp, text, sheet, k, info, scale, third_angle, lines, above: float = 0.0) -> None:
    """Frame and ISO 7200 fields in the lower right corner."""
    width, height = SHEETS[sheet]
    on = {"layer": "SHEET"}
    msp.add_lwpolyline([(0, 0), (width * k, 0), (width * k, height * k), (0, height * k)], close=True,
                       dxfattribs={"layer": "SHEET", "lineweight": 13})
    x0, y0, x1, y1 = FRAME_LEFT * k, FRAME * k, (width - FRAME) * k, (height - FRAME) * k
    msp.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True, dxfattribs=on)
    left, row = x1 - TITLE_W * k, TITLE_H / 4 * k
    msp.add_lwpolyline([(left, y0), (left, y0 + 4 * row), (x1, y0 + 4 * row)], dxfattribs=on)
    ratio = f"{_num(scale)}:1" if scale >= 1 else f"1:{_num(k)}"
    rows = [
        [("Title", info.get("title"), 110), ("Drawing no.", info.get("drawing_number"), 70)],
        [("Material", info.get("material"), 70), ("General tolerance", info.get("general_tolerance"), 70),
         ("Scale", ratio, 40)],
        [("Drawn by", info.get("drawn_by"), 50), ("Date", info.get("date"), 40),
         ("Revision" if info.get("issued") else "Model revision", info.get("revision"), 50), ("Sheet / unit", f"{sheet} / {'inch' if _inch else 'mm'}", 40)],
        [("Projection", "Third angle" if third_angle else "First angle", 50),
         ("Status", "Automatic drawing. Check before manufacture.", 130)],
    ]
    for i, cells in enumerate(rows):
        bottom, x = y0 + (3 - i) * row, left
        msp.add_line((left, bottom), (x1, bottom), dxfattribs=on)
        for label, value, wide in cells:
            if x > left:
                msp.add_line((x, bottom), (x, bottom + row), dxfattribs=on)
            text((x + 1.5 * k, bottom + 6.8 * k), label, 2.0)
            value = str(value or "-")
            size = min(TEXT, TEXT * (wide - 3) / max(_text_width(value), 1))
            text((x + 1.5 * k, bottom + 1.8 * k), value, size)
            x += wide * k
    # The projection symbol: a truncated cone, seen from the side and from its small end.
    cx, cy = left + 38 * k, y0 + row / 2
    side, end = (cx - 4 * k, cx + 4 * k) if not third_angle else (cx + 4 * k, cx - 4 * k)
    msp.add_lwpolyline([(side - 3 * k, cy - 1.5 * k), (side - 3 * k, cy + 1.5 * k),
                        (side + 3 * k, cy + 3 * k), (side + 3 * k, cy - 3 * k)], close=True, dxfattribs=on)
    for radius in (1.5, 3):
        msp.add_circle((end, cy), radius * k, dxfattribs=on)
    for i, line in enumerate(reversed(lines)):
        text((left, y0 + (TITLE_H + above + 2 + 3.6 * i) * k), line, 2.5)


def _write_pdf(doc, path: Path, size: tuple[float, float], k: float) -> None:
    import matplotlib

    matplotlib.use("Agg")
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from ezdxf.npshapes import to_matplotlib_path
    from matplotlib.figure import Figure
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as Outline

    class Backend(MatplotlibBackend):
        """Writes all lines of one pen as one path, without add_patch: it measures every line to
        find the limits of the axes, which are the sheet. That took 98 s for a gear motor."""

        def __init__(self, ax):
            super().__init__(ax)
            self.pens = defaultdict(lambda: ([], []))

        def _stroke(self, properties, cap, points, codes):
            into = self.pens[properties.color, self.get_lineweight(properties), cap]
            into[0].extend(points)
            into[1].extend(codes)

        def draw_line(self, start, end, properties):
            self._stroke(properties, "projecting", ((start.x, start.y), (end.x, end.y)), (Outline.MOVETO, Outline.LINETO))

        def draw_solid_lines(self, lines, properties):
            # A curved dash comes as many short pieces: join them, without points that no print shows.
            points, codes, tail = [], [], None
            for start, end in lines:
                if start.isclose(end):
                    continue
                if tail is None or not start.isclose(tail):
                    points += [(start.x, start.y), (end.x, end.y)]
                    codes += [Outline.MOVETO, Outline.LINETO]
                elif codes[-2] == Outline.LINETO and math.dist(points[-2], (end.x, end.y)) < 0.05 * k:
                    points[-1] = (end.x, end.y)
                else:
                    points.append((end.x, end.y))
                    codes.append(Outline.LINETO)
                tail = end
            self._stroke(properties, "butt", points, codes)

        def draw_path(self, path, properties):
            outline = to_matplotlib_path([path])
            self._stroke(properties, "butt", outline.vertices, outline.codes)

        def write_lines(self):
            for (color, width, cap), (points, codes) in self.pens.items():
                self.ax.add_artist(PathPatch(Outline(points, codes), fill=False, color=color, linewidth=width,
                                             capstyle=cap, zorder=0))

        def draw_filled_paths(self, paths, properties):
            # ezdxf guesses which outlines are holes and fills half of the diameter sign.
            # Font outlines already wind the right way for a PDF fill.
            self.ax.add_artist(PathPatch(to_matplotlib_path(paths, detect_holes=False), color=properties.color,
                                         linewidth=0, fill=True, zorder=self._get_z()))

    figure = Figure(figsize=(size[0] / 25.4, size[1] / 25.4))
    axes = figure.add_axes((0, 0, 1, 1))
    config = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.BLACK)
    backend = Backend(axes)
    Frontend(RenderContext(doc), backend, config=config).draw_layout(doc.modelspace(), finalize=False)
    backend.write_lines()
    # Exactly one sheet, so printing at 100 % is true to scale.
    axes.set_axis_off()
    axes.set_aspect("auto")
    axes.set_xlim(0, size[0] * k)
    axes.set_ylim(0, size[1] * k)
    figure.savefig(path, format="pdf")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parents[1]))  # restore package imports even under -I
    __package__ = "app"
    _step, _dxf, _pdf, _info, _result = map(Path, sys.argv[1:6])
    _result.write_text(json.dumps(draw(_step, _dxf, _pdf, json.loads(_info.read_text("utf-8")))), "utf-8")
