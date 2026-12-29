"""What a STEP import produced, stated so a unit mix-up is visible.

Used by `cae.analyze_step` and `aieng.convert`.
"""
from __future__ import annotations

import json
import re
import zipfile
from typing import Any


def declared_length_unit(step_bytes: bytes) -> str | None:
    """The length unit a STEP file declares, or None when it cannot be read."""
    text = re.sub(r"\s+", "", step_bytes.decode("latin-1", "replace")).upper()
    named = re.search(r"CONVERSION_BASED_UNIT\('([A-Z]+)'[^;]*?LENGTH_UNIT", text)
    if named:
        return named.group(1).lower()
    si = re.search(r"LENGTH_UNIT\(\)[^;]*?SI_UNIT\((\.[A-Z]+\.|\$),\.METRE\.\)", text)
    if si:
        prefix = si.group(1).strip(".").lower()
        return "metre" if prefix == "$" else f"{prefix}metre"
    return None


def imported_summary(
    package_path: Any, step_bytes: bytes, *, topology: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What the import produced, in mm, and the unit the file declared.

    A unit mix-up scales every result: the same assembly exported as AP203
    declared inches and imported 25.4x the size of its AP214 export
    (5080 x 2210 x 3810 mm). OpenCASCADE converts correctly; only the size,
    stated plainly, lets a reader see that the file itself is wrong.
    """
    summary: dict[str, Any] = {"declared_length_unit": declared_length_unit(step_bytes)}
    if topology is None:
        try:
            with zipfile.ZipFile(package_path) as zf:
                topology = json.loads(zf.read("geometry/topology_map.json"))
        except (KeyError, OSError, ValueError):
            return summary
    boxes = [e["bounding_box"] for e in topology.get("entities") or []
             if isinstance(e, dict) and e.get("type") == "solid"
             and isinstance(e.get("bounding_box"), list) and len(e["bounding_box"]) == 6]
    if boxes:
        lo = [min(float(b[i]) for b in boxes) for i in range(3)]
        hi = [max(float(b[i + 3]) for b in boxes) for i in range(3)]
        summary["size_mm"] = [round(h - l, 3) for l, h in zip(lo, hi)]
        summary["bodies"] = len(boxes)
    unit = summary["declared_length_unit"]
    if unit and unit != "millimetre":
        summary["note"] = (f"The file declares lengths in {unit}; they were converted to mm. "
                           "Check that size_mm is the part's real size.")
    return summary
