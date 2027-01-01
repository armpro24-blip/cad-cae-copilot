"""Flat pattern of a bent sheet as DXF: ``python -I flat_pattern.py PART.step OUT.dxf K_FACTOR``.

One side of the sheet is followed from its largest flat face over every tangent bend. Flat faces move as they are,
and a bend becomes a strip as long as its neutral fibre, ``angle * (inner radius + K * thickness)``. Only edges with a
single neighbour on that side are cut. Prints one line of JSON.
"""

from __future__ import annotations

import json
import math
import sys

import ezdxf
import numpy as np
from ezdxf.math import ConstructionArc
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

_FINE = 0.01  # mm between a curve and its polyline


class NotASheet(Exception):
    """The part has no flat pattern that a workshop could cut."""


def _xyz(p) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()])


def _all(shape, kind) -> list:
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


class _Face:
    """A flat face or a bend, with the outward normal and flat coordinates as seen from outside the material."""

    def __init__(self, face) -> None:
        surface = BRepAdaptor_Surface(face)
        self.kind, props = surface.GetType(), GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        self.area, sign = props.Mass(), -1 if face.Orientation() == TopAbs_REVERSED else 1
        if self.kind == GeomAbs_Plane:
            axes = surface.Plane().Position()
            self.origin, self.x = _xyz(axes.Location()), _xyz(axes.XDirection())
            self.n = np.cross(self.x, _xyz(axes.YDirection())) * sign
            self.y = np.cross(self.n, self.x)
        elif self.kind == GeomAbs_Cylinder:
            axes = surface.Cylinder().Position()
            self.origin, self.x, self.axis = map(_xyz, (axes.Location(), axes.XDirection(), axes.Direction()))
            self.y, self.r = np.cross(self.axis, self.x), surface.Cylinder().Radius()
            hand = 1 if axes.Direct() else -1
            self.middle = hand * (surface.FirstUParameter() + surface.LastUParameter()) / 2
            self.angle = surface.LastUParameter() - surface.FirstUParameter()
            self.out = sign * hand  # 1 on the outside of the bend, -1 on the inside

    def normal(self, point: np.ndarray) -> np.ndarray:
        if self.kind == GeomAbs_Plane:
            return self.n
        d = point - self.origin
        d = d - self.axis * (d @ self.axis)
        return d / np.linalg.norm(d) * self.out

    def flat(self, points: np.ndarray, neutral: float) -> np.ndarray:
        d = np.atleast_2d(points) - self.origin
        if self.kind == GeomAbs_Plane:
            return np.c_[d @ self.x, d @ self.y]
        turn = (np.arctan2(d @ self.y, d @ self.x) - self.middle + math.pi) % (2 * math.pi) - math.pi
        return np.c_[turn * neutral * self.out, d @ self.axis]


def _points(edge) -> np.ndarray:
    curve = BRepAdaptor_Curve(edge)
    spots = GCPnts_QuasiUniformDeflection(curve, _FINE)
    return np.array([_xyz(spots.Value(i)) for i in range(1, spots.NbPoints() + 1)])


def _thickness(faces: list[_Face], root: _Face) -> float:
    behind: dict[float, float] = {}
    for face in faces:
        if face.kind == GeomAbs_Plane and face.n @ root.n < -0.99999 and (depth := (root.origin - face.origin) @ root.n) > 1e-3:
            behind[round(depth, 3)] = behind.get(round(depth, 3), 0) + face.area
    if not behind:
        raise NotASheet("The largest flat face has no parallel face behind it.")
    return min(depth for depth, area in behind.items() if area > 0.3 * max(behind.values()))


def _crossing(lines: list[np.ndarray]) -> np.ndarray | None:
    """Where the outline crosses itself. Lines that only touch do not count."""
    low, high = np.array([p.min(axis=0) for p in lines]), np.array([p.max(axis=0) for p in lines])
    for i, line in enumerate(lines):  # a perforated sheet has hundreds of outlines, of which hardly two meet
        near = np.flatnonzero(((low <= high[i]) & (high >= low[i])).all(axis=1))
        if (spot := _first_crossing(line, [lines[j] for j in near if j >= i])) is not None:
            return spot
    return None


def _first_crossing(line: np.ndarray, others: list[np.ndarray]) -> np.ndarray | None:
    def pieces(polylines):
        a, b = np.vstack([p[:-1] for p in polylines]), np.vstack([p[1:] for p in polylines])
        length = np.linalg.norm(b - a, axis=1)
        return a[length > 1e-6], b[length > 1e-6], length[length > 1e-6]

    (c, d, long), (a, b, length) = pieces([line]), pieces(others)

    def side(p, q, size, r):
        return ((q[0] - p[0]) * (r[:, 1] - p[1]) - (q[1] - p[1]) * (r[:, 0] - p[0])) / size

    def sides(p, r):
        return ((b[:, 0] - a[:, 0]) * (p[1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (p[0] - a[:, 0])) / length

    for i in range(len(c)):
        s, t, u, v = side(c[i], d[i], long[i], a), side(c[i], d[i], long[i], b), sides(c[i], b), sides(d[i], b)
        # PIRA: overlaps below 0.02 mm are ignored; a finer check needs exact curves.
        if (hit := (np.minimum(abs(s), abs(t)) > 0.02) & (np.minimum(abs(u), abs(v)) > 0.02) & (s * t < 0) & (u * v < 0)).any():
            j = int(np.argmax(hit))
            return a[j] + (b[j] - a[j]) * abs(s[j]) / (abs(s[j]) + abs(t[j]))
    return None


def _pierces(lines: list[np.ndarray]) -> int:
    """How often the beam starts: the closed outlines that these pieces form."""
    ends = [(p[0], p[-1]) for p in lines if np.linalg.norm(p[0] - p[-1]) >= 0.05]
    closed = len(lines) - len(ends)
    group = list(range(len(ends)))
    for i, mine in enumerate(ends):
        for j in range(i):
            if group[i] != group[j] and any(np.linalg.norm(p - q) < 0.05 for p in mine for q in ends[j]):
                group = [group[i] if g == group[j] else g for g in group]
    return closed + len(set(group))


def unfold(path: str, target: str, k_factor: float) -> dict:
    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone or not reader.TransferRoots():
        raise NotASheet("The STEP file could not be read.")
    solids = _all(reader.OneShape(), TopAbs_SOLID)
    if len(solids) != 1:
        raise NotASheet(f"The file holds {len(solids)} solids. A flat pattern needs a file with one.")
    shapes = _all(solids[0], TopAbs_FACE)
    faces, props = [_Face(TopoDS.Face_s(shape)) for shape in shapes], GProp_GProps()
    BRepGProp.VolumeProperties_s(solids[0], props)
    flats = [i for i, face in enumerate(faces) if face.kind == GeomAbs_Plane]
    if not flats:
        raise NotASheet("The part has no flat face to start from.")
    root = max(flats, key=lambda i: faces[i].area)
    thick = _thickness(faces, faces[root])

    index, owners = TopTools_IndexedMapOfShape(), TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapes_s(solids[0], TopAbs_FACE, index)
    TopExp.MapShapesAndAncestors_s(solids[0], TopAbs_EDGE, TopAbs_FACE, owners)
    around: dict[int, list[tuple[int, object, int | None]]] = {}
    for e in range(1, owners.Extent() + 1):
        edge, own = TopoDS.Edge_s(owners.FindKey(e)), list(dict.fromkeys(index.FindIndex(f) - 1 for f in owners.FindFromIndex(e)))
        for i in own:
            around.setdefault(i, []).append((e, edge, next((j for j in own if j != i), None)))

    def inner(face: _Face) -> float:
        return face.r - thick if face.out > 0 else face.r

    def neutral(face: _Face) -> float:
        return 0.0 if face.kind == GeomAbs_Plane else inner(face) + k_factor * thick

    def is_bend(face: _Face) -> bool:
        """The other side of the sheet has the same axis, one thickness away."""
        return inner(face) > -1e-3 and any(
            other.kind == GeomAbs_Cylinder and other.out == -face.out and abs(other.r - (face.r - thick * face.out)) < 0.01
            and np.linalg.norm(np.cross(other.axis, face.axis)) < 1e-5
            and np.linalg.norm(np.cross(other.origin - face.origin, face.axis)) < 0.01 for other in faces)

    placed, todo, folds = {root: (np.eye(2), np.zeros(2))}, [root], set()
    while todo:
        i = todo.pop(0)
        turn, shift = placed[i]
        for e, edge, j in around[i]:
            if j is None or faces[j].kind not in (GeomAbs_Plane, GeomAbs_Cylinder):
                continue
            points = _points(edge)
            middle = points[len(points) // 2]
            if faces[i].normal(middle) @ faces[j].normal(middle) < 0.9995 or (
                    faces[j].kind == GeomAbs_Cylinder and not is_bend(faces[j])):
                continue
            folds.add(e)
            here = faces[i].flat(points[[0, -1]], neutral(faces[i])) @ turn.T + shift
            there = faces[j].flat(points[[0, -1]], neutral(faces[j]))
            (ax, ay), (bx, by) = here[1] - here[0], there[1] - there[0]
            angle = math.atan2(ay, ax) - math.atan2(by, bx)
            spin = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
            place = placed.get(j) or (spin, here[0] - spin @ there[0])
            if abs(there @ place[0].T + place[1] - here).max() > 0.05:
                raise NotASheet("The sheet closes on itself, so it cannot be laid flat without a cut.")
            if j not in placed:
                placed[j] = place
                todo.append(j)

    # With the neutral fibre in the middle, the sheet has exactly the volume of the solid.
    volume = thick * sum(f.area if f.kind == GeomAbs_Plane else f.area * (1 - f.out * thick / 2 / f.r) for f in map(faces.__getitem__, placed))
    ratio = volume / props.Mass()
    if abs(ratio - 1) > 0.03:
        raise NotASheet(f"A sheet {thick:g} mm thick with these faces has {100 * ratio:.0f} % of the volume of the part. It is not one bent "
                        "sheet of one thickness, or a bend has no radius.")

    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4
    for layer, color, line in (("CUT", 7, "CONTINUOUS"), ("BEND_UP", 5, "CENTER"), ("BEND_DOWN", 1, "DASHED")):
        doc.layers.add(layer, color=color, linetype=line)
    space, lines, bends = doc.modelspace(), [], []
    # Sampled curves can miss extrema. Measure the CUT geometry as drawn.
    bounds = []

    def cut_circle(centre: np.ndarray, radius: float) -> None:
        space.add_circle(centre, radius, dxfattribs={"layer": "CUT"})
        bounds.extend((centre - radius, centre + radius))

    circles = [(_xyz(curve.Circle().Location()), curve.Circle().Radius()) for e in range(1, owners.Extent() + 1)
               if (curve := BRepAdaptor_Curve(TopoDS.Edge_s(owners.FindKey(e)))).GetType() == GeomAbs_Circle]
    centres, sizes = np.array([c for c, _ in circles]).reshape(-1, 3), np.array([size for _, size in circles])
    uneven = 0

    def hole(face: _Face, centre: np.ndarray, radius: float) -> tuple[float, bool]:
        """The smallest diameter on the way through the sheet, and whether the hole is countersunk, stepped or blind."""
        through = {0.0: radius}
        depths = (centre - centres) @ face.n
        beside = np.linalg.norm(centres - centre + depths[:, None] * face.n, axis=1)
        for at in np.flatnonzero((depths > -0.01) & (depths < thick + 0.01) & (beside < 0.02)):
            depth, size = float(depths[at]), float(sizes[at])
            through[round(depth, 2)] = min(size, through.get(round(depth, 2), size))
        return min(through.values()), max(through.values()) - min(through.values()) > 0.01 or max(through) < thick - 0.02

    for i, (turn, shift) in placed.items():
        face = faces[i]

        def flat(points):
            return face.flat(points, neutral(face)) @ turn.T + shift

        done: set[int] = set()
        if face.kind == GeomAbs_Plane:
            # STEP files often split a circle into arcs. A hole is drawn as one circle.
            border, rings = TopTools_IndexedMapOfShape(), {}
            TopExp.MapShapes_s(BRepTools.OuterWire_s(TopoDS.Face_s(index.FindKey(i + 1))), TopAbs_EDGE, border)
            for e, edge, j in around[i]:
                curve = BRepAdaptor_Curve(edge)
                if e not in folds and j is not None and curve.GetType() == GeomAbs_Circle and not border.Contains(edge):
                    centre, radius = _xyz(curve.Circle().Location()), curve.Circle().Radius()
                    ring = rings.setdefault((*(centre.round(3) + 0.0), round(radius, 3)), [centre, radius, 0.0, set()])
                    ring[2] += curve.LastParameter() - curve.FirstParameter()
                    ring[3].add(e)
            for centre, radius, angle, edges in rings.values():
                if angle > 2 * math.pi - 1e-6:
                    radius, odd = hole(face, centre, radius)
                    uneven, middle = uneven + odd, flat(centre)[0]
                    cut_circle(middle, radius)
                    turns = np.linspace(0, 2 * math.pi, 181)
                    lines.append(middle + radius * np.c_[np.cos(turns), np.sin(turns)])
                    done |= edges
        for e, edge, j in around[i]:
            if e in folds or e in done or j is None:
                continue
            curve, points = BRepAdaptor_Curve(edge), flat(_points(edge))
            lines.append(points)
            first, last = curve.FirstParameter(), curve.LastParameter()
            if curve.GetType() == GeomAbs_Circle and face.kind == GeomAbs_Plane:
                circle = curve.Circle()
                start, half, end = flat(np.array([_xyz(curve.Value(first + (last - first) * t)) for t in (0, 0.5, 1)]))
                if last - first > 2 * math.pi - 1e-6:
                    cut_circle(flat(_xyz(circle.Location()))[0], circle.Radius())
                else:
                    (hx, hy), (ex, ey) = half - start, end - start
                    if hx * ey - hy * ex < 0:  # DXF arcs run counterclockwise.
                        start, end = end, start
                    arc = ConstructionArc.from_3p(tuple(start), tuple(end), tuple(half))
                    arc.add_to_layout(space, dxfattribs={"layer": "CUT"})
                    box = arc.bounding_box
                    bounds.extend((box.extmin, box.extmax))
            else:
                dx, dy = (points - points[0]).T
                if curve.GetType() == GeomAbs_Line or abs(dx[-1] * dy - dy[-1] * dx).max() < 1e-6:
                    space.add_line(points[0], points[-1], dxfattribs={"layer": "CUT"})
                    bounds.extend((points[0], points[-1]))
                else:
                    space.add_lwpolyline(points, dxfattribs={"layer": "CUT"})
                    bounds.append(points)
        if face.kind == GeomAbs_Cylinder:
            along = np.concatenate([(_points(edge) - face.origin) @ face.axis for _, edge, _ in around[i]])
            ends = np.array([[0, along.min()], [0, along.max()]]) @ turn.T + shift
            way = "down" if face.out > 0 else "up"
            space.add_line(*ends, dxfattribs={"layer": f"BEND_{way.upper()}"})
            # Measured outside, as the press brake and the customer do: a flap that no other bend follows.
            reach = (inner(face) + thick) * math.tan(min(face.angle, math.pi / 2) / 2)
            flaps = [float(np.ptp(np.concatenate([_points(edge) for _, edge, _ in around[j]]) @ np.cross(faces[j].n, face.axis))) + reach
                     for j in {j for e, _, j in around[i] if e in folds and j in placed and faces[j].kind == GeomAbs_Plane}
                     if j != root and sum(e in folds for e, _, _ in around[j]) == 1]
            bends.append({**({"flange_outside_mm": round(flaps[0], 2)} if flaps else {}), "angle_deg": round(math.degrees(face.angle), 2), "inner_radius_mm": round(inner(face), 3),
                          "direction": way, "length_mm": round(float(np.ptp(along)), 2)})
    if (spot := _crossing(lines)) is not None:
        raise NotASheet(f"The flat pattern overlaps itself near ({spot[0]:.1f}, {spot[1]:.1f}). The part needs a relief or a gap there.")
    every = np.vstack(bounds)
    doc.saveas(target)
    return {"sheet": {"thickness_mm": thick, "size_mm": np.ptp(every, axis=0).round(2).tolist(), "bends": len(bends), "k_factor": k_factor,
                      "cut_length_mm": round(float(sum(np.linalg.norm(np.diff(p, axis=0), axis=1).sum() for p in lines)), 1),
                      "pierces": _pierces(lines), "volume_mm3": round(props.Mass(), 1)},
            "bends": bends, "uneven_holes": int(uneven), "volume_off_percent": round(100 * (ratio - 1), 2)}


if __name__ == "__main__":
    try:
        said = unfold(sys.argv[1], sys.argv[2], float(sys.argv[3]))
    except NotASheet as exc:
        said = {"problem": str(exc)}
    print(json.dumps(said))
