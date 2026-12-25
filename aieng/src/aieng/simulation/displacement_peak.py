"""Read a single static nodal displacement peak from an archived CalculiX run."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from ..cae_run_comparison import _static_run_evidence
from .field_region_extractor import _extract_node_coords_from_frd
from .frd_result_extractor import _detect_frd_layout, _parse_frd_text, _read_frd_text


def _member(archive: ZipFile, name: str) -> bytes:
    matches = [m for m in archive.infolist() if m.filename.casefold() == name.casefold()]
    if not matches:
        raise ValueError(f"Missing archive member: {name}")
    if len(matches) != 1 or matches[0].orig_filename != name:
        raise ValueError(f"Ambiguous archive member: {name}")
    if matches[0].file_size > 512 * 1024**2:
        raise ValueError(f"Archive member exceeds 512 MiB: {name}")
    return archive.read(matches[0])


def _check_static(deck: str) -> None:
    cards = ["".join(s.upper().split()) for s in deck.splitlines()
             if s.lstrip().startswith("*") and not s.lstrip().startswith("**")]
    keys = [c.split(",")[0] for c in cards]
    allowed = {
        "*HEADING", "*NODE", "*ELEMENT", "*SOLIDSECTION", "*NSET", "*ELSET",
        "*MATERIAL", "*ELASTIC", "*DENSITY", "*BOUNDARY", "*EQUATION",
        "*STEP", "*STATIC", "*CLOAD", "*DLOAD", "*NODEFILE", "*ELFILE",
        "*NODEPRINT", "*ELPRINT", "*ENDSTEP",
    }
    if (not set(keys) <= allowed
            or [k for k in keys if k in {"*STEP", "*STATIC", "*ENDSTEP"}]
            != ["*STEP", "*STATIC", "*ENDSTEP"]
            or "*STATIC" not in cards or cards[-1] != "*ENDSTEP"
            or not re.fullmatch(r"\*STEP(?:,NAME=[^,]+)?", cards[keys.index("*STEP")])):
        raise ValueError("Expected one supported static step in the archived solver_input.inp")


def _peak(path: Path) -> tuple[dict, dict, list[str]]:
    lines = _read_frd_text(path).splitlines()
    mesh = [i for i, line in enumerate(lines) if line.lstrip().startswith("2C")]
    fields = [i for i, line in enumerate(lines) if re.match(r"\s*-4\s+DISP\b", line, re.I)]
    if len(mesh) != 1 or len(fields) != 1 or not mesh[0] < fields[0]:
        raise ValueError("Expected exactly one FRD coordinate block and one DISP field")
    start, field = mesh[0], fields[0]
    # Count raw rows too: the coordinate reader skips invalid rows and overwrites duplicates.
    end = next((i for i in range(start + 1, field) if lines[i].strip() == "-3"), None)
    if end is None or not lines[field - 1].strip().startswith("100C"):
        raise ValueError("Incomplete FRD mesh or missing DISP step header")
    count = end - start - 1
    header = lines[field - 1]
    if (not count or lines[start].split()[1:] not in ([str(count), "0"], [str(count), "1"])
            or header[24:36].strip() != str(count)
            or lines[field].split()[2:3] not in (["3"], ["4"])):
        raise ValueError("Invalid FRD mesh or DISP counts")
    # Parse only the requested block. Other fields may have independent layouts.
    stop = next((i for i in range(field + 1, len(lines)) if lines[i].strip() == "-3"), None)
    if stop is None:
        raise ValueError("Unterminated DISP field")
    block = lines[field - 1:stop + 1]
    datasets = _parse_frd_text("\n".join(block))
    if len(datasets) != 1 or datasets[0].get("invalid_block"):
        raise ValueError("Empty, duplicate or malformed DISP records")
    data = datasets[0]
    step = data["step"]
    if (not step or step["analysis_code"] != 0 or step["step_number"] != 1
            or step["analysis_text"] or step["format"] not in (0, 1)
            or step["value"] is None or not math.isfinite(step["value"])):
        raise ValueError("Expected a single static ASCII FRD step")
    components = data["components"]
    if (components not in (["D1", "D2", "D3"], ["D1", "D2", "D3", "ALL"])
            or len(components) != int(lines[field].split()[2])):
        raise ValueError("Expected DISP components D1, D2, D3 and optional ALL")
    # A truncated final E12.5 can still parse as a valid but different float.
    for layout, rows in ((lines, lines[start + 1:end]), (block, block[2 + len(components):-1])):
        width = sum(_detect_frd_layout(layout)) + 3 * 12
        if len(rows) != count or any(len(row) < width for row in rows):
            raise ValueError("Incomplete FRD coordinate or DISP records")
    coords = _extract_node_coords_from_frd(path)
    values = data["node_data"]
    if len(coords) != count or coords.keys() != values.keys():
        raise ValueError("Incomplete or mismatched FRD coordinates and DISP nodes")
    maximum = -1.0
    ties = []
    for node, row in values.items():
        vector = row[:3]
        if (node <= 0 or None in vector or not all(map(math.isfinite, coords[node]))
                or not math.isfinite(magnitude := math.hypot(*vector))):
            raise ValueError("Invalid node, coordinates or displacement vector")
        if magnitude > maximum:
            maximum = magnitude
            ties = [node]
        elif magnitude == maximum:
            ties.append(node)
    ties.sort()
    return {
        "max_magnitude": maximum, "node_count": count, "peak_node_count": len(ties),
        "peak_nodes": [
            {"node_id": n, "vector": values[n][:3], "undeformed_global_xyz": coords[n]}
            for n in ties[:10]
        ],
        "limitations": (
            "Archived nodal DISP only; not a continuous maximum or verification of convergence "
            "or current geometry. Exact magnitude ties at parsed precision; first 10 by node ID."
        ),
    }, coords, lines


def archived_displacement_peak(package: Path, run_id: str) -> dict:
    """Return bounded peak evidence for one exact run, without modifying the package."""
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("Expected a run ID containing only letters, digits, underscores or hyphens")
    prefix = f"simulation/runs/{run_id}/"
    deck = prefix + "solver_input.inp"
    frd = prefix + "outputs/result.frd"
    record = prefix + "solver_run.json"
    with ZipFile(package) as archive:
        text = _member(archive, deck).decode()
        _check_static(text)
        meta = {}
        if record in archive.namelist():
            meta = json.loads(_member(archive, record))
            if (not isinstance(meta, dict) or meta.get("run_id", run_id) != run_id
                    or meta.get("analysis_type", "static") != "static"
                    or meta.get("state", meta.get("status", "completed")) != "completed"
                    or meta.get("solved", True) is not True):
                raise ValueError("Conflicting or unsuccessful solver_run.json")
        manifest = json.loads(_member(archive, "manifest.json"))
        units = manifest.get("units") if isinstance(manifest, dict) else None
        unit = units.get("length") if isinstance(units, dict) else None
        if not isinstance(unit, str) or not unit.strip():
            raise ValueError("Missing manifest length unit")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.frd"
            path.write_bytes(_member(archive, frd))
            evidence = _static_run_evidence(package, archive, run_id, meta, path)
            peak, coords, lines = _peak(path)
            dat = prefix + "outputs/result.dat"
            try:
                from .archived_forces import static_forces

                forces = static_forces(text, units, coords, lines, dat, lambda: _member(archive, dat))
            except Exception:
                # Optional evidence (including corrupt ZIP entries) cannot invalidate DISP.
                forces = {"status": "unavailable", "reason": "Unsupported or inconsistent force evidence"}
            return {
                "run_id": run_id, "frd_member": frd, "static_deck_member": deck,
                "length_unit": unit, "unit_source": "manifest.json:units.length",
                **peak, "static_forces": forces, **evidence,
            }
