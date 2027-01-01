"""The target ``flat`` of ``aieng.convert_file``: a bent sheet as a DXF that a workshop can cut."""

from __future__ import annotations

import json
import math
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from .cad_convert import CadConvertError, _run, to_step

DENSITY = {"steel": 7.85, "stainless steel": 7.9, "aluminium": 2.7}  # g/cm3, usual values for a quote
K_FACTOR = 0.5  # The middle of the sheet. 43 of 56 bent parts in a public set of workshop drawings use it.


def resolve_k_factor(k_factor: Any) -> float:
    """Validate a workshop K factor, defaulting to mid-thickness only for None."""
    if k_factor is None:
        return K_FACTOR
    if isinstance(k_factor, bool) or not isinstance(k_factor, (int, float)) or not 0 <= k_factor <= 1:
        raise ValueError("k_factor must be a number from 0 to 1.")
    return float(k_factor)


def to_flat(source: Path, k_factor: Any = None) -> tuple[bytes, dict[str, Any]]:
    """The DXF and its record. A part without a flat pattern raises ``CadConvertError``."""
    try:
        k = resolve_k_factor(k_factor)
    except ValueError as exc:
        raise CadConvertError("bad_input", str(exc)) from exc
    is_step = source.suffix.lower() in {".step", ".stp"}
    if is_step and not (source.is_absolute() and source.is_file()):
        raise CadConvertError("bad_input", "source_path must be the absolute path of an existing file.")
    data, record = (b"", None) if is_step else to_step(source)
    with tempfile.TemporaryDirectory(prefix="aieng-flat-") as name:
        step, drawing = Path(name) / "part.step", Path(name) / "flat.dxf"
        if is_step:
            shutil.copyfile(source, step)
        else:
            step.write_bytes(data)
        ran = _run([sys.executable, "-I", str(Path(__file__).with_name("flat_pattern.py")), str(step), str(drawing), str(k)],
                   "Unfolding the sheet")
        try:
            said = json.loads(ran.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError) as exc:
            raise CadConvertError("not_converted", f"The sheet could not be unfolded. {ran.stderr.strip()[-200:]}") from exc
        if "problem" in said:
            raise CadConvertError("not_a_sheet", said["problem"])
        drawn = drawing.read_bytes()
    said["sheet"]["weight_kg"] = {name: round(said["sheet"]["volume_mm3"] * density / 1e6, 4) for name, density in DENSITY.items()}
    warnings = list(record["warnings"]) if record else []
    if said["bends"] and k_factor is None:
        shorter = 0.1 * math.pi / 2 * said["sheet"]["thickness_mm"]
        warnings.append(f"K factor {k:g} was used. Ask the workshop for its own: with {k - 0.1:g}, each 90 degree bend gets {shorter:.2f} mm shorter.")
    if said["uneven_holes"]:
        warnings.append(f"{said['uneven_holes']} holes are countersunk, stepped or blind. The drawing shows the smallest diameter of each.")
    elif abs(said["volume_off_percent"]) > 0.05:
        warnings.append("Some cuts are not straight through the sheet. The drawing shows one side only.")
    return drawn, {
        "target": "flat", "source": record["source"] if record else {"name": source.name, "program": "STEP", "read_by": "OpenCASCADE"},
        "sheet": said["sheet"], "bends": said["bends"], "warnings": warnings,
        "not_carried": ["threads, countersinks and embossing", "material and tolerances"],
        "notes": ["Layers: CUT for the outline and holes, BEND_UP and BEND_DOWN for the middle of each bend.",
                  "Up is towards the reader. The drawing is in mm at full size."]}


def page(name: str, record: dict[str, Any]) -> str:
    sheet = record["sheet"]
    lines = [f"# {name}", "", f"Flat pattern of `{record['source']['name']}`.", "", "| Sheet | |", "|---|---|",
             f"| Thickness (mm) | {sheet['thickness_mm']:g} |", f"| Flat size (mm) | {' x '.join(f'{v:g}' for v in sheet['size_mm'])} |",
             f"| Cut length (mm) | {sheet['cut_length_mm']:g} |", f"| Pierces | {sheet['pierces']} |",
             f"| Weight (kg) | {', '.join(f'{kg:g} in {material}' for material, kg in sheet['weight_kg'].items())} |", f"| K factor | {sheet['k_factor']:g} |"]
    if record["bends"]:
        lines += ["", "| Bend | Angle (degrees) | Inner radius (mm) | Length (mm) | Flange, outside (mm) |", "|---|---|---|---|---|",
                  *(f"| {b['direction']} | {b['angle_deg']:g} | {b['inner_radius_mm']:g} | {b['length_mm']:g} | {b.get('flange_outside_mm', '-')} |" for b in record["bends"])]
    for title, items in (("Look at these", record["warnings"]), ("Left out", record["not_carried"]), ("Good to know", record["notes"])):
        if items:
            lines += ["", f"## {title}", "", *(f"- {item}" for item in items)]
    return "\n".join(lines) + "\n"
