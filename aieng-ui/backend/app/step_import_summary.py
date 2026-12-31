"""What a STEP import produced, stated so a unit mix-up is visible.

Used by `cae.analyze_step` and `aieng.convert`.
"""
from __future__ import annotations

import json
import re
import zipfile
from io import BytesIO
from typing import Any

from .part_table import part_rows

_SI_LENGTH = re.compile(r"LENGTH_UNIT\(\)[^;]*?SI_UNIT\((\.[A-Z]+\.|\$),\.METRE\.\)")


def _compact(step_bytes: bytes) -> str:
    return re.sub(r"\s+", "", step_bytes.decode("latin-1")).upper()


MAX_LISTED_PARTS = 60


def declared_length_unit(step_bytes: bytes) -> str | None:
    """Legacy record lookup used by CAE validation, not a check for mixed units."""
    return _record_unit(_compact(step_bytes))


def _si_name(prefix: str) -> str:
    return "metre" if prefix == "$" else prefix.strip(".").lower() + "metre"


def _record_unit(text: str) -> str | None:
    named = re.search(r"CONVERSION_BASED_UNIT\('([A-Z]+)'[^;]*?LENGTH_UNIT", text)
    if named:
        return named.group(1).lower()
    si = _SI_LENGTH.search(text)
    return _si_name(si.group(1)) if si else None


def _summary_units(step_bytes: bytes) -> list[str]:
    text = _compact(step_bytes)
    count = text.count("LENGTH_UNIT()")
    if count <= 1:
        unit = _record_unit(text)
        return [unit] if unit else []
    prefixes = _SI_LENGTH.findall(text)
    if len(prefixes) == count and len(set(prefixes)) == 1:
        return [_si_name(prefixes[0])]

    # An SI definition may just be the conversion base for inches. Ask for
    # representation units without transferring the geometry a second time.
    try:
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_Reader
        from OCP.TColStd import TColStd_SequenceOfAsciiString as Units

        reader = STEPControl_Reader()
        if reader.ReadStream("part.step", BytesIO(step_bytes)) != IFSelect_RetDone:
            return []
        lengths = Units()
        reader.FileUnits(lengths, Units(), Units())
        names = {lengths.Value(i + 1).ToCString().strip().lower() for i in range(lengths.Length())}
        return sorted(names) if "" not in names else []
    except Exception:  # Optional unit evidence must not hide imported dimensions.
        return []


def imported_summary(
    package_path: Any, step_bytes: bytes, *, topology: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What the import produced, in mm, and the unit the file declared.

    A unit mix-up scales every result: the same assembly exported as AP203
    declared inches and imported 25.4x the size of its AP214 export
    (5080 x 2210 x 3810 mm). OpenCASCADE converts correctly; only the size,
    stated plainly, lets a reader see that the file itself is wrong.
    """
    units = _summary_units(step_bytes)
    summary: dict[str, Any] = {"declared_length_unit": units[0] if len(units) == 1 else None}
    if len(units) > 1:
        summary["declared_length_units"] = units
        summary["note"] = "The file declares mixed length units. Check size_mm and each body's scale."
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
        if len(boxes) > 1 and (rows := part_rows(topology)):
            summary["parts"] = rows[:MAX_LISTED_PARTS]
            if len(rows) > MAX_LISTED_PARTS:
                summary["parts_not_listed"] = len(rows) - MAX_LISTED_PARTS
    unit = summary["declared_length_unit"]
    if unit and unit != "millimetre":
        summary["note"] = (f"The file declares lengths in {unit}; they were converted to mm. "
                           "Check that size_mm is the part's real size.")
    return summary
