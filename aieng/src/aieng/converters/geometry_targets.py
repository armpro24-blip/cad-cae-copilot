"""Geometry target validator v0 (#291) + exact B-Rep checks (#296).

Deterministic, spec-driven checks of the exact geometric promises in a modeling
brief — so an agent can't ship a plausible-looking but mispositioned or
over-modeled model. Operates on ``topology_map`` + ``feature_graph`` dicts for
bbox/topology checks; exact B-Rep checks require an external ``brep_results``
dict produced by a CAD-kernel subprocess.

Honesty: ``unknown`` is used when the data needed to judge a target is absent
(never guessed). Bbox-based checks are axis-aligned bounding-box measurements,
not exact surface geometry — adequate for size/position/presence promises, not a
GD&T solver. ``no_deep_overlap`` is a bbox-overlap heuristic, opt-in per target.
"""
from __future__ import annotations

import math
from typing import Any

BREP_TARGET_KINDS = (
    "no_interference",
    "coaxial_within",
    "faces_flush_within",
    "clearance_within",
    "radial_fit_within",
    "through_bore",
    "pin_passage",
)

TARGET_KINDS = (
    "named_part_present",
    "feature_present",
    "part_count",
    "overall_size",
    "part_size",
    "part_center",
    "no_floating_parts",
    "no_deep_overlap",
) + BREP_TARGET_KINDS


def _solids(topology_map: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        e for e in (topology_map or {}).get("entities", [])
        if isinstance(e, dict) and e.get("type") == "solid"
        and isinstance(e.get("bounding_box"), list) and len(e["bounding_box"]) == 6
    ]


def _solid_key(e: dict[str, Any]) -> str:
    return str(e.get("name") or e.get("id") or "")


def _size(bb: list[float]) -> tuple[float, float, float]:
    return (bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])


def _center(bb: list[float]) -> tuple[float, float, float]:
    return ((bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2)


def _union(boxes: list[list[float]]) -> list[float] | None:
    if not boxes:
        return None
    return [min(b[i] for b in boxes) for i in range(3)] + [max(b[i + 3] for b in boxes) for i in range(3)]


def _overlap_volume(a: list[float], b: list[float]) -> float:
    dims = [max(0.0, min(a[i + 3], b[i + 3]) - max(a[i], b[i])) for i in range(3)]
    return dims[0] * dims[1] * dims[2]


def _bbox_volume(bb: list[float]) -> float:
    s = _size(bb)
    return max(0.0, s[0]) * max(0.0, s[1]) * max(0.0, s[2])


def _bbox_gap(a: list[float], b: list[float]) -> float:
    """Max axis separation between two AABBs (negative ⇒ overlap on that axis)."""
    return max(max(a[i] - b[i + 3], b[i] - a[i + 3]) for i in range(3))


def _tolerance(target: dict[str, Any]) -> float:
    value = target.get("tolerance_mm")
    return float(value) if isinstance(value, (int, float)) else 1.0


def _needs_step(target: dict[str, Any], bb: list[float] | None) -> bool:
    tol = _tolerance(target)
    if tol <= 1e-4:
        return True
    center = target["kind"] == "part_center"
    expected = target.get("center_mm" if center else "size_mm")
    if bb is None or not isinstance(expected, list) or len(expected) != 3:
        return False
    measured = _center(bb) if center else _size(bb)
    deviation = max(abs(x - float(y)) for x, y in zip(measured, expected))
    # Each legacy endpoint can move by half a grid step. Averaging keeps
    # that uncertainty; subtracting doubles it. Never widen the verdict.
    return abs(deviation - tol) <= (5e-5 if center else 1e-4)


def needs_step_bounds(topology_map: dict[str, Any], targets: list[dict[str, Any]]) -> bool:
    """Request one STEP load for tight or rounding-sensitive dimensions."""
    solids = _solids(topology_map)
    boxes = {_solid_key(e): e["bounding_box"] for e in solids}
    union = _union([e["bounding_box"] for e in solids])
    for t in targets:
        if not isinstance(t, dict):
            continue
        if t.get("kind") == "overall_size":
            bb = union
        elif t.get("kind") in ("part_size", "part_center"):
            bb = boxes.get(str(t.get("part") or ""))
        else:
            continue
        if _needs_step(t, bb):
            return True
    return False


def _result(target: dict[str, Any], idx: int, status: str, detail: str,
            measured: Any = None, expected: Any = None) -> dict[str, Any]:
    return {
        "id": target.get("id") or f"target_{idx:03d}",
        "kind": target.get("kind"),
        "status": status,            # pass | fail | unknown
        "measured": measured,
        "expected": expected,
        "tolerance_mm": target.get("tolerance_mm"),
        "detail": detail,
    }


def _target_id(t: dict[str, Any], idx: int) -> str:
    return str(t.get("id") or f"target_{idx:03d}")


def validate_geometry_targets(
    topology_map: dict[str, Any],
    feature_graph: dict[str, Any],
    targets: list[dict[str, Any]],
    *,
    brep_results: dict[str, Any] | None = None,
    step_bounds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a list of geometry targets against the model.

    Args:
        topology_map: model topology entities (solids/faces/edges).
        feature_graph: feature graph with named parts and recognized features.
        targets: list of target spec dicts.
        step_bounds: when provided, require STEP for tight or rounding-sensitive dimensions.
        brep_results: optional dict mapping target id -> result produced by an
            exact B-Rep kernel subprocess. Required for ``no_interference``,
            ``coaxial_within``, ``faces_flush_within``, ``clearance_within``,
            ``radial_fit_within``, ``through_bore`` and ``pin_passage``.
    """
    solids = _solids(topology_map)
    by_name = {_solid_key(e): e for e in solids}
    union = _union([e["bounding_box"] for e in solids])
    features = (feature_graph or {}).get("features", [])
    feature_types = {str(f.get("type")) for f in features}
    named_parts = {str(f.get("name")) for f in features
                   if f.get("type") in {"named_part", "standard_part"} and f.get("name")}
    named_parts |= {_solid_key(e) for e in solids if e.get("name")}

    if not isinstance(brep_results, dict):
        brep_results = {}
    results: list[dict[str, Any]] = []
    for idx, t in enumerate(targets if isinstance(targets, list) else []):
        if not isinstance(t, dict):
            results.append(_result({}, idx, "unknown", "target is not an object"))
            continue
        kind = str(t.get("kind") or "")
        if kind in BREP_TARGET_KINDS:
            results.append(_validate_brep_target(t, idx, brep_results, kind))
            continue

        tol = _tolerance(t)
        if kind == "named_part_present":
            part = str(t.get("part") or "")
            ok = part in named_parts
            results.append(_result(t, idx, "pass" if ok else "fail",
                                    f"part '{part}' {'present' if ok else 'NOT present'}",
                                    measured=sorted(named_parts) if not ok else part, expected=part))

        elif kind == "feature_present":
            ft = str(t.get("feature_type") or "")
            ok = ft in feature_types
            results.append(_result(t, idx, "pass" if ok else "fail",
                                    f"feature type '{ft}' {'present' if ok else 'NOT present'}",
                                    measured=sorted(feature_types) if not ok else ft, expected=ft))

        elif kind == "part_count":
            n = len(solids)
            lo = t.get("min"); hi = t.get("max"); exact = t.get("count")
            ok = True
            if isinstance(exact, int):
                ok = n == exact
            if isinstance(lo, int):
                ok = ok and n >= lo
            if isinstance(hi, int):
                ok = ok and n <= hi
            results.append(_result(t, idx, "pass" if ok else "fail",
                                    f"{n} solid part(s)", measured=n,
                                    expected={"count": exact, "min": lo, "max": hi}))

        elif kind in ("overall_size", "part_size", "part_center"):
            overall = kind == "overall_size"
            part = str(t.get("part") or "")
            if not overall and part not in by_name:
                results.append(_result(t, idx, "fail", f"part '{part}' not found", expected=part))
                continue
            key = "center_mm" if kind == "part_center" else "size_mm"
            exp = t.get(key)
            if not (isinstance(exp, list) and len(exp) == 3):
                results.append(_result(t, idx, "unknown", f"bad {key}", expected=exp))
                continue
            bb = union if overall else by_name[part]["bounding_box"]
            if step_bounds is not None and _needs_step(t, bb):
                # The STEP matcher only sees leaves; never resolve a group to a child.
                bb = (_union(step_bounds.get("solids", [])) if overall
                      else step_bounds.get("parts", {}).get(part))
                if bb is None or (not overall and by_name[part].get("assembly") is True):
                    results.append(_result(t, idx, "unknown", "no unique current STEP bounds", expected=exp))
                    continue
            if bb is None:
                results.append(_result(t, idx, "unknown", "no solids", expected=exp))
                continue
            measured = list(_center(bb) if kind == "part_center" else _size(bb))
            label = "overall size" if overall else f"{part} {kind}"
            dev = [abs(measured[i] - float(exp[i])) for i in range(3)]
            ok = all(d <= tol for d in dev)
            results.append(_result(t, idx, "pass" if ok else "fail",
                                    f"{label} {measured} vs {exp} (tol {tol}); max dev {max(dev)}mm",
                                    measured=measured, expected=exp))

        elif kind == "no_floating_parts":
            if len(solids) < 2:
                results.append(_result(t, idx, "pass", f"{len(solids)} part(s); nothing can float"))
                continue
            mean = sum(max(_size(e["bounding_box"])) for e in solids) / len(solids)
            thresh = max(mean, 50.0)
            floating = []
            for e in solids:
                gaps = [_bbox_gap(e["bounding_box"], o["bounding_box"]) for o in solids if o is not e]
                if gaps and min(gaps) > thresh:
                    floating.append(_solid_key(e))
            results.append(_result(t, idx, "pass" if not floating else "fail",
                                   "no floating parts" if not floating else f"floating: {floating}",
                                   measured=floating))

        elif kind == "no_deep_overlap":
            frac = float(t.get("max_overlap_fraction", 0.5))
            offenders = []
            for i in range(len(solids)):
                for j in range(i + 1, len(solids)):
                    a, b = solids[i]["bounding_box"], solids[j]["bounding_box"]
                    ov = _overlap_volume(a, b)
                    small = min(_bbox_volume(a), _bbox_volume(b)) or 1.0
                    if ov / small > frac:
                        offenders.append([_solid_key(solids[i]), _solid_key(solids[j]), round(ov / small, 3)])
            results.append(_result(t, idx, "pass" if not offenders else "fail",
                                   "no deep bbox overlaps" if not offenders
                                   else f"deep overlap (fraction>{frac}): {offenders}",
                                   measured=offenders))

        else:
            results.append(_result(t, idx, "unknown",
                                   f"unknown target kind '{kind}' (expected one of {list(TARGET_KINDS)})"))

    counts = {"pass": 0, "fail": 0, "unknown": 0}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    verdict = "fail" if counts["fail"] else ("unknown" if counts["unknown"] and not counts["pass"] else
                                             ("incomplete" if counts["unknown"] else "pass"))
    return {
        "format": "aieng.geometry_target_validation",
        "format_version": "0.2",
        "verdict": verdict,
        "summary": {"total": len(results), **counts},
        "targets": results,
        "honesty": (
            "Deterministic bbox/topology checks of declared targets — not a GD&T solver. "
            "'unknown' means the data to judge the target was absent (not guessed). "
            "no_deep_overlap is an opt-in AABB-overlap heuristic. "
            "Exact B-Rep checks (no_interference, coaxial_within, faces_flush_within, "
            "clearance_within, radial_fit_within, through_bore, pin_passage) require a CAD-kernel subprocess; without brep_results "
            "they report 'unknown'. radial_fit_within checks one local pin/bore pair, not whole-solid clearance."
        ),
    }


def _validate_brep_target(
    t: dict[str, Any],
    idx: int,
    brep_results: dict[str, Any],
    kind: str,
) -> dict[str, Any]:
    """Merge a pre-computed exact B-Rep result for a single target.

    The heavy OCC work is intentionally not done here; this function only
    normalizes the subprocess result into the same pass/fail/unknown schema.
    """
    tid = _target_id(t, idx)
    br = brep_results.get(tid)
    if not isinstance(br, dict):
        return _result(
            t, idx, "unknown",
            f"{kind} requires exact B-Rep geometry; no brep_results provided for this target",
            measured=None,
            expected=_expected_for_brep_kind(t, kind),
        )

    status = str(br.get("status", "unknown"))
    if status not in ("pass", "fail", "unknown"):
        status = "unknown"
    detail = str(br.get("detail") or "")
    measured = br.get("measured")
    expected = br.get("expected") if br.get("expected") is not None else _expected_for_brep_kind(t, kind)

    if kind in ("through_bore", "pin_passage"):
        expected = _expected_for_brep_kind(t, kind)
        evidence = br.get("expected")
        if "part" in t:
            scope_matches = (isinstance(t["part"], str) and t["part"].strip()
                             and isinstance(evidence, dict) and evidence.get("part") == t["part"])
        else:
            scope_matches = not isinstance(evidence, dict) or "part" not in evidence
        if not scope_matches or (status == "pass" and not _valid_bore_measurement(measured, t)):
            return _result(t, idx, "unknown", f"Invalid or mismatched {kind.replace('_', ' ')} evidence", expected=expected)

    if kind == "radial_fit_within" and status != "unknown" and not _valid_fit_measurement(measured, t):
        return _result(t, idx, "unknown", "Invalid or incomplete radial fit measurement", expected=expected)

    # Validate numeric bounds for clearance_within when a measurement is present.
    if kind == "clearance_within" and status == "unknown" and measured is not None:
        lo = t.get("min_clearance_mm")
        hi = t.get("max_clearance_mm")
        try:
            val = float(measured)
            lo_ok = lo is None or val >= float(lo) - 1e-9
            hi_ok = hi is None or val <= float(hi) + 1e-9
            status = "pass" if lo_ok and hi_ok else "fail"
            detail = (
                f"clearance {val:.4f}mm within [{lo}, {hi}]mm"
                if status == "pass"
                else f"clearance {val:.4f}mm outside [{lo}, {hi}]mm"
            )
        except (TypeError, ValueError):
            pass

    return _result(t, idx, status, detail, measured=measured, expected=expected)


def _valid_bore_measurement(measured: Any, target: dict[str, Any]) -> bool:
    if "id" in target and (not isinstance(target["id"], str) or not target["id"].strip()):
        return False
    if target.keys() - {"kind", "id", "part", "start_mm", "end_mm", "diameter_mm"} or not isinstance(measured, dict):
        return False
    try:
        if target["kind"] == "pin_passage":
            bore = measured.get("bore_diameter_mm")
            pin = measured.get("pin_diameter_mm")
            overlap = measured.get("overlap_mm3")
            if not (type(bore) in (int, float) and math.isfinite(bore)
                    and type(pin) in (int, float) and pin == target.get("diameter_mm")
                    and bore > 0 and pin - bore <= min(64 * math.ulp(bore), 1e-10)
                    and type(overlap) in (int, float) and overlap == 0):
                return False
            measured = dict(measured, diameter_mm=pin)
        for spec in (target, measured):
            a, b, d = spec.get("start_mm"), spec.get("end_mm"), spec.get("diameter_mm")
            if not all(isinstance(p, list) and len(p) == 3 for p in (a, b)) or a == b:
                return False
            if not all(type(v) in (int, float) and math.isfinite(v) for v in (*a, *b, d)) or d <= 0:
                return False
        return abs(d - target["diameter_mm"]) <= 1e-6 and any(
            math.dist(x, target["start_mm"]) <= 1e-6 and math.dist(y, target["end_mm"]) <= 1e-6
            for x, y in ((a, b), (b, a))
        )
    except OverflowError:
        return False


def _valid_fit_measurement(measured: Any, target: dict[str, Any]) -> bool:
    if not isinstance(measured, dict) or measured.get("bore_part") not in ("part_a", "part_b"):
        return False
    frame = target.get("fit_point_frame", "world")
    if frame != "world":
        point = measured.get("resolved_fit_point_mm")
        if frame not in ("part_a_center", "part_b_center") or not isinstance(point, list) or len(point) != 3:
            return False
    else:
        point = []
    bore = measured.get("bore_radius_mm")
    pin = measured.get("pin_radius_mm")
    offset = measured.get("axis_distance_mm")
    overlap = measured.get("overlap_length_mm")
    gap = measured.get("min_radial_clearance_mm")
    try:
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (bore, pin, offset, overlap, gap, *point)):
            return False
    except OverflowError:
        return False
    if bore <= 0 or pin <= 0 or offset < 0 or overlap <= 0:
        return False
    return abs(gap - (bore - pin - offset)) <= 3 * math.ulp(max(bore, pin, offset))


def _expected_for_brep_kind(t: dict[str, Any], kind: str) -> Any:
    if kind in ("through_bore", "pin_passage"):
        expected = {key: t.get(key) for key in ("start_mm", "end_mm", "diameter_mm")}
        if "part" in t:
            expected["part"] = t["part"]
        return expected
    if kind == "radial_fit_within":
        return {
            "part_a": t.get("part_a"),
            "part_b": t.get("part_b"),
            "fit_point_mm": t.get("fit_point_mm"),
            **{key: t[key] for key in ("fit_point_frame", "max_clearance_mm") if key in t},
            "min_clearance_mm": t.get("min_clearance_mm"),
            "max_axis_distance_mm": t.get("tolerance_mm"),
        }
    if kind == "no_interference":
        return {"part_a": t.get("part_a"), "part_b": t.get("part_b"), "intersection_volume_mm3": 0}
    if kind == "coaxial_within":
        return {
            "part_a": t.get("part_a"),
            "part_b": t.get("part_b"),
            "max_axis_distance_mm": t.get("tolerance_mm", 1.0),
            "max_axis_angle_deg": t.get("angle_tolerance_deg", 1.0),
        }
    if kind == "faces_flush_within":
        return {
            "part_a": t.get("part_a"),
            "part_b": t.get("part_b"),
            "max_plane_distance_mm": t.get("tolerance_mm", 1.0),
        }
    if kind == "clearance_within":
        return {
            "part_a": t.get("part_a"),
            "part_b": t.get("part_b"),
            "min_clearance_mm": t.get("min_clearance_mm"),
            "max_clearance_mm": t.get("max_clearance_mm"),
        }
    return None
