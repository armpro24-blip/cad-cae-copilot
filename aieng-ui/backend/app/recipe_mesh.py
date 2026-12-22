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


def _centers(local: dict) -> list:
    if "centers_mm" not in local:
        return [local["center_mm"]]
    centers = local["centers_mm"]
    limit = local.get("rules", {}).get("max_seed_balls", 4)
    if not isinstance(centers, list) or not 1 <= len(centers) <= limit or any(
        not isinstance(c, list) or len(c) != 3 for c in centers
    ):
        raise ValueError(f"centers_mm must contain 1 to {limit} xyz lists")
    return centers


def install_field(field, local: dict, size: float) -> None:
    """Keep the seed unchanged; refine all measured peaks simultaneously."""
    level = local["level"]
    if level == 0:
        return
    balls = []
    for center in _centers(local):
        ball = field.add("Ball")
        balls.append(ball)
        for axis, value in zip("XYZ", center, strict=True):
            field.setNumber(ball, axis + "Center", value)
        field.setNumber(ball, "Radius", _CORE * size)
        field.setNumber(ball, "Thickness", _CORE * size)
        field.setNumber(ball, "VIn", _TARGET[level] * size)
        field.setNumber(ball, "VOut", size)
    background = balls[0]
    if "centers_mm" in local:
        background = field.add("Min")
        field.setNumbers(background, "FieldsList", balls)
    field.setAsBackgroundMesh(background)


def _resolution(centers, size, centroids, longest) -> dict:
    far = np.ones(len(centroids), dtype=bool)
    cores = []
    for center in centers:
        distance = np.linalg.norm(centroids - center, axis=1)
        edges = longest[distance <= _CORE * size]
        cores.append(dict(core_count=len(edges), core_h_mm=float(np.median(edges)) if len(edges) else None))
        far &= distance > _FAR * size
    edges = longest[far]
    return dict(cores=cores, far_count=len(edges), far_h_mm=float(np.median(edges)) if len(edges) else None)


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

    centers = _centers(local)
    multi = "centers_mm" in local
    location = dict(centers_mm=centers) if multi else dict(center_mm=centers[0])

    def report(stats):
        if multi:
            return stats
        return dict(**stats["cores"][0], far_count=stats["far_count"], far_h_mm=stats["far_h_mm"])

    if level == 1:
        baseline = _resolution(centers, size, *local.pop("_seed"))
        seed_stats = report(baseline)
        local.pop("_seed_probe").update(**location, baseline=seed_stats, current=seed_stats)
        local["_baseline"] = local["_previous"] = baseline
    baseline, previous = local["_baseline"], local["_previous"]
    current = _resolution(centers, size, *geometry)
    probe.update(**location, target_mm=_TARGET[level] * size,
                 baseline=report(baseline), current=report(current))
    if any(not stats["far_count"] or any(not c["core_count"] for c in stats["cores"])
           for stats in (baseline, current)):
        raise ValueError("Empty core or far mesh sampling region")
    for key in ("far_count", "far_h_mm"):
        if not 1 - _FAR_CHANGE <= current[key] / baseline[key] <= 1 + _FAR_CHANGE:
            raise ValueError(f"{key} changed by more than 10% from the seed")
    for core, prior in zip(current["cores"], previous["cores"], strict=True):
        if core["core_h_mm"] > (1 - _MIN_REDUCTION) * prior["core_h_mm"]:
            raise ValueError("Core median longest edge did not decrease by at least 15%")
    local["_previous"] = current
