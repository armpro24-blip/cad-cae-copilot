"""Numerical inspection of fixed STEP members of a validated package snapshot."""

import hashlib
import json
import math
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Circle
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Precision import Precision
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import (
    TopAbs_COMPOUND, TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED,
    TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX, TopAbs_WIRE,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape
from OCP.TopoDS import TopoDS, TopoDS_Face, TopoDS_Iterator, TopoDS_Shape

_VOLUME_EPS = 1e-8
# Allow one ppm for accumulated face integration and Boolean trimming error
# across four volumes. Scale by input volumes, not a possibly cancelling net.
_CUT_REL_TOL = 100 * _VOLUME_EPS


def _solids(shape: TopoDS_Shape, *, inspection: dict | None = None):
    # Stop at solids: only standalone vertex occurrences can be excluded.
    if shape.ShapeType() == TopAbs_SOLID:
        yield shape
    elif shape.ShapeType() == TopAbs_COMPOUND:
        children = TopoDS_Iterator(shape)
        while children.More():
            yield from _solids(children.Value(), inspection=inspection)
            children.Next()
    elif inspection is not None and shape.ShapeType() == TopAbs_VERTEX:
        inspection["excluded_vertex_count"] = inspection.get("excluded_vertex_count", 0) + 1
    else:
        raise ValueError("Unsupported non-solid STEP geometry")


def _volume(solid: TopoDS_Shape) -> float:
    props = GProp_GProps()
    # Integrate across B-spline spans so oscillating faces aren't undersampled.
    # Leave headroom for cancellation between outer and inner shells.
    error = BRepGProp.VolumePropertiesGK_s(solid, props, _VOLUME_EPS / 100, OnlyClosed=True, IsUseSpan=True)
    if not 0 <= error <= _VOLUME_EPS:
        raise ValueError("Unreliable closed solid volume integration")
    volume = props.Mass()
    if not math.isfinite(volume) or volume <= 0:
        raise ValueError("Invalid closed solid volume")
    return volume


def _read(
    archive: ZipFile, member: str, *, exclude_vertices: bool = False, allow_multiple_roots: bool = False,
) -> tuple[dict[str, TopoDS_Shape], dict]:
    if member not in archive.namelist():
        raise ValueError(f"Missing {member}")
    data = archive.read(member)
    reader = STEPControl_Reader()
    if reader.ReadStream(member, BytesIO(data)) != IFSelect_RetDone:
        raise ValueError(f"Invalid STEP: {member}")
    reader.SetSystemLengthUnit(1.0)  # mm per model unit
    roots = reader.NbRootsForTransfer()
    if allow_multiple_roots and roots > 1:
        if (not reader.WS().ModelCheckList().IsEmpty(True)
                or reader.TransferRoots() != roots or reader.NbShapes() != roots
                or not reader.WS().TransferReader().LastCheckList().IsEmpty(True)):
            raise ValueError(f"Incomplete STEP root transfer in {member}")
    elif roots != 1 or reader.TransferRoots() != 1:
        raise ValueError(f"Expected one transferable STEP root in {member}")
    shape = reader.OneShape()
    if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError(f"Invalid STEP shape in {member}")
    info = {"member": member, "sha256": hashlib.sha256(data).hexdigest()}
    if roots > 1:
        info["root_count"] = roots
        bodies = []
        for i in range(1, roots + 1):
            solids_in_root = list(_solids(reader.Shape(i)))
            if not solids_in_root:
                raise ValueError(f"No solids in root {i} of {member}")
            bodies.extend(solids_in_root)
    else:
        bodies = _solids(shape, inspection=info if exclude_vertices else None)
    solids = {f"body_{i:03d}": solid for i, solid in enumerate(bodies, 1)}
    if not solids:
        raise ValueError(f"No solids in {member}")
    return solids, info


def _vertex_scope(**members: dict) -> str:
    counts = [f"{role}={info['excluded_vertex_count']}" for role, info in members.items()
              if "excluded_vertex_count" in info]
    if not counts:
        return ""
    return f" Solids only; standalone vertices excluded ({', '.join(counts)}). Point preservation not assessed."


def _read_single(archive: ZipFile, member: str) -> tuple[TopoDS_Shape, dict]:
    solids, info = _read(archive, member, exclude_vertices=True)
    if len(solids) != 1:
        raise ValueError(f"Expected exactly one solid in {member}")
    solid, = solids.values()
    return solid, {**info, "volume_mm3": _volume(solid)}


def read_step_faces(snapshot: Path, role: str, land_faces: dict[str, TopoDS_Face] | None = None) -> tuple[dict, list[dict]]:
    """Measure one packaged STEP independently of the stored topology map."""
    from aieng.geometry.backend import _build_entities_ocp

    member = {
        "source": "geometry/source.step",
        "normalized": "geometry/normalized.step",
        "generated": "geometry/generated.step",
    }[role]
    with ZipFile(snapshot) as archive:
        solids, info = _read(archive, member, exclude_vertices=True, allow_multiple_roots=True)
    multi_root = info.pop("root_count", 1) > 1
    assembly = len(solids) > 1
    scope = "one solid"
    if assembly:
        info["solid_count"] = len(solids)
        scope = "individual solids (no fit assessment or net volume)"
    faces = []
    # TopoDS_Iterator accumulates parent placements. Extract occurrences separately
    # so repeated geometry cannot share a face ID or lose its owner.
    for body_id, solid in solids.items():
        volume = _volume(solid)
        if not assembly:
            info["volume_mm3"] = volume
        expected = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(solid, TopAbs_FACE, expected)
        extracted = [e for e in _build_entities_ocp(solid) if e["type"] == "face"]
        if not extracted or len(extracted) != expected.Size():
            raise ValueError(f"Incomplete face extraction from {member}")
        prefix = f"step:{role}:{body_id}:" if assembly else f"step:{role}:"
        ids = set()
        for index, face in enumerate(extracted, 1):
            if face.get("body_id") != "body_001" or not face.get("id") or face["id"] in ids:
                raise ValueError(f"Ambiguous face or owner in {member}")
            ids.add(face["id"])
            face["body_id"] = body_id
            face["id"] = prefix + face["id"]
            if land_faces is not None and face.get("surface_type") == "plane":
                # _build_entities_ocp assigns IDs by this same one-based TopExp map.
                if face["id"] != f"{prefix}face_{index:03d}":
                    raise ValueError("Ambiguous STEP face for land measurement")
                land_faces[face["id"]] = TopoDS.Face_s(expected.FindKey(index))
        faces.extend(extracted)
    return {
        **info,
        # _read rejects invalid roots before selecting solids or filtering faces.
        "brep_validity": {
            "status": "pass", "method": "OCP BRepCheck_Analyzer",
            "scope": "all transferred STEP roots" if multi_root else "whole transferred STEP root",
        },
        "provenance": {"extraction_backend": "occ", "extraction_mode": "parsed_from_step", "real_step_parsing": True},
        "scope": (
            f"Independent packaged STEP readback, {scope} in imported XYZ (mm, mm^2). "
            "Measurements depend on kernel tolerances. Face and body IDs are local to this "
            "STEP hash only, not project selections. No revision or design intent inferred."
            + (" Use body IDs with this sha256 in compare_step_to.body_map for source or generated."
               if assembly and role != "normalized" and "excluded_vertex_count" not in info else "")
            + _vertex_scope(**{role: info})
        ),
    }, faces


_LAND_BUDGET = 4096


def _land_box(shape: TopoDS_Shape) -> Bnd_Box:
    # Bound exact geometry with shape tolerances, not a display tessellation.
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    if shape.ShapeType() == TopAbs_EDGE:
        # Extrema also considers endpoint vertices, which have their own tolerances.
        for endpoint in (TopExp.FirstVertex_s(shape), TopExp.LastVertex_s(shape)):
            BRepBndLib.Add_s(endpoint, box, False)
    if box.IsVoid() or box.IsOpen() or not all(map(math.isfinite, box.Get())):
        raise ValueError("Invalid land bounds")
    return box


def _rim_circle(boundary):
    # _read validates the topology. On a closed inner wire, co-circular
    # arcs must traverse the same way for exactly one turn, in any edge order.
    spans = []
    for edge in boundary:
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() != GeomAbs_Circle:
            return None
        arc = curve.Circle()
        span = curve.LastParameter() - curve.FirstParameter()
        if not (0 < span <= math.tau + Precision.Angular_s() and 0 < arc.Radius() < math.inf):
            return None
        direction = arc.Axis().Direction()
        if edge.Orientation() == TopAbs_REVERSED:
            direction.Reverse()
        elif edge.Orientation() != TopAbs_FORWARD:
            return None
        if not spans:
            circle, normal = arc, direction
        elif not (arc.Location().IsEqual(circle.Location(), Precision.Confusion_s())
                  and abs(arc.Radius() - circle.Radius()) <= Precision.Confusion_s()
                  and direction.IsEqual(normal, Precision.Angular_s())):
            return None
        spans.append(span)
    if abs(math.fsum(spans) - math.tau) <= Precision.Angular_s():
        return circle
    return None


def measure_lands(faces: list[dict], land_faces: dict[str, TopoDS_Face]) -> None:
    """Annotate only the requested page, bounding edge visits and distance calls together."""
    remaining = _LAND_BUDGET
    for row in faces:
        if row.get("surface_type") != "plane":
            continue
        face = land_faces[row["id"]]
        outer = BRepTools.OuterWire_s(face)
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        boundaries = []
        rims = []
        while wires.More():
            wire = wires.Current()
            edges = TopExp_Explorer(wire, TopAbs_EDGE)
            boundary = []
            while edges.More():
                remaining -= 1
                if remaining < 0:
                    raise ValueError("Land measurement budget exceeded; request fewer faces")
                boundary.append(TopoDS.Edge_s(edges.Current()))
                edges.Next()
            if not boundary or outer.IsNull():
                raise ValueError("Incomplete STEP face boundary")
            start = len(boundaries)
            boundaries.extend(boundary)
            if not wire.IsSame(outer):
                if not BRep_Tool.IsClosed_s(wire):
                    raise ValueError("Incomplete STEP face boundary")
                circle = _rim_circle(boundary)
                if circle is not None:
                    rims.append((range(start, len(boundaries)), circle))
            wires.Next()

        row["lands"] = []
        if not rims:
            continue
        boxes = [_land_box(edge) for edge in boundaries]
        for rim, circle in rims:
            # On a valid plane every competing wire lies outside the inner disk.
            center = circle.Location()
            vertex = BRepBuilderAPI_MakeVertex(center).Vertex()
            point = _land_box(vertex)
            # Only compare cached boxes in the quadratic pass. Stop only when
            # no remaining edge can improve an actual trimmed-edge distance.
            candidates = []
            for i, box in enumerate(boxes):
                if i in rim:
                    continue
                lower = point.Distance(box)
                if not math.isfinite(lower) or lower < 0:
                    raise ValueError("Invalid land bounds")
                candidates.append((lower, i))
            nearest = math.inf
            for lower, index in sorted(candidates):
                if lower > nearest:
                    break
                remaining -= 1
                if remaining < 0:
                    raise ValueError("Land measurement budget exceeded; request fewer faces")
                check = BRepExtrema_DistShapeShape(vertex, boundaries[index])
                if not check.IsDone() or not check.NbSolution():
                    raise ValueError("Incomplete land distance check")
                distance = check.Value()
                if not math.isfinite(distance) or distance < 0:
                    raise ValueError("Invalid land distance")
                nearest = min(nearest, distance)
            gap = nearest - circle.Radius()
            if not math.isfinite(gap) or gap < 0:
                raise ValueError("Invalid land distance")
            row["lands"].append(dict(center_xyz_mm=list(center.Coord()), diameter_mm=2 * circle.Radius(),
                                     min_land_mm=gap))


def _bounds(solids: list[TopoDS_Shape]) -> tuple:
    box = Bnd_Box()
    for solid in solids:
        BRepBndLib.AddOptimal_s(solid, box, False, False)
    bounds = box.Get()
    if box.IsOpen() or not all(map(math.isfinite, bounds)):
        raise ValueError("Invalid solid bounds")
    return bounds


class _InvalidCut(ValueError):
    pass


def _difference(left: TopoDS_Shape, right: TopoDS_Shape) -> dict:
    cut = BRepAlgoAPI_Cut(left, right)
    if not cut.IsDone() or cut.Shape().IsNull():
        raise ValueError("OCC Boolean difference failed or produced invalid geometry")
    if not BRepCheck_Analyzer(cut.Shape()).IsValid():
        raise _InvalidCut("OCC Boolean difference failed or produced invalid geometry")
    solids = list(_solids(cut.Shape()))
    if not solids:
        return {"volume_mm3": 0.0, "bounds_xyz_mm": None}
    bounds = _bounds(solids)
    return {"volume_mm3": math.fsum(map(_volume, solids)),
            "bounds_xyz_mm": {"min": list(bounds[:3]), "max": list(bounds[3:])}}


def _boolean(op, left: TopoDS_Shape, right: TopoDS_Shape) -> TopoDS_Shape:
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(left)
    tools.Append(right)
    op.SetNonDestructive(True)
    op.SetArguments(args)
    op.SetTools(tools)
    op.Build()
    if not op.IsDone() or op.Shape().IsNull():
        raise ValueError("Incomplete Boolean")
    return op.Shape()


def _checked_solids(op, left: TopoDS_Shape, right: TopoDS_Shape) -> list[TopoDS_Shape]:
    result = _boolean(op, left, right)
    if not BRepCheck_Analyzer(result).IsValid():
        raise ValueError("Invalid probe result")
    return list(_solids(result))


def _probe(solid: TopoDS_Shape, material: TopoDS_Shape, opposite: TopoDS_Shape) -> str | None:
    if not BRepCheck_Analyzer(solid).IsValid():
        return None
    shells = TopExp_Explorer(solid, TopAbs_SHELL)
    while shells.More():
        if not BRep_Tool.IsClosed_s(shells.Current()):
            return None
        shells.Next()
    volume = _volume(solid)
    inside = _checked_solids(BRepAlgoAPI_Common(), solid, material)
    if (abs(math.fsum(map(_volume, inside)) - volume) > _CUT_REL_TOL * volume
            or _checked_solids(BRepAlgoAPI_Common(), solid, opposite)
            or _checked_solids(BRepAlgoAPI_Cut(), solid, material)):
        return None
    bounds = [f"{v:.9g}" for v in _bounds([solid])]
    return f"{volume:.9g} mm3 XYZ mm [{','.join(bounds[:3])}] to [{','.join(bounds[3:])}]"


def _local_evidence(archive: ZipFile) -> str:
    # The original cuts may have changed operand tolerances. Start from fresh imports.
    source, _ = _read_single(archive, "geometry/source.step")
    generated, _ = _read_single(archive, "geometry/generated.step")
    changes = _wall_changes(source, generated, "source", "generated")
    regions = []
    for direction, material, opposite in (("added", generated, source), ("removed", source, generated)):
        try:
            cut = _boolean(BRepAlgoAPI_Cut(), material, opposite)
            candidates = TopExp_Explorer(cut, TopAbs_SOLID)
            reported = 0
            for _ in range(8):
                if not candidates.More() or reported == 3:
                    break
                solid = candidates.Current()
                candidates.Next()
                try:
                    region = _probe(solid, material, opposite)
                except Exception:
                    continue  # An uncertain region says nothing about its siblings.
                if region:
                    regions.append(f"{direction} {region}")
                    reported += 1
        except Exception:
            continue  # Still try the other direction.
    if not regions:
        return changes
    return (" Local OCC checks only (incomplete, may overlap; do not sum; no approval): "
            + "; ".join(regions) + changes)


def _recorded_last_edit(snapshot: Path, archive: ZipFile) -> dict | None:
    from ..cad_observation import _LAST_EDIT_DIFF_PATH, _summarize_last_edit_diff
    from ..package_inspection import PackageReadCache
    from ..project_io import REVALIDATION_STATUS_PATH
    from ..step_load_cases import _unique_object

    try:
        topology = "geometry/topology_map.json"
        for name, mib in ((_LAST_EDIT_DIFF_PATH, 1), (REVALIDATION_STATUS_PATH, 1), (topology, 16)):
            if archive.getinfo(name).file_size > mib * 1024**2:
                return None
        with PackageReadCache(snapshot) as reader:
            payload = json.loads(reader.read(_LAST_EDIT_DIFF_PATH), object_pairs_hook=_unique_object)
            # Reject ambiguous identities before model_snapshot parses the cached bytes.
            for name in (REVALIDATION_STATUS_PATH, topology):
                json.loads(reader.read(name), object_pairs_hook=_unique_object)
            edit = _summarize_last_edit_diff(payload, reader)
        if not edit or not edit.get("facts"):
            return None
    except (KeyError, ValueError, RecursionError, OSError):
        return None  # Optional package evidence must not invalidate the STEP measurements.
    keys = ("from_revision_id", "from_geometry_id", "to_revision_id", "certainty",
            "tool", "facts", "facts_omitted", "provenance")
    return {key: edit[key] for key in keys if key in edit}


def _bounded_faces(before: TopoDS_Shape, after: TopoDS_Shape) -> tuple[dict, dict] | None:
    from ..step_bore import solid_faces

    for solid in (before, after):
        for kind, limit in ((TopAbs_FACE, 1024), (TopAbs_EDGE, 4096)):
            items = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(solid, kind, items)
            if items.Size() > limit:
                return None
    return solid_faces([before]), solid_faces([after])


def _wall_changes(before: TopoDS_Shape, after: TopoDS_Shape,
                  original: str = "reference", edited: str = "delivered") -> str:
    try:
        from ..step_change_list import _measurements

        faces = _bounded_faces(before, after)
        rows = sorted(_measurements(*faces)) if faces else []
        if not rows:
            return ""
        limit = 8
        return (
            f"\nPartial measured wall changes in STEP XYZ (mm), {original} (original) → {edited} (edited). "
            "Matched axis-aligned walls only; no preservation, fit or approval inferred.\n"
            + "\n".join(rows[:limit])
            + (f"\n{len(rows) - limit} more omitted." if len(rows) > limit else "")
        )
    except Exception:
        return ""  # Optional measurements must not mask the Boolean outcome.


def compare_step_pair(snapshot: Path) -> dict:
    """Measure directed differences in the imported global frame without registration."""
    with ZipFile(snapshot) as archive:
        source, source_info = _read_single(archive, "geometry/source.step")
        generated, generated_info = _read_single(archive, "geometry/generated.step")
        edit = _recorded_last_edit(snapshot, archive)
        exclusions = _vertex_scope(source=source_info, generated=generated_info)
        cuts = _cuts(source, generated, source_info["volume_mm3"], generated_info["volume_mm3"],
                     archive=archive, evidence=exclusions)
    result = {"source": source_info, "generated": generated_info,
              **cuts, **_scope("source", "generated")}
    result["scope"] += exclusions
    if result["added"]["volume_mm3"] and result["removed"]["volume_mm3"]:
        try:
            from ..step_bore import bore_site_difference

            faces = _bounded_faces(source, generated)
            site = bore_site_difference(*faces) if faces else None
        except Exception:
            site = None  # Optional face extraction must not invalidate successful cuts.
        if site:
            result["bore_site_difference"] = site
            result["scope"] += (
                " Inward wall sites only (original = source, edited = generated);"
                " no feature identity, edit history or through status inferred."
            )
    if edit:
        result["recorded_last_edit"] = edit
        result["scope"] += (
            " The measured source-to-generated delta may span multiple edits. The partial last-edit"
            " record is separate; source.step is not necessarily the previous revision."
        )
    return result


_MATERIALS = "simulation/cae_imports/parsed_materials.json"


def _nominal_mass(snapshot: Path, step: dict) -> dict | None:
    from aieng.simulation.cae_setup_writer import authored_setup_document
    from ..cad_generation import _assembly_step
    from ..step_load_cases import _unique_object

    with ZipFile(snapshot) as archive:
        def read(member: str, mib: int = 1) -> dict:
            if archive.getinfo(member).file_size > mib * 1024**2:
                raise ValueError("Oversized mass evidence")
            return json.loads(archive.read(member), object_pairs_hook=_unique_object)

        doc = read(_MATERIALS)
        materials = doc["materials"]
        if (not isinstance(materials, list) or len(materials) != 1
                or doc != authored_setup_document("materials", materials, authored_by="cae.setup_static")
                or "simulation/setup.yaml" in archive.namelist()):
            return None  # No imports, part assignments or competing setup.
        material = materials[0]
        name, density = material["name"], material["density"]
        if (not isinstance(name, str) or not name.strip() or len(name) > 256
                or set(material) - {"name", "density", "elastic", "yield_strength"}
                or type(density) not in (int, float) or not math.isfinite(density) or density <= 0):
            return None
        settings = read("simulation/solver_settings.json")
        if (settings["solver"] != "CalculiX" or settings["analysis_type"] != "static"
                or set(settings) - {"solver", "analysis_type", "mesh_size_mm"}
                or read("manifest.json")["units"] != {"length": "mm", "mass": "kg", "force": "N", "stress": "MPa"}):
            return None
        summary = "simulation/preprocessing_summary.json"
        if summary in archive.namelist() and read(summary)["artifacts"]["materials"] != materials:
            return None

        topology = read("geometry/topology_map.json", 16)
        current = _assembly_step(archive, topology)
        if not current or hashlib.sha256(current).hexdigest() != step["sha256"]:
            return None
        # Topology stores rounded volumes. Use only as a consistency check.
        volume, = [e["volume"] for e in topology["entities"] if e["type"] == "solid"]
        if (type(volume) not in (int, float) or volume <= 0
                or not math.isclose(volume, step["volume_mm3"], rel_tol=_CUT_REL_TOL, abs_tol=5e-5)):
            return None

    mass = step["volume_mm3"] * density * 1000
    if not math.isfinite(mass) or mass <= 0:
        return None
    return {"material": name, "density_tonne_mm3": density, "mass_kg": mass}


def _mass_comparison(snapshot: Path, delivery: Path, result: dict) -> dict | None:
    try:
        before = _nominal_mass(snapshot, result["reference"])
        after = _nominal_mass(delivery, result["delivered"])
        if not before or not after:
            return None
        a, b = before["mass_kg"], after["mass_kg"]
        change = 0.0 if math.isclose(a, b, rel_tol=_CUT_REL_TOL) else b - a
        percent = change / a * 100
        if not math.isfinite(percent):
            return None
    except Exception:
        return None  # Optional package evidence must not invalidate successful cuts.
    return {
        "reference": before, "delivered": after,
        "change_kg": change, "change_percent": percent,
        "scope": (
            f"Nominal only: each current STEP OCC volume (mm^3) × uniform cae.setup_static "
            f"density (tonne/mm^3) from {_MATERIALS} × 1000 kg/tonne. Delivered minus reference, "
            f"percent of reference; relative differences <= {_CUT_REL_TOL:g} reported as zero. "
            "Not actual weight or an acceptance assessment."
        ),
    }


def compare_step_to(snapshot: Path, project_id: str, reference_member: str,
                    delivery: Path, delivery_id: str, body_map: dict | None = None,
                    *, delivered_member: str = "source") -> dict:
    """Compare selected STEP members of two package snapshots."""
    members = {"source": "geometry/source.step", "generated": "geometry/generated.step"}
    with ZipFile(snapshot) as archive:
        reference, ref_info = _read(archive, members[reference_member], exclude_vertices=body_map is None,
                                    allow_multiple_roots=True)
    with ZipFile(delivery) as archive:
        delivered, delivered_info = _read(archive, members[delivered_member], exclude_vertices=body_map is None,
                                    allow_multiple_roots=True)
    result = {
        "reference": {"project_id": project_id, **ref_info},
        "delivered": {"project_id": delivery_id, **delivered_info},
        **_scope("reference", "delivered"),
    }
    if body_map is None:
        exclusions = _vertex_scope(reference=ref_info, delivered=delivered_info)
        for side, bodies in (("reference", reference), ("delivered", delivered)):
            if len(bodies) != 1:
                if exclusions:
                    raise ValueError("Comparisons with standalone vertices require exactly one solid per member")
                raise ValueError(f"Expected exactly one solid in {result[side]['member']}; "
                                 "use compare_step_to.body_map with both face_query hashes and all body IDs")
            result[side]["volume_mm3"] = _volume(bodies["body_001"])
        before, after = reference["body_001"], delivered["body_001"]
        # Measure before either cut can change operand tolerances.
        changes = exclusions + _wall_changes(before, after)
        result["scope"] += changes
        cuts = _cuts(before, after, result["reference"]["volume_mm3"], result["delivered"]["volume_mm3"],
                     evidence=changes)
        if mass := _mass_comparison(snapshot, delivery, result):
            result["nominal_mass"] = mass
        return {**result, **cuts}

    pairs = body_map["pairs"]
    for side, bodies in (("reference", reference), ("delivered", delivered)):
        if body_map[f"{side}_sha256"] != result[side]["sha256"]:
            raise ValueError(f"Stale {side} sha256; repeat face_query and check the mapping")
        if len(pairs) != len(bodies) or {pair[side] for pair in pairs} != bodies.keys():
            raise ValueError(f"Pair each {side} body ID exactly once")
        result[side]["solid_count"] = len(bodies)
    result["scope"] += " Caller-supplied pairs only; no inferred correspondence, fit check or net assembly volume."
    result["body_pairs"] = []
    for pair in pairs:
        before, after = reference[pair["reference"]], delivered[pair["delivered"]]
        before_volume, after_volume = _volume(before), _volume(after)
        result["body_pairs"].append({
            **pair, "reference_volume_mm3": before_volume, "delivered_volume_mm3": after_volume,
            **_cuts(before, after, before_volume, after_volume, pair),
        })
    return result


def _same_brep(before: TopoDS_Shape, after: TopoDS_Shape) -> bool:
    # Coincident cuts can produce invalid solids. Compare the full placed BReps first.
    from OCP.BinTools import BinTools

    left, right = BytesIO(), BytesIO()
    BinTools.Write_s(before, left)
    BinTools.Write_s(after, right)
    return left.tell() > 0 and left.getvalue() == right.getvalue()


def _cuts(before: TopoDS_Shape, after: TopoDS_Shape, before_volume: float, after_volume: float,
          pair: dict | None = None, *, archive: ZipFile | None = None, evidence: str = "") -> dict:
    net = after_volume - before_volume
    if pair and net == 0 and _same_brep(before, after):
        return {
            "method": "identical_occt_binary_brep",
            "added": {"volume_mm3": 0.0, "bounds_xyz_mm": None},
            "removed": {"volume_mm3": 0.0, "bounds_xyz_mm": None},
        }
    try:
        added = _difference(after, before)
        removed = _difference(before, after)
        gain, loss = added["volume_mm3"], removed["volume_mm3"]
        if not (0 <= gain <= after_volume * (1 + _CUT_REL_TOL)
                and 0 <= loss <= before_volume * (1 + _CUT_REL_TOL)
                and abs((gain - loss) - net) <= _CUT_REL_TOL * max(before_volume, after_volume)):
            raise ValueError("Inconsistent OCC Boolean difference volumes")
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "OCC Boolean difference failed"
        context = f"reference {pair['reference']} -> delivered {pair['delivered']}: " if pair else ""
        if archive is not None and isinstance(exc, _InvalidCut):
            try:
                evidence += _local_evidence(archive)
            except Exception:
                pass  # Preserve the original failure if re-import fails.
        raise ValueError(
            f"{context}{reason}. Net change only: before={before_volume:.12g} mm3, "
            f"after={after_volume:.12g} mm3, net={net:+.12g} mm3; "
            f"added and removed volumes and locations unknown.{evidence}"
        ) from exc
    return {"added": added, "removed": removed}


def _scope(left: str, right: str) -> dict:
    return {
        "scope": (
            f"Packaged STEP only, global XYZ without alignment. OCC solid cuts: added = {right} "
            f"minus {left}; removed = {left} minus {right}. Numerical estimates subject to imported "
            "shape and kernel tolerances; empty means no resolved solid, not proof of identity. "
            "Difference bounds locate changes. Their separation does not measure feature travel. "
            "Check corresponding faces with face_query on both models before reporting a shift. "
            "No revision history, original CAD provenance or approval inferred."
        ),
        "occ_confusion_mm": Precision.Confusion_s(),
        "boolean_fuzzy_mm": BRepAlgoAPI_Cut().FuzzyValue(),
        "face_volume_relative_tolerance": _VOLUME_EPS,
    }
