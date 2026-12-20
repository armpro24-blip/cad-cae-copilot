"""Read the latest #614 sidecar without executing a study or changing the package."""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from .edit_review import DISP, MAX_SOLVES, STRESS, _number, _positive, package_sha256
from .project_io import get_project, project_dir, resolve_project_path
from .sizing_sweep_runner import MAX_SWEEP_VALUES

_MAX_BYTES = 4 * 1024 * 1024


def _require(condition: object) -> None:
    if not condition:
        raise ValueError("Invalid review evidence")


def _unique_object(pairs: list) -> dict:
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _read(path: Path) -> dict:
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= _MAX_BYTES)
    with path.open("rb") as stream:
        _require(os.path.samestat(info, os.fstat(stream.fileno())))
        data = stream.read(_MAX_BYTES + 1)
    _require(len(data) == info.st_size)
    report = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    # Reject non-finite numbers and lone surrogates even in nested solver evidence.
    json.dumps(report, allow_nan=False, ensure_ascii=False).encode()
    return report


def _check_verified(row: dict, limits: dict, baseline: dict | None) -> None:
    _require(row["reason"] == "verified" and row["solver_executed"] is True
             and row["cnc_access"]["status"] == "clear" and len(row["levels"]) == 3
             and row["stress_diagnosis"]["classification"] == "resolved_hotspot"
             and row["convergence"]["verified"] is True
             and _positive(row["mass_kg"]) and row["metrics"]["mass"] == row["mass_kg"]
             and _number(row["value"]) and row["setup"]["loads"] and row["interfaces"])
    for level in row["levels"]:
        _require(level["stress_peak"]["examined"] is True and level["stress_peak"]["causes"] == []
                 and level["stress_peak"]["value_mpa"] == level["metrics"][STRESS])
        for key, limit in limits.items():
            value = level["metrics"][key]
            _require(_positive(value) and value <= limit)
    for key, limit in limits.items():
        metric = row["convergence"]["metrics"][key]
        value = row["levels"][-1]["metrics"][key]
        _require(metric["verified"] is True and metric["limit"] == limit
                 and value == row["metrics"][key] == metric["finest"]
                 and value <= metric["upper_bound"] <= limit
                 and row["bounded_margins"][key] == limit - metric["upper_bound"])
    if baseline is not None:
        saved = baseline["mass_kg"] - row["mass_kg"]
        _require(baseline["verified"] and baseline["setup"] == row["setup"]
                 and baseline["interfaces"] == row["interfaces"] and baseline["value"] != row["value"]
                 and saved > 0 and row["saved_kg"] == saved
                 and row["saved_percent"] == 100 * (saved / baseline["mass_kg"]))


def _validate(report: dict, review: dict) -> None:
    baseline, rows, limits = review["baseline"], review["proposals"], review["limits"]
    _require(isinstance(rows, list) and 0 < len(rows) <= MAX_SWEEP_VALUES
             and set(limits) == {STRESS, DISP} and all(map(_positive, limits.values())))
    for key in ("feature_id", "parameter_name"):
        _require(isinstance(report[key], str) and report[key].strip())
    for key in ("unit", "case_name"):
        _require(review.get(key) is None or isinstance(review[key], str))
    if "constraint" in report:
        constraint = report["constraint"]
        _require(constraint["allowable_stress"] == limits[STRESS]
                 and constraint["displacement_limit"] == limits[DISP])
    used = 0
    for row in [baseline, *rows]:
        count, levels = row["solve_count"], row["levels"]
        _require(type(count) is int and isinstance(levels, list) and len(levels) <= count <= 3
                 and type(row["verified"]) is bool and type(row["solver_executed"]) is bool
                 and isinstance(row["reason"], str) and row["reason"].strip()
                 and (row is baseline and row["value"] is None or _number(row["value"])))
        _require(row.get("cnc_access") is None or isinstance(row["cnc_access"], dict))
        for level in levels:
            _require(level["solver_executed"] is True and level["solve_status"] == "success"
                     and level["mesh_accuracy"]["band"] == "reliable"
                     and _positive(level["size"]) and _positive(level["element_count"])
                     and all(_positive(level["metrics"][key]) for key in limits))
        if levels:
            for key, limit in limits.items():
                value = levels[-1]["metrics"][key]
                _require(row["metrics"][key] == value and row["margins"][key] == limit - value)
        used += count
        if row["verified"]:
            _check_verified(row, limits, None if row is baseline else baseline)
        else:
            _require(row["reason"] != "verified" and "saved_percent" not in row
                     and "saved_kg" not in row and "bounded_margins" not in row)
    winners = [row for row in rows if row["verified"]]
    values = [r["value"] for r in rows]
    _require(len(values) == len(set(values)) and type(review["solve_count"]) is int
             and used == review["solve_count"] <= review["solve_budget"] == MAX_SOLVES
             and review["verified"] is bool(winners) and review["verified_count"] == len(winners)
             and review["rejected_count"] == len(rows) - len(winners)
             and review["recommended"] == min(winners, key=lambda r: r["mass_kg"], default=None)
             and report.get("recommended") == review["recommended"]
             and report.get("variants", rows) == rows
             and report.get("swept_values", values) == values
             and report.get("variant_count", len(rows)) == len(rows)
             and report.get("feasible_count", len(winners)) == len(winners)
             and report.get("status", "ok") == "ok" and report.get("objective", "min_mass") == "min_mass"
             and report.get("safe_to_apply", False) is False
             and report.get("baseline_modified", False) is False and not report.get("artifact_write_error"))


def _outcome(row: dict, review: dict, current: bool) -> str:
    if not review["baseline"]["verified"]:
        return "inconclusive"
    if row["verified"]:
        if row == review["recommended"]:
            return "retained" if current else "previously_retained"
        return "alternative"
    # Unknown access, missing solves, skipped grids and failed convergence are not proof of failure.
    if (row.get("cnc_access") or {}).get("status") == "blocked":
        return "rejected"
    if row["reason"] == "limit exceeded" and row["levels"]:
        if any(row["levels"][-1]["metrics"][key] > limit for key, limit in review["limits"].items()):
            return "rejected"
    if row["reason"] in {"no lighter edit", "material, loading or restraint changed",
                         "protected face geometry or binding changed"}:
        return "rejected"
    return "inconclusive"


def latest_edit_comparison(settings: Any, project_id: str) -> dict | None:
    """Expose one audit in original proposal order; never substitute an older successful run."""
    incomplete = {"status": "incomplete", "reason": "Latest edit review is unreadable or inconsistent."}
    try:
        directory = project_dir(settings, project_id)
        if not directory.exists():
            return None
        _require(directory.resolve().parent == settings.projects_root.resolve() and not directory.is_symlink())
        latest = None
        tied = False
        for path in directory.glob("edit_review_*.json"):
            timestamp = path.lstat().st_mtime_ns
            if latest is None or timestamp > latest[0]:
                latest = timestamp, path
                tied = False
            elif timestamp == latest[0]:
                tied = True
        if latest is None:
            return None
        _, path = latest
        _require(not tied and re.fullmatch(r"edit_review_[0-9a-f]{32}\.json", path.name))
        incomplete["review_file"] = path.name
        report = _read(path)
        project = get_project(settings, project_id)
        _require(report["project_id"] == project_id == project["id"])
        review = report["edit_review"]
        _validate(report, review)
        current = False
        reason = "Legacy review without a package fingerprint; not a current recommendation."
        if "baseline_sha256" in review:
            digest = review["baseline_sha256"]
            _require(re.fullmatch("[0-9a-f]{64}", digest))
            pkg = resolve_project_path(settings, project_id, project.get("aieng_file"))
            current = bool(pkg and pkg.is_file() and package_sha256(pkg) == digest)
            reason = "Baseline package changed or missing; not a current recommendation."
        baseline = review["baseline"]
        if current:
            if not baseline["verified"]:
                reason = "Baseline not verified: " + baseline["reason"]
            elif review["verified"]:
                reason = "Verified mass reduction on this snapshot; manual review required."
            else:
                reason = "No verified mass reduction on this snapshot."
        return dict(status="current" if current else "historical", reason=reason, review_file=path.name,
                    feature_id=report["feature_id"], parameter_name=report["parameter_name"],
                    unit=review.get("unit"), case_name=review.get("case_name"), limits=review["limits"],
                    solve_count=review["solve_count"], solve_budget=review["solve_budget"],
                    baseline=dict(baseline, outcome="baseline"),
                    proposals=[dict(row, outcome=_outcome(row, review, current)) for row in review["proposals"]])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, HTTPException):
        return incomplete
