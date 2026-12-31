"""Parts saved by other CAD programs, turned into STEP before the import.

IGES, OpenCASCADE BREP and FreeCAD files are read with the kernel that is
already installed; FreeCAD itself is not needed. A file that does not yield
closed solids is refused with the reason, never patched into something else.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

IGES, BREP, FREECAD = {".igs", ".iges"}, {".brep", ".brp"}, {".fcstd"}
READABLE = IGES | BREP | FREECAD
# Formats only their own program can write, and where it offers STEP instead.
_EXPORT_STEP = {
    ".sldprt": "SolidWorks: File > Save As > STEP AP214", ".sldasm": "SolidWorks: File > Save As > STEP AP214",
    ".ipt": "Inventor: File > Export > CAD Format > STEP", ".iam": "Inventor: File > Export > CAD Format > STEP",
    ".f3d": "Fusion: File > Export > STEP", ".f3z": "Fusion: File > Export > STEP",
    ".catpart": "CATIA: File > Save As > stp", ".catproduct": "CATIA: File > Save As > stp",
    ".prt": "NX: File > Export > STEP, or Creo: File > Save As > Save a Copy > STEP",
    ".asm": "Creo: File > Save As > Save a Copy > STEP, or Solid Edge: Save As > STEP",
    ".par": "Solid Edge: Save As > STEP", ".3dm": "Rhino: File > Export Selected > STEP",
    ".x_t": "the CAD program that wrote it: save as STEP", ".x_b": "the CAD program that wrote it: save as STEP",
    ".sat": "the CAD program that wrote it: save as STEP",
}
_TOUCHING = ("The file stores touching bodies as loose faces, so they cannot be told apart. Export each body on its "
             "own, or as STEP.")
_TIMEOUT_S = 180
_MAX_BYTES = 512 * 1024**2


class CadImportError(ValueError):
    pass


def refuse_native(path: Path) -> None:
    """Say how to get a STEP file out of the program that owns this format."""
    if hint := _EXPORT_STEP.get(path.suffix.lower()):
        raise CadImportError(f"{path.suffix} files can only be read by their own program. Export the part as STEP and "
                             f"import that. In {hint}.")


def needs_conversion(path: Path) -> bool:
    suffix = path.suffix.lower()
    if suffix not in READABLE:
        return False
    if suffix in FREECAD and zipfile.is_zipfile(path):
        # A document without stored shapes still goes to the feature-tree reader.
        with zipfile.ZipFile(path) as archive:
            return any(name.lower().endswith((".brp", ".bin")) for name in archive.namelist())
    return suffix not in FREECAD


def convert_to_step(source: Path, destination: Path) -> dict[str, Any]:
    """Write ``source`` as STEP in mm and report what was read.

    Runs in its own process: a damaged file can crash the kernel, which must
    not take the workbench with it.
    """
    from .cad_generation import _runner_subprocess_env

    env = _runner_subprocess_env()
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).parents[1]), *filter(None, [env.get("PYTHONPATH")])])
    env["PYTHONUTF8"] = "1"
    try:
        done = subprocess.run([sys.executable, "-m", "app.cad_import", str(source), str(destination)], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=_TIMEOUT_S, encoding="utf-8",
                              errors="replace")
    except subprocess.TimeoutExpired:
        raise CadImportError(f"Reading the file took longer than {_TIMEOUT_S} s. Export the part as STEP.") from None
    answer = next((line for line in reversed(done.stdout.splitlines()) if line.startswith("{")), None)
    if done.returncode or answer is None:
        raise CadImportError("The geometry kernel stopped while reading the file. Export the part as STEP.")
    result = json.loads(answer)
    if "error" in result:
        raise CadImportError(result["error"])
    return result


def _convert(source: Path, destination: Path) -> dict[str, Any]:
    from build123d import Compound, Unit, export_step

    if source.stat().st_size > _MAX_BYTES:
        raise CadImportError("The file is larger than 512 MiB.")
    suffix = source.suffix.lower()
    notes: list[str] = []
    if suffix in IGES:
        named = [("", shape) for shape in _solids(_read_iges(source), notes)]
        kind = "IGES"
    elif suffix in BREP:
        named = [("", shape) for shape in _solids(_read_brep(source), notes)]
        notes.append("BREP files record no length unit; the numbers were read as mm.")
        kind = "BREP"
    else:
        named = [(name, solid) for name, shape in _read_freecad(source, notes) for solid in _solids(shape, notes)]
        kind = "FreeCAD"
    if not named:
        raise CadImportError("The file contains no solid body.")
    parts = []
    for index, (name, solid) in enumerate(named, 1):
        solid.label = name or (source.stem if len(named) == 1 else f"{source.stem}_{index}")
        parts.append(solid)
    model = Compound(children=parts)
    model.label = source.stem
    if not export_step(model, str(destination), unit=Unit.MM):
        raise CadImportError("The shape could not be written as STEP.")
    size = model.bounding_box().size
    return {"format": kind, "solids": len(parts), "faces": sum(len(p.faces()) for p in parts),
            "volume_mm3": round(sum(p.volume for p in parts), 6),
            "size_mm": [round(v, 6) for v in (size.X, size.Y, size.Z)], "notes": list(dict.fromkeys(notes))}


def _read_iges(source: Path) -> Any:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Reader

    reader = IGESControl_Reader()
    if reader.ReadFile(str(source)) != IFSelect_RetDone or not reader.TransferRoots():
        raise CadImportError("The IGES file could not be read.")
    return reader.OneShape()


def _read_brep(source: Path) -> Any:
    from OCP.BinTools import BinTools
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    shape = TopoDS_Shape()
    with source.open("rb") as stream:
        binary = b"Open CASCADE Topology" in stream.read(200)
    if binary:
        BinTools.Read_s(shape, str(source))
    else:
        BRepTools.Read_s(shape, str(source), BRep_Builder())
    if shape.IsNull():
        raise CadImportError(f"{source.name} is not a readable BREP shape.")
    return shape


def _read_freecad(source: Path, notes: list[str]) -> Iterator[tuple[str, Any]]:
    """The visible bodies of a FreeCAD document, at their place in the assembly."""
    with zipfile.ZipFile(source) as archive, tempfile.TemporaryDirectory() as folder:
        if sum(info.file_size for info in archive.infolist()) > _MAX_BYTES:
            raise CadImportError("The FreeCAD document is larger than 512 MiB when unpacked.")
        document = ET.fromstring(archive.read("Document.xml"))
        kinds = {o.get("name"): o.get("type", "") for o in document.iterfind("Objects/Object")}
        properties = {o.get("name"): {p.get("name"): p for p in o.iterfind("Properties/Property")}
                      for o in document.iterfind("ObjectData/Object")}
        shown: dict[Any, bool] = {
            name: flag.get("value") == "true" for name, props in properties.items()
            if "Visibility" in props and (flag := props["Visibility"].find("Bool")) is not None}
        if "GuiDocument.xml" in archive.namelist():
            for view in ET.fromstring(archive.read("GuiDocument.xml")).iter("ViewProvider"):
                for flag in view.iterfind("Properties/Property[@name='Visibility']/Bool"):
                    shown[view.get("name")] = flag.get("value") == "true"
        parent = {link.get("value"): name for name, props in properties.items() if "Group" in props
                  for link in props["Group"].iter("Link")}
        bodies: dict[bool, list[tuple[str, Any]]] = {True: [], False: []}
        for name, props in properties.items():
            chain = []
            above = parent.get(name)
            while above and above not in chain:
                chain.append(above)
                above = parent.get(above)
            visible = all(shown.get(each, True) for each in (name, *chain))
            if visible and kinds.get(name, "").startswith("App::Link"):
                raise CadImportError("The FreeCAD document contains linked copies (App::Link), which are not stored as "
                                     "shapes. In FreeCAD, select the assembly and use File > Export > STEP.")
            # A body repeats the shape of its last feature, so the features are skipped.
            if any(kinds.get(up) == "PartDesign::Body" for up in chain):
                continue
            stored = props["Shape"].find("Part") if "Shape" in props else None
            member = stored.get("file") if stored is not None else None
            if not member or member not in archive.namelist():
                continue
            target = Path(folder) / f"shape{Path(member).suffix}"
            target.write_bytes(archive.read(member))
            shape = _read_brep(target)
            if not _has_solid(shape):
                continue  # sketches and construction surfaces
            # FreeCAD keeps a shape at its object's placement, wherever the file stored it.
            if (placement := props.get("Placement")) is not None:
                shape = shape.Located(_location(placement))
            for up in chain:
                if (placement := properties[up].get("Placement")) is not None:
                    shape = shape.Moved(_location(placement))
            label = props["Label"].find("String") if "Label" in props else None
            bodies[visible].append(((label.get("value") if label is not None else None) or name, shape))
    # Showing simulation results hides the part itself.
    if not bodies[True] and len(bodies[False]) > 1:
        raise CadImportError("Every body in the FreeCAD document is hidden: "
                             f"{', '.join(label for label, _ in bodies[False])}. Show the ones to import and save it again.")
    if not bodies[True] and bodies[False]:
        notes.append(f"The only body, {bodies[False][0][0]}, is hidden in the document. It was read anyway.")
    yield from bodies[True] or bodies[False]
    if not shown:
        notes.append("The document does not record which bodies are visible, so all of them were read.")


def _location(placement: ET.Element) -> Any:
    from OCP.gp import gp_Quaternion, gp_Trsf, gp_Vec
    from OCP.TopLoc import TopLoc_Location

    values = placement.find("PropertyPlacement")
    if values is None:
        raise CadImportError("The FreeCAD document has a placement that could not be read.")
    move = gp_Trsf()
    turn = [float(values.get(key, default)) for key, default in (("Q0", 0), ("Q1", 0), ("Q2", 0), ("Q3", 1))]
    move.SetTransformation(gp_Quaternion(*turn), gp_Vec(*(float(values.get(key, 0)) for key in ("Px", "Py", "Pz"))))
    return TopLoc_Location(move)


def _has_solid(shape: Any) -> bool:
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    return TopExp_Explorer(shape, TopAbs_SOLID).More()


def _solids(shape: Any, notes: list[str]) -> list[Any]:
    """The closed solids of a shape. Loose faces are joined first; IGES often stores only those."""
    from build123d import Compound
    from OCP.BRepCheck import BRepCheck_Analyzer

    model = Compound(shape)
    solids = list(model.solids())
    loose = len(model.faces()) - sum(len(s.faces()) for s in solids)
    if not solids:
        solids = _join_faces(model, notes)
    elif loose > 0:
        notes.append(f"{loose} loose faces beside the solids were left out.")
    for solid in solids:
        if not BRepCheck_Analyzer(solid.wrapped).IsValid() or not math.isfinite(solid.volume) or solid.volume <= 0:
            raise CadImportError("The file contains a body with faulty faces. Export it again as STEP.")
    return solids


def _round_face(face: Any) -> Any:
    """IGES stores a cylinder as a line turned about an axis. Name it a cylinder again, or holes are not found."""
    from build123d import Face
    from OCP.BRep import BRep_Tool
    from OCP.Geom import Geom_Line, Geom_SurfaceOfRevolution, Geom_TrimmedCurve
    from OCP.ShapeCustom import ShapeCustom

    surface = BRep_Tool.Surface_s(face.wrapped)
    if isinstance(surface, Geom_SurfaceOfRevolution):
        profile = surface.BasisCurve()
        if isinstance(profile, Geom_TrimmedCurve):
            profile = profile.BasisCurve()
        # Cones and spheres stay as they are: the kernel crashes on some of them.
        if isinstance(profile, Geom_Line) and profile.Lin().Direction().IsParallel(surface.Direction(), 1e-9):
            return Face(ShapeCustom.SweptToElementary_s(face.wrapped))
    return face


def _faces_overlap(faces: list[Any]) -> bool:
    """Whether a face lies on another one. That happens only where two bodies touch, and sewing would fuse them."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BOPTools import BOPTools_AlgoTools3D
    from OCP.gp import gp_Pnt, gp_Pnt2d
    from OCP.IntTools import IntTools_Context
    from OCP.TopoDS import TopoDS_Compound

    context = IntTools_Context()
    boxes = [face.bounding_box() for face in faces]
    for i, face in enumerate(faces):
        point = gp_Pnt()
        if BOPTools_AlgoTools3D.PointInFace_s(face.wrapped, point, gp_Pnt2d(), context):
            continue
        near = [other for j, other in enumerate(faces) if j != i and all(
            low - 1e-4 <= at <= high + 1e-4 for low, at, high in zip(
                tuple(boxes[j].min), (point.X(), point.Y(), point.Z()), tuple(boxes[j].max), strict=True))]
        if near:
            others = TopoDS_Compound()
            builder = BRep_Builder()
            builder.MakeCompound(others)
            for other in near:
                builder.Add(others, other.wrapped)
            gap = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(point).Vertex(), others)
            if gap.IsDone() and gap.Value() < 1e-4:
                return True
    return False


def _closed_shells(sewn: Any) -> list[Any]:
    """One shell per group of faces connected by edges. Sewing can put separate bodies into one shell."""
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS_Shell
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(sewn, TopAbs_FACE, faces)
    users = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(sewn, TopAbs_EDGE, TopAbs_FACE, users)
    group = list(range(faces.Extent() + 1))

    def root(i: int) -> int:
        while group[i] != i:
            i = group[i]
        return i

    for i in range(1, users.Extent() + 1):
        around = [faces.FindIndex(face) for face in users.FindFromIndex(i)]
        if len(around) > 2:
            raise CadImportError(_TOUCHING)
        for face in around[1:]:
            group[root(face)] = root(around[0])
    builder = BRep_Builder()
    shells: dict[int, Any] = {}
    for i in range(1, faces.Extent() + 1):
        if root(i) not in shells:
            shells[root(i)] = TopoDS_Shell()
            builder.MakeShell(shells[root(i)])
        builder.Add(shells[root(i)], faces.FindKey(i))
    for shell in shells.values():
        shell.Closed(True)
    return list(shells.values())


def _join_faces(model: Any, notes: list[str]) -> list[Any]:
    from build123d import Shell, Solid
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.BRepLib import BRepLib

    faces = [_round_face(face) for face in model.faces()]
    if not faces:
        raise CadImportError("The file contains no faces, only curves or points.")
    if _faces_overlap(faces):
        raise CadImportError(_TOUCHING)
    # A full sphere has no open edge, and sewing would drop it.
    whole = [face for face in faces
             if all(BRep_Tool.Degenerated_s(e.wrapped) or BRep_Tool.IsClosed_s(e.wrapped, face.wrapped) for e in face.edges())]
    rest = [face for face in faces if face not in whole]
    shells, gap = [Shell(face).wrapped for face in whole], 0.0
    for gap in (1e-3, 1e-2, 5e-2) if rest else ():
        sewing = BRepBuilderAPI_Sewing(gap)
        for face in rest:
            sewing.Add(face.wrapped)
        sewing.Perform()
        if not sewing.NbFreeEdges():
            shells += _closed_shells(sewing.SewedShape())
            break
    else:
        if rest:
            raise CadImportError(f"The {len(faces)} faces in the file do not close to a solid: {sewing.NbFreeEdges()} "
                                 "edges stay open. Export the part as a solid, or as STEP.")
    solids = []
    for shell in shells:
        solid = BRepBuilderAPI_MakeSolid(shell).Solid()
        BRepLib.OrientClosedSolid_s(solid)
        solids.append(Solid(solid))
    area = sum(face.area for face in faces)
    if abs(sum(s.area for s in solids) - area) > 1e-3 * area:
        raise CadImportError("Some faces were lost while joining the file to a solid. Export the part as STEP.")
    boxes = [s.bounding_box() for s in solids]
    for i, inner in enumerate(boxes):
        for j, outer in enumerate(boxes):
            if i != j and all(getattr(outer.min, a) <= getattr(inner.min, a) and getattr(inner.max, a) <= getattr(outer.max, a)
                              for a in "XYZ") and solids[j].is_inside(solids[i].faces()[0].center()):
                raise CadImportError("One closed surface lies inside another. The file does not say whether it is a cavity "
                                     "or a second body. Export the part as STEP.")
    notes.append(f"The file stores loose faces. They were joined to {len(solids)} closed solid"
                 f"{'s' if len(solids) > 1 else ''}, closing gaps of at most {gap:g} mm.")
    return solids


if __name__ == "__main__":
    try:
        answer = _convert(Path(sys.argv[1]), Path(sys.argv[2]))
    except CadImportError as exc:
        answer = {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - the parent shows this instead of a traceback
        answer = {"error": f"The file could not be read ({type(exc).__name__}). Export the part as STEP."}
    print("\n" + json.dumps(answer), flush=True)
