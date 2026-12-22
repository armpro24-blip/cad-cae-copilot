"""Compare competing stress peaks in fixed, disjoint seed neighborhoods."""
from itertools import combinations
import math

import numpy as np


def competition_rules() -> dict:
    """Empirical evidence thresholds bound into the recipe preview."""
    return dict(max_cores=4, competitor_fraction=.9, min_ips=16, extend_refined_boundary_sizes=False,
                volume_relative_span=.10, min_peak_growth=.10)


def observe(local, evidence, points, stress, volume):
    """Keep seed IDs even when the largest stress moves to another core."""
    rules = local["rules"]
    radius = rules["core_radius_mm"]
    threshold = rules["competitor_fraction"] * stress.max()
    if local["level"] == 0:
        available = stress >= threshold
        centers = local["centers_mm"] = []
        while available.any() and len(centers) < rules["max_cores"]:
            point = points[np.where(available, stress, -1).argmax()]
            centers.append(point.tolist())
            available &= np.linalg.norm(points - point, axis=1) > 2 * radius

    covered = np.zeros(len(points), dtype=bool)
    rows = evidence["hotspots"] = []
    for site, center in enumerate(local["centers_mm"], 1):
        inside = np.linalg.norm(points - center, axis=1) <= radius
        if not inside.any():
            raise ValueError(f"No eligible integration points in hotspot {site}.")
        covered |= inside
        peak = np.where(inside, stress, -1).argmax()
        rows.append(dict(site=site, center_mm=center, peak_mm=points[peak].tolist(),
                         peak_mpa=float(stress[peak]), ips=int(inside.sum()),
                         volume_mm3=float(volume[inside].sum()),
                         mean_mpa=float(np.average(stress[inside], weights=volume[inside]))))
    for rank, row in enumerate(sorted(rows, key=lambda r: -r["peak_mpa"]), 1):
        row["rank"] = rank
    competitors = stress >= threshold
    missed = ~covered & competitors
    evidence["competitors_covered"] = not missed.any()
    if missed.any():
        peak = np.where(missed, stress, -1).argmax()
        evidence["uncovered_competitors"] = dict(
            ips=int(missed.sum()), total_competitor_ips=int(competitors.sum()),
            peak_mm=points[peak].tolist(), peak_mpa=float(stress[peak]),
            min_mm=points[missed].min(axis=0).tolist(), max_mm=points[missed].max(axis=0).tolist())
    else:
        evidence.pop("uncovered_competitors", None)


def summarize(levels, rules, limit):
    """Screen trends only. The peak design check still applies to every mesh."""
    results = []
    for track in zip(*(level["hotspots"] for level in levels), strict=True):
        peaks = [row["peak_mpa"] for row in track]
        means = [row["mean_mpa"] for row in track]
        volumes = [row["volume_mm3"] for row in track]
        drift = max(math.dist(a["peak_mm"], b["peak_mm"]) for a, b in combinations(track, 2))
        if min(peaks + means) <= 0:
            raise ValueError("Nonpositive stress in tracked hotspot.")
        peak_span = (max(peaks) - min(peaks)) / peaks[-1]
        mean_span = (max(means) - min(means)) / means[-1]
        volume_span = (max(volumes) - min(volumes)) / volumes[-1]
        adequate = (min(r["ips"] for r in track) >= rules["min_ips"]
                    and volume_span <= rules["volume_relative_span"]
                    and drift <= rules["max_peak_drift_mm"]
                    and mean_span <= rules["stress_relative_span"])
        diagnosis = "inconclusive"
        if adequate and min(means) > limit:
            diagnosis = "sustained_overlimit"
        elif (adequate and max(means) <= limit < peaks[-1]
              and all((b - a) / a >= rules["min_peak_growth"] for a, b in zip(peaks, peaks[1:]))):
            diagnosis = "suspected_singularity"
        results.append(dict(site=track[0]["site"], diagnosis=diagnosis, max_drift_mm=drift,
                            peak_relative_span=peak_span, mean_relative_span=mean_span,
                            volume_relative_span=volume_span,
                            stable=adequate and peak_span <= rules["stress_relative_span"]))
    return results
