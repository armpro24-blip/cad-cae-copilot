"""Compare competing stress peaks in fixed, disjoint seed neighborhoods."""
from itertools import combinations
import math

import numpy as np


def competition_rules() -> dict:
    """Empirical evidence thresholds bound into the recipe preview."""
    return dict(max_cores=4, max_seed_balls=16, competitor_fraction=.9, min_ips=16,
                extend_seed_boundary_sizes=False, extend_refined_boundary_sizes=False,
                volume_relative_span=.10, min_peak_growth=.10)


def _seed_regions(points, stress, rules):
    """Cover strongest samples first. Touching balls form one disjoint sampling region."""
    radius = rules["core_radius_mm"]
    available = stress >= rules["competitor_fraction"] * stress.max()
    regions = []
    for _ in range(rules["max_seed_balls"]):
        if not available.any():
            break
        point = points[np.where(available, stress, -1).argmax()]
        touching = [group for group in regions if any(math.dist(point, c) <= 2 * radius for c in group)]
        if touching:
            group = touching[0]
            for other in touching[1:]:
                group.extend(other)
                regions.remove(other)
        else:
            group = []
            regions.append(group)
        group.append(point.tolist())
        available &= np.linalg.norm(points - point, axis=1) > radius
    return regions[:rules["max_cores"]]


def observe(local, evidence, points, stress, volume):
    """Keep seed IDs even when the largest stress moves to another core."""
    rules = local["rules"]
    radius = rules["core_radius_mm"]
    threshold = rules["competitor_fraction"] * stress.max()
    if local["level"] == 0:
        regions = local["regions_mm"] = _seed_regions(points, stress, rules)
        local["centers_mm"] = [c for region in regions for c in region]

    covered = np.zeros(len(points), dtype=bool)
    rows = evidence["hotspots"] = []
    fields = local.setdefault("_site_fields", {})[local["level"]] = []
    for site, region in enumerate(local["regions_mm"], 1):
        inside = np.zeros(len(points), dtype=bool)
        for center in region:
            inside |= np.linalg.norm(points - center, axis=1) <= radius
        if not inside.any():
            raise ValueError(f"No eligible integration points in hotspot {site}.")
        covered |= inside
        fields.append((points[inside], stress[inside]))
        peak = np.where(inside, stress, -1).argmax()
        rows.append(dict(site=site, center_mm=region[0], ball_centers_mm=region, peak_mm=points[peak].tolist(),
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


def _compare_positions(a, b, earlier, later, rules):
    """Cross-probe both fields along the line between their sampled maxima."""
    radius = rules["max_peak_drift_mm"]
    distance = math.dist(a["peak_mm"], b["peak_mm"])
    result = dict(distance_mm=distance, pattern="within_drift")
    if distance <= radius:
        return result
    probes = np.linspace(a["peak_mm"], b["peak_mm"], math.ceil(distance / radius) + 1)

    def profile(field, peak):
        points, stress = field
        ratios = []
        for probe in probes:
            samples = stress[np.linalg.norm(points - probe, axis=1) <= radius]
            ratios.append(float(samples.max() / peak) if samples.size else None)
        return ratios

    first = profile(earlier, a["peak_mpa"])
    second = profile(later, b["peak_mpa"])
    cutoff = 1 - rules["stress_relative_span"]
    pattern = "unresolved"
    if None not in first + second:
        if min(first + second) >= cutoff:
            pattern = "near_tied_path"
        elif first[-1] < cutoff and second[0] < cutoff:
            pattern = "localization_shift"
    result.update(pattern=pattern, earlier_ratios=first, later_ratios=second)
    return result


def localization(levels, fields, rules):
    """Separate global winner changes from within-site movement. No acceptance effect."""
    winners = []
    for level in levels:
        sites = sorted(level["hotspots"], key=lambda row: row["rank"])
        gap = sites[0]["peak_mpa"] - sites[1]["peak_mpa"] if len(sites) > 1 else None
        winners.append(dict(site=None if gap == 0 else sites[0]["site"], runner_up_gap_mpa=gap))
    pairs = []
    for i, j in combinations(range(len(levels)), 2):
        for a, b, first, second in zip(levels[i]["hotspots"], levels[j]["hotspots"],
                                       fields[i], fields[j], strict=True):
            pairs.append(dict(site=a["site"], levels=[i, j],
                              **_compare_positions(a, b, first, second, rules)))
    return dict(winners=winners, comparisons=pairs)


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
