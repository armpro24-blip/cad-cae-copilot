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
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepOffset import BRepOffset_Analyse
    from OCP.ChFiDS import ChFiDS_Concave
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_ListOfShape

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
    seen: set[int] = set()
    explorer = TopExp_Explorer(shape, TopAbs_EDGE)
    while explorer.More():
        edge = TopoDS.Edge_s(explorer.Current())
        explorer.Next()
        if hash(edge) in seen:  # each edge is visited once per adjacent face
            continue
        seen.add(hash(edge))
        if not any(interval.Type() == ChFiDS_Concave for interval in analysis.Type(edge)):
            continue
        curve = BRepAdaptor_Curve(edge)
        first, last = curve.FirstParameter(), curve.LastParameter()
        length = GCPnts_AbscissaPoint.Length_s(curve)
        count = max(2, math.ceil(length / spacing_mm) + 1)
        for i in range(count):
            p = curve.Value(first + (last - first) * i / (count - 1))
            samples.append((p.X(), p.Y(), p.Z()))
    return samples


def fully_fixed_restraints(restraint_dofs: dict[str, Any], bindings: dict[str, Any] | None,
                           nsets: dict[str, Any] | None = None) -> set[str]:
    """Restraints that, together with others on the same node set, fix x, y and z.

    `restraint_dofs` is {id: [dof_start, dof_end]}; `nsets` is the deck's
    {NSET name: [ids]} and `bindings` its {id: [face ids]}. Three restraints
    fixing DOF 1, 2 and 3 on one applied set are one clamp. Restraints are
    grouped by the NSET the deck applied them to, else by their recorded faces,
    else each is judged by its own range.
    """
    nset_of = {str(i): name for name, ids in (nsets or {}).items() for i in (ids or [])}
    covered: dict[Any, set[int]] = {}
    key_of: dict[str, Any] = {}
    for bc_id, dofs in restraint_dofs.items():
        if not (isinstance(dofs, list) and len(dofs) == 2):
            continue
        faces = (bindings or {}).get(bc_id)
        key = (("nset", nset_of[bc_id]) if bc_id in nset_of
               else tuple(sorted(str(f) for f in faces)) if faces else ("__own__", bc_id))
        key_of[bc_id] = key
        covered.setdefault(key, set()).update(range(int(dofs[0]), int(dofs[1]) + 1))
    return {bc_id for bc_id, key in key_of.items() if {1, 2, 3} <= covered[key]}


def restraint_face_boxes(restraint_ids: Iterable[str], bindings: dict[str, Any],
                         face_boxes: dict[str, Any]) -> tuple[dict[str, list[Any]], list[str]]:
    """Each restraint's face bounding boxes, and the restraints missing any face's box.

    A restraint with a face that has no box is listed as incomplete: a peak
    beside that face was never measured against it.
    """
    boxes: dict[str, list[Any]] = {}
    incomplete: list[str] = []
    for bc_id in sorted(restraint_ids):
        faces = [str(f) for f in (bindings.get(bc_id) or [])]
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
                f"within one {element_size_mm:g} mm element), where linear-elastic stress has no "
                "finite value; a fillet there would make it converge"
            )
    if restraint_id:
        causes.append("restrained_face")
        where = ("on" if restraint_distance_mm is None else
                 f"{restraint_distance_mm:.2f} mm (to its bounding box) from")
        notes.append(
            f"it sits {where} the fully fixed face of {restraint_id}, where a rigid restraint can "
            "make the stress singular (it may also be finite there; withhold it and investigate)"
        )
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
                           "this peak is a singularity is unknown; cae.mesh_convergence answers it.")
    else:
        verdict["note"] = ("No sharp concave edge or fixed face at this peak, so it can converge; "
                           "only cae.mesh_convergence establishes that it has.")
    return verdict
