"""Numerical inspection of fixed STEP members of a validated package snapshot."""

import hashlib
import math
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from OCP.Bnd import Bnd_Box
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Precision import Precision
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS_Iterator, TopoDS_Shape

_VOLUME_EPS = 1e-8


def _solids(shape: TopoDS_Shape):
    # Don't silently discard loose faces or wires from a mixed compound.
    if shape.ShapeType() == TopAbs_SOLID:
        yield shape
    elif shape.ShapeType() == TopAbs_COMPOUND:
        children = TopoDS_Iterator(shape)
        while children.More():
            yield from _solids(children.Value())
            children.Next()
    else:
        raise ValueError("Unsupported non-solid STEP geometry")


def _volume(solid: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props, _VOLUME_EPS, True)
    volume = props.Mass()
    if not math.isfinite(volume) or volume <= 0:
        raise ValueError("Invalid closed solid volume")
    return volume


def _read(archive: ZipFile, member: str) -> tuple[list[TopoDS_Shape], dict]:
    if member not in archive.namelist():
        raise ValueError(f"Missing {member}")
    data = archive.read(member)
    reader = STEPControl_Reader()
    if reader.ReadStream(member, BytesIO(data)) != IFSelect_RetDone:
        raise ValueError(f"Invalid STEP: {member}")
    reader.SetSystemLengthUnit(1.0)  # mm per model unit
    if reader.NbRootsForTransfer() != 1 or reader.TransferRoots() != 1:
        raise ValueError(f"Expected one transferable STEP root in {member}")
    shape = reader.OneShape()
    if shape.IsNull() or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError(f"Invalid STEP shape in {member}")
    solids = list(_solids(shape))
    if not solids:
        raise ValueError(f"No solids in {member}")
    return solids, {"member": member, "sha256": hashlib.sha256(data).hexdigest()}


def _read_single(archive: ZipFile, member: str) -> tuple[TopoDS_Shape, dict]:
    solids, info = _read(archive, member)
    if len(solids) != 1:
        raise ValueError(f"Expected exactly one solid in {member}")
    return solids[0], {**info, "volume_mm3": _volume(solids[0])}


def read_step_faces(snapshot: Path, role: str) -> tuple[dict, list[dict]]:
    """Measure one packaged STEP independently of the stored topology map."""
    from aieng.geometry.backend import _build_entities_ocp

    member = {
        "source": "geometry/source.step",
        "normalized": "geometry/normalized.step",
        "generated": "geometry/generated.step",
    }[role]
    with ZipFile(snapshot) as archive:
        solids, info = _read(archive, member)
    assembly = len(solids) > 1
    scope = "one solid"
    if assembly:
        info["solid_count"] = len(solids)
        scope = "individual solids (no fit assessment or net volume)"
    faces = []
    # TopoDS_Iterator accumulates parent placements. Extract occurrences separately
    # so repeated geometry cannot share a face ID or lose its owner.
    for index, solid in enumerate(solids, 1):
        volume = _volume(solid)
        if not assembly:
            info["volume_mm3"] = volume
        expected = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(solid, TopAbs_FACE, expected)
        extracted = [e for e in _build_entities_ocp(solid) if e["type"] == "face"]
        if not extracted or len(extracted) != expected.Size():
            raise ValueError(f"Incomplete face extraction from {member}")
        body_id = f"body_{index:03d}"
        prefix = f"step:{role}:{body_id}:" if assembly else f"step:{role}:"
        ids = set()
        for face in extracted:
            if face.get("body_id") != "body_001" or not face.get("id") or face["id"] in ids:
                raise ValueError(f"Ambiguous face or owner in {member}")
            ids.add(face["id"])
            face["body_id"] = body_id
            face["id"] = prefix + face["id"]
        faces.extend(extracted)
    return {
        **info,
        "provenance": {"extraction_backend": "occ", "extraction_mode": "parsed_from_step", "real_step_parsing": True},
        "scope": (
            f"Independent packaged STEP readback, {scope} in imported XYZ (mm, mm^2). "
            "Measurements depend on kernel tolerances. Face and body IDs are local to this "
            "inspection only, not project selections. No revision or design intent inferred."
        ),
    }, faces


def _difference(left: TopoDS_Shape, right: TopoDS_Shape) -> dict:
    cut = BRepAlgoAPI_Cut(left, right)
    if not cut.IsDone() or cut.Shape().IsNull() or not BRepCheck_Analyzer(cut.Shape()).IsValid():
        raise ValueError("OCC Boolean difference failed or produced invalid geometry")
    solids = list(_solids(cut.Shape()))
    if not solids:
        return {"volume_mm3": 0.0, "bounds_xyz_mm": None}
    box = Bnd_Box()
    for solid in solids:
        BRepBndLib.AddOptimal_s(solid, box, False, False)
    bounds = box.Get()
    if box.IsOpen() or not all(map(math.isfinite, bounds)):
        raise ValueError("Invalid solid bounds")
    return {"volume_mm3": math.fsum(map(_volume, solids)),
            "bounds_xyz_mm": {"min": list(bounds[:3]), "max": list(bounds[3:])}}


def compare_step_pair(snapshot: Path) -> dict:
    """Measure directed differences in the imported global frame without registration."""
    with ZipFile(snapshot) as archive:
        source, source_info = _read_single(archive, "geometry/source.step")
        generated, generated_info = _read_single(archive, "geometry/generated.step")
    return {"source": source_info, "generated": generated_info,
            **_compare(source, generated, "source", "generated")}


def compare_step_to(snapshot: Path, project_id: str, reference_member: str,
                    delivery: Path, delivery_id: str) -> dict:
    """Compare a named reference against the delivered project's imported source."""
    member = {"source": "geometry/source.step", "generated": "geometry/generated.step"}[reference_member]
    with ZipFile(snapshot) as archive:
        reference, ref_info = _read_single(archive, member)
    with ZipFile(delivery) as archive:
        delivered, delivered_info = _read_single(archive, "geometry/source.step")
    return {
        "reference": {"project_id": project_id, **ref_info},
        "delivered": {"project_id": delivery_id, **delivered_info},
        **_compare(reference, delivered, "reference", "delivered"),
    }


def _compare(before: TopoDS_Shape, after: TopoDS_Shape, left: str, right: str) -> dict:
    return {
        "added": _difference(after, before),
        "removed": _difference(before, after),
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
