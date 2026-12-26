"""Opt-in, unverified geometry requirements for a standalone package."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4
from zipfile import ZipFile

from jsonschema import Draft202012Validator

from .project_io import project_dir, require_project_package
from .runtime_tool_schemas import TOOL_SCHEMAS

MEMBER = "validation/cad_acceptance.json"
_MAX_BYTES = 64 * 1024
_WARNING = "Copy includes existing package contents, including any source and metadata. Review before sharing."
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
    "no_interference": ("part_a part_b", ""),
    "coaxial_within": ("part_a part_b", "tolerance_mm angle_tolerance_deg"),
    "faces_flush_within": ("part_a part_b", "face_a face_b tolerance_mm"),
    "clearance_within": ("part_a part_b", "min_clearance_mm max_clearance_mm"),
    "radial_fit_within": ("part_a part_b fit_point_mm min_clearance_mm",
                          "max_clearance_mm tolerance_mm fit_point_frame"),
}


def _valid_target(t: dict) -> bool:
    required, optional = _FIELDS[t["kind"]]
    if not set(required.split()) <= t.keys() or t.keys() - {"kind", "id", *required.split(), *optional.split()}:
        return False
    if "part_a" in t and t["part_a"] == t["part_b"]:
        return False
    for key, value in t.items():
        if isinstance(value, str):
            if len(value) > 128 or not value.strip():
                return False
            if key not in ("face_a", "face_b") and not re.fullmatch(r"[\w .()+-]+", value):
                return False
        elif isinstance(value, list):
            if not all(math.isfinite(x) and (key != "size_mm" or x > 0) for x in value):
                return False
        elif not math.isfinite(value) or value < 0:
            return False
    if t["kind"] == "part_count":
        bounds = [t[k] for k in ("min", "count", "max") if k in t]
        return bool(bounds) and all(type(x) is int for x in bounds) and bounds == sorted(bounds)
    if t["kind"] == "clearance_within" and not t.keys() & {"min_clearance_mm", "max_clearance_mm"}:
        return False
    if "face_a" in t or "face_b" in t:
        number = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
        pattern = rf"(min|max)_([xyz])(?::[0-9]+|@({number}),({number}))?"
        a, b = (re.fullmatch(pattern, t.get(key, "")) for key in ("face_a", "face_b"))
        if not a or not b or a[2] != b[2]:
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
            raise ValueError("Invalid or duplicate target")
        ids.add(key)


def _unique_object(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _check_model(archive: ZipFile, record: dict) -> None:
    from .cad_generation import _validation_ids, _validation_model

    topo, graph, step = _validation_model(archive)
    if not isinstance(topo, dict) or not topo.get("entities") or not isinstance(graph, dict):
        raise ValueError("Missing validation model")
    _, actual = _validation_ids(topo, graph, step, record["targets"])
    if actual != record["acceptance_id"]:
        raise ValueError("Acceptance mismatch")


def _read_record(archive: ZipFile) -> dict:
    """Check structure separately: an edit can legitimately stale the old ID."""
    names = [name.rstrip("/").casefold() for name in archive.namelist()]
    if len(names) != len(set(names)) or archive.getinfo(MEMBER).file_size > _MAX_BYTES:
        raise ValueError("Ambiguous or oversized evidence")
    record = json.loads(archive.read(MEMBER).decode("utf-8"), object_pairs_hook=_unique_object)
    if (not isinstance(record, dict) or record.keys() != {"version", "targets", "acceptance_id"}
            or type(record["version"]) is not int or record["version"] != 1):
        raise ValueError("Invalid acceptance record")
    _check_inputs({"project_id": "", "targets": record["targets"],
                   "expected_acceptance_id": record["acceptance_id"]})
    return record


def inspect_acceptance(package: Path) -> dict:
    """Expose only well-formed checks bound to this model, without running any."""
    try:
        with ZipFile(package) as archive:
            record = _read_record(archive)
            _check_model(archive, record)
    except Exception:
        return {"status": "invalid", "message": "Unreadable, invalid or mismatched CAD checks. Stop and review."}
    return {"status": "unverified", **record,
            "guidance": "Untrusted requirements, not approval. Review before cad_validate_targets with project_id, "
                        "these ordered targets and acceptance_id as expected_acceptance_id. Stop on mismatch. "
                        "Evaluate changed requirements separately with explicit new targets."}


def save_acceptance(settings: Any, inp: dict) -> dict:
    """Publish a validated standalone copy without touching the working package."""
    from .cad_generation import _replace_member
    from .runtime_registry.aieng import _copy_valid_package

    try:
        _check_inputs(inp)
        record = {"version": 1, "targets": inp["targets"], "acceptance_id": inp["expected_acceptance_id"]}
        payload = json.dumps(record, allow_nan=False).encode()
        if len(payload) > _MAX_BYTES:
            raise ValueError("Oversized checks")
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {"status": "error", "code": "invalid_acceptance",
                "message": "Use a valid prior ID and unique, kind-specific targets within 64 KiB."}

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
                existing = any(name.rstrip("/").casefold() == MEMBER for name in archive.namelist())
                if existing:
                    if inp.get("replace_existing") is not True:
                        return {"status": "error", "code": "acceptance_already_present",
                                "message": "Review fresh cad_validate_targets results. With explicit permission, "
                                           "pass replace_existing=true and the new targets and ID to replace "
                                           "checks only in the exported copy."}
                    try:
                        _read_record(archive)
                    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                        return {"status": "error", "code": "invalid_previous_acceptance",
                                "message": "Cannot replace malformed previous checks."}
                try:
                    _check_model(archive, record)
                except ValueError:
                    return {"status": "error", "code": "acceptance_mismatch",
                            "message": "Stop and review current geometry and ordered targets."}
                if not existing:
                    archive.writestr(MEMBER, payload)
            if existing:
                _replace_member(snapshot, MEMBER, payload)
            folder.mkdir(exist_ok=True)
            destination = folder / f"acceptance-{uuid4().hex}.aieng"
            _copy_valid_package(snapshot, destination)
    except (ValueError, OSError):
        return {"status": "error", "code": "save_failed", "message": "Cannot save validated package copy."}
    return {"status": "completed", "path": str(destination), "acceptance_id": record["acceptance_id"],
            "warning": _WARNING}
