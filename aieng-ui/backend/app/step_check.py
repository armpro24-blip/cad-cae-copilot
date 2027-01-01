"""Check a converted STEP file: ``python step_check.py in.step out.step [dump.json]`` prints one JSON object.

Runs as its own process, because a damaged solid can crash or stall OpenCASCADE.

--envelope SOURCE OUTPUT_STEP flattens embedded solid assemblies in world
coordinates. Closed inner shells and enclosed solids are disposable. Open
recesses, through holes and exposed faces remain; this is not redaction.
"""

from __future__ import annotations

import json
import sys
from itertools import combinations
from time import monotonic

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.ShapeFix import ShapeFix_Shape, ShapeFix_Solid
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.BRep import BRep_Builder

TOUCH_MM = 1e-3
PAIR_SECONDS = 20.0
# Shares of the part's diagonal. On 66 SolidWorks parts, correct conversions stay below 0.0014 and wrong ones start at 0.0079.
MISSING_SHARE = 0.0025
EXTRA_SHARE = 0.02  # the stored mesh cuts corners on curved faces, so this side needs more room


def _parts(shape, kind) -> list:
    explorer, found = TopExp_Explorer(shape, kind), []
    while explorer.More():
        found.append(explorer.Current())
        explorer.Next()
    return found


def _triangles(shape, deflection: float) -> tuple[np.ndarray, int]:
    """Triangles ``(n, 3, 3)`` that point outwards, and the number of faces that could not be drawn."""
    BRepMesh_IncrementalMesh(shape, deflection, False, 0.2)
    found, missing = [], 0
    for face in _parts(shape, TopAbs_FACE):
        place = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(TopoDS.Face_s(face), place)
        if mesh is None or not mesh.NbTriangles():
            missing += 1
            continue
        move = place.Transformation()
        points = np.array([[p.X(), p.Y(), p.Z()] for p in (mesh.Node(i + 1).Transformed(move) for i in range(mesh.NbNodes()))])
        corners = np.array([mesh.Triangle(i + 1).Get() for i in range(mesh.NbTriangles())]) - 1
        found.append(points[corners[:, ::-1] if face.Orientation() == TopAbs_REVERSED else corners])
    return (np.concatenate(found) if found else np.zeros((0, 3, 3))), missing


def _volume(triangles: np.ndarray) -> float:
    return float((triangles[:, 0] * np.cross(triangles[:, 1], triangles[:, 2])).sum() / 6)


def _state(solids: list) -> dict:
    """What decides whether other programs can use the solids. The volume comes from the drawn faces."""
    box = Bnd_Box()
    for solid in solids:
        BRepBndLib.Add_s(solid, box)
    diagonal = box.SquareExtent() ** 0.5 if solids else 0.0
    drawn = [_triangles(solid, max(diagonal * 2e-4, 1e-4)) for solid in solids]
    triangles = np.concatenate([t for t, _ in drawn]) if drawn else np.zeros((0, 3, 3))
    return {"solids": solids, "triangles": triangles, "volumes": [_volume(t) for t, _ in drawn],
            "missing": sum(m for _, m in drawn), "invalid": sum(not BRepCheck_Analyzer(s).IsValid() for s in solids)}


def _problems(state: dict) -> list[str]:
    if not state["solids"]:
        return ["The file holds no closed solid."]
    found = []
    if state["missing"]:
        found.append(f"{state['missing']} faces are damaged and cannot be drawn.")
    if state["invalid"]:
        found.append(f"{state['invalid']} of {len(state['solids'])} solids are invalid.")
    if min(state["volumes"]) <= 0:
        found.append("A solid has no volume.")
    return found


def _repaired(shape) -> list:
    """Solids after OpenCASCADE's own repair. Loose faces are sewn together first."""
    if not _parts(shape, TopAbs_SOLID):
        box = Bnd_Box()
        for face in _parts(shape, TopAbs_FACE):
            BRepBndLib.Add_s(face, box)
        sewing = BRepBuilderAPI_Sewing(max(1e-3, 1e-5 * box.SquareExtent() ** 0.5))
        for face in _parts(shape, TopAbs_FACE):
            sewing.Add(face)
        sewing.Perform()
        shells = [TopoDS.Shell_s(s) for s in _parts(sewing.SewedShape(), TopAbs_SHELL)]
        return [ShapeFix_Solid().SolidFromShell(s) for s in shells if BRep_Tool.IsClosed_s(s)]
    fix = ShapeFix_Shape(shape)
    fix.Perform()
    return _parts(fix.Shape(), TopAbs_SOLID)


def _stored_mesh(path: str) -> np.ndarray:
    """The triangles that the CAD program drew itself and stored in its file."""
    with open(path, encoding="utf-8") as stream:
        meshes = [t["mesh"] for t in json.load(stream)["model"].get("tessellations") or []]
    point = lambda v: (v["x"], v["y"], v["z"])  # noqa: E731
    found = []
    for mesh in meshes:
        if mesh["kind"] == "shaded_strips":
            for strip in mesh["strips"]:
                points = [point(v["position"]) for v in strip]
                found += [points[i:i + 3] for i in range(len(points) - 2)]
        elif mesh["kind"] == "list":
            points = [point(v) for v in mesh["vertices"]]
            found += [[points[i] for i in t] for t in mesh["triangles"]]
    return np.array(found).reshape(-1, 3, 3)


def _spread(triangles: np.ndarray) -> np.ndarray:
    """3000 points spread evenly over the triangles."""
    rng = np.random.default_rng(0)
    area = np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]), axis=1)
    return np.einsum("ij,ijk->ik", rng.dirichlet((1, 1, 1), 3000), triangles[rng.choice(len(area), 3000, p=area / area.sum())])


def _apart(spots: np.ndarray, b: np.ndarray, share: float) -> float:
    """The distance to the triangles ``b`` that this share of the spots stays below."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk

    surface, points, cells = vtk.vtkPolyData(), vtk.vtkPoints(), vtk.vtkCellArray()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(b.reshape(-1, 3)), deep=True))
    for i in range(0, 3 * len(b), 3):
        cells.InsertNextCell(3, (i, i + 1, i + 2))
    surface.SetPoints(points)
    surface.SetPolys(cells)
    locator = vtk.vtkStaticCellLocator()
    locator.SetDataSet(surface)
    locator.BuildLocator()
    spot, cell, sub, square, found = [0.0] * 3, vtk.reference(0), vtk.reference(0), vtk.reference(0.0), []
    for p in spots:
        locator.FindClosestPoint(p, spot, cell, sub, square)
        found.append(float(square) ** 0.5)
    return float(np.quantile(found, share))


def _neighbours(solids: list, volumes: list[float], near: float) -> dict:
    """Which solids touch, overlap or almost touch. Solids are numbered from 1 in the order of the file."""
    boxes = []
    for solid in solids:
        box = Bnd_Box()
        BRepBndLib.Add_s(solid, box)
        boxes.append(np.array(box.Get()))
    pairs = [(i, j) for i, j in combinations(range(len(solids)), 2)
             if (np.maximum(boxes[i][:3], boxes[j][:3]) - np.minimum(boxes[i][3:], boxes[j][3:])).max() <= near]
    found: dict = {"touching": 0, "gaps": [], "overlaps": [], "pairs_not_examined": 0}
    end = monotonic() + PAIR_SECONDS
    for number, (i, j) in enumerate(pairs):
        if monotonic() > end:
            found["pairs_not_examined"] = len(pairs) - number
            break
        distance = BRepExtrema_DistShapeShape(solids[i], solids[j])
        if not distance.IsDone():
            found["pairs_not_examined"] += 1
            continue
        gap = distance.Value()
        if gap > near:
            continue
        if gap > TOUCH_MM:
            spot = distance.PointOnShape1(1)
            found["gaps"].append({"solids": [i + 1, j + 1], "gap_mm": round(gap, 4),
                                  "at": [round(v, 3) for v in (spot.X(), spot.Y(), spot.Z())]})
            continue
        common = BRepAlgoAPI_Common(solids[i], solids[j])
        mass = GProp_GProps()
        if common.IsDone():
            BRepGProp.VolumeProperties_s(common.Shape(), mass)
        if mass.Mass() > 1e-6 * min(volumes[i], volumes[j]):
            found["overlaps"].append({"solids": [i + 1, j + 1], "volume_mm3": round(mass.Mass(), 4)})
        else:
            found["touching"] += 1
    return found


def check(source: str, target: str, dump: str | None = None, *, stock: bool = False) -> dict:
    reader = STEPControl_Reader()
    if reader.ReadFile(source) != IFSelect_RetDone:
        return {"problems": ["The written STEP file cannot be read back."]}
    transferred = reader.TransferRoots()
    if stock and transferred != reader.NbRootsForTransfer():
        return {"problems": ["Not all STEP roots could be read."]}
    shape = reader.OneShape()
    if shape.IsNull():
        return {"problems": ["The file holds no geometry."]}
    state, repaired = _state(_parts(shape, TopAbs_SOLID)), False
    problems = _problems(state)
    if problems and not stock:
        try:
            fixed = _state(_repaired(shape))
        except Exception:  # OpenCASCADE raises many kinds; the unrepaired result is then judged as it is
            fixed = {"solids": []}
        if not _problems(fixed):
            state, problems, repaired = fixed, [], True
    if not state["solids"]:
        return {"problems": problems}
    points = state["triangles"].reshape(-1, 3)
    low, high = points.min(axis=0), points.max(axis=0)
    diagonal = float(np.linalg.norm(high - low))
    record = {"solids": len(state["solids"]), "faces": sum(len(_parts(s, TopAbs_FACE)) for s in state["solids"]),
              "size_mm": [round(float(v), 4) for v in high - low], "volume_mm3": round(sum(state["volumes"]), 3),
              "loose_faces": len(_parts(shape, TopAbs_FACE)) - sum(len(_parts(s, TopAbs_FACE)) for s in _parts(shape, TopAbs_SOLID)),
              "repaired": repaired}
    drawn = _stored_mesh(dump) if dump else np.zeros((0, 3, 3))
    if len(drawn) and len(state["triangles"]):
        # The corners of the stored triangles lie on the true surface, so each of them must lie on the solid.
        off = _apart(np.unique(drawn.reshape(-1, 3).round(5), axis=0), state["triangles"], 1.0)
        extra = _apart(_spread(state["triangles"]), drawn, 0.99)
        record["off_stored_mesh_mm"] = round(off, 4)
        if off > MISSING_SHARE * diagonal or extra > EXTRA_SHARE * diagonal:
            problems.append(f"The solid differs by {max(off, extra):.3g} mm from the shape that the CAD program drew and stored in its file.")
    if repaired and not problems:
        compound, builder, writer = TopoDS_Compound(), BRep_Builder(), STEPControl_Writer()
        builder.MakeCompound(compound)
        for solid in state["solids"]:
            builder.Add(compound, solid)
        writer.Transfer(compound, STEPControl_AsIs)
        if writer.Write(target) != IFSelect_RetDone:
            problems.append("The repaired solid could not be written.")
    if not problems:
        record["neighbours"] = _neighbours(state["solids"], state["volumes"], 0.005 * diagonal)
    if stock and not problems and len(state["solids"]) == 1:
        from OCP.BRepTools import BRepTools
        from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX

        solid = state["solids"][0]
        if all(len(_parts(shape, k)) == len(_parts(solid, k)) for k in (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX)):
            BRepTools.Write_s(solid, target)
    return {**record, "problems": problems}


def _document():
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    return doc, XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())


def _name(label):
    from OCP.TDataStd import TDataStd_Name

    value = TDataStd_Name()
    return value.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), value) else ""


def _bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.Get()


def _blank_relationship_names(data: bytes) -> bytes:
    """Some exporters write $ for mandatory name strings on placement records."""
    import re

    # Skip quoted text and comments. Change only the omitted name, never a
    # reference or a product name; the reader still checks the entire record.
    return re.sub(
        rb"'[^']*'|/\*.*?\*/|"
        rb"(#\d+\s*=\s*(?:ITEM_DEFINED_TRANSFORMATION|PRODUCT_DEFINITION_SHAPE|"
        rb"\(\s*REPRESENTATION_RELATIONSHIP)\()\$(?=,\$,#[0-9])",
        lambda match: match[1] + b"''" if match[1] else match[0],
        data, flags=re.S,
    )


def _entity_error(model, index):
    import re

    from OCP.StepData import StepData_UndefinedEntity

    entity = model.Value(index)
    label = model.IdentLabel(entity)
    location = f"#{label}" if label > 0 else f"model index {index}"
    kind = type(entity).__name__.split("_", 1)[-1]
    reason = "unknown entity type"
    if isinstance(entity, StepData_UndefinedEntity):
        token = entity.StepType()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", token):
            kind = token
    elif model.IsReportEntity(index):
        check = model.ReportEntity(index).Check()
        reason = "STEP reader reported a problem"
        # Reader text may contain file data. Translate only known diagnostics.
        if check.NbFails():
            reason = {
                "Parameter n0.1 (dimensions) not an Entity": "dimensions must reference an entity",
                "Parameter n0.1 (style_context) : Entity has illegal type": "invalid style_context entity type",
            }.get(check.CFail(1), "STEP reader error")
        elif check.NbWarnings():
            reason = "STEP reader warning"
            if check.CWarning(1) == "Parameter n0.1 (dimensions) not Derived":
                reason = "dimensions are not derived"
    return ValueError(f"Unresolved or unsupported STEP entities. {kind} ({location}): {reason}.")


def _verify_explicit_si_units(data, model, first_report):
    """Verify the original references: OCP discards SI dimensions on read."""
    import re

    from OCP.StepBasic import (
        StepBasic_SiUnitAndLengthUnit, StepBasic_SiUnitAndPlaneAngleUnit,
        StepBasic_SiUnitAndSolidAngleUnit,
    )

    # OCP numbers entities in file order, not by their STEP labels. Require
    # a one-to-one index and match each reported record to its parsed type.
    masked = re.sub(rb"'[^']*'|/\*.*?\*/", b"''", data, flags=re.S)
    records = re.findall(rb"(#[1-9]\d*)\s*=\s*([^;]+);", masked)
    by_label = dict(records)
    if len(records) != model.NbEntities() or len(by_label) != len(records) or model.GlobalCheck().NbWarnings():
        raise _entity_error(model, first_report)
    units = {
        StepBasic_SiUnitAndLengthUnit: rb"\(LENGTH_UNIT\(\)NAMED_UNIT\((#\d+)\)SI_UNIT\((?:\.MILLI\.|\$),\.METRE\.\)\)",
        StepBasic_SiUnitAndPlaneAngleUnit: rb"\(NAMED_UNIT\((#\d+)\)PLANE_ANGLE_UNIT\(\)SI_UNIT\(\$,\.RADIAN\.\)\)",
        StepBasic_SiUnitAndSolidAngleUnit: rb"\(NAMED_UNIT\((#\d+)\)SI_UNIT\(\$,\.STERADIAN\.\)SOLID_ANGLE_UNIT\(\)\)",
    }
    for i, (_, record) in enumerate(records, 1):
        if not model.IsReportEntity(i):
            continue
        check = model.ReportEntity(i).Check()
        kind = type(model.Value(i))
        if (kind not in units or check.NbFails() or check.NbWarnings() != 1
                or check.CWarning(1) != "Parameter n0.1 (dimensions) not Derived"):
            raise _entity_error(model, i)
        # Remove spacing around delimiters, never inside a label or token.
        compact = re.sub(rb"(?<=[(),])\s+|\s+(?=[(),])", b"", record)
        match = re.fullmatch(units[kind], compact)
        if not match:
            raise _entity_error(model, i)
        first = b"1" if kind is StepBasic_SiUnitAndLengthUnit else b"0"
        dimensions = rb"DIMENSIONAL_EXPONENTS\s*\(\s*" + first + rb"\.0*(?:\s*,\s*0\.0*){6}\s*\)\s*"
        if not re.fullmatch(dimensions, by_label.get(match[1], b"")):
            raise _entity_error(model, i)


def _indirect_breps(assignments, definitions, leaves, relationships, placements, shape_reps):
    """Accept only a single plain frame-to-B-rep link per leaf, separate from placements."""
    from OCP.StepGeom import StepGeom_Axis2Placement3d
    from OCP.StepRepr import StepRepr_ShapeRepresentationRelationship
    from OCP.StepShape import StepShape_AdvancedBrepShapeRepresentation, StepShape_ShapeRepresentation

    error = "Ambiguous STEP solid ownership."
    sources = {}
    for assignment in assignments:
        owner = assignment.Definition().Value().Definition().Value()
        source = assignment.UsedRepresentation()
        if owner in sources or type(source) is not StepShape_ShapeRepresentation:
            raise ValueError(error)
        sources[owner] = source
    if sources.keys() != definitions or len(set(sources.values())) != len(definitions):
        raise ValueError(error)
    for link, relation in placements.items():
        parent = sources[link.RelatingProductDefinition()]
        child = sources[link.RelatedProductDefinition()]
        if {relation.Rep1(), relation.Rep2()} != {parent, child}:
            raise ValueError(error)

    targets = {}
    for relation in relationships:
        source, target = relation.Rep1(), relation.Rep2()
        if (type(relation) is not StepRepr_ShapeRepresentationRelationship or source in targets
                or type(target) is not StepShape_AdvancedBrepShapeRepresentation
                or source.NbItems() != 1 or source.ContextOfItems() != target.ContextOfItems()):
            raise ValueError(error)
        frames = [target.ItemsValue(i) for i in range(1, target.NbItems() + 1)
                  if isinstance(target.ItemsValue(i), StepGeom_Axis2Placement3d)]
        # A same-context B-rep may omit the source frame, but cannot introduce another.
        frame = source.ItemsValue(1)
        if (not isinstance(frame, StepGeom_Axis2Placement3d) or frames not in ([], [frame])
                or target.NbItems() <= len(frames)):
            raise ValueError(error)
        targets[source] = target
    if (targets.keys() != {sources[leaf] for leaf in leaves}
            or len(set(targets.values())) != len(leaves)
            or shape_reps != set(sources.values()) | set(targets.values())):
        raise ValueError(error)
    return targets


def _split_reader(source, *, allow_compound=False, allow_multibody=False):
    """Check links and bound the occurrence graph before XCAF can follow references."""
    import io
    import re
    from collections import defaultdict

    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.STEPConstruct import STEPConstruct_ExternRefs
    from OCP.StepBasic import StepBasic_ProductDefinition
    from OCP.StepGeom import StepGeom_Axis2Placement3d
    from OCP.StepRepr import (
        StepRepr_ItemDefinedTransformation, StepRepr_NextAssemblyUsageOccurrence,
        StepRepr_RepresentationRelationship,
    )
    from OCP.StepShape import (
        StepShape_ContextDependentShapeRepresentation, StepShape_ManifoldSolidBrep,
        StepShape_ShapeDefinitionRepresentation, StepShape_ShapeRepresentation,
    )

    data = source.read_bytes()
    warnings = []
    # CATIA also links the native authoring document for embedded B-reps.
    # Remove only this exact metadata association before any external file lookup.
    native = set(re.findall(rb"(?m)^(#\d+)=DOCUMENT\('\d+','[^'/:\\\r\n]+\.CATPart','CATPart document',#\d+\) ;", data))

    def detach(match):
        if match[2] not in native:
            raise ValueError("External STEP references are not supported.")
        return b"PRODUCT_DEFINITION(" + match[1] + b")"

    data, detached = re.subn(rb"PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS\(('',' ',#\d+,#\d+),\((#\d+)\)\)", detach, data)
    if detached:
        warnings.append("Native CATPart document links were ignored; only embedded solids were used.")
    if re.search(rb"\b(?:EXTERN\w*|DOCUMENT_FILE|PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS)\s*\(|\bREFERENCE\s*;", data, re.I):
        raise ValueError("External STEP references are not supported.")
    if allow_multibody and b"($,$,#" in data:
        normalized = _blank_relationship_names(data)
        if normalized != data:
            warnings.append("Omitted STEP relationship names were treated as empty strings.")
            data = normalized
    reader = STEPCAFControl_Reader()
    if reader.ReadStream("assembly.step", io.BytesIO(data)) != IFSelect_RetDone:
        raise ValueError("Cannot read the STEP assembly.")
    model = reader.Reader().StepModel()
    refs = STEPConstruct_ExternRefs(reader.Reader().WS())
    refs.LoadExternRefs()
    if refs.NbExternRefs():
        raise ValueError("External STEP references are not supported.")
    definitions, links, placements = set(), set(), {}
    relationships, shape_reps = set(), set()
    children = defaultdict(list)
    solids, representations = set(), []
    if model.GlobalCheck().NbFails():
        raise ValueError("Invalid STEP assembly file.")
    verified_units = False
    for i in range(1, model.NbEntities() + 1):
        if model.IsUnknownEntity(i):
            raise _entity_error(model, i)
        if not verified_units and model.IsReportEntity(i):
            if not allow_multibody:
                raise _entity_error(model, i)
            _verify_explicit_si_units(data, model, i)
            verified_units = True
            warnings.append("Explicit STEP SI dimensions were verified against the standard units.")
        entity = model.Value(i)
        if isinstance(entity, StepBasic_ProductDefinition):
            definitions.add(entity)
        elif isinstance(entity, StepRepr_NextAssemblyUsageOccurrence):
            links.add(entity)
            children[entity.RelatingProductDefinition()].append(entity.RelatedProductDefinition())
        elif isinstance(entity, StepShape_ContextDependentShapeRepresentation):
            link = entity.RepresentedProductRelation().Definition().Value()
            relation = entity.RepresentationRelation()
            if link in placements or not hasattr(relation, "TransformationOperator"):
                raise ValueError("Ambiguous assembly placement.")
            transform = relation.TransformationOperator().Value()
            if not isinstance(transform, StepRepr_ItemDefinedTransformation):
                raise ValueError("Only rigid STEP placements are supported.")
            for frame in (transform.TransformItem1(), transform.TransformItem2()):
                if (not isinstance(frame, StepGeom_Axis2Placement3d) or not frame.HasAxis()
                        or not frame.HasRefDirection() or frame.Location().NbCoordinates() != 3):
                    raise ValueError("Incomplete 3D assembly placement.")
                directions = [frame.Axis(), frame.RefDirection()]
                axes = np.array([[d.DirectionRatiosValue(i) for i in range(1, d.NbDirectionRatios() + 1)]
                                 for d in directions])
                if axes.shape != (2, 3) or not np.isfinite(axes).all() or np.linalg.matrix_rank(axes) != 2:
                    raise ValueError("Degenerate assembly placement axes.")
            placements[link] = relation
        elif isinstance(entity, StepRepr_RepresentationRelationship):
            relationships.add(entity)
        elif isinstance(entity, StepShape_ManifoldSolidBrep):
            solids.add(entity)
        elif isinstance(entity, StepShape_ShapeDefinitionRepresentation):
            representations.append(entity)
        elif isinstance(entity, StepShape_ShapeRepresentation):
            shape_reps.add(entity)
            for j in range(1, entity.NbItems() + 1):
                if not isinstance(entity.ItemsValue(j), (StepGeom_Axis2Placement3d, StepShape_ManifoldSolidBrep)):
                    raise ValueError("Loose or mixed STEP geometry is not supported.")
    roots = definitions.difference(*children.values())
    if allow_compound and not links and not placements and len(roots) == 1 and 1 <= len(solids) <= 64:
        return reader, None, len(solids), warnings
    if len(roots) != 1 or not links or placements.keys() != links:
        raise ValueError("Expected one STEP assembly with one placement per occurrence.")
    seen = set()
    quantities = defaultdict(int)
    count = 0

    def visit(node, ancestors):
        nonlocal count
        if node not in definitions or node in ancestors or len(ancestors) > 64:
            raise ValueError("Missing, cyclic or too deeply nested assembly.")
        seen.add(node)
        if node not in children:
            quantities[node] += 1
            count += 1
            if count > 512:
                raise ValueError("Assembly exceeds 512 instances.")
        else:
            for child in children[node]:
                visit(child, ancestors | {node})

    visit(roots.pop(), set())
    leaves = definitions - children.keys()
    if seen != definitions:
        raise ValueError("Disconnected STEP products are not supported.")
    if len(leaves) > 64:
        raise ValueError(f"Expected at most 64 leaf part definitions, found {len(leaves)}.")
    if len(solids) < len(leaves):
        raise ValueError(
            f"Insufficient embedded STEP solids: found {len(solids)} for {len(leaves)} leaf part definitions. "
            "Re-export the assembly with complete solid geometry for every part."
        )
    expected = dict.fromkeys(leaves)
    if len(solids) > len(leaves):
        if not allow_multibody:
            raise ValueError("Multi-solid assembly parts are supported only by STEP split.")
        relationships.difference_update(placements.values())
        targets = {}
        if relationships:
            targets = _indirect_breps(representations, definitions, leaves, relationships, placements, shape_reps)
        remaining = solids.copy()
        placed = 0
        for assignment in representations:
            rep = assignment.UsedRepresentation()
            rep = targets.get(rep, rep)
            members = [rep.ItemsValue(i) for i in range(1, rep.NbItems() + 1)
                       if isinstance(rep.ItemsValue(i), StepShape_ManifoldSolidBrep)]
            if not members:
                continue
            owner = assignment.Definition().Value().Definition().Value()
            if (owner not in leaves or expected[owner] is not None or len(set(members)) != len(members)
                    or not remaining.issuperset(members)):
                raise ValueError("Ambiguous STEP solid ownership.")
            remaining.difference_update(members)
            placed += quantities[owner] * len(members)
            expected[owner] = quantities[owner], sorted(_step_shell_sizes(m) for m in members)
        if remaining or None in expected.values():
            raise ValueError("Expected every STEP solid directly assigned to a leaf definition.")
        if placed > 512:
            raise ValueError("STEP split supports at most 512 placed solids.")
    return reader, expected, count, warnings


def _step_shell_sizes(entity):
    from OCP.StepShape import StepShape_BrepWithVoids

    sizes = [entity.Outer().NbCfsFaces()]
    if isinstance(entity, StepShape_BrepWithVoids):
        sizes.extend(entity.VoidsValue(j).NbCfsFaces() for j in range(1, entity.NbVoids() + 1))
    return sorted(sizes)


def _shell_sizes(solid):
    return sorted(len(_parts(shell, TopAbs_FACE)) for shell in _parts(solid, TopAbs_SHELL))


def _properties(solid):
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX

    if solid.ShapeType() != TopAbs_SOLID or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError("Expected a valid STEP solid.")
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props)
    if not props.Mass() > 0 or not np.isfinite(props.Mass()):
        raise ValueError("An assembly part has no volume.")
    topology = [len(_parts(solid, kind)) for kind in (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX)]
    return topology, props.Mass(), props.CentreOfMass().Coord()


def _matches_solid(shape, properties, actual):
    topology, mass, center = properties
    counts, volume, point = _properties(actual)
    return (counts == topology and _shell_sizes(shape) == _shell_sizes(actual)
            and np.isclose(volume, mass, rtol=1e-5, atol=0)
            and np.allclose(point, center, rtol=0, atol=1e-5)
            and np.allclose(_bounds(shape), _bounds(actual), rtol=0, atol=1e-5))


def _roundtrip_part(shape, path, name, count, tolerance):
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name

    if count > 1:
        # A plain STEPControl writer turns a compound into an assembly.
        doc, tool = _document()
        label = tool.AddShape(shape, False)
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))
        writer = STEPCAFControl_Writer()
        if tolerance is not None:
            writer.ChangeWriter().SetTolerance(tolerance)
        transferred = writer.Transfer(doc, STEPControl_AsIs)
    else:
        writer = STEPControl_Writer()
        if tolerance is not None:
            writer.SetTolerance(tolerance)
        transferred = writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
    if not transferred or writer.Write(str(path)) != IFSelect_RetDone:
        raise ValueError("Cannot write the extracted part.")
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() != 1:
        raise ValueError("Cannot reopen the extracted part.")
    actual = _embedded_solids(reader.OneShape())
    if len(actual) != count:
        raise ValueError("Extracted part solid count changed on readback.")
    return actual


def _write_part(shape, path, name, *, split):
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX

    members = _embedded_solids(shape)
    properties = [_properties(solid) for solid in members]
    tolerances = [None]
    if split:
        # The default average can understate edge uncertainty, changing trims
        # on import. Retry with the B-rep's actual maximum, not looser checks.
        maximum = max(BRep_Tool.MaxTolerance_s(shape, kind) for kind in (TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX))
        if np.isfinite(maximum) and maximum > 0:
            tolerances.append(maximum)
    for tolerance in tolerances:
        actual = _roundtrip_part(shape, path, name, len(members), tolerance)
        pairs = list(zip(members, actual, strict=True))
        if all(_matches_solid(before, props, after) for (before, after), props in zip(pairs, properties, strict=True)):
            return pairs
    raise ValueError("Extracted part geometry changed on readback.")


def _read_assembly(source, *, require_names=False):
    reader, leaves, count, warnings = _split_reader(source, allow_multibody=not require_names)
    if require_names:
        # XCAF silently substitutes the product ID when the STEP name is blank.
        products = [leaf.Formation().OfProduct() for leaf in leaves]
        unnamed = [p for p in products if not p.Name().ToCString().strip()]
        if any(not p.Id().ToCString().strip() for p in unnamed):
            raise ValueError("STEP comparison requires a nonempty product name or ID.")
        if unnamed:
            warnings.append("Blank STEP product names: using product IDs as definition names. Verify these IDs.")
    return _placed_parts(reader, leaves, count, warnings, require_names=require_names)


def _placed_parts(reader, leaves, count, warnings, *, require_names=False):
    from OCP.TDF import TDF_Label, TDF_LabelSequence

    doc, tool = _document()
    if reader.NbRootsForTransfer() != 1 or not reader.Transfer(doc):
        raise ValueError("Cannot transfer the complete STEP assembly.")
    roots = TDF_LabelSequence()
    tool.GetFreeShapes(roots)
    if roots.Length() != 1 or not tool.IsAssembly_s(roots.Value(1)):
        raise ValueError("Expected one assembly root.")
    root = roots.Value(1)
    original = _parts(tool.GetShape_s(root), TopAbs_SOLID)
    multibody = any(leaves.values())
    if not multibody and len(original) != count:
        raise ValueError("STEP transfer changed the instance count.")
    parts, shapes, placements, locations = {}, {}, [], []
    offset = 0

    def visit(label, path, location):
        nonlocal offset
        if tool.IsAssembly_s(label):
            children = TDF_LabelSequence()
            tool.GetComponents_s(label, children)
            for i, child in enumerate(children, 1):
                ref = TDF_Label()
                if not tool.GetReferredShape_s(child, ref):
                    raise ValueError("Missing assembly component.")
                segment = f"{i}: {_name(child)}"
                if multibody and tool.IsAssembly_s(ref):
                    segment += f" ({_name(ref)})"
                visit(ref, path + [segment], location.Multiplied(tool.GetLocation_s(child)))
            return
        shape = tool.GetShape_s(label)
        key = label.Tag()  # XCAF definition labels are direct children of the shape tool.
        if key not in parts:
            pid = f"P{len(parts) + 1:03}"
            name = _name(label)
            # Some exporters name the component's one-solid wrapper, leaving
            # XCAF's default SOLID on the leaf. Never borrow a shared context.
            if require_names and name == "SOLID":
                users = TDF_LabelSequence()
                if tool.GetUsers_s(label, users) == 1:
                    parent = users.Value(1).Father()
                    if not parent.IsEqual(root) and tool.NbComponents_s(parent) == 1:
                        name = _name(parent) or name
            parts[key] = {"id": pid, "name": name, "file": pid + ".step", "quantity": 0}
            shapes[pid] = shape
        tr = location.Transformation()
        matrix = [[tr.Value(i, j) for j in range(1, 5)] for i in range(1, 4)]
        rotation = np.array(matrix)[:, :3]
        if (not np.isfinite(matrix).all() or not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0, atol=1e-9)
                or np.linalg.det(rotation) < 0):
            raise ValueError("Only rigid, non-mirrored placements are supported.")
        for member in _parts(shape.Moved(location), TopAbs_SOLID):
            if offset >= len(original) or not original[offset].IsEqual(member):
                raise ValueError("Assembly placement changed on transfer.")
            offset += 1
        locations.append(location)
        parts[key]["quantity"] += 1
        placements.append({"part": parts[key]["id"], "path": path, "matrix": matrix})

    visit(root, [f"1: {_name(root)}"], TopLoc_Location())
    if len(parts) != len(leaves) or len(placements) != count or offset != len(original):
        raise ValueError("Missing assembly definitions or instances.")
    if multibody:
        actual = []
        for part in parts.values():
            members = _embedded_solids(shapes[part["id"]])
            actual.append((part["quantity"], sorted(_shell_sizes(s) for s in members)))
            if len(members) > 1:
                warnings.append(f'{part["id"]}: {len(members)} solids per part. Quantity counts installed parts, not solids.')
        if sorted(actual) != sorted(leaves.values()):
            raise ValueError("STEP definition quantities, solids or shell topology changed during transfer.")
    elif any(shape.ShapeType() != TopAbs_SOLID for shape in shapes.values()):
        raise ValueError("Each assembly part must be a single valid solid.")
    return list(parts.values()), shapes, placements, locations, warnings


def _export(folder, parts, shapes, placements, locations, warnings, *, split=False):
    reopened = {p["id"]: _write_part(shapes[p["id"]], folder / p["file"], p["name"], split=split) for p in parts}
    rows = []
    for row, location in zip(placements, locations, strict=True):
        pid = row["part"]
        if pid in reopened:
            for before, after in reopened[pid]:
                if not np.allclose(_bounds(before.Moved(location)), _bounds(after.Moved(location)),
                                   rtol=0, atol=1e-5):
                    raise ValueError("Assembly placement changed on readback.")
            rows.append(row)
    return {"parts": parts, "placements": rows, "warnings": warnings}


def _split(source, folder):
    if not folder.is_dir() or any(folder.iterdir()):
        raise ValueError("STEP split requires an empty output folder.")
    return _export(folder, *_read_assembly(source), split=True)


def _has_difference(left, right):
    from OCP.BOPAlgo import BOPAlgo_BOP, BOPAlgo_CUT

    cut = BOPAlgo_BOP()
    cut.SetNonDestructive(True)
    cut.AddArgument(left)
    cut.AddTool(right)
    cut.SetOperation(BOPAlgo_CUT)
    cut.Perform()
    if cut.HasErrors() or cut.HasWarnings() or cut.Shape().IsNull():
        raise ValueError("Cannot reliably compare STEP solids.")
    result = cut.Shape()
    solids = _parts(result, TopAbs_SOLID)
    if (not BRepCheck_Analyzer(result).IsValid()
            or len(_parts(result, TopAbs_FACE)) != sum(len(_parts(s, TopAbs_FACE)) for s in solids)):
        raise ValueError("Invalid STEP solid difference.")
    for solid in solids:
        _properties(solid)
    return bool(solids)


def _same_geometry(a, b):
    import io
    from OCP.BRepTools import BRepTools

    # Cutting coincident curved faces can produce Boolean warnings even for identical B-reps.
    left, right = io.BytesIO(), io.BytesIO()
    BRepTools.Write_s(a, left)
    BRepTools.Write_s(b, right)
    if left.getbuffer().nbytes and left.getvalue() == right.getvalue():
        return True
    return not (_has_difference(a, b) or _has_difference(b, a))


def _same_placements(before, after, frame):
    if len(before) != len(after):
        return False

    # Match unordered occurrences one-to-one, including overlapping tolerances.
    matrices = np.array([row["matrix"] for row in after])
    choices = []
    for row in before:
        expected = frame @ np.vstack((row["matrix"], [0, 0, 0, 1]))
        close = np.isclose(matrices, expected, rtol=0, atol=1e-9).all(axis=(1, 2))
        choices.append(np.flatnonzero(close))
    matched = {}

    def assign(i, seen):
        for j in choices[i]:
            if j not in seen:
                seen.add(j)
                if j not in matched or assign(matched[j], seen):
                    matched[j] = i
                    return True
        return False

    return all(assign(i, set()) for i in range(len(before)))


def _common_frame(pairs, warnings):
    """Only discount motion shared by every equal-count pair, never a lone anchor."""
    identity = np.eye(3, 4)
    if len(pairs) < 2 or all(_same_placements(a, b, identity) for a, b in pairs):
        return identity
    before, after = min(pairs, key=lambda pair: len(pair[0]))
    inverse = np.linalg.inv(np.vstack((before[0]["matrix"], [0, 0, 0, 1])))
    for row in after:
        frame = np.array(row["matrix"]) @ inverse
        if all(_same_placements(a, b, frame) for a, b in pairs):
            warnings.append("Ignored a common rigid frame change across all equal-count matches. "
                            "Verify collective motion; reported matrices remain in the original world frames.")
            return frame
    return identity


def _definitions(parts, shapes, placements):
    definitions = {}
    for part in parts:
        name, pid = part["name"], part["id"]
        if not name.strip():
            raise ValueError("Missing STEP definition name.")
        _properties(shapes[pid])
        rows = [row for row in placements if row["part"] == pid]
        definitions.setdefault(name, []).append((shapes[pid], rows))
    return definitions


def _unmatched(left, right, warnings):
    # A geometry match suggests a rename but cannot establish supplier identity.
    removed = sorted(left.keys() - right.keys())
    added = sorted(right.keys() - left.keys())
    candidates = {name: [] for name in removed + added}
    for old in removed:
        for new in added:
            if any(_same_geometry(a, b) for a, _ in left[old] for b, _ in right[new]):
                candidates[old].append(new)
                candidates[new].append(old)
    for name in removed + added:
        matches = candidates[name]
        if len(matches) == 1 and len(candidates[matches[0]]) == 1:
            other = matches[0]
            old, new = (name, other) if name in left else (other, name)
            if len(left[old]) == len(right[new]) == 1:
                if name == new:
                    warnings.append(f"Same geometry: was {old!r} renamed to {new!r}? Confirm before pairing.")
                    yield dict(name=new, kind="unpaired", before=left[old][0][1], after=right[new][0][1])
                continue
        group = left.get(name) or right[name]
        kind = "removed" if name in left else "added"
        if matches or len(group) > 1:
            kind = "unpaired"
        for _, rows in group:
            yield dict(name=name, kind=kind, before=rows if name in left else [], after=rows if name in right else [])


def _changes(old, new, folder):
    if not folder.is_dir() or any(folder.iterdir()):
        raise ValueError("STEP split requires an empty output folder.")
    previous, old_shapes, old_rows, _, old_warnings = _read_assembly(old, require_names=True)
    left = _definitions(previous, old_shapes, old_rows)
    parts, shapes, placements, locations, warnings = _read_assembly(new, require_names=True)
    right = _definitions(parts, shapes, placements)
    warnings = list(dict.fromkeys(old_warnings + warnings))
    changes = list(_unmatched(left, right, warnings))
    common = sorted(left.keys() & right.keys())
    unique = [n for n in common if len(left[n]) == len(right[n]) == 1]
    pairs = [(left[n][0][1], right[n][0][1]) for n in unique]
    frame = _common_frame([(a, b) for a, b in pairs if len(a) == len(b)], warnings)
    exports = set()
    for name in common:
        if name not in unique:
            for _, rows in left[name]:
                changes.append(dict(name=name, kind="unpaired", before=rows, after=[]))
            for _, rows in right[name]:
                changes.append(dict(name=name, kind="unpaired", before=[], after=rows))
            continue
        a, before = left[name][0]
        b, after = right[name][0]
        if not _same_geometry(a, b):
            kind = "modified"
            exports.add(name)
        elif len(before) != len(after):
            kind = "quantity"
        elif not _same_placements(before, after, frame):
            kind = "placement"
        else:
            continue
        changes.append({"name": name, "kind": kind, "before": before, "after": after})
    if any(c["kind"] == "unpaired" and not (c["before"] and c["after"]) for c in changes):
        warnings.append("Which ambiguous definitions correspond? Unpaired definitions were not exported.")
    changes.sort(key=lambda c: c["name"])
    selected = [part for part in parts if part["name"] in exports]
    result = _export(folder, selected, shapes, placements, locations, warnings)
    return {**result, "changes": changes}


def _occurrence_names(reader, shapes, root):
    from OCP.STEPConstruct import STEPConstruct_Tool
    from OCP.StepRepr import StepRepr_NextAssemblyUsageOccurrence

    model = reader.Reader().StepModel()
    tool = STEPConstruct_Tool(reader.Reader().WS())
    labels = reader.GetShapeLabelMap()
    names = {}
    for i in range(1, model.NbEntities() + 1):
        link = model.Value(i)
        if not isinstance(link, StepRepr_NextAssemblyUsageOccurrence):
            continue
        child = reader.FindInstance_s(link, shapes, tool, labels)
        if child.IsNull() or not child.Father().IsEqual(root) or child.Tag() in names:
            raise ValueError("An assembly instance or link changed.")
        name = link.Name().ToCString()
        # Some XCAF builds substitute the NAUO ID for a non-ASCII name.
        actual = _name(child)
        if actual != name and (name.isascii() or actual != link.Id().ToCString()):
            raise ValueError("An assembly instance or link changed.")
        names[child.Tag()] = name
    return names


def _assembly(folder):
    """Write a flat assembly, then verify every occurrence in the reopened STEP."""
    from OCP.gp import gp_Trsf
    from OCP.STEPCAFControl import STEPCAFControl_Reader, STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence

    plan = json.loads((folder / "assembly.json").read_bytes())
    doc, tool = _document()
    root = tool.NewShape()
    labels = {}
    for part in plan["parts"]:
        reader = STEPControl_Reader()
        if reader.ReadFile(str(folder / part["step"])) != IFSelect_RetDone or reader.TransferRoots() != 1:
            raise ValueError(f"Cannot read {part['name']} as one part.")
        shape = reader.OneShape()
        solids = _parts(shape, TopAbs_SOLID)
        if len(solids) != 1 or len(_parts(shape, TopAbs_FACE)) != len(_parts(solids[0], TopAbs_FACE)):
            raise ValueError(f"{part['name']} must contain one solid and no loose faces.")
        label = tool.AddShape(shape, False)
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(part["name"], True))
        labels[part["name"]] = label
    expected = {}
    for item in plan["instances"]:
        matrix = np.asarray(item["transform"], dtype=float)
        if matrix.shape != (3, 4) or not np.isfinite(matrix).all():
            raise ValueError("Missing or invalid assembly transform.")
        rotation = matrix[:, :3]
        if (not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0, atol=1e-9)
                or np.linalg.det(rotation) < 0):
            raise ValueError("Only rigid, non-mirrored placements are supported.")
        transform = gp_Trsf()
        transform.SetValues(*matrix.ravel())
        instance = tool.AddComponent(root, labels[item["part"]], TopLoc_Location(transform))
        TDataStd_Name.Set_s(instance, TCollection_ExtendedString(item["name"], True))
        expected[item["name"]] = item["part"], matrix, _bounds(tool.GetShape_s(instance))
    tool.UpdateAssemblies()
    TDataStd_Name.Set_s(root, TCollection_ExtendedString(plan["name"], True))
    path = str(folder / "assembly.step")
    writer = STEPCAFControl_Writer()
    if not writer.Transfer(doc, STEPControl_AsIs) or writer.Write(path) != IFSelect_RetDone:
        raise ValueError("The STEP assembly could not be written.")

    reopened, shapes = _document()
    reader = STEPCAFControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone or not reader.Transfer(reopened):
        raise ValueError("The STEP assembly could not be reopened.")
    roots, children = TDF_LabelSequence(), TDF_LabelSequence()
    shapes.GetFreeShapes(roots)
    if roots.Length() != 1 or _name(roots.Value(1)) != plan["name"]:
        raise ValueError("The assembly root changed.")
    shapes.GetComponents_s(roots.Value(1), children)
    names = _occurrence_names(reader, shapes, roots.Value(1)) if any(not n.isascii() for n in expected) else None
    if names is not None and len(names) != children.Length():
        raise ValueError("An assembly instance or link changed.")
    for child in children:
        instance_name = _name(child) if names is None else names.get(child.Tag())
        ref = TDF_Label()
        if instance_name not in expected or not shapes.GetReferredShape_s(child, ref):
            raise ValueError("An assembly instance or link changed.")
        part, matrix, box = expected.pop(instance_name)
        tr = shapes.GetLocation_s(child).Transformation()
        actual = [[tr.Value(i, j) for j in range(1, 5)] for i in range(1, 4)]
        shape = shapes.GetShape_s(child)
        if (_name(ref) != part or len(_parts(shape, TopAbs_SOLID)) != 1
                or not np.allclose(matrix, actual, rtol=0, atol=1e-8)
                or not np.allclose(box, _bounds(shape), rtol=0, atol=1e-5)):
            raise ValueError(f"Part, placement or geometry changed for {instance_name}.")
    if expected:
        raise ValueError("Not all assembly instances survived export.")
    return check(path, str(folder / "unused.step"), stock=False)


def _embedded_solids(shape):
    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_COMPSOLID
    from OCP.TopoDS import TopoDS_Iterator

    if shape.ShapeType() == TopAbs_SOLID:
        return [shape]
    if shape.ShapeType() not in (TopAbs_COMPOUND, TopAbs_COMPSOLID):
        raise ValueError("Expected only embedded STEP solids.")
    members = []
    children = TopoDS_Iterator(shape)
    while children.More():
        members.extend(_embedded_solids(children.Value()))
        children.Next()
    if not members:
        raise ValueError("Missing embedded STEP geometry.")
    return members


def _solid_members(shape):
    members = _embedded_solids(shape)
    for solid in members:
        _properties(solid)
        if not all(shell.Closed() for shell in _parts(solid, TopAbs_SHELL)):
            raise ValueError("Open STEP shells cannot be simplified.")
    return members


def _envelope_input(source):
    from OCP.StepShape import StepShape_ManifoldSolidBrep

    reader, leaves, count, warnings = _split_reader(source, allow_compound=True)
    if count > 64:
        raise ValueError("Envelope supports at most 64 placed solids.")
    if leaves is not None:
        _, shapes, rows, locations, _ = _placed_parts(reader, leaves, count, warnings)
        solids = [shapes[row["part"]].Moved(loc) for row, loc in zip(rows, locations, strict=True)]
        definitions = list(shapes.values())
        for solid in definitions:
            _solid_members(solid)
    else:
        transfer = reader.Reader()
        if transfer.NbRootsForTransfer() != 1 or transfer.TransferRoots() != 1:
            raise ValueError("Cannot transfer STEP solids.")
        solids = _solid_members(transfer.OneShape())
        definitions = solids
        if len(solids) != count:
            raise ValueError("Missing STEP solids on transfer.")
    # STEP transfer can silently discard a bad face or an entire void shell.
    model = reader.Reader().StepModel()
    expected = []
    for i in range(1, model.NbEntities() + 1):
        entity = model.Value(i)
        if isinstance(entity, StepShape_ManifoldSolidBrep):
            expected.append(_step_shell_sizes(entity))
    actual = [_shell_sizes(s) for s in definitions]
    if sorted(actual) != sorted(expected):
        raise ValueError("STEP faces or shells changed during transfer.")
    return solids, warnings


def _without_enclosed(solids):
    # Bounds are only a rejection filter. A part in a through hole also fits
    # the box, but has nonempty material outside the exact solid.
    bounds = np.array([_bounds(s) for s in solids])
    keep = []
    for i, solid in enumerate(solids):
        for j, container in enumerate(solids):
            if (np.all(bounds[i, :3] > bounds[j, :3]) and np.all(bounds[i, 3:] < bounds[j, 3:])
                    and not _has_difference(solid, container)):
                break
        else:
            keep.append(solid)
    return keep


def _envelope_boolean(operation, left, right):
    from OCP.BOPAlgo import BOPAlgo_BOP

    op = BOPAlgo_BOP()
    op.SetNonDestructive(True)
    op.SetRunParallel(False)
    for solid in left:
        op.AddArgument(solid)
    for solid in right:
        op.AddTool(solid)
    op.SetOperation(operation)
    op.Perform()
    if op.HasErrors() or op.HasWarnings() or op.Shape().IsNull():
        raise ValueError("Cannot reliably combine STEP solids.")
    return op.Shape()


def _integrated_volume(shape):
    props = GProp_GProps()
    error = BRepGProp.VolumePropertiesGK_s(shape, props, 1e-12)
    if not 0 <= error <= 1e-10 or not np.isfinite(props.Mass()) or props.Mass() <= 0:
        raise ValueError("Cannot verify STEP volume.")
    return props.Mass()


def _joined_solids(solids):
    """Verify the union before filling any closed cavities."""
    from OCP.BOPAlgo import BOPAlgo_COMMON, BOPAlgo_CUT, BOPAlgo_FUSE

    if len(solids) == 1:
        return solids, False
    joined = _solid_members(_envelope_boolean(BOPAlgo_FUSE, solids[:1], solids[1:]))
    total = sum(map(_integrated_volume, solids))
    volume = sum(map(_integrated_volume, joined))
    # Intersect against all preceding material to count triple overlaps correctly.
    overlap = 0.0
    for i, solid in enumerate(solids[1:], 1):
        common = _envelope_boolean(BOPAlgo_COMMON, [solid], solids[:i])
        if common.NbChildren():
            overlap += sum(map(_integrated_volume, _solid_members(common)))
    if not overlap:
        if not np.isclose(total, volume, rtol=1e-12, atol=0):
            raise ValueError("Ambiguous STEP union.")
        return joined, False
    # Compare against the measured overlap, not the much larger device volume.
    if (not np.isclose(total - volume, overlap, rtol=1e-9, atol=0)
            or _envelope_boolean(BOPAlgo_CUT, solids, joined).NbChildren()
            or _envelope_boolean(BOPAlgo_CUT, joined, solids).NbChildren()):
        raise ValueError("Ambiguous STEP union.")
    return joined, True


def _exterior_faces(shape):
    from collections import Counter

    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane

    planar = 0
    diameters = Counter()
    for face in _parts(shape, TopAbs_FACE):
        surface = BRepAdaptor_Surface(TopoDS.Face_s(face))
        if surface.GetType() == GeomAbs_Plane:
            planar += 1
        elif surface.GetType() == GeomAbs_Cylinder:
            diameters[format(2 * surface.Cylinder().Radius(), ".9g")] += 1
    rows = [f"{d} x {diameters[d]}" for d in sorted(diameters, key=float)]
    result = [f"Exterior faces: {planar} planar, {sum(diameters.values())} cylindrical."]
    if rows:
        suffix = " (truncated)" if len(rows) > 24 else ""
        result.append("Cylinder diameter (mm) x faces: " + ", ".join(rows[:24]) + suffix)
    return result


def _write_envelope(shape, retained, path):
    writer = STEPControl_Writer()
    if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone or writer.Write(str(path)) != IFSelect_RetDone:
        raise ValueError("Cannot write STEP envelope.")
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() != 1:
        raise ValueError("Cannot reopen STEP envelope.")
    actual = _solid_members(reader.OneShape())
    if len(actual) != len(retained) or not all(_same_geometry(a, b) for a, b in zip(retained, actual)):
        raise ValueError("STEP envelope geometry changed on readback.")
    return _bounds(reader.OneShape()), _exterior_faces(reader.OneShape())


def _envelope(source, output):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.BRepClass3d import BRepClass3d

    if output.exists():
        raise ValueError("Envelope output already exists.")
    original, warnings = _envelope_input(source)
    visible = _without_enclosed(original)
    filled = 0
    shells = []
    joined, overlap = _joined_solids(visible)
    if overlap or len(visible) != len(original):
        warnings.append("Input solids overlap. Exterior geometry only; not for interference or mass checks.")
    for solid in joined:
        outer = BRepClass3d.OuterShell_s(TopoDS.Solid_s(solid))
        if outer.IsNull():
            raise ValueError("Missing STEP exterior shell.")
        exterior = BRepBuilderAPI_MakeSolid(outer).Solid()
        volume = _properties(exterior)[1]
        voids = len(_parts(solid, TopAbs_SHELL)) - 1
        if voids and not volume > _properties(solid)[1]:
            raise ValueError("Cannot verify sealed STEP voids.")
        filled += voids
        shells.append(exterior)
    if not filled and len(visible) == len(original):
        raise ValueError("No sealed voids or fully enclosed solids to simplify.")
    retained = _without_enclosed(shells)
    shape = retained[0]
    if len(retained) > 1:
        builder, shape = BRep_Builder(), TopoDS_Compound()
        builder.MakeCompound(shape)
        for solid in retained:
            builder.Add(shape, solid)
    before = np.array([_bounds(s) for s in original])
    with TemporaryDirectory(dir=output.parent) as folder:
        path = Path(folder) / "envelope.step"
        bounds, faces = _write_envelope(shape, retained, path)
        if not np.allclose(bounds, [*before[:, :3].min(axis=0), *before[:, 3:].max(axis=0)], rtol=0, atol=1e-5):
            raise ValueError("STEP envelope bounds changed.")
        path.rename(output)
    return {"input_solids": len(original), "output_solids": len(retained), "filled_shells": filled,
            "bounds_mm": bounds, "warnings": warnings,
            "retained": ["Exterior faces and open passages remain. This is not a confidentiality guarantee.", *faces]}


if __name__ == "__main__":
    if sys.argv[1] == "--envelope":
        from pathlib import Path

        try:
            result = _envelope(Path(sys.argv[2]), Path(sys.argv[3]))
        except Exception as exc:
            result = {"problems": [str(exc) or "Cannot simplify STEP assembly."]}
    elif sys.argv[1] == "--split":
        from pathlib import Path

        try:
            result = _split(Path(sys.argv[2]), Path(sys.argv[3]))
        except Exception as exc:
            result = {"problems": [str(exc) or "Cannot split STEP assembly."]}
    elif sys.argv[1] == "--changes":
        from pathlib import Path

        try:
            result = _changes(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
        except Exception as exc:  # OCP failures must not look like an unchanged revision.
            result = {"problems": [str(exc) or "Cannot compare STEP assemblies."]}
    elif sys.argv[1] == "--assembly":
        from pathlib import Path

        try:
            result = _assembly(Path(sys.argv[2]))
        except ValueError as exc:
            result = {"problems": [str(exc)]}
    else:
        result = check(*sys.argv[2:], stock=True) if sys.argv[1] == "--stock" else check(*sys.argv[1:])
    print("\n" + json.dumps(result))
