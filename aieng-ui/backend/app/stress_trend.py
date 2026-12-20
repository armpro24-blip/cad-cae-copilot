"""Qualify scalar stress convergence with evidence about the physical peak."""
from __future__ import annotations

import math
from itertools import combinations

from aieng.converters.mesh_convergence import MIN_RECOMMENDED_REFINEMENT_RATIO

STRESS = "max_von_mises_stress"
_CAUSES = ("concave_edge", "restrained_face", "concentrated_load")


def _uncertain(reason: str, guidance: str | None = None) -> dict:
    return {
        "classification": "inconclusive",
        "reason": reason,
        "guidance": guidance or "Check the peak location, geometry, loads and restraints. Track the same "
                    "peak on three reliable, successively refined meshes before considering reinforcement.",
        "withhold_reinforcement": True,
    }


def _finite(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def diagnose_stress(solves: list[dict], analysis: dict) -> dict:
    """Check the last three coarse-to-fine attempts against the actual GCI triple."""
    grids = solves[-3:]
    levels = analysis["levels"][:3]
    if len(grids) < 3 or len(levels) < 3 or analysis["h_basis"] != "element_count":
        return _uncertain("Need three successful stress solves with realized element counts.")

    order = grids[0].get("element_order")
    locations = []
    features = []
    for row, level in zip(grids, reversed(levels)):
        if (row.get("solver_executed") is not True or row.get("solve_status") != "success"
                or row["size"] != level["size"] or type(row.get("element_count")) is not int):
            return _uncertain("The finest three attempts must all succeed and match the GCI grids.")
        mesh = row.get("mesh_accuracy")
        expected_type = "C3D4" if order == 1 else "C3D10"
        if not (
            type(row.get("element_order")) is int and row["element_order"] == order
            and order in (1, 2) and isinstance(mesh, dict) and mesh.get("band") == "reliable"
            and mesh.get("element_order", order) == order
            and mesh.get("element_type", expected_type) == expected_type
        ):
            return _uncertain("The three meshes must be reliable and use the same element order.")

        peak = row.get("stress_peak")
        if not isinstance(peak, dict) or peak.get("examined") is not True:
            return _uncertain("A peak could not be checked against geometry and boundary conditions.")
        xyz = peak.get("location_mm")
        causes = peak.get("causes")
        if not (
            _finite(peak.get("value_mpa")) and peak["value_mpa"] == level["value"] > 0
            and isinstance(xyz, list) and len(xyz) == 3 and all(map(_finite, xyz))
            and isinstance(causes, list) and all(c in _CAUSES for c in causes)
        ):
            return _uncertain("Peak evidence is incomplete or does not match the reported stress.")
        locations.append(xyz)
        features.append(set(causes))

    if any(b["h"] / a["h"] < MIN_RECOMMENDED_REFINEMENT_RATIO for a, b in zip(levels, levels[1:])):
        return _uncertain("Realized mesh spacing is too similar for a credible stress trend.")
    # Allow nodal sampling jitter within one fine target element, not a drift
    # across the part in individually small steps.
    if features.count(features[0]) != 3 or any(
        math.dist(a, b) > levels[0]["size"] for a, b in combinations(locations, 2)
    ):
        if all("concave_edge" in f for f in features):
            return _uncertain(
                "All peaks lie near concave edges, but their positions or nearby features changed.",
                "Check the modeled corner radii and compare stress at fixed distances from each "
                "edge. A moving maximum cannot establish a singularity.",
            )
        return _uncertain("The peak moved or its nearby features changed during refinement.")

    fine, medium, coarse = (level["value"] for level in levels)
    if ("concave_edge" in features[0] and coarse < medium < fine
            and analysis["verdict"] == "diverging_not_converged"):
        return {
            "classification": "suspected_singularity",
            "reason": "The same concave-edge peak grows without convergence under refinement.",
            "guidance": "Check the modeled corner radius and boundary conditions; assess stress "
                        "away from the edge rather than sizing reinforcement from this peak.",
            "withhold_reinforcement": True,
        }
    if features[0]:
        return _uncertain("Proximity to a corner, restraint or concentrated load makes this peak ambiguous.")
    if (analysis["verdict"] == "converged" and analysis["asymptotic_range"] is True
            and analysis["non_monotonic"] is False and analysis["gci_fine_percent"] > 0):
        return {
            "classification": "resolved_hotspot",
            "reason": "The same peak away from suspect features shows monotone, asymptotic GCI convergence.",
            "guidance": "Compare this candidate with the applicable allowable and account for "
                        "uncertainty. A resolved peak alone does not establish weakness.",
            "withhold_reinforcement": False,
        }
    if (analysis["verdict"] == "not_converged_refine_further"
            and analysis["asymptotic_range"] is True and analysis["non_monotonic"] is False):
        return _uncertain(
            "The peak location is stable, but the fine-grid GCI exceeds the convergence threshold.",
            "Inspect the local mesh around this candidate hotspot. Refine the region and "
            "verify convergence on comparable meshes before evaluating reinforcement.",
        )
    return _uncertain("The peak lacks monotone, asymptotic GCI convergence.")
