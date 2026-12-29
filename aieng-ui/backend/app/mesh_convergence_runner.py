"""Mesh-convergence orchestration — solve a project at several mesh sizes, then GCI.

Sweeps the Gmsh target element size across a refinement sequence, solving the
project's CURRENT static geometry at each size with :func:`solve_package_static`
(read-only on the package — no copies needed), and runs the pure ASME V&V-20
analyzer (:mod:`aieng.converters.mesh_convergence`) per metric to report whether
``max_von_mises_stress`` / ``max_displacement`` are mesh-converged.

The per-size solve is injected as ``evaluate_value`` so the orchestration is
unit-testable without Gmsh/CalculiX. Saves a report in the package.
"""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable

from aieng.converters.mesh_convergence import (
    DEFAULT_CONVERGED_GCI_PERCENT,
    DEFAULT_GCI_SAFETY_FACTOR,
    MIN_RECOMMENDED_REFINEMENT_RATIO,
    analyze_mesh_convergence,
)

from .stress_trend import STRESS, diagnose_stress

MESH_CONVERGENCE_REPORT_PATH = "analysis/mesh_convergence_report.json"

# size → {size, metrics:{...}, solver_executed, [node_count], [error]}
EvaluateSize = Callable[[float], dict[str, Any]]

_DEFAULT_METRICS = (STRESS, "max_displacement")
_MAX_LEVELS = 6  # each level is a full solve; fine meshes are expensive
_MAX_ELEMENTS = 90_000
_DISPLACEMENT = "max_displacement"


def make_default_evaluate_size(
    baseline_pkg: Path, *, timeout: int, inspect_stress_peak: bool = False
) -> EvaluateSize:
    """Production per-size evaluator: solve the package at a given mesh size.

    ``solve_package_static`` is read-only on the package (it works in a temp dir),
    so every mesh size solves the same baseline geometry without mutating it.

    ``rebind_faces`` against the package ITSELF is deliberate. A convergence
    study changes only the mesh density — the geometry is byte-identical — so
    the face references are still correct even when the recorded
    ``topology_hash`` is stale (any CAD rebuild after CAE setup marks it so).
    Without this the whole study failed with "CAE face references do not match
    current topology" on exactly the normal workflow (build CAD, set up CAE,
    rebuild CAD once), which made the tool that answers "can I trust this
    number" unusable. The rebind here is exact, not a guess: source and target
    topology are the same file.
    """
    from .simulation_runner import solve_package_static

    def _evaluate(size: float) -> dict[str, Any]:
        solve = solve_package_static(
            baseline_pkg,
            mesh_size_mm=size,
            timeout=timeout,
            rebind_faces=True,
            baseline_package_path=baseline_pkg,
            **({"inspect_stress_peak": True, "allow_crash_retry": False} if inspect_stress_peak else {}),
        )
        row = _solve_row(size, solve)
        if inspect_stress_peak:
            row.update(stress_peak=solve.get("stress_peak"), mesh_accuracy=solve.get("mesh_accuracy"),
                       region_peaks=solve.get("region_peaks") or {},
                       element_order=solve.get("element_order"))
        return row

    return _evaluate


def _solve_row(size: float, solve: dict) -> dict:
    return {
        "size": size,
        "metrics": dict(solve.get("metrics") or {}),
        "solver_executed": bool(solve.get("solver_executed")),
        "solve_status": solve.get("status"),
        "warnings": list(solve.get("warnings") or []),
        "assumed_properties": list(solve.get("assumed_properties") or []),
        "synthesized_from": solve.get("synthesized_from"),
        "node_count": solve.get("node_count"),
        "element_count": solve.get("element_count"),
        "error": solve.get("error") if not solve.get("solver_executed") else None,
    }


def _out_of_order(solved: list[dict]) -> list[float]:
    """Requested sizes that gave MORE elements than a finer one, so they are no coarser grid.

    A mesh that folds at a small hole is rebuilt with extra elements around every
    curve. Measured on a plate with bolt holes: 6525 elements at 8 mm, 4474 at 6 mm.
    The analyzer orders grids by element count and took the 8 mm mesh for the finer one.
    """
    dropped, fewest = [], None
    for row in sorted(solved, key=lambda s: s["size"]):
        count = row.get("element_count")
        if not count:
            continue
        if fewest is not None and count > fewest:
            dropped.append(row["size"])
        else:
            fewest = count
    return dropped


def _positive(value: Any) -> bool:
    return type(value) in (float, int) and 0 < value <= sys.float_info.max


def _auto_grid(pkg: Path, size: float, order: int, previous: int | None,
               timeout: int) -> tuple[dict, str | None]:
    from .adaptive_convergence import refinement_skip
    from .simulation_runner import solve_package_static

    try:
        solve = solve_package_static(
            pkg, mesh_size_mm=size, timeout=timeout, rebind_faces=True,
            baseline_package_path=pkg, element_order=order, allow_crash_retry=False,
            refinement_counts=(previous, _MAX_ELEMENTS),
        )
    except Exception as exc:
        solve = {"status": "solve_failed", "error": str(exc)}
    try:
        row = _solve_row(size, solve)
        row.update(element_order=order, mesh_accuracy=solve.get("mesh_accuracy"))
        json.dumps(row, allow_nan=False)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {**_solve_row(size, {"status": "invalid_evidence"}),
                "element_order": order}, "invalid_evidence"

    count = row["element_count"]
    if solve.get("solver_executed") is False and row["solve_status"] in (
        "mesh_budget", "insufficient_refinement"
    ):
        if type(count) is not int or count <= 0 or count > sys.float_info.max:
            return row, "invalid_evidence"
        skip = refinement_skip(count, previous, _MAX_ELEMENTS)
        if not skip or skip["status"] != row["solve_status"]:
            return row, "invalid_evidence"
        return row, row["solve_status"]
    if solve.get("solver_executed") is not True or row["solve_status"] != "success":
        return row, "solve_failed"
    accuracy = row["mesh_accuracy"]
    expected_type = "C3D4" if order == 1 else "C3D10"
    nodes = row["node_count"]
    if not (
        type(solve.get("element_order")) is int and solve["element_order"] == order
        and _positive(solve.get("mesh_size_mm")) and solve["mesh_size_mm"] == size
        and type(count) is int and count > 0 and not refinement_skip(count, previous, _MAX_ELEMENTS)
        and (nodes is None or (type(nodes) is int and _positive(nodes)))
        and isinstance(solve.get("metrics"), dict) and _positive(row["metrics"].get(_DISPLACEMENT))
        and isinstance(accuracy, dict) and accuracy.get("band") in ("reliable", "marginal", "unreliable")
        and type(accuracy.get("element_order", order)) is int and accuracy.get("element_order", order) == order
        and accuracy.get("element_type", expected_type) == expected_type
    ):
        return row, "invalid_evidence"
    return row, "unreliable_mesh" if accuracy["band"] == "unreliable" else None


def _decision(rep: dict, issue: str | None, levels: list[dict], order: int,
              remaining: int, sizes_left: int, threshold: float) -> tuple[str, str]:
    if issue in ("solve_failed", "invalid_evidence"):
        return "stop", issue
    fallback = "switch" if order == 1 and remaining >= 3 else "stop"
    if issue in ("unreliable_mesh", "mesh_budget"):
        return fallback, issue
    reason = issue or "need_three_grids"
    if not issue and len(levels) >= 3:
        gci = rep.get("gci_fine_percent")
        verdict = rep["verdict"]
        if verdict not in ("converged", "not_converged_refine_further"):
            return fallback, verdict
        if rep.get("non_monotonic") is not False or not _positive(gci):
            return fallback, "no_positive_monotone_gci"
        if (verdict == "converged" and rep.get("converged") is True
                and rep.get("asymptotic_range") is True and gci <= threshold):
            return "stop", "converged"
        reason = "outside_asymptotic_range" if gci <= threshold else "above_threshold"
    if not remaining:
        return "stop", "solve_budget"
    needed = max(1, 3 - len(levels))
    if sizes_left < needed:
        return fallback, issue or "sizes_exhausted"
    # Even minimum spacing must fit under the realized count ceiling.
    max_ratio = (_MAX_ELEMENTS / levels[-1]["element_count"]) ** (1 / 3)
    if max_ratio < MIN_RECOMMENDED_REFINEMENT_RATIO ** needed:
        return fallback, "mesh_budget"
    return "refine", reason


def _auto_study(pkg: Path, sizes: list[float], timeout: int, safety: float,
                threshold: float, initial_order: int) -> tuple[list[dict], dict, list[dict]]:
    solves: list[dict] = []
    trace: list[dict] = []
    levels: list[dict] = []
    order, index = initial_order, 0
    while True:
        size = sizes[index]
        previous = levels[-1]["element_count"] if levels else None
        row, issue = _auto_grid(pkg, size, order, previous, timeout)
        index += 1
        # Mesh-only rejections cost no solve and contribute no grid.
        if issue not in ("mesh_budget", "insufficient_refinement"):
            solves.append(row)
        if not issue:
            levels.append({"size": size, "value": row["metrics"][_DISPLACEMENT],
                           "element_count": row["element_count"], "node_count": row["node_count"]})
        try:
            rep = analyze_mesh_convergence(
                levels, metric_name=_DISPLACEMENT, safety_factor=safety,
                converged_gci_percent=threshold,
            )
            json.dumps(rep, allow_nan=False)
        except (ArithmeticError, ValueError, TypeError):
            rep = {"verdict": "indeterminate", "converged": None}
            issue = "invalid_evidence"
        action, reason = _decision(
            rep, issue, levels, order, _MAX_LEVELS - len(solves), len(sizes) - index, threshold
        )
        trace.append({"element_order": order, "size": size, "element_count": row["element_count"],
                      "action": action, "reason": reason, "gci_fine_percent": rep.get("gci_fine_percent")})
        if action == "switch":
            order, index, levels = 2, 0, []
        elif action == "stop":
            # Two-grid agreement, flat responses and non-asymptotic GCI can
            # all set the generic analyzer's flag. Consumers read it directly.
            if reason != "converged" and rep.get("converged") is True:
                rep.update(converged=None, verdict="indeterminate",
                           message=f"Automatic GCI criteria not met: {reason}")
            rep["element_order"] = order
            return solves, {_DISPLACEMENT: rep}, trace


def run_mesh_convergence(
    settings: Any,
    project_id: str,
    *,
    mesh_sizes: list[float],
    metrics: list[str] | None = None,
    safety_factor: float = DEFAULT_GCI_SAFETY_FACTOR,
    converged_gci_percent: float = DEFAULT_CONVERGED_GCI_PERCENT,
    timeout: int = 180,
    evaluate_value: EvaluateSize | None = None,
    auto_order: bool = False,
    auto_local: bool = True,
) -> dict[str, Any]:
    """Solve the project at each mesh size and assess convergence per metric.

    Returns per-metric GCI reports plus the raw per-size solves. Recommends
    refining further when the finest-grid GCI exceeds the threshold. Saves the report
    without changing geometry or setup. With auto_order, study
    displacement only, selecting the first order before meshing. Only a
    linear start may restart with quadratic tetrahedra. With auto_local,
    unresolved production stress studies may spend two remaining launches
    on local sensitivity checks, separate from the global grids.
    """
    from .project_io import get_project, resolve_project_path

    if type(auto_local) is not bool:
        return {"status": "error", "code": "bad_input", "message": "auto_local must be boolean"}
    if type(auto_order) is not bool:
        return {"status": "error", "code": "bad_input", "message": "auto_order must be boolean"}
    if auto_order and not (
        isinstance(mesh_sizes, list) and 3 <= len(mesh_sizes) <= _MAX_LEVELS
        and all(map(_positive, mesh_sizes)) and len(set(map(float, mesh_sizes))) == len(mesh_sizes)
        and (metrics is None or metrics == [_DISPLACEMENT]) and evaluate_value is None
        and _positive(safety_factor) and _positive(converged_gci_percent)
        and type(timeout) is int and _positive(timeout)
    ):
        return {"status": "error", "code": "bad_input",
                "message": "auto_order requires 3–6 unique positive finite mesh sizes, "
                           "max_displacement only, positive finite GCI controls, "
                           "positive integer timeout and the production solver"}

    clean_sizes: list[float] = []
    for s in mesh_sizes or []:
        try:
            fs = float(s)
        except (TypeError, ValueError):
            continue
        if fs > 0 and fs not in clean_sizes:
            clean_sizes.append(fs)
    if len(clean_sizes) < 2:
        return {"status": "error", "code": "bad_input",
                "message": "mesh_sizes must contain at least 2 distinct positive sizes (3+ recommended for a GCI)"}
    if len(clean_sizes) > _MAX_LEVELS:
        return {"status": "error", "code": "too_many_levels",
                "message": f"mesh convergence is capped at {_MAX_LEVELS} mesh sizes (each is a full solve)"}
    clean_sizes.sort(reverse=True)  # coarse → fine for readability

    metric_names = [m for m in (metrics or _DEFAULT_METRICS) if isinstance(m, str)] or list(_DEFAULT_METRICS)

    try:
        project = get_project(settings, project_id)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "code": "project_not_found", "message": str(exc)}
    pkg = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg is None or not Path(pkg).exists():
        return {"status": "error", "code": "no_package", "message": ".aieng package not found"}

    convergence: dict[str, Any] = {}
    probe_enabled = auto_local and evaluate_value is None and STRESS in metric_names and not auto_order
    check_strength = evaluate_value is None and STRESS in metric_names and not auto_order
    snapshot = _strength_inputs(pkg) if check_strength else None
    if auto_order:
        from .initial_order import choose_initial_order

        initial = choose_initial_order(
            Path(pkg), clean_sizes, max_elements=_MAX_ELEMENTS, max_solves=_MAX_LEVELS
        )
        solves, convergence, trace = _auto_study(
            Path(pkg), clean_sizes, timeout, safety_factor, converged_gci_percent,
            initial_order=initial["element_order"],
        )
    else:
        if evaluate_value is None:
            evaluate_value = make_default_evaluate_size(
                Path(pkg), timeout=timeout, inspect_stress_peak=STRESS in metric_names
            )
        solves = [evaluate_value(s) for s in clean_sizes]
    solved = [s for s in solves if s.get("solver_executed")]

    dropped = [] if auto_order else _out_of_order(solved)
    missing_finest = []
    for metric in ([] if auto_order else metric_names):
        levels = [
            {
                "size": s["size"],
                "value": (s.get("metrics") or {}).get(metric),
                "node_count": s.get("node_count"),
                "element_count": s.get("element_count"),
            }
            for s in solved
            if s["size"] not in dropped and isinstance((s.get("metrics") or {}).get(metric), (int, float))
        ]
        convergence[metric] = analyze_mesh_convergence(
            levels,
            metric_name=metric,
            safety_factor=safety_factor,
            converged_gci_percent=converged_gci_percent,
        )

        # The analyzer drops unusable values and may pass on coarser grids alone.
        rep = convergence[metric]
        if rep["converged"] is True and not any(
            level["size"] == clean_sizes[-1] for level in rep["levels"]
        ):
            missing_finest.append(metric)
            rep.update(converged=None, verdict="indeterminate",
                       message=f"No usable {metric} on the finest attempted mesh ({clean_sizes[-1]:g} mm).")
        elif dropped and rep["converged"] is True and len(rep["levels"]) < 3:
            rep.update(converged=None, verdict="indeterminate",
                       message="Fewer than three of the requested meshes form a refinement series.")

    diagnosis = None
    # Production always supplies the key, even when inspection failed. Legacy
    # injected evaluators without peak evidence retain the scalar-only study.
    if STRESS in convergence and any("stress_peak" in row for row in solves):
        stress = convergence[STRESS]
        diagnosis = diagnose_stress(solves, stress)
        if diagnosis["withhold_reinforcement"] and stress.get("converged") is True:
            stress.update(converged=None, verdict="indeterminate", message=diagnosis["reason"])

    verdicts = {m: rep.get("verdict") for m, rep in convergence.items()}
    all_converged = bool(convergence) and all(
        convergence[m].get("converged") is True for m in convergence
    )
    any_indeterminate = any(
        convergence[m].get("converged") is None for m in convergence
    )

    if not solved:
        overall = "no_solves"
    elif all_converged:
        overall = "converged"
    elif any_indeterminate:
        overall = "indeterminate"
    else:
        overall = "not_converged"

    report: dict[str, Any] = {
        "status": "ok",
        "tool": "cae.mesh_convergence",
        "project_id": project_id,
        "mesh_sizes": clean_sizes,
        "solved_count": len(solved),
        "solves": solves,
        "convergence": convergence,
        "verdicts": verdicts,
        "overall_verdict": overall,
        # The geometry the study describes. The credibility stamp qualifies a
        # claim with a `not_converged` study only when it ran on the CURRENT
        # revision (or records none); a study of a design since edited away
        # says nothing about this one.
        "geometry_revision": _geometry_revision(pkg),
        "next_step": (
            "All requested metrics are mesh-converged within the GCI threshold."
            if overall == "converged"
            else "Add a finer mesh size (smaller mesh_size_mm) and re-run; the reported "
                 "results still carry the per-metric discretization uncertainty (GCI)."
            if overall == "not_converged"
            else "Provide at least three successful solves at progressively finer meshes "
                 "for a Grid Convergence Index."
        ),
        "honesty": {
            "baseline_modified": False,
            "is_discretization_uncertainty_only": True,
            "production_ready": False,
        },
    }

    if diagnosis:
        if probe_enabled:
            from .local_stress import run_local_probe

            probe = run_local_probe(Path(pkg), solves, stress, diagnosis, timeout, _MAX_LEVELS)
            report["local_probe"] = probe
            if probe["status"] != "skipped":
                diagnosis["guidance"] += " " + probe["summary"]
        report["stress_diagnosis"] = diagnosis
        if check_strength:
            _attach_strength(pkg, report, snapshot)
        if diagnosis["withhold_reinforcement"]:
            report["next_step"] = diagnosis["guidance"]
    if dropped:
        report["sizes_not_compared"] = dropped
        if overall != "converged":
            kept = [s["size"] for s in solved if s["size"] not in dropped]
            while len(kept) < 3:
                kept.append(round(kept[-1] * 0.75, 3))
            report["next_step"] = (
                f"The {', '.join(f'{s:g}' for s in dropped)} mm mesh has more elements than a finer one, as happens when small "
                f"curved faces need extra elements. It was not compared. Re-run with mesh_sizes={kept}.")
    if missing_finest:
        report["next_step"] = (
            f"Retry the finest mesh ({clean_sizes[-1]:g} mm) and verify results for "
            + ", ".join(missing_finest) + "."
        )
    if auto_order:
        last = trace[-1]
        reason = last["reason"].replace("_", " ")
        report.update(auto_order=True, initial_order=initial, action_trace=trace,
                      element_order=last["element_order"])
        report["next_step"] = (
            "Maximum displacement converged. Stress was not assessed."
            if overall == "converged" else
            f"Stopped: {reason}. Displacement convergence is unverified. Review the order trace."
        )
    try:
        if not diagnosis:
            _retain_stress_evidence(pkg, report)
        from .project_io import write_json_artifact_to_package
        write_json_artifact_to_package(pkg, MESH_CONVERGENCE_REPORT_PATH, report)
        report["artifact_path"] = MESH_CONVERGENCE_REPORT_PATH
    except Exception as exc:  # noqa: BLE001
        report["artifact_write_error"] = str(exc)

    return report


def _strength_inputs(pkg: Path) -> tuple | None:
    """Snapshot the same explicit inputs used by the package recommender."""
    import yaml
    from aieng.region_strength import strength_inputs_digest

    try:
        with zipfile.ZipFile(pkg) as archive:
            setup, targets, mapping, graph = (
                (yaml.safe_load(archive.read(name)) if name.endswith(".yaml") else json.loads(archive.read(name)))
                if name in archive.namelist() else None
                for name in ("simulation/setup.yaml", "task/design_targets.yaml", "simulation/cae_mapping.json",
                             "graph/feature_graph.json")
            )
        return strength_inputs_digest(setup, targets, mapping, graph), setup, targets, mapping
    except (OSError, ValueError, TypeError, zipfile.BadZipFile, yaml.YAMLError):
        return None


def _attach_strength(pkg: Path, report: dict, snapshot: tuple | None) -> None:
    from aieng.region_strength import assess_regions

    report["strength_inputs_digest"] = None
    report["region_strength"] = {"regions": {}, "reasons": ["Missing or changed strength inputs"]}
    if snapshot is None or snapshot != _strength_inputs(pkg):
        return
    digest, setup, targets, mapping = snapshot
    report["strength_inputs_digest"] = digest
    report["region_strength"] = assess_regions(report, setup, targets, mapping)


def _retain_stress_evidence(pkg: Path, report: dict) -> None:
    """A displacement study must not erase a stress veto or refresh its revision."""
    from .package_inspection import read_package_json

    with zipfile.ZipFile(pkg) as archive:
        if MESH_CONVERGENCE_REPORT_PATH not in archive.namelist():
            return
        previous = read_package_json(archive, MESH_CONVERGENCE_REPORT_PATH)
    if isinstance(previous, dict):
        if "stress_diagnosis" in previous:
            previous = {key: previous[key] for key in ("geometry_revision", "stress_diagnosis", "region_strength")
                        if key in previous}
        elif "prior_stress_study" in previous:
            previous = previous["prior_stress_study"]
        else:
            return
    report["prior_stress_study"] = previous if isinstance(previous, dict) else None
    report["next_step"] += " Check the prior stress study before changing the design."


def _geometry_revision(pkg: Path) -> int | None:
    """The package's current geometry revision, or None if it cannot be read."""
    try:
        from .simulation_runner import _package_geometry_revision

        return _package_geometry_revision(pkg)
    except Exception:  # noqa: BLE001 - an unknown revision is recorded as unknown
        return None
