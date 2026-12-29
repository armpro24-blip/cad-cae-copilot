"""Agent-authored static checks and inert multi-load handoffs."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
import zipfile
import zlib
from decimal import Context, Decimal, Inexact, ROUND_DOWN
from fractions import Fraction
from itertools import combinations
from uuid import UUID, uuid4
from pathlib import Path
from typing import Annotated, Callable, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from . import cae_setup_intent, materials_bridge, simulation_runner, snapshots
from .config import PROJECT_ID
from .project_io import compute_topology_hash, metadata_path, project_dir, require_project_package
from .step_import_summary import declared_length_unit


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Check(_Input):
    metric: Literal["fix_area_mm2", "load_area_mm2", "max_displacement_mm",
                    "loaded_face_abs_uz_bound_mm", "peak_ip_mises_mpa"]
    exclusion_mm: float | None = Field(default=None, ge=0, description="Required only for IP stress: minimum 3D distance to fixed patches.")
    limit: float = Field(gt=0, description="Minimum area or maximum metric value.")


class _Draft(_Input):
    material: str
    fix: Literal["two_bottom", "left", "right", "top", "bottom", "front", "back"]
    load_at: Literal["highest_top", "left", "right", "top", "bottom", "front", "back"]
    force_n: float = Field(gt=0)
    direction: Literal["+X", "-X", "+Y", "-Y", "+Z", "-Z"]
    mesh_size_mm: float = Field(ge=1)
    local_hotspot: Literal["seed_plus_two", "competing_peaks"] | None = Field(
        default=None, description="Scoped pair only. Seed then two refinements of one peak or up to four competing peaks.")
    checks: list[_Check] = Field(min_length=2, max_length=4)


class _FaceRegion(_Input):
    normal: Literal["+X", "-X", "+Y", "-Y"]
    point_mm: list[float] = Field(min_length=3, max_length=3, description="Global XYZ strictly inside the face.")


class _FaceLoad(_FaceRegion):
    force_n: float = Field(ge=1e-9)
    direction: Literal["+X", "-X", "+Y", "-Y", "+Z", "-Z"]
    component: Literal["Ux", "Uy", "Uz"]
    limit_mm: float = Field(gt=0, description="Maximum absolute global nodal component on this face.")


class _MultiDraft(_Input):
    material: str
    fix: Literal["left", "right", "front", "back"] | _FaceRegion
    mesh_size_mm: float = Field(ge=1)
    max_mass_g: float | None = Field(
        default=None, gt=0, description="Inclusive maximum in grams from STEP volume (mm³) and "
                                        "density (kg/m³). Exceeding it fails the verdict.")
    loads: list[_FaceLoad] = Field(min_length=2, description="Simultaneous uniform forces on distinct vertical rectangles.")


_Recipe = _Draft | _MultiDraft


class _Request(_Input):
    project_id: str
    replay_thickness_mm: float | None = Field(
        default=None, gt=0, description="Saved multi-load preview/replay only: expected new Z thickness with fixed top.")
    total_solver_budget: int | None = Field(
        default=None, ge=0, description="Project lifetime cap incl. failed launches. Required for "
                                        "scoped studies. Separate multi-load cap required across "
                                        "drafts/revisions from first budgeted launch. Get explicit "
                                        "permission to raise.")


class _Preview(_Request):
    imported: bool = Field(default=False, description="Inspect the uploaded handoff only, without draft or replay options.")
    draft: _Recipe | None = Field(default=None, description="Omit to preview the saved recipe.")
    solver_budget: int = Field(
        ge=0, le=3, description="0 for multi-load inspection only (omit total_solver_budget; "
        "no execution token), 1 normally, 3 for local_hotspot.")


class _Run(_Request):
    retain_results: bool = Field(default=False, description=(
        "Multi-load trial/replay only. Keep verified deck text, FRD and DAT in this project "
        "(16, 64 and 1 MiB maximum per run respectively)."))
    action: Literal["trial", "save", "replay"]
    token: str = Field(description="Preview token for trial/replay, tested token for save.")
    draft: _Recipe | None = Field(default=None, description="Required only for trial.")
    solver_budget: int = Field(ge=0, le=3, description="1 normally, 3 for local_hotspot, 0 for save.")


class _Export(_Input):
    evidence_run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    project_id: str
    token: str = Field(description="Current saved multi-load preview token.")
    replay_thickness_mm: float | None = Field(default=None, gt=0)


class _PortableDraft(_MultiDraft):
    material: str = Field(max_length=128)
    loads: list[_FaceLoad] = Field(min_length=2, max_length=32)


class _Handoff(_Input):
    format: Literal["aieng.multi-load.v1"]
    step_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    properties_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    draft: _PortableDraft


_HANDOFF = "engineering_context/multi_load.json"
_MAX_INTENT = 32 * 1024
_STEP = "geometry/normalized.step"
_SOURCE = "geometry/source.step"
_TOPOLOGY = "geometry/topology_map.json"
_GENERATED = "geometry/generated.step"
_HANDOFF_CORE = {"manifest.json", _SOURCE, _TOPOLOGY, _HANDOFF}
_MINIMAL_HANDOFF = _HANDOFF_CORE | {_STEP}
_RESULT_LIMITS = {"aieng_run.inp": 16 << 20, "aieng_run.frd": 64 << 20, "aieng_run.dat": 1 << 20}
_FIELDS = "engineering_context/evidence/"
_EVIDENCE = _FIELDS + "manifest.json"
_EVIDENCE_COMPATIBILITY = "Older readers may reject evidence with warning counts. Omit evidence_run_id for intent only."
_WITH_EVIDENCE = _MINIMAL_HANDOFF | {_EVIDENCE} | {_FIELDS + name for name in _RESULT_LIMITS}


def _unique(items: list) -> dict:
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("Duplicate JSON field.")
    return data


def _handoff_files(source: zipfile.ZipFile) -> set[str]:
    if len(set(source.namelist())) != len(source.infolist()):
        raise ValueError("Ambiguous archive")
    return {m.filename for m in source.infolist() if not m.is_dir()}


def _read_handoff(package: Path) -> tuple[_Handoff, dict | None]:
    with zipfile.ZipFile(package) as source:
        files = _handoff_files(source)
        if files not in (_MINIMAL_HANDOFF, _WITH_EVIDENCE):
            raise ValueError("Require a minimal multi-load handoff from cae.export_recipe.")
        intent = _parse_handoff(source)
        if files == _MINIMAL_HANDOFF:
            return intent, None
        try:
            limits = {_FIELDS + name: limit for name, limit in _RESULT_LIMITS.items()}
            limits[_EVIDENCE] = _MAX_INTENT
            data = {}
            for name, limit in limits.items():
                if not 0 < source.getinfo(name).file_size <= limit:
                    raise ValueError("Invalid member size")
                with source.open(name) as stream:
                    data[name] = stream.read(limit + 1)
            return intent, data
        except Exception as exc:
            raise ValueError("Unreadable or oversized imported evidence.") from exc


def _embedded_draft(package: Path) -> _PortableDraft | None:
    """Validate intent for discovery. A minimal export uses the separate preview path."""
    with zipfile.ZipFile(package) as source:
        files = _handoff_files(source)
        if files in (_MINIMAL_HANDOFF, _WITH_EVIDENCE):
            _parse_handoff(source)
            return None
        if not (_HANDOFF_CORE <= files and files & {_STEP, _GENERATED}
                and any(name.startswith("simulation/runs/") for name in files)):
            raise ValueError("Incomplete embedded handoff")
        return _parse_handoff(source).draft


def _parse_handoff(source: zipfile.ZipFile) -> _Handoff:
    with source.open(_HANDOFF) as member:
        data = member.read(_MAX_INTENT + 1)
    if len(data) > _MAX_INTENT:
        raise ValueError("Handoff exceeds 32 KiB.")
    try:
        return _Handoff.model_validate(json.loads(data.decode("utf-8"), object_pairs_hook=_unique))
    except (ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid multi-load handoff. Require strict aieng.multi-load.v1 JSON.") from exc


def _portable_geometry(source: zipfile.ZipFile) -> tuple[bytes, bytes]:
    members = source.infolist()
    names = {m.filename for m in members}
    if (len(names) != len(members) or any(m.filename != m.orig_filename or "\\" in m.filename
                                         or ".." in m.filename.split("/") for m in members)
            or {n for n in names if n.lower().startswith("geometry/") and not n.endswith("/")}
            != {_STEP, _SOURCE, _TOPOLOGY}):
        raise ValueError("Require one unambiguous OCC STEP import.")
    if any(source.getinfo(n).file_size > 32 * 1024 * 1024 for n in (_STEP, _SOURCE, _TOPOLOGY)):
        raise ValueError("Handoff geometry members must each fit in 32 MiB.")
    step = source.read(_STEP)
    if step != source.read(_SOURCE) or b"/" in step or b"\\" in step:
        raise ValueError("Require identical original and normalized STEP without paths or comments.")
    return step, source.read(_TOPOLOGY)


def _evidence_manifest(run: str, intent: _Handoff, bindings: dict, files: dict,
                       warning_counts: dict | None = None) -> dict:
    manifest = dict(run_id=run, **_manifest(files, intent.step_sha256))
    if warning_counts is not None:
        manifest["warning_counts"] = warning_counts
    return dict(manifest, identity_sha256=_digest(dict(manifest=manifest, intent=intent.model_dump(), bindings=bindings)))


def _export(base: Path, preview: dict, step: bytes, run: str | None = None,
            fields: tuple[dict, dict] | None = None, *, topo: bytes | None = None) -> dict:
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package

    class ProjectExtractor:
        def extract(self, normalized_step: bytes) -> dict:
            if topo is None:
                return _step_topology(normalized_step)
            # Evidence identity includes the face and edge bounds used at preview.
            stored = json.loads(topo, object_pairs_hook=_unique)
            parsed = _project_topology(normalized_step, stored)
            if parsed != stored:
                raise ValueError("Stored topology differs from current OCC extraction.")
            return parsed

    if bool(run) != bool(fields):
        raise ValueError("A retained run requires its verified files.")
    intent = _Handoff(format="aieng.multi-load.v1", draft=preview["draft"],
                      properties_sha256=_digest(preview["properties"]), step_sha256=preview["step_sha256"])
    data = intent.model_dump_json(exclude_none=True).encode()
    if len(data) > _MAX_INTENT:
        raise ValueError("Handoff exceeds 32 KiB.")
    exports = base / "exports"
    if exports.resolve() != base.resolve() / "exports":
        raise ValueError("Require an unredirected project exports directory.")
    exports.mkdir(exist_ok=True)
    destination = exports / f"multi-load-{uuid4().hex}.aieng"
    with tempfile.TemporaryDirectory() as tmp:
        part = Path(tmp) / "part.step"
        part.write_bytes(step)
        package = import_step_package(part, part.with_suffix(".aieng"))
        extract_topology_package(package, extractor=ProjectExtractor())
        with zipfile.ZipFile(package, "a") as out:
            out.writestr(_HANDOFF, data)
            if fields:
                files, counts = fields
                manifest = _evidence_manifest(run, intent, preview["bindings"], files, counts)
                out.writestr(_EVIDENCE, json.dumps(manifest))
                for name, content in files.items():
                    out.writestr(_FIELDS + name, content)
        with destination.open("xb") as target:
            target.write(package.read_bytes())
    result = {"status": "exported", "path": str(destination), "step_sha256": intent.step_sha256}
    if run:
        result["evidence_run_id"] = run
        result["message"] = _EVIDENCE_COMPATIBILITY
    return result


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _step_topology(step: bytes) -> dict:
    from aieng.geometry.backend import get_backend

    return get_backend("occ").extract_topology(step)


def _project_topology(step: bytes, stored: dict) -> dict:
    from aieng.geometry.backend import _extract_topology_ocp

    current = _step_topology(step)
    if current == stored:
        return current
    # A legacy measurement must never hide changed topology or ambiguous faces.
    saved = stored.get("entities")
    entities = current["entities"]
    if not isinstance(saved, list) or len(saved) != len(entities) or dict(current, entities=saved) != stored:
        return current
    legacy_bounds = False
    for entity, previous in zip(entities, saved):
        if not isinstance(previous, dict) or entity.keys() != previous.keys():
            return current
        allowed = {"bounding_box", "volume"} if entity["type"] == "solid" else {"bounding_box"}
        if any(entity[key] != previous[key] for key in entity.keys() - allowed):
            return current
        if entity.get("bounding_box") != previous.get("bounding_box"):
            legacy_bounds = True

    legacy = _extract_topology_ocp(step, legacy_bounds=legacy_bounds, legacy_volume=True)
    return legacy if legacy == stored else current


def _coordinates(entity: dict, field: str, size: int) -> list:
    values = entity.get(field) or []
    if len(values) != size or not all(math.isfinite(x) for x in values):
        raise ValueError(f"Topology: missing or invalid {field} on {entity['id']}.")
    return [round(x, 7) for x in values]


def _region(region: _FaceRegion, faces: dict, role: str) -> str:
    sign, axis = region.normal
    i = "XY".index(axis)
    normal = [0, 0, 0]
    normal[i] = 1 if sign == "+" else -1
    hits = []
    for face in faces.values():
        if face.get("surface_type") != "plane" or face.get("normal") != normal:
            continue
        box = _coordinates(face, "bounding_box", 6)
        # OCC pads STEP boxes by ~1e-7 mm. Never accept a point on a trim.
        if abs(region.point_mm[i] - (box[i] + box[i + 3]) / 2) <= 1e-6 and all(
            box[j] + 1e-6 < region.point_mm[j] < box[j + 3] - 1e-6 for j in (1 - i, 2)
        ):
            hits.append(face["id"])
    if len(hits) != 1:
        raise ValueError(f"{role} region {region.point_mm} with normal {region.normal} matched {len(hits)} faces.")
    return "@face:" + hits[0]


def _rectangle(face: dict, bounds: list) -> None:
    """Require four axis-aligned trims spanning the solid's entire thickness."""
    box = face["bbox"]
    # Remove sub-micron OCC bounding-box padding for rectangle tests only.
    lo = [round(x, 6) for x in box[:3]]
    hi = [round(x, 6) for x in box[3:]]
    i = 0 if face["normal"][0] else 1
    width = hi[1 - i] - lo[1 - i]
    height = hi[2] - lo[2]
    expected = []
    for j in (1 - i, 2):
        for value in (lo[j], hi[j]):
            edge = lo + hi
            edge[j] = edge[j + 3] = value
            expected.append(edge)
    edges = [[round(x, 6) for x in edge] for edge in face["boundary"]]
    if (abs(face["normal"][i]) != 1 or lo[i] != hi[i] or min(width, height) <= 0
            or box[2::3] != bounds[2::3] or sorted(edges) != sorted(expected)
            or not math.isclose(face["area_mm2"], width * height, rel_tol=1e-7)):
        raise ValueError("Multi-load supports and loads require full-height vertical rectangular faces.")


def _bind(topology: dict, draft: _Recipe) -> tuple[dict, list]:
    meta = topology.get("metadata") or {}
    if meta.get("extraction_backend") != "occ" or meta.get("real_step_parsing") is not True:
        raise ValueError("Reimport with OpenCASCADE to obtain real faces.")
    entities = topology["entities"]
    if sum(e["type"] == "solid" for e in entities) != 1:
        raise ValueError("Provide real single-solid topology before drafting.")
    faces = {e["id"]: e for e in entities if e["type"] == "face"}
    edges = {e["id"]: e for e in entities if e["type"] == "edge"}
    if len({e["id"] for e in entities}) != len(entities):
        raise ValueError("Topology: duplicate entity ids. Reimport the part.")
    body = next(e for e in entities if e["type"] == "solid")
    bounds = _coordinates(body, "bounding_box", 6)
    bound = {}
    selections = {}
    selectors = {"fix": _region(draft.fix, faces, "Fix") if isinstance(draft.fix, _FaceRegion) else draft.fix}
    if isinstance(draft, _MultiDraft):
        selectors.update({f"load_{i:03d}": _region(load, faces, "Load") for i, load in enumerate(draft.loads, 1)})
    else:
        selectors["load"] = draft.load_at
    for role, selector in selectors.items():
        if selector in ("two_bottom", "highest_top"):
            bottom = selector == "two_bottom"
            index = 2 if bottom else 5
            hits = sorted((f for f in faces.values() if f.get("surface_type") == "plane"
                           and f.get("normal") == [0, 0, -1 if bottom else 1]
                           and _coordinates(f, "bounding_box", 6)[index] == bounds[index]),
                          key=lambda f: f["bounding_box"])
            if len(hits) != (2 if bottom else 1):
                raise ValueError(f"Topology: {role} selector {selector} found {len(hits)} faces. Check extremal planes.")
            for i, face in enumerate(hits):
                selections[role if not i else "fix2"] = "@face:" + face["id"]
        else:
            selections[role] = selector
    for role, selector in selections.items():
        hit = cae_setup_intent.resolve_face_intent(topology, selector)
        if hit["status"] != "ok" or hit["confidence"] != "high" or len(hit["face_ids"]) != 1:
            raise ValueError(f"Choose one unambiguous {role} face: {hit['reason']}")
        face = faces[hit["face_ids"][0]]
        if str(face.get("surface_type")).lower() != "plane" or not math.isfinite(face["area"]) or face["area"] <= 0:
            raise ValueError(f"Select a planar {role} face with known area in mm².")
        edge_ids = face.get("edge_ids")
        if face.get("body_id") != body["id"] or not edge_ids or not edges.keys() >= set(edge_ids):
            raise ValueError(f"Topology: missing body or boundary edges for {role} face.")
        normal = _coordinates(face, "normal", 3)
        bbox = _coordinates(face, "bounding_box", 6)
        end = any(abs(x) == 1 and bbox[j] == bounds[j] for i, x in enumerate(normal)
                  for j in [i + 3 if x > 0 else i])
        bound[role] = {"id": face["id"], "area_mm2": face["area"], "reason": hit["reason"],
                       "normal": normal, "bbox": bbox, "axial_end": end,
                       "boundary": sorted(_coordinates(edges[i], "bounding_box", 6) for i in edge_ids)}
        if isinstance(draft, _MultiDraft):
            _rectangle(bound[role], bounds)
    if len({f["id"] for f in bound.values()}) != len(bound):
        raise ValueError("Select distinct fix and load faces.")
    # OCC traversal IDs can change. Compare neighbouring surfaces, not their numbers.
    surfaces = {key: [face.get("surface_type", ""), face.get("normal", [])] for key, face in faces.items()}
    inventory = sorted([surfaces[key], len(face.get("edge_ids", [])),
                        sorted(surfaces[i] for i in face.get("adjacent_entity_ids", []))]
                       for key, face in faces.items())
    return bound, inventory


def _read_tested(path: Path) -> dict:
    return _validate_tested(json.loads(path.read_bytes()))


def _validate_tested(record: dict) -> dict:
    if record.get("version") != 2 or not record.get("bindings"):
        raise ValueError("Missing physical region evidence. Run a fresh trial and save before replay.")
    if record.get("intent_digest") != _digest({k: v for k, v in record.items() if k != "intent_digest"}):
        raise ValueError("Saved load, fix, material or region evidence changed. Run a fresh trial and save.")
    return record


def _saved_multi_load(base: Path, project_id: str) -> dict:
    return _local_record(base / "static_recipe.json", project_id)


def _local_record(path: Path, project_id: str) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing local saved recipe.")
    limit = 1024 * 1024
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized saved recipe.")
    record = json.loads(data, object_pairs_hook=_unique)
    if not isinstance(record, dict) or record.get("project_id") != project_id:
        raise ValueError("Invalid saved project.")
    return _validate_tested(record)


def _pending_multi_load(base: Path, project_id: str) -> tuple[dict, _MultiDraft] | None:
    try:
        (base / "static_recipe.json").lstat()
        return None
    except FileNotFoundError:
        pass
    except OSError:
        return None
    try:
        record = _local_record(base / "tested_recipe.json", project_id)
        return record, _MultiDraft.model_validate(record["draft"])
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return None


def has_pending_multi_load(base: Path, project_id: str) -> bool:
    """Discover unsaved intent only, without checking geometry or results."""
    return _pending_multi_load(base, project_id) is not None


def has_saved_multi_load(base: Path, project_id: str) -> bool:
    """Discover local intent without preparing geometry or inspecting results."""
    try:
        _MultiDraft.model_validate(_saved_multi_load(base, project_id)["draft"])
        return True
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return False


def _revalidate(previous: dict, current: dict, thickness: float | None = None) -> dict:
    for key in ("project_id", "draft", "properties", "units", "frame", "fixed_dofs"):
        if current[key] != previous.get(key):
            raise ValueError(f"Recipe {key} changed. Review material and setup before a new trial.")
    before, after = previous["bindings"], current["bindings"]
    normal = before["fix"]["normal"]
    opposed = "load" in before and before["load"]["normal"] == [-x for x in normal]
    ends = all(face["axial_end"] for pair in (before, after) for face in pair.values())
    axis = normal.index(1 if 1 in normal else -1) if opposed and ends and "fix2" not in before else None
    shifts = {}
    changes = {}
    for role, face in after.items():
        old = before[role]
        shift = 0 if axis is None else round(face["bbox"][axis] - old["bbox"][axis], 7)
        shifts[role] = shift
        boxes = [face["bbox"], *face["boundary"]]
        expected = [[round(x + shift, 7) if i % 3 == axis else x for i, x in enumerate(box)]
                    for box in [old["bbox"], *old["boundary"]]]
        area = old["area_mm2"]
        if thickness is not None:
            bottom, top = old["bbox"][2::3]
            old_height = round(top, 6) - round(bottom, 6)
            for box in expected:
                for j in (2, 5):
                    if round(box[j], 6) == round(bottom, 6):
                        box[j] = round(box[j] + old_height - thickness, 7)
            area *= thickness / old_height
            changes[role] = dict(from_area_mm2=old["area_mm2"], to_area_mm2=face["area_mm2"],
                                 from_thickness_mm=old_height, to_thickness_mm=thickness)
        area_ok = area == face["area_mm2"] or thickness is not None and math.isclose(area, face["area_mm2"])
        if old["normal"] != face["normal"] or not area_ok or boxes != expected:
            raise ValueError(f"Topology: {role} normal, area or physical footprint changed. Review the face.")
    if all(shifts.values()) and sum(shifts.values()) != 0:
        raise ValueError("Topology: fix and load moved without an anchored end or midpoint.")
    if previous["inventory"] != current["inventory"]:
        raise ValueError("Topology: face inventory changed. Review fix and load before a new trial.")
    return {role: {"from": before[role]["id"], "to": face["id"], "axial_shift_mm": shifts[role],
                   **changes.get(role, {}),
                   "reason": ("Fixed top, verified thickness, scaled area and matching rectangular boundary."
                              if thickness is not None else "Unique selector, matching normal, area and boundary footprint.")}
            for role, face in after.items()}


def _area_gates(draft: _Draft) -> list[_Check]:
    metrics = [c.metric for c in draft.checks]
    scoped = metrics[-2:] == ["loaded_face_abs_uz_bound_mm", "peak_ip_mises_mpa"]
    if draft.local_hotspot and not scoped:
        raise ValueError("local_hotspot requires the loaded-face bound and IP stress pair.")
    areas = draft.checks[:-2 if scoped else -1]
    if (len(metrics) != len(set(metrics)) or any(not c.metric.endswith("_area_mm2") for c in areas)
            or not scoped and metrics[-1] != "max_displacement_mm"
            or any((c.metric == "peak_ip_mises_mpa") != (c.exclusion_mm is not None) for c in draft.checks)):
        raise ValueError("Use distinct area gates first, then max_displacement_mm or the loaded face bound "
                         "and IP stress pair with explicit stress exclusion_mm.")
    return areas


def _validated_solid(step: bytes):
    from io import BytesIO

    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TColStd import TColStd_SequenceOfAsciiString as Units
    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_SOLID
    from OCP.TopoDS import TopoDS_Iterator

    # Topology extraction supplies OCC volume but doesn't certify solid validity.
    reader = STEPControl_Reader()
    if reader.ReadStream("part.step", BytesIO(step)) != IFSelect_RetDone:
        raise ValueError("Cannot read STEP for solid validation.")
    lengths = Units()
    reader.FileUnits(lengths, Units(), Units())
    if reader.NbRootsForTransfer() != 1 or not reader.TransferRoots():
        raise ValueError("Require one transferable STEP root.")
    if lengths.Size() != 1 or lengths.Value(1).ToCString() != "millimetre" or reader.SystemLengthUnit() != 1:
        raise ValueError("Require unambiguous STEP millimetres.")
    shape = reader.OneShape()
    while shape.ShapeType() == TopAbs_COMPOUND and shape.NbChildren() == 1:
        shape = TopoDS_Iterator(shape).Value()
    if shape.ShapeType() != TopAbs_SOLID or not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("Require one valid STEP solid.")

    return shape


def _mass_check(stored: dict, parsed: dict, properties: dict, limit: float) -> dict:
    def volume(topology):
        return next(e for e in topology["entities"] if e["type"] == "solid").get("volume")

    measured, saved = volume(parsed), volume(stored)
    if saved != measured or type(saved) not in (int, float):
        raise ValueError("Mass requires matching solid volume.")
    return _volume_mass_check(measured, properties, limit)


def _volume_mass_check(measured: float, properties: dict, limit: float) -> dict:
    density = properties.get("density_kg_m3")
    if not all(type(v) in (int, float) and math.isfinite(v) and v > 0
               for v in (measured, density)):
        raise ValueError("Mass requires matching positive solid volume (mm³) and positive material density (kg/m³).")
    grams = measured * density / 1_000_000
    if not math.isfinite(grams) or grams <= 0:
        raise ValueError("Invalid computed mass in grams.")
    return dict(metric="mass_g", volume_mm3=measured, density_kg_m3=density,
                actual=grams, limit=limit, passed=grams <= limit)


def _generated_inputs(source: zipfile.ZipFile) -> tuple[bytes, bytes, bytes]:
    from aieng.package import DEFAULT_UNITS
    from aieng.validate import _schema_validator

    names = set(source.namelist())
    allowed = {_GENERATED, _TOPOLOGY, _SOURCE, _STEP, "geometry/source.py",
               "geometry/preview.stl", "geometry/preview.glb"}
    for member in source.infolist():
        name = member.filename
        if (name != member.orig_filename or "\\" in name or name.startswith("/")
                or set(name.rstrip("/").split("/")) & {"", ".", ".."}
                or not member.is_dir() and name not in allowed
                and (name.lower().startswith("geometry/") or name.lower().endswith((".step", ".stp")))
                or name.lower().startswith("simulation/") and not member.is_dir()
                or name.lower() == "manifest.json" and name != "manifest.json"):
            raise ValueError("Require unambiguous generated geometry without simulation history.")
    if len({n.lower() for n in names}) != len(source.infolist()) or not source.getinfo("geometry/source.py").file_size:
        raise ValueError("Require one workbench generated STEP and its CAD source.")
    if any(source.getinfo(n).file_size > 32 * 1024 * 1024 for n in
           names & {_GENERATED, _TOPOLOGY, _SOURCE, _STEP, "manifest.json", "state/last_edit_diff.json"}):
        raise ValueError("Generated geometry members must each fit in 32 MiB.")
    raw = source.read("manifest.json")
    manifest = json.loads(raw, object_pairs_hook=_unique)
    if not _schema_validator("manifest.schema.json").is_valid(manifest) or manifest["units"] != DEFAULT_UNITS:
        raise ValueError("Invalid generated package manifest or units.")
    resources = manifest["resources"]
    # Legacy edits index the normalized copy even after redo removes it.
    # New edits retire both the copy and its index, keeping the original STEP.
    imported = _SOURCE in names
    expected = [{"source": _SOURCE, "normalized": _STEP, "topology_map": _TOPOLOGY}] if imported else [{}]
    if imported and _STEP not in names:
        expected.append({"source": _SOURCE, "topology_map": _TOPOLOGY})
    if (resources.get("geometry") not in expected or resources.get("simulation") != {}
            or manifest.get("source_mode") != ("step" if imported else None)
            or _STEP in names and (not imported or source.read(_STEP) != source.read(_SOURCE))):
        raise ValueError("Ambiguous generated package manifest or STEP inputs.")
    return source.read(_GENERATED), source.read(_TOPOLOGY), raw


def _generated_topology(step: bytes, stored: dict) -> dict:
    # Reuse the importer's traversal on a stream, without its temporary STEP file.
    from aieng.geometry.backend import _build_entities_ocp

    # Generated CAD still stores part.volume using OCC default integration.
    entities = _build_entities_ocp(_validated_solid(step), legacy_volume=True)
    saved = stored["entities"]
    body, = [e for e in saved if e["type"] == "solid"]
    if (set(stored) != {"format_version", "entities"} or stored["format_version"] != "0.1.0"
            or body.get("assembly") or len({e["id"] for e in saved}) != len(saved)
            or any(not isinstance(e["id"], str) or not e["id"]
                   or e["type"] != "solid" and e["body_id"] != body["id"] for e in saved)):
        raise ValueError("Invalid generated single-body topology.")

    def number(x, digits=4):
        if type(x) not in (float, int) or not math.isfinite(x):
            raise ValueError("Invalid generated topology measurement.")
        return round(x, digits)

    def signature(entity):
        # CAD rounds dimensions and measures to four decimals and normals to six.
        # Its stabilized IDs (including adjacency references) are not OCC IDs.
        kind = entity["type"]
        key = (kind, tuple(number(x) for x in entity["bounding_box"]))
        if kind == "edge":
            return key
        area = number(entity["area"])
        if kind == "solid" and area > 0 and number(entity["volume"]) > 0:
            return (*key, entity["area"], entity["volume"])
        if kind == "face" and area > 0:
            return (*key, area, entity["surface_type"], tuple(number(x, 6) for x in entity.get("normal", [])))
        raise ValueError("Invalid generated topology entity.")

    if sorted(map(signature, saved)) != sorted(map(signature, entities)):
        raise ValueError("Generated topology differs from current STEP.")
    return {"format_version": "0.1.0", "entities": entities,
            "metadata": {"extraction_backend": "occ", "real_step_parsing": True, "source_geometry": _GENERATED}}


def _prepare(package: Path, project_id: str, draft: _Recipe, *, portable: bool = False,
             inspect_history: tuple[Path, int] | None = None) -> tuple[dict, dict, bytes, bytes, Callable[[dict], str]]:
    areas = _area_gates(draft) if isinstance(draft, _Draft) else []
    material = materials_bridge.get_material_details(draft.material)
    if material.get("status") != "ok":
        raise ValueError("Choose a material from aieng.list_materials.")
    generated = False
    with zipfile.ZipFile(package) as source:
        if isinstance(draft, _MultiDraft) and any(
            n.startswith("simulation/") and not n.endswith("/") for n in source.namelist()
        ):
            raise ValueError("Multi-load recipes require an isolated geometry-only project. Reimport STEP with OCC.")
        if portable:
            step, topo = _portable_geometry(source)
        elif isinstance(draft, _MultiDraft) and any(
            n.lower().replace("\\", "/").endswith(("generated.step", "geometry/source.py")) for n in source.namelist()
        ):
            generated = True
            step, topo, manifest = _generated_inputs(source)
            stored = json.loads(topo, object_pairs_hook=_unique)
            if "state/last_edit_diff.json" in source.namelist():
                edit = json.loads(source.read("state/last_edit_diff.json"), object_pairs_hook=_unique)
                if edit["to_geometry_id"] != compute_topology_hash(stored):
                    raise ValueError("Generated topology does not match the latest CAD edit.")
        else:
            topo = source.read(_TOPOLOGY)
            step = next((source.read(n) for n in simulation_runner.GEOMETRY_STEP_MEMBERS if n in source.namelist()), None)
    if not step:
        raise ValueError("Build or import STEP geometry before preview.")
    if declared_length_unit(step) != "millimetre":
        raise ValueError("STEP length units must be declared in millimetres. Check the export.")
    if generated:
        parsed = _generated_topology(step, stored)
        inputs = [hashlib.sha256(data).hexdigest() for data in (manifest, topo)]
        topo = json.dumps(parsed, sort_keys=True, allow_nan=False).encode()
        bound, inventory = _bind(parsed, draft)
    else:
        stored = json.loads(topo, object_pairs_hook=_unique if portable else None)
        parsed = _project_topology(step, stored)
        if portable and stored != parsed:
            raise ValueError("Stored topology differs from current OCC extraction.")
        bound, inventory = _bind(stored, draft)
        current, actual_inventory = _bind(parsed, draft)
        for role, face in bound.items():
            if any(face[k] != current[role][k] for k in ("area_mm2", "normal", "bbox", "boundary", "axial_end")):
                raise ValueError(f"Topology: {role} face does not match the current STEP. Reimport the part.")
        if inventory != actual_inventory:
            raise ValueError("Topology: face inventory does not match the current STEP.")
    record = {"version": 2, "project_id": project_id, "draft": draft.model_dump(exclude_none=True),
              "inventory": inventory, "bindings": bound, "units": "mm-N-MPa-tonne",
              "frame": "global", "fixed_dofs": [1, 2, 3],
              "properties": material["properties"]}
    if isinstance(draft, _Draft) and draft.local_hotspot:
        from .recipe_mesh import local_rules

        record["local_rules"] = local_rules(draft.mesh_size_mm)
        if draft.local_hotspot == "competing_peaks":
            from .recipe_hotspots import competition_rules

            record["local_rules"].update(competition_rules())
    record["intent_digest"] = _digest(record)
    evidence = []
    if isinstance(draft, _MultiDraft) and draft.max_mass_g is not None:
        if not generated:
            _validated_solid(step)
        evidence.append(_mass_check(stored, parsed, record["properties"], draft.max_mass_g))
    for check in areas:
        area = sum(f["area_mm2"] for role, f in bound.items() if role.startswith(check.metric.split("_")[0]))
        evidence.append({**check.model_dump(exclude_none=True), "actual": area, "passed": area >= check.limit})
        if area < check.limit:
            break
    geometry = hashlib.sha256(step).hexdigest()
    topology = hashlib.sha256(topo).hexdigest()

    def token_for(recipe):
        token = _digest({"recipe": recipe, "geometry": geometry, "topology": topology})
        return _digest({"preview": token, "generated_inputs": inputs}) if generated else token

    preview = {"draft": record["draft"], "bindings": bound, "checks": evidence, "solver_budget": 1,
               "stop": "First failed area gate, setup or solve failure, over 30000 elements, "
                       "mesh band other than reliable, missing result.",
               "token": token_for(record)}
    preview.update(properties=record["properties"], units=record["units"], frame=record["frame"],
                   fixed_dofs=record["fixed_dofs"], step_sha256=geometry)
    if generated:
        preview["binding_scope"] = _GENERATED_SCOPE
    if isinstance(draft, _MultiDraft):
        preview["scope"] = _MULTI_SCOPE
        if inspect_history:
            history = _mesh_history(*inspect_history, preview, record, token_for)
            if history:
                preview["mesh_sensitivity"] = history
    return preview, record, step, topo, token_for


def _solve(setup, draft: _Recipe, step: bytes, topo: bytes, intent: dict) -> dict:
    # Only current geometry enters the trial. Prior settings, decks and results stay out.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trial.aieng"
        with zipfile.ZipFile(path, "w") as clean:
            clean.writestr("geometry/generated.step", step)
            clean.writestr("geometry/topology_map.json", topo)
        from .recipe_deck import selectors

        fix, loads = selectors(intent["draft"], intent["bindings"])
        result = setup({"package_path": str(path), "material": draft.material, "fix": fix,
                        "load": loads if isinstance(draft, _MultiDraft) else loads[0]}, {})
        if result["status"] != "ok":
            raise ValueError(f"Static setup failed: {result.get('message')}")
        quadratic = "distance_mm" in intent or isinstance(draft, _MultiDraft)
        return simulation_runner.solve_package_static(path, mesh_size_mm=draft.mesh_size_mm, recipe_intent=intent,
                                                       allow_crash_retry=False, refinement_counts=(None, 30000),
                                                       element_order=2 if quadratic else None)


def _scoped_tools() -> dict:
    from aieng.simulation.scoped_measurements import measure_verified_static

    if not callable(measure_verified_static):
        raise ValueError("Missing scoped measurements or CalculiX.")
    return _solver_tools(simulation_runner._find_ccx())


def _solver_tools(command: list[str] | None) -> dict:
    import gmsh
    import OCP

    if not command:
        raise ValueError("Missing CalculiX.")
    return {"measurement_version": 1, "gmsh": gmsh.__version__, "occ": OCP.__version__,
            "command_digest": _digest({"argv": command}),
            "launcher_sha256": hashlib.sha256(Path(command[0]).read_bytes()).hexdigest()}


def _budget(base: Path, ceiling: int, scope: str = "scoped") -> dict:
    # Each slot is permanent, even after a crash. Never reuse a previous
    # slot if a reservation or audit write was interrupted.
    consumed = 0
    prefix = f"{scope}_attempt_"
    for path in base.iterdir():
        if path.name.startswith(prefix):
            consumed = max(consumed, int(path.name.removeprefix(prefix)))
    return {"total_solver_budget": ceiling, "consumed": consumed, "remaining": max(0, ceiling - consumed)}


def _reserve(base: Path, budget: dict, run_id: str, scope: str = "scoped") -> None:
    slot = budget["consumed"] + 1
    if slot > budget["total_solver_budget"]:
        raise ValueError(f"{scope.capitalize()} budget exhausted.")
    try:
        # Atomic exclusive creation arbitrates even across workbench processes.
        with (base / f"{scope}_attempt_{slot}").open("x", encoding="ascii") as out:
            budget.update(consumed=slot, remaining=budget["remaining"] - 1)
            out.write(run_id)
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError:
        budget.update(_budget(base, budget["total_solver_budget"], scope))
        raise ValueError(f"Another {scope} attempt consumed this slot. Preview again.") from None


def _require_unbudgeted(base: Path) -> None:
    if _budget(base, 0, "multi_load")["consumed"]:
        raise ValueError("Multi-load allowance active. Preview again with authorized total_solver_budget.")


def _budget_token(token: str, tools: dict, budget: dict) -> str:
    return _digest({"preview": token, "tools": tools, "budget": budget})


def _local_decision(rows, rules):
    """Empirical three-mesh ranges, including the seed. No assumed symmetries."""
    verdict = dict(displacement="insufficient", stress="insufficient", drift="insufficient")
    if len(rows) != 3:
        return verdict
    for metric in ("displacement", "stress"):
        values = [row[metric] for row in rows]
        if min(values) > 0:
            span = (max(values) - min(values)) / values[-1]
            verdict[metric + "_relative_span"] = span
            verdict[metric] = "stable" if span <= rules[metric + "_relative_span"] else "unstable"
    drift = max(math.dist(a["peak_mm"], b["peak_mm"]) for a, b in combinations(rows, 2))
    verdict.update(max_peak_drift_mm=drift, drift="stable" if drift <= rules["max_peak_drift_mm"] else "unstable")
    return verdict


def _study(setup, draft, step, topo, intent, preview):
    evidence = intent["evidence"]
    rows = []
    rules = preview.get("local_rules")
    if rules:
        intent["local"] = {"rules": rules}
        evidence.update(levels=[], sensitivity=_local_decision(rows, rules))
    for level in range(preview["solver_budget"]):
        if rules:
            intent["local"]["level"] = level
            current = dict(level=level, solver_calls=0, target_mm=rules["targets_mm"][level])
            evidence["levels"].append(current)
            intent["evidence"] = current
        else:
            current = evidence
        started = time.monotonic()
        try:
            solve = _solve(setup, draft, step, topo, intent)
            if solve.get("solver_executed"):
                current["solver_calls"] = 1
        finally:
            if rules:
                current["elapsed_s"] = time.monotonic() - started
                evidence["solver_calls"] += current["solver_calls"]
        accuracy = solve.get("mesh_accuracy") or {}
        preview.update(mesh_accuracy=accuracy, warnings=solve.get("warnings", []))
        if not solve.get("solver_executed") or solve["status"] != "success":
            kind = solve.get("failure_kind")
            if kind in ("solver_reported_error", "solver_crash_undiagnosed"):
                # The runner's bounded error excerpt may include a local path.
                diagnosis = [line for line in solve.get("solver_diagnosis") or []
                             if "/" not in line and "\\" not in line]
                evidence.update(failure_kind=kind, solver_diagnosis=diagnosis)
                if rules:
                    current.update(failure_kind=kind, solver_diagnosis=diagnosis)
            raise ValueError(solve.get("error") or solve["status"])
        if accuracy.get("band") != "reliable":
            raise ValueError("Check mesh evidence before retrying.")
        if isinstance(draft, _MultiDraft):
            for i, load in enumerate(draft.loads, 1):
                role = f"load_{i:03d}"
                sample = current["loads"][role]
                value = sample["sampled_max"]
                if (sample["component"] != load.component or sample["face_ids"] != [intent["bindings"][role]["id"]]
                        or not math.isfinite(value) or value < 0):
                    raise ValueError(f"Invalid displacement evidence for {role}")
                preview["checks"].append(dict(metric="max_abs_nodal_displacement_mm", target=role,
                                              component=load.component, limit=load.limit_mm, actual=value,
                                              passed=value <= load.limit_mm))
            return
        if "distance_mm" in intent:
            values = [current["displacement"]["bernstein_upper_bound"], current["stress"]["sampled_max"]]
        else:
            values = [solve["metrics"].get("max_displacement")]
        for check, value in zip(draft.checks[-len(values):], values):
            if value is None or not math.isfinite(value) or value < 0:
                raise ValueError(f"Invalid evidence for {check.metric}")
            item = {**check.model_dump(exclude_none=True), "actual": value, "passed": value <= check.limit}
            if rules:
                item["level"] = level
            preview["checks"].append(item)
        if rules:
            peak = current["stress"]["sampled_location_mm"]
            if len(peak) != 3 or not all(map(math.isfinite, peak)) or min(values) <= 0:
                raise ValueError("Invalid local sensitivity evidence.")
            if draft.local_hotspot == "competing_peaks":
                if not current["competitors_covered"]:
                    raise ValueError("Competing stress outside the selected cores. Review hotspot coverage.")
                if level == 2:
                    from .recipe_hotspots import fixed_profiles, localization, summarize

                    evidence["hotspot_trends"] = summarize(evidence["levels"], rules, draft.checks[-1].limit)
                    fields = intent["local"]["_site_fields"]
                    evidence["peak_localization"] = localization(evidence["levels"], fields, rules)
                    evidence["fixed_profiles"] = fixed_profiles(fields, rules)
            elif level == 0:
                intent["local"]["center_mm"] = peak
            elif math.dist(peak, intent["local"]["center_mm"]) > rules["core_radius_mm"]:
                evidence["sensitivity"]["drift"] = "unstable"
                raise ValueError("Peak left the refined core. Stop; local sensitivity unresolved.")
            rows.append(dict(displacement=values[0], stress=values[1], peak_mm=peak))
            evidence["sensitivity"] = _local_decision(rows, rules)


_GENERATED_SCOPE = "Isolated OCC generated STEP; face IDs are not live project pointers."
_MULTI_SCOPE = "One simultaneous solve. Maximum absolute global nodal samples per loaded face, not continuous bounds."
_SAVE_EVENT = dict(action="save", intervention=None, status="saved", solver_calls=0, evidence={"solver_calls": 0})


_HISTORY_LIMIT = 1024 * 1024


def _history_tail(log: Path, count: int | None = 3) -> list[bytes]:
    if log.is_symlink() or not log.is_file():
        return []
    limit = _HISTORY_LIMIT
    with log.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or not data.endswith(b"\n"):
        return []
    if count is None:
        return data[:-1].split(b"\n")
    return data[:-1].rsplit(b"\n", count)[-count:]


def _inspect_history(base: Path, event: dict, history: dict) -> dict:
    evidence = event["evidence"]
    if "retained_results" not in evidence:
        return history
    previous = history[f"previous_{event['action']}"]
    check = _field_check(base, event, inspection=True)
    if check["status"] == "matched":
        previous["equilibrium"] = {k: evidence[k] for k in _Equilibrium.model_fields}
        previous["sampled_peaks"] = _sampled_peaks(event)
        check["message"] += " Not evidence of mesh convergence."
    else:
        del previous["checks"], previous["passed"]
        check["message"] += " Historical measurements and verdict withheld."
    run = evidence.get("run_id")
    if isinstance(run, str) and re.fullmatch("[0-9a-f]{32}", run):
        previous["run_id"] = run
    previous["field_check"] = check
    return history


def _previous_trial(settings, log: Path, preview: dict, record: dict, saved: dict,
                    trial_preview: dict | None, *, inspection: bool) -> dict | None:
    try:
        lines = _history_tail(log)
        if not lines:
            return None
        event = json.loads(lines[-1].decode(), object_pairs_hook=_unique)
        if event["action"] == "replay":
            if (trial_preview is not None and "replay_thickness_mm" not in preview
                    and event["step_sha256"] != preview["step_sha256"]):
                trial, replay, _, later = _history_pair(log)
                saved = _saved_multi_load(log.parent, record["project_id"])
                if (not later and trial["step_sha256"] == preview["step_sha256"]
                        and _rollback_reference(settings, trial, replay, trial_preview, record, saved)):
                    event = trial
                    history = {"previous_trial": dict(status="historical_unverified",
                                                      checks=trial["checks"], passed=trial["passed"])}
                else:
                    return None
            else:
                history = _checked_replay(settings, event, preview, record, saved)
        elif trial_preview is not None and len(lines) >= 2 and _digest(event) == _digest(_SAVE_EVENT):
            event = json.loads(lines[-2].decode(), object_pairs_hook=_unique)
            history = _checked_history(event, "trial", trial_preview, record)
        else:
            return None
        return _inspect_history(log.parent, event, history) if inspection and history else history
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError,
            StopIteration, AttributeError, IndexError):
        return None


_Vector = Annotated[list[float], Field(min_length=3, max_length=3)]


class _NodalBalance(_Input):
    status: Literal["balanced"]
    applied_n: _Vector
    reaction_n: _Vector
    supports_n: dict[str, _Vector]
    residual_n: float
    tolerance_n: float
    moment_origin_mm: _Vector
    applied_moment_n_mm: _Vector
    reaction_moment_n_mm: _Vector
    moment_residual_n_mm: float
    moment_tolerance_n_mm: float


class _Equilibrium(_Input):
    model_config = ConfigDict(extra="ignore")
    resultant_n: _Vector
    reaction_n: _Vector
    residual_n: float
    balance_tolerance_n: float
    nodal_balance: _NodalBalance


class _HistoryMeshError(ValueError):
    code = "inconsistent_recipe_mesh"


class _HistoryBalanceError(ValueError):
    code = "inconsistent_recipe_balance"


class _InsufficientBalance(_HistoryBalanceError):
    code = "insufficient_recipe_balance"


def _check_equilibrium(evidence: dict, record: dict) -> None:
    from .recipe_deck import _direction

    try:
        aggregate = _Equilibrium.model_validate(evidence)
    except ValidationError as exc:
        raise _HistoryBalanceError("missing or malformed equilibrium evidence") from exc
    nodal = aggregate.nodal_balance
    loads = record["draft"]["loads"]
    total = sum(load["force_n"] for load in loads)
    forces = [[v * load["force_n"] for v in _direction(load)] for load in loads]
    for axis, terms in enumerate(zip(*forces)):
        # verify_deck accepts rounding per load, even when opposing loads cancel.
        rounding = math.fsum(map(abs, terms)) * 1e-7
        if any(abs(vec[axis] - math.fsum(terms)) > rounding
               for vec in (aggregate.resultant_n, nodal.applied_n)):
            raise _HistoryBalanceError("resultant differs from intended loads")
    if nodal.supports_n != {"BC_001": nodal.reaction_n}:
        raise _HistoryBalanceError("support sum differs from nodal reaction")

    def check(label, applied, reaction, reported, tolerance):
        residual = math.dist(reaction, [-v for v in applied])
        if residual > tolerance or not math.isclose(reported, residual, rel_tol=1e-12):
            raise _HistoryBalanceError(f"{label} residual inconsistent or out of tolerance")
        return residual

    if aggregate.balance_tolerance_n != total * 1e-5:
        raise _HistoryBalanceError("incorrect aggregate force tolerance")
    check("aggregate force", aggregate.resultant_n, aggregate.reaction_n,
          aggregate.residual_n, aggregate.balance_tolerance_n)
    if not 0 < nodal.tolerance_n <= total * (1 + 1e-7) * 0.001:
        raise _HistoryBalanceError("incorrect nodal force tolerance")
    check("nodal force", nodal.applied_n, nodal.reaction_n, nodal.residual_n, nodal.tolerance_n)

    if not simulation_runner._within_bbox(nodal.moment_origin_mm, record["bindings"]["fix"]["bbox"], 1e-4):
        raise _HistoryBalanceError("moment origin outside fixed face")
    applied, reaction = nodal.applied_moment_n_mm, nodal.reaction_moment_n_mm
    residual = check("nodal moment", applied, reaction,
                     nodal.moment_residual_n_mm, nodal.moment_tolerance_n_mm)
    # force_balance._moment sums absolute nodal terms before cancellation.
    # By the triangle inequality their sum is at least the L1 norm of the totals.
    sufficient = 0.001 * math.hypot(*applied) + 1e-5 * math.fsum(map(abs, reaction))
    if nodal.moment_tolerance_n_mm < sufficient and not math.isclose(
            nodal.moment_tolerance_n_mm, sufficient, rel_tol=1e-12):
        raise _HistoryBalanceError("recorded moment tolerance below its minimum")
    if residual > sufficient:
        raise _InsufficientBalance("insufficient historical evidence: moment residual depends on "
                                   "an unrecorded nodal rounding allowance")


def _final_jacobians(mesh: dict, action: str) -> tuple[dict, dict]:
    # Netgen copies its final measurements into jacobian. Curvature and initial_* can precede repair.
    jac = mesh.get("jacobian", {})
    error = f"Invalid historical {action} final Jacobian. Check the original mesh."
    if not isinstance(jac, dict):
        raise _HistoryMeshError(error)
    retry = jac.get("netgen_retry", {})
    if "netgen_retry" in jac:
        required = {"element_count", "inverted_element_count", "min_scaled_jacobian"}
        if (not isinstance(retry, dict) or retry.get("status") != "positive" or "error" in retry
                or not required.issubset(retry) or not required.issubset(jac)):
            raise _HistoryMeshError(error)
    elif isinstance(jac.get("curvature_retry"), dict) and jac["curvature_retry"].get("status") == "inverted":
        raise _HistoryMeshError(error)
    for source in (jac, retry):
        inverted = source.get("inverted_element_count", 0)
        if type(inverted) is not int or inverted != 0:
            raise _HistoryMeshError(error)
        if "min_scaled_jacobian" in source:
            minimum = source["min_scaled_jacobian"]
            if (type(minimum) not in (int, float) or not 0 < minimum < math.inf
                    or minimum != jac.get("min_scaled_jacobian", minimum)):
                raise _HistoryMeshError(error)
    return jac, retry


def _checked_history(event: dict, action: str, preview: dict, record: dict, *,
                     mesh_row: dict | None = None) -> dict | None:
    evidence = event["evidence"]
    samples = evidence["loads"]
    loads = record["draft"]["loads"]
    if (len(samples) != len(loads) or type(evidence["solver_calls"]) is not int
            or evidence["solver_calls"] != 1 or event["mesh_accuracy"]["band"] != "reliable"
            or evidence["deck_verified"] is not True or evidence["units"] != record["units"]
            or evidence["frame"] != record["frame"]):
        return None
    # Older records omit counts. Every recorded count must describe this run's mesh.
    mesh = event["mesh_accuracy"]
    counts = set()
    for source in (mesh, *_final_jacobians(mesh, action), evidence, *samples.values()):
        if not isinstance(source, dict):
            return None
        if "element_count" in source:
            count = source["element_count"]
            if type(count) is not int or not 1 <= count <= 30000:
                raise _HistoryMeshError(f"Invalid historical {action} element count. Check the original mesh.")
            counts.add(count)
    if len(counts) > 1:
        raise _HistoryMeshError(
            f"Historical {action} element counts disagree. Match the mesh and results before comparing."
        )
    checks = list(preview["checks"])
    deck = samples["load_001"]["deck_sha256"]
    if not isinstance(deck, str) or len(deck) != 64 or len(bytes.fromhex(deck)) != 32:
        return None
    for i, load in enumerate(loads, 1):
        role = f"load_{i:03d}"
        sample = samples[role]
        value = sample["sampled_max"]
        if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                or sample["target"] != role or sample["component"] != load["component"]
                or sample["face_ids"] != [record["bindings"][role]["id"]]
                or sample["deck_sha256"] != deck or sample["frame"] != "global"
                or sample["load_case"] != "static:step=1,time=1"
                or sample["unit"] != "mm" or sample["reduction"] != "max_abs"
                or sample["sampling"] != "nodes"):
            return None
        checks.append(dict(metric="max_abs_nodal_displacement_mm", target=role,
                           component=load["component"], limit=load["limit_mm"],
                           actual=value, passed=value <= load["limit_mm"]))
    passed = all(check["passed"] for check in checks)
    expected = dict(preview, action=action, intervention=None, status="completed",
                    solver_calls=1, checks=checks, passed=passed,
                    evidence=evidence, warnings=event["warnings"], mesh_accuracy=event["mesh_accuracy"])
    if action == "trial":
        expected["tested_token"] = _digest(record)
    if "budget" in evidence:
        # The token covered the pre-launch count, not the final audit snapshot.
        after = evidence["budget"]
        used, ceiling = after["consumed"], after["total_solver_budget"]
        if (type(used) is not int or type(ceiling) is not int or not 1 <= used <= ceiling
                or _digest(after) != _digest(dict(total_solver_budget=ceiling, consumed=used,
                                                  remaining=ceiling - used))):
            return None
        before = dict(after, consumed=used - 1, remaining=ceiling - used + 1)
        expected.update(tools=event["tools"], budget=after)
        if "token" in preview:
            expected["token"] = _budget_token(preview["token"], event["tools"], before)
    if action == "trial" and "token" not in preview:
        # A STEP hash match does not establish the original preview inputs.
        expected["token"] = event["token"]
    if _digest(event) != _digest(expected):
        return None
    try:
        _check_equilibrium(evidence, record)
    except _HistoryBalanceError as exc:
        raise type(exc)(f"Historical {action}: {exc}.") from exc
    if mesh_row is not None:
        mesh_row.update(deck_sha256=deck.lower(), warnings=_recorded_warnings(event["warnings"]))
        if counts:
            mesh_row["element_count"] = next(iter(counts))
        element = mesh.get("element_type")
        if isinstance(element, str) and simulation_runner._element_corner_count(element):
            mesh_row["element_type"] = element.upper()
    return {f"previous_{action}": {"status": "historical_unverified", "checks": checks, "passed": passed}}


class _TrialTools(_Input):
    measurement_version: int = Field(ge=1)
    gmsh: str = Field(min_length=1)
    occ: str = Field(min_length=1)
    command_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    launcher_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _matches_slot(base: Path, used: int, evidence: dict, run_ids: set[str]) -> bool:
    slot = base / f"multi_load_attempt_{used}"
    run_id = evidence["run_id"]
    if (not isinstance(run_id, str) or len(run_id) != 32 or UUID(hex=run_id).hex != run_id
            or run_id in run_ids or not _snapshot_path_ok(slot, 32) or slot.read_bytes() != run_id.encode("ascii")):
        return False
    run_ids.add(run_id)
    return True


def _mesh_attempts(base: Path, slots: int, preview: dict, record: dict, token_for, events: list[dict],
                   measured: list[dict], pair: tuple[dict, dict] | None = None) -> list[dict] | None:
    run_ids = set()
    used = slots - sum(event["solver_calls"] for event in events)
    tools = _TrialTools.model_validate(events[0]["tools"]).model_dump()
    if pair:
        if pair[1]["budget"]["consumed"] != used:
            return None
        for event in pair:
            if ("failure_kind" in event["evidence"] or _digest(event["tools"]) != _digest(tools)
                    or not _matches_slot(base, event["budget"]["consumed"], event["evidence"], run_ids)):
                return None
    attempts = []
    for event in events:
        size = event["draft"]["mesh_size_mm"]
        calls = event["solver_calls"]
        evidence = event["evidence"]
        budget = evidence["budget"]
        ceiling = budget["total_solver_budget"]
        if (type(size) is not float or not math.isfinite(size) or size < 1
                or (pair and size == record["draft"]["mesh_size_mm"])
                or type(calls) is not int or calls not in (0, 1)
                or type(ceiling) is not int or not 0 <= used < ceiling
                or _digest(tools) != _digest(event["tools"])):
            return None
        before = dict(total_solver_budget=ceiling, consumed=used, remaining=ceiling - used)
        used += calls
        if budget["consumed"] != used:
            return None
        if calls and not _matches_slot(base, used, evidence, run_ids):
            return None

        draft = dict(record["draft"], mesh_size_mm=size)
        candidate = dict(record, draft=draft)
        del candidate["intent_digest"]
        candidate["intent_digest"] = _digest(candidate)
        trial = dict(preview, draft=draft, token=token_for(candidate))
        row = dict(mesh_size_mm=size, solver_calls=calls)
        if event["status"] == "completed":
            checked = _checked_history(event, "trial", trial, candidate, mesh_row=row)
            if not checked or "failure_kind" in evidence:
                return None
            row.update(checked["previous_trial"], outcome="completed")
            # Different targets can produce the same deck, but not conflicting readings.
            for prior in measured:
                if prior["deck_sha256"] == row["deck_sha256"] and any(
                    prior[key] != row[key] for key in ("checks", "element_count", "element_type")
                    if key in prior and key in row
                ):
                    return None
            measured.append(row)
        elif event["status"] == "blocked":
            after = dict(total_solver_budget=ceiling, consumed=used, remaining=ceiling - used)
            expected = dict(trial, action="trial", status="blocked", intervention=event["message"],
                            message=event["message"], solver_calls=calls, tools=tools, budget=after,
                            token=_budget_token(trial["token"], tools, before),
                            evidence=dict(evidence, budget=after, solver_calls=calls))
            if "mesh_accuracy" in event:
                expected.update(mesh_accuracy=event["mesh_accuracy"], warnings=event["warnings"])
            if (_digest(event) != _digest(expected) or not isinstance(event["message"], str)
                    or "loads" in evidence
                    or evidence.get("deck_verified", False) is not bool(calls)
                    or (not calls and (evidence.get("reaction_n") is not None
                                       or {"run_id", "failure_kind", "nodal_balance"} & evidence.keys()))):
                return None
            row["outcome"] = "failed_after_launch" if calls else "blocked_before_solve"
        else:
            return None
        attempts.append(row)
    return attempts


def _mesh_history(base: Path, slots: int, preview: dict, record: dict, token_for) -> dict | None:
    """Rebuild the recent trial previews changing only mesh target. Never skip a suspect row."""
    measured = []
    try:
        lines = _history_tail(base / "recipe_runs.jsonl", count=None)
        events = []
        for line in reversed(lines):
            event = json.loads(line.decode(), object_pairs_hook=_unique)
            # Keep the original three-row validation window intact. Extend it only
            # through contiguous trials; never search past a setup change.
            if len(events) >= 3 and (
                event["action"] != "trial" or event["step_sha256"] != preview["step_sha256"]
                or dict(event["draft"], mesh_size_mm=record["draft"]["mesh_size_mm"]) != record["draft"]
                or event["tools"] != events[0]["tools"]
            ):
                break
            events.append(event)
        events.reverse()
        attempts = _mesh_attempts(base, slots, preview, record, token_for, events, measured)
        if not attempts:
            return None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        return None
    if len({row["mesh_size_mm"] for row in measured}) < 2:
        return None
    crossings = [checks[0]["target"] for checks in zip(*(row["checks"] for row in measured))
                 if "target" in checks[0] and len({check["passed"] for check in checks}) > 1]
    return dict(status="historical_unverified", attempts=attempts, limit_crossings=crossings,
                earlier_events_excluded=len(lines) > len(events),
                verdict_flip=len({row["passed"] for row in measured}) > 1,
                scope="Recent local trials only. Mesh targets and nodal samples, not convergence or approval.")


def _replay_preview(preview: dict, previous: dict, record: dict, thickness: float | None) -> dict:
    preview = dict(preview, revalidation=_revalidate(previous, record, thickness))
    if thickness is not None:
        preview["replay_thickness_mm"] = thickness
        preview["token"] = _digest({"preview": preview["token"], "replay_thickness_mm": thickness})
    preview["token"] = _digest({"approved": previous["intent_digest"], "current": preview["token"]})
    return preview


def _review_ratio(value: Fraction, threshold: int = 1) -> str:
    # Never round a load multiplier up, even just below 1 or outside float range.
    context = Context(prec=6, rounding=ROUND_DOWN)
    lower = context.divide(Decimal(value.numerator), Decimal(value.denominator))
    if lower == threshold and context.flags[Inexact]:
        return f">{threshold}"
    return ("≈" if context.flags[Inexact] else "") + str(lower)


def _displacement_summary(checks: list[dict]) -> str:
    # Compare recorded decimal values exactly so display precision cannot decide ties.
    ratios = [Fraction(str(c["actual"])) / Fraction(str(c["limit"])) for c in checks]
    peak = max(ratios)
    if not peak:
        return "All readings zero. No governing face. Multiplier unbounded by these readings alone."
    faces = ", ".join(c["target"] for c, ratio in zip(checks, ratios) if ratio == peak)
    multiplier = _review_ratio(1 / peak)
    return f"Governing: {faces} at {_review_ratio(100 * peak, 100)}% utilization. Multiplier: {multiplier}×."


def _snapshot_path_ok(path: Path, limit: int | None = None) -> bool:
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if limit is None:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit


def _snapshot_steps(settings, project_id: str, digest: str) -> Iterator[tuple[Path, str, bytes]]:
    manifest = snapshots._manifest_path(settings, project_id)
    try:
        if (not _snapshot_path_ok(manifest.parent.parent) or not _snapshot_path_ok(manifest.parent)
                or not _snapshot_path_ok(manifest, 1024 * 1024)):
            return
        rows = snapshots._read_manifest(manifest)
    except OSError:
        return
    for row in reversed(rows[-snapshots._MAX_SNAPSHOTS:]):
        sid = row.get("snapshot_id")
        if not isinstance(sid, str) or not sid.isascii() or not snapshots._SNAPSHOT_ID_RE.fullmatch(sid):
            continue
        path = manifest.parent / f"{sid}.aieng"
        match = _matching_step(path, digest, "snapshot")
        if match:
            yield path, *match


def _matching_step(path: Path, digest: str, kind: Literal["snapshot", "previous_import"]) -> tuple[str, bytes] | None:
    try:
        if not _snapshot_path_ok(path, 64 * 1024 * 1024):
            return None
        with zipfile.ZipFile(path) as source:
            names = source.namelist()
            if (len(set(n.lower() for n in names)) != len(names)
                    or any(m.filename != m.orig_filename or stat.S_ISLNK(m.external_attr >> 16)
                           or "\\" in m.filename or set(m.filename.rstrip("/").split("/")) & {"", ".", ".."}
                           for m in source.infolist())):
                return None
            # Never fall back to an embedded import in an edited package.
            if any(n.lower().endswith(("generated.step", "geometry/source.py")) for n in names):
                member = _GENERATED
            else:
                member = next(n for n in simulation_runner.GEOMETRY_STEP_MEMBERS if n in names)
            if kind == "previous_import":
                if (member != _STEP or _SOURCE not in names
                        or any(":" in n or any(part.endswith((" ", ".")) for part in n.split("/"))
                               or (n.lower().startswith("geometry/") and not n.endswith("/")
                                   and n not in {_STEP, _SOURCE, _TOPOLOGY}) for n in names)):
                    return None
                manifest = source.getinfo("manifest.json")
                if (manifest.file_size > 1024 * 1024
                        or manifest.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    return None
                data = json.loads(source.read(manifest), object_pairs_hook=_unique)
                geometry = data["resources"]["geometry"]
                if (data["source_mode"] != "step" or geometry["normalized"] != _STEP
                        or geometry["source"] != _SOURCE):
                    return None
            info = source.getinfo(member)
            if (info.file_size > 32 * 1024 * 1024
                    or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                return None
            step = source.read(info)
        if hashlib.sha256(step).hexdigest() == digest:
            return member, step
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile, zlib.error, EOFError,
            StopIteration, TypeError, OverflowError):
        return None
    return None


def _previous_import(settings, project_id: str, digest: str) -> tuple[str, bytes] | None:
    metadata = metadata_path(settings, project_id)
    base = metadata.parent
    try:
        if not _snapshot_path_ok(base) or not _snapshot_path_ok(metadata, 1024 * 1024):
            return None
        project = json.loads(metadata.read_bytes(), object_pairs_hook=_unique)
        ref = project["previous_aieng_file"]
        if (project["id"] != project_id or not isinstance(ref, str)
                or not re.fullmatch(r'packages/[^/\\:\x00-\x1f<>?"*|]+\.aieng', ref)):
            return None
        path = base / ref
        if (path.is_reserved() or not _snapshot_path_ok(path.parent)
                or not _snapshot_path_ok(path, 64 * 1024 * 1024)
                or str(path.resolve(strict=True)) != str(base.resolve(strict=True) / ref)):
            return None
        return _matching_step(path, digest, "previous_import")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def _checked_replay(settings, event: dict, preview: dict, record: dict, saved: dict,
                    mesh_row: dict | None = None) -> dict | None:
    if "binding_scope" in preview or event.get("binding_scope") != _GENERATED_SCOPE:
        return _checked_history(event, "replay", preview, record, mesh_row=mesh_row)

    # Reimport drops the generated manifest and topology covered by the replay token.
    # Recover those inputs only for history; never change the live preview or its token.
    pid = record["project_id"]
    draft = _MultiDraft.model_validate(record["draft"])
    for path, member, _ in _snapshot_steps(settings, pid, preview["step_sha256"]):
        if member != _GENERATED:
            continue
        try:
            generated, original, *_ = _prepare(path, pid, draft)
            historical = _replay_preview(generated, saved, original, preview.get("replay_thickness_mm"))
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError, RuntimeError,
                zipfile.BadZipFile, zlib.error, EOFError, IndexError, AttributeError, ZeroDivisionError, StopIteration):
            continue
        expected = dict(preview, binding_scope=_GENERATED_SCOPE, token=historical["token"])
        if _digest(original) == _digest(record) and _digest(historical) == _digest(expected):
            result = _checked_history(event, "replay", historical, record, mesh_row=mesh_row)
            if result:
                return result
    return None


def _solid_volume(step: bytes, recorded: float | None = None) -> tuple[float, float]:
    """Return adaptive volume for comparison and exact evidence for record verification."""
    from aieng.geometry.backend import _build_entities_ocp

    solid = _validated_solid(step)
    entities = _build_entities_ocp(solid)
    volume, = [e["volume"] for e in entities if e["type"] == "solid"]
    evidence = volume
    if recorded is not None and recorded != volume:
        legacy = _build_entities_ocp(solid, legacy_volume=True)
        old, = [e.get("volume") for e in legacy if e["type"] == "solid"]
        if old == recorded:
            evidence = old
    if not math.isfinite(volume) or volume <= 0:
        raise ValueError("Invalid STEP solid volume.")
    return volume, evidence


def _baseline_geometry(settings, project_id: str, trial: dict, current_step: bytes, checks: list) -> dict:
    digest = trial["step_sha256"]
    match = next(_snapshot_steps(settings, project_id, digest), None)
    if match:
        return _volume_comparison(*match, current_step, checks, "trial", trial["checks"])
    previous = _previous_import(settings, project_id, digest)
    if previous:
        return _volume_comparison(None, *previous, current_step, checks, "trial", trial["checks"])
    return dict(status="unverified", message="Baseline geometry unverified: no readable retained snapshot "
                "or previous import with an active STEP matching the trial SHA-256.")


def _volume_comparison(path: Path | None, member: str, step: bytes, current_step: bytes, checks: list,
                       action: str, recorded_checks: list) -> dict:
    reference = dict(snapshot_id=path.stem) if path else dict(source="previous_import")
    label = f"`{path.stem}`" if path else "the previous import"
    try:
        recorded = recorded_checks[0].get("volume_mm3") if recorded_checks else None
        measured, evidence = _solid_volume(step, recorded)
        latest, _ = _solid_volume(current_step)
    except Exception:
        return dict(status="unverified", **reference, member=member,
                    message=f"Baseline STEP hash matched {label}, but solid volumes remain unverified. "
                            "Check both STEP solids and units.")
    delta = round(latest - measured, 4)
    current_volume = "replay_volume_mm3" if action == "trial" else "trial_volume_mm3"
    source = "active STEP" if action == "trial" else "snapshot STEP"
    description = f"{label} {source}" if path else "active STEP from the previous import"
    note = ""
    if evidence != measured or (checks and checks[0].get("volume_mm3", latest) != latest):
        note = " Changes use adaptive STEP volumes, not the historical mass readings."
    return dict(status="matched", **reference, member=member, volume_mm3=measured,
                **({"recorded_volume_mm3": evidence} if evidence != measured else {}),
                volume_change_mm3=delta, **{current_volume: latest},
                message=f"Baseline geometry: {description} matches the {action} SHA-256. "
                        f"Solid volume: {measured} → {latest} mm³ ({delta:+} mm³).{note}")


_WARNING_LABELS = ("mesh revision missing", "load mapping fallback", "BC mapping fallback",
                   "material rename", "unclassified")


def _warning_counts(warnings: list) -> dict[str, int]:
    # Match deck_generator messages without displaying identifiers or free text.
    counts = dict.fromkeys(_WARNING_LABELS, 0)
    for warning in warnings:
        message = warning.strip() if isinstance(warning, str) else ""
        if message.startswith("The mesh records no geometry revision,"):
            counts["mesh revision missing"] += 1
        elif message.startswith("Load '") and message.endswith("has no CAE mapping; falling back to parsed loads."):
            counts["load mapping fallback"] += 1
        elif message.startswith("BC '") and message.endswith(
                "has no CAE mapping; falling back to parsed boundary conditions."):
            counts["BC mapping fallback"] += 1
        elif message.startswith("Renaming setup material '") and message.endswith(
                "so it matches the *SOLID SECTION reference in the source deck."):
            counts["material rename"] += 1
        else:
            counts["unclassified"] += 1
    return counts


def _warning_summary(counts: dict) -> str:
    return ", ".join(f"{label} ({counts[label]})" for label in _WARNING_LABELS if counts[label]) or "none recorded"


def _recorded_warnings(warnings: object) -> str:
    return _warning_summary(_warning_counts(warnings)) if isinstance(warnings, list) else "unknown (invalid record)"


def _result_dir(base: Path, evidence: dict) -> Path:
    run = evidence["run_id"]
    if not re.fullmatch("[0-9a-f]{32}", run) or not _snapshot_path_ok(base):
        raise ValueError("Invalid project or result identifier")
    return base / f"recipe-results-{run}"


def _result_bytes(path: Path, name: str) -> bytes:
    limit = _RESULT_LIMITS[name]
    if not _snapshot_path_ok(path, limit):
        raise ValueError("Unsafe or oversized result file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("Empty or oversized result file")
    return data


def _manifest(files: dict, step: str) -> dict:
    return dict(step_sha256=step, files={
        name: dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest()) for name, data in files.items()
    })


def _retain_results(base: Path, evidence: dict, step: str, deck: str, frd: Path, dat: Path) -> None:
    try:
        # Store the exact UTF-8 input to the sample digest, not platform-dependent newlines.
        files = {"aieng_run.inp": deck.encode(), "aieng_run.frd": _result_bytes(frd, "aieng_run.frd"),
                 "aieng_run.dat": _result_bytes(dat, "aieng_run.dat")}
        if not 0 < len(files["aieng_run.inp"]) <= _RESULT_LIMITS["aieng_run.inp"]:
            raise ValueError("Invalid deck size")
        folder = _result_dir(base, evidence)
        folder.mkdir(mode=0o700)
        for name, data in files.items():
            with (folder / name).open("xb") as out:
                out.write(data)
        evidence["retained_results"] = _manifest(files, step)
    except (OSError, ValueError) as exc:
        raise ValueError("Could not retain recipe results. Check project storage and result size limits.") from exc


def _remeasure(files: dict, record: dict, *, portable: bool) -> tuple[dict, dict]:
    from .recipe_deck import read_results, retained_resultant

    deck = files["aieng_run.inp"].decode()
    if portable:
        # Match parse_mesh header normalization before it expands unbounded ranges.
        for line in deck.splitlines():
            if line.lstrip().startswith("*"):
                keyword, *params = line.strip().replace(" ", "").upper().split(",")
                if keyword == "*NSET" and any(p.partition("=")[0] == "GENERATE" for p in params):
                    raise ValueError("Portable evidence requires explicit node sets.")
    draft, bindings = record["draft"], record["bindings"]
    measured = dict(resultant_n=retained_resultant(deck, draft, bindings))
    # Parse only the bytes just hashed; never reopen project files through a logged path.
    with tempfile.TemporaryDirectory() as tmp:
        frd = Path(tmp) / "aieng_run.frd"
        dat = frd.with_suffix(".dat")
        frd.write_bytes(files[frd.name])
        dat.write_bytes(files[dat.name])
        peak_nodes = {}
        read_results(dict(draft=draft, bindings=bindings, evidence=measured), deck, frd, dat,
                     peak_nodes=peak_nodes)
    return measured, peak_nodes


def _field_check(base: Path, event: dict, *, inspection: bool = False, verified_files: dict | None = None) -> dict:
    logged = event["evidence"]
    if "retained_results" not in logged:
        return dict(status="not_retained", message="No retained fields recorded; log only.")
    try:
        folder = _result_dir(base, logged)
        if not _snapshot_path_ok(folder):
            raise ValueError("Unsafe results directory")
        files = {}
        for name in _RESULT_LIMITS:
            try:
                files[name] = _result_bytes(folder / name, name)
            except (OSError, ValueError):
                return dict(status="mismatch", message=f"Cannot read a safe, complete {name}. Check the original run.")
        manifest = _manifest(files, event["step_sha256"])
        for name, info in manifest["files"].items():
            if info != logged["retained_results"]["files"].get(name):
                return dict(status="mismatch", message=f"{name} differs from the recorded file. Check the original run.")
        if (_digest(manifest) != _digest(logged["retained_results"])
                or manifest["files"]["aieng_run.inp"]["sha256"] != logged["loads"]["load_001"]["deck_sha256"]):
            raise ValueError("Result identity mismatch")
        measured, peak_nodes = _remeasure(files, event, portable=verified_files is not None)
        if _digest(measured) != _digest({key: logged[key] for key in measured}):
            raise ValueError("Remeasured evidence mismatch")
    except Exception:  # Fail closed on malformed fields; never echo file contents or local paths.
        return dict(status="mismatch", message="Retained results missing, invalid or inconsistent. Do not rely on this run.")
    if verified_files is not None:
        verified_files.update(files)
    check = dict(status="matched", peak_nodes=peak_nodes,
                 message="Retained loads, nodal peaks and locations, forces and moments match the log; "
                 "consistency only, not provenance or approval.")
    if inspection:
        check.update(files=manifest["files"], element_count=measured["loads"]["load_001"]["element_count"],
                     warnings=_recorded_warnings(event.get("warnings")))
    return check


def _export_fields(settings, base: Path, run: str, saved: dict, record: dict,
                   trial: dict, replay: dict) -> tuple[dict, dict]:
    try:
        events = (json.loads(line.decode(), object_pairs_hook=_unique)
                  for line in _history_tail(base / "recipe_runs.jsonl", count=None))
        event, = (e for e in events if e.get("evidence", {}).get("run_id") == run)
        if event["action"] == "trial":
            matches = _digest(saved) == _digest(record) and _checked_history(event, "trial", trial, record)
        else:
            matches = _checked_replay(settings, event, replay, record, saved)
        files = {}
        if matches and isinstance(event["warnings"], list) and _field_check(
                base, event, verified_files=files)["status"] == "matched":
            return files, _warning_counts(event["warnings"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError, AttributeError, IndexError):
        pass
    raise ValueError("Require one retained trial or replay matching the saved recipe and current STEP.")


def _import_fields(data: dict, intent: _Handoff, preview: dict) -> dict:
    try:
        manifest = json.loads(data[_EVIDENCE].decode(), object_pairs_hook=_unique)
        run = manifest["run_id"]
        files = {name: data[_FIELDS + name] for name in _RESULT_LIMITS}
        counts = manifest.get("warning_counts")
        if "warning_counts" in manifest:
            # Even a minimal JSON array takes at least two bytes per warning in the source log.
            if (not isinstance(counts, dict) or counts.keys() != set(_WARNING_LABELS)
                    or any(type(n) is not int or n < 0 for n in counts.values())
                    or sum(counts.values()) > _HISTORY_LIMIT // 2):
                raise ValueError("Invalid warning counts")
        expected = _evidence_manifest(run, intent, preview["bindings"], files, counts)
        if not re.fullmatch("[0-9a-f]{32}", run) or _digest(manifest) != _digest(expected):
            raise ValueError("Invalid evidence identity")
        measured, peaks = _remeasure(files, preview, portable=True)
        count = measured["loads"]["load_001"]["element_count"]
        if not 1 <= count <= 30000:
            raise ValueError("Invalid imported mesh size")
        _check_equilibrium(measured, preview)
        checks = list(preview["checks"])
        for i, load in enumerate(intent.draft.loads, 1):
            role = f"load_{i:03d}"
            value = measured["loads"][role]["sampled_max"]
            checks.append(dict(metric="max_abs_nodal_displacement_mm", target=role, component=load.component,
                               limit=load.limit_mm, actual=value, passed=value <= load.limit_mm))
        return dict(run_id=run, status="historical_unverified", checks=checks,
                    passed=all(check["passed"] for check in checks),
                    equilibrium={k: measured[k] for k in _Equilibrium.model_fields},
                    field_check=dict(status="matched", peak_nodes=peaks, files=expected["files"],
                                     element_count=count,
                                     warnings=_warning_summary(counts) if counts is not None else "unknown (not supplied)",
                                     message="Remeasured historical fields only; provenance and convergence unverified."))
    except Exception as exc:
        raise ValueError("Invalid or inconsistent imported evidence. Request a fresh export.") from exc


def _sampled_peaks(event: dict) -> dict:
    samples = event["evidence"]["loads"]
    peaks = dict.fromkeys(samples)
    positions = {}
    conflicts = set()
    for role, sample in samples.items():
        node = sample.get("node")
        xyz = sample.get("sampled_location_mm")
        if (type(node) is not int or node <= 0 or not isinstance(xyz, list) or len(xyz) != 3
                or not all(type(x) is int or (type(x) is float and math.isfinite(x)) for x in xyz)):
            continue
        if positions.setdefault(node, xyz) != xyz:
            conflicts.add(node)
        if simulation_runner._within_bbox(xyz, event["bindings"][role]["bbox"], 1e-4):
            peaks[role] = dict(node=node, sampled_location_mm=xyz)
    for role, peak in peaks.items():
        if peak and peak["node"] in conflicts:
            peaks[role] = None
    return peaks


def _decision_markdown(draft: _MultiDraft, baseline: dict, current: dict, geometry: dict, blocked: int,
                       attempts: list[dict]) -> str:
    def run_summary(label: str, event: dict) -> str:
        element = event["mesh_accuracy"].get("element_type")
        if not isinstance(element, str) or not simulation_runner._element_corner_count(element):
            element = "unknown"
        return (f"- {label} STEP SHA-256: `{event['step_sha256']}`. "
                f"Recorded element type: {element}. Warnings: {_recorded_warnings(event.get('warnings'))}.")

    def property_value(key: str, unit: str = "") -> str:
        value = baseline["properties"].get(key)
        if type(value) not in (int, float) or not math.isfinite(value):
            return "unknown"
        return f"{value}{unit}"

    def location(face: _FaceRegion) -> str:
        return f"normal {face.normal} at ({', '.join(map(str, face.point_mm))})"

    def peak(side: dict, role: str) -> str:
        def position(sample: dict) -> str:
            return f"node {sample['node']} at {tuple(sample['sampled_location_mm'])}"

        measured = side.get("field_check", {}).get("peak_nodes", {}).get(role)
        if measured:
            count = measured["peak_node_count"]
            label = "1 sampled maximum" if count == 1 else f"{count} tied nodes"
            nodes = measured["nodes"]
            if measured["truncated"]:
                label += f" (first {len(nodes)} shown)"
            return f"{label}: " + "; ".join(map(position, nodes))
        sample = side["sampled_peaks"][role]
        return position(sample) if sample else "unavailable"

    def reading(check: dict) -> str:
        value = check["actual"]
        if check["metric"] == "mass_g":
            compact = f"{value:.9g}"
            if (float(compact) <= check["limit"]) == check["passed"]:
                value = compact
        return f"{value} " + ("within limit" if check["passed"] else "**over limit**")

    def nominal(checks: list[dict]) -> str:
        failed = [check.get("target", "mass") for check in checks if not check["passed"]]
        return "over limit: " + ", ".join(failed) if failed else "within recorded limits"

    rollback = current["action"] == "trial"
    before, after = baseline["checks"], current["checks"]
    mass = "Nominal mass unchecked in both revisions."
    if draft.max_mass_g is not None:
        if "volume_change_mm3" in geometry:
            change = geometry["volume_change_mm3"] * before[0]["density_kg_m3"] / 1_000_000
            mass = f"Nominal mass change: {change:+.9g} g."
        else:
            mass = "Nominal mass change withheld: no common STEP volume measurement."
    fixed = draft.fix if isinstance(draft.fix, str) else location(draft.fix)
    lines = [
        "# Historical static load review",
        "",
        *(["Rollback: historical replay (Baseline) → active STEP (Current, original trial).", ""] if rollback else []),
        f"**Recorded nominal loads.** Baseline {nominal(before)}. Current {nominal(after)}. {mass}",
        "",
        geometry["message"],
        "",
        "Historical force and moment balance checked for consistency. "
        "Run provenance remains unverified. No current validation or approval.",
        "",
        "**Check first:** Match each mesh to its STEP. Review the original warnings. "
        "Verify load and support faces and material assignment in each deck.",
        "",
        run_summary("Historical replay" if rollback else "Baseline trial", baseline),
        run_summary("Active STEP, original trial" if rollback else "Current replay", current),
        *(f"- {label} fields: {event['field_check']['message']}"
          for label, event in (("Baseline", baseline), ("Current", current)) if "field_check" in event),
        *([f"- Earlier replay attempts blocked before solver launch: {blocked}."] if blocked else []),
        "",
        f"Both revisions: {draft.material}, {draft.mesh_size_mm} mm mesh target. "
        f"Recorded E: {property_value('youngs_modulus_mpa', ' MPa')}, "
        f"Poisson ratio: {property_value('poisson_ratio')}, density: {property_value('density_kg_m3', ' kg/m³')}. "
        f"Fixed face: {fixed} (all translations). Points identify faces in global XYZ (mm). "
        "All forces act simultaneously, uniformly over their faces.",
        "",
        "Displacements are maximum absolute global nodal components on each face. "
        "Face selection points are not peak measurements. Node IDs are local to each run. "
        "Matched fields count maxima at stored precision; otherwise only the logged sample is shown if available. "
        "One sampled maximum does not establish a unique continuous maximum; peaks between nodes may be higher.",
        "",
        "| Check | Force | Limit | Baseline | Current | Baseline sampled peak (XYZ mm) | Current sampled peak (XYZ mm) |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    if draft.max_mass_g is None:
        lines.append("| Nominal mass | — | No limit | Unchecked | Unchecked | — | — |")
    else:
        lines.append(f"| Nominal mass (g) | — | {draft.max_mass_g} | {reading(before[0])} | {reading(after[0])} | — | — |")
        before, after = before[1:], after[1:]
    for load, old, new in zip(draft.loads, before, after, strict=True):
        lines.append(f"| {old['target']}: {location(load)}, {load.component} (mm) "
                     f"| {load.force_n} N {load.direction} | {load.limit_mm} | {reading(old)} | {reading(new)} "
                     f"| {peak(baseline, old['target'])} | {peak(current, new['target'])} |")
    lines.extend([
        "",
        "## Sensitivity to proportional loading",
        "",
        "At fixed linear stiffness, scale all forces together. The multiplier to the first displacement "
        "limit is the reciprocal of the highest utilization (reading / limit). Mass stays unchanged. "
        "Values marked ≈ are rounded down to six significant digits. Below 1×, the recorded loads "
        "already exceed a displacement limit.",
        "",
        f"- Baseline: {_displacement_summary(before)}",
        f"- Current: {_displacement_summary(after)}",
        "",
        "Verify the original fields, current STEP, material properties, mass and applied forces. "
        "Check strength and linearity. Rerun with mesh refinement to verify convergence.",
    ])
    if attempts:
        if any(row["outcome"] == "completed" and not row["passed"] for row in attempts):
            lines[2:2] = ["**A later mesh trial exceeded a limit.** Check the readings below before deciding.", ""]
        if any(row["outcome"] != "completed" for row in attempts):
            lines[2:2] = ["**At least one later mesh trial returned no result.**", ""]
        lines.extend(["", "## Later mesh trials on the replay STEP", "",
                      "Historical, unverified nodal samples only; not convergence or approval. "
                      "The comparison above uses the original replay.", ""])
        for row in attempts:
            target = f"- {row['mesh_size_mm']} mm target: "
            if row["outcome"] != "completed":
                lines.append(target + "**" + row["outcome"].replace("_", " ") + "**; no result.")
                continue
            changed = "**verdict changed from replay**; " if row["passed"] != current["passed"] else ""
            readings = ", ".join(f"{c['target']}: {reading(c)}" for c in row["checks"] if "target" in c)
            lines.append(f"{target}{changed}{nominal(row['checks'])}. Displacements (mm): {readings}. "
                         f"Warnings: {row['warnings']}.")
    return "\n".join(lines)


def _blocked_replay(event: dict, replay: dict) -> bool:
    """Match the final replay's inputs, before its single launch and displacement readings."""
    after = replay["budget"]
    before = dict(after, consumed=after["consumed"] - 1, remaining=after["remaining"] + 1)
    message = event["message"]
    if not isinstance(message, str) or not message.strip():
        return False
    expected = dict(replay, status="blocked", intervention=message, message=message,
                    checks=replay["checks"][:-len(replay["draft"]["loads"])],
                    budget=before, solver_calls=0,
                    evidence=dict(solver_calls=0, budget=before, reaction_n=None, deck_verified=False))
    del expected["passed"]
    # Pre-launch mesh diagnostics may differ. Never forward them or the failure text.
    if "mesh_accuracy" in event:
        if not isinstance(event["mesh_accuracy"], dict) or not isinstance(event["warnings"], list):
            return False
        expected.update(mesh_accuracy=event["mesh_accuracy"], warnings=event["warnings"])
    else:
        del expected["mesh_accuracy"], expected["warnings"]
    return _digest(event) == _digest(expected)


def _history_pair(log: Path) -> tuple[dict, dict, int, list]:
    """Require a contiguous trial/save/replay chain, allowing only known intervening events."""
    lines = _history_tail(log, count=None)
    events = (json.loads(line.decode(), object_pairs_hook=_unique) for line in reversed(lines))
    replay = next(events)
    later = []
    while replay["action"] == "trial":
        later.append(replay)
        replay = next(events)
    if replay["action"] != "replay" or replay["status"] != "completed":
        raise ValueError("Inconsistent recipe history.")
    blocked = 0
    while _digest(event := next(events)) != _digest(_SAVE_EVENT):
        if not _blocked_replay(event, replay):
            raise ValueError("Inconsistent recipe history.")
        blocked += 1
    trial = next(events)
    if blocked:
        tools = _TrialTools.model_validate(replay["tools"]).model_dump()
        if _digest(tools) != _digest(trial["tools"]):
            raise ValueError("Inconsistent recipe history.")
    if (trial["action"] != "trial"
            or trial["step_sha256"] == replay["step_sha256"] or trial.get("tools") != replay.get("tools")):
        raise ValueError("Inconsistent recipe history.")
    for key in ("step_sha256", "token"):
        value = trial[key]
        if len(value) != 64 or bytes.fromhex(value).hex() != value:
            raise ValueError("Inconsistent recipe history.")
    if "budget" in trial and replay["budget"]["consumed"] != trial["budget"]["consumed"] + 1:
        raise ValueError("Inconsistent recipe history.")
    thickness = replay.get("replay_thickness_mm")
    if thickness is not None and (type(thickness) is not float or thickness <= 0):
        raise ValueError("Inconsistent recipe history.")
    return trial, replay, blocked, later


def _rollback_reference(settings, trial: dict, replay: dict, preview: dict, record: dict,
                        saved: dict) -> tuple[Path, str, bytes] | None:
    # Unlike a forward comparison, the live inputs can reproduce the exact trial token.
    if _digest(saved) != _digest(record) or not _checked_history(trial, "trial", preview, record):
        return None
    pid = record["project_id"]
    draft = _MultiDraft.model_validate(record["draft"])
    for path, member, step in _snapshot_steps(settings, pid, replay["step_sha256"]):
        try:
            if member != _GENERATED:
                with zipfile.ZipFile(path) as source:
                    if source.getinfo(_TOPOLOGY).file_size > 32 * 1024 * 1024:
                        continue
            original, historical, *_ = _prepare(path, pid, draft)
            expected = _replay_preview(original, saved, historical, replay.get("replay_thickness_mm"))
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError, RuntimeError,
                zipfile.BadZipFile, zlib.error, EOFError, IndexError, AttributeError, ZeroDivisionError, StopIteration):
            continue
        if _checked_history(replay, "replay", expected, historical):
            return path, member, step
    return None


def _reverse_mapping(mapping: dict) -> dict:
    result = {}
    for role, face in mapping.items():
        reverse = dict(face, axial_shift_mm=-face["axial_shift_mm"])
        for suffix in ("", "_area_mm2", "_thickness_mm"):
            if "from" + suffix in face:
                reverse["from" + suffix], reverse["to" + suffix] = face["to" + suffix], face["from" + suffix]
        result[role] = reverse
    return result


def compare_recipe_history(settings, package: Path, project_id: str) -> dict | None:
    """Compare a contiguous local trial/save/replay sequence ending at this package."""
    try:
        if not PROJECT_ID.fullmatch(project_id):
            return None
        base = project_dir(settings, project_id)
        saved = _saved_multi_load(base, project_id)
        trial, replay, blocked, later = _history_pair(base / "recipe_runs.jsonl")
        draft = _MultiDraft.model_validate(saved["draft"])
        preview, record, current_step, _, token_for = _prepare(package, project_id, draft)
        thickness = replay.get("replay_thickness_mm")
        if preview["step_sha256"] == trial["step_sha256"]:
            if later:
                return None
            reference = _rollback_reference(settings, trial, replay, preview, record, saved)
            if not reference:
                return None
            path, member, step = reference
            geometry = _volume_comparison(path, member, step, current_step, preview["checks"], "replay", replay["checks"])
            return _comparison(draft, replay, trial, geometry, blocked, [], record,
                               _reverse_mapping(replay["revalidation"]))

        current = _replay_preview(preview, saved, record, thickness)
        replay_mesh = dict(checks=replay["checks"]) if later else None
        if not _checked_replay(settings, replay, current, record, saved, mesh_row=replay_mesh):
            return None

        baseline = dict(preview, bindings=saved["bindings"], step_sha256=trial["step_sha256"], checks=[])
        del baseline["token"]
        # The trial can predate an edit converting an import to generated CAD.
        if "binding_scope" not in trial:
            baseline.pop("binding_scope", None)
        geometry = _baseline_geometry(settings, project_id, trial, current_step, preview["checks"])
        if draft.max_mass_g is not None:
            volume = trial["checks"][0]["volume_mm3"]
            measured = geometry.get("recorded_volume_mm3", geometry.get("volume_mm3", volume))
            if measured != volume:
                source = f"{geometry['snapshot_id']} STEP" if "snapshot_id" in geometry else "the previous import"
                return dict(status="error", code="inconsistent_recipe_geometry", solver_calls=0,
                            message=f"Baseline trial volume disagrees with {source} "
                                    f"({measured} mm³). Check the original geometry and mass record.")
            check = _volume_mass_check(measured, saved["properties"], draft.max_mass_g)
            baseline["checks"].append(check)
            if geometry["status"] == "matched":
                geometry["message"] += " Baseline nominal mass rechecked."
        if not _checked_history(trial, "trial", baseline, saved):
            return None

        attempts = []
        if later:
            later.reverse()
            slots = _budget(base, 0, "multi_load")["consumed"]
            attempts = _mesh_attempts(base, slots, preview, record, token_for, later, [replay_mesh], (trial, replay))
            if not attempts:
                return None

        for event in (trial, replay):
            event["field_check"] = _field_check(base, event)
        return _comparison(draft, trial, replay, geometry, blocked, attempts, record, current["revalidation"])
    except (_HistoryBalanceError, _HistoryMeshError) as exc:
        return dict(status="error", code=exc.code, solver_calls=0, message=str(exc))
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError, RuntimeError,
            ImportError, zipfile.BadZipFile, zlib.error, EOFError, IndexError, AttributeError,
            ZeroDivisionError, StopIteration):
        return None


def _comparison(draft: _MultiDraft, baseline: dict, current: dict, geometry: dict, blocked: int,
                attempts: list, record: dict, mapping: dict) -> dict:
    def side(event):
        result = {k: event[k] for k in ("action", "step_sha256", "checks", "passed")}
        result["equilibrium"] = {k: event["evidence"][k] for k in _Equilibrium.model_fields}
        result["sampled_peaks"] = event["sampled_peaks"]
        if "field_check" in event:
            result["field_check"] = event["field_check"]
        return result

    baseline = dict(baseline, sampled_peaks=_sampled_peaks(baseline))
    current = dict(current, sampled_peaks=_sampled_peaks(current))
    rollback = current["action"] == "trial"
    if draft.max_mass_g is not None and geometry["status"] == "matched":
        geometry["mass_g"] = _volume_mass_check(
            geometry["volume_mm3"], record["properties"], draft.max_mass_g)["actual"]
    page = _decision_markdown(draft, baseline, current, geometry, blocked, attempts)
    warning = ""
    if any(event.get("field_check", {}).get("status") == "mismatch" for event in (baseline, current)):
        warning = "Retained evidence check failed. Withhold the comparison until resolved."
        page = f"**{warning}**\n\n{page}"
    return dict(status="historical_unverified", source="recipe_runs.jsonl", solver_calls=0,
                message=warning or ("Historical records. Run provenance remains unverified. "
                                    "Not current validation, approval or evidence of which dimensions caused changes."),
                **({"comparison_direction": "Historical replay → active STEP (original trial)"} if rollback else {}),
                scope=_MULTI_SCOPE, baseline=side(baseline), current=side(current),
                baseline_geometry=geometry,
                decision_markdown=page,
                matched={k: record[k] for k in ("draft", "properties", "units", "frame", "fixed_dofs")},
                face_mapping=mapping,
                face_id_scope="Historical OCC IDs, not live project pointers.")


def _handle(settings, setup, request: _Preview | _Run | _Export, evidence: dict) -> dict:
    pid = request.project_id
    package = require_project_package(settings, pid)
    base = project_dir(settings, pid)
    saved = base / "static_recipe.json"
    pending = base / "tested_recipe.json"
    exporting = isinstance(request, _Export)
    if exporting:
        token = request.token
        run = request.evidence_run_id
        if run is None and "evidence_run_id" in request.model_fields_set:
            raise ValueError("Provide a retained run ID or omit evidence_run_id.")
        request = _Preview(project_id=pid, solver_budget=1, replay_thickness_mm=request.replay_thickness_mm)
    action = request.action if isinstance(request, _Run) else "preview"
    draft = request.draft
    thickness = request.replay_thickness_mm
    if thickness is not None and (draft or action not in ("preview", "replay")):
        raise ValueError("Specify replay_thickness_mm only for saved multi-load preview and replay.")
    retain = isinstance(request, _Run) and request.retain_results
    if action == "save":
        if retain:
            raise ValueError("retain_results is only for multi-load trial or replay.")
        if draft or request.solver_budget or request.total_solver_budget is not None or not pending.is_file():
            raise ValueError("Save a tested trial with its token, budget 0, no total_solver_budget and no draft.")
        if _digest(_read_tested(pending)) != request.token:
            raise ValueError("Trial changed. Review the latest trial before saving.")
        pending.replace(saved)
        return {"status": "saved"}
    if isinstance(request, _Run) and not request.solver_budget:
        raise ValueError("Solver budget exhausted. Authorize one solve before running.")
    if (action == "trial" and not draft) or (action == "replay" and draft):
        raise ValueError("Include draft for trial only. Replay uses the saved recipe.")
    previous = None
    imported = fields = None
    if isinstance(request, _Preview) and request.imported:
        if draft or thickness is not None or request.total_solver_budget is not None:
            raise ValueError("Inspect imported intent separately from local draft and replay options.")
        imported, fields = _read_handoff(package)
        draft = imported.draft
    inspection = request.solver_budget == 0
    unsaved = None
    if draft is None and inspection and thickness is None and request.total_solver_budget is None:
        unsaved = _pending_multi_load(base, pid)
    if unsaved:
        previous, draft = unsaved
    elif draft is None:
        if not saved.is_file():
            raise ValueError(
                "No saved recipe. For an imported multi-load plan, inspect with "
                "cae_preview_recipe, imported=true and solver_budget=0. "
                "For a new local recipe, preview and test a draft first."
            )
        previous = _read_tested(saved)
        draft = TypeAdapter(_Recipe).validate_python(previous["draft"])
    if retain and not isinstance(draft, _MultiDraft):
        raise ValueError("retain_results is only for multi-load trial or replay.")
    if inspection:
        if not isinstance(draft, _MultiDraft):
            raise ValueError("Solver budget exhausted. Authorize one solve before running.")
        if request.total_solver_budget is not None:
            raise ValueError("Omit total_solver_budget for zero-budget multi-load inspection.")
    if thickness is not None and isinstance(draft, _Draft):
        raise ValueError("Thickness replay requires a multi-load draft.")
    if exporting and not isinstance(draft, _MultiDraft):
        raise ValueError("Only saved multi-load recipes can be exported.")
    slots = _budget(base, 0, "multi_load")["consumed"] if inspection else 0
    preview, record, step, topo, _ = _prepare(package, pid, draft, portable=exporting or imported is not None,
                                             inspect_history=(base, slots) if slots and previous is None and not fields else None)
    if isinstance(draft, _Draft) and draft.local_hotspot:
        preview.update(local_rules=record["local_rules"], solver_budget=3)
        if previous and previous.get("local_rules") != record["local_rules"]:
            raise ValueError("Local rules changed. Run a fresh trial.")
    if not inspection and request.solver_budget != preview["solver_budget"]:
        raise ValueError(f"Authorize solver_budget={preview['solver_budget']} for this recipe.")
    if unsaved:
        try:
            lines = _history_tail(base / "recipe_runs.jsonl", count=1)
            event = json.loads(lines[-1].decode(), object_pairs_hook=_unique)
            history = _checked_history(event, "trial", preview, record) if _digest(previous) == _digest(record) else None
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError,
                StopIteration, AttributeError, IndexError):
            history = None
        if not history:
            raise ValueError("Unsaved trial evidence does not match the current geometry and recipe.")
        preview.update(_inspect_history(base, event, history), pending_trial=True)
    elif previous is not None:
        trial_preview = preview
        preview = _replay_preview(preview, previous, record, thickness)
        if action == "preview" and not exporting and isinstance(draft, _MultiDraft):
            history = _previous_trial(settings, base / "recipe_runs.jsonl", preview, record, previous,
                                      trial_preview if _digest(previous) == _digest(record) else None,
                                      inspection=inspection)
            if history:
                preview.update(history)
    if exporting:
        if token != preview["token"]:
            raise ValueError("Preview the current saved recipe and review changes before export.")
        fields = _export_fields(settings, base, run, previous, record, trial_preview, preview) if run else None
        return _export(base, preview, step, run, fields, topo=topo)
    if imported:
        if imported.step_sha256 != preview["step_sha256"] or imported.properties_sha256 != _digest(record["properties"]):
            raise ValueError("Imported STEP or local material properties changed.")
        preview.update(imported=True,
                       next="Untrusted intent only. Review, then preview the explicit draft locally before approved trial.")
        if fields:
            preview["imported_evidence"] = _import_fields(fields, imported, preview)
            preview["next"] = "Unverified history only. Review and preview the explicit draft before approved trial."
    if inspection or imported:
        preview.pop("token")
        if inspection:
            preview.pop("stop")
            return {**preview, "status": "inspection_only", "solver_budget": 0,
                    "project_multi_load_slots_consumed": slots,
                    "scope": ("Unsaved trial. " if unsaved else "") +
                             "Inspection only. No solve, current simulation result or execution authorization."}
        return {**preview, "status": "ready"}
    if isinstance(draft, _Draft) and preview["checks"] and not preview["checks"][-1]["passed"]:
        return {**preview, "status": "blocked", "message": "Area below minimum. Revise geometry before solving."}
    tools = simulation_runner.check_simulation_tools()
    if not tools["ready"]:
        raise ValueError("Configure missing simulation tools: " + ", ".join(tools["missing"]))
    distance = None
    if isinstance(draft, _Draft) and draft.checks[-1].metric == "peak_ip_mises_mpa":
        from .recipe_distance import support_distance

        if request.total_solver_budget is None:
            raise ValueError("Supply the explicitly authorized project lifetime total_solver_budget.")
        budget = _budget(base, request.total_solver_budget)
        evidence["budget"] = preview["budget"] = budget
        if budget["remaining"] < request.solver_budget:
            return {**preview, "status": "blocked",
                    "message": "Scoped budget exhausted. Obtain explicit authorization to raise "
                               "total_solver_budget, then preview again."}

        def scoped_tools():
            identity = _scoped_tools()
            if draft.local_hotspot == "competing_peaks":
                from inspect import signature
                from aieng.simulation.scoped_measurements import measure_verified_static

                if "observe_ips" not in signature(measure_verified_static).parameters:
                    raise ValueError("Update scoped measurements for competing hotspot support.")
            return identity

        identity = scoped_tools()
        if previous is not None and previous.get("tools") != identity:
            raise ValueError("Scoped measurement, mesher or solver changed. Run a fresh trial before replay.")
        preview["tools"] = record["tools"] = identity
        preview["token"] = _budget_token(preview["token"], identity, budget)
        record.pop("intent_digest")
        record["intent_digest"] = _digest(record)
        distance = support_distance(step, [f for k, f in record["bindings"].items() if k.startswith("fix")])
        preview.update(scope="Whole loaded FE face |Uz| Bernstein upper bound and unaveraged EALL von Mises "
                       "at IPs at least exclusion_mm from fixed trims. Global convergence not established.")
        if draft.local_hotspot:
            preview["scope"] += (" Local sensitivity only: two Ball refinements, remeshed far field "
                                 "(density checked, not frozen connectivity). Three-level range / final, "
                                 "maximum pairwise peak drift. Design limits checked separately at each level.")
            preview["stop"] += " Stop on weak core refinement, far density change or peak outside core."
            if draft.local_hotspot == "competing_peaks":
                preview["scope"] += (" Track up to four disjoint seed regions formed by unions of up to "
                                     f"{record['local_rules']['max_seed_balls']} balls total. "
                                     "Spare balls guard exposed seed points at a fixed offset of one "
                                     "drift limit toward them without joining regions. Check refinement "
                                     "per ball. Regions must cover all eligible points at "
                                     "90% or more of each level's peak. Compare peaks with volume-weighted "
                                     "mean stress in each fixed core. Diagnostic only.")
                preview["stop"] += " Stop on uncovered competitors."
    elif isinstance(draft, _MultiDraft):
        if request.total_solver_budget is not None:
            budget = _budget(base, request.total_solver_budget, "multi_load")
            evidence["budget"] = preview["budget"] = budget
            if not budget["remaining"]:
                return {**preview, "status": "blocked",
                        "message": "Multi-load budget exhausted. Obtain explicit authorization to raise "
                                   "total_solver_budget, then preview again."}
            identity = preview["tools"] = _solver_tools(simulation_runner._find_ccx())
            preview["token"] = _budget_token(preview["token"], identity, budget)
        elif action != "preview":
            _require_unbudgeted(base)
    elif request.total_solver_budget is not None:
        raise ValueError("total_solver_budget applies only to scoped or multi-load measurements.")
    if action == "preview":
        return {**preview, "status": "ready", "solver_calls": 0}
    if request.token != preview["token"]:
        raise ValueError("Preview changed. Preview the current revision and review bindings again.")
    intent = {"draft": record["draft"], "properties": record["properties"],
              "bindings": preview["bindings"], "evidence": evidence}
    if distance:
        evidence.update(run_id=uuid4().hex, step_sha256=preview["step_sha256"])
        intent["distance_mm"] = distance

        def reserve():
            if scoped_tools() != identity:
                raise ValueError("Solver tools changed during preparation. Preview again.")
            _reserve(base, budget, evidence["run_id"])

        intent["reserve"] = reserve
    elif isinstance(draft, _MultiDraft):
        def reserve_multi(command: list[str]) -> None:
            if request.total_solver_budget is None:
                # The allowance may have started while preparing the deck.
                _require_unbudgeted(base)
            else:
                if _solver_tools(command) != identity:
                    raise ValueError("Solver tools changed during preparation. Preview again.")
                evidence["run_id"] = uuid4().hex
                _reserve(base, budget, evidence["run_id"], "multi_load")
            evidence.update(deck_verified=True, solver_calls=1)

        intent["reserve_multi"] = reserve_multi
        if retain:
            if request.total_solver_budget is None:
                evidence["run_id"] = uuid4().hex
            intent["retain_results"] = lambda deck, frd, dat: _retain_results(
                base, evidence, preview["step_sha256"], deck, frd, dat)

    try:
        _study(setup, draft, step, topo, intent, preview)
        if retain and "retained_results" not in evidence:
            raise ValueError("Requested recipe results were not retained.")
    except ValueError as exc:
        return {**preview, "status": "blocked", "message": str(exc)}
    if action == "trial":
        with tempfile.NamedTemporaryFile(dir=base, delete=False) as out:
            out.write(json.dumps(record, allow_nan=False).encode())
        Path(out.name).replace(pending)
        preview["tested_token"] = _digest(record)
    within_limits = all(c["passed"] for c in preview["checks"])
    if isinstance(draft, _Draft) and draft.local_hotspot:
        preview["design_limits_met"] = within_limits
        within_limits &= all(evidence["sensitivity"][key] == "stable" for key in ("displacement", "stress", "drift"))
        if draft.local_hotspot == "competing_peaks":
            within_limits &= all(site["stable"] for site in evidence["hotspot_trends"])
    return {**preview, "status": "completed", "passed": within_limits}


def register_recipe_tools(rt, settings, setup) -> None:
    """Keep preparation read-only and use normal approval for every write or solve."""
    from .runtime_tool_schemas import get_schema

    def handler(model):
        def invoke(inp, _ctx):
            pid = inp.get("project_id")
            if not isinstance(pid, str) or not pid:
                return {"status": "error", "code": "missing_project_id", "message": "Provide a project ID.", "solver_calls": 0}
            if not PROJECT_ID.fullmatch(pid) or not metadata_path(settings, pid).is_file():
                return {"status": "error", "code": "not_found", "message": "404: project not found", "solver_calls": 0}
            request = None
            evidence = {"solver_calls": 0}
            try:
                request = model.model_validate(inp)
                result = _handle(settings, setup, request, evidence)
            except ValidationError as exc:
                errors = exc.errors(include_url=False)
                for error in errors:
                    value = error.pop("input", None)
                    if error["loc"][-1:] == ("metric",) and isinstance(value, str):
                        error["requested"] = value
                result = {"status": "blocked", "code": "unsupported_recipe",
                          "message": "Check steps and units. Use supported area, displacement and stress checks. Do not substitute metrics.",
                          "errors": errors}
            except (ValueError, KeyError, TypeError, OSError, RuntimeError, ImportError, zipfile.BadZipFile,
                    zlib.error, EOFError, OverflowError, IndexError, AttributeError) as exc:
                result = {"status": "blocked", "message": str(exc)}
            if "budget" in evidence:
                result["budget"] = evidence["budget"]
            result["solver_calls"] = evidence["solver_calls"]
            if isinstance(request, _Run):
                result["evidence"] = evidence
                log = project_dir(settings, request.project_id) / "recipe_runs.jsonl"
                event = {"action": request.action, "intervention": result.get("message"), **result}
                if "solver_diagnosis" in evidence:
                    # Keep solver-supplied text in the immediate response only.
                    recorded = event["evidence"] = evidence.copy()
                    del recorded["solver_diagnosis"]
                    if "levels" in evidence:
                        recorded["levels"] = [level.copy() for level in evidence["levels"]]
                        del recorded["levels"][-1]["solver_diagnosis"]
                try:
                    with log.open("a", encoding="utf-8") as out:
                        out.write(json.dumps(event, allow_nan=False) + "\n")
                except (OSError, ValueError, TypeError) as exc:
                    result["audit_error"] = f"Could not record recipe evidence: {exc}"
            return result
        return invoke

    rt.register_tool("cae.export_recipe", handler(_Export), requires_approval=True,
                     input_schema=get_schema("cae.export_recipe"),
                     description="Review preview (solver_budget=1, omit draft and total_solver_budget) "
                                 "before approved export. Save multi-load intent (2–32 loads) and "
                                 "geometry-only OCC STEP in a new exports/ package. Repeat replay_thickness_mm if used. "
                                 "evidence_run_id adds raw deck/FRD/DAT. Review "
                                 "STEP and metadata for user/machine identifiers before sharing. No "
                                 "automatic sharing or approval transfer. Fresh upload: preview "
                                 "imported=true. " + _EVIDENCE_COMPATIBILITY)
    rt.register_tool("cae.preview_recipe", handler(_Preview), read_only=True,
                     input_schema=_Preview.model_json_schema(),
                     description="Preview static uniform traction without writes or solves. Draft with "
                                 "my agent if no preset fits. Requires geometry-only OCC STEP import or "
                                 "verified generated STEP (isolated OCC IDs), full-height vertical "
                                 "rectangular support/load faces. For simultaneous loads use "
                                 "draft.loads instead of load_at/force_n/direction/checks with per-face "
                                 "absolute nodal limits. Then draft.fix may use outward normal and "
                                 "global point_mm strictly inside one face. max_mass_g affects verdict "
                                 "at preview. For multi-load inspection use solver_budget=0 without "
                                 "total_solver_budget, solver tools or execution token. Local slots "
                                 "include failed launches. Recent budgeted mesh sensitivity and "
                                 "previous_trial/previous_replay are unverified history, never "
                                 "authorization or current results. Without saved intent omit "
                                 "draft/import/thickness for matching pending_trial. Omit draft for "
                                 "saved replay. Repeat replay_thickness_mm on preview and run/export "
                                 "for fixed top. After upload inspect with imported=true and zero "
                                 "budget, remeasure historical fields. Optional minimum areas (fix sums "
                                 "patches), then loaded_face_abs_uz_bound_mm and peak_ip_mises_mpa with "
                                 "exclusion_mm from fixed trims, or area then max_displacement_mm. "
                                 "Scoped pair requires total_solver_budget including prior project "
                                 "attempts. Multi-load has separate total from first budgeted launch. "
                                 "Omit for read-only history/export. For seed_plus_two or "
                                 "competing_peaks local_hotspot use solver_budget=3. two_bottom selects "
                                 "both lowest patches, highest_top the unique highest plane.")
    rt.register_tool("cae.run_recipe", handler(_Run), requires_approval=True,
                     input_schema=_Run.model_json_schema(),
                     description="Trial on isolated geometry with preview token and draft, or replay with fresh "
                     "preview token. Repeat preview total_solver_budget for scoped and opted-in multi-load runs. "
                     "One solve or three for local_hotspot. Save with tested_token as token and budget 0 to replace "
                     "the project recipe after review. Each successful trial replaces the pending draft.")
