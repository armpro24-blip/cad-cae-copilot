"""Self-contained engineering report export (#372).

The report is a read-only deliverable assembled from artifacts that already
exist in a project's `.aieng` package. It never runs CAD, mesh, solver, or
post-processing tools, and it never writes back into the package.
"""

from __future__ import annotations

import html
import json
import math
import re
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from aieng.cae_run_comparison import compare_runs, metrics_link_check
from aieng.converters.geometry_targets import _tolerance

from . import report_summary
from .cae_load_cases import read_package_load_cases
from .cae_setup_intent import load_specs, parse_load, parse_supports
from .config import Settings, now_iso
from .package_inspection import needs_revalidation
from .project_io import get_project, resolve_project_path
from .step_load_cases import read_case_screen

REPORT_SCHEMA_VERSION = "0.1"
CLAIM_ADVANCEMENT = "none"
MAX_OVERLAPS = 12  # pictures in one report
RESULTS_SCOPE = (
    "Key results and any yield margin use only the saved metrics extraction, "
    "not a governing envelope across all load cases or runs. "
    "Key results show the global value or the first matching case for each metric."
)

REPORT_BOUNDARY = (
    "This report does not certify design safety. "
    "A qualified engineer must review it before anyone relies on it."
)


def _read_package_member(pkg: Path, member: str) -> bytes | None:
    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            if member not in zf.namelist():
                return None
            return zf.read(member)
    except Exception:
        return None


def _read_package_json(pkg: Path, member: str) -> Any | None:
    raw = _read_package_member(pkg, member)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def _list_package_members(pkg: Path) -> list[str]:
    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            return zf.namelist()
    except Exception:
        return []


def _thumbnail_data_uri(pkg: Path) -> str | None:
    stl = _read_package_member(pkg, "geometry/preview.stl")
    if not stl:
        return None
    try:
        from .cad_generation import render_mesh_thumbnail

        b64 = render_mesh_thumbnail(stl)
    except Exception:
        b64 = None
    if not b64:
        return None
    return f"data:image/png;base64,{b64}"


def _stress_figure(pkg: Path, temperature_unit: str | None = None) -> dict[str, Any] | None:
    """The source run's von Mises picture, or that of its temperatures; None when the run has no such field."""
    try:
        from .result_figure import render_temperature_figure, render_von_mises_figure

        figure = render_temperature_figure(pkg, temperature_unit) if temperature_unit else render_von_mises_figure(pkg)
    except Exception:  # noqa: BLE001 - a picture must never break the report
        return None
    if not figure:
        return None
    return {
        "run_id": figure["run_id"],
        "peak_mpa": figure["peak_mpa"],
        "peak_visible": figure["peak_visible"],
        "data_uri": f"data:image/png;base64,{figure['png_base64']}",
    }


def _setup_figure_uri(pkg: Path) -> str | None:
    try:
        from .result_figure import render_setup_figure

        figure = render_setup_figure(pkg)
    except Exception:  # noqa: BLE001 - a picture must never break the report
        return None
    return f"data:image/png;base64,{figure['png_base64']}" if figure else None


def _stress_figure_html(figure: dict[str, Any] | None, temperature_unit: str | None = None) -> str:
    if not figure:
        return "" if temperature_unit else "<p>No solved stress field in this package.</p>"
    name, unit = ("temperature", temperature_unit) if temperature_unit else ("stress", "MPa")
    where = "The white dot marks the highest value." if figure["peak_visible"] else "The highest value is not visible in this view."
    return (
        f"<figure><img src=\"{html.escape(figure['data_uri'])}\" "
        f"alt=\"{'Temperature' if temperature_unit else 'Von Mises stress'} contour, {html.escape(str(figure['run_id']))}\" />"
        f"<figcaption>Calculated {name} in {html.escape(unit)}. {where}</figcaption></figure>"
    )


def _bom_markdown(settings: Settings, project_id: str) -> tuple[str | None, list[str]]:
    try:
        from .standards_bridge import generate_bom

        result = generate_bom(settings, project_id=project_id, package_path=None, fmt="markdown")
    except Exception as exc:
        return None, [f"BOM generation raised {type(exc).__name__}: {exc}"]
    if result.get("status") != "ok":
        return None, [str(result.get("message") or "BOM unavailable.")]
    markdown = result.get("markdown")
    warnings = [str(item) for item in (result.get("warnings") or [])]
    return re.sub(r"^# .*\n+", "", str(markdown)) if markdown else None, warnings


def _provenance(package_path: Path, result_evidence: dict[str, Any]) -> dict[str, Any]:
    members = _list_package_members(package_path)
    solver_run_paths = sorted(
        path for path in members
        if path.startswith("simulation/runs/") and path.endswith("/solver_run.json")
    )
    deck_paths = sorted(
        path for path in members
        if path.startswith("simulation/runs/") and path.endswith(".inp")
    )
    result_paths = sorted(
        path for path in members
        if path.startswith("simulation/runs/") and (path.endswith(".frd") or path.endswith(".dat"))
    )
    solver_runs: list[dict[str, Any]] = []
    for path in solver_run_paths:
        data = _read_package_json(package_path, path)
        if not isinstance(data, dict):
            data = {}
        solver_runs.append({
            "path": path,
            "solver": data.get("solver") or data.get("solver_name") or data.get("software"),
            "status": data.get("state") or data.get("status"),
            "solved": data.get("solved"),
            "return_code": data.get("return_code"),
            "started_at": data.get("started_at"),
            "finished_at": data.get("finished_at"),
        })
    computed_metrics = result_evidence.get("computed_metrics") if isinstance(result_evidence, dict) else None
    document = computed_metrics.get("document") if isinstance(computed_metrics, dict) else None
    metrics_source = document.get("metrics_source") if isinstance(document, dict) else None
    return {
        "package_path": str(package_path),
        "solver_runs": solver_runs,
        "deck_paths": deck_paths,
        "result_paths": result_paths,
        "computed_metrics_path": "results/computed_metrics.json" if "results/computed_metrics.json" in members else None,
        "metrics_source": (
            _redact_local_paths(metrics_source) if isinstance(metrics_source, dict) else {}
        ),
    }


_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|[\\/]{2}|/)")


def _redact_local_paths(value: Any) -> Any:
    """Replace absolute local paths with their file name, recursively.

    Packages written before solver outputs were stored in-package recorded
    `metrics_source.source_files` as the solve's temp path — the user's home
    directory and Windows account name included. A report is handed on; it
    names the file, not the machine it was solved on.
    """
    if isinstance(value, dict):
        return {key: _redact_local_paths(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_local_paths(item) for item in value]
    if isinstance(value, str) and _ABSOLUTE_PATH.match(value):
        return f"{Path(value.replace(chr(92), '/')).name} (local path, not a package member)"
    return value


def _package_geometry_revision(package_path: Path) -> int:
    """The package's current geometry revision (0 when no edit is recorded)."""
    status = _read_package_json(package_path, "state/revalidation_status.json")
    revision = status.get("current_geometry_revision") if isinstance(status, dict) else None
    return revision if isinstance(revision, int) else 0


def _credibility(settings: Settings, project_id: str, package_path: Path) -> dict[str, Any]:
    try:
        from .routers.evidence import _build_credibility_report

        return _build_credibility_report(settings, project_id, package_path)
    except Exception as exc:
        return {
            "schema_version": "0.1",
            "project_id": project_id,
            "claim_advancement": CLAIM_ADVANCEMENT,
            "summary": {"overall": "unknown"},
            "warnings": [f"Credibility report unavailable: {type(exc).__name__}: {exc}"],
            "missing_evidence": ["Credibility report could not be assembled."],
        }


def _hold_reason(status: dict[str, Any], tier: str | None) -> str | None:
    if tier in ("stale_geometry", "geometry_link_mismatch"):
        return "geometry"
    if not needs_revalidation(status):
        return None
    if (status.get("reason") == "setup_changed" and status.get("requires_revalidation") is True
            and not needs_revalidation({**status, "requires_revalidation": False})):
        return "setup"
    return "geometry"


def _load_requirements(package_path: Path) -> tuple[list[str], bool]:
    try:
        with zipfile.ZipFile(package_path) as zf:
            document = read_package_load_cases(zf)
        lines = []
        cases = (document or {}).get("load_cases", [])
        for case in cases:
            loads = []
            for spec in load_specs(case.get("load")):
                load = parse_load(spec)
                unit = {"pressure": "MPa", "gravity": "g", "torque": "N·m", "mass": "kg", "heat": "W", "convection": "W/(m²·K)"}.get(load["kind"], "N")
                text = f"{load['size']:g} {unit}"
                if load["direction"]:
                    text += f" along {spec.get('direction', load['direction'])}"
                if "ambient_c" in load:
                    text += f" to {load['ambient_c']:g} °C"
                if load["at"]:
                    text += f" on {load['at']}"
                if load["point"]:
                    text += f" at {load['point']} mm"
                loads.append(text)
            line = f"{case['name']}: " + (" + ".join(loads) or "No loads specified")
            for support in parse_supports(case["fix"]):
                kind = f"held along {', '.join(support['axes'])} only" if "axes" in support else support["type"]
                line += f" · {kind} at {support['at']}"
            acceptance = case.get("acceptance", {})
            for key, label, unit in (
                ("max_displacement_mm", "Maximum displacement ≤", " mm"),
                ("max_stress_mpa", "Maximum von Mises stress ≤", " MPa"),
                ("min_safety_factor", "Minimum safety factor ≥", ""),
                ("max_mass_kg", "Mass ≤", " kg"),
            ):
                if key in acceptance:
                    line += f" · {label} {acceptance[key]}{unit}"
            if nodal := acceptance.get("loaded_face_nodal_displacement"):
                line += f" · Each loaded face: maximum nodal |{nodal['component']}| ≤ {nodal['max_abs_mm']} mm"
            lines.append(line)
        return lines, any(case.get("analysis_type", "static") == "static" for case in cases)
    except Exception:  # Invalid requirements must not hide the hold.
        return ["Could not read the recorded load requirements."], False


def _analysis_facts(package_path: Path) -> dict[str, Any]:
    """What a reviewer needs to judge the numbers, read from the package.

    A cold-agent trial handed this report to a "lead" and found it omitted the
    loads and supports, the mesh and its accuracy band, the convergence verdict,
    where the peak stress sits and any margin — and that its header said
    "Credibility: unknown" for an executed solver result. Every fact here is
    read from an artifact the package already records; nothing is recomputed
    beyond the yield / peak-stress ratio, which says what it is.
    """
    facts: dict[str, Any] = {"current_revision": _package_geometry_revision(package_path)}
    linked = False
    try:
        with zipfile.ZipFile(package_path) as zf:
            facts["simplified"] = json.loads(zf.read("geometry/simplification.json"))
    except (KeyError, OSError, ValueError, zipfile.BadZipFile):
        pass
    try:
        from aieng.cae_result_summary import generate_cae_result_summary

        contract = generate_cae_result_summary(package_path).get("result_contract") or {}
        facts["claim_tier"] = contract.get("claim_tier")
        facts["claim_reason"] = contract.get("reason")
        facts["qualifications"] = list(contract.get("qualifications") or [])
        linked, mismatch = metrics_link_check(package_path)
        if mismatch:
            facts["claim_tier"] = "geometry_link_mismatch"
            facts["claim_reason"] = mismatch
    except Exception as exc:  # noqa: BLE001 - a report section must not fail the report
        facts["claim_tier"] = None
        facts["claim_error"] = f"{type(exc).__name__}: {exc}"
    try:
        from .runtime_registry.cae import _describe_cae_setup

        facts["setup_lines"] = _describe_cae_setup(package_path)
    except Exception:  # noqa: BLE001
        facts["setup_lines"] = []
    try:
        facts["in_words"] = report_summary.setup_in_words(package_path)
    except Exception:  # noqa: BLE001 - the technical setup lines remain
        facts["in_words"] = {}
    facts["other_results"] = report_summary.other_results(package_path)

    mesh = _read_package_json(package_path, "simulation/mesh/mesh_metadata.json")
    if isinstance(mesh, dict):
        accuracy = mesh.get("accuracy") if isinstance(mesh.get("accuracy"), dict) else {}
        facts["mesh"] = {
            "target_size_mm": mesh.get("target_size_mm"),
            "element_type": mesh.get("element_type"),
            "element_count": mesh.get("element_count"),
            # A mesh with no accuracy block predates the band; a block with
            # `band: null` records that the mesh could not be judged.
            "accuracy_recorded": isinstance(mesh.get("accuracy"), dict),
            "band": accuracy.get("band"),
            "reason": accuracy.get("reason"),
            "geometry_revision": mesh.get("geometry_revision"),
        }
    convergence = _read_package_json(package_path, "analysis/mesh_convergence_report.json")
    if isinstance(convergence, dict) and convergence.get("overall_verdict"):
        facts["convergence"] = {
            "verdict": convergence.get("overall_verdict"),
            "verdicts": convergence.get("verdicts") or {},
            "mesh_sizes": convergence.get("mesh_sizes") or [],
            "geometry_revision": convergence.get("geometry_revision"),
        }
    regions = _read_package_json(package_path, "results/field_regions.json")
    if isinstance(regions, dict):
        source = str(regions.get("source_frd") or "")
        facts["regions"] = {
            "source_frd": source or None,
            # A temp-file name (extracted before regions recorded their run)
            # cannot be tied to any run in this package.
            "traceable": source.startswith("simulation/runs/"),
            "clusters": [c for c in (regions.get("clusters") or []) if isinstance(c, dict)][:5],
        }
        if regions.get("field") == "stress" and facts["regions"]["traceable"]:
            try:
                from .runtime_registry.cae import _attach_peak_singularity

                judged = json.loads(json.dumps(facts["regions"]["clusters"]))
                _attach_peak_singularity(package_path, judged, [], source)
                highest = max(judged, key=lambda c: (c.get("magnitude") or {}).get("value") or 0, default={})
                facts["peak_singular"] = (highest.get("peak_singularity") or {}).get("singular") is True
            except Exception:  # noqa: BLE001 - not judged
                pass
    status = _read_package_json(package_path, "state/revalidation_status.json")
    hold = _hold_reason(status if isinstance(status, dict) else {}, facts["claim_tier"])
    facts["load_requirements"], has_static_case = _load_requirements(package_path)
    if not hold and has_static_case and not linked:
        hold = "unverified_link"
    if hold:
        facts["hold"] = hold
    facts["margin"] = (
        yield_margin(package_path) if not hold and facts["claim_tier"] == "executed_solver_result" else None
    )
    return facts


def yield_margin(package_path: Path) -> dict[str, Any] | None:
    """Yield strength / peak nodal von Mises, when both are recorded."""
    materials = _read_package_json(package_path, "simulation/cae_imports/parsed_materials.json")
    metrics = _read_package_json(package_path, "results/computed_metrics.json")
    records = materials.get("materials") if isinstance(materials, dict) else None
    if not isinstance(records, list) or len(records) != 1 or not isinstance(metrics, dict):
        return None
    yield_mpa = records[0].get("yield_strength") if isinstance(records[0], dict) else None
    peak = None
    for case in metrics.get("load_cases") or []:
        entry = (case.get("metrics") or {}).get("max_von_mises_stress") if isinstance(case, dict) else None
        value = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(value, (int, float)) and (peak is None or value > peak):
            peak = float(value)
    if not isinstance(yield_mpa, (int, float)) or not peak or peak <= 0:
        return None
    return {
        "material": records[0].get("name"),
        "yield_mpa": float(yield_mpa),
        "peak_von_mises_mpa": peak,
        "ratio": float(yield_mpa) / peak,
    }


def _analysis_html(facts: dict[str, Any]) -> str:
    parts: list[str] = []
    tier = facts.get("claim_tier") or "unknown"
    archived = "Archived " if facts.get("hold") else ""
    parts.append(f"<p><strong>{archived}Claim tier:</strong> <code>{html.escape(str(tier))}</code>"
                 + (f" — {html.escape(str(facts['claim_reason']))}" if facts.get("claim_reason") else "")
                 + "</p>")
    for qualification in facts.get("qualifications") or []:
        parts.append(f"<blockquote>{html.escape(str(qualification))}</blockquote>")
    setup_lines = facts.get("setup_lines") or []
    if facts.get("load_requirements"):
        parts.append("<h3>Authored load cases (loads act together within each case)</h3>")
        parts.append(_html_list(facts["load_requirements"]))
    parts.append("<h3>Active analysis setup</h3>" if facts.get("hold") else "<h3>Setup</h3>")
    parts.append(
        _html_list([str(line) for line in setup_lines])
        if setup_lines else "<p class=\"muted\">No CAE setup recorded.</p>"
    )
    if (left_out := facts.get("simplified")) and left_out.get("removed_count"):
        from .step_simplify import in_words

        parts.append("<h3>Details left out before meshing</h3>" + _html_list(in_words(left_out)))
    mesh = facts.get("mesh")
    parts.append("<h3>Mesh</h3>")
    current = facts.get("current_revision")
    if mesh:
        band = (
            mesh.get("band") or "not judged"
            if mesh.get("accuracy_recorded")
            else "not recorded (mesh predates accuracy bands)"
        )
        parts.append(
            "<p>"
            f"{html.escape(str(mesh.get('element_type') or 'elements'))}, "
            f"{html.escape(str(mesh.get('element_count') or '?'))} elements, "
            f"target size {html.escape(str(mesh.get('target_size_mm') or '?'))} mm; "
            f"accuracy band <code>{html.escape(str(band))}</code>"
            + (f" — {html.escape(str(mesh['reason']))}" if mesh.get("reason") else "")
            + "</p>"
        )
        mesh_revision = mesh.get("geometry_revision")
        if isinstance(mesh_revision, int) and mesh_revision != current:
            parts.append(
                f"<blockquote>This mesh was built for geometry revision {mesh_revision}; "
                f"the design is at revision {html.escape(str(current))}. Re-mesh before "
                "relying on anything above.</blockquote>"
            )
    else:
        parts.append("<p class=\"muted\">No mesh recorded.</p>")
    convergence = facts.get("convergence")
    parts.append("<h3>Mesh convergence</h3>")
    if convergence:
        verdicts = "; ".join(
            f"{html.escape(str(k))}: {html.escape(str(v))}"
            for k, v in sorted((convergence.get("verdicts") or {}).items())
        )
        study_revision = convergence.get("geometry_revision")
        if isinstance(study_revision, int) and study_revision != current:
            scope = (f" <strong>It studied geometry revision {study_revision}; the design is "
                     f"at {html.escape(str(current))}, so it says nothing about this "
                     "result.</strong>")
        elif study_revision is None:
            scope = " It does not record which geometry revision it studied."
        else:
            scope = ""
        parts.append(
            f"<p>Overall <code>{html.escape(str(convergence['verdict']))}</code> over mesh sizes "
            f"{html.escape(str(convergence.get('mesh_sizes')))} mm"
            + (f" ({verdicts})" if verdicts else "")
            + f".{scope}</p>"
        )
    else:
        parts.append("<p class=\"muted\">No convergence study has been run; the result is "
                     "mesh-dependent to an unknown degree.</p>")
    regions = facts.get("regions")
    parts.append("<h3>Archived peaks</h3>" if archived else "<h3>Where the peaks are</h3>")
    if regions and regions.get("clusters"):
        rows = []
        for cluster in regions["clusters"]:
            peak = cluster.get("peak_location") or cluster.get("location") or {}
            magnitude = cluster.get("magnitude") or {}
            rows.append(
                "<tr>"
                f"<td>{html.escape(str(magnitude.get('value')))} {html.escape(str(magnitude.get('unit') or ''))}</td>"
                f"<td>({html.escape(str(peak.get('x')))}, {html.escape(str(peak.get('y')))}, {html.escape(str(peak.get('z')))})"
                + ("" if cluster.get("peak_location") else " centroid")
                + "</td>"
                f"<td>{html.escape(str(cluster.get('cae_target_ref') or '-'))}</td>"
                f"<td>{html.escape(str(cluster.get('feature_ref') or '-'))}</td>"
                "</tr>"
            )
        source = (
            html.escape(str(regions["source_frd"]))
            if regions.get("traceable")
            else "an FRD this package cannot tie to a run (an external file, or an "
                 "extraction from before regions recorded their run) — extracting from a "
                 "run's FRD in the package records which run it is"
        )
        parts.append(
            f"<p class=\"muted\">From {source}. "
            "A peak on a loaded or restrained face is often a load-introduction effect, not the "
            "part's design stress.</p>"
            "<div class=\"table-wrap\"><table><thead><tr><th>Peak</th><th>Location (mm)</th>"
            "<th>Near setup entity</th><th>Feature</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table></div>"
        )
    else:
        parts.append("<p class=\"muted\">No field regions extracted (cae.extract_field_regions).</p>")
    margin = facts.get("margin")
    parts.append("<h3>Margin against yield</h3>")
    if facts.get("hold") == "setup":
        parts.append("<p>Withheld until the active analysis setup is revalidated.</p>")
    elif margin:
        parts.append(
            f"<p>{html.escape(str(margin['material']))}: yield {margin['yield_mpa']:.4g} MPa / peak nodal "
            f"von Mises {margin['peak_von_mises_mpa']:.4g} MPa = <strong>{margin['ratio']:.3g}</strong>. "
            "A static yield ratio on the peak nodal value only: no fatigue, stability or code check, "
            "and no knock-down for the convergence state above.</p>"
        )
    else:
        parts.append(
            "<p class=\"muted\">Not available: needs a result describing the current geometry "
            f"(claim tier is <code>{html.escape(str(facts.get('claim_tier') or 'unknown'))}</code>), "
            "exactly one material with a yield strength, and an extracted peak von Mises "
            "stress.</p>"
        )
    return "\n".join(parts)


def _clean_warnings(warnings: list[str], package_path: Path) -> list[str]:
    """Drop exact repeats and the local absolute package path, keeping order."""
    seen: set[str] = set()
    out: list[str] = []
    for warning in warnings:
        text = str(warning).replace(str(package_path), package_path.name)
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _review_packet(settings: Settings, project_id: str) -> dict[str, Any]:
    from . import review_support_packet

    return review_support_packet.preview_review_support_packet(
        settings,
        project_id,
        {"packet_id": "engineering_report_preview"},
    )


def _status_counts(sections: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for section in sections:
        status = str(section.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def _inline_markdown(text: str) -> str:
    escaped = html.escape(html.unescape(text))  # agents often send &gt; for >
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    return re.sub(r"(?<![\w*])\*(\w(?:[^*\n]*\w)?)\*(?![\w*])", r"<em>\1</em>", escaped)  # not 2*3*4


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.strip()) for cell in cells)


def _render_table(lines: list[str], start: int) -> tuple[str, int]:
    headers = _table_cells(lines[start])
    index = start + 1
    if index >= len(lines) or not _is_table_separator(lines[index]):
        return f"<p>{_inline_markdown(lines[start])}</p>", start + 1
    index += 1
    rows: list[list[str]] = []
    while index < len(lines) and lines[index].strip().startswith("|"):
        rows.append(_table_cells(lines[index]))
        index += 1
    head = "".join(f"<th>{_inline_markdown(cell)}</th>" for cell in headers)
    body_rows = []
    for row in rows:
        padded = row + [""] * max(0, len(headers) - len(row))
        body_rows.append("<tr>" + "".join(f"<td>{_inline_markdown(cell)}</td>" for cell in padded[:len(headers)]) + "</tr>")
    return (
        "<div class=\"table-wrap\"><table><thead><tr>"
        + head
        + "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>",
        index,
    )


def _render_markdown_subset(markdown: str | None, line_break: str = " ") -> str:
    if not markdown:
        return "<p class=\"muted\">No data available.</p>"
    lines = markdown.strip().splitlines()
    blocks: list[str] = []
    paragraph: list[str] = []
    bullets: list[str] = []
    index = 0

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            # Joined first, so that bold text may run over a line end.
            text = _inline_markdown("\n".join(part.strip() for part in paragraph))
            blocks.append(f"<p>{text.replace(chr(10), line_break)}</p>")
            paragraph = []

    def flush_bullets() -> None:
        nonlocal bullets
        if bullets:
            blocks.append("<ul>" + "".join(f"<li>{_inline_markdown(item).replace(chr(10), line_break)}</li>" for item in bullets) + "</ul>")
            bullets = []

    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped:
            flush_paragraph()
            flush_bullets()
            index += 1
            continue
        if stripped.startswith("|"):
            flush_paragraph()
            flush_bullets()
            table_html, index = _render_table(lines, index)
            blocks.append(table_html)
            continue
        if stripped.startswith(("- ", "* ")):
            flush_paragraph()
            bullets.append(stripped[2:].strip())
            index += 1
            continue
        if stripped.startswith("> "):
            flush_paragraph()
            flush_bullets()
            blocks.append(f"<blockquote>{_inline_markdown(stripped[2:].strip())}</blockquote>")
            index += 1
            continue
        if stripped.startswith("### "):
            flush_paragraph()
            flush_bullets()
            blocks.append(f"<h4>{_inline_markdown(stripped[4:].strip())}</h4>")
            index += 1
            continue
        if stripped.startswith("## "):
            flush_paragraph()
            flush_bullets()
            blocks.append(f"<h3>{_inline_markdown(stripped[3:].strip())}</h3>")
            index += 1
            continue
        if bullets and raw[0].isspace():  # the item goes on
            bullets[-1] += f"\n{stripped}"
        else:
            flush_bullets()
            paragraph.append(stripped)
        index += 1

    flush_paragraph()
    flush_bullets()
    return "\n".join(blocks)


_PICTURE = "[picture]"


def _calculation_lines(markdown: str) -> str:
    return "\n".join(f"\n{_PICTURE}\n" if line.strip().lower() == _PICTURE else re.sub(r"^#+ ", "## ", line)
                     for line in markdown.splitlines() if not line.strip().startswith("```"))


def _with_picture(body: str, picture: str | None) -> str:
    """The model over the full width where the text asks for it."""
    image = f'<p class="wide"><img src="{html.escape(picture, quote=True)}" alt="Part" /></p>' if picture else ""
    return body.replace(f"<p>{_PICTURE}</p>", image)


def calculation_workbook(markdown: str) -> tuple[bytes, dict[str, Any], list[str]]:
    """The text as an Excel sheet: a row per line, its tables with lines, plain numbers as numbers, formulas that calculate.

    Also returns what the formulas give, and the cells that look like formulas but are text."""
    from .sheet_formulas import calculate
    from .xlsx_file import Cents, Heading, workbook

    def value(cell: str) -> Any:
        cell = re.sub(r"\*\*([^*]+)\*\*|`([^`]+)`", lambda m: m[1] or m[2], html.unescape(cell)).strip()
        # 007 is a part number, and 1,250 may be a thousand or one and a quarter.
        if not re.fullmatch(r"[-−]?(0|[1-9]\d{0,14})([.]\d+|,\d{1,2})?", cell):
            return cell
        number = cell.replace("−", "-").replace(",", ".")
        return Cents(number) if re.search(r"\.\d\d$", number) else float(number) if "." in number else int(number)

    lines, rows, tables, index = markdown.strip().splitlines(), [], [], 0
    widths: list[float] = []
    while index < len(lines):
        line = lines[index].strip()
        if line.startswith("|") and index + 1 < len(lines) and _is_table_separator(lines[index + 1]):
            first = len(rows) + 1
            rows.append([str(value(cell)) for cell in _table_cells(line)])
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [value(cell) for cell in _table_cells(lines[index])]
                rows.append(cells + [""] * (len(rows[first - 1]) - len(cells)))
                index += 1
            tables.append((first, len(rows)))
            widths += [10.0] * (max(map(len, rows[first - 1:])) - len(widths))
            for row in rows[first - 1:]:
                for i, cell in enumerate(row):
                    if not str(cell).startswith("="):
                        widths[i] = max(widths[i], min(len(str(cell)) * 1.1 + 2, 48.0))
            continue
        index += 1
        if line.startswith("#"):
            rows.append([Heading(value(line.lstrip("# ")))])
        elif line.lower() != _PICTURE and not line.startswith("```") and (line or rows and rows[-1]):
            rows.append([value(line)] if line else [])
    calculated, left = calculate(rows, tables)
    return workbook(rows, "Sheet1", widths, *tables), calculated, left


def _calculation_html(markdown: str, picture: str | None = None) -> str:
    """The calculation the engineer or the agent did by hand, line by line as written."""
    return ('<section class="section" style="break-inside: auto"><h2>Hand calculation</h2>'
            '<p class="muted">Entered with the report. This program did not check it.</p>'
            f'{_with_picture(_render_markdown_subset(_calculation_lines(markdown), "<br>"), picture)}</section>')


def _model_pictures(pkg: Path, pairs: list[list[list[float]]]) -> dict[str, Any] | None:
    """Line pictures of the model and of each overlap. A picture must never break the report."""
    from .drawings import DrawingError, _drawn
    from .simulation_runner import GEOMETRY_STEP_MEMBERS

    step = next(filter(None, (_read_package_member(pkg, member) for member in GEOMETRY_STEP_MEMBERS)), None)
    if not step:
        return None
    with tempfile.TemporaryDirectory(prefix="aieng_pictures_") as tmp:
        files = [Path(tmp) / name for name in ("model.step", "pairs.json", "result.json")]
        files[0].write_bytes(step)
        files[1].write_text(json.dumps(pairs), "utf-8")
        try:
            _drawn("model_pictures.py", files, timeout=60)
            return json.loads(files[2].read_text("utf-8"))
        except (DrawingError, OSError, ValueError):
            return None


def _name_parts(review: dict[str, Any], targets: list[dict[str, Any]], pkg: Path) -> list[dict[str, Any]]:
    """Put the part names beside each target and return the overlaps, each with the boxes of its two parts."""
    topology = _read_package_json(pkg, "geometry/topology_map.json") or {}
    solids = [e for e in topology.get("entities") or [] if e.get("type") == "solid"]
    names = Counter(str(e.get("name")) for e in solids)

    def find(wanted: Any) -> dict[str, Any] | None:
        found = [e for e in solids if str(wanted).casefold() in (str(e.get("id")).casefold(), str(e.get("name")).casefold())]
        return found[0] if len(found) == 1 else None

    def name(wanted: Any) -> str:
        solid = find(wanted)
        if solid is None or not solid.get("name"):
            return str(wanted)
        return str(solid["name"]) if names[str(solid["name"])] == 1 else f"{solid['name']} ({solid.get('id')})"

    overlaps = []
    for item, target in zip(review["targets"], targets):
        wanted = [target[key] for key in ("part_a", "part_b") if key in target]
        if len(wanted) != 2:
            continue
        item["parts"] = " and ".join(map(name, wanted))
        if item["kind"] == "no_interference" and item["status"] == "fail":
            boxes = [(find(one) or {}).get("bounding_box") for one in wanted]
            volume = item.get("measured")
            overlaps.append({"parts": item["parts"], "boxes": boxes,
                             "volume": volume if isinstance(volume, (int, float)) else None})
    return overlaps


def _overlaps_html(overlaps: list[dict[str, Any]], pictures: dict[str, Any] | None) -> str:
    """One picture of everything, then the two parts of each overlap with its size and place."""
    if not pictures or not any(pictures["pairs"]):
        return ""
    cells = []
    for number, (one, drawn) in enumerate(zip(overlaps, pictures["pairs"]), 1):
        size = f", {report_summary.number(one['volume'])} mm³" if one["volume"] else ""
        where = f"<br>{', '.join(f'{axis} {a:g} to {b:g}' for axis, a, b in zip('XYZ', drawn['box'], drawn['box'][3:]))} mm" if drawn else ""
        picture = f'<img src="data:image/png;base64,{drawn["png"]}" alt="Overlap {number}" />' if drawn else ""
        cells.append(f'<figure>{picture}<figcaption><strong>{number}. {html.escape(one["parts"])}</strong>{size}{where}'
                     "</figcaption></figure>")
    return ('<section class="section" style="break-inside: auto"><h2>Where parts overlap</h2>'
            f'<figure><img src="data:image/png;base64,{pictures["whole"]}" alt="Model with its overlaps" />'
            "<figcaption>The overlaps are red, also where a part hides them.</figcaption></figure>"
            f'<div class="overlaps">{"".join(cells)}</div></section>')


def _section_status_class(status: str) -> str:
    if status == "included":
        return "status-included"
    if status == "missing":
        return "status-missing"
    if status == "error":
        return "status-error"
    return "status-partial"


def _review_sections_html(sections: list[dict[str, Any]]) -> str:
    if not sections:
        return "<p class=\"muted\">No review packet sections available.</p>"
    cards: list[str] = []
    for section in sections:
        status = str(section.get("status") or "unknown")
        title = html.escape(str(section.get("title") or section.get("id") or "Section"))
        body = _render_markdown_subset(str(section.get("body_md") or ""))
        cards.append(
            "<article class=\"evidence-section\">"
            f"<div class=\"evidence-head\"><h3>{title}</h3>"
            f"<span class=\"status-chip {_section_status_class(status)}\">{html.escape(status)}</span></div>"
            f"{body}</article>"
        )
    return "\n".join(cards)


def _html_list(items: list[str]) -> str:
    if not items:
        return "<p class=\"muted\">None recorded.</p>"
    return "<ul>" + "".join(f"<li>{html.escape(str(item))}</li>" for item in items) + "</ul>"


def _cad_text(value: Any) -> str:
    # A checker diagnostic can embed a local path inside a sentence.
    text = format(value, ".12g") if isinstance(value, float) else str(value)
    if re.search(r"[A-Za-z]:[\\/]|\\\\|(?:^|[\s'\":=(\[])/", text):
        return "[local path redacted]"
    return text


def _cad_evidence(value: Any) -> str:
    if not isinstance(value, dict):
        return _cad_text(value) if value is not None else "—"
    lines = []
    for key, reading in value.items():
        if reading is None:
            continue
        label = {
            "part": "Component",
            "intersection_volume_mm3": "Overlap in mm³",
            "min_radial_clearance_mm": "Minimum radial gap",
            "max_radial_clearance_mm": "Maximum radial gap",
            "overlap_length_mm": "Axial overlap length",
        }.get(key, key.removesuffix("_mm").replace("_", " "))
        unit = " mm" if key.endswith("_mm") else ""
        lines.append(f"{_cad_text(label)}: {_cad_text(reading)}{unit}")
    return "\n".join(lines) or "—"


def _cad_row(item: dict[str, Any]) -> dict[str, str]:
    def triple(value: Any) -> bool:
        return isinstance(value, list) and len(value) == 3 and all(
            type(n) in (int, float) and math.isfinite(n) for n in value
        )

    def xyz(values: list[float]) -> str:
        return ", ".join(f"{axis} {n:.12g}" for axis, n in zip("XYZ", values)) + " mm"

    row = {key: _cad_text(item[key]) for key in ("id", "kind", "status")}
    if item.get("parts"):
        row["parts"] = _cad_text(item["parts"])
    row["detail"] = _cad_text(item.get("detail", ""))
    expected, measured = item.get("expected"), item.get("measured")
    if row["kind"] in ("overall_size", "part_size", "part_center") and triple(expected) and triple(measured):
        tol = _tolerance(item)
        row["expected"] = f"{xyz(expected)} (tolerance ±{tol:.12g} mm)"
        row["measured"] = xyz(measured)
        details = [] if row["kind"] == "overall_size" else [row["detail"]]
        if row["status"] == "fail":
            for axis, actual, target in zip("XYZ", measured, expected):
                delta = actual - float(target)
                if abs(delta) > tol:
                    details.append(f"{axis} deviation {delta:+.12g} mm, excess {abs(delta) - tol:.12g} mm")
        if details:
            row["detail"] = "; ".join(details)
        elif row["status"] == "pass":
            row["detail"] = "All axes within tolerance."
    else:
        row["expected"] = _cad_evidence(expected)
        row["measured"] = _cad_evidence(measured)
    return row


def cad_review_summary(review: dict[str, Any]) -> dict[str, Any]:
    """Return bounded evidence alongside the original CAD verdict and counts."""
    checks = {key: review[key] for key in ("verdict", "geometry_id", "acceptance_id", "summary")}
    checks["items"] = [_cad_row(item) for item in review["targets"]]
    return _compact_checks(checks)


def _cad_review_html(review: dict[str, Any]) -> str:
    def escape(text: str) -> str:
        return html.escape(text).replace("\n", "<br>")

    rows = []
    for target in review["targets"]:
        item = _cad_row(target)
        kind = item["kind"]
        label = {
            "through_bore": "Through bore",
            "pin_passage": "Nominal pin passage (one solid)",
            "radial_fit_within": "Local fit (pin/bore only)",
        }.get(kind, kind.replace("_", " "))
        # A number that the checker gave says less than the names of the parts.
        named = "" if item.get("parts") and re.fullmatch(r"target_\d+", item["id"]) else item["id"]
        rows.append(
            f"<tr><td><strong>{escape(item['status'].upper())}</strong></td>"
            f"<td>{escape(' '.join(filter(None, (named, item.get('parts')))))}<br>{escape(label)}</td>"
            f"<td>{escape(item['expected'])}</td><td>{escape(item['measured'])}</td>"
            f"<td>{escape(item['detail'])}</td></tr>"
        )
    return (
        '<section class="section"><h2>CAD target checks</h2>'
        f"<p><strong>{escape(_cad_text(review['verdict'].upper()))}</strong> · Starting pose only.</p>"
        f"<p>Geometry ID: <code>{escape(_cad_text(review['geometry_id']))}</code><br>"
        f"Acceptance ID: <code>{escape(_cad_text(review['acceptance_id']))}</code></p>"
        '<div class="table-wrap"><table><thead><tr>'
        "<th>Verdict</th><th>Target</th><th>Required</th><th>Measured</th><th>Detail</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div></section>"
    )


def _simulation_checks(credibility: dict[str, Any], analysis: dict[str, Any]) -> dict[str, Any]:
    # The review packet keeps counts only. Credibility retains the same
    # comparator's readings, including face evidence absent from Key Results.
    comparison = credibility.get("design_targets") or {}
    items = comparison.get("items") or []
    revalidation = credibility.get("revalidation_status") or {}
    hold = analysis.get("hold") or _hold_reason(revalidation, analysis.get("claim_tier"))
    if hold == "setup":
        message = "The analysis setup changed. Revalidate the active setup before using saved results."
    elif hold == "geometry":
        message = "Stale or mismatched geometry evidence. Revalidate the current geometry before using saved results."
        current = revalidation.get("current_geometry_revision")
        previous = revalidation.get("last_validated_geometry_revision")
        if (revalidation.get("reason") == "geometry_changed" and revalidation.get("requires_revalidation") is True
                and type(current) is int and type(previous) is int and min(current, previous) >= 0
                and current != previous):
            message = (
                f"Geometry changed: current revision {current}, last validated revision {previous}. "
                "Recheck bindings and mesh, then rerun the analysis on the current geometry."
            )
    elif not items:
        message = "No current target comparison available."
    else:
        message = None
    if message:
        return {"verdict": "hold", "items": [], "notes": [message]}

    rows = []
    notes: dict[str, None] = {}
    for item in items:
        actual = item.get("actual") or {}
        expected = item.get("expected") or {}
        evidence = item.get("evidence") or {}
        metric = item.get("metric") or item.get("target_type") or item.get("target_id")
        quantity = item.get("target_label") or str(metric).replace("_", " ")
        unit = actual.get("unit") or ""
        value = actual.get("value")
        reading = "Unavailable" if value is None else f"{value} {unit}".strip()
        operator = item.get("comparator") or expected.get("comparator") or ""
        if value is None and not unit:
            # Withheld readings omit the unit. Do not present a bare dimensioned limit.
            limit = "See Design Targets"
        elif "threshold_min" in expected and "threshold_max" in expected:
            limit = f"{expected['threshold_min']} to {expected['threshold_max']} {unit}"
        elif expected.get("threshold") is not None:
            limit = f"{operator} {expected['threshold']} {unit}"
        else:
            limit = operator or "—"
        sources = [item.get("load_case_id"), evidence.get("run_id")]
        if faces := evidence.get("governing_face_ids"):
            sources.append("Governing faces: " + ", ".join(faces))
        status = item.get("status")
        verdict = status if status in ("pass", "fail") else "hold"
        if verdict == "hold" and item.get("reason_code"):
            sources.append(str(item["reason_code"]).replace("_", " "))
        source = " · ".join(str(s) for s in sources if s)
        if note := item.get("notes"):
            notes[str(note)] = None
        rows.append({
            "verdict": verdict, "quantity": str(quantity), "actual": reading,
            "target": limit.strip(), "evidence": source or "—",
        })
    verdicts = {row["verdict"] for row in rows}
    overall = "fail" if "fail" in verdicts else "pass" if verdicts == {"pass"} else "hold"
    return {"verdict": overall, "items": rows, "notes": list(notes)}


def simulation_checks_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Bound MCP output after aggregating all target verdicts."""
    checks = _simulation_checks(result.get("credibility") or {}, result.get("analysis") or {})
    return _compact_checks(checks)


def _compact_checks(checks: dict[str, Any]) -> dict[str, Any]:
    limit = 20
    items, notes = checks["items"], checks.get("notes", [])

    # A single note or governing-face list can itself be large.
    def compact(text: str) -> str:
        return text if len(text) <= 512 else text[:512] + "… [truncated; see full report]"

    checks["items"] = [{key: compact(value) for key, value in row.items()} for row in items[:limit]]
    if notes or len(items) > limit:
        checks["notes"] = [compact(note) for note in notes[:limit]]
    if len(items) > limit:
        checks["notes"].append(f"Additional checks omitted: {len(items) - limit}. See the full report for all checks and notes.")
    return checks


def _target_checks_html(credibility: dict[str, Any], analysis: dict[str, Any], *, with_cad: bool = False) -> str:
    checks = _simulation_checks(credibility, analysis)
    title = "Simulation target checks" if with_cad else "Current target checks"
    heading = f'<section class="section"><h2>{title}</h2>'
    notes = checks["notes"]
    if not checks["items"]:
        if analysis.get("hold") not in ("geometry", "setup"):
            return heading + f'<p class="muted">{html.escape(notes[0])}</p></section>'
        return heading + f'<p class="boundary"><strong>HOLD</strong> · {html.escape(notes[0])}</p></section>'
    rows = []
    for row in checks["items"]:
        cells = (row["quantity"], row["actual"], row["target"], row["evidence"])
        rows.append(
            f"<tr><td><strong>{row['verdict'].upper()}</strong></td>"
            + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells) + "</tr>"
        )
    return (
        heading + '<div class="table-wrap"><table><thead><tr>'
        "<th>Verdict</th><th>Quantity</th><th>Actual</th><th>Target</th><th>Evidence</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
        + (_html_list(notes) if notes else "") + "</section>"
    )


def _key_results_html(result_evidence: dict[str, Any]) -> str:
    key_results = result_evidence.get("key_results") if isinstance(result_evidence, dict) else None
    if not isinstance(key_results, dict):
        return "<p class=\"muted\">No computed result evidence available.</p>"
    rows: list[str] = []
    for label, metric in key_results.items():
        if not isinstance(metric, dict):
            continue
        value = metric.get("value")
        unit = metric.get("unit")
        source_metric = metric.get("metric") or label
        load_case = metric.get("load_case_id") or ""
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(label))}</td>"
            f"<td>{html.escape(str(value))}</td>"
            f"<td>{html.escape(str(unit or ''))}</td>"
            f"<td>{html.escape(str(source_metric))}</td>"
            f"<td>{html.escape(str(load_case))}</td>"
            "</tr>"
        )
    if not rows:
        return "<p class=\"muted\">No headline result scalars found in computed metrics.</p>"
    return (
        "<div class=\"table-wrap\"><table><thead><tr>"
        "<th>Result</th><th>Value</th><th>Unit</th><th>Metric source</th><th>Load case</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _run_comparison(package_path: Path) -> dict[str, Any]:
    """The before/after the promised task ends with, as report data.

    `results/computed_metrics.json` is one fixed path, so by the time a report
    is generated it holds only the LATEST extraction — the report could show
    where the design ended up but not what changed. This re-derives each run's
    numbers from that run's own FRD. A project with a single run gets the
    refusal verbatim rather than an empty section, because "there is nothing to
    compare yet" is the useful answer.
    """
    try:
        return compare_runs(package_path)
    except Exception as exc:  # noqa: BLE001 - a report must not fail on one section
        return {"status": "error", "code": "comparison_failed", "message": str(exc)}


def _format_number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    return f"{float(value):.6g}"


_SCREEN_LABELS = {
    "unverified": "Within limits on this mesh",
    "exceeds_limit": "Exceeds limit on this mesh",
    "incomplete": "Incomplete",
}
_SCREEN_METRICS = (
    ("stress", "MPa", "allowable_mpa"),
    ("displacement", "mm", "displacement_limit_mm"),
)


def read_case_summary(package_path: Path) -> dict[str, Any] | None:
    """Rebuild the indexed screen and its utilization ratios for HTML and MCP."""
    screen = read_case_screen(package_path)
    if screen is None:
        return None
    decision = _SCREEN_LABELS[screen["verdict"]]
    whole = screen.get("whole_part") or {}
    if screen["verdict"] != "incomplete":
        decision += f": {whole['governing_metric']} governs in {whole['governing_case']}"
    issues = list(screen.get("issues") or [])
    for name, case in (screen.get("cases") or {}).items():
        if case.get("stress_peak_singular"):
            issues.append(f"{name}: possible stress singularity at the peak.")
        if case.get("large_deformation"):
            issues.append(f"{name}: large deformation may invalidate the linear analysis.")
    for row in [whole, *(screen.get("regions") or [])]:
        for metric, unit, limit_key in _SCREEN_METRICS:
            actual = row.get(f"{metric}_{unit.lower()}")
            limit = row.get(limit_key) or screen.get(limit_key)
            if actual is not None and limit:
                ratio = actual / limit
                row[f"{metric}_ratio"] = ratio if math.isfinite(ratio) else "overflow"
    return {
        "decision": decision,
        "scope": "Historical named batch. The current setup may differ. Mesh convergence is unverified. "
                 "This screen provides no strength verification or permission to thin.",
        **screen,
        "issues": issues,
    }


def _case_coverage(runs: list[dict], cases: list[dict], target: float | None) -> dict:
    if not cases:
        return {"status": "unchecked", "cases": []}

    matches = [[] for _ in cases]
    ambiguous = []
    for run in runs:
        if run.get("geometry_revision") is None or (
            target is not None and run.get("recorded_target_element_size_mm") != target
        ):
            continue
        faces = run["faces"]
        actual = {f["face_ids"][0]: f["force_n"] for f in faces if len(f["face_ids"]) == 1}
        if len(actual) != len(faces):
            ambiguous.append(run["run_id"])
            continue
        # Match the deck rounding tolerance in force_balance. A zero must stay zero.
        candidates = [
            i for i, case in enumerate(cases)
            if actual.keys() == case.keys() and all(
                math.isclose(x, y, rel_tol=1e-7)
                for face, expected in case.items()
                for x, y in zip(actual[face], expected, strict=True)
            )
        ]
        if len(candidates) == 1:
            matches[candidates[0]].append(run)
        elif candidates:
            ambiguous.append(run["run_id"])

    rows = []
    for case, matched in zip(cases, matches):
        statuses = {run["status"] for run in matched}
        status = ("missing" if not matched else "fail" if "fail" in statuses
                  else "pass" if statuses == {"pass"} else "insufficient_evidence")
        rows.append(dict(forces_n=case, matched_run_ids=[r["run_id"] for r in matched], status=status))
    complete = not ambiguous and all(r["status"] in ("pass", "fail") for r in rows)
    return dict(status="complete" if complete else "incomplete", cases=rows,
                target_element_size_mm=target, ambiguous_run_ids=ambiguous)


def _load_envelope(package_path: Path, request: dict[str, Any]) -> dict[str, Any]:
    from aieng.simulation.load_envelope import review_load_envelope
    from jsonschema import Draft202012Validator
    from .runtime_tool_schemas import TOOL_SCHEMAS

    schema = TOOL_SCHEMAS["report.generate"]["properties"]["load_envelope"]
    try:
        if not Draft202012Validator(schema).is_valid(request):
            raise ValueError("Check run_ids, component, limit_mm and optional cases and mesh target.")
        cases = request.get("load_cases_n", [])
        target = request.get("target_element_size_mm")
        if not (math.isfinite(request["limit_mm"]) and (target is None or math.isfinite(target))
                and all(math.isfinite(x) for case in cases for v in case.values() for x in v)):
            raise ValueError("Expected finite numbers.")
        review = review_load_envelope(package_path, **{k: request[k] for k in schema["required"]})
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(422, f"Invalid load_envelope: {exc}") from exc

    # Keep the default tool response small: omit model, equilibrium and linkage internals.
    runs = []
    for row in review["runs"]:
        run = {key: row[key] for key in ("run_id", "status", "reason", "warnings",
                                         "geometry_revision", "recorded_target_element_size_mm") if key in row}
        run["faces"] = [
            {key: face[key] for key in ("nset", "face_ids", "force_n", "unit", "sampled_max",
                                        "bernstein_upper_bound", "status")}
            for face in row["faces"]
        ]
        runs.append(run)
    coverage = _case_coverage(runs, cases, target)
    if coverage["status"] == "incomplete" and review["status"] == "pass":
        review.update(status="insufficient_evidence", reason="Incomplete requested load case coverage.")
    return {
        **{key: review[key] for key in ("status", "reason", "component", "limit_mm", "limitations")},
        "scope": review["scope"] + ". The setup below describes the current project. Use the forces in this table for each archived run. Global peaks are separate.",
        "runs": runs, "case_coverage": coverage,
    }


def _load_envelope_html(review: dict[str, Any]) -> str:
    coverage = review["case_coverage"]
    parts = [
        f'<section class="section"><h2>Selected-run load envelope: {review["status"]}</h2>',
        f'<p><strong>Requested limit: |{review["component"]}| ≤ {review["limit_mm"]} mm</strong> · '
        f'{html.escape(review["reason"])}</p>',
        f'<h3>Load case coverage: {coverage["status"]}</h3>',
    ]
    if coverage.get("target_element_size_mm") is not None:
        parts.append(f'<p>Required recorded mesh target: {coverage["target_element_size_mm"]} mm</p>')
    if coverage.get("ambiguous_run_ids"):
        parts.append(f'<p>Ambiguous runs: {", ".join(coverage["ambiguous_run_ids"])}</p>')
    for i, case in enumerate(coverage["cases"], 1):
        forces = "; ".join(f"{face}: {vector}" for face, vector in case["forces_n"].items())
        ids = ", ".join(case["matched_run_ids"]) or "none"
        parts.append(f'<p>Case {i}: {case["status"]} · Global (X, Y, Z) N: {html.escape(forces)} '
                     f'· Matched runs: {ids}</p>')
    parts.append(
        '<table><thead><tr><th>Run / target mesh</th><th>Loaded face / set</th>'
        '<th>Force (X, Y, Z) N</th><th>Nodal max (mm)</th>'
        '<th>Face upper bound (mm)</th><th>Face check (mm)</th></tr></thead><tbody>',
    )
    warnings: dict[str, list[str]] = {}
    for row in review["runs"]:
        mesh = row.get("recorded_target_element_size_mm")
        target = f"{mesh} mm" if mesh is not None else "unavailable"
        run = f'{row["run_id"]}: {row["status"]}'
        if row.get("geometry_revision") is not None:
            target += f' · rev {row["geometry_revision"]}'
        parts.append(f'<tr><td><strong>{run}</strong><br>{target}</td>'
                     f'<td colspan="5">{html.escape(row["reason"])}</td></tr>')
        for face in row["faces"]:
            label = f'{", ".join(face["face_ids"])} / {face["nset"]}'
            vector = ", ".join(map(str, face["force_n"]))
            check = face["status"]
            if check == "pass":
                check += f' · bound margin {review["limit_mm"] - face["bernstein_upper_bound"]:.6g}'
            elif check == "fail":
                check += f' · nodal excess {face["sampled_max"] - review["limit_mm"]:.6g}'
            parts.append(f'<tr><td>{row["run_id"]}</td><td>{html.escape(label)}</td>'
                         f'<td>({html.escape(vector)})</td><td>{face["sampled_max"]}</td>'
                         f'<td>{face["bernstein_upper_bound"]}</td><td>{check}</td></tr>')
        for warning in row.get("warnings", []):
            warnings.setdefault(warning, []).append(row["run_id"])
    parts.append(f'</tbody></table><p>{html.escape(review["scope"])}</p>')
    parts.append(_html_list(review["limitations"]))
    if warnings:
        parts.append("<h3>Solver warnings</h3>")
        parts.append(_html_list([f"{', '.join(ids)}: {message}" for message, ids in warnings.items()]))
    return "".join(parts) + "</section>"


def _case_screen_html(screen: dict[str, Any]) -> str:
    def names(values: list[str] | None) -> str:
        return ", ".join(html.escape(name) for name in values or []) or "none recorded"

    parts = [
        '<section class="section"><h2>STEP load cases: ' + html.escape(screen["decision"]) + "</h2>",
        f'<p>{html.escape(screen["scope"])}</p>',
    ]
    if screen["issues"]:
        parts.append(_html_list(screen["issues"]))
    parts.append(
        f'<p>Expected: {names(screen.get("expected_cases"))}<br>'
        f'Evaluated: {names(screen.get("evaluated_cases"))}</p>'
    )
    links = {}
    runs = []
    for i, (name, case) in enumerate((screen.get("cases") or {}).items()):
        run = html.escape(case.get("run_id") or "unavailable")
        label = html.escape(name)
        if case.get("run_id"):
            links[name] = f'<a href="#case-{i}">{label} ({run})</a>'
        loads = [
            f"{load.get('force_n', '?')} N at {load.get('at', '?')}, direction {load.get('direction', '-Z')}"
            for load in case.get("simultaneous_loads") or []
        ]
        runs.append(f'<li id="case-{i}">{label} · run <code>{run}</code>: '
                    f'{html.escape("; ".join(loads) or "loads unavailable")}</li>')

    def reference(name: str | None) -> str:
        return links.get(name, html.escape(name or "unavailable"))

    rows = []
    for row in [screen.get("whole_part") or {}, *(screen.get("regions") or [])]:
        area = html.escape(row.get("name") or "Whole part")
        verdict = _SCREEN_LABELS.get(row.get("verdict"), "Incomplete")
        if verdict == "Incomplete":
            why = names(row.get("missing_evidence"))
            rows.append(f'<tr><th>{area}</th><td colspan="5">Incomplete. Missing evidence: {why}</td></tr>')
            continue
        governs = html.escape(row.get("governing_metric") or "unavailable") + " in " + reference(row.get("governing_case"))
        rows.append(f'<tr><th rowspan="3">{area}</th><td colspan="5">{verdict}. Governing: {governs}</td></tr>')
        for metric, unit, limit_key in _SCREEN_METRICS:
            actual = row.get(f"{metric}_{unit.lower()}")
            margin = row.get(f"{metric}_margin_{unit.lower()}")
            limit = row.get(limit_key) or screen.get(limit_key)
            ratio = row.get(f"{metric}_ratio")
            if None in (actual, margin, limit, ratio):
                rows.append(f'<tr><td colspan="5">{metric}: incomplete evidence</td></tr>')
                continue
            # Keep the direction of a small margin visible even at display precision.
            used = f"{ratio:.1%}" if isinstance(ratio, (float, int)) else "overflow"
            if used == "100.0%" and margin != 0:
                used = "&gt;100%" if margin < 0 else "&lt;100%"
            value, bound = f"{actual:.5g}", f"{limit:.5g}"
            if value == bound and margin != 0:
                value, bound = str(actual), str(limit)
            rows.append(
                f'<tr><td>{metric}</td><td>{reference(row.get(metric + "_case"))}</td>'
                f'<td>{value} {unit} / {bound} {unit}</td><td><strong>{used}</strong></td>'
                f'<td>{margin:+.5g} {unit}</td></tr>'
            )
    parts.append(
        '<p>The highest percentage of the stress or displacement limit determines the governing case.</p>'
        '<div class="table-wrap"><table><thead><tr><th>Scope</th><th>Metric</th><th>Peak case (run)</th>'
        '<th>Actual / limit</th><th>Limit used</th><th>Margin (limit − actual)</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>"
    )
    if runs:
        parts.append("<h3>Independent cases and runs</h3><p>Forces within each case act simultaneously.</p><ul>"
                     + "".join(runs) + "</ul>")
    parts.append("</section>")
    return "\n".join(parts)


def _comparison_in_words(comparison: dict[str, Any]) -> str:
    """The printed table. The record below it keeps the revisions, force balance and result files."""
    names = {"max_von_mises_stress": "Highest stress (von Mises)", "max_displacement": "Largest displacement",
             "max_temperature": "Highest temperature", "min_temperature": "Lowest temperature"}
    shape = {False: "The shape is the same in both, so the difference comes from the load, support, material or mesh.",
             True: "The shape changed between them."}.get(comparison.get("geometry_changed"), "Whether the shape changed is not recorded.")
    rows = []
    for row in comparison.get("comparison") or []:
        if not isinstance(row, dict) or not isinstance(row.get("before"), (int, float)) or not isinstance(row.get("after"), (int, float)):
            continue
        if row["metric"] == "first_natural_frequency_hz":
            continue  # the same as the frequency of mode 1
        percent, unit = row.get("percent_change"), {"as_applied": comparison.get("temperature_unit")}.get(row.get("unit"), row.get("unit") or "")
        mode = re.fullmatch(r"natural_frequencies_hz\[mode_(\d+)\]", str(row["metric"]))
        cells = (f"Natural frequency {mode[1]}" if mode else names.get(row["metric"], str(row["metric"]).replace("_", " ")),
                 *(f"{report_summary.number(row[side])} {unit}".strip() for side in ("before", "after")),
                 f"{percent:+.1f} %" if isinstance(percent, (int, float)) else "")
        rows.append("<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells) + "</tr>")
    runs = [str((comparison.get(side) or {}).get("run_id") or "") for side in ("baseline", "current")]
    return (f"<p>First and last calculation of this project ({html.escape(' and '.join(runs))}). {shape}</p>"
            "<table><thead><tr><th></th><th>Before</th><th>After</th><th>Change</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>")


def _run_comparison_html(comparison: dict[str, Any]) -> str:
    if not isinstance(comparison, dict) or comparison.get("status") != "ok":
        message = str((comparison or {}).get("message") or "No run comparison available.")
        return f"<p class=\"muted\">{html.escape(message)}</p>"

    baseline = comparison.get("baseline") or {}
    current = comparison.get("current") or {}

    def _run(label: str, side: dict[str, Any]) -> str:
        revision = side.get("geometry_revision")
        revision_text = "not recorded" if revision is None else str(revision)
        relation = {
            "same_revision": "active revision",
            "older": "older than active",
        }.get(side.get("geometry_relation"), "relation to active revision unknown")
        line = (
            f"<strong>{label}:</strong> {html.escape(str(side.get('run_id')))} "
            f"(geometry revision {html.escape(revision_text)}, {relation})."
        )
        if side.get("analysis_type") == "static":
            balance = side.get("force_balance") or {}
            applied = balance.get("applied_n")
            force = "unknown" if applied is None else f"({', '.join(map(_format_number, applied))}) N"
            status = balance.get("status") or "unknown"
            line += html.escape(f" Static applied resultant (X, Y, Z): {force}. Force balance: {status}.")
        return line

    active = comparison.get("active_geometry_revision")
    pending = comparison.get("requires_revalidation")
    revalidation = "unknown" if pending is None else ("required" if pending else "not required")
    header = (
        "<p>Comparing the first and last runs with results. "
        f"Active geometry revision: {html.escape(str(active)) if active is not None else 'unknown'}. "
        f"Revalidation: {revalidation}.</p>"
        f"<p>{_run('Before', baseline)}<br>{_run('After', current)}</p>"
    )
    if any(side.get("analysis_type") == "static" for side in (baseline, current)):
        header += (
            '<p class="muted">Equal resultants do not establish equivalent setups. '
            "Neither force balance nor a matching revision certifies design safety.</p>"
        )
    changed = comparison.get("geometry_changed")
    if changed is False:
        header += (
            "<p class=\"muted\">Both decks were built for the same geometry revision: "
            "this compares two solves of the SAME geometry. Check for changes in "
            "loads, supports, materials or mesh before interpreting the deltas.</p>"
        )
    elif changed is None:
        header += (
            "<p class=\"muted\">At least one deck records no geometry revision, so "
            "whether the geometry changed cannot be established from the package.</p>"
        )

    rows: list[str] = []
    for row in comparison.get("comparison") or []:
        if not isinstance(row, dict) or not row.get("metric"):
            continue
        percent = row.get("percent_change")
        percent_text = f"{percent:+.1f}%" if isinstance(percent, (int, float)) else ""
        note = row.get("reason") or ""
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(row.get('metric')))}</td>"
            f"<td>{html.escape(_format_number(row.get('before')))}</td>"
            f"<td>{html.escape(_format_number(row.get('after')))}</td>"
            f"<td>{html.escape(_format_number(row.get('delta')))}</td>"
            f"<td>{html.escape(percent_text)}</td>"
            f"<td>{html.escape(str(row.get('unit') or ''))}</td>"
            f"<td>{html.escape(str(row.get('load_case_id') or ''))}</td>"
            f"<td>{html.escape(str(note))}</td>"
            "</tr>"
        )
    if not rows:
        return header + "<p class=\"muted\">No metric is present in both runs.</p>"

    table = (
        "<div class=\"table-wrap\"><table><thead><tr>"
        "<th>Metric</th><th>Before</th><th>After</th><th>Delta</th><th>Change</th>"
        "<th>Unit</th><th>Load case</th><th>Note</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )
    sources = (
        "<p class=\"muted\">Each column is re-derived from its own run's result file: "
        f"{html.escape(str(baseline.get('result_file') or 'n/a'))} and "
        f"{html.escape(str(current.get('result_file') or 'n/a'))}.</p>"
    )
    return header + table + sources


def _run_files_html(provenance: dict[str, Any]) -> str:
    inputs = {path.split("/")[2] for path in provenance.get("deck_paths", [])}
    results = {path.split("/")[2] for path in provenance.get("result_paths", [])}
    records = {run["path"].split("/")[2] for run in provenance.get("solver_runs", [])}
    lines = []
    for run in sorted(inputs | results | records):
        if run in results:
            label = "Archived result files"
        elif run in records:
            label = "Solver record without result files"
        else:
            label = "Input only · no solver record or result files"
        lines.append(f"{run}: {label}")
    return (
        "<h3>Run files</h3>" + _html_list(lines)
        + "<p>Compare the loads with the active setup. Run names and input files alone "
        "cannot establish which cases were solved.</p>"
    )


def _provenance_html(provenance: dict[str, Any]) -> str:
    solver_runs = provenance.get("solver_runs") if isinstance(provenance, dict) else []
    deck_paths = provenance.get("deck_paths") if isinstance(provenance, dict) else []
    result_paths = provenance.get("result_paths") if isinstance(provenance, dict) else []
    metrics_source = provenance.get("metrics_source") if isinstance(provenance, dict) else {}
    rows: list[str] = []
    if isinstance(metrics_source, dict) and metrics_source:
        for key, value in sorted(metrics_source.items()):
            rows.append(
                "<tr>"
                f"<td>metrics_source.{html.escape(str(key))}</td>"
                f"<td>{html.escape(str(value))}</td>"
                "</tr>"
            )
    if provenance.get("computed_metrics_path"):
        rows.append(
            "<tr><td>computed_metrics</td>"
            f"<td><code>{html.escape(str(provenance.get('computed_metrics_path')))}</code></td></tr>"
        )
    for path in deck_paths if isinstance(deck_paths, list) else []:
        rows.append(f"<tr><td>solver_deck</td><td><code>{html.escape(str(path))}</code></td></tr>")
    for path in result_paths if isinstance(result_paths, list) else []:
        rows.append(f"<tr><td>solver_result</td><td><code>{html.escape(str(path))}</code></td></tr>")

    out = ""
    if rows:
        out += (
            "<div class=\"table-wrap\"><table><thead><tr><th>Item</th><th>Value</th>"
            "</tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table></div>"
        )
    else:
        out += "<p class=\"muted\">No solver deck, solver result, or computed-metrics provenance found.</p>"

    if solver_runs:
        run_rows: list[str] = []
        for run in solver_runs if isinstance(solver_runs, list) else []:
            if not isinstance(run, dict):
                continue
            run_rows.append(
                "<tr>"
                f"<td><code>{html.escape(str(run.get('path') or ''))}</code></td>"
                f"<td>{html.escape(str(run.get('solver') or ''))}</td>"
                f"<td>{html.escape(str(run.get('status') or ''))}</td>"
                f"<td>{html.escape(str(run.get('solved') if run.get('solved') is not None else ''))}</td>"
                f"<td>{html.escape(str(run.get('return_code') if run.get('return_code') is not None else ''))}</td>"
                f"<td>{html.escape(str(run.get('started_at') or ''))}</td>"
                f"<td>{html.escape(str(run.get('finished_at') or ''))}</td>"
                "</tr>"
            )
        if run_rows:
            out += (
                "<h3>Solver Runs</h3><div class=\"table-wrap\"><table><thead><tr>"
                "<th>Record</th><th>Solver</th><th>Status</th><th>Solved</th>"
                "<th>Return code</th><th>Started</th><th>Finished</th>"
                "</tr></thead><tbody>"
                + "".join(run_rows)
                + "</tbody></table></div>"
            )
    return out


def _figure_section(title: str, uri: str, caption: str) -> str:
    return (f'<section class="section"><h2>{title}</h2><figure><img src="{html.escape(uri)}" alt="{title}" />'
            f"<figcaption>{caption}</figcaption></figure></section>")


def _setup_section(uri: str | None, analysis: dict[str, Any]) -> str:
    """Where the part was held and loaded, and what was left out of the calculated shape."""
    section = _figure_section("Where the part is held and loaded", uri, (
        '<span class="key" style="background:#296bd9"></span>held<span class="key" style="background:#e03329"></span>'
        "loaded. The part is shown from two opposite sides.")) if uri else ""
    if (left_out := analysis.get("simplified")) and left_out.get("removed_count"):
        from .step_simplify import in_words

        section += ('<section class="section"><h2>Details left out before meshing</h2>'
                    + _html_list(in_words(left_out)) + "</section>")
    return section


_STYLE = """    :root { color-scheme: light; font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    body { margin: 0; background: #f6f7f9; color: #172033; }
    main { max-width: 1040px; margin: 0 auto; padding: 32px 24px 48px; }
    header { margin-bottom: 14px; }
    h1 { margin: 0 0 8px; font-size: 30px; line-height: 1.1; }
    h2 { margin: 0 0 12px; font-size: 18px; color: #172033; }
    h2, h3, h4 { break-after: avoid; }
    p { line-height: 1.5; }
    .meta { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
    .chip { border: 1px solid #ccd5e1; border-radius: 999px; background: #fff; padding: 5px 10px; font-size: 12px; color: #334155; }
    .chip strong { color: #0f172a; }
    .section { background: #fff; border: 1px solid #dde5ef; border-radius: 8px; padding: 18px; margin: 14px 0; break-inside: avoid; }
    .answer { font-size: 18px; font-weight: 600; margin: 0 0 14px; }
    .facts th { width: 32%; font-weight: 500; }
    .facts th, .facts td { font-size: 14px; }
    .summary h2 { margin-top: 16px; }
    .summary li { line-height: 1.45; }
    figure { margin: 12px 0 0; text-align: center; break-inside: avoid; }
    .titled { display: flex; justify-content: space-between; gap: 16px; }
    .titled img { max-height: 34mm; max-width: 34%; }
    .wide img { display: block; max-width: 100%; max-height: 150mm; margin: auto; }
    figure img { max-width: 100%; max-height: 300px; }
    .overlaps { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .overlaps img { max-height: 210px; }
    figcaption { font-size: 13px; color: #475569; }
    .key { display: inline-block; width: 11px; height: 11px; margin: 0 4px 0 10px; }
    details.record { margin-top: 28px; }
    details.record > summary { cursor: pointer; font-weight: 600; }
    .boundary { color: #7f1d1d; background: #fff7ed; border-color: #fed7aa; }
    .grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
    .metric { border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; background: #f8fafc; }
    .metric span { display: block; color: #64748b; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }
    .metric strong { display: block; margin-top: 4px; font-size: 16px; color: #0f172a; }
    .table-wrap { width: 100%; overflow-x: auto; margin: 10px 0; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { border: 1px solid #e2e8f0; padding: 7px 8px; text-align: left; vertical-align: top; }
    th { background: #f8fafc; color: #334155; }
    code { color: #0f766e; background: #ecfeff; border: 1px solid #cffafe; border-radius: 4px; padding: 1px 4px; }
    blockquote { margin: 10px 0; padding: 8px 12px; border-left: 4px solid #f59e0b; background: #fffbeb; color: #92400e; }
    .evidence-section { border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; margin: 10px 0; background: #fbfdff; }
    .evidence-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 8px; }
    .evidence-head h3 { margin: 0; font-size: 15px; }
    .status-chip { border-radius: 999px; padding: 4px 8px; font-size: 11px; font-weight: 700; text-transform: uppercase; }
    .status-included { color: #166534; background: #dcfce7; }
    .status-partial { color: #854d0e; background: #fef9c3; }
    .status-missing { color: #475569; background: #e2e8f0; }
    .status-error { color: #991b1b; background: #fee2e2; }
    ul { padding-left: 20px; }
    .muted { color: #64748b; }
    @media (max-width: 760px) { .grid { grid-template-columns: 1fr; } main { padding: 20px 14px 32px; } }
    @page { size: A4; margin: 13mm; }
    @media print { body { background: #fff; font-size: 13px; } h1 { font-size: 24px; } h2 { font-size: 15px; margin: 10px 0 6px; } p { margin: 6px 0; } .section { padding: 12px 14px; margin: 10px 0; } td, th { padding: 4px 8px; } .boundary { padding: 6px 14px; } main { padding: 0; } .section { border-color: #cbd5e1; } .facts th, .facts td { padding: 4px 8px; font-size: 13px; } figure img { max-height: 300px; } .summary p, .summary li { font-size: 13px; } .summary .answer { font-size: 16px; } details.record { display: none; } }
"""


def _calculation_page(name: str, generated_at: str, markdown: str, picture: str | None = None) -> str:
    """A text without a simulation: its own title, a small picture of the part if there is one, and who answers for it."""
    first, _, rest = markdown.strip().partition("\n")
    title = first.lstrip("# ").replace("*", "").strip() if first.startswith("#") else name
    body = _render_markdown_subset(_calculation_lines(rest if first.startswith("#") else markdown), "<br>")
    if f"<p>{_PICTURE}</p>" in body:
        body, picture = _with_picture(body, picture), None
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{html.escape(title)}</title>
  <style>
{_STYLE}  </style>
</head>
<body>
<main>
  <header class="titled"><div><h1>{html.escape(title)}</h1><p class="muted">{html.escape(name)}, {html.escape(generated_at[:10])}</p></div>{f'<img src="{html.escape(picture, quote=True)}" alt="Part" />' if picture else ""}</header>
  {body}
  <p class="muted">The author entered this text and its numbers. No program checked them. {html.escape(REPORT_BOUNDARY)}</p>
</main>
</body>
</html>
"""


def _html_report(payload: dict[str, Any], cad_review: dict[str, Any] | None = None) -> str:
    project = payload["project"]
    credibility = payload["credibility"]
    review_packet = payload["review_packet"]
    report = payload["report"]
    provenance = payload.get("provenance") if isinstance(payload.get("provenance"), dict) else {}
    thumbnail_uri = report.get("thumbnail_data_uri")
    bom_markdown = report.get("bom_markdown")
    warnings = report.get("warnings") or []
    missing = credibility.get("missing_evidence") or []
    credibility_summary = credibility.get("summary") or {}
    result_evidence = credibility.get("result_evidence") if isinstance(credibility, dict) else {}
    sections = review_packet.get("sections") or []
    status_counts = _status_counts(sections)

    analysis = payload.get("analysis") if isinstance(payload.get("analysis"), dict) else {}
    hold = analysis.get("hold") or _hold_reason(
        credibility.get("revalidation_status") or {}, analysis.get("claim_tier")
    )
    if hold:
        analysis = {**analysis, "hold": hold, "margin": None}
    archived = "Archived " if hold else ""
    # The V&V claim tier, not the evidence-status roll-up: the roll-up read
    # "unknown" for an executed solver result whenever no design targets exist.
    status_chip = html.escape(str(analysis.get("claim_tier") or "unknown"))
    project_name = html.escape(str(project.get("name") or "(unnamed project)"))
    project_id = html.escape(str(project.get("id") or ""))
    generated_at = html.escape(str(report.get("generated_at") or ""))
    checks = _simulation_checks(credibility, analysis)
    figure = report.get("stress_figure")
    heat = _stress_figure_html(report.get("temperature_figure"), report.get("temperature_unit") or "the applied unit")
    solved = not hold and analysis.get("claim_tier") == "executed_solver_result"
    if (payload.get("calculation") and cad_review is None and not (solved or hold or "load_envelope" in payload
            or "step_load_cases" in payload or analysis.get("claim_tier") in report_summary.NOT_USABLE)):
        return _calculation_page(str(project.get("name") or project.get("id")), str(report.get("generated_at") or ""),
                                 payload["calculation"], thumbnail_uri)
    comparison = payload.get("run_comparison") or {}
    # A list of one part says nothing that the first page does not.
    parts_list = "" if (bom_markdown or "").count("\n|") <= 3 else _render_markdown_subset(bom_markdown)

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{project_name}: engineering report</title>
  <style>
{_STYLE}  </style>
</head>
<body>
<main>
  <header>
    <h1>Engineering Report</h1>
    <p>{project_name}, {generated_at[:10]}</p>
  </header>
  {report_summary.summary_html({**payload, "analysis": analysis}, checks, (_stress_figure_html(figure) if figure else "") + heat)}
  {_calculation_html(payload["calculation"], thumbnail_uri) if payload.get("calculation") else ""}
  {_load_envelope_html(payload["load_envelope"]) if "load_envelope" in payload else ""}
  {payload.get("overlaps_html") or ""}{_cad_review_html(cad_review) if cad_review is not None else ""}{_target_checks_html(credibility, analysis, with_cad=cad_review is not None) if checks["items"] or hold else ""}
  {_case_screen_html(payload["step_load_cases"]) if "step_load_cases" in payload else ""}
  {_setup_section(report.get("setup_figure_uri"), analysis) if solved else ""}
  {_figure_section("Part", thumbnail_uri, "") if thumbnail_uri and not (solved and figure) and not payload.get("overlaps_html") else ""}
  {f'<section class="section"><h2>Parts</h2>{parts_list}</section>' if parts_list and bom_markdown else ""}
  {f'<section class="section"><h2>Before and after</h2>{_comparison_in_words(comparison)}</section>' if solved and comparison.get("status") == "ok" else ""}

  <section class="section boundary">
    <h2>Limits of this report</h2>
    <p>{html.escape(REPORT_BOUNDARY)}</p>
  </section>

  <details class="record">
  <summary>Full record for the reviewing engineer (not printed)</summary>
  <p>
    <strong>Project</strong> {project_id}<br>
    <strong>Generated</strong> {generated_at}<br>
    {archived if hold in ("setup", "unverified_link") else ""}<strong>Claim tier</strong> {status_chip}
  </p>

  <section class="section">
    <h2>Evidence Status</h2>
    <div class="grid">
      <div class="metric"><span>Roll-up</span><strong>{html.escape(str(credibility_summary.get("overall") or "unknown"))}</strong></div>
      <div class="metric"><span>Geometry</span><strong>{html.escape(str(credibility_summary.get("geometry_evidence") or "unknown"))}</strong></div>
      <div class="metric"><span>CAE</span><strong>{html.escape(str(credibility_summary.get("cae_evidence") or "unknown"))}</strong></div>
      <div class="metric"><span>Results</span><strong>{html.escape(str(credibility_summary.get("result_evidence") or "unknown"))}</strong></div>
    </div>
  </section>

  <section class="section">
    <h2>Bill of Materials</h2>
    {_render_markdown_subset(bom_markdown)}
  </section>

  <section class="section">
    <h2>{archived}Key Results</h2>
    <p>{html.escape(payload.get("results_scope", RESULTS_SCOPE))}</p>
    {_key_results_html(result_evidence if isinstance(result_evidence, dict) else {})}
  </section>

  <section class="section">
    <h2>{archived}Stress Result</h2>
    {"<p>See the first page.</p>" if solved and figure else _stress_figure_html(figure)}
  </section>

  <section class="section">
    <h2>Analysis Setup and Result Quality</h2>
    {_analysis_html(analysis)}
    {_run_files_html(provenance) if hold else ""}
  </section>

  <section class="section">
    <h2>{archived}Design Change (Before / After)</h2>
    {_run_comparison_html(payload.get("run_comparison") or {})}
  </section>

  <section class="section">
    <h2>Provenance</h2>
    {_provenance_html(provenance)}
  </section>

  <section class="section">
    <h2>Evidence Coverage</h2>
    <p class="muted">Review packet section statuses: {html.escape(str(status_counts))}</p>
    {_review_sections_html(sections)}
  </section>

  <section class="section">
    <h2>Missing Evidence</h2>
    {_html_list([str(item) for item in missing])}
  </section>

  <section class="section">
    <h2>Warnings</h2>
    {_html_list([str(item) for item in warnings])}
  </section>
  </details>
</main>
</body>
</html>
"""


def generate_engineering_report(
    settings: Settings, project_id: str, *, cad_review: dict[str, Any] | None = None,
    load_envelope: dict[str, Any] | None = None, calculation: str | None = None,
    cad_targets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Render existing evidence, optionally reviewing archived loads or including validated CAD targets."""
    project = get_project(settings, project_id)
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        if calculation and load_envelope is None:
            at = now_iso()
            return {
                "ok": True, "project": {"id": project_id, "name": project.get("name")},
                "report": {"generated_at": at, "claim_advancement": CLAIM_ADVANCEMENT, "claim_boundary": REPORT_BOUNDARY,
                           "thumbnail_embedded": False, "warnings": []},
                "html": _calculation_page(str(project.get("name") or project_id), at, calculation),
            }
        raise HTTPException(status_code=404, detail="The project has no geometry yet. Only a calculation can be written without it.")

    envelope = _load_envelope(package_path, load_envelope) if load_envelope is not None else None
    bom_markdown, bom_warnings = _bom_markdown(settings, project_id)
    review_packet = _review_packet(settings, project_id)
    credibility = _credibility(settings, project_id, package_path)
    result_evidence = credibility.get("result_evidence") if isinstance(credibility, dict) else {}
    thumbnail_uri = _thumbnail_data_uri(package_path)
    overlaps = _name_parts(cad_review, cad_targets, package_path) if cad_review is not None and cad_targets else []
    drawable = [one for one in overlaps if all(one["boxes"])][:MAX_OVERLAPS]
    # An imported STEP has no stored preview.
    large = _PICTURE in (calculation or "").lower()
    pictures = _model_pictures(package_path, [one["boxes"] for one in drawable]) if drawable or large or not thumbnail_uri else None
    if pictures and pictures["whole"] and (large or not thumbnail_uri):
        thumbnail_uri = f"data:image/png;base64,{pictures['whole']}"
    stress_figure = _stress_figure(package_path)
    temperature_unit = report_summary.temperature_unit(package_path)
    temperature_figure = _stress_figure(package_path, temperature_unit)
    run_comparison = _run_comparison(package_path)
    if run_comparison:
        unit = report_summary.temperature_unit(package_path)
        run_comparison = {**run_comparison, "temperature_unit": unit if unit == "°C" else ""}
    analysis = _analysis_facts(package_path)
    warnings = list(bom_warnings)
    if analysis.get("claim_tier") == "geometry_link_mismatch":
        warnings.append(analysis["claim_reason"])
    warnings.extend(str(item) for item in (review_packet.get("warnings") or []))
    warnings.extend(str(item) for item in (credibility.get("warnings") or []))
    # A comparison whose run did not complete, or whose FRD is missing a field,
    # says so in its own warnings. Rendering only the table would drop exactly
    # the caveat that decides whether the delta means anything.
    warnings.extend(str(item) for item in (run_comparison.get("warnings") or []))
    warnings = _clean_warnings(warnings, package_path)

    payload: dict[str, Any] = {
        "ok": True,
        "schema_version": REPORT_SCHEMA_VERSION,
        "project": {
            "id": project_id,
            "name": project.get("name"),
            "package_path": str(package_path),
        },
        "report": {
            "generated_at": now_iso(),
            "claim_advancement": CLAIM_ADVANCEMENT,
            "claim_boundary": REPORT_BOUNDARY,
            "format": "html",
            "thumbnail_embedded": bool(thumbnail_uri),
            "thumbnail_data_uri": thumbnail_uri,
            "stress_figure": stress_figure,
            "temperature_figure": temperature_figure,
            "temperature_unit": temperature_unit,
            "setup_figure_uri": _setup_figure_uri(package_path) if stress_figure or temperature_figure else None,
            "bom_markdown": bom_markdown,
            "warnings": warnings,
        },
        "credibility": credibility,
        "analysis": analysis,
        "run_comparison": run_comparison,
        "provenance": _provenance(package_path, result_evidence if isinstance(result_evidence, dict) else {}),
        "review_packet": review_packet,
    }
    if drawable:
        payload["overlaps_html"] = _overlaps_html(drawable, pictures)
        payload["overlaps_drawn"] = sum(map(bool, pictures["pairs"])) if pictures else 0
    if overlaps:
        checked = sum(item["kind"] == "no_interference" for item in cad_review["targets"])
        payload["overlaps_in_words"] = f"{len(overlaps)} of {checked} checked pairs of parts overlap."
    if envelope is not None:
        payload["load_envelope"] = envelope
    if calculation:
        payload["calculation"] = calculation
    screen = read_case_summary(package_path)
    if screen is not None:
        payload["step_load_cases"] = screen
        payload["results_scope"] = (
            "The last extraction and its yield ratio are separate from the historical STEP screen. "
            + RESULTS_SCOPE
        )
    if analysis.get("hold") == "setup":
        payload["results_scope"] = (
            "These saved readings do not validate the active setup. "
            "Each metric shows the global value or the first matching case in the saved extraction."
        )
    elif analysis.get("hold") == "unverified_link":
        payload["results_scope"] = (
            "The saved extraction has no verified run link to the current STEP. "
            "These readings are archived; yield margin withheld."
        )
    if analysis.get("claim_tier") == "geometry_link_mismatch":
        payload["results_scope"] = (
            f"{analysis['claim_reason']} Saved key results are untrusted; yield margin withheld. "
            + payload.get("results_scope", RESULTS_SCOPE)
        )
    if holds := (result_evidence or {}).get("folded_stress_peaks"):
        analysis["margin"] = None
        payload["results_scope"] = " ".join([*holds.values(), payload.get("results_scope", RESULTS_SCOPE)])
    payload["html"] = _html_report(payload, cad_review)
    return payload


__all__ = [
    "CLAIM_ADVANCEMENT",
    "REPORT_BOUNDARY",
    "REPORT_SCHEMA_VERSION",
    "generate_engineering_report",
    "read_case_summary",
    "simulation_checks_summary",
]
