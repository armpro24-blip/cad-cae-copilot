"""Is a reported peak stress a singularity?

Linear elasticity has no finite stress at a sharp re-entrant (concave) corner,
and often none at the edge of a fully fixed face: refining the mesh there raises
the nodal peak without limit. Beside a clamp the stress can also be finite, so a
peak there is withheld and flagged for investigation rather than called singular. A number read off such a node is not a result, however
converged the displacement next to it is. Measured on the canonical bracket (a
rib on a plate, bolt holes fixed): the peak von Mises sat 0.75 mm from the
rib-to-plate junction and rose 11.1 -> 12.9 -> 14.8 -> 17.6 MPa over four mesh
sizes, while the displacement agreed to 0.2 %. Agents without the workbench
found that with a three-mesh study; this says it from the geometry, at no solve.

It flags; it does not certify. A peak away from both causes may still need
`cae.mesh_convergence` to be trusted.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Iterable

Point = tuple[float, float, float]


def concave_edge_samples(step_path: str | Path, spacing_mm: float) -> list[Point]:
    """Points at most `spacing_mm` apart along every sharp concave edge of the model.

    Separate solids are fused first, so the re-entrant corner where a rib meets
    a plate is an edge of the result. A fillet meets its faces tangentially and
    a hole rim is convex: neither is returned.
    """
    return concave_edge_evidence(step_path, spacing_mm)[0]


def concave_edge_evidence(step_path: str | Path, spacing_mm: float,
                          location: list[float] | None = None, within_mm: float = 0) -> tuple[list[Point], dict]:
    """Return samples and, when unique, the nearby straight edge's canonical endpoints."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepOffset import BRepOffset_Analyse
    from OCP.ChFiDS import ChFiDS_Concave
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.GeomAbs import GeomAbs_Line
    from OCP.gp import gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape

    reader = STEPControl_Reader()
    if reader.ReadFile(str(step_path)) != IFSelect_RetDone:
        raise ValueError(f"cannot read STEP: {step_path}")
    reader.TransferRoots()
    shape = reader.OneShape()

    solids = []
    explorer = TopExp_Explorer(shape, TopAbs_SOLID)
    while explorer.More():
        solids.append(explorer.Current())
        explorer.Next()
    if len(solids) > 1:
        arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
        arguments.Append(solids[0])
        for solid in solids[1:]:
            tools.Append(solid)
        fuse = BRepAlgoAPI_Fuse()
        fuse.SetArguments(arguments)
        fuse.SetTools(tools)
        fuse.Build()
        if fuse.IsDone():
            fuse.SimplifyResult()
            shape = fuse.Shape()

    analysis = BRepOffset_Analyse(shape, 0.01)  # radians: below this an edge is tangent
    samples: list[Point] = []
    seen = TopTools_IndexedMapOfShape()
    vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*location)).Vertex() if location is not None else None
    nearby = []
    explorer = TopExp_Explorer(shape, TopAbs_EDGE)
    while explorer.More():
        edge = TopoDS.Edge_s(explorer.Current())
        explorer.Next()
        if seen.Contains(edge):  # each edge is visited once per adjacent face
            continue
        seen.Add(edge)
        intervals = list(analysis.Type(edge))
        if not any(interval.Type() == ChFiDS_Concave for interval in intervals):
            continue
        curve = BRepAdaptor_Curve(edge)
        first, last = curve.FirstParameter(), curve.LastParameter()
        length = GCPnts_AbscissaPoint.Length_s(curve)
        count = max(2, math.ceil(length / spacing_mm) + 1)
        for i in range(count):
            p = curve.Value(first + (last - first) * i / (count - 1))
            samples.append((p.X(), p.Y(), p.Z()))
        if vertex is not None:
            # Include curved and mixed edges as competitors, never as straight witnesses.
            distance = BRepExtrema_DistShapeShape(vertex, edge)
            if not distance.IsDone() or not math.isfinite(distance.Value()):
                nearby.append(None)
            elif distance.Value() <= within_mm:
                segment = None
                if (curve.GetType() == GeomAbs_Line and length > 0
                        and all(interval.Type() == ChFiDS_Concave for interval in intervals)):
                    # Sampling counts vary by mesh. Read both actual trim parameters
                    # so interpolation roundoff cannot change the identity.
                    segment = sorted(list(curve.Value(t).Coord()) for t in (first, last))
                nearby.append((segment, distance.Value()))
    if len(nearby) == 1 and nearby[0] and nearby[0][0]:
        return samples, {"concave_segment_mm": nearby[0][0], "edge_distance_mm": nearby[0][1]}
    return samples, {"ambiguous_edge": True} if len(nearby) > 1 or None in nearby else {}


def fully_fixed_restraints(restraint_dofs: dict[str, Any], bindings: dict[str, Any] | None,
                           nsets: dict[str, Any] | None = None
                           ) -> tuple[dict[str, list[str] | None], set[str], list[str]]:
    """Which restraints fix x, y and z somewhere, judged face by face.

    `restraint_dofs` is {id: [dof_start, dof_end]}; `bindings` the deck's
    {id: [face ids]} and `nsets` its {NSET name: [ids]}. A face is fully fixed
    when the restraints bound to it together cover DOF 1-3, whatever else each
    of them also holds: x on [f1, f2] with y and z on [f1] fixes f1, not f2.
    A restraint with no recorded faces takes those of the restraints sharing
    its node set (the same nodes); failing that, it is judged with its node-set
    partners, or alone, by DOF range.

    Returns `(fixed, whole, unlocated)`: `fixed` maps each restraint holding a
    fully fixed face to those faces (None when its faces are unknown and its
    node set is fixed as a whole); `whole` are the restraints every node of
    which is fully fixed; `unlocated` the restraints with no known faces, which
    leave any face-by-face answer incomplete.
    """
    bindings = bindings or {}
    nset_of = {str(i): str(name) for name, ids in (nsets or {}).items() for i in (ids or [])}
    nset_faces: dict[str, set[str]] = {}
    for bc_id, name in nset_of.items():
        nset_faces.setdefault(name, set()).update(str(f) for f in (bindings.get(bc_id) or []))
    covered: dict[Any, set[int]] = {}
    places: dict[str, list[Any]] = {}
    for bc_id, dofs in restraint_dofs.items():
        if not (isinstance(dofs, list) and len(dofs) == 2) or int(dofs[1]) < 1 or int(dofs[0]) > 3:
            continue  # holds no translation (a temperature, DOF 11)
        faces = ({str(f) for f in (bindings.get(bc_id) or [])}
                 or nset_faces.get(nset_of.get(bc_id, ""), set()))
        places[bc_id] = ([("face", f) for f in sorted(faces)] if faces
                         else [("nset", nset_of[bc_id]) if bc_id in nset_of else ("own", bc_id)])
        for place in places[bc_id]:
            covered.setdefault(place, set()).update(range(int(dofs[0]), int(dofs[1]) + 1))
    fixed: dict[str, list[str] | None] = {}
    whole: set[str] = set()
    unlocated: list[str] = []
    for bc_id, own in places.items():
        held = [p for p in own if {1, 2, 3} <= covered[p]]
        if own[0][0] != "face":
            unlocated.append(bc_id)
        if held:
            fixed[bc_id] = [f for kind, f in held if kind == "face"] or None
        if len(held) == len(own):
            whole.add(bc_id)
    return fixed, whole, sorted(unlocated)


def restraint_face_boxes(fixed: dict[str, list[str] | None],
                         face_boxes: dict[str, Any]) -> tuple[dict[str, list[Any]], list[str]]:
    """The bounding boxes of each restraint's fully fixed faces, and the restraints missing any.

    `fixed` is `fully_fixed_restraints`'s first result. A restraint whose fixed
    faces are unknown, or have no box, is listed as incomplete: a peak beside
    them was never measured against them.
    """
    boxes: dict[str, list[Any]] = {}
    incomplete: list[str] = []
    for bc_id in sorted(fixed):
        faces = fixed[bc_id] or []
        boxes[bc_id] = [face_boxes[f] for f in faces if f in face_boxes]
        if not faces or len(boxes[bc_id]) < len(faces):
            incomplete.append(bc_id)
    return boxes, incomplete


def nearest_restraint(point: Point, restraint_boxes: dict[str, list[list[float]]],
                      within_mm: float) -> tuple[str, float] | None:
    """The fully fixed restraint whose faces lie within `within_mm` of `point`.

    Faces are given by bounding boxes [xmin, ymin, zmin, xmax, ymax, zmax]. A
    box is at least as large as the face it bounds, so an inclined face can
    read closer than it is; that errs towards "singular", i.e. towards not
    quoting the peak.
    """
    best: tuple[str, float] | None = None
    for restraint_id, boxes in restraint_boxes.items():
        for box in boxes:
            gap = math.sqrt(sum(max(box[i] - point[i], 0.0, point[i] - box[i + 3]) ** 2 for i in range(3)))
            if gap <= within_mm and (best is None or gap < best[1]):
                best = (restraint_id, gap)
    return best


def judge_stress_peak(
    peak: dict[str, Any],
    *,
    concave_samples: Iterable[Point] | None,
    element_size_mm: float | None,
    restraint_id: str | None,
    restraint_distance_mm: float | None = None,
    restraints_examined: bool = True,
    point_load_distance_mm: float | None = None,
) -> dict[str, Any]:
    """Name what makes the peak at `peak` ({x, y, z}) singular, if anything.

    `concave_samples` None means the edges could not be examined, which is said
    rather than read as "no sharp edge". `restraint_id` is the fully fixed
    boundary condition whose node set holds the peak node, or whose faces lie
    within one element of it (`restraint_distance_mm` then says how far).
    `restraints_examined` False means the clamp faces of the run that produced
    the peak were not known, so only a node-set match could be found.
    """
    point = (float(peak["x"]), float(peak["y"]), float(peak["z"]))
    causes: list[str] = []
    notes: list[str] = []
    distance = None
    if concave_samples is not None and element_size_mm:
        distance = min((math.dist(point, s) for s in concave_samples), default=None)
        if distance is not None and distance <= element_size_mm:
            causes.append("concave_edge")
            notes.append(
                f"it sits {distance:.2f} mm from a sharp concave edge (a re-entrant corner, "
                f"within one {element_size_mm:g} mm element), where the idealized corner can "
                "produce a singular stress. Check the actual radius and the trend across meshes"
            )
    if restraint_id:
        causes.append("restrained_face")
        where = ("on" if restraint_distance_mm is None else
                 f"{restraint_distance_mm:.2f} mm (to its bounding box) from")
        notes.append(
            f"it sits {where} the fully fixed face of {restraint_id}, where a rigid restraint can "
            "make the stress singular (it may also be finite there; withhold it and investigate)"
        )
    if point_load_distance_mm is not None and element_size_mm and point_load_distance_mm <= element_size_mm:
        causes.append("concentrated_load")
        notes.append(f"it sits {point_load_distance_mm:.2f} mm from a force on a single point, under which linear "
                     "elasticity has no finite stress; a real load presses on a small area")
    verdict: dict[str, Any] = {
        "location": {k: round(v, 4) for k, v in zip("xyz", point)},
        "singular": bool(causes),
        "causes": causes,
    }
    if distance is not None:
        verdict["distance_to_concave_edge_mm"] = round(distance, 3)
    if restraint_id and restraint_distance_mm is not None:
        verdict["distance_to_fixed_face_mm"] = round(restraint_distance_mm, 3)
        # PIRA: a box distance, never more than the true one; an inclined or
        # curved clamp can read closer than it is. Upgrade: BRepExtrema on the face.
        verdict["distance_basis"] = "face_bounding_box"
    if causes:
        verdict["note"] = (
            "Do not quote this peak as a converged stress: " + "; ".join(notes)
            + ". If it is singular, refining the mesh raises it without limit. Quote the displacement, a stress "
            "away from the singular point, or change the model (fillet, realistic support)."
        )
    elif concave_samples is None or not restraints_examined:
        unexamined = " and ".join(part for part, missing in (
            ("the sharp edges", concave_samples is None),
            ("the fixed faces of the run that produced it", not restraints_examined)) if missing)
        verdict["note"] = (f"{unexamined[0].upper()}{unexamined[1:]} could not be examined, so whether "
                           "this peak is a singularity is unknown; inspect the setup and use cae.mesh_convergence.")
    else:
        verdict["note"] = ("No sharp concave edge or fixed face at this peak. "
                           "Check its location and trend with cae.mesh_convergence before using it.")
    return verdict
