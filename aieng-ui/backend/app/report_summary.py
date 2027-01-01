"""The first page of the engineering report: the answer, in words for a reader who never saw the project.

Every number is read from the package's recorded evidence. Nothing is decided here that the
evidence does not carry: without a required limit the page gives the margin and no pass or fail.
"""
from __future__ import annotations

import html
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any

_SUPPORTS = {"fixed": "Fixed", "sliding": "Free to slide along the face", "symmetry": "Symmetry", "hinge": "Hinged",
             "partial": "Held in some directions"}
NOT_USABLE = {
    "unreliable_mesh": "Do not use these numbers. The mesh is too coarse, and the real stress is probably higher.",
    "stale_geometry": "Do not use the saved results. They belong to an earlier shape of the part.",
    "geometry_link_mismatch": "Do not use the saved results. They do not belong to this part.",
}
_BUCKLING = "Ideal buckling load / applied load"
_OTHER_RESULTS = {
    "first_natural_frequency_hz": ("First natural frequency", "Hz"),
    # A negative factor belongs to the reversed load.
    "lowest_positive_buckling_factor": (_BUCKLING, ""),
    "max_temperature": ("Highest temperature", ""),
}


def number(value: float) -> str:
    """Three significant digits, without an exponent for everyday sizes."""
    text = f"{value:,.0f}" if abs(value) >= 100 else f"{value:.3g}"
    return text.replace(",", " ")


def _down(ratio: float) -> str:
    """A margin is never rounded up: 0.9996 must not read as 1."""
    digits = 1 if ratio >= 10 else 2
    return f"{math.floor(ratio * 10**digits) / 10**digits:.{digits}f}"


def _direction(vector: list[float]) -> str:
    for axis, value in zip("XYZ", vector):
        if abs(value) > 0.9999:
            return f"{'+' if value > 0 else '−'}{axis}"
    return "direction (" + ", ".join(f"{v:.2f}" for v in vector) + ")"


def _faces(count: int) -> str:
    return "1 face" if count == 1 else f"{count} faces"


def _setup_entries(zf: zipfile.ZipFile, member: str, key: str) -> list[dict[str, Any]]:
    try:
        document = json.loads(zf.read(f"simulation/cae_imports/{member}.json"))
        return [entry for entry in document.get(key) or [] if isinstance(entry, dict)]
    except (KeyError, ValueError, AttributeError):
        return []


def temperature_unit(package: Path) -> str:
    """cae.setup_static takes degrees Celsius; another setup can use any scale."""
    with zipfile.ZipFile(package) as zf:
        entries = [*_setup_entries(zf, "parsed_loads", "loads"),
                   *_setup_entries(zf, "parsed_boundary_conditions", "boundary_conditions")]
    if any("ambient_c" in entry or entry.get("type") == "temperature" and "target_selector" in entry for entry in entries):
        return "°C"
    return "the unit of the applied temperatures"


def setup_in_words(package: Path) -> dict[str, list[str]]:
    """Material, loads and supports of the recorded setup, with equal entries added up."""
    from .cae_setup_intent import describe_load
    from .runtime_registry.cae import _load_magnitude_and_direction

    with zipfile.ZipFile(package) as zf:
        materials = _setup_entries(zf, "parsed_materials", "materials")
        loads = _setup_entries(zf, "parsed_loads", "loads")
        supports = _setup_entries(zf, "parsed_boundary_conditions", "boundary_conditions")

    forces: dict[str, list[float]] = {}  # direction -> [newtons, faces]
    other: dict[str, tuple[str, int]] = {}  # one torque or bearing load is stored once for each of its faces
    for index, load in enumerate(loads):
        if words := describe_load(load):
            words = re.sub(r"\[([^\]]+)\]", lambda m: _direction([float(v) for v in m[1].split(",")]), words)
            key = str(load.get("load_group") or index)
            other[key] = (words, other.get(key, ("", 0))[1] + 1)
            continue
        newtons, direction = _load_magnitude_and_direction(load)
        if newtons is None or direction is None:
            other[str(index)] = ("A load whose size or direction is not recorded", 1)
            continue
        entry = forces.setdefault(_direction(direction), [0.0, 0])
        entry[0] += newtons
        entry[1] += 1
    held: dict[str, int] = {}
    for support in supports:
        if support.get("dof_start") == 11:
            words = f"Temperature {support.get('value')}" + (" °C" if "target_selector" in support else "")
        else:
            words = _SUPPORTS.get(str(support.get("type") or "fixed"), "Held")
        held[words] = held.get(words, 0) + 1
    return {
        "materials": list(dict.fromkeys(str(m.get("name")) for m in materials if m.get("name"))),
        "loads": [f"{number(n)} N towards {along} on {_faces(count)}" for along, (n, count) in forces.items()]
        + [words[0].upper() + words[1:] + ("" if "whole part" in words else f", on {_faces(count)}")
           for words, count in other.values()],
        "supports": [f"{words} on {_faces(count)}" for words, count in held.items()],
    }


def other_results(package: Path) -> list[tuple[str, str]]:
    """Frequencies, buckling factors and temperatures, which the key results leave out."""
    try:
        with zipfile.ZipFile(package) as zf:
            cases = json.loads(zf.read("results/computed_metrics.json")).get("load_cases") or []
        found = []
        for key, (label, unit) in _OTHER_RESULTS.items():
            values = [entry["value"] for case in cases
                      if isinstance(entry := (case.get("metrics") or {}).get(key), dict)
                      and isinstance(entry.get("value"), (int, float))]
            if key == "max_temperature" and values:
                unit = temperature_unit(package)
                unit = unit if unit == "°C" else f"in {unit}"
            if values:
                found.append((label, f"{number(max(values) if key == 'max_temperature' else min(values))} {unit}".strip()))
        return found
    except (KeyError, ValueError, AttributeError, OSError, zipfile.BadZipFile):
        return []


def _headline(payload: dict[str, Any], checks: dict[str, Any], margin: dict[str, Any] | None) -> str:
    analysis = payload.get("analysis") or {}
    tier, items = analysis.get("claim_tier"), checks["items"]
    if tier in NOT_USABLE:
        return NOT_USABLE[tier]
    if analysis.get("hold"):
        return "Do not use the saved results. The part or the setup changed after the calculation."
    if tier != "executed_solver_result":
        if payload.get("overlaps_in_words"):
            return payload["overlaps_in_words"]
        if payload.get("calculation"):
            return "No simulation was run. The result is in the hand calculation below."
        return "This report holds no completed strength calculation."
    if items:
        met = sum(row["verdict"] == "pass" for row in items)
        if checks["verdict"] == "fail":
            return "The part does not meet the required limits."
        if checks["verdict"] == "pass":
            return "The part meets the required limit." if met == 1 else f"The part meets all {met} required limits."
        return f"{met} of {len(items)} required limits are met. The others could not be checked."
    if "step_load_cases" in payload or "load_envelope" in payload:
        return "Several load cases were calculated. Their results are listed on the next pages."
    if margin:
        numbers = (f"The highest stress is {number(margin['peak_von_mises_mpa'])}\u00a0MPa and the yield strength "
                   f"{number(margin['yield_mpa'])}\u00a0MPa.")
        if margin["ratio"] < 1:
            return "The part yields in this calculation. " + numbers
        return "The part stays below yield in this calculation. " + numbers
    if factor := dict(analysis.get("other_results") or []).get(_BUCKLING):
        if float(factor.replace("\u00a0", "").replace(" ", "")) <= 1:
            return "The part buckles under this load, even if it is perfectly straight."
        return f"A perfectly straight part would buckle at {factor} times this load."
    return "The calculation is complete. No limit to compare it with is recorded."


def _cautions(analysis: dict[str, Any], items: list, held_back: list[str]) -> list[str]:
    """What the reader has to know before using the numbers."""
    found = list(held_back)
    study = analysis.get("convergence") or {}
    revision = study.get("geometry_revision")
    results = dict(analysis.get("other_results") or [])
    if _BUCKLING in results:
        found.append("The buckling load is for a perfectly straight part, a centred load and material that does not "
                     "yield. A real part buckles earlier, so use the reduction in your design code.")
    finer = "change the result" if results else "give a higher stress"
    if not study or (revision is not None and revision != analysis.get("current_revision")):
        found.append(f"No mesh study was run for this shape. A finer mesh can {finer}.")
    elif study.get("verdict") != "converged":
        found.append(f"The mesh study did not settle on a value. A finer mesh can {finer}.")
    elif revision is None:
        found.append("The mesh study does not record which shape of the part it used.")
    if analysis.get("peak_singular"):
        found.append("The highest stress lies at a rigidly held face or a sharp inner corner. There the calculated "
                     "value depends on the mesh and can be higher than in the real part.")
    found += [str(text) for text in analysis.get("qualifications") or []
              if "mesh" not in str(text).lower() and "convergence" not in str(text).lower()]
    if not items:
        found.append("No required limit is recorded, so this report does not say pass or fail.")
    if analysis.get("margin"):
        found.append("The calculation covers a constant load. It does not cover fatigue, buckling or the strength of "
                     "screws and welds.")
    return found


def summary_html(payload: dict[str, Any], checks: dict[str, Any], figure_html: str) -> str:
    """The first page. ``figure_html`` is shown with usable results."""
    esc = html.escape
    analysis = payload.get("analysis") or {}
    evidence = payload.get("credibility", {}).get("result_evidence") or {}
    held_back = [str(text) for text in (evidence.get("folded_stress_peaks") or {}).values()]
    margin = None if held_back else analysis.get("margin")
    usable = not analysis.get("hold") and analysis.get("claim_tier") == "executed_solver_result"
    words = analysis.get("in_words") or {}

    rows = [("Material", words.get("materials")), ("Load", words.get("loads")), ("Support", words.get("supports"))]
    if usable and not ("step_load_cases" in payload or "load_envelope" in payload):
        values = evidence.get("key_results") or {}
        for key, label, unit in (("max_von_mises_stress", "Highest stress (von Mises)", "MPa"),
                                 ("max_displacement", "Largest displacement", "mm")):
            metric = values.get(key)
            if isinstance(metric, dict) and isinstance(metric.get("value"), (int, float)):
                rows.append((label, [f"{number(metric['value'])} {metric.get('unit') or unit}"]))
                tension, compression = metric.get("highest_tension_mpa"), metric.get("highest_compression_mpa")
                if tension is not None and compression is not None and tension > 0 > compression:
                    rows.append(("Highest tension and compression", [f"{number(tension)} MPa and {number(-compression)} MPa"]))
        if margin:
            rows += [("Yield strength", [f"{number(margin['yield_mpa'])} MPa"]),
                     ("Safety factor against yield", [_down(margin["ratio"])])]
        rows += [(label, [value]) for label, value in analysis.get("other_results") or []]
    mesh = analysis.get("mesh") or {}
    if usable and mesh.get("element_count"):
        rows.append(("Calculation", ["CalculiX, " + f"{mesh['element_count']:,} elements".replace(",", " ")
                                     + (f" of about {mesh['target_size_mm']:g} mm" if mesh.get("target_size_mm") else "")]))
    table = "".join(f"<tr><th>{esc(label)}</th><td>{'<br>'.join(map(esc, lines))}</td></tr>"
                    for label, lines in rows if lines)
    cautions = _cautions(analysis, checks["items"], held_back) if usable else []
    return (
        f'<section class="summary"><p class="answer">{esc(_headline(payload, checks, margin))}</p>'
        + (f'<table class="facts">{table}</table>' if table else "")
        + ("<h2>Before you use these numbers</h2><ul>" + "".join(f"<li>{esc(c)}</li>" for c in cautions) + "</ul>"
           if cautions else "")
        + (figure_html if usable else "") + "</section>")
