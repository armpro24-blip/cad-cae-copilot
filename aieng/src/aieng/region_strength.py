"""Screen mapped regions for design hypotheses, not for acceptance."""
from __future__ import annotations

import hashlib
import json
import math
from itertools import combinations

from .converters.mesh_convergence import (
    DEFAULT_CONVERGED_GCI_PERCENT,
    DEFAULT_GCI_SAFETY_FACTOR,
    MIN_RECOMMENDED_REFINEMENT_RATIO,
    analyze_mesh_convergence,
)

_STRESS = "max_von_mises_stress"
_DISP = "max_displacement"


def strength_inputs_digest(setup: dict, design_targets: dict, mapping: dict, graph: dict | None = None) -> str:
    """Fingerprint parsed inputs including optional feature graph, independent of object key order."""
    data = json.dumps([setup, design_targets, mapping, graph], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _doc(value) -> dict:
    return value if isinstance(value, dict) else {}


def _finite(value) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def _positive(value) -> bool:
    return _finite(value) and value > 0


def _matched_grids(rows: list[dict]) -> bool:
    if len(rows) != 3:
        return False
    order = rows[0].get("element_order")
    expected_type = "C3D4" if order == 1 else "C3D10"
    for row in rows:
        mesh = _doc(row.get("mesh_accuracy"))
        if not (
            row.get("solver_executed") is True and row.get("solve_status") == "success"
            and _positive(row.get("size")) and type(row.get("element_count")) is int
            and row["element_count"] > 0 and type(row.get("element_order")) is int
            and row["element_order"] == order and order in (1, 2)
            and mesh.get("band") == "reliable" and mesh.get("element_order", order) == order
            and mesh.get("element_type", expected_type) == expected_type
        ):
            return False
    return all(
        a["size"] > b["size"] and (b["element_count"] / a["element_count"]) ** (1 / 3)
        >= MIN_RECOMMENDED_REFINEMENT_RATIO for a, b in zip(rows, rows[1:])
    )


def _stable(peaks: list[dict], size: float) -> bool:
    for peak in peaks:
        xyz = peak.get("location_mm")
        if not (
            peak.get("examined") is True and peak.get("causes") == []
            and _positive(peak.get("value_mpa")) and isinstance(xyz, list)
            and len(xyz) == 3 and all(map(_finite, xyz))
        ):
            return False
    return all(math.dist(a["location_mm"], b["location_mm"]) <= size
               for a, b in combinations(peaks, 2))


def _gci(rows: list[dict], values: list, report: dict, *, regional=False) -> float | None:
    """Rebuild the finest triple; do not let relaxed study settings weaken screening."""
    factor = report.get("safety_factor", DEFAULT_GCI_SAFETY_FACTOR)
    tolerance = report.get("converged_gci_percent", DEFAULT_CONVERGED_GCI_PERCENT)
    if not (_positive(factor) and _positive(tolerance) and all(map(_positive, values))):
        return None
    analysis = analyze_mesh_convergence(
        [dict(size=r["size"], element_count=r["element_count"], value=v)
         for r, v in zip(rows, values)],
        safety_factor=max(factor, DEFAULT_GCI_SAFETY_FACTOR),
        converged_gci_percent=min(tolerance, DEFAULT_CONVERGED_GCI_PERCENT),
    )
    if not regional:
        levels = report.get("levels")
        if not (
            report.get("converged") is True and report.get("h_basis") == "element_count"
            and isinstance(levels, list) and len(levels) >= 3
            and all(_doc(a).get(k) == b[k] for a, b in zip(levels, analysis["levels"])
                    for k in ("size", "value", "element_count"))
            and report.get("verdict") == analysis["verdict"]
        ):
            return None
        if report.get("metric") == _DISP and analysis["verdict"] == "converged_flat" and len(set(values)) == 1:
            return 0.0
        if not (report.get("asymptotic_range") is True and report.get("non_monotonic") is False
                and _positive(report.get("gci_fine_percent"))):
            return None
    if analysis["verdict"] != "converged" or not analysis["asymptotic_range"]:
        return None
    pct = analysis["gci_fine_percent"]
    if not _positive(pct):
        return None
    return pct if regional else max(pct, report["gci_fine_percent"])


def _band(value: float, pct: float) -> tuple[float, float]:
    # The converter rounds GCI percentages to four decimal places.
    error = value * ((pct + 0.00005) / 100)
    return value - error, value + error


def _global_band(study: dict, rows: list[dict], metric: str) -> tuple | None:
    report = _doc(_doc(study.get("convergence")).get(metric))
    values = [_doc(row.get("metrics")).get(metric) for row in rows]
    if metric == _STRESS:
        diagnosis = _doc(study.get("stress_diagnosis"))
        peaks = [_doc(row.get("stress_peak")) for row in rows]
        if not (
            diagnosis.get("classification") == "resolved_hotspot"
            and diagnosis.get("withhold_reinforcement") is False
            and isinstance(diagnosis.get("reason"), str) and diagnosis["reason"].strip()
            and _stable(peaks, rows[-1]["size"])
            and values == [p["value_mpa"] for p in peaks]
        ):
            return None
    pct = _gci(rows, values, report)
    return None if pct is None else _band(values[-1], pct)


def _threshold(target: dict, operators: tuple, units: tuple) -> float | None:
    value = target.get("threshold", target.get("value"))
    if not (_positive(value) and target.get("value", value) == value
            and target.get("unit") in units
            and all(target[k] in operators for k in ("operator", "comparator") if k in target)):
        return None
    return value


def _allowable(setup: dict, targets: list) -> float | None:
    materials = _doc(setup.get("materials"))
    name = setup.get("material_name")
    if "material_name" not in setup and len(materials) == 1:
        name = next(iter(materials))
    if not isinstance(name, str) or not name.strip():
        return None
    material = _doc(materials.get(name))
    strength = material.get("yield_strength_mpa", material.get("yield_strength"))
    allowable = material.get("allowable_stress_mpa")
    for key in ("yield_strength_mpa", "yield_strength", "allowable_stress_mpa"):
        if key in material and not _positive(material[key]):
            return None
    if material.get("yield_strength", strength) != strength:
        return None
    limits = [allowable] if allowable else []
    for target in targets:
        kind = target.get("target_type") or target.get("metric")
        if kind == "minimum_safety_factor":
            floor = _threshold(target, (">", ">="), (None, "", "1", "dimensionless"))
            if not floor or not strength:
                return None
            limits.append(strength / floor)
        elif kind in (_STRESS, "maximum_von_mises_stress"):
            maximum = _threshold(target, ("<", "<="), ("MPa",))
            if not maximum:
                return None
            limits.append(maximum)
    if not limits or not (strength or allowable):
        return None
    # An explicit allowable is already factored. Yield alone is not an allowable.
    limit = min(limits)
    return limit if _positive(limit) and (not strength or limit <= strength) else None


def _reduction_block(study: dict, rows: list[dict], targets: list, upper: float, limit: float) -> str:
    if upper >= limit:
        return "Global stress including GCI does not clear the allowable."
    if study.get("overall_verdict") != "converged":
        return "Overall study has not converged."
    displacement = _global_band(study, rows, _DISP)
    if not displacement:
        return "Displacement convergence is unverified."
    for target in targets:
        if (target.get("target_type") or target.get("metric")) in (_DISP, "maximum_displacement"):
            maximum = _threshold(target, ("<", "<="), ("mm",))
            if not maximum or displacement[1] >= maximum:
                return "Displacement limit is not demonstrably met."
    return ""


def assess_regions(study: dict, setup: dict, design_targets: dict, mapping: dict) -> dict:
    """Return feature actions, reasons and GCI stress bands (MPa) for the supplied study.

    The producer establishes ownership and interface overlap on each mesh. Consumers
    of persisted results must additionally verify the geometry revision and input digest.
    """
    study = _doc(study)
    solves = study.get("solves")
    rows = [_doc(s) for s in solves[-3:]] if isinstance(solves, list) else []
    samples = [_doc(row.get("region_peaks")) for row in rows]
    ids = sorted({fid for sample in samples for fid in sample if isinstance(fid, str) and fid.strip()})
    targets = _doc(design_targets).get("targets", [])
    reasons = []
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        targets = []
        reasons.append("Malformed design targets.")
    limit = _allowable(_doc(setup), targets)
    if not limit:
        reasons.append("Missing or invalid active material strength or design limit.")
    mappings = _doc(mapping).get("mappings")
    eligible = set()
    preserved = set()
    for row in mappings if isinstance(mappings, list) else []:
        ref = _doc(_doc(row).get("maps_to"))
        fid = ref.get("feature_id")
        if not isinstance(fid, str):
            continue
        if (ref.get("role") == "analysis_region" and not ref.get("interface_id")
                and row.get("mapping_status", "mapped") == "mapped"):
            eligible.add(fid)
        else:
            preserved.add(fid)
    for target in targets:
        features = target.get("protected_features", [])
        if not isinstance(features, list):
            reasons.append("Malformed feature protection.")
            continue
        for feature in features:
            fid = feature if isinstance(feature, str) else _doc(feature).get("feature_id")
            if isinstance(fid, str) and fid:
                preserved.add(fid)
            else:
                reasons.append("Unidentified protected feature.")
    global_band = _global_band(study, rows, _STRESS) if _matched_grids(rows) else None
    if any(row.get("assumed_properties") for row in rows):
        reasons.append("Confirm assumed material properties before changing geometry.")
    if not global_band:
        reasons.append("Need resolved global stress on three matching reliable converged grids.")
    if not ids:
        reasons.append("No regional peak observations.")
    block = "" if reasons else _reduction_block(study, rows, targets, global_band[1], limit)
    regions = {}
    for fid in ids:
        peaks = [_doc(sample.get(fid)) for sample in samples]
        protected = fid not in eligible or fid in preserved or any(p.get("protected") is not False for p in peaks)
        issues = reasons.copy()
        region = regions[fid] = dict(action="hold", reasons=issues, protected=protected,
                                     stress_mpa=None, lower_mpa=None, upper_mpa=None, gci_fine_percent=None)
        if protected:
            issues.append("Protected feature or missing interface clearance.")
        if issues:
            continue
        if not _stable(peaks, rows[-1]["size"]):
            issues.append("Regional peak missing, suspect, unexamined or moving.")
            continue
        values = [p["value_mpa"] for p in peaks]
        if any(value > row["metrics"][_STRESS] for value, row in zip(values, rows)):
            issues.append("Regional peak exceeds reported global maximum.")
            continue
        pct = _gci(rows, values, study["convergence"][_STRESS], regional=True)
        if not pct:
            issues.append("Regional stress lacks monotone asymptotic GCI convergence.")
            continue
        lower, upper = _band(values[-1], pct)
        region.update(stress_mpa=values[-1], lower_mpa=lower, upper_mpa=upper, gci_fine_percent=pct)
        if lower > limit:
            region["action"] = "reinforce"
            issues.append("Regional lower GCI bound exceeds the allowable.")
        elif block:
            issues.append(block)
        elif upper * 1.2 <= limit:
            region["action"] = "reduce_candidate"
            issues.append("Regional upper GCI bound clears the required 1.2x reduction margin.")
        else:
            issues.append("Regional GCI band overlaps the allowable or lacks reduction margin.")
    return dict(allowable_stress_mpa=limit, reasons=reasons, regions=regions)
