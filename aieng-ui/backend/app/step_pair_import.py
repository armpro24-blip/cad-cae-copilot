"""Combine two explicitly supplied STEP solids without changing their placement."""

import math
from io import BytesIO
from pathlib import Path

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.StepBasic import (
    StepBasic_ConversionBasedUnitAndPlaneAngleUnit,
    StepBasic_NamedUnit,
    StepBasic_PlaneAngleUnit,
    StepBasic_SiUnitAndPlaneAngleUnit,
)
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.StepVisual import StepVisual_SurfaceStyleRendering
from OCP.TColStd import TColStd_SequenceOfAsciiString as Units
from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_SOLID
from OCP.TopoDS import TopoDS_Iterator, TopoDS_Shape


def _check_model(reader: STEPControl_Reader, path: Path) -> None:
    # Paired imports retain solids, not rendering styles. Unknown failures still block.
    checks = reader.WS().ModelCheckList()
    checks.Start()
    while checks.More():
        check = checks.Value()
        if check.NbFails() and not isinstance(check.Entity(), StepVisual_SurfaceStyleRendering):
            entity = check.Entity()
            if isinstance(entity, (
                StepBasic_PlaneAngleUnit,
                StepBasic_ConversionBasedUnitAndPlaneAngleUnit,
                StepBasic_SiUnitAndPlaneAngleUnit,
            )):
                reason = "angular unit definition"
            elif isinstance(entity, StepBasic_NamedUnit):
                reason = "unit definition"
            else:
                reason = "model data"
            raise ValueError(
                f"STEP model check failed for {path.name}: invalid {reason}. "
                "Inspect separately for diagnostics only. Re-export with explicit units before pairing."
            )
        checks.Next()


def _read_solid(path: Path) -> TopoDS_Shape:
    data = path.read_bytes()
    # OCCT can accept an incomplete exchange or stop after the first one.
    end = b"END-ISO-10303-21;"
    if not data.rstrip().endswith(end) or data.count(end) != 1:
        raise ValueError(f"Expected one complete STEP file: {path.name}")
    reader = STEPControl_Reader()
    if reader.ReadStream("part.step", BytesIO(data)) != IFSelect_RetDone:
        raise ValueError(f"Invalid STEP file: {path.name}")
    _check_model(reader, path)
    reader.SetSystemLengthUnit(1.0)  # Convert declared lengths to mm.
    lengths = Units()
    reader.FileUnits(lengths, Units(), Units())
    if lengths.Size() != 1 or not lengths.Value(1).ToCString().strip():
        raise ValueError(f"Expected one STEP length unit: {path.name}")
    roots = reader.NbRootsForTransfer()
    if roots != 1:
        raise ValueError(f"Expected one transferable STEP root, found {roots}: {path.name}")
    if reader.TransferRoots() != 1:
        raise ValueError(f"STEP root transfer failed: {path.name}. Inspect separately or re-export.")
    checks = reader.WS().TransferReader().LastCheckList()
    if not checks.IsEmpty(False):
        issue = "warnings" if checks.IsEmpty(True) else "failures"
        raise ValueError(
            f"STEP transfer reported {issue} for {path.name}. Inspect separately or re-export."
        )

    # Unwrap singleton assemblies only: searching for a solid could drop siblings.
    shape = reader.OneShape()
    while not shape.IsNull() and shape.ShapeType() == TopAbs_COMPOUND and shape.NbChildren() == 1:
        shape = TopoDS_Iterator(shape).Value()
    if not shape.IsNull() and shape.ShapeType() == TopAbs_COMPOUND and shape.NbChildren() > 1:
        raise ValueError(
            f"Paired import requires one solid per file. {path.name} contains a compound "
            f"with {shape.NbChildren()} children. Import separately. For a read-only fit check "
            "use cad_validate_subpart with import_step on both authorized local files. "
            "Check each solid's bounding_box() and intersect overlapping candidates."
        )
    if shape.IsNull() or shape.ShapeType() != TopAbs_SOLID or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError(f"Expected exactly one valid STEP solid: {path.name}")
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, True)
    if not math.isfinite(props.Mass()) or props.Mass() <= 0:
        raise ValueError(f"Invalid closed solid volume: {path.name}")
    return shape


def combine_step_pair(first: Path, second: Path) -> bytes:
    """Write two independent STEP roots in input order and mm, or raise ValueError."""
    try:
        writer = STEPControl_Writer()
        for path in (first, second):
            if writer.Transfer(_read_solid(path), STEPControl_AsIs) != IFSelect_RetDone:
                raise ValueError(f"Cannot export STEP solid: {path.name}")
        output = BytesIO()
        if writer.WriteStream(output) != IFSelect_RetDone:
            raise ValueError("Cannot write STEP pair.")
        return output.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Cannot read or combine STEP solids.") from exc
