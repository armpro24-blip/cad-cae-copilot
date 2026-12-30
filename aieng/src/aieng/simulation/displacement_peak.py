"""Read a single static nodal displacement or stress peak from an archived CalculiX run."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from ..cae_run_comparison import _static_run_evidence
from .field_derivation import stress_tensor_from_frd, von_mises
from .field_region_extractor import _extract_node_coords_from_frd
from .frd_result_extractor import (
    _detect_frd_layout, _parse_frd_text, _parse_step_header, _read_frd_text, folded_stress_peaks,
)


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


def _field(path: Path, name: str) -> tuple[dict, dict, list[str]]:
    stress = name == "STRESS"
    pattern = r"\s*-4\s+(?:STRESS|S)\b" if stress else r"\s*-4\s+DISP\b"
    lines = _read_frd_text(path).splitlines()
    mesh = [i for i, line in enumerate(lines) if line.lstrip().startswith("2C")]
    fields = [i for i, line in enumerate(lines) if re.match(pattern, line, re.I)]
    if len(mesh) != 1 or len(fields) != 1 or not mesh[0] < fields[0]:
        raise ValueError(f"Expected exactly one FRD coordinate block and one {name} field")
    start, field = mesh[0], fields[0]
    # Count raw rows too: the coordinate reader skips invalid rows and overwrites duplicates.
    end = next((i for i in range(start + 1, field) if lines[i].strip() == "-3"), None)
    if end is None or not lines[field - 1].strip().startswith("100C"):
        raise ValueError(f"Incomplete FRD mesh or missing {name} step header")
    count = end - start - 1
    header = lines[field - 1]
    parts = lines[field].split()
    if (not count or lines[start].split()[1:] not in ([str(count), "0"], [str(count), "1"])
            or header[24:36].strip() != str(count)
            or len(parts) < 3 or parts[2] not in ({"6"} if stress else {"3", "4"})):
        raise ValueError(f"Invalid FRD mesh or {name} counts")
    # Parse only the requested block. Other fields may have independent layouts.
    stop = next((i for i in range(field + 1, len(lines)) if lines[i].strip() == "-3"), None)
    if stop is None:
        raise ValueError(f"Unterminated {name} field")
    block = lines[field - 1:stop + 1]
    datasets = _parse_frd_text("\n".join(block))
    if len(datasets) != 1 or datasets[0].get("invalid_block"):
        raise ValueError(f"Empty, duplicate or malformed {name} records")
    data = datasets[0]
    step = data["step"]
    if (not step or step["analysis_code"] != 0 or step["step_number"] != 1
            or step["analysis_text"] or step["format"] not in (0, 1)
            or step["value"] is None or not math.isfinite(step["value"])):
        raise ValueError("Expected a single static ASCII FRD step")
    components = data["components"]
    if stress:
        if data["field_name"] not in ("STRESS", "S"):
            raise ValueError("Invalid stress field header")
        for line in lines:
            other = _parse_step_header(line)
            if other and any(other[k] != step[k] for k in ("analysis_code", "step_number", "analysis_text", "value")):
                raise ValueError("Conflicting FRD steps")
        if len(components) != 6 or not all(components):
            raise ValueError("Expected six named stress components")
    elif (components not in (["D1", "D2", "D3"], ["D1", "D2", "D3", "ALL"])
            or len(components) != int(parts[2])):
        raise ValueError(f"Expected {name} components D1, D2, D3 and optional ALL")
    # A truncated final E12.5 can still parse as a valid but different float.
    for layout, rows, columns in (
        (lines, lines[start + 1:end], 3),
        (block, block[2 + len(components):-1], 6 if stress else 3),
    ):
        width = sum(_detect_frd_layout(layout)) + columns * 12
        if len(rows) != count or any(len(row) < width or (stress and row[width:].strip()) for row in rows):
            raise ValueError(f"Incomplete FRD coordinate or {name} records")
    coords = _extract_node_coords_from_frd(path)
    values = data["node_data"]
    if len(coords) != count or coords.keys() != values.keys():
        raise ValueError(f"Incomplete or mismatched FRD coordinates and {name} nodes")
    return data, coords, lines


def _peak(path: Path) -> tuple[dict, dict, list[str]]:
    data, coords, lines = _field(path, "DISP")
    return _displacement_summary(data["node_data"], coords), coords, lines


def _displacement_summary(values: dict, coords: dict) -> dict:
    count = len(values)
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
    }


def _stress_peak(path: Path, archive: ZipFile, run_id: str) -> dict:
    data, coords, _ = _field(path, "STRESS")
    maximum = -1.0
    ties = []
    for node, row in data["node_data"].items():
        tensor = stress_tensor_from_frd(data["components"], row)
        if (node <= 0 or not all(map(math.isfinite, coords[node]))
                or tensor is None or None in tensor or not all(map(math.isfinite, tensor))):
            raise ValueError("Invalid node, coordinates or stress tensor")
        try:
            value = von_mises(tensor)
        except OverflowError as exc:
            raise ValueError("Stress exceeds numeric range") from exc
        if not math.isfinite(value):
            raise ValueError("Nonfinite von Mises stress")
        if value > maximum:
            maximum = value
            ties = [node]
        elif value == maximum:
            ties.append(node)
    ties.sort()
    # Check every tied location, including those omitted from the bounded reply.
    reading = {"value": round(maximum, 4), "unit": "MPa", "_peak_locations": [coords[n] for n in ties]}
    holds = folded_stress_peaks(archive, {
        "metrics_source": {"tool": "frd_parser_v1", "run_id": run_id},
        "load_cases": [{"id": "load_case_001", "metrics": {"max_von_mises_stress": reading}}],
    }, _retained_peaks=True)
    return {
        "field": data["field_name"], "step": data["step"], "max_von_mises_mpa": maximum,
        "stress_unit": "MPa", "node_count": len(coords), "peak_node_count": len(ties),
        "peak_nodes": [{"node_id": n, "undeformed_global_xyz": coords[n]} for n in ties[:10]],
        "warnings": list(holds.values()),
        "limitations": (
            "Diagnostic only; global archived nodal peak, not integration-point or continuous stress, "
            "convergence, current geometry verification or acceptance. Exact ties at parsed precision; "
            "first 10 by node ID. Absence of fold warnings does not establish mesh quality."
        ),
    }


def _response_set(archive: ZipFile, prefix: str, meta: dict, units: dict, evidence: dict) -> str | None:
    """Require one archived binding and the verified complete uniform traction block."""
    try:
        (name, region), = evidence["load_set_displacements"]["sets"].items()
        target, = region["targets"]
        balance = evidence["force_balance"]
        model = evidence["static_model"]
        mesh = model["mesh"]
        if (units.get("stress") != "MPa" or meta.get("status", "completed") != "completed"
                or meta.get("solver") != "CalculiX" or meta.get("solved") is not True
                or meta.get("return_code") != 0
                or balance["status"] != "balanced" or set(balance["uniform_face_loads_n"]) != {name}
                or balance["load_sets_n"] != balance["uniform_face_loads_n"]
                or model["setup"]["status"] != "available"
                or model.get("elasticity", model["material"])["status"] != "reported"
                or (mesh["status"] != "computed" and mesh.get("reason") != "Non-midpoint C3D10 nodes")):
            return None
        outputs = [n for n in archive.namelist() if n.casefold().startswith(prefix.casefold() + "outputs/")
                   and n.lower().endswith(".frd")]
        provenance = json.loads(_member(archive, prefix + "deck_provenance.json"))
        faces = provenance["setup_bindings"][target]
        declared = [n for n in meta["output_files"] if isinstance(n, str) and n.lower().endswith(".frd")]
        if (declared == outputs == [prefix + "outputs/result.frd"] and isinstance(faces, list)
                and len(faces) == 1 and isinstance(faces[0], str) and faces[0].strip()):
            return name
    except (KeyError, TypeError, ValueError):
        pass
    return None


def archived_displacement_peak(package: Path, run_id: str) -> dict:
    """Return bounded peak evidence for one exact run, without modifying the package."""
    return _archived_peak(package, run_id, "DISP")


def archived_stress_peak(package: Path, run_id: str, *, include_static_setup: bool = False) -> dict:
    """Return archived nodal von Mises evidence, optionally with static model and force balance."""
    return _archived_peak(package, run_id, "STRESS", include_static_setup=include_static_setup)


def _archived_peak(package: Path, run_id: str, field: str, *, include_static_setup: bool = False) -> dict:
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
        stress = field == "STRESS"
        names = archive.namelist()
        if stress:
            for member in (record, prefix + "deck_provenance.json", "simulation/mesh/mesh_metadata.json"):
                matches = [n for n in names if n.casefold() == member.casefold()]
                if matches and matches != [member]:
                    raise ValueError(f"Ambiguous archive member: {member}")
            outputs = [n for n in names if n.casefold().startswith(prefix.casefold() + "outputs/")
                       and n.lower().endswith(".frd")]
            if outputs and outputs != [frd]:
                raise ValueError("Expected one unambiguous archived result.frd")
        if record in names:
            meta = json.loads(_member(archive, record))
            if (not isinstance(meta, dict) or meta.get("run_id", run_id) != run_id
                    or meta.get("analysis_type", "static") != "static"
                    or meta.get("state", meta.get("status", "completed")) != "completed"
                    or (stress and (meta.get("status", "completed") != "completed"
                                    or meta.get("return_code", 0) != 0))
                    or meta.get("solved", True) is not True):
                raise ValueError("Conflicting or unsuccessful solver_run.json")
        manifest = json.loads(_member(archive, "manifest.json"))
        units = manifest.get("units") if isinstance(manifest, dict) else None
        unit = units.get("length") if isinstance(units, dict) else None
        if not isinstance(unit, str) or not unit.strip():
            raise ValueError("Missing manifest length unit")
        if stress and (unit != "mm" or units.get("stress") != "MPa" or units.get("force", "N") != "N"):
            raise ValueError("Expected manifest mm and MPa units with consistent force units")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.frd"
            path.write_bytes(_member(archive, frd))
            if stress:
                peak = _stress_peak(path, archive, run_id)
            evidence = _static_run_evidence(package, archive, run_id, meta, path)
            if stress:
                peak["warnings"].extend(evidence.pop("warnings", []))
                evidence.pop("load_set_displacements", None)
                evidence.pop("load_set_displacement_bounds", None)
                if not include_static_setup:
                    evidence.pop("force_balance", None)
                    evidence.pop("static_model", None)
                return {
                    "run_id": run_id, "frd_member": frd, "static_deck_member": deck,
                    "length_unit": unit, "unit_source": "manifest.json:units.length,units.stress",
                    **peak, **evidence,
                }
            data, coords, lines = _field(path, "DISP")
            values = data["node_data"]
            peak = _displacement_summary(values, coords)
            dat = prefix + "outputs/result.dat"
            try:
                from .archived_forces import static_forces

                forces = static_forces(text, units, coords, lines, dat, lambda: _member(archive, dat),
                                       response_set=_response_set(archive, prefix, meta, units, evidence),
                                       displacements=values)
                if "load_response" in forces:
                    peak["load_response"] = forces.pop("load_response")
            except Exception:
                # Optional evidence (including corrupt ZIP entries) cannot invalidate DISP.
                forces = {"status": "unavailable", "reason": "Unsupported or inconsistent force evidence"}
            return {
                "run_id": run_id, "frd_member": frd, "static_deck_member": deck,
                "length_unit": unit, "unit_source": "manifest.json:units.length",
                **peak, "static_forces": forces, **evidence,
            }
