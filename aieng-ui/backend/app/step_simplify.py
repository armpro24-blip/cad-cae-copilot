"""Leave small holes, recesses and raised details out of a STEP part before it is meshed.

Such a detail is a group of faces that meets the rest of the part only at closed openings inside other
faces. It is left out by dropping the group and those openings, so every remaining surface stays exactly
as it was. No solids are cut or joined. Roundings and details at the edge of a face stay.
"""

from __future__ import annotations

import copy
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

# Around a small round through hole the von Mises stress is at most about 3.06 times the stress without the hole.
# (Kirsch: 3 s1 - s2, highest relative to von Mises at s2 = 0.2 s1.) Sharp corners can be higher.
HOLE_FACTOR = 3.06


class SimplifyError(ValueError):
    pass


class UnclearPlace(SimplifyError):
    """Words of ``fix`` or ``load`` that pick no clear face. ``hit`` holds the candidates."""

    def __init__(self, words: Any, hit: dict[str, Any]) -> None:
        super().__init__(f"Could not pin down {words!r}: {hit.get('reason')}.")
        self.hit = hit


def _box(*shapes) -> np.ndarray:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    for shape in shapes:
        BRepBndLib.AddOptimal_s(shape, box, False, False)
    return np.array(box.Get())


def _size(box: np.ndarray) -> np.ndarray:
    return box[3:] - box[:3]


def _overlap(a: np.ndarray, b: np.ndarray, gap: float = 0.0) -> bool:
    return bool((a[:3] <= b[3:] + gap).all() and (b[:3] <= a[3:] + gap).all())


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def _outward(face, point: np.ndarray) -> np.ndarray:
    """The direction that leaves the material at the point of the face nearest to ``point``."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp_Face
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    from OCP.TopoDS import TopoDS

    face = TopoDS.Face_s(face)
    uv = ShapeAnalysis_Surface(BRep_Tool.Surface_s(face)).ValueOfUV(gp_Pnt(*point.tolist()), 1e-6)
    at, normal = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(uv.X(), uv.Y(), at, normal)
    return np.array([normal.X(), normal.Y(), normal.Z()])


def _diameter(faces: list, across: float) -> float | None:
    """Of a round hole. A recess with rounded corners has much smaller cylinders than its size ``across``."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.TopoDS import TopoDS

    surfaces = [BRepAdaptor_Surface(TopoDS.Face_s(f)) for f in faces]
    widest = 2 * max((s.Cylinder().Radius() for s in surfaces if s.GetType() == GeomAbs_Cylinder), default=0.0)
    return round(widest, 4) if widest > across / 2 else None


def _openings(faces, edges) -> list[tuple[int, Any, list[int]]]:
    """Every closed boundary inside a face: the face, the boundary and its edges."""
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Iterator

    found = []
    for i in range(1, faces.Extent() + 1):
        face = TopoDS.Face_s(faces.FindKey(i))
        outer, parts = BRepTools.OuterWire_s(face), TopoDS_Iterator(face)
        while parts.More():
            wire = parts.Value()
            parts.Next()
            if wire.ShapeType() != TopAbs_WIRE or wire.IsSame(outer):
                continue
            own, walk = [], TopExp_Explorer(wire, TopAbs_EDGE)
            while walk.More():
                own.append(edges.FindIndex(walk.Current()))
                walk.Next()
            found.append((i, wire, own))
    return found


def _groups(faces, edges, cut: set[int]) -> dict[int, int]:
    """Number the pieces that the faces fall into when the ``cut`` edges no longer hold them together."""
    piece = {i: i for i in range(1, faces.Extent() + 1)}

    def root(i: int) -> int:
        while piece[i] != i:
            piece[i] = piece[piece[i]]
            i = piece[i]
        return i

    for k in range(1, edges.Extent() + 1):
        if k not in cut:
            first, *others = [faces.FindIndex(f) for f in edges.FindFromIndex(k)]
            for other in others:
                piece[root(other)] = root(first)
    return {i: root(i) for i in piece}


def _joined(leads_to: list[tuple[int, set[int]]], wanted: set[int], without) -> bool:
    """Whether the ``wanted`` groups still meet, directly or through others, when some groups are gone."""
    reached = {min(wanted)}
    while True:
        more = {n for g, others in leads_to if g not in without for n in ({g} | (others - set(without)))
                if reached & ({g} | (others - set(without)))} - reached
        if not more:
            return wanted <= reached
        reached |= more


def simplify(step: bytes, below_mm: float, keep: list[list[float]] | None = None) -> tuple[bytes, dict[str, Any]]:
    """The part without details up to ``below_mm`` across, and a list of what was left out.

    ``keep`` holds the bounding boxes of faces that a support or load uses. A detail with such a face stays.
    So does a detail that another solid reaches into, such as a hole with its bolt.
    """
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    with tempfile.TemporaryDirectory(prefix="aieng-simplify-", ignore_cleanup_errors=True) as folder:
        source, target = Path(folder) / "in.step", Path(folder) / "out.step"
        source.write_bytes(step)
        reader = STEPControl_Reader()
        if reader.ReadFile(str(source)) != IFSelect_RetDone or not reader.TransferRoots():
            raise SimplifyError("The STEP file could not be read.")
        shape = reader.OneShape()

        faces, solids = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
        TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
        edges = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edges)
        solid_boxes = [_box(solids.FindKey(i + 1)) for i in range(solids.Extent())]
        owner = {}
        for i in range(solids.Extent()):
            inside = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(solids.FindKey(i + 1), TopAbs_FACE, inside)
            for k in range(inside.Extent()):
                owner.setdefault(faces.FindIndex(inside.FindKey(k + 1)), i)

        openings = _openings(faces, edges)
        group = _groups(faces, edges, {k for _, _, own in openings for k in own})
        members, at_edge = defaultdict(list), defaultdict(list)
        for i, g in group.items():
            members[g].append(i)
        leads_to = []  # per opening: the groups on its other side
        for i, wire, own in openings:
            others = {group[faces.FindIndex(f)] for k in own for f in edges.FindFromIndex(k)} - {group[i]}
            leads_to.append((group[i], others))
            for g in others:
                at_edge[g].append((i, wire))

        details: dict[int, dict[str, Any]] = {}
        used = [np.array(b, dtype=float) for b in keep or []]
        kept_for_setup = 0
        for g, rims in at_edge.items():
            mouths = [_box(wire) for _, wire in rims]
            if max(_size(m).max() for m in mouths) > below_mm:
                continue
            own = [faces.FindKey(i) for i in members[g]]
            box = _box(*own)
            size = np.sort(_size(box))
            if size[1] > below_mm:  # a cavity behind a small opening is no small detail
                continue
            middle, mouth = (box[:3] + box[3:]) / 2, (mouths[0][:3] + mouths[0][3:]) / 2
            raised = len(rims) == 1 and float(_outward(faces.FindKey(rims[0][0]), mouth) @ (middle - mouth)) > 0
            if raised and size[2] > below_mm:
                continue
            if any(_overlap(box, other) for i, other in enumerate(solid_boxes) if i != owner.get(members[g][0])):
                continue
            if any(np.abs(_box(face) - b).max() < 1e-3 for face in own for b in used):
                kept_for_setup += 1
                continue
            details[g] = {"rims": rims, "faces": own, "size": size, "at": middle, "raised": raised,
                          "diameter": None if raised else _diameter(own, size[1])}
        # A detail that carries something larger stays with it.
        while loose := {g for g, others in leads_to if g in details and not others <= details.keys()}:
            for g in loose:
                del details[g]

        # A small hole into a cavity is all that joins the cavity to the outside, so it stays.
        for g in [g for g, d in details.items() if len({group[i] for i, _ in d["rims"]}) > 1]:
            if not _joined(leads_to, {group[i] for i, _ in details[g]["rims"]}, details.keys()):
                del details[g]

        swap = BRepTools_ReShape()
        dropped = {i for g in details for i in members[g]}
        for i in dropped:
            swap.Remove(faces.FindKey(i))
        for detail in details.values():
            for i, wire in detail["rims"]:
                if i not in dropped:
                    swap.Remove(wire)
        result = swap.Apply(shape) if details else shape
        before, after = _volume(shape), _volume(result)
        left = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(result, TopAbs_SOLID, left)
        if details and (left.Extent() != solids.Extent() or after <= 0
                        or (BRepCheck_Analyzer(shape).IsValid() and not BRepCheck_Analyzer(result).IsValid())):
            raise SimplifyError(f"Leaving out details below {below_mm:g} mm did not give a valid solid.")
        report = {
            "below_mm": below_mm,
            "removed": _listed(details.values()),
            "removed_count": len(details),
            "faces": [faces.Extent(), faces.Extent() - len(dropped)],
            "volume_change_percent": round(100 * (after / before - 1), 3) if before else None,
            "kept_because_used": kept_for_setup,
        }
        if not details:
            return step, report
        Interface_Static.SetCVal_s("write.step.unit", "MM")
        writer = STEPControl_Writer()
        writer.Transfer(result, STEPControl_AsIs)
        if writer.Write(str(target)) != IFSelect_RetDone:
            raise SimplifyError("The simplified part could not be written.")
        return target.read_bytes(), report


def _listed(details) -> list[dict[str, Any]]:
    """Equal details in one row, with the places where they were."""
    rows: dict[tuple, dict[str, Any]] = {}
    for d in details:
        kind = "raised" if d["raised"] else "hole" if d["diameter"] else "recess"
        size = [round(float(v), 2) for v in d["size"]]
        row = rows.setdefault((kind, d["diameter"], *size), {
            "kind": kind, **({"diameter_mm": d["diameter"]} if d["diameter"] else {}), "size_mm": size, "at_mm": []})
        row["at_mm"].append([round(float(v), 3) for v in d["at"]])
    return sorted(rows.values(), key=lambda r: -r["size_mm"][1])


def in_words(report: dict[str, Any]) -> list[str]:
    """The report for a reader: what was left out and what that may hide."""
    def name(row: dict[str, Any]) -> str:
        if row.get("diameter_mm"):
            return f"hole Ø {row['diameter_mm']:g} mm"
        return {"raised": "raised detail", "recess": "recess"}.get(row["kind"], row["kind"]) + " " + " × ".join(
            f"{v:g}" for v in row["size_mm"]) + " mm"

    rows = [f"{len(r['at_mm'])} × {name(r)}" for r in report["removed"]]
    lines = [f"{report['removed_count']} details up to {report['below_mm']:g} mm: " + ", ".join(rows[:8])
             + (f" and {len(rows) - 8} other sizes" if len(rows) > 8 else "")
             + f". Volume {report['volume_change_percent']:+g} %."]
    if check := report.get("stress_check"):
        for place in check["need_a_look"]:
            at = ", ".join(f"{v:g}" for v in place["at_mm"])
            lines.append(f"Check the {place['kind']} at ({at}) mm: with it, the stress there could reach about "
                         f"{place['possible_mpa']:g} MPa, against {check['solved_peak_mpa']:g} MPa solved without it.")
        if check["need_a_look_count"] > len(check["need_a_look"]):
            lines.append(f"{check['need_a_look_count'] - len(check['need_a_look'])} more places need the same check.")
        lines.append(f"Estimate: {check['basis']}.")
    return lines


def _setup_places(setup: dict[str, Any]) -> list[tuple[dict, str]]:
    """Every entry of ``fix`` and ``load`` that says where it acts, as (container, key)."""
    places = []
    if isinstance(setup.get("fix"), list) and any(isinstance(v, dict) for v in setup["fix"]):
        setup["fix"] = [v if isinstance(v, dict) else {"at": v} for v in setup["fix"]]
        places += [(v, "at") for v in setup["fix"]]
    elif isinstance(setup.get("fix"), dict):
        places.append((setup["fix"], "at"))
    else:
        places.append((setup, "fix"))
    loads = setup.get("load")
    return places + [(v, "at") for v in (loads if isinstance(loads, list) else [loads]) if isinstance(v, dict) and "at" in v]


def simplify_for_setup(step: bytes, below_mm: float, fix: Any, load: Any) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
    """``simplify``, and ``fix`` and ``load`` in words that pick the same faces on the simplified part.

    The words are read on the original first. If one is unclear, nothing is left out, because it could be meant.
    """
    from aieng.geometry.backend import get_backend

    from .cae_setup_intent import resolve_face_intent

    def topology(data: bytes) -> dict[str, Any]:
        return get_backend("occ").extract_topology(data)

    def picked(shape: dict[str, Any], words: Any) -> list[dict[str, Any]]:
        hit = resolve_face_intent(shape, words)
        if hit.get("status") != "ok":
            raise UnclearPlace(words, hit)
        by_id = {e["id"]: e for e in shape["entities"] if e.get("type") == "face"}
        if missing := [i for i in hit["face_ids"] if i not in by_id]:
            raise SimplifyError(f"The part has no face {', '.join(missing)}.")
        return [by_id[i] for i in hit["face_ids"]]

    def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
        return (a["surface_type"] == b["surface_type"]
                and np.abs(np.subtract(a["bounding_box"], b["bounding_box"])).max() < 1e-3
                and (not a.get("normal") or not b.get("normal") or np.dot(a["normal"], b["normal"]) > 0.999))

    setup = copy.deepcopy({"fix": fix, "load": load})
    original = topology(step)
    meant = [(holder, key, picked(original, holder[key])) for holder, key in _setup_places(setup)]
    data, report = simplify(step, below_mm, [f["bounding_box"] for _, _, hits in meant for f in hits])
    if data is not step:
        now = topology(data)
        every = [e for e in now["entities"] if e.get("type") == "face"]
        for holder, key, hits in meant:
            match = [[f for f in every if same(f, hit)] for hit in hits]
            if any(len(m) != 1 for m in match):
                raise SimplifyError(f"A face of {holder[key]!r} could not be found again on the simplified part.")
            wanted = {m[0]["id"] for m in match}
            try:
                still = {f["id"] for f in picked(now, holder[key])}
            except SimplifyError:
                still = set()
            if still != wanted:
                holder[key] = ", ".join(f"@face:{i}" for i in sorted(wanted))
    return data, setup, report


def check_stress(package: Path, run_id: str, report: dict[str, Any]) -> dict[str, Any]:
    """How high the stress could be at the places that were left out, against the highest stress that was solved."""
    import zipfile

    from .result_figure import _deck_mesh, _nodal_von_mises

    with zipfile.ZipFile(package) as zf:
        base = f"simulation/runs/{run_id}/"
        nodes, _ = _deck_mesh(zf.read(base + "solver_input.inp").decode("utf-8", "replace"))
        stress = _nodal_von_mises(zf.read(base + "outputs/result.frd"))
    ids = [i for i in stress if i in nodes]
    points, values = np.array([nodes[i] for i in ids]), np.array([stress[i] for i in ids])
    peak, worst, flagged = float(values.max()), None, []
    for row in report["removed"]:
        for at in row["at_mm"]:
            distance = np.linalg.norm(points - at, axis=1)
            near = distance <= max(row["size_mm"][2] / 2 + row["size_mm"][1], distance.min() * 1.01)
            entry = {"kind": row["kind"], "size_mm": row["size_mm"], "at_mm": at,
                     "stress_mpa": round(float(values[near].max()), 4),
                     "possible_mpa": round(float(values[near].max()) * HOLE_FACTOR, 4)}
            if worst is None or entry["possible_mpa"] > worst["possible_mpa"]:
                worst = entry
            if entry["possible_mpa"] >= peak:
                flagged.append(entry)
    flagged.sort(key=lambda e: -e["possible_mpa"])
    return {"solved_peak_mpa": round(peak, 4), "highest": worst, "need_a_look_count": len(flagged), "need_a_look": flagged[:5],
            "basis": f"nodal von Mises near each place times {HOLE_FACTOR} (small round hole; sharp corners can be higher)"}
