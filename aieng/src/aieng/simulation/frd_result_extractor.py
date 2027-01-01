"""CalculiX FRD result file parser.

Parses CalculiX FRD text format (binary FRD is not supported here).
Extracts DISP (nodal displacement) and S (stress tensor) fields,
computes scalar extrema, and writes results/computed_metrics.json
into a .aieng package.

Limitations:
- Only DISP and S fields are processed.
- Continuation lines (-2) are supported for completeness but rarely needed
  since DISP (4 components) and S (6 components) each fit in one -1 line.
- Binary FRD format is not supported; file must be UTF-8 text.
"""
from __future__ import annotations

import json
import math
import re
import tempfile
from aieng.replace_file import replace_file
from aieng.zip_copy import copy_member
import zipfile
from collections.abc import Iterator
from datetime import datetime
from itertools import groupby
from pathlib import Path
from typing import Any

from ..schema_versions import FRD_COMPUTED_METRICS_SCHEMA
from .field_derivation import principal_range, stress_tensor_from_frd, von_mises
from .parse_once import parse_once

METRICS_PATH = "results/computed_metrics.json"

# What the extrema ARE, stated with the number. CalculiX computes stresses at
# the integration points, extrapolates them to the nodes and averages over the
# elements sharing each node before writing the .frd (ccx manual, *EL FILE), and
# von Mises is then formed from those averaged components here. The peak of an
# averaged nodal field is lower than the integration-point / unaveraged peak at
# a concentration, and it moves with the mesh — see cae.mesh_convergence.
_STRESS_BASIS = (
    "max over nodes of von Mises formed from CalculiX nodal stresses "
    "(integration-point values extrapolated to nodes and averaged over adjacent elements)"
)
_DISP_BASIS = "max over nodes of the nodal displacement magnitude sqrt(D1^2+D2^2+D3^2)"
# CalculiX has no temperature unit: NDTEMP is in whatever scale the applied
# temperature boundary conditions used. Stamping "K" invented one — a setup
# written in degrees Celsius (100 at the root) was reported as 100 K.
_TEMP_UNIT = "as_applied"
_TEMP_BASIS = (
    "max/min over nodes of NDTEMP, in the same scale (degC or K) as the applied "
    "temperature boundary conditions; CalculiX carries no temperature unit"
)
_BINARY_FRD_UNSUPPORTED = (
    "binary or non-UTF-8 FRD files are unsupported by frd_parser_v1; "
    "provide a CalculiX text FRD export before extracting computed metrics"
)


# ---------------------------------------------------------------------------
# FRD parser
# ---------------------------------------------------------------------------

def _format_indicator(lines: list[str]) -> int | None:
    """The FORMAT field of the first ``2C`` / ``100C`` header, or None.

    CalculiX GraphiX manual, "Result Format": FORMAT is 0 = short ASCII
    (data records ``(1X,I2,I5,6E12.5)``), 1 = long ASCII (``(1X,I2,I10,6E12.5)``),
    2 = binary. It is the last integer on both header records.
    """
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("2C") or stripped.startswith("100C"):
            token = stripped.split()[-1] if stripped.split() else ""
            try:
                return int(token)
            except ValueError:
                return None
    return None


def _detect_frd_layout(lines: list[str]) -> tuple[int, int]:
    """Detect the FRD record key/node field widths.

    Returns ``(key_width, node_width)``. CalculiX leads each record with a single
    space + 2-char key (" -4", key_width=3) followed by the node number: I10 in
    the long format ccx writes, I5 in the short format (read from the header's
    FORMAT indicator — guessing I10 for a short-format file read the first value
    into the node id and silently dropped every record). A wider dialect uses
    key_width=6 / node_width=12. Defaults to the wide layout when no tag line is
    found.
    """
    for line in lines:
        stripped = line.lstrip()
        if stripped[:2] in ("-1", "-2", "-3", "-4", "-5"):
            lead = len(line) - len(stripped)
            key_width = lead + 2
            if key_width >= 6:
                return key_width, 12
            return key_width, 5 if _format_indicator(lines) == 0 else 10
    return 6, 12


def _parse_step_header(line: str) -> dict[str, Any] | None:
    """Parse a ``100C`` nodal-results header record (fixed columns).

    Layout (cgx manual): ``'  100','C',6A1,E12.5,I12,20A1,I2,I5,10A1,I2`` =
    KEY, CODE, SETNAME, VALUE, NUMNOD, TEXT, ICTYPE, NUMSTP, ANALYS, FORMAT.
    ICTYPE: 0 static, 1 time step, 2 frequency, 3 load step, 4 user named.
    VALUE is the step time, the eigenfrequency (cycles/time) of a modal step, or
    the buckling factor of a ccx ``*BUCKLE`` mode.
    """
    if not line.strip().startswith("100C"):
        return None
    start = line.index("100C") + 4  # column after CODE
    body = line[start:]
    try:
        value = float(body[6:18])
    except ValueError:
        value = None
    def _int(text: str) -> int | None:
        try:
            return int(text)
        except ValueError:
            return None
    return {
        "value": value,
        "analysis_code": _int(body[50:52]),
        "step_number": _int(body[52:57]),
        "analysis_text": body[57:67].strip() or None,
        "format": _int(body[67:69]),
    }


def _parse_frd_text(text: str) -> list[dict[str, Any]]:
    """Parse FRD text and return a flat list of datasets in file order.

    Each dataset is a dict with:
      - ``field_name``: upper-case field name (e.g. ``'DISP'``, ``'S'``)
      - ``components``: list of component name strings
      - ``node_data``: dict mapping node ID (int) to list of float | None
      - ``step_index``: sequential dataset index within this field
    """
    return [{**dataset, "node_data": dict(dataset["node_data"])}
            for dataset in parse_once(_read_datasets, text)]


def _read_datasets(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    datasets: list[dict[str, Any]] = []
    i = 0
    field_occurrence: dict[str, int] = {}

    # FRD record layout differs between CalculiX output dialects: standard ccx
    # writes a 1-space-led key (" -4"/" -1") with an I10 node field
    # (key_width=3, node_width=10, values from col 13), while some exports use a
    # wider key (key_width=6, node_width=12, values from col 18). Detect the
    # widths once so both parse correctly.
    key_width, node_width = _detect_frd_layout(lines)
    value_start = key_width + node_width

    def _key(text_line: str) -> str:
        return text_line[:key_width].strip()

    step_header: dict[str, Any] | None = None

    while i < len(lines):
        line = lines[i]

        header = _parse_step_header(line)
        if header is not None:
            step_header = header
            i += 1
            continue

        if _key(line) == "-4":
            # The FRD spec gives every result block its own FORMAT flag (on its
            # 100C header), independent of the coordinate block's: a file may
            # store coordinates short (I5) and results long (I10). Read node ids
            # with the width THIS block declares.
            block_value_start = value_start
            if key_width == 3 and step_header and step_header.get("format") in (0, 1):
                block_value_start = key_width + (5 if step_header["format"] == 0 else 10)
            # Field header: "<key>  FIELDNAME  n_components  ..."
            parts = line[key_width:].split()
            if not parts:
                i += 1
                continue
            field_name = parts[0].strip().upper()
            try:
                n_components = int(parts[1]) if len(parts) >= 2 else 0
            except ValueError:
                n_components = 0

            # Read component names from consecutive -5 lines
            i += 1
            component_names: list[str] = []
            while i < len(lines) and _key(lines[i]) == "-5":
                cparts = lines[i][key_width:].split()
                component_names.append(cparts[0].upper() if cparts else "")
                i += 1

            # Read per-node data from -1 and -2 lines
            node_data: dict[int, list[float | None]] = {}
            current_node_id: int | None = None
            complete = False
            duplicate = False
            malformed = False

            while i < len(lines):
                ln = lines[i]
                t = _key(ln)

                if t == "-3":
                    complete = True
                    i += 1
                    break

                if t == "-1":
                    try:
                        current_node_id = int(ln[key_width:block_value_start])
                    except (ValueError, IndexError):
                        malformed = True
                        i += 1
                        continue
                    duplicate |= current_node_id in node_data
                    node_data[current_node_id] = _slice_values(
                        ln, block_value_start, n_components
                    )

                elif t == "-2" and current_node_id is not None:
                    # Continuation line for the same node; -2 lines also carry the
                    # node-ID field before the extra values.
                    already = len(node_data.get(current_node_id, []))
                    remaining = n_components - already
                    if remaining > 0:
                        more = _slice_values(ln, block_value_start, remaining)
                        node_data.setdefault(current_node_id, []).extend(more)
                elif ln.strip():
                    # A missing -3 can otherwise splice the next field's rows
                    # into an apparently complete displacement field.
                    malformed = True

                i += 1

            if field_name == "FORC" and (not complete or duplicate):
                node_data.clear()
            if field_name and node_data:
                occurrence = field_occurrence.get(field_name, 0)
                datasets.append(
                    {
                        "field_name": field_name,
                        "components": component_names,
                        "node_data": node_data,
                        "step_index": occurrence,
                        # The 100C header this block belongs to (None for files
                        # without one). Lets callers group DISP/STRESS of the
                        # same step and recognise eigenmode blocks.
                        "step": step_header,
                    }
                )
                field_occurrence[field_name] = occurrence + 1
                if not complete or duplicate or malformed:
                    datasets[-1]["invalid_block"] = True

        else:
            i += 1

    return datasets


def _read_frd_text(frd_path: Path) -> str:
    try:
        raw = frd_path.read_bytes()
    except OSError as exc:
        raise FileNotFoundError(f"FRD file not found or unreadable: {frd_path}") from exc
    if b"\x00" in raw:
        raise ValueError(_BINARY_FRD_UNSUPPORTED)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(_BINARY_FRD_UNSUPPORTED) from exc


def parse_frd_steps(frd_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Parse a CalculiX FRD text file and return per-field, per-step data.

    Args:
        frd_path: Path to the .frd file.

    Returns:
        Dict keyed by field name; each value is a list of datasets, one per
        step/analysis increment in file order.  Modal/buckling mode shapes and
        multi-step static results therefore appear as successive list entries.
    """
    text = _read_frd_text(frd_path)
    datasets = _parse_frd_text(text)
    fields: dict[str, list[dict[str, Any]]] = {}
    for dataset in datasets:
        fields.setdefault(dataset["field_name"], []).append(dataset)
    return fields


def parse_frd(frd_path: Path) -> dict[str, dict[str, Any]]:
    """Parse a CalculiX FRD text file and return per-field node data.

    Backward-compatible convenience wrapper: returns the **first** dataset for
    each field name. For multi-step files use :func:`parse_frd_steps`.

    Args:
        frd_path: Path to the .frd file.

    Returns:
        Dict keyed by field name (e.g. ``'DISP'``, ``'S'``), each containing:
          - ``components``: list of component name strings
          - ``node_data``: dict mapping node ID (int) to list of float | None
    """
    fields = parse_frd_steps(frd_path)
    return {
        field_name: datasets[0] if datasets else {}
        for field_name, datasets in fields.items()
    }


def _slice_values(line: str, start: int, count: int) -> list[float | None]:
    """Slice up to ``count`` fixed-width 12-char values from ``line[start:]``."""
    # ccx declares a computed total ("ALL") it never writes, so rows end early.
    end = min(start + 12 * count, len(line))
    try:
        written = [float(line[pos:pos + 12]) for pos in range(start, end, 12)]
        return written + [None] * (count - len(written))
    except ValueError:
        pass  # A blank or malformed value: read them one by one.
    values: list[float | None] = []
    pos = start
    while len(values) < count:
        chunk = line[pos:pos + 12] if pos + 12 <= len(line) else line[pos:]
        chunk = chunk.strip()
        if not chunk:
            values.append(None)
        else:
            try:
                values.append(float(chunk))
            except ValueError:
                values.append(None)
        pos += 12
    return values


# ---------------------------------------------------------------------------
# Extrema computation
# ---------------------------------------------------------------------------

def _extract_step_metrics(
    disp_dataset: dict[str, Any] | None,
    stress_dataset: dict[str, Any] | None,
    warnings: list[str],
    temp_dataset: dict[str, Any] | None = None,
    *,
    retain_peaks: bool = False,
    coords: dict[int, tuple[float, float, float]] | None = None,
) -> dict[str, Any]:
    """Return scalar metrics for one FRD step, appending any warnings."""
    metrics: dict[str, Any] = {}
    # A steady-state thermal step carries NDTEMP but no DISP/S — don't emit the
    # structural "field not found" warnings in that case.
    thermal_only = temp_dataset is not None and not disp_dataset and not stress_dataset

    # --- Max displacement ---------------------------------------------------
    if disp_dataset:
        components = disp_dataset["components"]
        node_data = disp_dataset["node_data"]

        all_idx = next((i for i, c in enumerate(components) if c == "ALL"), None)
        d1_idx = next((i for i, c in enumerate(components) if c == "D1"), None)
        d2_idx = next((i for i, c in enumerate(components) if c == "D2"), None)
        d3_idx = next((i for i, c in enumerate(components) if c == "D3"), None)

        max_disp: float | None = None
        retain_disp = retain_peaks and not disp_dataset.get("invalid_block")
        for vals in node_data.values():
            if all_idx is not None and all_idx < len(vals) and vals[all_idx] is not None:
                v: float = abs(float(vals[all_idx]))
            elif (
                d1_idx is not None
                and d2_idx is not None
                and d3_idx is not None
                and all(
                    idx < len(vals) and vals[idx] is not None
                    for idx in (d1_idx, d2_idx, d3_idx)
                )
            ):
                v = math.sqrt(
                    float(vals[d1_idx]) ** 2
                    + float(vals[d2_idx]) ** 2
                    + float(vals[d3_idx]) ** 2
                )
            else:
                retain_disp = False
                continue
            retain_disp = retain_disp and math.isfinite(v)
            if max_disp is None or v > max_disp:
                max_disp = v

        if max_disp is not None:
            metrics["max_displacement"] = {
                "value": round(max_disp, 6), "unit": "mm", "basis": _DISP_BASIS,
            }
            if retain_disp:
                metrics["max_displacement"]["_peak"] = max_disp
        else:
            warnings.append(
                "DISP field present but no valid displacement values could be extracted"
            )
    elif not thermal_only:
        warnings.append("DISP field not found in FRD file; max_displacement not computed")

    # --- Max von Mises stress -----------------------------------------------
    if stress_dataset:
        node_data = stress_dataset["node_data"]
        components = stress_dataset.get("components")
        max_vm: float | None = None
        retain_vm = retain_peaks and not stress_dataset.get("invalid_block")
        locations = []
        tensors = []
        for node, vals in node_data.items():
            tensor = stress_tensor_from_frd(components, vals)
            if tensor is None or None in tensor:
                retain_vm = False
                continue
            tensors.append(tensor)
            vm = von_mises(tensor)
            retain_vm = retain_vm and math.isfinite(vm)
            if max_vm is None or vm > max_vm:
                max_vm = vm
                locations.clear()
            if coords and vm == max_vm and node in coords:
                locations.append(coords[node])

        if max_vm is not None:
            metrics["max_von_mises_stress"] = {
                "value": round(max_vm, 4), "unit": "MPa", "basis": _STRESS_BASIS,
            }
            # A hand-calculated bending or membrane stress is a principal stress, not von Mises.
            try:
                tension, compression = principal_range(tensors)
            except (ImportError, ValueError):  # no numpy, which parsing does not need, or a stress that is no number
                pass
            else:
                metrics["max_von_mises_stress"].update(
                    highest_tension_mpa=round(tension, 4), highest_compression_mpa=round(compression, 4))
            if retain_vm:
                metrics["max_von_mises_stress"]["_peak"] = max_vm
            if locations:
                metrics["max_von_mises_stress"]["_peak_locations"] = locations
        else:
            warnings.append(
                "S field present but no valid stress tensor values could be extracted"
            )
    elif not thermal_only:
        warnings.append(
            "S (stress tensor) field not found in FRD file; "
            "max_von_mises_stress not computed"
        )

    # --- Temperature (steady-state thermal) ---------------------------------
    if temp_dataset:
        node_data = temp_dataset["node_data"]
        temps = [
            float(vals[0])
            for vals in node_data.values()
            if vals and vals[0] is not None
        ]
        if temps:
            metrics["max_temperature"] = {
                "value": round(max(temps), 4), "unit": _TEMP_UNIT, "basis": _TEMP_BASIS,
            }
            metrics["min_temperature"] = {
                "value": round(min(temps), 4), "unit": _TEMP_UNIT, "basis": _TEMP_BASIS,
            }
        else:
            warnings.append(
                "NDTEMP field present but no valid temperature values could be extracted"
            )

    return metrics


def _load_case_id_for_step(
    step_index: int,
    *,
    provided_id: str,
    provided_ids: list[str] | None,
    n_steps: int,
) -> str:
    """Pick a load-case id for a given step."""
    if provided_ids is not None and step_index < len(provided_ids):
        return provided_ids[step_index]
    if n_steps == 1:
        return provided_id
    return f"load_case_{step_index + 1:03d}"


_BUCKLING_TYPES = ("buckling", "buckle")


def _step_groups(datasets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group FRD blocks into analysis steps: ``[{step, fields: {name: dataset}}]``.

    When every block carries its ``100C`` header the blocks are grouped by that
    header (step number, step value, analysis type) — the solver's own statement
    of which DISP belongs with which STRESS. Files without headers fall back to
    pairing the n-th block of each field.
    """
    if datasets and all(d.get("step") for d in datasets):
        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for d in datasets:
            h = d["step"]
            key = (h.get("step_number"), h.get("value"), h.get("analysis_code"))
            group = groups.setdefault(key, {"step": h, "fields": {}})
            group["fields"].setdefault(d["field_name"], d)
        return list(groups.values())
    by_field: dict[str, list[dict[str, Any]]] = {}
    for d in datasets:
        by_field.setdefault(d["field_name"], []).append(d)
    n = max((len(v) for v in by_field.values()), default=0)
    return [
        {"step": None, "fields": {name: v[i] for name, v in by_field.items() if i < len(v)}}
        for i in range(n)
    ]


def _eigenmode_kind(step: dict[str, Any] | None, analysis_type: str | None) -> str | None:
    """``"modal"`` / ``"buckling"`` when this step holds an eigenmode, else None.

    ICTYPE 2 is "frequency" in the FRD spec, so a modal mode is recognised from
    the file alone. CalculiX writes ``*BUCKLE`` modes as ICTYPE 4 ("user
    named") with VALUE = the buckling factor, after a VALUE 0 block holding the
    real stress state under the reference load (measured on ccx output). ICTYPE
    4 is not specific to buckling, so a buckling mode is recognised only when
    the caller says the analysis IS buckling.
    """
    if not step:
        return None
    if step.get("analysis_code") == 2:
        return "modal"
    if (
        (analysis_type or "").lower() in _BUCKLING_TYPES
        and step.get("analysis_code") == 4
        and step.get("value") not in (None, 0.0)
    ):
        return "buckling"
    return None


def _eigen_load_case(kind: str, values: list[float], warnings: list[str]) -> dict[str, Any]:
    """One load case carrying the eigenvalues, in the `.dat` extractor's shape."""
    from .dat_result_extractor import _buckling_metrics, _MODAL_NOTE

    basis = "VALUE of each mode's FRD step header (100C record)"
    if kind == "modal":
        return {
            "id": "modal_001",
            "metrics": {
                "natural_frequencies_hz": {
                    "value": [round(v, 6) for v in values], "unit": "Hz",
                    "note": _MODAL_NOTE, "basis": basis,
                },
                "first_natural_frequency_hz": {
                    "value": round(values[0], 6), "unit": "Hz",
                    "note": _MODAL_NOTE, "basis": basis,
                },
            },
        }
    metrics = _buckling_metrics(values, warnings)
    for metric in metrics.values():
        metric["basis"] = basis
    return {"id": "buckling_001", "metrics": metrics}


_DIRECT = "*UNCOUPLEDTEMPERATURE-DISPLACEMENT,DIRECT"


def _unique_static_echo(zf: zipfile.ZipFile, provenance: dict, title: str,
                        stamp: str, headings: list[str]) -> bool:
    # CalculiX 1U records carry 66 bytes. The run suffix can be lost, so
    # require the intact generation stamp and rule out competing run decks.
    width = 66
    if (not title.startswith("AIENG generated solver input - model_id=")
            or not title.isascii() or len(title) <= width
            or headings[:2] != [title[:width].rstrip(), stamp]
            # The generator timestamps provenance after assembling the deck.
            or datetime.fromisoformat(stamp.removeprefix("Generated at: "))
            > datetime.fromisoformat(provenance["generated_at_utc"])):
        return False
    for name in zf.namelist():
        if (name != provenance["solver_input"]
                and re.fullmatch(r"simulation/runs/[^/]+/solver_input\.inp", name)):
            with zf.open(name) as other:
                other.readline()
                other_title = other.readline()[:width].rstrip()
                other_stamp = other.readline()[:width].rstrip()
            if [other_title, other_stamp] == [h.encode() for h in headings[:2]]:
                return False
    return True


def _generated_step(deck: str, text: str, run_id: str, analysis_type: str,
                    zf: zipfile.ZipFile | None = None, provenance: dict | None = None) -> bool:
    # ccx echoes the generated heading. Check both run and generation,
    # since regenerating an input under the same id can leave an old FRD.
    _, title, stamp, _ = deck.split("\n", 3)
    headings = [s[6:].rstrip() for s in text[:512].splitlines() if s.startswith("    1U")]
    if not (title.endswith(" run_id=" + run_id) and stamp.startswith("Generated at: ")):
        return False
    if headings[:2] != [title, stamp]:
        if not (analysis_type == "static" and zf is not None and provenance is not None
                and _unique_static_echo(zf, provenance, title, stamp, headings)):
            return False
    cards = [s.strip().upper().replace(" ", "") for s in deck.splitlines()
             if s.strip().startswith("*") and not s.strip().startswith("**")]
    keywords = [card.split(",")[0] for card in cards]
    allowed = {
        "*HEADING", "*NODE", "*ELEMENT", "*SOLIDSECTION", "*NSET", "*ELSET",
        "*MATERIAL", "*ELASTIC", "*DENSITY", "*BOUNDARY", "*EQUATION",
        "*STEP", "*CLOAD", "*DLOAD", "*NODEFILE", "*ELFILE",
        "*NODEPRINT", "*ELPRINT", "*ENDSTEP",
    }
    procedure = "*STATIC"
    if analysis_type == "modal":
        procedure = "*FREQUENCY,STORAGE=YES" if "*FREQUENCY,STORAGE=YES" in cards else "*FREQUENCY"
        allowed -= {"*CLOAD", "*DLOAD"}
    if analysis_type == "thermal_structural":
        procedure = "*UNCOUPLEDTEMPERATURE-DISPLACEMENT,STEADYSTATE"
        allowed.update({"*CONDUCTIVITY", "*EXPANSION", "*INITIALCONDITIONS", "*CFLUX", "*FILM"})
        if _DIRECT in cards:
            procedure = _DIRECT
            allowed.update({"*SPECIFICHEAT", "*AMPLITUDE"})
            if not {"*DENSITY", "*SPECIFICHEAT"} <= set(cards):
                return False
        # A solved step alone does not establish that thermal strain was set up.
        if ("*CONDUCTIVITY" not in cards
                or not any(re.fullmatch(r"\*EXPANSION,ZERO=[^,]+", card) for card in cards)
                or "*INITIALCONDITIONS,TYPE=TEMPERATURE" not in cards):
            return False
    keyword = procedure.split(",")[0]
    return (
        set(keywords) <= allowed | {keyword}
        and [k for k in keywords if k in {"*STEP", keyword, "*ENDSTEP"}]
        == ["*STEP", keyword, "*ENDSTEP"]
        and procedure in cards and cards[-1] == "*ENDSTEP"
        and re.fullmatch(r"\*STEP(?:,NAME=[^,]+)?", cards[keywords.index("*STEP")]) is not None
    )


def _temperature_sets(deck: str) -> set[str]:
    """Only sets prescribed on DOF 11, not supports or heat-flux loads."""
    names = set()
    in_boundary = False
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            in_boundary = line.upper() == "*BOUNDARY"
        elif in_boundary:
            name, start, end, value = (part.strip() for part in line.split(","))
            if start == end == "11" and math.isfinite(float(value)):
                names.add(name)
            elif not 1 <= int(start) <= int(end) <= 3:
                raise ValueError("Unsupported boundary range")
    return names


def _static_origin(zf: zipfile.ZipFile, provenance: dict, hashes: dict, frd: str) -> dict:
    """Exact retries retain the original deck heading, not the executing run ID."""
    from ..cae_run_comparison import _sha256

    digest = _sha256(zf, provenance["solver_input"])
    if (hashes["solver_input.inp"] != digest or hashes["outputs/result.frd"] != _sha256(zf, frd)
            or provenance.get("geometry_link", {}).get("solver_input_sha256", digest) != digest):
        raise ValueError("Unverified static artifacts")
    seen = {provenance["run_id"].casefold()}
    while "retry_from_run_id" in provenance:
        source = provenance["retry_from_run_id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", source) or source.casefold() in seen:
            raise ValueError("Invalid retry lineage")
        seen.add(source.casefold())
        prefix = f"simulation/runs/{source}/"
        inp = prefix + "solver_input.inp"
        run = json.loads(zf.read(prefix + "solver_run.json"))
        parent = json.loads(zf.read(prefix + "deck_provenance.json"))
        if not (
            run["run_id"] == parent["run_id"] == source
            and run["solver"] == "CalculiX" and run["analysis_type"] == "static"
            and run["state"] == "failed" and run["solved"] is False
            and run["input_files"] == [inp] and parent["solver_input"] == inp
            and _sha256(zf, inp) == digest
            and ("artifact_sha256" not in run or run["artifact_sha256"]["solver_input.inp"] == digest)
            and dict(parent, run_id=provenance["run_id"], solver_input=provenance["solver_input"],
                     retry_from_run_id=source) == provenance
        ):
            raise ValueError("Unverified retry source")
        provenance = parent
    return provenance


def _verified_run(zf: zipfile.ZipFile, run_id: str, analysis_type: str) -> dict:
    prefix = f"simulation/runs/{run_id}/"
    inp = prefix + "solver_input.inp"
    frd = prefix + "outputs/result.frd"
    names = zf.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Unverified solver run")
    units = json.loads(zf.read("manifest.json"))["units"]
    run = json.loads(zf.read(prefix + "solver_run.json"))
    provenance = json.loads(zf.read(prefix + "deck_provenance.json"))
    if not (
        units["length"] == "mm"
        and run["run_id"] == provenance["run_id"] == run_id
        and run["solver"] == "CalculiX" and run["analysis_type"] == analysis_type
        and run["state"] == "completed" and run["solved"] is True
        and run["return_code"] == 0 and run.get("converged") is not False
        and not run.get("errors")
        and datetime.fromisoformat(provenance["generated_at_utc"])
        <= datetime.fromisoformat(run["started_at"])
        and provenance["solver_input"] == inp and run["input_files"] == [inp]
        and isinstance(run["output_files"], list) and frd in run["output_files"]
    ):
        raise ValueError("Unverified solver run")
    if analysis_type == "static" and ("retry_from_run_id" in provenance or "artifact_sha256" in run):
        return _static_origin(zf, provenance, run["artifact_sha256"], frd)
    return provenance


def _signed_regions(selected: list[str], sets: dict, provenance: dict,
                    values: dict, thermal: bool) -> dict:
    regions = {}
    for name in selected:
        ids = sorted(set(sets[name]))
        if not ids:
            return {}
        region = {"node_count": len(ids)}
        targets = provenance.get("setup_nsets", {}).get(name)
        if isinstance(targets, list) and targets and all(isinstance(t, str) and t for t in targets):
            region["targets"] = targets
        elif not thermal:
            return {}
        for axis, component in enumerate(("Ux", "Uy", "Uz")):
            samples = {i: values[i][axis] for i in ids}
            region[component] = {
                op: {"value": samples[node], "node": node}
                for op, node in (("min", min(samples, key=samples.get)),
                                 ("max", max(samples, key=samples.get)))
            }
        regions[name] = region
    return regions


def _cycle_schedule(deck: str) -> tuple[list[float], dict[str, list[float]]]:
    """Recover the output grid and prescribed temperatures from the solved cards."""
    dt = total = reference = math.nan
    initial = name = ""
    zeroes = []
    curves = {}
    varying = {}
    fixed = {}
    card = ""
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            card = line.upper().replace(" ", "")
            if card.startswith("*EXPANSION,ZERO="):
                zeroes.append(float(card.split("=")[1]))
            if card.startswith("*AMPLITUDE"):
                name = card.removeprefix("*AMPLITUDE,NAME=")
                if name in curves:
                    raise ValueError("Duplicate amplitude")
                curves[name] = []
            elif card.startswith("*BOUNDARY") and not re.fullmatch(
                r"\*BOUNDARY(?:,AMPLITUDE=[^,]+)?", card
            ):
                raise ValueError("Unsupported cycle boundary")
            continue
        parts = [v.strip() for v in line.split(",")]
        if card == _DIRECT:
            dt, total = map(float, parts)
        elif card == "*INITIALCONDITIONS,TYPE=TEMPERATURE":
            initial, value = parts
            reference = float(value)
        elif card.startswith("*AMPLITUDE"):
            numbers = list(map(float, parts))
            curves[name].extend(zip(numbers[::2], numbers[1::2], strict=True))
        elif card.startswith("*BOUNDARY"):
            region, start, end, value = parts
            region = region.upper()
            if card == "*BOUNDARY" and 1 <= int(start) <= int(end) <= 3:
                continue
            if start != "11" or end != "11":
                raise ValueError("Unsupported cycle boundary range")
            if card == "*BOUNDARY":
                fixed[region] = float(value)
            elif float(value) == 1 and region not in varying:
                varying[region] = card.split("=")[1]
            else:
                raise ValueError("Invalid amplitude boundary")

    count = round(total / dt)
    if not (dt > 0 and 1 <= count <= 100 and math.isclose(count * dt, total)
            and initial.upper() == "NALL" and math.isfinite(reference)
            and all(value == reference for value in [*zeroes, *fixed.values()])
            and varying and set(varying.values()) == curves.keys()):
        raise ValueError("Invalid cycle grid or reference")
    times = [i * dt for i in range(1, count + 1)]
    prescribed = {key: [reference] * count for key in fixed}
    for key, amplitude in varying.items():
        points = curves[amplitude]
        if (not 2 <= len(points) <= 101 or points[0] != (0, reference)
                or not math.isclose(points[-1][0], total)
                or any(not math.isfinite(v) for pair in points for v in pair)
                or any(not math.isclose(t / dt, round(t / dt)) for t, _ in points)
                or any(a[0] >= b[0] for a, b in zip(points, points[1:]))):
            raise ValueError("Invalid temperature amplitude")
        values = []
        for t in times:
            for (a, x), (b, y) in zip(points, points[1:]):
                if t <= b or math.isclose(t, b):
                    values.append(y if math.isclose(t, b) else x + (y - x) * ((t - a) / (b - a)))
                    break
        prescribed[key] = values
    return times, prescribed


def _cycle_rows(lines: Iterator[str], nodes: dict, width: int, columns: int) -> dict:
    data = {}
    for line in lines:
        if line.strip() == "-3":
            if data.keys() != nodes.keys():
                raise ValueError("Incomplete cycle node coverage")
            return data
        if not line.startswith(" -1"):
            raise ValueError("Malformed cycle row")
        node = int(line[3:3 + width])
        values = _slice_values(line, 3 + width, columns)
        if (node not in nodes or node in data
                or any(v is None or not math.isfinite(v) for v in values)):
            raise ValueError("Invalid cycle node or value")
        data[node] = values
    raise ValueError("Unterminated cycle block")


def _cycle_fields(lines: Iterator[str], nodes: dict) -> Iterator[dict]:
    """Stream generated ccx blocks. Each field must have its OWN time header."""
    for line in lines:
        if line.strip().startswith("2C"):
            coords = _cycle_rows(lines, nodes, 5 if line.split()[-1] == "0" else 10, 3)
            if any(not math.isclose(x, y, rel_tol=6e-6, abs_tol=1e-9)
                   for i in nodes for x, y in zip(nodes[i], coords[i])):
                raise ValueError("Cycle mesh mismatch")
            del coords
            break
        if line.strip().startswith(("100C", "-4")):
            raise ValueError("Missing cycle mesh")
    else:
        raise ValueError("Missing cycle mesh")

    started = False
    for line in lines:
        if line.strip() == "9999":
            if any(s.strip() for s in lines):
                raise ValueError("Trailing cycle data")
            return
        header = _parse_step_header(line)
        if not header:
            if (line.strip().startswith(("-4", "2C"))
                    or started and line.strip() and not line.strip().startswith("1P")):
                raise ValueError("Missing cycle field header")
            continue
        started = True
        field = next(lines, "").split()
        body = line.split("100C", 1)[1]
        if (header["format"] not in (0, 1) or header["analysis_code"] not in (0, 1)
                or int(body[18:30]) != len(nodes)
                or len(field) < 3 or field[0] != "-4"):
            raise ValueError("Invalid cycle field header")
        name, count = field[1], int(field[2])
        if not 1 <= count <= 6:
            raise ValueError("Invalid cycle component count")
        components = []
        for _ in range(count):
            component = next(lines, "").split()
            if len(component) < 2 or component[0] != "-5":
                raise ValueError("Missing cycle component")
            components.append(component[1])
        columns = count - int(components[-1:] == ["ALL"])
        if not 1 <= columns <= 6:
            raise ValueError("Invalid cycle components")
        yield {"step": header, "field_name": name, "components": components,
               "node_data": _cycle_rows(lines, nodes, 5 if header["format"] == 0 else 10, columns)}
    raise ValueError("Missing FRD terminator")


def _cycle_metrics(deck: str, lines: Iterator[str], provenance: dict,
                   source: dict, case_id: str) -> dict:
    from .surface_loads import parse_mesh

    run_id = source["run_id"]
    heading = "".join(next(lines, "") for _ in range(3))
    if not _generated_step(deck, heading, run_id, "thermal_structural"):
        raise ValueError("Cycle deck or FRD heading mismatch")
    times, prescribed = _cycle_schedule(deck)
    nodes, _, sets = parse_mesh(deck, strict_nsets=True)
    sets = {name.upper(): ids for name, ids in sets.items()}
    if not nodes or set(sets["NALL"]) != nodes.keys() or any(not sets[k] for k in prescribed):
        raise ValueError("Invalid cycle sets")
    required = {"DISP", "NDTEMP"}
    if "*ELFILE" in deck.upper().replace(" ", ""):
        required.add("STRESS")
    samples = []
    peaks = {}
    warnings = []
    frames = groupby(_cycle_fields(lines, nodes), key=lambda field: field["step"])
    for index, (header, frame) in enumerate(frames):
        if (index >= len(times) or header["step_number"] not in (1, index + 1)
                or not math.isclose(header["value"], times[index], rel_tol=6e-6)):
            raise ValueError("Unexpected cycle time or step")
        fields = {}
        for dataset in frame:
            name = dataset["field_name"]
            name = {"S": "STRESS", "TEMP": "NDTEMP"}.get(name, name)
            if name in fields or name not in required | {"ERROR"}:
                raise ValueError("Duplicate or unexpected cycle field")
            fields[name] = dataset
        if not required <= fields.keys():
            raise ValueError("Incomplete cycle fields")
        temp, disp = fields["NDTEMP"], fields["DISP"]
        if temp["components"] != ["T"] or any(
            not math.isclose(temp["node_data"][node][0], values[index],
                             rel_tol=6e-6, abs_tol=1e-8)
            for key, values in prescribed.items() for node in sets[key]
        ):
            raise ValueError("Cycle temperatures disagree with solved boundaries")
        if disp["components"] not in (["D1", "D2", "D3"], ["D1", "D2", "D3", "ALL"]):
            raise ValueError("Invalid cycle displacement axes")
        regions = _signed_regions(sorted(prescribed), sets, provenance, disp["node_data"], True)
        samples.append({"time_s": header["value"], "sets": regions})
        metrics = _extract_step_metrics(disp, fields.get("STRESS"), warnings, temp)
        if "STRESS" in required and "max_von_mises_stress" not in metrics:
            raise ValueError("Invalid cycle stress tensor")
        for key, metric in metrics.items():
            choose = min if key.startswith("min_") else max
            peaks[key] = choose(metric, peaks.get(key, metric), key=lambda m: m["value"])
        del fields, temp, disp
    if len(samples) != len(times):
        raise ValueError("Incomplete cycle output")
    for metric in peaks.values():
        metric["basis"] += "; over all recorded cycle increments"
    return {
        "schema_version": FRD_COMPUTED_METRICS_SCHEMA,
        "metrics_source": source,
        "load_cases": [{"id": case_id, "metrics": peaks}],
        "warnings": list(dict.fromkeys(warnings)),
        "thermal_cycle": {
            "run_id": run_id, "frame": "global", "unit": "mm",
            "scope": "signed nodal samples at output increments only, not continuous bounds",
            "samples": samples,
        },
    }


def _package_cycle(package: Path, path: Path, source: dict, case_id: str) -> dict | None:
    run_id = source["run_id"]
    prefix = f"simulation/runs/{run_id}/"
    with zipfile.ZipFile(package) as zf:
        if prefix + "solver_input.inp" not in zf.namelist():
            return None
        deck = zf.read(prefix + "solver_input.inp").decode()
        if _DIRECT not in deck.upper().replace(" ", ""):
            return None
        try:
            provenance = _verified_run(zf, run_id, "thermal_structural")
            with zf.open(prefix + "outputs/result.frd") as stored, path.open("rb") as staged:
                for chunk in iter(lambda: stored.read(1024 * 1024), b""):
                    if staged.read(len(chunk)) != chunk:
                        raise ValueError("Cycle FRD mismatch")
                if staged.read(1):
                    raise ValueError("Trailing staged FRD data")
                staged.seek(0)
                return _cycle_metrics(deck, (line.decode() for line in staged), provenance,
                                      source, case_id)
        except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
            raise ValueError("Unverified thermal cycle") from exc


def _modal_model(zf: zipfile.ZipFile, run_id: str) -> dict | None:
    """Summarize a hash-linked modal deck only if the generated FRD echo agrees."""
    from .static_material_summary import material_evidence
    from .static_mesh_summary import mesh_summary
    from .static_setup_summary import setup_summary
    from .surface_loads import parse_mesh

    prefix = f"simulation/runs/{run_id}/"
    source = prefix + "solver_input.inp"
    try:
        _verified_run(zf, run_id, "modal")
        if json.loads(zf.read("manifest.json"))["units"].get("force") != "N":
            return None
        deck = zf.read(source).decode()
        with zf.open(prefix + "outputs/result.frd") as frd:
            if not _generated_step(deck, frd.read(512).decode(), run_id, "modal"):
                return None
        nodes, elements, sets = parse_mesh(deck, strict_nsets=True)
        mesh = mesh_summary(deck, nodes, elements, analysis_type="modal")
        if "node_count" not in mesh:
            return None  # Incomplete mesh parsing could also corrupt support bounds.
        return {
            "source": source,
            "mesh": mesh,
            **material_evidence(deck, analysis_type="modal"),
            "setup": setup_summary(deck, nodes, sets, analysis_type="modal"),
        }
    except (KeyError, TypeError, ValueError, AttributeError, zipfile.BadZipFile):
        return None


def _bound_mesh(deck: str, coords: dict, text: str, datasets: list[dict]):
    """Check records the general parser can skip, truncate or associate by inheritance."""
    from .archived_forces import _mesh

    lines = text.splitlines()
    count = len(coords)
    start, = [i for i, line in enumerate(lines) if line.lstrip().startswith("2C")]
    if (lines[start].split() not in (["2C", str(count), "0"], ["2C", str(count), "1"])
            or lines[start + count + 1].strip() != "-3"
            or any(i <= 0 for i in coords)):
        raise ValueError("Invalid coordinate records")
    rows = [(start + 1, sum(_detect_frd_layout(lines)))]
    for field, prefix in (("DISP", "D"), ("FORC", "F")):
        data, = [d for d in datasets if d["field_name"] == field]
        index, = [i for i, line in enumerate(lines)
                  if line.lstrip().startswith("-4") and line.split()[1].upper() == field]
        header = lines[index - 1]
        components = [prefix + str(i) for i in range(1, 4)]
        n = len(data["components"])
        fmt = data["step"]["format"]
        if (index <= start + count or not header.lstrip().startswith("100C")
                or header[24:36].strip() != str(count) or fmt not in (0, 1)
                or lines[index].split()[2] != str(n)
                or data["components"] not in (components, components + ["ALL"])):
            raise ValueError("Invalid vector field header")
        rows.append((index + n + 1, 8 if fmt == 0 else 13))
    for first, offset in rows:
        if (lines[first + count].strip() != "-3"
                or any(len(line) < offset + 36 or not line.startswith(" -1")
                       for line in lines[first:first + count])):
            raise ValueError("Incomplete vector records")
    return _mesh(deck, coords, lines)


def _static_model(prefix: str, deck: str, nodes: dict, elements: list, sets: dict) -> dict:
    from .static_material_summary import material_evidence
    from .static_mesh_summary import mesh_summary
    from .static_setup_summary import setup_summary

    mesh = mesh_summary(deck, nodes, elements)
    model = {
        "source": prefix + "solver_input.inp",
        "mesh": mesh,
        **material_evidence(deck),
        "setup": setup_summary(deck, nodes, sets, elements=elements),
        "scope": "Solver mesh and deck under N-mm-s. Mesh mass is an estimate, not CAD mass.",
    }
    material = model["material"]
    if "volume_mm3" in mesh and "density_tonne_per_mm3" in material:
        grams = mesh["volume_mm3"] * material["density_tonne_per_mm3"] * 1e6
        if 0 < grams < math.inf:
            model["mesh_mass_g"] = grams
    return model


def _verified_set_evidence(
    package: Path, run_id: str, frd_path: Path, text: str, datasets: list[dict],
    analysis_type: str, *, include_balance: bool,
) -> dict:
    """Only measure generated runs whose own deck, record and full field agree."""
    from .field_region_extractor import _extract_node_coords_from_frd
    from .surface_loads import parse_mesh

    prefix = f"simulation/runs/{run_id}/"
    try:
        with zipfile.ZipFile(package) as zf:
            provenance = _verified_run(zf, run_id, analysis_type)
            if zf.read(prefix + "outputs/result.frd").decode() != text:
                return {}
            deck = zf.read(prefix + "solver_input.inp").decode()

            if _DIRECT in deck.upper().replace(" ", ""):
                return {}
            if not _generated_step(deck, text, provenance["run_id"], analysis_type, zf, provenance):
                return {}
            if include_balance:
                force_unit = json.loads(zf.read("manifest.json"))["units"].get("force")
        fields = [d for d in datasets if d["field_name"] == "DISP"]
        if (len(fields) != 1 or fields[0]["components"][:3] != ["D1", "D2", "D3"]
                or not text.rstrip().endswith("9999")
                or any(d.get("invalid_block") or not d["step"]
                       or d["step"]["analysis_code"] != 0
                       or d["step"]["step_number"] != 1 or d["step"]["value"] != 1
                       for d in datasets)):
            return {}
        coords = _extract_node_coords_from_frd(frd_path)
        bound_mesh = None
        if include_balance and analysis_type == "static":
            try:
                bound_mesh = _bound_mesh(deck, coords, text, datasets)
            except (ValueError, IndexError):
                # Unsupported topology need not invalidate signed nodal evidence.
                pass
        nodes, elements, sets = bound_mesh or parse_mesh(deck, strict_nsets=True)
        values = fields[0]["node_data"]
        if not bound_mesh and (nodes.keys() != coords.keys() or any(
                not math.isclose(x, y, rel_tol=6e-6, abs_tol=1e-9)
                for i in nodes for x, y in zip(nodes[i], coords[i]))):
            return {}
        if nodes.keys() != values.keys() or any(
                len(v) < 3 or not all(map(math.isfinite, v[:3])) for v in values.values()):
            return {}

        thermal = analysis_type == "thermal_structural"
        if thermal:
            temps = [d for d in datasets if d["field_name"] in {"NDTEMP", "TEMP"}]
            if (len(temps) != 1 or temps[0]["components"] != ["T"]
                    or temps[0]["node_data"].keys() != nodes.keys()
                    or any(not v or not math.isfinite(v[0]) for v in temps[0]["node_data"].values())):
                return {}
            # The solved deck identifies the sets even when mapping entries
            # had no setup IDs. Never infer those IDs from current settings.
            selected = sorted(_temperature_sets(deck))
        else:
            selected = [name for name in provenance["setup_nsets"] if name.startswith("LOAD_")]

        regions = _signed_regions(selected, sets, provenance, values, thermal)
        if not regions:
            return {}
    except (KeyError, TypeError, ValueError, AttributeError, zipfile.BadZipFile):
        # Optional evidence must not prevent legacy/global extraction.
        return {}
    key = "boundary_set_displacements" if thermal else "load_set_displacements"
    evidence = {key: {"run_id": run_id, "unit": "mm", "frame": "global",
                      "scope": "signed nodal samples only, not continuous bounds",
                      "sets": regions}}
    if include_balance and not thermal:
        from .force_balance import force_balance

        evidence["force_balance"] = (
            force_balance(deck, datasets, load_set_names=selected) if force_unit == "N"
            else {"status": "unknown", "reason": "Expected force units in N"}
        )
        balance = evidence["force_balance"]
        if balance["status"] in {"balanced", "unbalanced"} or balance.get("code") == "missing_rf":
            model = _static_model(prefix, deck, nodes, elements, sets)
            evidence["static_model"] = model
            mesh = model["mesh"]
            forces = balance.get("load_sets_n")
            # Curved edges preclude a straight-tet volume, not reference-face bounds.
            if (bound_mesh and balance["status"] == "balanced"
                    and forces and forces == balance.get("uniform_face_loads_n")
                    and any(any(force) for force in forces.values())
                    and all(kind == "C3D10" for _, kind, _ in elements)
                    and (mesh["status"] == "computed" or mesh.get("reason") == "Non-midpoint C3D10 nodes")):
                from .scoped_measurements import _load_set_bounds

                try:
                    evidence["_face_bounds"] = _load_set_bounds(elements, sets, selected, values)
                except (ValueError, ArithmeticError):
                    pass  # Never report partial or overflowed bounds.
    return evidence


def extract_computed_metrics(
    frd_path: Path,
    *,
    load_case_id: str = "load_case_001",
    load_case_ids: list[str] | None = None,
    software: str = "CalculiX",
    source_files: list[str] | None = None,
    run_id: str | None = None,
    analysis_type: str | None = None,
    static_deck: str | None = None,
    run_package: Path | None = None,
    _compare_static_balance: bool = False,
    _retain_peaks: bool = False,
) -> dict[str, Any]:
    """Extract scalar extrema from a CalculiX FRD file.

    Returns a dict matching the ``results/computed_metrics.json`` schema
    (version ``"0.1"``).  Multi-step FRDs produce one load case per step.

    Run-bound DIRECT thermal cycles instead return one load case of extrema
    across all output increments and signed set samples in thermal_cycle.
    Unverified or incomplete cycle evidence raises ValueError.

    Eigenmode steps (modal, and buckling when ``analysis_type`` says so) are not
    reported as ``max_displacement`` / ``max_von_mises_stress``: a mode shape is a
    normalised eigenvector, so its amplitude in "mm" and its "stress" in "MPa"
    are not physical results. Their eigenvalues are reported instead, under the
    same metric names the ``.dat`` extractor uses.

    Args:
        frd_path: Path to the CalculiX ``.frd`` file.
        load_case_id: Load case ID for a single-step result. Ignored when
            ``load_case_ids`` is supplied or when the FRD contains multiple steps.
        load_case_ids: Optional explicit load-case ids, one per FRD step.
        software: Name of the solver software (used in metrics_source).
        source_files: In-package artifact paths to record instead of the
            filesystem path the FRD was staged at. A temp path is useless to
            anyone who opens the package later.
        run_id: The solver run these metrics came from, recorded so an exported
            package can still say which run supports which number.
        analysis_type: The analysis the run performed, when known (e.g. from
            ``solver_run.json``). Needed to recognise buckling modes.
        run_package: Verify signed nodal set samples against this run's artifacts.

    Returns:
        Dict with ``schema_version``, ``metrics_source``, ``load_cases``,
        and ``warnings``.
    """
    # `frd_path` is wherever the caller staged the file — usually a temp
    # directory that no longer exists by the time anyone reads the package. A
    # caller that knows the in-package artifact and the run should say so, or
    # an exported package cannot answer "which run produced this number".
    metrics_source: dict[str, Any] = {
        "tool": "frd_parser_v1",
        "software": software,
        "source_files": list(source_files) if source_files else [str(frd_path)],
    }
    if run_id:
        metrics_source["run_id"] = run_id
    if run_package and run_id and analysis_type == "thermal_structural" and software == "CalculiX":
        cycle = _package_cycle(run_package, frd_path, metrics_source,
                               load_case_ids[0] if load_case_ids else load_case_id)
        if cycle is not None:
            return cycle

    text = _read_frd_text(frd_path)
    datasets = _parse_frd_text(text)
    groups = _step_groups(datasets) or [{"step": None, "fields": {}}]

    warnings: list[str] = []
    # (FRD step index, group) — the index into `load_case_ids` is the step's
    # position in the FILE, so an eigenmode step removed from the physical
    # list must not shift the explicit ids of the steps after it.
    physical: list[tuple[int, dict[str, Any]]] = []
    eigen: dict[str, list[float]] = {}
    for frd_step_index, group in enumerate(groups):
        step = group["step"] or {}
        kind = _eigenmode_kind(group["step"], analysis_type)
        if kind is not None:
            if step.get("value") is not None:
                eigen.setdefault(kind, []).append(float(step["value"]))
            continue
        physical.append((frd_step_index, group))
        if (
            analysis_type is None
            and step.get("analysis_code") == 4
            and step.get("value") not in (None, 0.0)
        ):
            warnings.append(
                f"FRD step {step.get('step_number')} is a 'user named' step (ICTYPE 4) "
                f"with value {step.get('value')}; CalculiX writes *BUCKLE mode shapes "
                "this way. Its magnitudes are reported as-is because the analysis "
                "type was not given — if this is a buckling run they are normalised "
                "mode shapes, not physical results."
            )
    for kind, values in eigen.items():
        warnings.append(
            f"{len(values)} {kind} eigenmode step(s): their DISP/STRESS blocks are "
            "normalised mode shapes, so they are not reported as max_displacement / "
            "max_von_mises_stress; the eigenvalues are reported instead."
        )

    load_cases: list[dict[str, Any]] = []
    n_steps = len(physical)
    coords = None
    if _retain_peaks and analysis_type == "static":
        from .field_region_extractor import _parse_node_coords

        coords = parse_once(_parse_node_coords, text)
    for step_index, (frd_step_index, group) in enumerate(physical):
        fields = group["fields"]
        disp = fields.get("DISP")
        # CalculiX names the stress field "STRESS"; some exports use "S".
        stress = fields.get("S") or fields.get("STRESS")
        # Steady-state heat transfer emits nodal temperature as NDTEMP (some
        # exports use TEMP).
        temp = fields.get("NDTEMP") or fields.get("TEMP")
        case_metrics = _extract_step_metrics(
            disp, stress, warnings, temp, retain_peaks=_retain_peaks, coords=coords,
        )
        if load_case_ids is not None and frd_step_index < len(load_case_ids):
            case_id = load_case_ids[frd_step_index]
        else:
            case_id = _load_case_id_for_step(
                step_index, provided_id=load_case_id, provided_ids=None, n_steps=n_steps,
            )
        load_cases.append({"id": case_id, "metrics": case_metrics})
    for kind, values in eigen.items():
        load_cases.append(_eigen_load_case(kind, values, warnings))
    if (analysis_type or "").lower() in _BUCKLING_TYPES and "buckling" not in eigen:
        from .dat_result_extractor import _NO_POSITIVE

        warnings.append(_NO_POSITIVE)

    evidence = {}
    if (run_package and run_id and analysis_type in ("static", "thermal_structural")
            and software == "CalculiX"):
        evidence = _verified_set_evidence(
            run_package, run_id, frd_path, text, datasets, analysis_type,
            include_balance=_compare_static_balance and static_deck is None,
        )
    if _compare_static_balance and analysis_type == "static" and static_deck is None:
        evidence.setdefault("force_balance", {"status": "unknown", "reason": "Unverified static deck or FRD"})
    elif static_deck is not None or analysis_type == "static":
        from .force_balance import force_balance

        balance = force_balance(static_deck or "", datasets)
        evidence["force_balance"] = balance
        if static_deck is not None and balance["status"] != "balanced":
            warnings.append(f"Static force balance: {balance['status']}. Withhold acceptance.")
    return {
        **evidence,
        "schema_version": FRD_COMPUTED_METRICS_SCHEMA,
        "metrics_source": metrics_source,
        "load_cases": load_cases,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Package write-back
# ---------------------------------------------------------------------------

_SETTINGS_PATH = "simulation/solver_settings.json"


def _package_analysis_type(package_path: Path, run_id: str | None) -> tuple[str | None, str | None]:
    """``(analysis type, member it was read from)`` for the run ``run_id`` produced.

    Only for a run-bound FRD: an external FRD (no ``run_id``) is not described
    by the CURRENT settings — a buckling result read under ``static`` settings
    would turn mode shapes back into physical numbers and silence the
    unknown-analysis warning — so it stays unknown. The run's own record is
    preferred; the current settings are a fallback for runs that recorded no
    type, and the source is returned so that fallback can be made visible.
    """
    if not run_id:
        return None, None
    candidates = [f"simulation/runs/{run_id}/solver_run.json", _SETTINGS_PATH]
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            names = set(zf.namelist())
            for member in candidates:
                if member not in names:
                    continue
                data = json.loads(zf.read(member))
                value = data.get("analysis_type") if isinstance(data, dict) else None
                if isinstance(value, str) and value.strip():
                    return value.strip(), member
    except (zipfile.BadZipFile, OSError, json.JSONDecodeError):
        return None, None
    return None, None


def folded_stress_peaks(
    zf: zipfile.ZipFile, metrics: dict[str, Any], *, _retained_peaks: bool = False,
) -> dict[str, str]:
    """Return case-specific holds; only live extraction can supply trusted locations."""
    from .field_region_extractor import _compute_node_values, _parse_node_coords

    source = metrics.get("metrics_source") or {}
    if not isinstance(source, dict) or source.get("tool") != "frd_parser_v1":
        return {}
    run_id = source.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"[\w.-]+", run_id) or run_id in (".", ".."):
        return {}
    prefix = f"simulation/runs/{run_id}/"
    frd = prefix + "outputs/result.frd"
    files = source.get("source_files") or []
    if not isinstance(files, list) or any(
        isinstance(path, str) and path.lower().endswith(".frd") and path != frd for path in files
    ):
        return {}

    def document(path: str) -> dict:
        try:
            data = json.loads(zf.read(path))
            return data if isinstance(data, dict) else {}
        except (KeyError, ValueError):
            return {}

    mesh = document("simulation/mesh/mesh_metadata.json")
    try:
        folds = mesh["quality"]["jacobian"]["solver_points"]["folded_locations_mm"]
        if not folds or not mesh.get("mesh_sha256"):
            return {}
        provenance = document(prefix + "deck_provenance.json")
        if (provenance.get("run_id", run_id) != run_id
                or provenance["geometry_link"]["mesh_sha256"] != mesh["mesh_sha256"]):
            return {}
        size = provenance["element_size_mm"]
        if not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
            return {}
    except (KeyError, TypeError):
        return {}
    cases = metrics.get("load_cases")
    if not isinstance(cases, list) or not all(isinstance(c, dict) and isinstance(c.get("metrics"), dict)
                                              for c in cases):
        return {}
    holds = {}

    def check(case: dict, peak: float, point: tuple) -> None:
        case_id = case.get("id")
        reading = case["metrics"].get("max_von_mises_stress")
        if not (isinstance(case_id, str) and isinstance(reading, dict)
                and reading.get("value") == round(peak, 4) and reading.get("unit") == "MPa"):
            return
        if any(isinstance(fold, list) and len(fold) == 3 and all(isinstance(n, (int, float)) for n in fold)
               and math.dist(point, fold) <= size for fold in folds):
            holds[case_id] = (
                f"{run_id}, {case_id}: stress peak within one element size of a folded element. "
                "Diagnostic only; refine the mesh and rerun before accepting or quoting the peak."
            )

    try:
        if _retained_peaks:
            for case in cases:
                reading = case["metrics"].get("max_von_mises_stress", {})
                for point in reading.get("_peak_locations", []):
                    check(case, reading["value"], point)
            return holds
        if frd not in zf.namelist():
            # Regions do not identify a step, so never attribute them across cases.
            regions = document("results/field_regions.json")
            if (len(cases) == 1 and regions.get("source_frd") == frd
                    and str(regions.get("field")).upper() in ("S", "STRESS")
                    and regions.get("metric") == "von_mises"):
                for cluster in regions.get("clusters", []):
                    loc = cluster["peak_location"]
                    check(cases[0], cluster["magnitude"]["value"], (loc["x"], loc["y"], loc["z"]))
            return holds
        # Reconstruct the same steps as extract_computed_metrics. A cluster summary
        # can be absent, from another run, or omit one of several tied maxima.
        text = zf.read(frd).decode("utf-8", errors="replace")
        analysis = str(document(prefix + "solver_run.json").get("analysis_type") or "")
        groups = [g for g in _step_groups(_parse_frd_text(text)) if not _eigenmode_kind(g["step"], analysis)]
        coords = parse_once(_parse_node_coords, text)
        if len(cases) == 1 and metrics.get("thermal_cycle"):
            # The single cycle reading is the maximum across all increments.
            cases = cases * len(groups)
        elif len(groups) > 1:
            # The package writer numbers physical steps in FRD order. Match by ID
            # even if the package's case array was later reordered.
            by_id = {c.get("id"): c for c in cases}
            ordered = [by_id.get(f"load_case_{i + 1:03d}") for i in range(len(groups))]
            if all(ordered):
                cases = ordered
        for case, group in zip(cases, groups):
            values, _ = _compute_node_values(group["fields"], "S", "von_mises", coords)
            if values:
                peak = max(values.values())
                for node, value in values.items():
                    if value == peak:
                        check(case, peak, coords[node])
    except (KeyError, TypeError, ValueError):
        # An unreadable field or malformed locations cannot establish proximity.
        return holds
    return holds


def write_computed_metrics_package(
    package_path: Path,
    frd_path: Path,
    *,
    load_case_id: str = "load_case_001",
    software: str = "CalculiX",
    overwrite: bool = True,
    source_files: list[str] | None = None,
    run_id: str | None = None,
    analysis_type: str | None = None,
) -> dict[str, Any]:
    """Extract FRD metrics and write ``results/computed_metrics.json`` into
    the package atomically.

    Args:
        package_path: Path to the ``.aieng`` package.
        frd_path: Path to the CalculiX ``.frd`` file to parse.
        load_case_id: Load case ID for the metrics.
        software: Solver software name.
        overwrite: Replace existing ``computed_metrics.json`` if present.
        analysis_type: The analysis the FRD came from. When omitted for a
            run-bound FRD (``run_id`` given) it is read from the package — the
            run's own ``solver_run.json`` first (what was actually solved), then
            ``simulation/solver_settings.json`` — because ccx writes ``*BUCKLE``
            modes as a generic step type. An external FRD stays unknown.

    Returns:
        The computed metrics dict (same as :func:`extract_computed_metrics`).
    """
    type_source: str | None = None
    if analysis_type is None:
        analysis_type, type_source = _package_analysis_type(package_path, run_id)
    static_deck = None
    if run_id and analysis_type in (None, "static"):
        prefix = f"simulation/runs/{run_id}"
        with zipfile.ZipFile(package_path) as zf:
            try:
                run = json.loads(zf.read(f"{prefix}/solver_run.json"))
                if (isinstance(run, dict) and run.get("state") == "completed"
                        and zf.read(f"{prefix}/outputs/result.frd") == frd_path.read_bytes()):
                    static_deck = zf.read(f"{prefix}/solver_input.inp").decode()
            except (KeyError, ValueError):
                pass
    metrics = extract_computed_metrics(
        frd_path, static_deck=static_deck, load_case_id=load_case_id, software=software,
        source_files=source_files, run_id=run_id, analysis_type=analysis_type,
        run_package=package_path if static_deck or analysis_type == "thermal_structural" else None,
    )
    if analysis_type is None and "force_balance" not in metrics:
        metrics["force_balance"] = {"status": "unknown", "reason": "No matching static run"}
    if type_source == _SETTINGS_PATH:
        # The run recorded no type; the CURRENT settings may postdate it.
        metrics.setdefault("warnings", []).append(
            f"run {run_id} recorded no analysis_type; read as {analysis_type!r} from the "
            f"current {_SETTINGS_PATH}, which may have changed since that run"
        )
    with zipfile.ZipFile(package_path, "r") as zf:
        metrics["warnings"].extend(folded_stress_peaks(zf, metrics).values())
        metrics_bytes = (json.dumps(metrics, indent=2, sort_keys=True) + "\n").encode()
        existing = set(zf.namelist())
        if not overwrite and METRICS_PATH in existing:
            raise FileExistsError(
                f"{METRICS_PATH} already exists; use overwrite=True to replace"
            )
        manifest = json.loads(zf.read("manifest.json")) if "manifest.json" in existing else {}
        members: list[zipfile.ZipInfo] = []
        seen: set[str] = set()
        for info in zf.infolist():
            if info.filename in seen or info.filename in (METRICS_PATH, "manifest.json"):
                continue
            seen.add(info.filename)
            members.append(info)

    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()

    with tempfile.NamedTemporaryFile(
        delete=False, suffix=".aieng", dir=package_path.parent
    ) as tmp:
        tmp_path = Path(tmp.name)

    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as out:
            out.writestr("manifest.json", manifest_bytes)
            with zipfile.ZipFile(package_path) as original:
                for info in members:
                    copy_member(out, info, original)
            out.writestr(METRICS_PATH, metrics_bytes)
        replace_file(tmp_path, package_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    return metrics
