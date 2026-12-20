"""Verify optional saved design reviews against the package, never local paths."""
from __future__ import annotations

import hashlib
import json
import math
import re
import zipfile
import zlib
from collections import Counter
from pathlib import Path
from typing import Any


_REVIEW = "results/design_review.json"
_METRICS = "results/computed_metrics.json"
_STATE = "state/revalidation_status.json"


class _Gap(ValueError):
    pass


def _unique_object(items: list) -> dict:
    result = dict(items)
    if len(result) != len(items):
        raise _Gap("Duplicate key in saved review evidence.")
    return result


def _verified_review(zf: zipfile.ZipFile) -> tuple[dict, bytes]:
    from .simulation_runner import GEOMETRY_STEP_MEMBERS

    counts = Counter(zf.namelist())

    def document(path: str) -> dict:
        if counts[path] != 1 or zf.getinfo(path).file_size > 1024 * 1024:
            raise _Gap(f"Missing, duplicate or oversized {path}.")
        doc = json.loads(zf.read(path), object_pairs_hook=_unique_object)
        if not isinstance(doc, dict):
            raise _Gap(f"Invalid {path}.")
        return doc

    doc = document(_REVIEW)
    run = doc.get("run_id")
    peak = doc.get("peak_mm")
    hashes = doc.get("evidence_sha256")
    if (doc.get("schema_version") != "1.0" or doc.get("field") != "displacement"
            or not isinstance(run, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", run)
            or type(peak) not in (int, float) or not math.isfinite(peak) or peak < 0
            or not isinstance(hashes, dict)):
        raise _Gap("Invalid saved review schema, run or displacement peak.")
    for key in ("title", "decision", "details", "limitations"):
        values = [doc.get(key)] if key in ("title", "decision") else doc.get(key)
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() and s.encode() for s in values):
            raise _Gap(f"Invalid review {key}.")

    base = f"simulation/runs/{run}/"
    frd = base + "outputs/result.frd"
    # A CAD edit can introduce a new preferred STEP without changing source.step.
    current = next((p for p in GEOMETRY_STEP_MEMBERS if counts[p] and zf.getinfo(p).file_size), None)
    required = {"geometry/source.step", current, base + "solver_input.inp", frd, _METRICS}
    if not required <= hashes.keys():
        raise _Gap("Missing current geometry, solver input, metrics or result hash.")
    source = document(_METRICS).get("metrics_source")
    if not isinstance(source, dict) or source.get("run_id") != run:
        raise _Gap("Computed metrics do not identify the reviewed run.")
    files = source.get("source_files")
    if (not isinstance(files, list) or frd not in files
            or any(not isinstance(p, str) or p not in hashes or (p.lower().endswith(".frd") and p != frd)
                   for p in files)):
        raise _Gap("Computed metrics do not link to the reviewed FRD.")

    state = document(_STATE) if _STATE in counts else {}
    revision = state.get("current_geometry_revision", 0)
    validated = state.get("last_validated_geometry_revision")
    if (state.get("requires_revalidation", False) is not False
            or type(revision) is not int or revision < 0
            or validated is not None and validated != revision):
        raise _Gap("Geometry changed or requires revalidation.")
    provenance = base + "deck_provenance.json"
    if provenance in counts:
        deck = document(provenance)
        if deck.get("run_id") != run or deck.get("geometry_revision") != revision:
            raise _Gap("Solver deck does not match the current geometry revision.")

    for path in hashes:
        if (path == _REVIEW or "\\" in path or ":" in path or "\0" in path
                or any(part in ("", ".", "..") for part in path.split("/"))):
            raise _Gap("Unsafe or self-referential review evidence path.")
        if counts[path] != 1 or not zf.getinfo(path).file_size:
            raise _Gap("Missing, empty or duplicate review evidence member.")
    if sum(zf.getinfo(p).file_size for p in hashes) > 512 * 1024**2:
        raise _Gap("Review evidence exceeds the verification size limit.")
    for path, digest in hashes.items():
        if path == frd:
            raw = zf.read(path)
            actual = hashlib.sha256(raw)
        else:
            actual = hashlib.sha256()
            with zf.open(path) as stream:
                while chunk := stream.read(1024 * 1024):
                    actual.update(chunk)
        if not isinstance(digest, str) or digest.lower() != actual.hexdigest():
            raise _Gap("Review evidence hash mismatch; geometry or results changed.")
    if b"\0" in raw:
        raise _Gap("Binary FRD is unsupported.")
    raw.decode("utf-8")
    keys = ("schema_version", "title", "decision", "details", "limitations", "run_id", "field", "peak_mm")
    return {k: doc[k] for k in keys}, raw


def _review_indexed(zf: zipfile.ZipFile) -> bool:
    try:
        manifest = json.loads(zf.read("manifest.json"))
    except (KeyError, ValueError, RecursionError):
        return False
    pending = [manifest]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if _REVIEW in item:
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif item == _REVIEW:
            return True
    return False


def read_design_review(package: Path, aieng_root: Path) -> tuple[dict[str, Any] | None, dict | None, bytes | None]:
    """Return public review, verified displacement and its exact FRD bytes for reuse."""
    from .services.platform_logic import _extract_frd_bytes

    try:
        with zipfile.ZipFile(package) as zf:
            if _REVIEW not in zf.namelist():
                if _review_indexed(zf):
                    raise _Gap("Manifest references missing results/design_review.json.")
                return None, None, None
            doc, raw = _verified_review(zf)
        data = _extract_frd_bytes(package, "disp_magnitude", aieng_root, None, raw)
        if not data or not math.isclose(data["max_value"], doc["peak_mm"], abs_tol=5e-7):
            raise _Gap("Displacement is missing or the FRD peak differs from the saved review.")
        if not all(map(math.isfinite, data["values"])) or not all(
            math.isfinite(v) for point in data["node_coords"] for v in point
        ):
            raise _Gap("Invalid displacement or coordinates in FRD.")
        return {"status": "ready", **doc}, data, raw
    except _Gap as exc:
        reason = str(exc)
    except (ValueError, OverflowError, RuntimeError, OSError, zipfile.BadZipFile, EOFError, zlib.error):
        reason = "Cannot read saved review evidence."
    return {"status": "incomplete", "reason": reason}, None, None
