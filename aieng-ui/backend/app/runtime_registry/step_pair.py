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
from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_SOLID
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


def _read(archive: ZipFile, member: str) -> tuple[TopoDS_Shape, dict]:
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
    if len(solids) != 1:
        raise ValueError(f"Expected exactly one solid in {member}")
    return solids[0], {"member": member, "sha256": hashlib.sha256(data).hexdigest(),
                       "volume_mm3": _volume(solids[0])}


def read_step_faces(snapshot: Path, role: str) -> tuple[dict, list[dict]]:
    """Measure one packaged STEP independently of the stored topology map."""
    from aieng.geometry.backend import _build_entities_ocp

    member = {"source": "geometry/source.step", "generated": "geometry/generated.step"}[role]
    with ZipFile(snapshot) as archive:
        solid, info = _read(archive, member)
    faces = [e for e in _build_entities_ocp(solid) if e["type"] == "face"]
    if not faces:
        raise ValueError(f"No faces extracted from {member}")
    for face in faces:
        face["id"] = f"step:{role}:{face['id']}"
    return {
        **info,
        "provenance": {"extraction_backend": "occ", "extraction_mode": "parsed_from_step", "real_step_parsing": True},
        "scope": (
            "Independent packaged STEP readback, one solid in imported XYZ (mm, mm^2). "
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
        source, source_info = _read(archive, "geometry/source.step")
        generated, generated_info = _read(archive, "geometry/generated.step")
    return {
        "source": source_info,
        "generated": generated_info,
        "added": _difference(generated, source),
        "removed": _difference(source, generated),
        "scope": (
            "Packaged STEP only, global XYZ without alignment. OCC solid cuts: added = generated "
            "minus source; removed = source minus generated. Numerical estimates subject to imported "
            "shape and kernel tolerances; empty means no resolved solid, not proof of identity. "
            "No revision history, original CAD provenance or approval inferred."
        ),
        "occ_confusion_mm": Precision.Confusion_s(),
        "boolean_fuzzy_mm": BRepAlgoAPI_Cut().FuzzyValue(),
        "face_volume_relative_tolerance": _VOLUME_EPS,
    }
