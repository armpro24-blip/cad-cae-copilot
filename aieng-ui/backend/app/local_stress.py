"""Two local grids for sensitivity only; never inputs to convergence or release."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any

from aieng.converters.mesh_convergence import MIN_RECOMMENDED_REFINEMENT_RATIO

from .stress_trend import STRESS

_MAX_TETS = 30_000
_STABLE_PERCENT = 5
_GROWTH_PERCENT = 15


def _positive(value: object) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def _credible(mesh: dict, count: int) -> bool:
    jac = mesh.get("jacobian") or {}
    return (mesh.get("band") == "reliable" and mesh.get("element_type") == "C3D10"
            and mesh.get("element_order") == 2 and jac.get("element_count") == count
            and jac.get("inverted_element_count") == 0 and _positive(jac.get("min_scaled_jacobian")))


def _inward_targets(model: Any, tag: int, center: list, spacing: float) -> list:
    # First moment of material on a spherical shell: follows an inward normal
    # or corner bisector without assuming a section plane or a part orientation.
    moment = [0., 0., 0.]
    for i in range(128):
        z = (i + .5) / 64 - 1
        angle = i * math.pi * (3 - math.sqrt(5))
        r = math.sqrt(1 - z*z)
        u = [r * math.cos(angle), r * math.sin(angle), z]
        if model.isInside(3, tag, [x + spacing*d for x, d in zip(center, u)]):
            moment = [a + b for a, b in zip(moment, u)]
    norm = math.hypot(*moment)
    if norm < 8:
        raise ValueError("No clear inward direction at the peak")
    return [[x + n * spacing * d / norm for x, d in zip(center, moment)] for n in (1, 2, 3)]


@dataclass
class LocalGrid:
    """One local mesh request, populated with verified deck evidence before launch."""

    center: list
    radius: float
    size: float
    targets: list = field(default_factory=list)
    previous_corners: int = 0
    corners: int = 0
    samples: list = field(default_factory=list)

    def configure(self, gmsh: Any, volumes: list, outer: float) -> None:
        """Embed matching points inside a single CAD solid, with spherical grading."""
        if len(volumes) != 1:
            raise ValueError("Local probes require one solid")
        tag = volumes[0][1]
        model = gmsh.model
        if not self.targets:
            self.targets = _inward_targets(model, tag, self.center, self.size)
        for target in self.targets:
            for i in range(1, 9):
                point = [a + (b-a)*i/8 for a, b in zip(self.center, target)]
                if not model.isInside(3, tag, point):
                    raise ValueError("Probe line leaves material")
        points = [model.occ.addPoint(*p) for p in self.targets]
        model.occ.synchronize()
        model.mesh.embed(0, points, 3, tag)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)
        fields = model.mesh.field
        ball = fields.add("Ball")
        for key, value in dict(XCenter=self.center[0], YCenter=self.center[1], ZCenter=self.center[2],
                               Radius=self.radius, Thickness=outer, VIn=self.size, VOut=outer).items():
            fields.setNumber(ball, key, value)
        fields.setAsBackgroundMesh(ball)

    def check_count(self, count: int) -> None:
        """Reject an excessive or empty mesh before solving."""
        if not 0 < count <= _MAX_TETS:
            raise ValueError(f"Local grid has {count} elements; require 1–{_MAX_TETS}")

    def verify(self, deck: str, count: int, accuracy: dict) -> None:
        """Check embedded points on the solver deck, not just the Gmsh model."""
        from aieng.simulation.surface_loads import free_facets, parse_mesh

        self.check_count(count)
        nodes, tets, _ = parse_mesh(deck)
        if not (_credible(accuracy, count) and len(tets) == count
                and all(kind == "C3D10" for _, kind, _ in tets)):
            raise ValueError("Unverified local C3D10 mesh")
        corners = {n for _, _, ids in tets for n in ids[:4]}
        self.corners = sum(math.dist(nodes[n], self.center) <= self.radius for n in corners)
        if not self.corners or self.corners < self.previous_corners * MIN_RECOMMENDED_REFINEMENT_RATIO**3:
            raise ValueError("Insufficient realized refinement inside the fixed sphere")
        boundary = {n for face in free_facets(tets) for n in face.corners}
        for target in self.targets:
            node = min(corners, key=lambda n: math.dist(nodes[n], target))
            error = math.dist(nodes[node], target)
            if node in boundary or error > min(1e-6, self.size * 1e-5):
                raise ValueError("Material point missing or not an interior corner")
            self.samples.append(dict(node=node, target_mm=target, error_mm=error))

    def read_samples(self, frd: Path) -> list:
        """Read only after peak inspection verified the same deck, FRD and step."""
        from aieng.simulation.field_derivation import stress_tensor_from_frd, von_mises
        from aieng.simulation.frd_result_extractor import parse_frd_steps

        fields = parse_frd_steps(frd)
        block, = fields.get("STRESS", []) + fields.get("S", [])
        for sample in self.samples:
            tensor = stress_tensor_from_frd(block["components"], block["node_data"][sample["node"]])
            sample["vm_mpa"] = von_mises(tensor)
        return self.samples


def _peak_matches(peak: dict, value: float, causes: list) -> bool:
    xyz = peak.get("location_mm")
    return (_positive(value) and peak.get("examined") is True and peak.get("value_mpa") == value
            and peak.get("causes") == causes and isinstance(xyz, list) and len(xyz) == 3
            and all(type(x) in (int, float) and math.isfinite(x) for x in xyz))


def _skip(rows: list, analysis: dict, diagnosis: dict, budget: int) -> str | None:
    if diagnosis["classification"] != "inconclusive" or not diagnosis["withhold_reinforcement"]:
        return "Global diagnosis already available"
    if budget - len(rows) < 2:
        return "Two launches unavailable"
    levels = analysis["levels"][:3]
    if len(levels) != 3 or analysis.get("h_basis") != "element_count":
        return "Need three global grids with realized spacing"
    causes = (rows[-1].get("stress_peak") or {}).get("causes")
    if causes not in ([], ["concave_edge"]):
        return "Unsupported peak cause"
    locations = []
    for row, level in zip(reversed(rows), levels):
        count = row["element_count"]
        peak = row.get("stress_peak") or {}
        if not (row["solver_executed"] and row["solve_status"] == "success"
                and row["element_order"] == 2 and type(count) is int and 0 < count < _MAX_TETS
                and _credible(row.get("mesh_accuracy") or {}, count) and not row["assumed_properties"]
                and row["size"] == level["size"] and _positive(row["size"])
                and row["metrics"].get(STRESS) == level["value"]
                and _peak_matches(peak, level["value"], causes)):
            return "Need three reliable, matched C3D10 peaks within budget"
        locations.append(peak["location_mm"])
        if peak.get("ambiguous_edge") or peak.get("concave_segment_mm") != rows[-1]["stress_peak"].get("concave_segment_mm"):
            return "Global peaks near different or ambiguous edges"
    if any(b["h"]/a["h"] < MIN_RECOMMENDED_REFINEMENT_RATIO for a, b in zip(levels, levels[1:])):
        return "Insufficient global refinement"
    # Allow a short excursion along a suspect edge, not unrelated maxima.
    span = levels[0]["size"] * (1.5 if causes else 1)
    if any(math.dist(a, b) > span for a, b in combinations(locations, 2)):
        return "Global peaks too far apart"
    return None


def _compare(report: dict, reference: dict) -> None:
    first, second = report["grids"]
    peak = 100 * (second["peak"]["value_mpa"] / first["peak"]["value_mpa"] - 1)
    changes = [100 * (b["vm_mpa"] / a["vm_mpa"] - 1)
               for a, b in zip(first["samples"], second["samples"])]
    worst = max(map(abs, changes))
    if not all(map(math.isfinite, [peak, *changes])):
        raise ValueError("Nonfinite local changes")
    reason = "Peak and surrounding evidence remain inconclusive."
    if worst <= _STABLE_PERCENT:
        if (reference["causes"] and peak >= _GROWTH_PERCENT
                and second["peak"]["value_mpa"] > reference["value_mpa"]):
            report["classification"] = "suspected_singularity"
            reason = "Check the corner radius; the edge peak grows while nearby stresses stay stable."
        elif (not reference["causes"] and abs(peak) <= _STABLE_PERCENT
              and abs(100 * (second["peak"]["value_mpa"] / reference["value_mpa"] - 1)) <= _STABLE_PERCENT):
            report["classification"] = "stable_hotspot_candidate"
            reason = "Possible physical hotspot; verify global convergence and compare with allowables."
    report.update(status="completed", reason=reason, peak_change_percent=peak,
                  sample_changes_percent=changes, max_abs_sample_change_percent=worst,
                  summary=f"Local peak {peak:+.1f}%; largest absolute nearby change {worst:.1f}%. "
                          f"{reason} Two grids cannot establish convergence or justify reinforcement.")
    if report["peak_tracking"] == "edge_maximum":
        shift = math.dist(first["peak"]["location_mm"], second["peak"]["location_mm"])
        report["local_peak_shift_mm"] = shift
        report["summary"] += (f" Tracking an edge maximum, not a fixed point (local shift {shift:.3g} mm)."
                              " The sampling line stays at the original location.")


def run_local_probe(pkg: Path, rows: list, analysis: dict, diagnosis: dict,
                    timeout: int, budget: int) -> dict:
    """Attempt a matched pair only for credible unresolved global peak clusters."""
    from .simulation_runner import solve_package_static

    report = dict(status="skipped", classification="unknown", grids=[],
                  withhold_reinforcement=diagnosis["withhold_reinforcement"])
    try:
        if reason := _skip(rows, analysis, diagnosis, budget):
            return dict(report, reason=reason)
        reference = rows[-1]["stress_peak"]
        center, outer = reference["location_mm"], rows[-1]["size"]
        segment = reference.get("concave_segment_mm") if reference["causes"] else None
        radius = outer * 2.5
        report.update(status="incomplete", center_mm=center, radius_mm=radius, outer_target_mm=outer,
                      peak_tracking="edge_maximum" if segment else "point_cluster",
                      max_elements=_MAX_TETS, stable_percent=_STABLE_PERCENT, growth_percent=_GROWTH_PERCENT,
                      uncertainty="Observed two-grid sensitivity on one inward line, not GCI or an error "
                                  "bound. Position errors exclude stress recovery and peak migration.")
        targets, previous = [], 0
        for fraction in (.65, .42):
            grid = LocalGrid(center, radius, outer*fraction, targets, previous)
            result = solve_package_static(
                pkg, mesh_size_mm=outer, element_order=2, timeout=timeout, allow_crash_retry=False,
                inspect_stress_peak=True, rebind_faces=True, baseline_package_path=pkg,
                refinement_counts=(None, _MAX_TETS), local_grid=grid,
            )
            if result.get("status") != "success" or result.get("solver_executed") is not True:
                raise ValueError(result.get("error") or "Local solve failed")
            peak = result.get("stress_peak") or {}
            samples = result.get("local_samples") or []
            if peak.get("ambiguous_edge") or peak.get("concave_segment_mm") != segment:
                raise ValueError("Local maximum near a different or ambiguous edge")
            if not (_peak_matches(peak, result["metrics"].get(STRESS), reference["causes"])
                    and math.dist(peak["location_mm"], center) <= (radius if segment else outer)
                    and (segment or not previous or math.dist(peak["location_mm"],
                                                  report["grids"][0]["peak"]["location_mm"]) <= outer)
                    and result["mesh_size_mm"] == outer and result["element_order"] == 2
                    and _credible(result["mesh_accuracy"], result["element_count"])
                    and 0 < result["element_count"] <= _MAX_TETS
                    and grid.corners > 0 and grid.corners >= previous * MIN_RECOMMENDED_REFINEMENT_RATIO**3
                    and len(samples) == 3 and not result.get("assumed_properties")
                    and [s["target_mm"] for s in samples] == grid.targets
                    and all(_positive(s["vm_mpa"]) and 0 <= s["error_mm"] <= 1e-6 for s in samples)):
                raise ValueError(result.get("local_error") or "Unmatched local peak, grid or material points")
            report["grids"].append(dict(local_target_mm=grid.size, element_count=result["element_count"],
                                        distance_from_center_mm=math.dist(peak["location_mm"], center),
                                        local_corner_count=grid.corners, samples=samples, peak=peak))
            targets, previous = grid.targets, grid.corners
        _compare(report, reference)
    except Exception as exc:  # Optional probes must not discard the global study.
        report.update(reason=str(exc), summary="Local sensitivity unverified. Keep reinforcement on hold.")
    return report
