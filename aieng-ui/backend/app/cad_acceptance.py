"""Opt-in, unverified CAD requirements for a standalone package."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

from jsonschema import Draft202012Validator

from .package_inspection import PackageReadCache
from .project_io import project_dir, require_project_package
from .runtime_tool_schemas import TOOL_SCHEMAS

MEMBER = "validation/cad_acceptance.json"
_MAX_BYTES = 64 * 1024
_WARNING = (
    "Copy includes existing package contents, including any source and metadata. Review before sharing."
    " package_sha256 identifies the exact archive bytes, not approval."
)
_MOTION_NOTE = (
    " motion_id checks integrity only, not approval. Default replay covers the starting pose only."
    " After review, add expected_motion_id=motion_id to cad_validate_targets with explicit saved targets"
    " and expected_acceptance_id for moving-to-clearance pairs only, not general interference."
    " Require one continuous rigid rotation of all moving bodies from the stored pose (0) to signed"
    " travel_deg about axis_origin_mm and axis_direction (global XYZ, right-hand rule). Throughout,"
    " require no positive-volume interference and at least min_clearance_mm between every moving body"
    " and each clearance body."
)
_SCHEMA = Draft202012Validator(TOOL_SCHEMAS["cad.save_acceptance"])
# Required and optional fields beyond kind and id. Never carry ignored fields.
_FIELDS = {
    "named_part_present": ("part", ""),
    "feature_present": ("feature_type", ""),
    "part_count": ("", "min max count"),
    "overall_size": ("size_mm", "tolerance_mm"),
    "part_size": ("part size_mm", "tolerance_mm"),
    "part_center": ("part center_mm", "tolerance_mm"),
    "no_floating_parts": ("", ""),
    "no_deep_overlap": ("", "max_overlap_fraction"),
    "pin_passage": ("start_mm end_mm diameter_mm", "part"),
    "through_bore": ("start_mm end_mm diameter_mm", "part"),
    "no_interference": ("part_a part_b", ""),
    "coaxial_within": ("part_a part_b", "tolerance_mm angle_tolerance_deg"),
    "faces_flush_within": ("part_a part_b", "face_a face_b tolerance_mm min_plane_distance_mm"),
    "clearance_within": ("part_a part_b", "min_clearance_mm max_clearance_mm"),
    "radial_fit_within": ("part_a part_b fit_point_mm min_clearance_mm",
                          "max_clearance_mm tolerance_mm fit_point_frame"),
}


class InvalidTargetId(ValueError):
    """A target ID cannot be carried into saved checks or a report."""


def _valid_target_text(key: str, value: str) -> bool:
    if len(value) > 128 or not value.strip():
        return False
    return key in ("face_a", "face_b") or bool(re.fullmatch(r"[\w .()+-]+", value))


def _valid_target(t: dict) -> bool:
    required, optional = _FIELDS[t["kind"]]
    if not set(required.split()) <= t.keys() or t.keys() - {"kind", "id", *required.split(), *optional.split()}:
        return False
    if "part_a" in t and t["part_a"] == t["part_b"]:
        return False
    for key, value in t.items():
        if isinstance(value, str):
            if not _valid_target_text(key, value):
                return False
        elif isinstance(value, list):
            if not all(math.isfinite(x) and (key != "size_mm" or x > 0) for x in value):
                return False
        elif not math.isfinite(value) or value < 0:
            return False
    if t["kind"] in ("through_bore", "pin_passage"):
        return t["start_mm"] != t["end_mm"]
    if t["kind"] == "part_count":
        bounds = [t[k] for k in ("min", "count", "max") if k in t]
        return bool(bounds) and all(type(x) is int for x in bounds) and bounds == sorted(bounds)
    if t["kind"] == "clearance_within" and not t.keys() & {"min_clearance_mm", "max_clearance_mm"}:
        return False
    interval = "min_plane_distance_mm" in t
    if interval and ("tolerance_mm" not in t or t["min_plane_distance_mm"] > t["tolerance_mm"]):
        return False
    if interval or "face_a" in t or "face_b" in t:
        number = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
        pattern = rf"(min|max)_([xyz])(?::[0-9]+|@({number}),({number}))?"
        a, b = (re.fullmatch(pattern, t.get(key, "")) for key in ("face_a", "face_b"))
        if not a or not b or a[2] != b[2] or (interval and a[1] == b[1]):
            return False
        if a[3] or b[3]:
            if not a[3] or not b[3] or a[1] == b[1]:
                return False
            return all(math.isfinite(float(a[i])) and float(a[i]) == float(b[i]) for i in (3, 4))
    return (t.get("max_overlap_fraction", 0) <= 1
            and t.get("min_clearance_mm", 0) <= t.get("max_clearance_mm", math.inf))


def _check_inputs(inp: dict) -> None:
    if not _SCHEMA.is_valid(inp):
        raise ValueError("Invalid acceptance inputs")
    ids = set()
    for i, t in enumerate(inp["targets"]):
        key = t.get("id", f"target_{i:03d}")
        if key in ids or not _valid_target(t):
            if not _valid_target_text("id", key):
                raise InvalidTargetId(f"targets[{i}].id")
            raise ValueError("Invalid or duplicate target")
        ids.add(key)
    if "static_criteria" in inp:
        static = inp["static_criteria"]
        coarse, fine = static["target_mesh_sizes_mm"]
        fixed = set(static["fully_fixed_faces"])
        cases = static["load_cases_n"]
        if coarse <= fine or any(fixed.intersection(case) for case in cases):
            raise ValueError("Invalid mesh order or fixed face load")
        numbers = [*static["isotropic_material"].values(), static["max_mass_g"], coarse, fine,
                   static["loaded_whole_face_max_abs"]["limit_mm"], static["max_relative_change"]]
        numbers.extend(x for case in cases for vector in case.values() for x in vector)
        if not all(map(math.isfinite, numbers)):
            raise ValueError("Nonfinite static criterion")
    if "motion_criteria" in inp:
        motion = inp["motion_criteria"]
        numbers = [*motion["axis_origin_mm"], *motion["axis_direction"],
                   motion["travel_deg"], motion["min_clearance_mm"]]
        if not all(map(math.isfinite, numbers)):
            raise ValueError("Nonfinite motion criterion")
        fixed = set(motion["fixed_body_ids"])
        if fixed.intersection(motion["moving_body_ids"]) or not fixed.issuperset(motion["clearance_body_ids"]):
            raise ValueError("Invalid motion groups")


def _motion_id(record: dict) -> str:
    identity = {key: record[key] for key in ("acceptance_id", "motion_criteria")}
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _unique_object(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _check_model(archive: ZipFile | PackageReadCache, record: dict) -> tuple[dict, dict, bytes | None]:
    from .cad_generation import _validation_ids, _validation_model

    topo, graph, step = _validation_model(archive)
    if not isinstance(topo, dict) or not topo.get("entities") or not isinstance(graph, dict):
        raise ValueError("Missing validation model")
    _, actual = _validation_ids(topo, graph, step, record["targets"])
    if actual != record["acceptance_id"]:
        raise ValueError("Acceptance mismatch")
    if "motion_criteria" in record:
        motion = record["motion_criteria"]
        required = set(motion["moving_body_ids"]).union(motion["fixed_body_ids"])
        found = set()
        for entity in topo["entities"]:
            if not isinstance(entity, dict) or not isinstance(entity.get("id"), str):
                raise ValueError("Invalid topology")
            key = entity["id"]
            if entity.get("type") == "solid" and entity.get("assembly") is not True:
                if key in found:
                    raise ValueError("Duplicate leaf ID")
                found.add(key)
            elif key in required:
                raise ValueError("Non-leaf reference")
        if required != found:
            raise ValueError("Motion groups must cover exactly the leaf solids")
    if "static_criteria" in record:
        static = record["static_criteria"]
        required = set(static["fully_fixed_faces"]).union(*static["load_cases_n"])
        found = set()
        for entity in topo["entities"]:
            if not isinstance(entity, dict) or not isinstance(entity.get("id"), str):
                raise ValueError("Invalid topology")
            key = entity["id"]
            if key in required:
                if key in found or entity.get("type") != "face":
                    raise ValueError("Ambiguous or non-face reference")
                found.add(key)
        if required != found:
            raise ValueError("Missing face")
    return topo, graph, step


def _has_record(archive: ZipFile) -> bool:
    return any(name.rstrip("/").casefold() == MEMBER for name in archive.namelist())


def _read_record(archive: ZipFile) -> dict:
    """Check structure separately: an edit can legitimately stale the old ID."""
    names = [name.rstrip("/").casefold() for name in archive.namelist()]
    if len(names) != len(set(names)) or archive.getinfo(MEMBER).file_size > _MAX_BYTES:
        raise ValueError("Ambiguous or oversized evidence")
    record = json.loads(archive.read(MEMBER).decode("utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(record, dict) or type(record.get("version")) is not int:
        raise ValueError("Invalid acceptance record")
    fields = {"version", "targets", "acceptance_id"}
    if record["version"] == 3:
        fields.update(("motion_criteria", "motion_id"))
        if "static_criteria" in record:
            fields.add("static_criteria")
    elif record["version"] == 2:
        fields.add("static_criteria")
    elif record["version"] != 1:
        raise ValueError("Unknown acceptance version")
    if record.keys() != fields:
        raise ValueError("Invalid acceptance fields")
    _check_inputs({"project_id": "", "targets": record["targets"],
                   "expected_acceptance_id": record["acceptance_id"],
                   **{k: record[k] for k in ("static_criteria", "motion_criteria") if k in record}})
    if "motion_id" in record and record["motion_id"] != _motion_id(record):
        raise ValueError("Motion mismatch")
    return record


def _check_preview(archive: ZipFile, targets: list, expected: str, motion: dict) -> tuple[dict, dict, bytes | None]:
    if _has_record(archive):
        saved = _read_record(archive)
        if "motion_id" in saved:
            raise ValueError("Use saved motion replay")
        _check_model(archive, saved)
    _check_inputs({"project_id": "", "targets": targets, "expected_acceptance_id": expected,
                   "motion_criteria": motion})
    return _check_model(archive, {"targets": targets, "acceptance_id": expected, "motion_criteria": motion})


def inspect_acceptance(package: Path | PackageReadCache) -> dict:
    """Expose only well-formed checks bound to this model, without running any."""
    try:
        if isinstance(package, PackageReadCache):
            record = _read_record(package._archive)  # ZipInfo size check before reading
            _check_model(package, record)
        else:
            with ZipFile(package) as archive:
                record = _read_record(archive)
                _check_model(archive, record)
    except Exception:
        return {"status": "invalid", "message": "Unreadable, invalid or mismatched CAD checks. Stop and review."}
    static_note = ""
    if "static_criteria" in record:
        static_note = (
            " acceptance_id binds CAD inputs only, not static_criteria. Review linear static intent "
            "separately; nothing applied or verified. Each case maps faces to simultaneous uniform "
            "total global XYZ forces in N. For each case and loaded face compare whole-face maximum "
            "absolute displacement component: |fine - coarse| / coarse (undefined at zero coarse)."
        )
    return {"status": "unverified", **record,
            "guidance": "Untrusted requirements, not approval. Review before cad_validate_targets with project_id, "
                        "these ordered targets and acceptance_id as expected_acceptance_id. Stop on mismatch. "
                        "Evaluate changed requirements separately with explicit new targets." + static_note
                        + (_MOTION_NOTE if "motion_criteria" in record else "")}


def save_acceptance(settings: Any, inp: dict) -> dict:
    """Publish a validated standalone copy without touching the working package."""
    from .cad_generation import _replace_member
    from .runtime_registry.aieng import _copy_valid_package

    try:
        _check_inputs(inp)
        record = {"version": 1, "targets": inp["targets"], "acceptance_id": inp["expected_acceptance_id"]}
        if "static_criteria" in inp:
            record.update(version=2, static_criteria=inp["static_criteria"])
        if "motion_criteria" in inp:
            record.update(version=3, motion_criteria=inp["motion_criteria"])
            record["motion_id"] = _motion_id(record)
        payload = json.dumps(record, allow_nan=False).encode()
        if len(payload) > _MAX_BYTES:
            raise ValueError("Oversized checks")
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {"status": "error", "code": "invalid_acceptance",
                "message": "Use a valid prior ID, unique kind-specific targets and valid optional "
                           "static_criteria and motion_criteria within 64 KiB."}

    pid = inp["project_id"]
    base = project_dir(settings, pid)
    folder = base / "exports"
    if folder.resolve() != settings.projects_root.resolve() / pid / "exports":
        return {"status": "error", "code": "invalid_export_directory"}
    source = require_project_package(settings, pid)
    try:
        with TemporaryDirectory() as work:
            snapshot = Path(work) / "model.aieng"
            _copy_valid_package(source, snapshot)
            with ZipFile(snapshot, "a") as archive:
                existing = _has_record(archive)
                if existing:
                    if inp.get("replace_existing") is not True:
                        return {"status": "error", "code": "acceptance_already_present",
                                "message": "Review fresh cad_validate_targets results. With explicit permission, "
                                           "pass replace_existing=true and the new targets and ID to replace "
                                           "checks only in the exported copy."}
                    try:
                        previous = _read_record(archive)
                    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                        return {"status": "error", "code": "invalid_previous_acceptance",
                                "message": "Cannot replace malformed previous checks."}
                    for key in ("static_criteria", "motion_criteria"):
                        if key in previous and key not in record:
                            return {"status": "error", "code": f"{key}_required",
                                    "message": f"Review and explicitly resupply {key} to replace checks."}
                try:
                    _check_model(archive, record)
                except ValueError:
                    return {"status": "error", "code": "acceptance_mismatch",
                            "message": "Stop and review current geometry, ordered targets and face/body references."}
                if not existing:
                    archive.writestr(MEMBER, payload)
            if existing:
                _replace_member(snapshot, MEMBER, payload)
            folder.mkdir(exist_ok=True)
            destination = folder / f"acceptance-{uuid4().hex}.aieng"
            package_sha256 = _copy_valid_package(snapshot, destination, hash_package=True)
    except (ValueError, OSError):
        return {"status": "error", "code": "save_failed", "message": "Cannot save validated package copy."}
    result = {"status": "completed", "path": str(destination), "acceptance_id": record["acceptance_id"],
              "package_sha256": package_sha256, "warning": _WARNING}
    if "static_criteria" in record or "motion_criteria" in record:
        result["warning"] += " Unverified requirements only, not approval. acceptance_id covers CAD inputs only."
    if "motion_id" in record:
        result["motion_id"] = record["motion_id"]
        result["warning"] += _MOTION_NOTE
    return result
