from __future__ import annotations

import importlib.util
from typing import Any, Protocol, runtime_checkable

from aieng import FORMAT_VERSION

NORMALIZED_STEP_PATH = "geometry/normalized.step"

_MOCK_ENTITIES: list[dict[str, Any]] = [
    {
        "id": "body_001",
        "type": "solid",
        "name": "mock_bracket_body",
        "bounding_box": [0.0, 0.0, 0.0, 120.0, 80.0, 50.0],
        "face_ids": [
            "face_base_top",
            "face_base_bottom",
            "face_base_front",
            "face_base_back",
            "face_left_flange",
            "face_right_flange",
            "face_hole_001_cyl",
            "face_hole_002_cyl",
            "face_hole_003_cyl",
            "face_hole_004_cyl",
        ],
    },
    {
        "id": "face_base_top",
        "type": "face",
        "surface_type": "plane",
        "body_id": "body_001",
        "bounding_box": [0.0, 0.0, 10.0, 120.0, 80.0, 10.0],
        "area": 9200.0,
        "normal": [0.0, 0.0, 1.0],
        "adjacent_entity_ids": ["face_base_front", "face_base_back", "face_left_flange", "face_right_flange"],
        "edge_ids": ["edge_base_front_top", "edge_base_back_top"],
    },
    {
        "id": "face_base_bottom",
        "type": "face",
        "surface_type": "plane",
        "body_id": "body_001",
        "bounding_box": [0.0, 0.0, 0.0, 120.0, 80.0, 0.0],
        "area": 9600.0,
        "normal": [0.0, 0.0, -1.0],
        "adjacent_entity_ids": ["face_base_front", "face_base_back"],
    },
    {
        "id": "face_base_front",
        "type": "face",
        "surface_type": "plane",
        "body_id": "body_001",
        "bounding_box": [0.0, 0.0, 0.0, 120.0, 0.0, 10.0],
        "area": 1200.0,
        "normal": [0.0, -1.0, 0.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_bottom"],
        "edge_ids": ["edge_base_front_top"],
    },
    {
        "id": "face_base_back",
        "type": "face",
        "surface_type": "plane",
        "body_id": "body_001",
        "bounding_box": [0.0, 80.0, 0.0, 120.0, 80.0, 10.0],
        "area": 1200.0,
        "normal": [0.0, 1.0, 0.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_bottom"],
        "edge_ids": ["edge_base_back_top"],
    },
    {
        "id": "face_left_flange",
        "type": "face",
        "surface_type": "plane",
        "body_id": "body_001",
        "bounding_box": [0.0, 0.0, 10.0, 10.0, 80.0, 50.0],
        "area": 3200.0,
        "normal": [-1.0, 0.0, 0.0],
        "adjacent_entity_ids": ["face_base_top"],
    },
    {
        "id": "face_right_flange",
        "type": "face",
        "surface_type": "plane",
        "body_id": "body_001",
        "bounding_box": [110.0, 0.0, 10.0, 120.0, 80.0, 50.0],
        "area": 3200.0,
        "normal": [1.0, 0.0, 0.0],
        "adjacent_entity_ids": ["face_base_top"],
    },
    {
        "id": "face_hole_001_cyl",
        "type": "face",
        "surface_type": "cylinder",
        "body_id": "body_001",
        "bounding_box": [15.0, 15.0, 0.0, 25.0, 25.0, 10.0],
        "area": 314.159,
        "through": True,
        "radius": 5.0,
        "axis": [0.0, 0.0, 1.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_bottom"],
    },
    {
        "id": "face_hole_002_cyl",
        "type": "face",
        "surface_type": "cylinder",
        "body_id": "body_001",
        "bounding_box": [95.0, 15.0, 0.0, 105.0, 25.0, 10.0],
        "area": 314.159,
        "through": True,
        "radius": 5.0,
        "axis": [0.0, 0.0, 1.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_bottom"],
    },
    {
        "id": "face_hole_003_cyl",
        "type": "face",
        "surface_type": "cylinder",
        "body_id": "body_001",
        "bounding_box": [15.0, 55.0, 0.0, 25.0, 65.0, 10.0],
        "area": 314.159,
        "through": True,
        "radius": 5.0,
        "axis": [0.0, 0.0, 1.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_bottom"],
    },
    {
        "id": "face_hole_004_cyl",
        "type": "face",
        "surface_type": "cylinder",
        "body_id": "body_001",
        "bounding_box": [95.0, 55.0, 0.0, 105.0, 65.0, 10.0],
        "area": 314.159,
        "through": True,
        "radius": 5.0,
        "axis": [0.0, 0.0, 1.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_bottom"],
    },
    {
        "id": "edge_base_front_top",
        "type": "edge",
        "curve_type": "line",
        "body_id": "body_001",
        "bounding_box": [0.0, 0.0, 10.0, 120.0, 0.0, 10.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_front"],
        "face_ids": ["face_base_top", "face_base_front"],
    },
    {
        "id": "edge_base_back_top",
        "type": "edge",
        "curve_type": "line",
        "body_id": "body_001",
        "bounding_box": [0.0, 80.0, 10.0, 120.0, 80.0, 10.0],
        "adjacent_entity_ids": ["face_base_top", "face_base_back"],
        "face_ids": ["face_base_top", "face_base_back"],
    },
]


@runtime_checkable
class GeometryBackend(Protocol):
    """Protocol for pluggable geometry extraction backends."""

    name: str

    def extract_topology(self, normalized_step_bytes: bytes) -> dict[str, Any]:
        """Return a topology map for normalized STEP bytes."""


class MockGeometryBackend:
    """Deterministic mock backend for Phase 2–7A tests and demos.

    Does not inspect or parse STEP content. Returns a fixed bracket-like
    topology map with stable IDs and Phase 7A backend metadata fields.
    """

    name: str = "mock"

    def extract_topology(self, normalized_step_bytes: bytes) -> dict[str, Any]:
        _ = normalized_step_bytes
        return {
            "format_version": FORMAT_VERSION,
            "metadata": {
                "extractor": "MockGeometryBackend",
                "extraction_backend": "mock",
                "extraction_mode": "mock_generated",
                "real_step_parsing": False,
                "source_geometry": NORMALIZED_STEP_PATH,
                "adjacency_evidence": "mock",
                "limitations": [
                    "Mock topology only; no STEP parsing performed.",
                    "IDs are deterministic within this fixture, not derived from CAD kernel persistent naming.",
                ],
            },
            "entities": list(_MOCK_ENTITIES),
        }


class OCCGeometryBackend:
    """OCC geometry backend.

    Phase 7B.1: detects optional OCC runtime without importing it.
    Phase 7B.2: performs experimental real STEP extraction when OCP/CadQuery is installed.
    """

    name: str = "occ"

    def extract_topology(
        self, normalized_step_bytes: bytes, *, import_warnings: list[str] | None = None
    ) -> dict[str, Any]:
        """Extract topology, optionally reporting STEP import warnings outside the map."""
        runtime = detect_occ_runtime()
        if not runtime["available"]:
            raise NotImplementedError(
                "OCC geometry backend requires an optional geometry dependency. "
                "Install OCP/CadQuery: pip install cadquery "
                "(or pip install aieng-format[geometry] once the extra is populated). "
                "Real STEP extraction (Phase 7B.2) requires OCP. "
                f"Detection result: {runtime['message']}"
            )
        if runtime["provider"] == "pythonocc-core":
            raise NotImplementedError(
                "pythonocc-core is detected but Phase 7B.2 only implements OCP/CadQuery-based "
                "STEP extraction. Install CadQuery instead: pip install cadquery"
            )
        return _extract_topology_ocp(normalized_step_bytes, import_warnings=import_warnings)


def detect_occ_runtime() -> dict[str, Any]:
    """Detect available OCC geometry runtime without importing heavy modules.

    Uses importlib.util.find_spec to check package availability without side effects.
    Checks OCP (CadQuery) first because Phase 7B.2 implements OCP extraction.
    Returns a dict with keys: available (bool), provider (str | None), message (str).
    """
    if importlib.util.find_spec("OCP") is not None:
        return {
            "available": True,
            "provider": "OCP",
            "message": "OCP import succeeded",
        }
    if importlib.util.find_spec("OCC") is not None:
        return {
            "available": True,
            "provider": "pythonocc-core",
            "message": "OCC.Core import succeeded",
        }
    return {
        "available": False,
        "provider": None,
        "message": "No supported OCC runtime found. Install pythonocc-core or OCP/CadQuery.",
    }


def _face_sample(face: Any) -> tuple[Any, Any, float]:
    """Return the UV midpoint's position, oriented unit normal and trimmed U span.

    `Plane().Axis().Direction()` is the plane's own axis and ignores the face's
    orientation, so the two end faces of a box both read +X and "the left face"
    could not be found. BRepGProp_Face.Normal follows the face orientation, the
    same normal build123d's `Face.normal_at` returns.
    """
    from OCP.BRepGProp import BRepGProp_Face
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt, gp_Vec

    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    point, normal = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal((u0 + u1) / 2, (v0 + v1) / 2, point, normal)
    return point, normal.Normalized(), u1 - u0


def _solid_names(document: Any, shape: Any) -> list[str | None]:
    """The STEP product name of each solid of ``shape``, where only one solid has it.

    Spelled like build123d's import labels, so a name stays the same after a rebuild.
    """
    import unicodedata
    from collections import Counter

    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    def solids(root: Any) -> Any:
        explorer = TopExp_Explorer(root, TopAbs_SOLID)
        while explorer.More():
            yield explorer.Current()
            explorer.Next()

    tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    named: list[tuple[Any, str]] = []

    def collect(label: Any, parent_name: str) -> None:
        product, attribute = TDF_Label(), TDataStd_Name()
        if not (tool.IsReference_s(label) and tool.GetReferredShape_s(label, product)):
            product = label
        text = attribute.Get().ToExtString() if product.FindAttribute(TDataStd_Name.GetID_s(), attribute) else ""
        text = "".join(c for c in text if unicodedata.category(c)[0] != "C")
        # Open CASCADE's own words for a shape without a name.
        unnamed = text in ("", "SOLID", "COMPOUND") or text.startswith("Open CASCADE STEP translator")
        name = parent_name if unnamed else text.translate(str.maketrans(" .()", "____"))
        if tool.IsAssembly_s(product):
            parts = TDF_LabelSequence()
            tool.GetComponents_s(product, parts)
            for index in range(1, parts.Length() + 1):
                collect(parts.Value(index), name if parts.Length() == 1 else "")
        elif name:
            named.extend((solid, name) for solid in solids(tool.GetShape_s(product)))

    roots = TDF_LabelSequence()
    tool.GetFreeShapes(roots)
    for index in range(1, roots.Length() + 1):
        collect(roots.Value(index), "")
    # An instance shares its geometry with the product it was placed from.
    found = [next((name for part, name in named if part.IsPartner(solid)), None) for solid in solids(shape)]
    counts = Counter(found)
    return [name if counts[name] == 1 else None for name in found]


def _extract_topology_ocp(
    normalized_step_bytes: bytes, *, legacy_bounds: bool = False, legacy_volume: bool = False,
    import_warnings: list[str] | None = None
) -> dict[str, Any]:
    """Perform real STEP topology extraction using OCP (Phase 7B.2 spike).

    All OCP imports are lazy — no OCP module is imported at module load time.
    Writes bytes to a temporary file for OCP's file-based reader, then removes it.
    """
    import os
    import tempfile

    try:
        from OCP.STEPCAFControl import STEPCAFControl_Reader
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.TCollection import TCollection_ExtendedString
        from OCP.TDocStd import TDocStd_Document
    except ImportError as exc:
        raise NotImplementedError(
            f"OCP module import failed despite runtime detection: {exc}. "
            "Try reinstalling: pip install cadquery"
        ) from exc

    fd, temp_path = tempfile.mkstemp(suffix=".step")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(normalized_step_bytes)

        # This reader also keeps the product names; the shape is the same.
        document = TDocStd_Document(TCollection_ExtendedString("XCAF"))
        names_reader = STEPCAFControl_Reader()
        names_reader.SetNameMode(True)
        names_reader.SetColorMode(False)
        names_reader.SetLayerMode(False)
        status = names_reader.ReadFile(temp_path)
        if status != IFSelect_RetDone:
            raise ValueError(
                f"OCC/OCP STEP reader failed to read STEP data (status={status}). "
                "The file may be malformed or contain unsupported STEP entities."
            )

        reader = names_reader.ChangeReader()
        n_roots = reader.NbRootsForTransfer()
        if n_roots == 0:
            raise ValueError(
                "OCC/OCP found no transferable shapes in the STEP file. "
                "The file may be empty or contain only non-geometry data."
            )

        names_reader.Transfer(document)
        shape = reader.OneShape()

    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    entities = _build_entities_ocp(shape, legacy_bounds=legacy_bounds, legacy_volume=legacy_volume)
    solids = [e for e in entities if e["type"] == "solid"]
    if len(solids) > 1:
        for solid, name in zip(solids, _solid_names(document, shape), strict=True):
            if name:
                solid["name"] = name

    if not any(e["type"] in ("solid", "face") for e in entities):
        raise ValueError(
            "OCC/OCP extracted no solid or face entities from the STEP data. "
            "The shape may be empty or contain unsupported geometry types."
        )

    if import_warnings is not None:
        try:
            from OCP.BRepCheck import BRepCheck_Analyzer

            if not BRepCheck_Analyzer(shape).IsValid():
                import_warnings.append(
                    "Open CASCADE (BRepCheck_Analyzer) found an invalid STEP shape. "
                    "Inspection is still available, but comparison may reject it. Repair and re-export the model."
                )
        except Exception as exc:
            import_warnings.append(f"Could not check STEP shape validity (BRepCheck_Analyzer): {exc}")

    return {
        "format_version": FORMAT_VERSION,
        "metadata": {
            "extraction_backend": "occ",
            "runtime_provider": "OCP",
            "extraction_mode": "parsed_from_step",
            "real_step_parsing": True,
            "source_geometry": NORMALIZED_STEP_PATH,
            "adjacency_evidence": "real",
            "phase": "7B.2",
            "limitations": [
                "experimental OCP-based topology extraction",
                "stable IDs are deterministic only for this backend traversal order",
                "feature recognition remains separate and rule-based",
                "geometry validity is not fully certified",
            ],
        },
        "entities": entities,
    }


def _build_entities_ocp(
    shape: Any, *, legacy_bounds: bool = False, legacy_volume: bool = False
) -> list[dict[str, Any]]:
    """Traverse an OCP shape and build a list of topology entity dicts.

    All OCP imports are lazy. Properties that cannot be computed are omitted
    rather than invented. Uses TopTools_IndexedMapOfShape / MapShapesAndAncestors
    for orientation-independent, stable edge→face adjacency mapping.
    """
    from OCP.TopExp import TopExp_Explorer, TopExp
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL, TopAbs_FACE, TopAbs_EDGE
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import (
        TopTools_IndexedMapOfShape,
        TopTools_IndexedDataMapOfShapeListOfShape,
    )
    from OCP.BRepBndLib import BRepBndLib
    from OCP.Bnd import Bnd_Box
    from OCP.BRep import BRep_Tool
    from OCP.GeomAdaptor import GeomAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    from OCP.gp import gp_Vec

    entities: list[dict[str, Any]] = []

    def _add_bbox(obj: Any, box: Any) -> None:
        if legacy_bounds:
            try:
                BRepBndLib.Add_s(obj, box)
            except AttributeError:
                BRepBndLib.Add(obj, box)
            return
        try:
            # Persist geometric extents, without triangulation or tolerance padding.
            BRepBndLib.AddOptimal_s(obj, box, False, False)
        except AttributeError:
            BRepBndLib.AddOptimal(obj, box, False, False)

    def _surface(face: Any) -> Any:
        try:
            return BRep_Tool.Surface_s(face)
        except AttributeError:
            return BRep_Tool.Surface(face)

    def _surface_props(face: Any, props: Any) -> None:
        try:
            BRepGProp.SurfaceProperties_s(face, props)
        except AttributeError:
            BRepGProp.SurfaceProperties(face, props)

    def _volume_props(solid: Any, props: Any) -> None:
        # Match STEP pair adaptive integration; older maps used OCC defaults.
        args = () if legacy_bounds or legacy_volume else (1e-8, True)
        try:
            BRepGProp.VolumeProperties_s(solid, props, *args)
        except AttributeError:
            BRepGProp.VolumeProperties(solid, props, *args)

    def _mass_of(obj: Any, compute: Any) -> float | None:
        try:
            props = GProp_GProps()
            compute(obj, props)
            value = float(props.Mass())
        except Exception:
            return None
        return round(value, 4) if value > 0 else None

    def _add_size(entity: dict[str, Any], obj: Any) -> None:
        # Volume and surface area: the mesher's accuracy check compares 2V/A with
        # the bounding box to tell a hollow body from a solid one. Without them a
        # 3 mm-walled housing was judged by its 50 mm envelope and rated reliable.
        volume = _mass_of(obj, _volume_props)
        area = _mass_of(obj, _surface_props)
        if volume is not None:
            entity["volume"] = volume
            props = GProp_GProps()
            _volume_props(obj, props)
            at = props.CentreOfMass()
            entity["centre_of_mass"] = [round(v, 4) for v in (at.X(), at.Y(), at.Z())]
        if area is not None:
            entity["area"] = area

    def _cast_solid(s: Any) -> Any:
        try:
            return TopoDS.Solid_s(s)
        except AttributeError:
            return TopoDS.Solid(s)

    def _cast_face(s: Any) -> Any:
        try:
            return TopoDS.Face_s(s)
        except AttributeError:
            return TopoDS.Face(s)

    def bbox_of(obj: Any) -> list[float] | None:
        try:
            box = Bnd_Box()
            _add_bbox(obj, box)
            return list(box.Get())
        except Exception:
            return None

    # --- Build stable edge and face maps using TopTools (orientation-independent) ---
    # TopTools_IndexedMapOfShape assigns stable 1-based indices to each unique shape.
    edge_map = TopTools_IndexedMapOfShape()
    face_map = TopTools_IndexedMapOfShape()
    try:
        TopExp.MapShapes_s(shape, TopAbs_EDGE, edge_map)
        TopExp.MapShapes_s(shape, TopAbs_FACE, face_map)
    except AttributeError:
        TopExp.MapShapes(shape, TopAbs_EDGE, edge_map)
        TopExp.MapShapes(shape, TopAbs_FACE, face_map)

    # --- Solids ---
    face_owners: dict[int, set[str]] = {}
    solid_count = 0
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solid_count += 1
        body_id = f"body_{solid_count:03d}"
        try:
            solid = _cast_solid(exp.Current())
        except Exception:
            solid = exp.Current()
        entity: dict[str, Any] = {"id": body_id, "type": "solid"}
        bb = bbox_of(solid)
        if bb:
            entity["bounding_box"] = bb
        # A solid has one outer shell. Every further shell bounds a sealed cavity.
        cavities = -1
        shells = TopExp_Explorer(solid, TopAbs_SHELL)
        while shells.More():
            cavities += 1
            shells.Next()
        if cavities > 0:
            entity["closed_cavities"] = cavities
        faces = TopExp_Explorer(solid, TopAbs_FACE)
        while faces.More():
            index = face_map.FindIndex(faces.Current())
            face_owners.setdefault(index, set()).add(body_id)
            faces.Next()
        _add_size(entity, solid)
        entities.append(entity)
        exp.Next()

    # If no explicit solids, treat the root shape as one body.
    if solid_count == 0:
        entity = {"id": "body_001", "type": "solid"}
        bb = bbox_of(shape)
        if bb:
            entity["bounding_box"] = bb
        entities.append(entity)

    # edge_to_face_map: for each edge, list of adjacent faces
    edge_to_face_ttools: TopTools_IndexedDataMapOfShapeListOfShape = (
        TopTools_IndexedDataMapOfShapeListOfShape()
    )
    try:
        TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_to_face_ttools)
    except AttributeError:
        TopExp.MapShapesAndAncestors(shape, TopAbs_EDGE, TopAbs_FACE, edge_to_face_ttools)

    # Build edge index → edge_id mapping (1-based TopTools indices)
    edge_idx_to_id: dict[int, str] = {}
    edge_entities: list[dict[str, Any]] = []
    for i in range(1, edge_map.Size() + 1):
        edge_id = f"edge_{i:03d}"
        edge_idx_to_id[i] = edge_id
        edge = edge_map.FindKey(i)
        entity = {"id": edge_id, "type": "edge"}
        bb = bbox_of(edge)
        if bb:
            entity["bounding_box"] = bb
        edge_entities.append(entity)

    # Build face index → face_id mapping
    face_idx_to_id: dict[int, str] = {}
    face_entities: list[dict[str, Any]] = []
    for i in range(1, face_map.Size() + 1):
        face_id = f"face_{i:03d}"
        face_idx_to_id[i] = face_id
        face = _cast_face(face_map.FindKey(i))
        entity = {"id": face_id, "type": "face"}
        # A single body_id cannot represent shared faces or loose faces among solids.
        if solid_count == 0:
            entity["body_id"] = "body_001"
        elif len(owners := face_owners.get(i, set())) == 1:
            entity["body_id"] = next(iter(owners))

        bb = bbox_of(face)
        if bb:
            entity["bounding_box"] = bb

        try:
            props = GProp_GProps()
            _surface_props(face, props)
            area = props.Mass()
            if area > 0:
                entity["area"] = area
        except Exception:
            pass

        try:
            surf = _surface(face)
            if surf is not None:
                adaptor = GeomAdaptor_Surface(surf)
                surf_type = adaptor.GetType()
                if surf_type == GeomAbs_Plane:
                    entity["surface_type"] = "plane"
                    try:
                        _, n, _ = _face_sample(face)
                        entity["normal"] = [n.X(), n.Y(), n.Z()]
                    except Exception:
                        pass
                elif surf_type == GeomAbs_Cylinder:
                    entity["surface_type"] = "cylinder"
                    try:
                        cyl = adaptor.Cylinder()
                        entity["radius"] = cyl.Radius()
                        origin = cyl.Location()
                        entity["axis_point"] = [origin.X(), origin.Y(), origin.Z()]
                        ax = cyl.Axis().Direction()
                        entity["axis"] = [ax.X(), ax.Y(), ax.Z()]
                        point, normal, sweep = _face_sample(face)
                        entity["sweep_radians"] = sweep
                        # The axial offset drops out: the cylinder normal is radial.
                        # Its dot product is +radius on a boss, -radius in a bore.
                        radial = gp_Vec(cyl.Location(), point).Dot(normal)
                        if abs(radial) > 0.5 * cyl.Radius():
                            entity["cylinder_facing"] = "outward" if radial > 0 else "inward"
                    except Exception:
                        pass
                else:
                    surf_name = str(surf_type).lower()
                    if "bspline" in surf_name:
                        entity["surface_type"] = "bspline"
                    elif "bezier" in surf_name:
                        entity["surface_type"] = "bezier"
                    elif "sphere" in surf_name:
                        entity["surface_type"] = "sphere"
                    elif "cone" in surf_name:
                        entity["surface_type"] = "cone"
                    elif "torus" in surf_name:
                        entity["surface_type"] = "torus"
                    elif "revolution" in surf_name:
                        entity["surface_type"] = "surface_of_revolution"
                    elif "extrusion" in surf_name:
                        entity["surface_type"] = "surface_of_extrusion"
                    else:
                        entity["surface_type"] = "freeform"
                    entity["freeform"] = True
                    try:
                        entity["uv_bounds"] = [
                            float(adaptor.FirstUParameter()),
                            float(adaptor.LastUParameter()),
                            float(adaptor.FirstVParameter()),
                            float(adaptor.LastVParameter()),
                        ]
                    except Exception:
                        pass
        except Exception:
            pass

        face_entities.append(entity)

    # --- Build edge→faces and face→edges from edge_to_face_ttools ---
    edge_to_faces: dict[str, list[str]] = {}
    face_to_edges: dict[str, set[str]] = {fid: set() for fid in face_idx_to_id.values()}
    face_adjacent: dict[str, set[str]] = {fid: set() for fid in face_idx_to_id.values()}

    for i in range(1, edge_to_face_ttools.Size() + 1):
        edge_shape = edge_to_face_ttools.FindKey(i)
        face_list = edge_to_face_ttools.FindFromIndex(i)

        # Find which edge_id this corresponds to
        try:
            edge_idx = edge_map.FindIndex(edge_shape)
        except Exception:
            continue
        edge_id = edge_idx_to_id.get(edge_idx)
        if edge_id is None:
            continue

        adj_face_ids: list[str] = []
        for face_shape_item in face_list:
            try:
                face_idx = face_map.FindIndex(face_shape_item)
            except Exception:
                continue
            fid = face_idx_to_id.get(face_idx)
            if fid:
                adj_face_ids.append(fid)
                face_to_edges[fid].add(edge_id)

        if adj_face_ids:
            edge_to_faces[edge_id] = sorted(adj_face_ids)
            # Build face adjacency through shared edges
            sorted_fids = sorted(adj_face_ids)
            for idx_a, fa in enumerate(sorted_fids):
                for fb in sorted_fids[idx_a + 1:]:
                    face_adjacent[fa].add(fb)
                    face_adjacent[fb].add(fa)

    # Annotate edge entities
    for edge_entity in edge_entities:
        eid = edge_entity["id"]
        if eid in edge_to_faces:
            edge_entity["face_ids"] = edge_to_faces[eid]
            edge_entity["adjacent_entity_ids"] = edge_to_faces[eid]

    # Annotate face entities
    for face_entity in face_entities:
        fid = face_entity["id"]
        e_ids = sorted(face_to_edges.get(fid, set()))
        if e_ids:
            face_entity["edge_ids"] = e_ids
        adj = sorted(face_adjacent.get(fid, set()))
        if adj:
            face_entity["adjacent_entity_ids"] = adj

    entities.extend(face_entities)
    entities.extend(edge_entities)
    return entities


SUPPORTED_BACKENDS: dict[str, type[MockGeometryBackend | OCCGeometryBackend]] = {
    "mock": MockGeometryBackend,
    "occ": OCCGeometryBackend,
}


def get_backend(name: str) -> MockGeometryBackend | OCCGeometryBackend:
    """Return an instantiated backend for the given name.

    Raises ValueError for unknown backend names.
    """
    backend_cls = SUPPORTED_BACKENDS.get(name)
    if backend_cls is None:
        supported = ", ".join(sorted(SUPPORTED_BACKENDS))
        raise ValueError(f"Unknown geometry backend {name!r}. Supported backends: {supported}")
    return backend_cls()
