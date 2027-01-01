"""Find what changed between two STEP files: ``python step_diff.py old.step new.step out.json``.

Surfaces are compared one by one: a surface is unchanged where it lies on a surface of the other file. No solid is cut
from another, because that fails on the nearly coincident faces that two revisions of one part consist of.
Runs as its own process, because a damaged file can crash or stall OpenCASCADE.
"""

from __future__ import annotations

import base64
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import permutations, product

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import GeomAbs_C0, GeomAbs_Cylinder, GeomAbs_Plane
from OCP.gp import gp_Pnt, gp_Trsf
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.ShapeAnalysis import ShapeAnalysis_Surface
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_OUT, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape
from scipy.optimize import linear_sum_assignment
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

SAMPLES = 160000  # points that are tested per file, shared between the surfaces without an equal partner


@dataclass(eq=False)
class Face:
    shape: object
    solid: int
    kind: int
    area: float
    rim: float
    centre: np.ndarray
    inertia: np.ndarray
    box: np.ndarray
    corners: np.ndarray = None  # (n, 3, 3) triangles that point outwards
    uv: np.ndarray = None
    changed: np.ndarray = None  # per triangle
    lost: float = 0.0  # share of the area that lies on no surface of the other file
    row: int = -1
    axis: np.ndarray = None  # of a cylinder, or the outward normal of a plane
    origin: np.ndarray = None
    radius: float = 0.0
    inward: bool = False
    span: tuple = (0.0, 0.0)
    sweep: float = 0.0
    _locate: object = field(default=None, repr=False)

    @property
    def touched(self) -> bool:
        return self.changed is not None and bool(self.changed.any())

    @property
    def replaced(self) -> bool:
        """Whether nothing of the surface is left, as opposed to a surface that only became larger or smaller."""
        return self.lost > 0.98

    def holds(self, points: np.ndarray, tol: float) -> np.ndarray:
        """Which points lie on this face."""
        if self._locate is None:
            self._locate = (ShapeAnalysis_Surface(BRep_Tool.Surface_s(self.shape)), BRepTopAdaptor_FClass2d(self.shape, 1e-7))
        surface, inside = self._locate
        found = np.zeros(len(points), bool)
        # A plane or cylinder tells the distance at once, which saves most of the costly projections.
        if self.kind == int(GeomAbs_Plane):
            near = np.abs((points - self.origin) @ self.axis) <= tol
        elif self.kind == int(GeomAbs_Cylinder):
            near = np.abs(np.linalg.norm(np.cross(points - self.origin, self.axis), axis=1) - self.radius) <= tol
        else:
            near = np.ones(len(points), bool)
        for i in np.nonzero(near)[0].tolist():
            uv = surface.ValueOfUV(gp_Pnt(*points[i].tolist()), 1e-7)
            found[i] = surface.Gap() <= tol and inside.Perform(uv, True) != TopAbs_OUT
        return found


def _array(p) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()])


def _measure(shape, solid: int) -> Face:
    surface = BRepAdaptor_Surface(shape)
    mass, rim, box = GProp_GProps(), GProp_GProps(), Bnd_Box()
    BRepGProp.SurfaceProperties_s(shape, mass)
    BRepGProp.LinearProperties_s(shape, rim)
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    m = mass.MatrixOfInertia()
    face = Face(shape, solid, int(surface.GetType()), mass.Mass(), rim.Mass(), _array(mass.CentreOfMass()),
                np.array([m.Value(i, j) for i, j in ((1, 1), (2, 2), (3, 3), (1, 2), (1, 3), (2, 3))]), np.array(box.Get()))
    back = shape.Orientation() == TopAbs_REVERSED
    if surface.GetType() == GeomAbs_Plane:
        place = surface.Plane().Position()
        face.axis = _array(place.Direction()) * (-1 if back != (not place.Direct()) else 1)
        face.origin = _array(place.Location())
    elif surface.GetType() == GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        place = cylinder.Position()
        axis = _array(place.Direction())
        # One direction for every parallel axis, so that two of them can be compared.
        sign = 1 if axis[np.argmax(np.abs(axis) > 1e-6)] > 0 else -1
        face.axis, face.radius, face.inward = axis * sign, cylinder.Radius(), back != (not place.Direct())
        start = _array(place.Location())
        face.origin = start - face.axis * (start @ face.axis)
        ends = [sign * v + start @ face.axis for v in (surface.FirstVParameter(), surface.LastVParameter())]
        face.span, face.sweep = (min(ends), max(ends)), surface.LastUParameter() - surface.FirstUParameter()
    return face


def _read(path: str):
    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise ValueError("not_step")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        raise ValueError("empty")
    return shape


def _solids(shape) -> list:
    explorer, found = TopExp_Explorer(shape, TopAbs_SOLID), []
    while explorer.More():
        found.append(explorer.Current())
        explorer.Next()
    return found


class Part:
    def __init__(self, shape):
        self.shape, self.solids, self.faces = shape, _solids(shape), []
        for number, solid in enumerate(self.solids or [shape]):
            found = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(solid, TopAbs_FACE, found)
            self.faces += [_measure(TopoDS.Face_s(found.FindKey(i + 1)), number) for i in range(found.Extent())]
        if not self.faces:
            raise ValueError("empty")
        self.volumes = []
        for solid in self.solids:
            mass = GProp_GProps()
            BRepGProp.VolumeProperties_s(solid, mass)
            self.volumes.append(abs(mass.Mass()))
        self.centres = np.array([f.centre for f in self.faces])
        self.areas = np.array([f.area for f in self.faces])
        boxes = np.array([f.box for f in self.faces])
        self.low, self.high = boxes[:, :3].min(axis=0), boxes[:, 3:].max(axis=0)
        self.boxes = boxes

    @property
    def size(self) -> np.ndarray:
        return self.high - self.low

    def mesh(self, deflection: float) -> None:
        BRepMesh_IncrementalMesh(self.shape, deflection, False, 0.3)
        for face in self.faces:
            place = TopLoc_Location()
            mesh = BRep_Tool.Triangulation_s(face.shape, place)
            if mesh is None or not mesh.NbTriangles():
                face.corners, face.uv = np.zeros((0, 3, 3)), np.zeros((0, 3, 2))
                continue
            move = place.Transformation()
            nodes = range(1, mesh.NbNodes() + 1)
            points = np.array([_array(mesh.Node(i).Transformed(move)) for i in nodes])
            corners = np.array([mesh.Triangle(i + 1).Get() for i in range(mesh.NbTriangles())]) - 1
            if face.shape.Orientation() == TopAbs_REVERSED:
                corners = corners[:, ::-1]
            face.corners = points[corners]
            face.uv = np.array([(uv.X(), uv.Y()) for uv in map(mesh.UVNode, nodes)])[corners]


def _equal(a: Face, b: Face, tol: float) -> bool:
    spare = tol * (a.rim + 1e-9)
    if a.kind != b.kind or abs(a.area - b.area) > spare or np.abs(a.centre - b.centre).max() > 2 * tol:
        return False
    reach = np.abs(a.box - np.tile(a.centre, 2)).max() + tol
    return np.abs(a.box - b.box).max() <= 5 * tol and np.abs(a.inertia - b.inertia).max() <= 4 * a.area * reach * tol + 2 * spare * reach**2


def _pair(old: Part, new: Part, tol: float) -> tuple[set, set]:
    """Faces that are equal in both files, by number."""
    tree, same_old, same_new = cKDTree(new.centres), set(), set()
    for i, near in enumerate(tree.query_ball_point(old.centres, 4 * tol)):
        for j in near:
            if j not in same_new and _equal(old.faces[i], new.faces[j], tol):
                same_old.add(i)
                same_new.add(j)
                break
    return same_old, same_new


def _placement(old: Part, new: Part, tol: float) -> tuple[np.ndarray, np.ndarray] | None:
    """The quarter turns and shift that bring the new file onto the old one, if most surfaces agree on them.

    Another program or a new origin moves a whole part, and every surface would then count as changed.
    """
    if len(old.faces) * len(new.faces) > 4_000_000:
        return None
    close = (np.abs(old.areas[:, None] - new.areas[None]) <= tol * np.array([f.rim for f in old.faces])[:, None] + 1e-9)
    close &= np.array([f.kind for f in old.faces])[:, None] == np.array([f.kind for f in new.faces])[None]
    # Surfaces that many others equal say little about the placement and cost the most.
    close &= (close.sum(axis=1) <= 12)[:, None]
    left, right = np.nonzero(close)
    turns = [np.array(s)[:, None] * np.eye(3)[list(p)] for p in permutations(range(3)) for s in product((1, -1), repeat=3)]
    turns = sorted((t for t in turns if np.linalg.det(t) > 0), key=lambda t: -np.trace(t))
    grid, best = max(20 * tol, 0.01), (0, None, None)
    for turn in turns if len(left) else []:
        shift = old.centres[left] - new.centres[right] @ turn.T
        cells = np.round(shift / grid).astype(np.int64)
        kinds, where = np.unique(cells, axis=0, return_inverse=True)
        where = where.ravel()
        top = np.argmax(np.bincount(where, minlength=len(kinds)))
        near = np.abs(shift - np.median(shift[where == top], axis=0)).max(axis=1) <= grid
        votes = len(set(left[near].tolist()))
        if votes > best[0]:
            best = votes, turn, np.median(shift[near], axis=0)
    votes, turn, shift = best
    if votes >= max(3, 0.5 * min(len(old.faces), len(new.faces))):
        return turn, shift
    return _by_planes(old, new, turns, tol)


def _by_planes(old: Part, new: Part, turns: list, tol: float) -> tuple[np.ndarray, np.ndarray] | None:
    """The placement for a part that was changed all over: the one that lets most of the flat area coincide."""
    def table(part: Part) -> tuple:
        flat = [f for f in part.faces if f.kind == int(GeomAbs_Plane) and np.abs(f.axis).max() > 1 - 1e-9]
        return np.array([f.axis.round() for f in flat]), np.array([f.box for f in flat]), np.array([f.area for f in flat])

    (axis, box, area), (axis_new, box_new, area_new) = table(old), table(new)
    if not len(axis) or not len(axis_new):
        return None

    def shared(turn: np.ndarray, shift: np.ndarray | None) -> tuple[float, np.ndarray]:
        ends = np.stack([box_new[:, :3] @ turn.T, box_new[:, 3:] @ turn.T])
        low, high = ends.min(axis=0), ends.max(axis=0)
        same = axis @ (axis_new @ turn.T).T > 0.5
        if shift is None:
            shift = np.zeros(3)
            for k in range(3):
                i, j = np.nonzero(same & (np.abs(axis[:, k]) > 0.5)[:, None])
                if not len(i):
                    return 0.0, shift
                step = box[i, k] - low[j, k]
                cells, where = np.unique(np.round(step / (10 * tol)), return_inverse=True)
                shift[k] = np.median(step[where == np.argmax(np.bincount(where, np.minimum(area[i], area_new[j])))])
        cover = np.clip(np.minimum(box[:, None, 3:], (high + shift)[None]) - np.maximum(box[:, None, :3], (low + shift)[None]), 0, None)
        level = (np.abs(box[:, None, :3] - (low + shift)[None]) * np.abs(axis)[:, None]).sum(axis=2) <= 5 * tol
        faced = np.prod(np.where(np.abs(axis)[:, None] > 0.5, 1.0, cover), axis=2) * (same & level)
        return float(np.minimum(faced.sum(axis=1), area).sum()), shift

    here = shared(np.eye(3), np.zeros(3))[0]
    found = [(*shared(turn, None), turn) for turn in turns]
    most, shift, turn = max(found, key=lambda f: f[0])
    return (turn, shift) if most > max(1.3 * here, 0.25 * area.sum()) else None


def _halves(values: np.ndarray, order: np.ndarray) -> np.ndarray:
    """Cut triangles in two at the middle of the edge that ``order`` names first."""
    a, b, c = np.moveaxis(np.take_along_axis(values, order[:, :, None], axis=1), 1, 0)
    middle = (a + b) / 2
    return np.concatenate([np.stack([a, middle, c], axis=1), np.stack([middle, b, c], axis=1)])


def _on(part: Part, points: np.ndarray, tol: float) -> np.ndarray:
    """Which points lie on any surface of the part."""
    found = np.zeros(len(points), bool)
    if not len(points):
        return found
    low, high = points.min(axis=0) - tol, points.max(axis=0) + tol
    # The type numbers rise from planes to free forms, and a point that was found needs no costlier search.
    for i in sorted(np.nonzero(((part.boxes[:, :3] <= high) & (part.boxes[:, 3:] >= low)).all(axis=1))[0], key=lambda i: part.faces[i].kind):
        box = part.boxes[i]
        near = np.nonzero(~found & ((points >= box[:3] - tol) & (points <= box[3:] + tol)).all(axis=1))[0]
        if len(near):
            found[near] = part.faces[i].holds(points[near], tol)
        if found.all():
            break
    return found


# The centre of a triangle and three places near its corners.
_SPOTS = np.array([[1, 1, 1], [2.7, 0.15, 0.15], [0.15, 2.7, 0.15], [0.15, 0.15, 2.7]]) / 3


def _mark(part: Part, same: set, other: Part, tol: float, fine: float) -> None:
    """Mark the triangles of the surfaces without an equal partner that lie on no surface of the other file.

    Triangles are cut until each lies on one side of the border between old and new, or is small enough.
    """
    rest = [f for i, f in enumerate(part.faces) if i not in same]
    whole = sum(f.area for f in rest)
    for face in rest:
        surface, coarse = BRep_Tool.Surface_s(face.shape), max(fine, (face.area / 12) ** 0.5)
        corners, uv, kept, left = (
            face.corners, face.uv, [], max(400, SAMPLES * face.area / whole))
        while len(corners):
            points = np.array([_array(surface.Value(u, v)) for u, v in np.einsum("sk,tkd->tsd", _SPOTS, uv).reshape(-1, 2).tolist()])
            off = ~_on(other, points, tol).reshape(-1, len(_SPOTS))
            left -= off.size
            length = np.linalg.norm(corners - np.roll(corners, -1, axis=1), axis=2)
            mixed = off.any(axis=1) != off.all(axis=1)
            cut = length.max(axis=1) > np.where(mixed, fine, coarse)
            if left <= 0:
                cut[:] = False
            kept.append((corners[~cut], off[~cut, 0]))
            order = (length[cut].argmax(axis=1)[:, None] + np.arange(3)) % 3
            corners, uv = _halves(corners[cut], order), _halves(uv[cut], order)
        face.corners = np.concatenate([c for c, _ in kept]) if kept else face.corners
        face.changed = np.concatenate([c for _, c in kept]) if kept else np.zeros(0, bool)
        area = np.linalg.norm(np.cross(face.corners[:, 1] - face.corners[:, 0], face.corners[:, 2] - face.corners[:, 0]), axis=1)
        face.lost = float(area[face.changed].sum() / max(area.sum(), 1e-12))


@dataclass(eq=False)
class Round:
    """Cylindrical faces on one axis with one radius: a hole, a pin, or the rounding of an edge."""
    faces: list
    axis: np.ndarray
    origin: np.ndarray
    radius: float
    inward: bool
    span: tuple
    full: bool

    @property
    def touched(self) -> bool:
        return any(f.touched for f in self.faces)

    @property
    def middle(self) -> np.ndarray:
        return self.origin + self.axis * sum(self.span) / 2


def _rounds(part: Part, tol: float) -> list[Round]:
    groups = defaultdict(list)
    for face in part.faces:
        if face.kind == int(GeomAbs_Cylinder):
            for key, group in groups.items():
                other = group[0]
                if (key == (face.solid, face.inward) + key[2:] and abs(other.radius - face.radius) <= tol
                        and np.abs(other.axis - face.axis).max() < 1e-5 and np.linalg.norm(other.origin - face.origin) <= 5 * tol):
                    group.append(face)
                    break
            else:
                groups[(face.solid, face.inward, len(groups))].append(face)
    found = []
    for group in groups.values():
        group.sort(key=lambda f: f.span)
        runs = [[group[0]]]
        for face in group[1:]:
            if face.span[0] <= max(f.span[1] for f in runs[-1]) + tol:
                runs[-1].append(face)
            else:
                runs.append([face])
        for run in runs:
            span = min(f.span[0] for f in run), max(f.span[1] for f in run)
            # The sweep is averaged over the length, because a hole can be split along it as well as around it.
            sweep = sum(f.sweep * (f.span[1] - f.span[0]) for f in run) / max(span[1] - span[0], 1e-9)
            first = run[0]
            found.append(Round(run, first.axis, first.origin, first.radius, first.inward, span, sweep > 2 * np.pi - 0.02))
    return found


def _mm(value: float) -> float:
    return float(f"{value:.5g}")


class Rows:
    """The list of changes. Equal changes share one row and count up."""

    def __init__(self):
        self.rows: list[dict] = []

    def add(self, kind: str, faces: list, values: list | None = None, by=None) -> None:
        """``by``: the shift in x, y and z. It is kept only while every change in the row has the same one."""
        by = None if by is None else [_mm(v) + 0.0 for v in by]
        values = [_mm(v) for v in values or []]
        for number, row in enumerate(self.rows):
            if row["kind"] == kind and row["values"] == values and kind != "shape":
                row["count"] += 1
                if row.get("by") != by:
                    row.pop("by", None)
                break
        else:
            number = len(self.rows)
            self.rows.append({"kind": kind, "values": values, "count": 1, **({"by": by} if by else {})})
        for face in faces:
            face.row = number


def _free(faces) -> list:
    return [f for f in faces if f.touched and f.row < 0]


def _whole_solids(old: Part, new: Part, rows: Rows) -> None:
    """Solids of an assembly that were added, removed or moved."""
    if max(len(old.solids), len(new.solids)) < 2:
        return

    def loose(part: Part) -> dict[int, list]:
        groups = defaultdict(list)
        for face in part.faces:
            groups[face.solid].append(face)
        return {s: faces for s, faces in groups.items()
                if sum(f.area for f in faces if f.touched) > 0.7 * sum(f.area for f in faces)}

    before, after = loose(old), loose(new)
    middle = lambda faces: sum(f.centre * f.area for f in faces) / sum(f.area for f in faces)  # noqa: E731
    pairs = sorted((float(np.linalg.norm(middle(after[j]) - middle(before[i]))), i, j) for i in before for j in after
                   if abs(old.volumes[i] - new.volumes[j]) <= 1e-5 * old.volumes[i]
                   and abs(sum(f.area for f in before[i]) - sum(f.area for f in after[j])) <= 1e-5 * sum(f.area for f in before[i]))
    for distance, i, j in pairs:
        if i in before and j in after:
            by = middle(after[j]) - middle(before[i])
            rows.add("solid_moved", _free(before.pop(i)) + _free(after.pop(j)), [distance], by)
    # A solid that touches the box of one on the other side was reworked rather than replaced.
    box = lambda faces: np.concatenate([np.min([f.box[:3] for f in faces], axis=0), np.max([f.box[3:] for f in faces], axis=0)])  # noqa: E731
    reworked = {(i, j) for i in before for j in after if (a := box(before[i])) is not None and (b := box(after[j])) is not None
                and np.prod(np.clip(np.minimum(a[3:], b[3:]) - np.maximum(a[:3], b[:3]), 0, None))
                > 0.3 * min(np.prod(a[3:] - a[:3]), np.prod(b[3:] - b[:3]))}
    for kind, groups, taken in (("solid_removed", before, {i for i, _ in reworked}), ("solid_added", after, {j for _, j in reworked})):
        for number, faces in groups.items():
            if number not in taken:
                rows.add(kind, _free(faces), sorted(box(faces)[3:] - box(faces)[:3], reverse=True))


def _round_changes(old: list[Round], new: list[Round], rows: Rows, tol: float, far: float) -> None:
    left_old, left_new = list(old), list(new)

    def take(a: Round, b: Round) -> None:
        left_old.remove(a)
        left_new.remove(b)

    def coaxial(a: Round, b: Round) -> bool:
        return (a.inward == b.inward and a.full == b.full and np.abs(a.axis - b.axis).max() < 1e-4
                and np.linalg.norm(a.origin - b.origin) <= 5 * tol)

    def overlap(a: Round, b: Round) -> float:
        return min(a.span[1], b.span[1]) - max(a.span[0], b.span[0])

    name = lambda r: ("hole" if r.inward else "pin") if r.full else "rounding"  # noqa: E731
    size = lambda r: 2 * r.radius if r.full else r.radius  # noqa: E731
    free = lambda *rounds: _free(f for r in rounds for f in r.faces)  # noqa: E731

    # The same axis: first the same radius, then another one.
    pairs = sorted(((abs(a.radius - b.radius) > tol, -overlap(a, b), i, j) for i, a in enumerate(old) for j, b in enumerate(new)
                    if coaxial(a, b) and overlap(a, b) > tol))
    for resized, _, i, j in pairs:
        a, b = old[i], new[j]
        if a not in left_old or b not in left_new:
            continue
        take(a, b)
        if not free(a, b):
            continue
        if resized:
            rows.add(f"{name(a)}_size", free(a, b), [size(a), size(b)])
        elif a.full and abs((a.span[1] - a.span[0]) - (b.span[1] - b.span[0])) > 2 * tol:
            rows.add(f"{name(a)}_length", free(a, b), [size(a), a.span[1] - a.span[0], b.span[1] - b.span[0]])

    left_old, left_new = ([r for r in rounds if free(r)] for rounds in (left_old, left_new))
    # A rounding with another radius has another axis, which moves by less than twice the difference.
    for a in [r for r in left_old if not r.full]:
        near = [b for b in left_new if not b.full and b.inward == a.inward and np.abs(a.axis - b.axis).max() < 1e-4 and overlap(a, b) > tol
                and tol < abs(a.radius - b.radius) and np.linalg.norm(a.origin - b.origin) <= 2 * abs(a.radius - b.radius)]
        if near:
            b = min(near, key=lambda b: np.linalg.norm(a.origin - b.origin))
            take(a, b)
            rows.add("rounding_size", free(a, b), [a.radius, b.radius])

    before, after = [r for r in left_old if r.full], [r for r in left_new if r.full]
    if before and after:
        cost = np.array([[np.linalg.norm(a.middle - b.middle) if a.inward == b.inward and abs(a.radius - b.radius) <= tol
                          and np.abs(a.axis - b.axis).max() < 1e-4 else 1e12 for b in after] for a in before])
        for i, j in zip(*linear_sum_assignment(cost)):
            if cost[i, j] < far:
                take(before[i], after[j])
                rows.add(f"{name(before[i])}_moved", free(before[i], after[j]), [size(before[i]), cost[i, j]],
                         after[j].middle - before[i].middle)
    for rounds, word in ((left_old, "removed"), (left_new, "added")):
        for r in rounds:
            if r.full:
                rows.add(f"{name(r)}_{word}", free(r), [size(r)])


def _absorb(rows: Rows, faces: list, tol: float) -> None:
    """The bottom of a hole belongs to the hole."""
    boxes = defaultdict(list)
    for face in faces:
        if face.row >= 0 and rows.rows[face.row]["kind"].startswith(("hole", "pin")):
            boxes[face.row].append(face)
    for face in _free(faces):
        for row, owners in boxes.items():
            if any((face.box[:3] >= o.box[:3] - tol).all() and (face.box[3:] <= o.box[3:] + tol).all() for o in owners):
                face.row = row
                break


def _flat_moves(old: Part, new: Part, rows: Rows, tol: float, far: float) -> None:
    """Flat faces that were shifted along their normal."""
    flat = lambda part: [f for f in _free(part.faces) if f.kind == int(GeomAbs_Plane) and f.replaced]  # noqa: E731
    before, after, pairs = flat(old), flat(new), []
    for a in before:
        for b in after:
            if np.abs(a.axis - b.axis).max() > 1e-4:
                continue
            step = float((b.centre - a.centre) @ a.axis)
            aside = np.linalg.norm(b.centre - a.centre - step * a.axis)
            across = max(np.linalg.norm(f.box[3:] - f.box[:3]) for f in (a, b))
            if tol < abs(step) < far and aside < 0.25 * across and 0.5 < a.area / b.area < 2:
                pairs.append((abs(step) + 4 * aside + across * abs(np.log(a.area / b.area)), step, a, b))
    for _, step, a, b in sorted(pairs, key=lambda p: p[0]):
        if a.row < 0 and b.row < 0:
            rows.add("face_out" if step > 0 else "face_in", [a, b], [abs(step)])


def _follow(old: Part, new: Part, rows: Rows, tol: float) -> None:
    """Surfaces that only became longer or shorter, and edge roundings that moved along, belong to the change next to them."""
    moved = [[(f.axis, f.radius) for f in _free(part.faces) if f.kind == int(GeomAbs_Cylinder)] for part in (new, old)]
    for part, others in ((old, moved[0]), (new, moved[1])):
        named = [f for f in part.faces if f.row >= 0]
        while named:  # what follows one change can carry others along
            boxes, found = np.array([f.box for f in named]), []
            for face in _free(part.faces):
                along = face.kind == int(GeomAbs_Cylinder) and any(
                    abs(radius - face.radius) <= tol and np.abs(axis - face.axis).max() < 1e-4 for axis, radius in others)
                near = np.nonzero(((boxes[:, :3] <= face.box[3:] + tol) & (boxes[:, 3:] >= face.box[:3] - tol)).all(axis=1))[0]
                if len(near) and (along or not face.replaced):
                    face.row = named[near[0]].row
                    found.append(face)
            named = found


def _clusters(faces: list, gap: float) -> list[list]:
    """Faces that touch or nearly touch each other."""
    if not faces:
        return []
    points = [f.corners[f.changed].reshape(-1, 3) for f in faces]
    boxes = np.array([np.concatenate([p.min(axis=0), p.max(axis=0)]) for p in points])
    apart = np.maximum(boxes[:, None, :3], boxes[None, :, :3]) - np.minimum(boxes[:, None, 3:], boxes[None, :, 3:])
    count, label = connected_components(csr_matrix((apart <= gap).all(axis=2)), directed=False)
    return [[faces[i] for i in np.nonzero(label == k)[0]] for k in range(count)]


def _rest(old: Part, new: Part, rows: Rows, gap: float) -> None:
    """Every other changed surface, grouped by place, so that nothing found stays unlisted.

    New lettering or a reworked corner consists of many small shifts. They become one entry too.
    """
    plain = ("face", "rounding")
    loose = [f for part in (old, new) for f in part.faces if f.touched and (f.row < 0 or rows.rows[f.row]["kind"].startswith(plain))]
    whole = [f for f in loose if f.replaced]
    clusters = _clusters(whole, gap)
    where = {id(f): k for k, faces in enumerate(clusters) for f in faces}
    spread = defaultdict(set)
    for face in whole:
        spread[face.row].add(where[id(face)])
    for faces in clusters:
        named = {f.row for f in faces if f.row >= 0}
        # A move that also shows elsewhere, such as a longer plate, keeps its own entry.
        if any(f.row < 0 for f in faces) or len(named) > 2:
            for face in faces:
                if face.row < 0 or len(spread[face.row]) == 1 or len(named) > 2:
                    face.row = -1
    for faces in sorted(_clusters([f for f in whole if f.row < 0], gap), key=lambda c: -sum(f.area for f in c)):
        points = np.concatenate([f.corners.reshape(-1, 3) for f in faces])
        rows.add("shape", faces, sorted(points.max(axis=0) - points.min(axis=0), reverse=True))
    # What only became larger or smaller goes with the nearest change.
    named = [f for part in (old, new) for f in part.faces if f.row >= 0 and f.replaced]
    left = [f for f in loose if not f.replaced and (f.row < 0 or not any(n.row == f.row for n in named))]
    if named:
        tree = cKDTree(np.concatenate([n.corners.mean(axis=1) for n in named]))
        owner = np.concatenate([np.full(len(n.corners), n.row) for n in named])
        for face in left:
            near = owner[tree.query(face.corners[face.changed].mean(axis=1))[1]]
            face.row = int(np.bincount(near).argmax())
    else:
        for faces in _clusters(left, gap):
            points = np.concatenate([f.corners[f.changed].reshape(-1, 3) for f in faces])
            rows.add("shape", faces, sorted(points.max(axis=0) - points.min(axis=0), reverse=True))
    used = Counter(f.row for part in (old, new) for f in part.faces if f.row >= 0)
    keep = [i for i in range(len(rows.rows)) if used[i]]
    for part in (old, new):
        for face in part.faces:
            face.row = keep.index(face.row) if face.row >= 0 else -1
    rows.rows = [rows.rows[i] for i in keep]


def _edges(shape, deflection: float) -> np.ndarray:
    """The edges that a drawing would show, as pairs of points. Seams and smooth transitions are left out."""
    BRepLib.EncodeRegularity_s(shape, 0.02)
    found, lines = TopTools_IndexedMapOfShape(), [np.zeros((0, 3))]
    TopExp.MapShapes_s(shape, TopAbs_EDGE, found)
    for i in range(found.Extent()):
        edge = TopoDS.Edge_s(found.FindKey(i + 1))
        if BRep_Tool.Degenerated_s(edge) or BRep_Tool.MaxContinuity_s(edge) != GeomAbs_C0:
            continue
        curve = GCPnts_TangentialDeflection(BRepAdaptor_Curve(edge), 0.3, deflection)
        points = np.array([_array(curve.Value(k + 1)) for k in range(curve.NbPoints())])
        lines.append(np.stack([points[:-1], points[1:]], axis=1).reshape(-1, 3))
    return np.concatenate(lines)


def _pack(points: np.ndarray, centre: np.ndarray) -> str:
    return base64.b64encode((points - centre).astype("<f4").tobytes()).decode()


def compare(before: str, after: str) -> dict:
    parts = []
    for side, path in (("old", before), ("new", after)):
        try:
            parts.append(Part(_read(path)))
        except ValueError as exc:
            return {"status": "error", "code": str(exc), "side": side}
    old, new = parts
    diagonal = float(np.linalg.norm(np.maximum(old.size, new.size)))
    tol = max(1e-3, 2e-6 * diagonal)
    same_old, same_new = _pair(old, new, tol)
    placed = None
    # When one solid of an assembly lies where it was, the others moved and not the whole file.
    stayed = len(old.solids) > 1 and {f.solid for i, f in enumerate(old.faces) if i in same_old} - {
        f.solid for i, f in enumerate(old.faces) if i not in same_old}
    if not stayed and len(same_old) < 0.5 * min(len(old.faces), len(new.faces)) and (found := _placement(old, new, tol)):
        turn, shift = found
        move = gp_Trsf()
        move.SetValues(*(float(v) for v in np.column_stack([turn, shift]).ravel()))
        moved = Part(new.shape.Moved(TopLoc_Location(move)))
        new, (same_old, same_new) = moved, _pair(old, moved, tol)
        placed = {"turned": bool(np.trace(turn) < 2.5), "shift_mm": [_mm(-v) for v in turn.T @ shift]}

    for part in (old, new):
        part.mesh(diagonal * 1e-3)
    _mark(old, same_old, new, tol, diagonal / 300)
    _mark(new, same_new, old, tol, diagonal / 300)

    rows = Rows()
    _whole_solids(old, new, rows)
    _round_changes(_rounds(old, tol), _rounds(new, tol), rows, tol, 0.2 * diagonal)
    _absorb(rows, old.faces + new.faces, 5 * tol)
    _flat_moves(old, new, rows, tol, 0.2 * diagonal)
    _follow(old, new, rows, 5 * tol)
    _rest(old, new, rows, 0.02 * diagonal)

    volume = [sum(p.volumes) for p in (old, new)]
    centre, ratio = (new.low + new.high) / 2, new.size / np.maximum(old.size, 1e-9)
    shown = {"same": _pack(np.concatenate([f.corners if f.changed is None else f.corners[~f.changed] for f in new.faces]), centre),
             "edges": _pack(_edges(new.shape, diagonal * 1e-3), centre)}
    for number, row in enumerate(rows.rows):
        row["box"] = []
        for name, part in (("gone", old), ("new", new)):
            pieces = [f.corners[f.changed] for f in part.faces if f.row == number and f.touched]
            row[name] = _pack(np.concatenate(pieces), centre) if pieces else ""
            row["box"] += [p.reshape(-1, 3) for p in pieces]
        if row["box"]:  # where the change lies, in the coordinates of the old file
            points = np.concatenate(row["box"])
            row["box"] = [[_mm(v) for v in end] for end in (points.min(axis=0), points.max(axis=0))]
    # Most telling first: whole solids, holes, faces, and then what has no simple name.
    order = ("solid", "hole", "pin", "face", "rounding", "shape")
    rows.rows.sort(key=lambda r: order.index(r["kind"].split("_")[0]))
    slack = tol * sum(p.areas.sum() for p in (old, new)) / 2
    return {
        "status": "completed", "changes": rows.rows, "placed": placed, "tolerance_mm": _mm(tol), **shown,
        # Surfaces can hardly agree while the volumes differ. If they do, the comparison missed something and says so.
        "unexplained": bool(not rows.rows and abs(volume[1] - volume[0]) > slack),
        # The share of the old surface that is still there.
        "kept": _mm(1 - sum(f.area * f.lost for f in old.faces) / old.areas.sum()),
        # One factor in every direction points to a mix of inches and millimetres.
        "scale": _mm(ratio.mean()) if np.ptp(ratio) < 1e-3 * ratio.mean() and abs(ratio.mean() - 1) > 0.01 else None,
        **{side: {"size_mm": [_mm(v) for v in p.size], "volume_mm3": _mm(v), "solids": len(p.solids), "faces": len(p.faces),
                  "same_faces": len(s)} for side, p, v, s in (("old", old, volume[0], same_old), ("new", new, volume[1], same_new))},
    }


if __name__ == "__main__":
    answer = compare(sys.argv[1], sys.argv[2])
    with open(sys.argv[3], "w", encoding="utf-8") as stream:
        json.dump(answer, stream)
