"""Separate discovery metadata from verified or claim-linked evidence."""

import json
import zipfile
from typing import Any

from ..schema_versions import EVIDENCE_INDEX_SCHEMA
from .evidence_writer import EVIDENCE_INDEX_PATH, _build_evidence_scaffold

CAE_CATALOG_PATH = "results/cae_evidence_catalog.json"


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _read_document(raw: bytes, path: str) -> dict[str, Any]:
    try:
        doc = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(doc, dict):
            raise ValueError("expected a JSON object")
        json.dumps(doc, allow_nan=False)
        return doc
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _by_path(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if (catalog.get("evidence_type") not in ("cae_artifacts", "cae")
            or catalog.get("schema_version", EVIDENCE_INDEX_SCHEMA) != EVIDENCE_INDEX_SCHEMA
            or catalog.keys() - {"schema_version", "evidence_type", "entries"}
            or not isinstance(catalog.get("entries"), list)):
        raise ValueError("Unrecognized CAE evidence catalog")
    by_path = {}
    ids = set()
    for entry in catalog["entries"]:
        if (not isinstance(entry, dict)
                or not all(isinstance(entry.get(k), str) and entry[k].strip()
                           for k in ("path", "id", "kind", "role"))
                or not isinstance(entry.get("exists"), bool)
                or not isinstance(entry.get("supports"), list)
                or not all(isinstance(tag, str) for tag in entry["supports"])
                or ("previous_supports" in entry and (
                    (entry["supports"] != ["audit"] if entry.get("audit_only") else entry["exists"] or entry["supports"])
                    or not isinstance(entry["previous_supports"], list)
                    or not all(isinstance(tag, str) for tag in entry["previous_supports"])
                ))
                or entry.keys() & {"evidence_id", "artifact", "verification", "claim_support", "producer"}):
            raise ValueError("Invalid CAE evidence catalog entry")
        if entry["id"] in ids or entry["path"] in by_path:
            raise ValueError("Duplicate CAE evidence catalog id or path")
        ids.add(entry["id"])
        by_path[entry["path"]] = entry
    return by_path


def read_refresh_evidence(package: zipfile.ZipFile, names: set[str]) -> tuple[bytes, dict[str, Any]]:
    """Validate refresh inputs and preserve canonical ledger bytes verbatim."""
    from ..validate import Level, _validate_evidence_index

    ledger = None
    catalog = {}
    if EVIDENCE_INDEX_PATH in names:
        raw = package.read(EVIDENCE_INDEX_PATH)
        doc = _read_document(raw, EVIDENCE_INDEX_PATH)
        if "entries" in doc:
            if CAE_CATALOG_PATH in names:
                raise ValueError("Ambiguous CAE evidence catalogs")
            catalog = _by_path(doc)
        else:
            try:
                messages = _validate_evidence_index(EVIDENCE_INDEX_PATH, doc, names)
            except (TypeError, AttributeError) as exc:
                raise ValueError(f"Malformed {EVIDENCE_INDEX_PATH}: {exc}") from exc
            for message in messages:
                if message.level is Level.FAIL:
                    raise ValueError(message.text)
            ledger = raw
    if CAE_CATALOG_PATH in names:
        if ledger is None:
            raise ValueError("CAE evidence catalog without canonical ledger")
        catalog = _by_path(_read_document(package.read(CAE_CATALOG_PATH), CAE_CATALOG_PATH))
    if ledger is None:
        # Discovery is not verification. Do not infer task or handoff claims.
        empty = _build_evidence_scaffold(set(), None, None)
        ledger = (json.dumps(empty, indent=2, sort_keys=True) + "\n").encode()
    return ledger, catalog


def refresh_catalog(
    catalog: dict[str, Any],
    previous: dict[str, Any],
    names: set[str],
    definitions: dict[str, tuple[str, str, list[str]]],
) -> None:
    """Retain legacy IDs and annotations, updating presence against final members."""
    entries = _by_path(catalog)
    mark_audit_only({"entries": list(previous.values())}, set())
    entries.update(previous)
    for path, entry in entries.items():
        entry["exists"] = path in names
        if not entry["exists"] and entry["supports"]:
            entry["previous_supports"] = entry["supports"]
            entry["supports"] = []
        elif entry["exists"] and "previous_supports" in entry:
            entry["supports"] = entry.pop("previous_supports")
        elif entry["exists"] and path in definitions and not entry["supports"]:
            entry["supports"] = definitions[path][2]
    catalog["entries"] = list(entries.values())
    _by_path(catalog)


def mark_audit_only(view: dict[str, Any], excluded: set[str]) -> None:
    """Keep provenance visible without crediting a failed solve as numerical support."""
    for key in ("entries", "evidence_items"):
        rows = view.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            artifact = row.get("artifact")
            path = artifact.get("path") if isinstance(artifact, dict) else row.get("path")
            if not isinstance(path, str):
                continue
            if path in excluded:
                row["audit_only"] = True
                if key == "entries" and row.get("exists"):
                    if row.get("supports") != ["audit"]:
                        row["previous_supports"] = row.get("supports", [])
                    row["supports"] = ["audit"]
            elif row.pop("audit_only", False) and "previous_supports" in row:
                row["supports"] = row.pop("previous_supports")


def read_evidence_view(package: zipfile.ZipFile) -> dict[str, Any] | None:
    """Combine the canonical ledger and discovery catalog for reading only."""
    names = package.namelist()
    index = json.loads(package.read(EVIDENCE_INDEX_PATH)) if EVIDENCE_INDEX_PATH in names else None
    if CAE_CATALOG_PATH in names:
        catalog = json.loads(package.read(CAE_CATALOG_PATH))
        index = {**(index or {}), "entries": catalog["entries"]}
    if not isinstance(index, dict):
        return None
    from ..cae_artifact_detector import audit_only_paths

    mark_audit_only(index, audit_only_paths(package))
    return index


def evidence_entries(view: Any) -> list[dict[str, Any]]:
    """Project ledger references and catalog entries for path-based readers."""
    if not isinstance(view, dict):
        return []
    rows = view.get("entries")
    entries = [e for e in rows if isinstance(e, dict)] if isinstance(rows, list) else []
    items = view.get("evidence_items")
    if not isinstance(items, list):
        return entries
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("artifact"), dict):
            entries.append({**item, "path": item["artifact"].get("path"),
                            "id": item.get("evidence_id"), "kind": item.get("evidence_type")})
    return entries
