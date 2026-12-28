"""Exact B-Rep geometric checks for validation targets (#296).

Runs heavy OpenCASCADE operations in an isolated subprocess so the main backend
process is never blocked by boolean intersections or surface-surface extrema.
The runner uses OCP directly so it works in build123d/OCP environments without
assuming build123d is importable in the backend interpreter.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from . import warm_python
from .process_limits import MemoryCapExceeded, run_limited


_cache_lock = Lock()


@lru_cache(maxsize=16)
def _project_cache(scope: bytes) -> dict[str, float]:
    """Keep only pair fingerprints and unrounded common volumes."""
    return {}


_BREP_RUNNER_TEMPLATE = r'''"""Isolated OCP runner for exact B-Rep validation targets."""
import json
import math
import heapq
from functools import lru_cache
import sys
import time


def _import_ocp():
    try:
        from OCP.STEPControl import STEPControl_Reader
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopAbs import TopAbs_SOLID, TopAbs_FACE
        from OCP.TopoDS import TopoDS
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.BRep import BRep_Tool
        from OCP.GeomAdaptor import GeomAdaptor_Surface
        from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder
        from OCP.gp import gp_Pnt, gp_Dir
        return {
            "STEPControl_Reader": STEPControl_Reader,
            "IFSelect_RetDone": IFSelect_RetDone,
            "TopExp_Explorer": TopExp_Explorer,
            "TopAbs_SOLID": TopAbs_SOLID,
            "TopAbs_FACE": TopAbs_FACE,
            "TopoDS": TopoDS,
            "BRepGProp": BRepGProp,
            "GProp_GProps": GProp_GProps,
            "Bnd_Box": Bnd_Box,
            "BRepBndLib": BRepBndLib,
            "BRepAlgoAPI_Common": BRepAlgoAPI_Common,
            "BRepExtrema_DistShapeShape": BRepExtrema_DistShapeShape,
            "BRep_Tool": BRep_Tool,
            "GeomAdaptor_Surface": GeomAdaptor_Surface,
            "GeomAbs_Plane": GeomAbs_Plane,
            "GeomAbs_Cylinder": GeomAbs_Cylinder,
            "gp_Pnt": gp_Pnt,
            "gp_Dir": gp_Dir,
        }
    except Exception as exc:
        raise SystemExit(json.dumps({"error": f"OCP import failed: {exc}"}))


OCP = _import_ocp()


def _bbox_of(shape):
    box = OCP["Bnd_Box"]()
    try:
        OCP["BRepBndLib"].Add_s(shape, box)
    except AttributeError:
        OCP["BRepBndLib"].Add(shape, box)
    return list(box.Get())


def _surface_of(face):
    try:
        return OCP["BRep_Tool"].Surface_s(face)
    except AttributeError:
        return OCP["BRep_Tool"].Surface(face)


def _volume_of(shape):
    props = OCP["GProp_GProps"]()
    try:
        OCP["BRepGProp"].VolumeProperties_s(shape, props)
    except AttributeError:
        OCP["BRepGProp"].VolumeProperties(shape, props)
    return props.Mass()


def _cast_solid(s):
    try:
        return OCP["TopoDS"].Solid_s(s)
    except AttributeError:
        return OCP["TopoDS"].Solid(s)


def _cast_face(s):
    try:
        return OCP["TopoDS"].Face_s(s)
    except AttributeError:
        return OCP["TopoDS"].Face(s)


def _load_solids(step_path):
    reader = OCP["STEPControl_Reader"]()
    status = reader.ReadFile(str(step_path))
    if status != OCP["IFSelect_RetDone"]:
        raise RuntimeError(f"STEP read failed (status={status})")
    if reader.TransferRoots() != reader.NbRootsForTransfer():
        raise RuntimeError("incomplete STEP transfer")
    shape = reader.OneShape()
    solids = []
    exp = OCP["TopExp_Explorer"](shape, OCP["TopAbs_SOLID"])
    while exp.More():
        solids.append(_cast_solid(exp.Current()))
        exp.Next()
    return solids


def _solid_info(solid):
    try:
        box = _bbox_of(solid)
        if not all(map(math.isfinite, box)) or any(box[i] >= box[i + 3] for i in range(3)):
            box = None
    except Exception:
        box = None
    return {"shape": solid, "bbox": box}


def _match_solid_index(part_ref, solids_info, topo_solids):
    """Integer references are STEP indices. Names require a unique geometric match."""
    if isinstance(part_ref, int):
        return part_ref if 0 <= part_ref < len(solids_info) else None
    name = str(part_ref or "").lower()
    if not name:
        return None
    matches = [s for s in topo_solids if name in (
        str(s.get("name") or "").lower(), str(s.get("id") or "").lower()
    )]
    if not matches:
        matches = [s for s in topo_solids if name in str(s.get("name") or "").lower()]
    if len(matches) != 1:
        return None
    return _match_box_index(matches[0].get("bounding_box"), solids_info, topo_solids)


def _match_box_index(box, solids_info, topo_solids):
    # Legacy topology coordinates are rounded to four decimal places. Require
    # uniqueness both ways: stale leaves can claim the same STEP solid.
    indices = [i for i, info in enumerate(solids_info) if _same_box(box, info["bbox"])]
    if len(indices) != 1:
        return None
    bounds = solids_info[indices[0]]["bbox"]
    if sum(_same_box(s.get("bounding_box"), bounds) for s in topo_solids) != 1:
        return None
    return indices[0]


def _same_box(box, bounds):
    return (isinstance(box, list) and len(box) == 6 and bounds is not None
            and all(isinstance(x, (int, float)) and abs(x - y) <= 1e-4
                    for x, y in zip(box, bounds)))


def _oriented_bounds(shape):
    try:
        from OCP.Bnd import Bnd_OBB

        box = Bnd_OBB()
        # Ignore display meshes and include STEP shape tolerances.
        OCP["BRepBndLib"].AddOBB_s(shape, box, False, False, True)
        if not box.IsVoid() and math.isfinite(box.SquareExtent()):
            return box
    except Exception:
        pass  # An unavailable bound cannot exclude a pair.
    return None


def _assembly_targets(solids_info, limit):
    # Sweep actual STEP bounds, never cached topology. Keep only the best
    # candidates; missing bounds cannot prove separation.
    boxes = [info["bbox"] for info in solids_info]
    adaptive = limit == "auto"
    if adaptive:
        limit = 128

    @lru_cache(maxsize=None)
    def oriented(i):
        return _oriented_bounds(solids_info[i]["shape"])

    order = sorted(range(len(boxes)), key=lambda i: boxes[i][0] if boxes[i] else -math.inf)
    candidates = 0
    best = []
    for pos, i in enumerate(order):
        a = boxes[i]
        for k in range(pos + 1, len(order)):
            j = order[k]
            b = boxes[j]
            if a and b:
                if b[0] > a[3]:
                    break
                depths = [min(a[d+3], b[d+3]) - max(a[d], b[d]) for d in range(3)]
                if min(depths) < 0:
                    continue
                if adaptive:
                    u, v = oriented(i), oriented(j)
                    if u is not None and v is not None and u.IsOut(v):
                        continue
                score = min(depths)
            else:
                score = 0
            candidates += 1
            pair = (score, i, j)
            if len(best) < limit:
                heapq.heappush(best, pair)
            elif limit and pair > best[0]:
                heapq.heapreplace(best, pair)
    targets = [
        {"id": f"brep_no_interference_{k:03d}", "kind": "no_interference",
         "part_a": i, "part_b": j}
        for k, (_, i, j) in enumerate(sorted(best, reverse=True))
    ]
    return targets, candidates


def _cylindrical_faces(shape):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.gp import gp_Lin, gp_Vec

    exp = OCP["TopExp_Explorer"](shape, OCP["TopAbs_FACE"])
    while exp.More():
        face = _cast_face(exp.Current())
        surface = BRepAdaptor_Surface(face, True)
        if surface.GetType() == OCP["GeomAbs_Cylinder"]:
            cyl = surface.Cylinder()
            axis = gp_Lin(cyl.Axis())
            # On a cylinder V is signed axial distance, bounded by the face trims.
            bounds = surface.FirstVParameter(), surface.LastVParameter()
            if not all(map(math.isfinite, bounds)) or bounds[0] >= bounds[1]:
                raise ValueError("invalid cylinder extent")
            direction = gp_Vec(axis.Direction())
            ends = [axis.Location().Translated(direction.Multiplied(v)) for v in bounds]
            # The outward normal of a bore points at its axis.
            is_bore = (face.Orientation() == TopAbs_REVERSED) == cyl.Position().Direct()
            yield face, (axis, ends, cyl.Radius(), is_bore)
        exp.Next()


def _full_cylinder_band(face, axis, other_ends, *, split_rims=False):
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BSplineCurve, GeomAbs_Circle, GeomAbs_Line
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.gp import gp_Vec

    # Work in this face's V coordinates, including when the other axis is reversed.
    surface = BRepAdaptor_Surface(face, True)
    first, last = surface.FirstVParameter(), surface.LastVParameter()
    direction = gp_Vec(axis.Direction())
    start, stop = sorted(gp_Vec(axis.Location(), p).Dot(direction) for p in other_ends)
    lo, hi = max(first, start), min(last, stop)
    if not math.isfinite(start) or not math.isfinite(stop) or lo >= hi:
        return False

    # Two full rims bound a connected cylindrical face. Use topology rather
    # than exact UV endpoint equality (STEP seams can differ by roundoff).
    # A paired seam inside the band witnesses material; without another
    # boundary there, the whole open band must belong to this face.
    seams = []
    rims = []
    arcs = [[], []]
    cuts = []
    edges = OCP["TopExp_Explorer"](face, TopAbs_EDGE)
    while edges.More():
        edge = OCP["TopoDS"].Edge_s(edges.Current())
        curve = BRepAdaptor_Curve(edge)
        trim = BRepAdaptor_Curve2d(edge, face)
        if trim.GetType() == GeomAbs_Line:
            vs = [trim.Value(t).Y() for t in (trim.FirstParameter(), trim.LastParameter())]
        elif trim.GetType() == GeomAbs_BSplineCurve:
            # Positive-weight B-splines lie in their control hull. Even poles
            # outside the trimmed parameter interval are conservative here.
            spline = trim.BSpline()
            vs = [spline.Pole(i).Y() for i in range(1, spline.NbPoles() + 1)]
        else:
            return False
        if not all(map(math.isfinite, vs)):
            return False
        low, high = min(vs), max(vs)
        if OCP["BRep_Tool"].IsClosed_s(edge, face):
            if curve.GetType() != GeomAbs_Line or trim.GetType() != GeomAbs_Line:
                return False
            if low < hi and high > lo:
                seams.append(edge)
        elif split_rims:
            # Valid face, paired seam and no other boundaries: each end must
            # consist entirely of circular arcs making exactly one turn.
            if curve.GetType() != GeomAbs_Circle:
                return False
            side = int(abs(low - last) < abs(low - first))
            rim = (first, last)[side]
            if max(abs(low - rim), abs(high - rim)) > 1e-7:
                return False
            arcs[side].append(curve.LastParameter() - curve.FirstParameter())
        elif (curve.GetType() == GeomAbs_Circle and low == high
              and abs(curve.LastParameter() - curve.FirstParameter() - math.tau) <= 1e-12):
            rims.append(low)
        else:
            tol = OCP["BRep_Tool"].Tolerance_s(edge)
            cuts.append((low - tol, high + tol))
        edges.Next()
    if split_rims:
        return (len(seams) == 2 and seams[0].IsSame(seams[1])
                and all(abs(math.fsum(spans) - math.tau) <= 1e-10 for spans in arcs))
    if len(rims) != 2 or len(seams) != 2 or not seams[0].IsSame(seams[1]):
        return False

    # A loose control hull must not extend the face's UV bounds past a rim.
    bottom, top = sorted(rims)
    return bottom < hi and top > lo and all(
        bottom < low and high < top and (high < lo or low > hi)
        for low, high in cuts
    )


def _half_wall_sides(face, ends, radius):
    """Return both axial boundaries of an otherwise uncut half-cylinder."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
    from OCP.TopAbs import TopAbs_EDGE

    sides = []
    arcs = [[], []]
    edges = OCP["TopExp_Explorer"](face, TopAbs_EDGE)
    while edges.More():
        edge = OCP["TopoDS"].Edge_s(edges.Current())
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() == GeomAbs_Line:
            if abs(curve.LastParameter() - curve.FirstParameter() - ends[0].Distance(ends[1])) > 1e-7:
                return None
            sides.append(edge)
        elif curve.GetType() == GeomAbs_Circle:
            circle = curve.Circle()
            distances = [circle.Location().Distance(p) for p in ends]
            if min(distances) > 1e-7 or abs(circle.Radius() - radius) > 1e-7:
                return None
            arcs[distances.index(min(distances))].append(curve.LastParameter() - curve.FirstParameter())
        else:
            return None
        edges.Next()
    if (len(sides) == 2 and not sides[0].IsSame(sides[1])
            and all(abs(math.fsum(spans) - math.pi) <= 1e-10 for spans in arcs)):
        return sides
    return None


def _bore_tool(box, axis, ends, radius):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Vec

    # A blind pocket also has two complete rims. Sweep the entire disk
    # beyond both ends of the solid, not just between the requested rims.
    reach = 2 * math.dist(box[:3], box[3:])
    origin = ends[0].Translated(gp_Vec(axis.Direction()).Multiplied(-reach))
    return BRepPrimAPI_MakeCylinder(gp_Ax2(origin, axis.Direction()), radius, 2 * reach).Shape()


def _bore_clear(solid, box, axis, ends, radius):
    return _common_volume(solid, _bore_tool(box, axis, ends, radius)) == 0


def _bore_mismatch(solid, box, start, end, diameter):
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Vec

    p, q = gp_Pnt(*start), gp_Pnt(*end)
    direction = gp_Dir(gp_Vec(p, q))
    line = gp_Lin(p, direction)
    candidate = None
    for face, (axis, ends, radius, bore) in _cylindrical_faces(solid):
        if not bore or max(axis.Distance(p), axis.Distance(q), *(line.Distance(x) for x in ends)) > 1e-6:
            continue
        lo, hi = sorted(gp_Vec(p, x).Dot(gp_Vec(direction)) for x in ends)
        if min(hi, p.Distance(q)) - max(lo, 0) <= 1e-6:
            continue
        a, b = [list(x.Coord()) for x in ends]
        if gp_Vec(*ends).Dot(gp_Vec(direction)) < 0:
            a, b = b, a
        offsets = math.dist(a, start), math.dist(b, end)
        if min(offsets) > 1e-6:
            continue
        if candidate is not None or not _full_cylinder_band(face, axis, ends):
            return None
        candidate = axis, ends, radius, a, b, offsets

    if candidate is None:
        return None
    axis, ends, radius, a, b, offsets = candidate
    mismatches = []
    if abs(2 * radius - diameter) > 1e-6:
        mismatches.append("diameter")
    if max(offsets) > 1e-6:
        mismatches.append("axial extent")
    passage = "clear" if _bore_clear(solid, box, axis, ends, radius) else "obstructed"
    return {"detail": f"{' and '.join(mismatches)} mismatch; passage at measured diameter {passage}",
            "measured": {"start_mm": a, "end_mm": b, "diameter_mm": 2 * radius}}


def _check_bore(solids_info, topo_solids, target):
    from OCP.BRepCheck import BRepCheck_Analyzer

    kind = target["kind"]
    expected = {key: target.get(key) for key in ("start_mm", "end_mm", "diameter_mm")}
    start, end, diameter = expected.values()
    if "part" in target:
        expected["part"] = target["part"]
    if target.keys() - {"kind", "id"} - expected.keys():
        raise ValueError(f"unsupported {kind} fields")
    if not isinstance(target["id"], str) or not target["id"].strip():
        raise ValueError(f"{kind} id must be a nonempty string")
    if (not all(isinstance(p, list) and len(p) == 3 for p in (start, end)) or start == end
            or not all(type(v) in (int, float) and math.isfinite(v) for v in (*start, *end, diameter))
            or diameter <= 0):
        raise ValueError(f"{kind} requires distinct finite XYZ triples and positive diameter_mm")
    index = 0
    if "part" in target:
        part = target["part"]
        if not isinstance(part, str) or not part.strip():
            raise ValueError(f"{kind} part must be a nonempty solid ID")
        leaves = [s for s in topo_solids if s.get("id") == part]
        if len(leaves) != 1:
            raise ValueError(f"{kind} part must identify exactly one leaf solid")
        index = _match_box_index(leaves[0].get("bounding_box"), solids_info, topo_solids)
        if index is None:
            raise ValueError(f"{kind} part has no unique STEP match")
    elif len(solids_info) != 1:
        raise ValueError(f"{kind} requires exactly one solid")
    solid, box = solids_info[index]["shape"], solids_info[index]["bbox"]
    if not box or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError(f"{kind} requires a valid bounded solid")

    pin = kind == "pin_passage"
    match = None
    halves = []
    for face, (axis, ends, radius, bore) in _cylindrical_faces(solid):
        if not bore or not pin and not abs(2 * radius - diameter) <= 1e-6:
            continue
        a, b = [list(p.Coord()) for p in ends]
        if not any(math.dist(x, start) <= 1e-6 and math.dist(y, end) <= 1e-6
                   for x, y in ((a, b), (b, a))):
            continue
        if not _full_cylinder_band(face, axis, ends, split_rims=pin):
            sides = _half_wall_sides(face, ends, radius) if pin else None
            if not sides:
                continue
            # Both boundaries must cancel on the original solid. Equal arc
            # spans alone cannot exclude a slot or disjoint partial walls.
            paired = any(
                abs(radius - r) <= 1e-7
                and all(any(p.Distance(q) <= 1e-7 for q in other_ends) for p in ends)
                and all(any(e.IsSame(f) and e.Orientation() != f.Orientation() for f in other)
                        for e in sides)
                for other, other_ends, r in halves)
            halves.append((sides, ends, radius))
            if not paired:
                continue
        if pin:
            if match is not None:
                raise ValueError("ambiguous pin passage rims")
            match = axis, ends, radius, a, b
            continue
        clear = _bore_clear(solid, box, axis, ends, radius)
        return {"status": "pass" if clear else "fail",
                "detail": "full inward through bore" if clear else "bore passage obstructed",
                "measured": {"start_mm": a, "end_mm": b, "diameter_mm": 2 * radius},
                "expected": expected}
    if pin:
        if match is None:
            return {"status": "fail", "expected": expected, "measured": None,
                    "detail": "no full inward cylinder matching both rims"}
        axis, ends, radius, a, b = match
        measured = {"start_mm": a, "end_mm": b, "bore_diameter_mm": 2 * radius,
                    "pin_diameter_mm": diameter}
        tool = _bore_tool(box, axis, ends, diameter / 2)
        if not (0 < radius < math.inf and BRepCheck_Analyzer(tool).IsValid() and _volume_of(tool) > 0):
            raise ValueError("invalid pin or bore geometry")
        common, volume = _intersection(solid, tool)
        if not BRepCheck_Analyzer(common).IsValid():
            raise ValueError("invalid pin intersection")
        measured["overlap_mm3"] = volume
        if volume > 0:
            bounds = _solid_info(common)["bbox"]
            if bounds:
                measured["overlap_world_bounds_mm"] = bounds
        # STEP round trips can shift nominally equal diameters by a few dozen ulps.
        roundoff = min(64 * math.ulp(2 * radius), 1e-10)
        clear = diameter - 2 * radius <= roundoff and volume == 0
        return {"status": "pass" if clear else "fail", "expected": expected, "measured": measured,
                "detail": "nominal centered pin passes selected solid" if clear else "centered pin blocked"}
    try:
        evidence = _bore_mismatch(solid, box, start, end, diameter)
    except Exception:
        # Optional geometry diagnostics must not turn a definite failure into unknown.
        evidence = None
    return {"status": "fail", "expected": expected, **(evidence or {
        "detail": "no full inward cylinder matching both rims and diameter", "measured": None})}


def _local_cylinders(shape, point):
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.gp import gp_Vec

    if not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("invalid fit solid")
    local = []
    for face, (axis, ends, radius, bore) in _cylindrical_faces(shape):
        direction = gp_Vec(axis.Direction())
        lo, hi = [gp_Vec(point, end).Dot(direction) for end in ends]
        distance = axis.Distance(point)
        if not all(map(math.isfinite, (lo, hi, distance, radius))) or radius <= 0:
            raise ValueError("invalid cylinder geometry")
        eps = 16 * math.ulp(max(radius, distance, abs(lo), abs(hi), *map(abs, point.Coord())))
        if lo < -eps and hi > eps and distance < radius - eps:
            local.append((face, axis, ends, radius, bore))
    return local


def _check_radial_fit(shape_a, shape_b, target):
    from OCP.gp import gp_Pnt, gp_Vec


    def finite(value):
        return type(value) in (int, float) and math.isfinite(value)

    coords = target.get("fit_point_mm")
    if not isinstance(coords, list) or len(coords) != 3 or not all(map(finite, coords)):
        raise ValueError("fit_point_mm must contain three finite numbers")
    frame = target.get("fit_point_frame", "world")
    if frame not in ("world", "part_a_center", "part_b_center"):
        raise ValueError("fit_point_frame must be world, part_a_center or part_b_center")
    minimum = target.get("min_clearance_mm")
    maximum = target.get("max_clearance_mm")
    tolerance = target.get("tolerance_mm")
    if not finite(minimum) or minimum < 0:
        raise ValueError("min_clearance_mm must be finite and nonnegative")
    if "max_clearance_mm" in target and (not finite(maximum) or maximum < minimum):
        raise ValueError("max_clearance_mm must be finite and at least min_clearance_mm")
    if "tolerance_mm" in target and (not finite(tolerance) or tolerance < 0):
        raise ValueError("tolerance_mm must be finite and nonnegative")

    resolved = coords
    if frame != "world":
        anchor = shape_a if frame == "part_a_center" else shape_b
        box = OCP["Bnd_Box"]()
        OCP["BRepBndLib"].AddOptimal_s(anchor, box, False, False)
        bounds = box.Get()
        resolved = [(bounds[i] + bounds[i + 3]) / 2 + coords[i] for i in range(3)]
        if box.IsOpen() or not all(map(math.isfinite, resolved)):
            raise ValueError("fit_point_frame requires finite solid bounds and resolved coordinates")
    point = gp_Pnt(*resolved)
    local_a = _local_cylinders(shape_a, point)
    local_b = _local_cylinders(shape_b, point)
    pairs = [(a, b) for a in local_a for b in local_b if a[4] != b[4]]
    if len(pairs) != 1:
        raise ValueError("fit_point_mm must select exactly one bore and pin pair; for hollow shafts, "
                         "choose a point inside the shaft wall outside the inner bore in the shared span")
    a, b = pairs[0]
    face_a, axis_a, ends_a, radius_a, bore_a = a
    face_b, axis_b, ends_b, radius_b, _ = b
    if not axis_a.Direction().IsParallel(axis_b.Direction(), 1e-12):
        raise ValueError("fit requires parallel cylinder axes")
    if not (_full_cylinder_band(face_a, axis_a, ends_b)
            and _full_cylinder_band(face_b, axis_b, ends_a)):
        raise ValueError("fit requires complete cylindrical faces over the overlap")

    direction = gp_Vec(axis_a.Direction())
    lo_a, hi_a = [gp_Vec(point, p).Dot(direction) for p in ends_a]
    lo_b, hi_b = sorted(gp_Vec(point, p).Dot(direction) for p in ends_b)
    overlap = min(hi_a, hi_b) - max(lo_a, lo_b)
    offset = axis_a.Distance(axis_b.Location())
    bore, pin = (radius_a, radius_b) if bore_a else (radius_b, radius_a)
    min_gap = bore - pin - offset
    max_gap = bore - pin + offset
    if overlap <= 0 or not all(map(math.isfinite, (overlap, offset, min_gap, max_gap))):
        raise ValueError("invalid fit measurement")
    # Limit comparisons depend on local dimensions, not distance from world origin.
    eps = 16 * math.ulp(max(bore, pin, offset))
    expected = {"part_a": target["part_a"], "part_b": target["part_b"],
                "fit_point_mm": coords, "min_clearance_mm": minimum}
    if "fit_point_frame" in target:
        expected["fit_point_frame"] = frame
    passed = min_gap >= minimum - eps
    if maximum is not None:
        expected["max_clearance_mm"] = maximum
        passed = passed and max_gap <= maximum + eps
    if tolerance is not None:
        expected["max_axis_distance_mm"] = tolerance
        passed = passed and offset <= tolerance + eps
    result = {
        "status": "pass" if passed else "fail",
        "detail": (f"local fit: minimum radial clearance {min_gap:.9g} mm, "
                   f"maximum radial clearance {max_gap:.9g} mm, axis offset {offset:.9g} mm"),
        "measured": {"min_radial_clearance_mm": min_gap, "max_radial_clearance_mm": max_gap,
                     "axis_distance_mm": offset,
                     "bore_radius_mm": bore, "pin_radius_mm": pin,
                     "bore_part": "part_a" if bore_a else "part_b", "overlap_length_mm": overlap},
        "expected": expected,
    }
    if frame != "world":
        result["measured"]["resolved_fit_point_mm"] = resolved
    return result


def _planar_faces(shape):
    from OCP.TopAbs import TopAbs_REVERSED

    faces = []
    exp = OCP["TopExp_Explorer"](shape, OCP["TopAbs_FACE"])
    while exp.More():
        face = _cast_face(exp.Current())
        surf = _surface_of(face)
        adaptor = OCP["GeomAdaptor_Surface"](surf)
        if adaptor.GetType() == OCP["GeomAbs_Plane"]:
            plane = adaptor.Plane()
            normal = plane.Axis().Direction()
            if face.Orientation() == TopAbs_REVERSED:
                normal.Reverse()
            faces.append((face, plane.Location(), normal))
        exp.Next()
    return faces


def _fingerprint(shape):
    # Binary B-Rep includes placement, orientation, tolerances and internal faces.
    try:
        import hashlib
        import io
        from OCP import __version__
        from OCP.BinTools import BinTools

        stream = io.BytesIO()
        BinTools.Write_s(shape, stream)
        if stream.tell():
            return hashlib.sha256(__version__.encode() + stream.getvalue()).hexdigest()
    except Exception:
        pass  # No reliable key: run the Boolean normally.
    return None


@lru_cache()
def _common_volume(solid_a, solid_b):
    return _intersection(solid_a, solid_b)[1]


def _intersection(solid_a, solid_b):
    # Skipping a cached Boolean must not change later pairs' input tolerances.
    from OCP.TopTools import TopTools_ListOfShape

    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(solid_a)
    tools.Append(solid_b)
    op = OCP["BRepAlgoAPI_Common"]()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetNonDestructive(True)
    op.Build()
    if not op.IsDone() or (hasattr(op, "HasErrors") and op.HasErrors()):
        raise RuntimeError("boolean intersection failed")
    common = op.Shape()
    if common.IsNull():
        raise RuntimeError("null intersection shape")
    vol = _volume_of(common)
    if not math.isfinite(vol) or vol < 0:
        raise RuntimeError("invalid intersection volume")
    return common, vol


def _interference_result(vol):
    status = "pass" if vol <= 1e-6 else "fail"
    detail = (
        f"no interference (common volume {vol:.6f} mm^3)"
        if status == "pass"
        else f"solids interfere (common volume {vol:.6f} mm^3)"
    )
    return {"status": status, "detail": detail, "measured": round(vol, 6),
            "expected": {"intersection_volume_mm3": 0}}


def _check_clearance(a, b, lo, hi):
    expected = {"min_clearance_mm": lo, "max_clearance_mm": hi}
    for bound in (lo, hi):
        if bound is not None and (isinstance(bound, bool) or not math.isfinite(float(bound))
                                  or float(bound) < 0):
            raise ValueError("clearance bounds must be finite nonnegative numbers")
    if lo is None and hi is None:
        raise ValueError("clearance requires a minimum or maximum")
    if lo is not None and hi is not None and float(lo) > float(hi):
        raise ValueError("minimum clearance exceeds maximum")

    # Unsigned distance cannot distinguish contact from penetration. Only
    # disjoint STEP bounds let us skip the common-volume test.
    x, y = a["bbox"], b["bbox"]
    if not (x and y and any(x[i+3] < y[i] or y[i+3] < x[i] for i in range(3))):
        check = _interference_result(_common_volume(a["shape"], b["shape"]))
        if check["status"] == "fail":
            return {"status": "fail", "detail": "clearance invalid: " + check["detail"],
                    "measured": 0.0, "expected": expected}

    val = _distance(a["shape"], b["shape"])
    within = ((lo is None or val >= float(lo) - 1e-9)
              and (hi is None or val <= float(hi) + 1e-9))
    detail = f"clearance {val:.4f}mm {'within' if within else 'outside'} [{lo}, {hi}]mm"
    return {"status": "pass" if within else "fail", "detail": detail,
            "measured": round(val, 4), "expected": expected}


def _distance(a, b):
    dist_tool = OCP["BRepExtrema_DistShapeShape"](a, b)
    if not dist_tool.IsDone() or dist_tool.NbSolution() < 1:
        raise RuntimeError("clearance distance calculation failed")
    val = dist_tool.Value()
    if not math.isfinite(val) or val < 0:
        raise RuntimeError("invalid clearance distance")
    return val


def _motion_bodies(criteria, solids_info, leaves):
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE

    moving = set(criteria["moving_body_ids"])
    fixed = set(criteria["fixed_body_ids"])
    clearance = set(criteria["clearance_body_ids"])
    if (not moving or not clearance or moving & fixed or not clearance <= fixed
            or len(leaves) != len(solids_info) or len(moving | fixed) != len(leaves)):
        raise ValueError("Invalid motion groups or STEP solid count")
    bodies = {}
    for leaf in leaves:
        key = leaf["id"]
        index = _match_box_index(leaf.get("bounding_box"), solids_info, leaves)
        if index is None or key in bodies or key not in moving | fixed:
            raise ValueError("Missing or ambiguous STEP body mapping")
        info = solids_info[index]
        shape = info["shape"]
        if not BRepCheck_Analyzer(shape).IsValid() or not _volume_of(shape) > 0:
            raise ValueError("Invalid STEP solid")
        tolerance = max(OCP["BRep_Tool"].MaxTolerance_s(shape, kind)
                        for kind in (TopAbs_VERTEX, TopAbs_EDGE, TopAbs_FACE))
        if not math.isfinite(tolerance):
            raise ValueError("Invalid STEP tolerance")
        bodies[key] = (shape, info["bbox"], tolerance)
    return bodies


def _travel_clearance(criteria, solids_info, leaves, deadline):
    evaluations = 0
    budget = 512
    try:
        from collections import deque
        from itertools import product
        from OCP.gp import gp_Ax1, gp_Dir, gp_Lin, gp_Pnt, gp_Trsf
        from OCP.TopLoc import TopLoc_Location

        gap = criteria["min_clearance_mm"]
        travel = criteria["travel_deg"]
        origin = criteria["axis_origin_mm"]
        direction = criteria["axis_direction"]
        norm = math.hypot(*direction)
        if (not all(map(math.isfinite, (gap, travel, norm, *origin)))
                or gap <= 0 or not 0 < abs(travel) <= 360 or norm == 0):
            raise ValueError("Requires positive clearance and a finite nonzero rotation")
        axis = gp_Ax1(gp_Pnt(*origin), gp_Dir(*(x / norm for x in direction)))
        line = gp_Lin(axis)
        if 3 * len(criteria["moving_body_ids"]) * len(criteria["clearance_body_ids"]) > budget:
            raise ValueError("Travel pair count exceeds evaluation budget")
        pairs = list(product(criteria["moving_body_ids"], criteria["clearance_body_ids"]))
        bodies = _motion_bodies(criteria, solids_info, leaves)
        # Distance to a line is convex: a conservative STEP box bounds the
        # rotation radius by the largest of its eight corner distances.
        radii = {}
        for key in criteria["moving_body_ids"]:
            box = bodies[key][1]
            corners = product(*zip(box[:3], box[3:]))
            radii[key] = max(line.Distance(gp_Pnt(*point)) for point in corners)
            if not math.isfinite(radii[key]):
                raise ValueError("Invalid rotation radius")

        pending = deque((a, b, angle, angle) for a, b in pairs for angle in (0, travel))
        pending.extend((a, b, 0, travel) for a, b in pairs)
        uncertain = False
        while pending:
            if evaluations >= budget or time.monotonic() >= deadline - 0.5:
                raise ValueError("Travel clearance budget exhausted")
            a, b, start, end = pending.popleft()
            angle = (start + end) / 2
            moving, box, tol = bodies[a]
            fixed, other_box, other_tol = bodies[b]
            transform = gp_Trsf()
            transform.SetRotation(axis, math.radians(angle))
            distance = _distance(moving.Moved(TopLoc_Location(transform)), fixed)
            evaluations += 1
            # Include both STEP tolerances, a kernel confusion margin and
            # coordinate-scale roundoff on either side of the threshold.
            scale = max(map(abs, (*origin, *box, *other_box)))
            margin = tol + other_tol + 1e-6 + 128 * math.ulp(scale)
            if distance + margin < gap:
                return {"verdict": "fail", "detail": "Measured distance below required travel clearance",
                        "evaluations": evaluations, "moving_body_id": a, "clearance_body_id": b,
                        "angle_deg": angle, "distance_mm": distance}
            if distance <= gap + margin:
                uncertain = True
                continue
            # The gap can shrink by at most the furthest point's arc length
            # from the midpoint to either end. Only prune certified intervals.
            displacement = radii[a] * math.radians(abs(end - start) / 2)
            if distance - displacement <= gap + margin:
                pending.extend(((a, b, start, angle), (a, b, angle, end)))
        if uncertain:
            raise ValueError("Travel clearance within measurement tolerance")
        return {"verdict": "pass", "detail": "Required clearance bounded throughout travel",
                "evaluations": evaluations}
    except Exception as exc:
        return {"verdict": "unknown", "detail": f"Travel clearance unresolved: {exc}",
                "evaluations": evaluations}


def _radial_clearance(cyl_a, cyl_b):
    """Bore radius minus shaft radius where the two overlap along the axis, else None."""
    axis_a, ends_a, radius_a, bore_a = cyl_a
    _, ends_b, radius_b, bore_b = cyl_b
    if bore_a == bore_b:
        return None

    def span(ends):
        at = [sum(getattr(axis_a.Direction(), c)() * getattr(p, c)() for c in "XYZ") for p in ends]
        return min(at), max(at)

    (lo_a, hi_a), (lo_b, hi_b) = span(ends_a), span(ends_b)
    if min(hi_a, hi_b) - max(lo_a, lo_b) <= 1e-6:
        return None
    return radius_a - radius_b if bore_a else radius_b - radius_a


def _check_coaxial(solid_a, solid_b, tol_dist, tol_angle):
    cyls_a = [cyl for _, cyl in _cylindrical_faces(solid_a)]
    cyls_b = [cyl for _, cyl in _cylindrical_faces(solid_b)]
    if not cyls_a or not cyls_b:
        return {
            "status": "unknown",
            "detail": "no cylindrical faces found on one or both parts",
            "measured": None,
            "expected": {"max_axis_distance_mm": tol_dist, "max_axis_angle_deg": tol_angle},
        }
    best = None
    for cyl_a in cyls_a:
        for cyl_b in cyls_b:
            axis_a, ends_a, radius_a, _ = cyl_a
            axis_b, ends_b, radius_b, _ = cyl_b
            # Distance to a line is convex along a segment. Check both spans
            # against the opposite line without penalizing axial separation.
            offsets = [axis_b.Distance(p) for p in ends_a] + [axis_a.Distance(p) for p in ends_b]
            angle = axis_a.Angle(axis_b)
            if not all(map(math.isfinite, [angle, *offsets])):
                raise ValueError("invalid cylinder axis measurement")
            dist = max(offsets)
            angle = math.degrees(min(angle, math.pi - angle))
            score = max(dist / max(tol_dist, 1e-9), angle / max(tol_angle, 1e-9))
            fit = _radial_clearance(cyl_a, cyl_b)
            # Equally aligned pairs: report the shaft in its bore, not a head above it.
            rank = (round(score, 6), fit is None, abs(radius_a - radius_b))
            if best is None or rank < best["rank"]:
                best = {
                    "rank": rank,
                    "fit": fit,
                    "distance": dist,
                    "angle": angle,
                    "radius_a": radius_a,
                    "radius_b": radius_b,
                    "spans": (ends_a, ends_b),
                }
    assert best is not None
    status = "pass" if best["distance"] <= tol_dist and best["angle"] <= tol_angle else "fail"
    detail = (
        f"best cylinder pair maximum axis offset {best['distance']:.4f}mm, angle {best['angle']:.4f}deg"
        + ("" if status == "pass" else " exceeds tolerance")
    )
    measured = {"axis_distance_mm": round(best["distance"], 4),
                "axis_angle_deg": round(best["angle"], 4),
                "radius_a_mm": round(best["radius_a"], 4),
                "radius_b_mm": round(best["radius_b"], 4)}
    if len(cyls_a) * len(cyls_b) > 1:
        detail += "; best pair only, check other axes separately"
        for label, ends in zip(("a", "b"), best["spans"]):
            measured[f"axis_{label}_span_mm"] = [list(point.Coord()) for point in ends]
    if status == "pass" and best["fit"] is not None:
        measured["radial_clearance_mm"] = round(best["fit"], 4)
        detail += f"; bore radius minus shaft radius {best['fit']:.4f}mm"
        if best["distance"] > 1e-9:
            detail += " before accounting for axis offset"
    return {
        "status": status,
        "detail": detail,
        "measured": measured,
        "expected": {"max_axis_distance_mm": tol_dist, "max_axis_angle_deg": tol_angle},
    }


def _overlap_after_translation(face_a, face_b, normal, gap):
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.TopLoc import TopLoc_Location

    # Intersect the actual trims, including holes. Edge contact has no area.
    shift = gp_Trsf()
    shift.SetTranslation(gp_Vec(normal).Multiplied(gap))
    moved = face_a.Moved(TopLoc_Location(shift))
    op = OCP["BRepAlgoAPI_Common"](moved, face_b)
    if not op.IsDone() or (hasattr(op, "HasErrors") and op.HasErrors()):
        raise RuntimeError("face intersection failed")
    props = OCP["GProp_GProps"]()
    try:
        OCP["BRepGProp"].SurfaceProperties_s(op.Shape(), props)
    except AttributeError:
        OCP["BRepGProp"].SurfaceProperties(op.Shape(), props)
    return props.Mass() > 0


def _plane_at_point(candidates, axis, point, selector):
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT

    matches = []
    for level, face in candidates:
        coords = list(point)
        coords.insert(axis, level)
        projection = OCP["gp_Pnt"](*coords)
        state = BRepClass_FaceClassifier(face, projection, 1e-7).State()
        if state == TopAbs_IN:
            matches.append((face, level))
        elif state != TopAbs_OUT:
            raise ValueError(f"boundary or uncertain projection for {selector}")
    if len(matches) != 1:
        raise ValueError(f"expected exactly one planar face for {selector}")
    return matches[0]


def _select_plane(shape, selector):
    import re

    number = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
    match = re.fullmatch(rf"(min|max)_([xyz])(?::([0-9]+)|@({number}),({number}))?", selector or "")
    if not match:
        raise ValueError(f"invalid flush face selector {selector!r}")
    side, coordinate, rank, u, v = match.groups()
    axis = "xyz".index(coordinate)
    sign = 1 if side == "max" else -1
    direction = OCP["gp_Dir"](*(sign if i == axis else 0 for i in range(3)))
    candidates = [
        (origin.Coord(axis + 1), face)
        for face, origin, normal in _planar_faces(shape)
        if normal.IsEqual(direction, 1e-10)
    ]
    if u is not None:
        point = (float(u), float(v))
        if not all(map(math.isfinite, point)):
            raise ValueError("flush coordinates must be finite")
        face, level = _plane_at_point(candidates, axis, point, selector)
        return face, axis, direction, level, point
    # Group coplanar trims at kernel precision, never at the target tolerance.
    planes = []
    for level, face in sorted(candidates, key=lambda item: -sign * item[0]):
        if not planes or abs(level - planes[-1][0]) > 1e-7:
            planes.append((level, [face]))
        else:
            planes[-1][1].append(face)
    index = int(rank or 0)
    if index >= len(planes):
        raise ValueError(f"no planar face for {selector}")
    level, faces = planes[index]
    if rank is None:
        # A rounded protrusion can extend beyond the outermost flat.
        box = OCP["Bnd_Box"]()
        OCP["BRepBndLib"].AddOptimal_s(shape, box, False, False)
        extreme = box.Get()[axis + (3 if sign > 0 else 0)]
        if not abs(level - extreme) <= 1e-7:
            raise ValueError(f"no planar face at solid extreme {selector}")
    if len(faces) != 1:
        raise ValueError(f"ambiguous planar face for {selector}")
    return faces[0], axis, direction, level, None


def _flush_result(label, distance, angle, tolerance, minimum=None):
    # Allow subtraction roundoff without scaling the allowance with the world origin.
    passed = distance - tolerance <= 1e-12
    expected = {"max_plane_distance_mm": tolerance}
    failure = " exceeds tolerance"
    if minimum is not None:
        expected["min_plane_distance_mm"] = minimum
        passed = passed and distance >= 0 and minimum - distance <= 1e-12
        failure = " outside interval"
    measured = round(distance, 12)
    return {
        "status": "pass" if passed else "fail",
        "detail": f"{label} plane pair distance {measured}mm" + ("" if passed else failure),
        "measured": {"plane_distance_mm": measured, "plane_angle_deg": round(angle, 4)},
        "expected": expected,
    }


def _check_selected_flush(solid_a, solid_b, target, tol_dist):
    face_a, axis_a, normal_a, level_a, point_a = _select_plane(solid_a, target.get("face_a"))
    face_b, axis_b, normal_b, level_b, point_b = _select_plane(solid_b, target.get("face_b"))
    if axis_a != axis_b:
        raise ValueError("flush face selectors must use the same axis")
    offset = level_b - level_a
    if not math.isfinite(offset):
        raise ValueError("invalid plane offset")
    opposing = normal_a.IsOpposite(normal_b, 1e-10)
    minimum = target.get("min_plane_distance_mm")
    if minimum is not None and not opposing:
        raise ValueError("flush interval requires opposing normals")
    gap = offset * normal_a.Coord(axis_a + 1)
    if point_a is not None or point_b is not None:
        # A shared interior point already establishes overlapping projected area.
        if point_a != point_b or not opposing:
            raise ValueError("positional flush requires the same point and opposing normals")
    elif opposing:
        if not _overlap_after_translation(face_a, face_b, normal_a, gap):
            raise ValueError("selected opposing faces have no overlapping area")
    return _flush_result("selected", gap if minimum is not None else abs(offset), 0.0, tol_dist, minimum)


def _check_faces_flush(solid_a, solid_b, tol_dist):
    from OCP.gp import gp_Vec

    planes_a = _planar_faces(solid_a)
    planes_b = _planar_faces(solid_b)
    if not planes_a or not planes_b:
        return {
            "status": "unknown",
            "detail": "no planar faces found on one or both parts",
            "measured": None,
            "expected": {"max_plane_distance_mm": tol_dist},
        }
    best = None
    for face_a, origin_a, normal_a in planes_a:
        for face_b, origin_b, normal_b in planes_b:
            # Only opposing parallel planes have a constant gap.
            if not normal_a.IsOpposite(normal_b, 1e-10):
                continue
            gap = gp_Vec(origin_a, origin_b).Dot(gp_Vec(normal_a))
            if gap < -1e-9 or (best and abs(gap) >= best["distance"]):
                continue
            if _overlap_after_translation(face_a, face_b, normal_a, gap):
                best = {"distance": abs(gap), "angle": math.degrees(math.pi - normal_a.Angle(normal_b))}
    if best is None:
        return {
            "status": "unknown",
            "detail": "no facing parallel planar faces with overlapping area found",
            "measured": None,
            "expected": {"max_plane_distance_mm": tol_dist},
        }
    return _flush_result("best facing", best["distance"], best["angle"], tol_dist)


def _run_one(target, solids_info, topo_solids, fields):
    kind = target.get("kind")
    if kind in ("through_bore", "pin_passage"):
        return _check_bore(solids_info, topo_solids, target)
    required, optional = fields[kind]
    extra = target.keys() - {"kind", "id", *required.split(), *optional.split()}
    if extra:
        raise ValueError(f"unsupported {kind} fields: {', '.join(sorted(extra))}")
    part_a = target.get("part_a")
    part_b = target.get("part_b")
    idx_a = _match_solid_index(part_a, solids_info, topo_solids) if part_a is not None else None
    idx_b = _match_solid_index(part_b, solids_info, topo_solids) if part_b is not None else None

    if idx_a is None:
        return {"status": "unknown", "detail": f"part_a '{part_a}' not resolved in STEP",
                "measured": None, "expected": None}
    if idx_b is None:
        return {"status": "unknown", "detail": f"part_b '{part_b}' not resolved in STEP",
                "measured": None, "expected": None}

    shape_a = solids_info[idx_a]["shape"]
    shape_b = solids_info[idx_b]["shape"]

    if kind == "no_interference":
        return _interference_result(_common_volume(shape_a, shape_b))
    if kind == "clearance_within":
        lo = target.get("min_clearance_mm")
        hi = target.get("max_clearance_mm")
        return _check_clearance(solids_info[idx_a], solids_info[idx_b], lo, hi)
    if kind == "radial_fit_within":
        if idx_a == idx_b or any(type(ref) not in (int, str) or not str(ref).strip()
                                 for ref in (part_a, part_b)):
            raise ValueError("fit requires two distinct part references")
        return _check_radial_fit(shape_a, shape_b, target)
    if kind == "coaxial_within":
        tol = target.get("tolerance_mm", 1.0)
        angle_tol = target.get("angle_tolerance_deg", 1.0)
        for value in (tol, angle_tol):
            if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) < 0:
                raise ValueError("coaxial tolerances must be finite nonnegative numbers")
        return _check_coaxial(shape_a, shape_b, float(tol), float(angle_tol))
    if kind == "faces_flush_within":
        tol = target.get("tolerance_mm", 1.0)
        if type(tol) not in (int, float) or not math.isfinite(tol) or tol < 0:
            raise ValueError("flush tolerance must be a finite nonnegative number")
        if "min_plane_distance_mm" in target:
            if not {"face_a", "face_b", "tolerance_mm"} <= target.keys():
                raise ValueError("min_plane_distance_mm requires face_a, face_b and tolerance_mm")
            lo = target["min_plane_distance_mm"]
            if type(lo) not in (int, float) or not math.isfinite(lo) or not 0 <= lo <= tol:
                raise ValueError("min_plane_distance_mm must be finite and between 0 and tolerance_mm")
        if "face_a" in target or "face_b" in target:
            return _check_selected_flush(shape_a, shape_b, target, tol)
        return _check_faces_flush(shape_a, shape_b, tol)
    return {"status": "unknown", "detail": f"unsupported B-Rep target kind '{kind}'",
            "measured": None, "expected": None}


def _step_bounds(solids, topo_solids, parts):
    # No mesh deflection or shape tolerance padding in dimension checks.
    info = []
    for solid in solids:
        box = OCP["Bnd_Box"]()
        OCP["BRepBndLib"].AddOptimal_s(solid, box, False, False)
        bounds = list(box.Get())
        if not all(map(math.isfinite, bounds)):
            raise ValueError("nonfinite STEP bounds")
        info.append({"bbox": bounds})
    matched = {}
    for part in parts:
        index = _match_solid_index(part, info, topo_solids)
        if index is not None:
            matched[part] = info[index]["bbox"]
    return {"parts": matched, "solids": [s["bbox"] for s in info]}


def main():
    step_path = sys.argv[1]
    with open(sys.argv[2], encoding="utf-8") as f:
        targets, topo_solids, limit, cached, deadline, parts, motion, fields = json.load(f)

    try:
        ocp_solids = _load_solids(step_path)
    except Exception as exc:
        raise SystemExit(json.dumps({"error": f"failed to load STEP: {exc}"}))

    if not ocp_solids:
        raise SystemExit(json.dumps({"error": "STEP file contains no solids"}))

    solids_info = [_solid_info(s) for s in ocp_solids]
    if limit is None:
        results = _run_targets(targets, solids_info, topo_solids, fields)
        report = {"results": results} if parts is not None or motion is not None else results
        if parts is not None:
            report["step_bounds"] = _step_bounds(ocp_solids, topo_solids, parts)
    else:
        report = _run_targets([], solids_info, topo_solids, fields, limit, cached, deadline)
        # Brief IDs may coincide with generated IDs. Keep evidence and budgets separate.
        report["explicit_results"] = _run_targets(targets, solids_info, topo_solids, fields)
    if motion is not None:
        report["travel_clearance"] = _travel_clearance(motion, solids_info, topo_solids, deadline)
    print(json.dumps(report))


def _run_targets(targets, solids_info, topo_solids, fields, limit=None, cached=None, deadline=None):
    if limit is not None:
        if len(solids_info) != len(topo_solids):
            raise SystemExit("STEP solid count differs from topology leaf count")
        targets, candidates = _assembly_targets(solids_info, limit)
        @lru_cache(maxsize=None)
        def fingerprint(index):
            return _fingerprint(solids_info[index]["shape"]) if cached is not None else None

        volumes = {}
        reused = 0

    results = {}
    slowest = 0.0
    for idx, target in enumerate(targets):
        if limit == "auto":
            # Expand past the initial ten one remaining pair at a time.
            # Leave room for another slow check and output before hard timeout.
            start = time.monotonic()
            if idx >= 10 and deadline - start <= slowest + 1:
                targets = targets[:idx]
                break
        tid = str(target.get("id") or f"target_{idx:03d}")
        try:
            if tid in results:
                raise ValueError(f"duplicate B-Rep target id: {tid}")
            if limit is None:
                result = _run_one(target, solids_info, topo_solids, fields)
            else:
                i, j = target["part_a"], target["part_b"]
                a, b = fingerprint(i), fingerprint(j)
                pair_key = a + b if a and b else None
                hit = pair_key is not None and pair_key in cached
                vol = cached[pair_key] if hit else _common_volume(solids_info[i]["shape"], solids_info[j]["shape"])
                result = _interference_result(vol)
            if limit is not None and result["status"] == "fail":
                def label(index):
                    names = [s.get("name") for s in topo_solids
                             if _same_box(s.get("bounding_box"), solids_info[index]["bbox"])]
                    if len(names) == 1 and names[0] and _match_solid_index(names[0], solids_info, topo_solids) == index:
                        return names[0]
                    return f"STEP solid {index}"
                pair = " / ".join(label(target[key]) for key in ("part_a", "part_b"))
                result["detail"] = f"{pair}: {result['detail']}"
            results[tid] = result
            if limit is not None and pair_key is not None:
                reused += int(hit)
                if len(volumes) < 1000:
                    volumes[pair_key] = vol
        except Exception as exc:
            results[tid] = {"status": "unknown", "detail": f"B-Rep check error: {exc}",
                            "measured": None, "expected": None}
            if target.get("kind") in ("through_bore", "pin_passage") and "part" in target:
                results[tid]["expected"] = {k: target.get(k) for k in ("start_mm", "end_mm", "diameter_mm", "part")}
        if target.get("kind") == "faces_flush_within":
            selectors = {k: target.get(k) for k in ("face_a", "face_b")}
            if any(isinstance(s, str) and "@" in s for s in selectors.values()):
                results[tid]["expected"] = {**(results[tid]["expected"] or {}), **selectors}
        if limit == "auto":
            slowest = max(slowest, time.monotonic() - start)

    if limit is not None:
        return {"results": results, "targets": targets, "candidates": candidates,
                "volumes": volumes, "reused_pairs": reused}
    return results


if __name__ == "__main__":
    main()
'''


def run_brep_checks(
    step_path: str | Path,
    targets: list[dict[str, Any]],
    topology_map: dict[str, Any] | None = None,
    timeout: int = 120,
    *,
    assembly_pair_limit: int | Literal["auto"] | None = None,
    project_id: str | None = None,
    measure_bounds: bool = False,
    motion_criteria: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run exact B-Rep checks on a STEP file in an isolated subprocess.

    Args:
        step_path: path to the STEP file (e.g. geometry/generated.step).
        targets: list of target specs requiring exact geometry
            (no_interference, coaxial_within, faces_flush_within, clearance_within,
            radial_fit_within, through_bore, pin_passage). A radial fit selects a local bore and pin with
            fit_point_mm (world by default, or a world-axis offset from the solid
            box center for fit_point_frame part_a_center or part_b_center).
            min_clearance_mm and optional max_clearance_mm bound
            the radial gaps. tolerance_mm optionally limits their axis offset.
            Flush targets may pair face_a and face_b using global min_x through
            max_z. An optional :N selects the zero-based Nth distinct outward
            plane inward from that side, e.g. max_z:1 for a recessed seat.
            With opposing selected faces, min_plane_distance_mm and explicit
            tolerance_mm bound their signed separation inclusively.
        topology_map: optional topology map used to map part names to STEP solids.
        timeout: subprocess timeout in seconds.
        assembly_pair_limit: automatic STEP pair budget in addition to explicit
            targets. "auto" expands beyond ten to at most 128 pairs as
            time allows. Returns sweep evidence in results, targets and candidates,
            and separate explicit_results from the same isolated STEP load.
        project_id: enable process-local volume reuse for automatic pairs
            within this project. Selection and labels always use current inputs.
        measure_bounds: return optimal STEP bounds for explicit dimension checks.
        motion_criteria: validated saved rotation criteria. Return travel_clearance
            for moving vs clearance bodies only, independent of static checks.

    Returns:
        Dict mapping target id -> result dict with ``status``, ``detail``,
        ``measured``, ``expected``. If the runner fails entirely, an ``error``
        key is included and every target is marked ``unknown``.
    """
    step_path = Path(step_path)
    unavailable = {} if motion_criteria is None else {"travel_clearance": {
        "verdict": "unknown", "detail": "B-Rep runner unavailable; see error", "evaluations": 0,
    }}
    if not step_path.exists():
        return {
            **unavailable,
            "error": f"STEP file not found: {step_path}",
            "results": {str(t.get("id") or f"target_{i:03d}"): {
                "status": "unknown",
                "detail": "STEP file not found",
                "measured": None,
                "expected": None,
            } for i, t in enumerate(targets)},
        }

    brep_targets = [
        dict(t, id=t["id"] if t.get("kind") in ("through_bore", "pin_passage") and "id" in t
             else t.get("id") or f"target_{i:03d}")
        for i, t in enumerate(targets) if isinstance(t, dict) and t.get("kind") in (
            "no_interference", "coaxial_within", "faces_flush_within", "clearance_within", "radial_fit_within",
            "through_bore", "pin_passage",
        )
    ]
    if not brep_targets and assembly_pair_limit is None and not measure_bounds and motion_criteria is None:
        return {"results": {}}

    timeout = max(1, min(int(timeout), 600))
    from .cad_acceptance import _FIELDS
    from .cad_generation import _resource_limits_from_env  # lazy: avoid circular import

    with tempfile.TemporaryDirectory() as tmpdir:
        runner_path = Path(tmpdir) / "brep_runner.py"
        runner_path.write_text(_BREP_RUNNER_TEMPLATE, encoding="utf-8")

        # Avoid OS command-line limits on large assemblies.
        leaves = [e for e in (topology_map or {}).get("entities", [])
                  if isinstance(e, dict) and e.get("type") == "solid" and e.get("assembly") is not True]
        request = Path(tmpdir) / "request.json"
        cached = None
        if project_id and assembly_pair_limit:
            scope = hashlib.sha256((_BREP_RUNNER_TEMPLATE + project_id).encode()).digest()
            with _cache_lock:
                cached = _project_cache(scope).copy()
        deadline = time.monotonic() + timeout
        parts = None
        if measure_bounds:
            parts = sorted({str(t["part"]) for t in targets if isinstance(t, dict) and t.get("part")})
        payload = [brep_targets, leaves, assembly_pair_limit, cached, deadline, parts, motion_criteria, _FIELDS]
        request.write_text(json.dumps(payload), encoding="utf-8")
        cmd = [sys.executable, str(runner_path), str(step_path), str(request)]
        try:
            proc = run_limited(
                cmd,
                memory_mb=_resource_limits_from_env(timeout).max_memory_mb,
                label="B-Rep checks",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
                # Native CAD libraries can alter Windows' inherited environment.
                env=dict(os.environ),
                stdin=subprocess.DEVNULL,
                popen=warm_python.checks.popen,
            )
        except MemoryCapExceeded as exc:
            return {
                **unavailable,
                "error": str(exc),
                "results": {str(t.get("id") or f"target_{i:03d}"): {
                    "status": "unknown", "detail": str(exc),
                    "measured": None, "expected": None,
                } for i, t in enumerate(brep_targets)},
            }
        except subprocess.TimeoutExpired:
            return {
                **unavailable,
                "error": f"B-Rep checks timed out after {timeout}s",
                "results": {str(t.get("id") or f"target_{i:03d}"): {
                    "status": "unknown",
                    "detail": f"B-Rep check timed out after {timeout}s",
                    "measured": None,
                    "expected": None,
                } for i, t in enumerate(brep_targets)},
            }
        except Exception as exc:
            return {
                **unavailable,
                "error": f"failed to launch B-Rep checker: {exc}",
                "results": {str(t.get("id") or f"target_{i:03d}"): {
                    "status": "unknown",
                    "detail": f"failed to launch B-Rep checker: {exc}",
                    "measured": None,
                    "expected": None,
                } for i, t in enumerate(brep_targets)},
            }

        if proc.returncode != 0:
            err = (proc.stderr or "")[-2000:]
            return {
                **unavailable,
                "error": f"B-Rep checker failed (exit {proc.returncode}): {err}",
                "results": {str(t.get("id") or f"target_{i:03d}"): {
                    "status": "unknown",
                    "detail": f"B-Rep checker failed: {err}",
                    "measured": None,
                    "expected": None,
                } for i, t in enumerate(brep_targets)},
            }

        try:
            results = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            return {
                **unavailable,
                "error": f"B-Rep checker returned invalid JSON: {exc}; stdout={proc.stdout[:500]}",
                "results": {str(t.get("id") or f"target_{i:03d}"): {
                    "status": "unknown",
                    "detail": "B-Rep checker returned invalid output",
                    "measured": None,
                    "expected": None,
                } for i, t in enumerate(brep_targets)},
            }

        if "error" in results:
            return {
                **unavailable,
                "error": results["error"],
                "results": {str(t.get("id") or f"target_{i:03d}"): {
                    "status": "unknown",
                    "detail": f"B-Rep checker error: {results['error']}",
                    "measured": None,
                    "expected": None,
                } for i, t in enumerate(brep_targets)},
            }

        if assembly_pair_limit is not None:
            volumes = results.pop("volumes", {})
            if cached is not None:
                with _cache_lock:
                    cache = _project_cache(scope)
                    cache.clear()
                    cache.update(volumes)
            return results
        return results if measure_bounds or motion_criteria is not None else {"results": results}
