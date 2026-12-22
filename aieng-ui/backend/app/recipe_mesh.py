"""Local recipe sizing and pre-solve checks on the realized deck."""
from itertools import combinations

import numpy as np


_CORE = 1.5
_TARGET = (1, .42, .25)
_FAR = 4
_MIN_REDUCTION = .15
_FAR_CHANGE = .10


def local_rules(size: float) -> dict:
    """Bind the mesh and sensitivity criteria to preview and replay."""
    return dict(targets_mm=[size * factor for factor in _TARGET],
                core_radius_mm=_CORE * size, transition_mm=_CORE * size,
                far_beyond_mm=_FAR * size, min_core_edge_reduction=_MIN_REDUCTION,
                max_far_count_and_edge_change=_FAR_CHANGE, displacement_relative_span=.01,
                stress_relative_span=.05, max_peak_drift_mm=_TARGET[-1] * size)


def install_field(field, local: dict, size: float) -> None:
    """Keep the seed unchanged; refine around its measured peak thereafter."""
    level = local["level"]
    if level == 0:
        return
    ball = field.add("Ball")
    for axis, value in zip("XYZ", local["center_mm"], strict=True):
        field.setNumber(ball, axis + "Center", value)
    field.setNumber(ball, "Radius", _CORE * size)
    field.setNumber(ball, "Thickness", _CORE * size)
    field.setNumber(ball, "VIn", _TARGET[level] * size)
    field.setNumber(ball, "VOut", size)
    field.setAsBackgroundMesh(ball)


def _resolution(center, size, centroids, longest) -> dict:
    distance = np.linalg.norm(centroids - center, axis=1)
    stats = {}
    for region, mask in (("core", distance <= _CORE * size), ("far", distance > _FAR * size)):
        edges = longest[mask]
        stats[region + "_count"] = len(edges)
        stats[region + "_h_mm"] = float(np.median(edges)) if len(edges) else None
    return stats


def probe_mesh(local: dict, evidence: dict, size: float, coordinates: np.ndarray) -> None:
    """Compare corner-centroid regions once the seed peak becomes available."""
    corners = coordinates[:, :4]
    longest = np.maximum.reduce([np.linalg.norm(corners[:, i] - corners[:, j], axis=1)
                                 for i, j in combinations(range(4), 2)])
    geometry = corners.mean(axis=1), longest
    level = local["level"]
    probe = evidence["mesh_probe"] = dict(level=level, background_mm=size)
    if level == 0:
        local["_seed"] = geometry
        local["_seed_probe"] = probe
        return

    center = local["center_mm"]
    if level == 1:
        baseline = _resolution(center, size, *local.pop("_seed"))
        local.pop("_seed_probe").update(center_mm=center, baseline=baseline, current=baseline)
        local["_baseline"] = local["_previous"] = baseline
    baseline, previous = local["_baseline"], local["_previous"]
    current = _resolution(center, size, *geometry)
    probe.update(center_mm=center, target_mm=_TARGET[level] * size, baseline=baseline, current=current)
    if any(not stats["core_count"] or not stats["far_count"] for stats in (baseline, current)):
        raise ValueError("Empty core or far mesh sampling region")
    for key in ("far_count", "far_h_mm"):
        if not 1 - _FAR_CHANGE <= current[key] / baseline[key] <= 1 + _FAR_CHANGE:
            raise ValueError(f"{key} changed by more than 10% from the seed")
    if current["core_h_mm"] > (1 - _MIN_REDUCTION) * previous["core_h_mm"]:
        raise ValueError("Core median longest edge did not decrease by at least 15%")
    local["_previous"] = current
