"""Shortest distances to STEP supports with planar line and circular trims."""
from collections.abc import Callable
from io import BytesIO

import numpy as np


def _shapes(shape, kind):
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    shapes = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, shapes)
    return [shapes.FindKey(i) for i in range(1, shapes.Size() + 1)]


def _bbox(shape, legacy):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    if legacy:
        BRepBndLib.Add_s(shape, box)
    else:
        BRepBndLib.AddOptimal_s(shape, box, False, False)
    return [round(x, 7) for x in box.Get()]


def _match(candidates, binding):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED
    from OCP.TopoDS import TopoDS

    # Recipe bindings round coordinates to seven decimals. IDs alone are
    # traversal-dependent and cannot disambiguate coincident geometry.
    matches = []
    bbox = [round(x, 7) for x in binding["bbox"]]
    boundary = sorted([round(x, 7) for x in box] for box in binding["boundary"])
    for candidate in candidates:
        face = TopoDS.Face_s(candidate)
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Plane:
            continue
        plane = surface.Plane()
        normal = np.array(plane.Axis().Direction().Coord())
        if face.Orientation() == TopAbs_REVERSED:
            normal *= -1
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        if (np.allclose(normal, binding["normal"], atol=1e-7, rtol=0)
                and np.isclose(props.Mass(), binding["area_mm2"], atol=0, rtol=1e-9)):
            edges = _shapes(face, TopAbs_EDGE)
            # A face and all its trims must use the same topology convention.
            for legacy in (False, True):
                if (edges and _bbox(face, legacy) == bbox
                        and sorted(_bbox(edge, legacy) for edge in edges) == boundary):
                    matches.append((face, plane, edges))
                    break
    if len(matches) != 1:
        raise ValueError(f"Expected one matching planar support for {binding['id']}, got {len(matches)}")
    return matches[0]


def _side(ax, ay, dx, dy, x, y):
    # Match the ray test's half-open convention even on the chord itself.
    return x < ax + (y - ay) * dx / dy if dy else y >= ay


def _planar_distance(face, plane, edges):
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS

    if not BRepCheck_Analyzer(face).IsValid():
        raise ValueError("Invalid planar support")
    origin = np.array(plane.Location().Coord())
    frame = np.array([axis.Direction().Coord() for axis in (plane.XAxis(), plane.YAxis(), plane.Axis())])

    def xy(point):
        return frame[:2] @ (point.Coord() - origin)

    trims = []
    for shape in edges:
        edge = TopoDS.Edge_s(shape)
        curve = BRepAdaptor_Curve(edge)
        # Shared vertices make the half-open crossing test consistent at joins.
        a = xy(BRep_Tool.Pnt_s(TopExp.FirstVertex_s(edge)))
        b = xy(BRep_Tool.Pnt_s(TopExp.LastVertex_s(edge)))
        arc = None
        if curve.GetType() == GeomAbs_Circle:
            center = xy(curve.Circle().Location())
            radius = curve.Circle().Radius()
            mid = xy(curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2))
            direction = (mid - center) / radius
            arc = center, radius, direction, (a - center) @ direction, mid
        elif curve.GetType() != GeomAbs_Line or np.array_equal(a, b):
            raise ValueError("Support trims must be straight segments or circular arcs")
        trims.append((a, b, arc))

    def distance(points):
        x, y, z = ((points - origin) @ frame.T).T
        inside = np.zeros(len(x), dtype=bool)
        nearest = np.full(len(x), np.inf)
        for (ax, ay), (bx, by), arc in trims:
            dx, dy = bx - ax, by - ay
            side = _side(ax, ay, dx, dy, x, y)
            inside ^= ((ay > y) != (by > y)) & side
            if arc is None:
                t = np.clip(((x - ax) * dx + (y - ay) * dy) / (dx*dx + dy*dy), 0, 1)
                d = np.hypot(x - ax - t*dx, y - ay - t*dy)
            else:
                # Replace the chord by toggling the disk segment on the arc
                # side. The same side test on the radial projection tells
                # whether the closest circle point lies on this arc.
                (cx, cy), radius, (ux, uy), cutoff, mid = arc
                r = np.hypot(x - cx, y - cy)
                d = abs(r - radius)
                segment = r <= radius
                if dx or dy:
                    segment &= side == _side(ax, ay, dx, dy, *mid)
                    along = (x - cx) * ux + (y - cy) * uy
                    ends = np.minimum(np.hypot(x - ax, y - ay), np.hypot(x - bx, y - by))
                    d = np.where(along * radius >= cutoff * r, d, ends)
                inside ^= segment
            nearest = np.minimum(nearest, d)
        return np.hypot(z, np.where(inside, 0, nearest))

    return distance


def support_distance(step: bytes, faces: list[dict]) -> Callable[[np.ndarray], np.ndarray]:
    """Bind planar supports now; return union distance in mm for global (N, 3) points."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_FACE

    if not faces or len({face["id"] for face in faces}) != len(faces):
        raise ValueError("Expected distinct support faces")
    reader = STEPControl_Reader()
    if reader.ReadStream("support.step", BytesIO(step)) != IFSelect_RetDone or not reader.TransferRoots():
        raise ValueError("Unable to read STEP supports")
    candidates = _shapes(reader.OneShape(), TopAbs_FACE)
    matches = [_match(candidates, binding) for binding in faces]
    if any(face.IsSame(other) for i, (face, _, _) in enumerate(matches)
           for other, _, _ in matches[:i]):
        raise ValueError("Expected distinct support faces")
    distances = [_planar_distance(*match) for match in matches]

    def distance(points):
        points = np.asarray(points, dtype=float)
        if points.ndim != 2 or points.shape[1] != 3 or not np.isfinite(points).all():
            raise ValueError("Expected finite (N, 3) support query points")
        return np.minimum.reduce([evaluate(points) for evaluate in distances])

    return distance
