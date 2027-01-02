"""Recheck explicit constraints on the screening winner, without reranking."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable

from .adaptive_convergence import assess

MAX_EXTRA_SOLVES = 3
_MAX_ELEMENTS = 90_000


def validate_verification(enabled: bool, stress: float | None, displacement: float | None,
                          evaluator: Any) -> None:
    """Require explicit limits and an evaluator that retains the solved package."""
    if not isinstance(enabled, bool):
        raise ValueError("verify_convergence must be a boolean")
    if enabled and stress is None and displacement is None:
        raise ValueError("verify_convergence requires stress_limit or displacement_limit")
    if enabled and evaluator is not None:
        raise ValueError("verify_convergence requires the default evaluator")


def _key(record: dict) -> Any:
    # DOE display labels round distinct parameter values to the same string.
    point = record.get("parameters", record["value"])
    if "material" in record:
        return {"parameters": point, "material": record["material"]}
    return point


class WinnerConvergence:
    """Retain just the current best feasible package and its raw screening solve."""

    def __init__(self, rank: Callable[[list[dict]], dict], check_margin: bool = False):
        self.check_margin = check_margin
        self.rank = rank
        self.best: dict | None = None
        self.package: bytes
        self.initial: dict

    def consider(self, record: dict, package: Path, solve: dict) -> None:
        """Rank incumbent first so it wins ties, as in the final stable ranking."""
        candidates = [self.best, record] if self.best is not None else [record]
        winner = self.rank(candidates)["recommended"]
        # A degenerate DOE interval can repeat a point with a different solve.
        if winner is not None and (
            self.best is None or _key(winner) != _key(self.best)
            or winner["objective_value"] != self.best["objective_value"]
        ):
            self.best = winner
            self.package = package.read_bytes()
            self.initial = solve

    def check_load(self, report: dict, timeout: int, remaining: int) -> None:
        """Test the exact recommended design once, keeping the nominal ranking."""
        from .load_margin import probe_margin

        winner = report["recommended"]
        evidence = {"status": "unknown", "extra_solves": 0}
        if winner is None:
            evidence["reason"] = "no_recommendation"
        elif remaining <= 0:
            evidence["reason"] = "budget_exhausted"
        elif self.best is None or _key(winner) != _key(self.best):
            evidence["reason"] = "winner_package_mismatch"
        else:
            evidence = probe_margin(self.initial, report["constraint"], timeout)
        report["load_margin"] = evidence
        if winner is not None:
            evidence["screening_winner"] = _key(winner)
            if evidence["status"] != "passes_tested_load":
                report.update(recommended=None, safe_to_apply=False,
                              recommendation_reason=f"Load sensitivity: {evidence['status']}. See load_margin.")
                if report.get("refinement"):
                    report["refinement"]["recommended"] = False

    def verify(self, report: dict, baseline: Path, timeout: int) -> None:
        """Gate the recommendation without changing screening metrics or counts."""
        winner = report["recommended"]
        evidence = report["convergence"] = {
            "scope": "Explicit constraints only; ranking and variant metrics are screening results.",
            "screening_winner": _key(winner) if winner else None,
            "verified": False, "extra_solves": 0, "reason": "no_feasible_winner",
        }
        if winner is None:
            return
        if self.best is None or _key(winner) != _key(self.best):
            evidence["reason"] = "winner_package_mismatch"
        else:
            constraint = report["constraint"]
            limits = {"max_displacement": constraint["displacement_limit"],
                      "max_von_mises_stress": constraint["allowable_stress"]}
            evidence.update(self._assess(
                baseline, timeout, {k: v for k, v in limits.items() if v is not None}
            ))
        if not evidence["verified"]:
            report.update(
                recommended=None, safe_to_apply=False,
                recommendation_reason=f"Screening winner not verified: {evidence['reason']}.",
            )
            refinement = report.get("refinement")
            if refinement and "recommended" in refinement:
                refinement["recommended"] = False

    def _assess(self, baseline: Path, timeout: int, limits: dict[str, float]) -> dict:
        from .simulation_runner import solve_package_static

        previous = self.initial.get("element_count")
        with TemporaryDirectory(prefix="aieng_verify_") as folder:
            package = Path(folder) / "variant.aieng"
            package.write_bytes(self.package)

            def evaluate(size: float) -> dict:
                nonlocal previous
                result = solve_package_static(
                    package, mesh_size_mm=size, timeout=timeout, rebind_faces=True,
                    baseline_package_path=baseline, repair_marginal_tets=True,
                    elements_per_circle=round(12 * self.initial["mesh_size_mm"] / size),
                    refinement_counts=(previous, _MAX_ELEMENTS),
                    allow_crash_retry=not self.check_margin and "material" not in self.best,
                )
                if result.get("solver_executed"):
                    previous = result.get("element_count")
                return result

            return assess(self.initial, evaluate, limits=limits,
                          max_elements=_MAX_ELEMENTS, max_extra_solves=MAX_EXTRA_SOLVES)
