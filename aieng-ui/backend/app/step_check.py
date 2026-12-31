"""Check a converted STEP file: ``python step_check.py in.step out.step [dump.json]`` prints one JSON object.

Runs as its own process, because a damaged solid can crash or stall OpenCASCADE.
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


def _assembly(folder):
    """Write a flat assembly, then verify every occurrence in the reopened STEP."""
    from OCP.gp import gp_Trsf
    from OCP.STEPCAFControl import STEPCAFControl_Reader, STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    def document():
        doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
        return doc, XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    def name(label):
        value = TDataStd_Name()
        return value.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), value) else ""

    def bounds(shape):
        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape, box, False, False)
        return box.Get()

    plan = json.loads((folder / "assembly.json").read_bytes())
    doc, tool = document()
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
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(part["name"]))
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
        TDataStd_Name.Set_s(instance, TCollection_ExtendedString(item["name"]))
        expected[item["name"]] = item["part"], matrix, bounds(tool.GetShape_s(instance))
    tool.UpdateAssemblies()
    TDataStd_Name.Set_s(root, TCollection_ExtendedString(plan["name"]))
    path = str(folder / "assembly.step")
    writer = STEPCAFControl_Writer()
    if not writer.Transfer(doc, STEPControl_AsIs) or writer.Write(path) != IFSelect_RetDone:
        raise ValueError("The STEP assembly could not be written.")

    reopened, shapes = document()
    reader = STEPCAFControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone or not reader.Transfer(reopened):
        raise ValueError("The STEP assembly could not be reopened.")
    roots, children = TDF_LabelSequence(), TDF_LabelSequence()
    shapes.GetFreeShapes(roots)
    if roots.Length() != 1 or name(roots.Value(1)) != plan["name"]:
        raise ValueError("The assembly root changed.")
    shapes.GetComponents_s(roots.Value(1), children)
    for child in children:
        instance_name = name(child)
        ref = TDF_Label()
        if instance_name not in expected or not shapes.GetReferredShape_s(child, ref):
            raise ValueError("An assembly instance or link changed.")
        part, matrix, box = expected.pop(instance_name)
        tr = shapes.GetLocation_s(child).Transformation()
        actual = [[tr.Value(i, j) for j in range(1, 5)] for i in range(1, 4)]
        shape = shapes.GetShape_s(child)
        if (name(ref) != part or len(_parts(shape, TopAbs_SOLID)) != 1
                or not np.allclose(matrix, actual, rtol=0, atol=1e-8)
                or not np.allclose(box, bounds(shape), rtol=0, atol=1e-5)):
            raise ValueError(f"Part, placement or geometry changed for {instance_name}.")
    if expected:
        raise ValueError("Not all assembly instances survived export.")
    return check(path, str(folder / "unused.step"), stock=False)


if __name__ == "__main__":
    if sys.argv[1] == "--assembly":
        from pathlib import Path

        try:
            result = _assembly(Path(sys.argv[2]))
        except ValueError as exc:
            result = {"problems": [str(exc)]}
    else:
        result = check(*sys.argv[2:], stock=True) if sys.argv[1] == "--stock" else check(*sys.argv[1:])
    print("\n" + json.dumps(result))
