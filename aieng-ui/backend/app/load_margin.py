"""One perturbed static solve on the screening winner's mesh."""
from __future__ import annotations

import math
from pathlib import Path
from tempfile import TemporaryDirectory

from aieng.converters.sizing_sweep import extract_static_metrics


def _turned_deck(deck: str, applied: list[float]) -> tuple[str, list[float]]:
    # Rotate all nodal forces together, preserving their relative directions.
    # Rotate in the plane of the resultant and its least aligned Cartesian axis.
    magnitude = math.hypot(*applied)
    if not magnitude or "*DLOAD" in deck or deck.count("*CLOAD") != 1:
        raise ValueError("Requires a nonzero resultant and only concentrated or distributed forces")
    u = [x / magnitude for x in applied]
    k = min(range(3), key=lambda i: abs(u[i]))
    v = [float(i == k) - u[k] * x for i, x in enumerate(u)]
    length = math.hypot(*v)
    v = [x / length for x in v]
    angle = math.radians(5)
    c, s = math.cos(angle), math.sin(angle)
    lines = deck.splitlines()
    start, end = lines.index("*CLOAD") + 1, lines.index("*NODE FILE")
    turned = []
    for line in lines[start:end]:
        target, dof, value = line.split(",")
        j = int(dof) - 1
        for i in range(3):
            factor = ((i == j) + (c - 1) * (u[i]*u[j] + v[i]*v[j])
                      + s * (v[i]*u[j] - u[i]*v[j]))
            if factor:
                turned.append(f"{target}, {i+1}, {1.1 * float(value) * factor:.10g}")
    axis = [u[i-2] * v[i-1] - u[i-1] * v[i-2] for i in range(3)]
    return "\n".join(lines[:start] + turned + lines[end:]) + "\n", axis


def probe_margin(solve: dict, constraint: dict, timeout: int) -> dict:
    """Recheck the screening limits once, with no retry or nominal write-back."""
    from .simulation_runner import _extract_metrics, _run_calculix, _solver_log_error_line

    evidence = {"status": "unknown", "extra_solves": 0}
    limits = {"max_displacement": constraint["displacement_limit"],
              "max_von_mises_stress": constraint["allowable_stress"]}
    limits = {name: limit for name, limit in limits.items() if limit is not None}
    nominal = solve.get("force_balance") or {}
    if not limits or nominal.get("status") != "balanced" or not solve.get("static_deck"):
        return {**evidence, "reason": "Requires explicit limits and a balanced nominal deck"}
    try:
        deck, axis = _turned_deck(solve["static_deck"], nominal["applied_n"])
        with TemporaryDirectory(prefix="aieng_margin_") as folder:
            job = Path(folder) / "margin.inp"
            job.write_text(deck)
            evidence.update(extra_solves=1, load_factor=1.1, rotation_deg=5, rotation_axis=axis, limits=limits)
            rc, log, frd = _run_calculix(job, job.parent, timeout=min(timeout, 180))
            if rc or not frd or _solver_log_error_line(log):
                return {**evidence, "reason": "Perturbed solve failed"}
            extracted = _extract_metrics(frd)
        metrics = extract_static_metrics(extracted)
        balance = extracted["force_balance"]
        evidence.update(metrics=metrics, force_balance=balance)
        before, after = nominal["applied_n"], balance.get("applied_n")
        if balance["status"] != "balanced" or not after:
            return {**evidence, "reason": "Perturbed equilibrium not established"}
        scale = math.hypot(*before)
        if (not math.isclose(math.hypot(*after), 1.1 * scale, rel_tol=1e-6)
                or not math.isclose(math.fsum(x*y for x, y in zip(before, after)),
                                    1.1 * scale**2 * math.cos(math.radians(5)), rel_tol=1e-6)):
            return {**evidence, "reason": "Perturbed force differs from intended load"}
        evidence["tested_direction"] = [x / math.hypot(*after) for x in after]
        if any(metrics[k] is None or not math.isfinite(metrics[k]) for k in limits):
            return {**evidence, "reason": "Incomplete perturbed metrics"}
        violations = [k for k in limits if metrics[k] > limits[k]]
        return {**evidence, "violations": violations,
                "status": "no_margin" if violations else "passes_tested_load"}
    except Exception as exc:
        return {**evidence, "reason": f"Load check failed: {type(exc).__name__}: {exc}"}
