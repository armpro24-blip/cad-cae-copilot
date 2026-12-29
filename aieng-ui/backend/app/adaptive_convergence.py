"""Bounded refinement for constrained solid static metrics."""
from __future__ import annotations

import math
import sys
from collections.abc import Callable
from typing import Any

from aieng.converters.mesh_convergence import (
    MIN_RECOMMENDED_REFINEMENT_RATIO,
    analyze_mesh_convergence,
)

_TARGET = 1.75
_METRICS = {"max_displacement", "max_von_mises_stress"}


def _positive(value: Any) -> bool:
    return type(value) in (float, int) and 0 < value <= sys.float_info.max


def _metric(levels: list[dict], name: str, limit: float) -> dict:
    report = analyze_mesh_convergence(
        [
            {"size": level["mesh_size_mm"], "element_count": level["element_count"],
             "value": level["metrics"][name]}
            for level in levels
        ],
        metric_name=name,
    )
    finest = levels[-1]["metrics"][name]
    gci = report.get("gci_fine_percent")
    asymptotic = report.get("asymptotic_range")
    upper = None
    if (
        report["verdict"] == "converged"
        and asymptotic is True
        and _positive(gci)
    ):
        # The analyzer's converged verdict requires monotonicity and GCI <= 5%.
        bound = finest + finest * (gci / 100)
        if math.isfinite(bound):
            upper = bound
    return {
        "verdict": report["verdict"],
        "gci_fine_percent": gci if gci is not None and math.isfinite(gci) else None,
        "asymptotic_range": asymptotic,
        "finest": finest,
        "upper_bound": upper,
        "limit": limit,
        "verified": upper is not None and upper <= limit,
    }


def refinement_skip(count: int, previous: int | None, maximum: int) -> dict | None:
    """Return a mesh-only rejection before spending a solid static solve."""
    if count > maximum:
        status = "mesh_budget"
        error = f"Mesh has {count} elements, exceeding the limit of {maximum}"
    elif previous is not None and (ratio := (count / previous) ** (1 / 3)) < MIN_RECOMMENDED_REFINEMENT_RATIO:
        status = "insufficient_refinement"
        error = f"Refinement ratio {ratio} is below {MIN_RECOMMENDED_REFINEMENT_RATIO}"
    else:
        return None
    return {"solver_executed": False, "status": status, "element_count": count,
            "metrics": {}, "error": error}


def assess(
    initial: dict,
    evaluate: Callable[[float], dict],
    *,
    limits: dict[str, float],
    max_extra_solves: int = 3,
    max_elements: int | None = None,
) -> dict[str, Any]:
    """Refine until all constrained finest-grid GCI bands fit or evidence runs out.

    Count attempted extra solves, excluding explicit mesh-only skips. Only
    successful, sufficiently separated grids contribute to the evidence.
    """
    levels: list[dict] = []
    metrics: dict[str, dict] = {}
    solves = skips = 0

    def finish(reason: str) -> dict:
        return {"verified": reason == "verified", "reason": reason, "levels": levels,
                "metrics": metrics, "extra_solves": solves}

    if not limits or not limits.keys() <= _METRICS or not all(map(_positive, limits.values())):
        return finish("invalid_limits")
    if type(max_extra_solves) is not int or max_extra_solves < 0:
        return finish("invalid_budget")

    if max_elements is not None and (type(max_elements) is not int or max_elements < 1):
        return finish("invalid_budget")
    result = initial
    factor = _TARGET
    while True:
        if not isinstance(result, dict) or result.get("solver_executed") is not True:
            return finish("solve_failed")
        if "force_balance" in result and result["force_balance"].get("status") != "balanced":
            return finish("force_balance")
        if result.get("status") != "success":
            return finish("solve_failed")
        if (result.get("mesh_accuracy") or {}).get("band") == "unreliable":
            return finish("unreliable_mesh")
        if "max_von_mises_stress" in limits and (
            (result.get("mesh_accuracy") or {}).get("jacobian") or {}
        ).get("peak_beside_fold"):
            return finish("stress_peak_beside_fold")
        size = result.get("mesh_size_mm")
        count = result.get("element_count")
        if not _positive(size) or not _positive(count) or not float(count).is_integer():
            return finish("invalid_grid")
        values = result.get("metrics")
        if not isinstance(values, dict) or not all(_positive(values.get(k)) for k in limits):
            return finish("invalid_metrics")
        if levels:
            previous = levels[-1]
            ratio = (count / previous["element_count"]) ** (1 / 3)
            if size >= previous["mesh_size_mm"] or ratio < MIN_RECOMMENDED_REFINEMENT_RATIO:
                return finish("insufficient_refinement")
            # Correct the requested step for the actual change in solid grid h.
            factor = max(MIN_RECOMMENDED_REFINEMENT_RATIO,
                         previous["mesh_size_mm"] / size * _TARGET / ratio)
        levels.append({"mesh_size_mm": size, "element_count": count,
                       "metrics": {k: values[k] for k in limits}})
        metrics = {k: _metric(levels, k, limit) for k, limit in limits.items()}
        if any(values[k] > limit for k, limit in limits.items()):
            return finish("limit_exceeded")
        if all(m["verified"] for m in metrics.values()):
            return finish("verified")
        if solves >= max_extra_solves:
            return finish("solve_budget")

        if max_elements is not None:
            max_ratio = (max_elements / count) ** (1 / 3)
            if max_ratio < MIN_RECOMMENDED_REFINEMENT_RATIO:
                return finish("mesh_budget")
            if factor > max_ratio:
                # Aim between the minimum useful spacing ratio and the count ceiling.
                # The mesher still checks the realized number before solving.
                factor = math.sqrt(MIN_RECOMMENDED_REFINEMENT_RATIO * max_ratio)
        coarse, fine = size, None
        request = size / factor
        while True:
            if not 0 < request < size:
                return finish("invalid_grid")
            solves += 1
            try:
                result = evaluate(request)
            except Exception:
                return finish("solve_failed")
            if not isinstance(result, dict) or result.get("solver_executed") is not False:
                break
            status = result.get("status")
            if status not in {"mesh_budget", "insufficient_refinement"}:
                return finish("solve_failed")
            solves -= 1
            skips += 1
            attempted = result.get("element_count")
            if skips > 2 or not _positive(attempted) or not float(attempted).is_integer():
                return finish(status)
            if status == "mesh_budget":
                if max_elements is None:
                    return finish(status)
                fine = request
            else:
                coarse = request
            if fine is not None:
                # The mesher crossed the allowable count interval. Bisect in log h.
                request = math.sqrt(fine * coarse)
            elif max_elements is not None:
                achieved = (attempted / count) ** (1 / 3)
                target = math.sqrt(MIN_RECOMMENDED_REFINEMENT_RATIO * max_ratio)
                request /= max(1.01, target / max(1, achieved))
            else:
                achieved = (attempted / count) ** (1 / 3)
                request /= max(MIN_RECOMMENDED_REFINEMENT_RATIO, _TARGET / max(1, achieved))
