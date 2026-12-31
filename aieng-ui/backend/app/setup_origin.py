"""Where a setup read from another program's file came from, kept in the package beside the setup."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .package_inspection import read_package_json

MEMBER = "simulation/cae_imports/setup_origin.json"
_READ_FIELDS = ("material", "fix", "load")


def record(source: Path, read: dict[str, Any], case: int | None, given: dict[str, Any]) -> dict[str, Any]:
    """``read`` is what ``read_analysis`` returned; ``given`` are the values the caller put in place of the file's."""
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "file": source.name,  # the folder may name a person or a customer
        "sha256": digest,
        "format": read["format"],
        **({"file_case": case} if case is not None else {}),
        "units": read["units"],
        "notes": read["notes"],
        "not_read": read["not_read"],
        "replaced_by_caller": [name for name in _READ_FIELDS if name in given],
        "edited_after_reading": False,
        "read_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }


def load(archive: Any) -> dict[str, Any] | None:
    """The origin of the setup in use. A setup.yaml outranks the one the file supplied."""
    if "simulation/setup.yaml" in archive.namelist():
        return None
    origin = read_package_json(archive, MEMBER)
    return origin if isinstance(origin, dict) else None


def describe(origin: dict[str, Any]) -> list[str]:
    word = "subcase" if origin.get("format") == "nastran" else "step"
    case = f", {word} {origin['file_case']}" if "file_case" in origin else ""
    lines = [f"read from: {origin.get('file')} ({str(origin.get('format')).capitalize()}{case}), "
             f"units {origin.get('units')}"]
    if origin.get("replaced_by_caller"):
        lines.append(f"not from the file, given by the user or agent: {', '.join(origin['replaced_by_caller'])}")
    lines += [f"in the file but not in this setup: {item}" for item in origin.get("not_read") or []]
    lines += [f"note on the file: {note}" for note in origin.get("notes") or []]
    if origin.get("edited_after_reading"):
        lines.append("the setup was edited after it was read from the file")
    return lines
