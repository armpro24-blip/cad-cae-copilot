"""How the user makes the part, and what an edit changed for that process.

The record lives beside the .aieng package, like the CAD brief: it is a fact
about the user's shop, so undo and rebuilds do not touch it.
"""
from __future__ import annotations

import json
import zipfile
import math
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

PROCESSES = ("cnc", "sheet_metal", "casting", "fdm", "sla", "metal_print")
_FILE = "made_by.json"
_ACCESS_RULE = "cutter_access"


def recall(folder: Path) -> dict[str, Any] | None:
    """The recorded process, or None when the user has not said."""
    try:
        record = json.loads((folder / _FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("process") in PROCESSES else None


def remember(settings: Any, inp: dict[str, Any]) -> dict[str, Any] | None:
    """Store ``made_by`` from a tool call. Returns a refusal, or None."""
    from .cnc_access import validate_cnc_access
    from .config import write_json
    from .main import project_dir

    value = inp.get("made_by")
    if value is None:
        return None
    cutter = {k: v for k, v in value.items() if k != "process"} if isinstance(value, dict) else {}
    try:
        if not isinstance(value, dict) or value.get("process") not in PROCESSES:
            raise ValueError(f"made_by.process must be one of {', '.join(PROCESSES)}")
        if cutter:
            if value["process"] != "cnc":
                raise ValueError("a cutter applies to process cnc only")
            validate_cnc_access(cutter)
    except ValueError as exc:
        return {"status": "error", "code": "invalid_made_by", "message": f"{exc}. Nothing was changed."}
    folder = project_dir(settings, str(inp.get("project_id") or ""))
    if folder.is_dir():
        write_json(folder / _FILE, value)
    return None


def judge_edit(package: Path, before_topo: dict[str, Any], before_fg: dict[str, Any],
               topo: dict[str, Any], feature_graph: dict[str, Any], stl: bytes | None) -> dict[str, Any]:
    """The critique diff for the recorded process; CNC is assumed, and said so, without one.

    ``package`` still holds the model from before the edit.
    """
    from .cad_generation import _diff_critique

    sides = (before_topo, before_fg, topo, feature_graph)
    record = recall(package.parent)
    if record is None:
        diff = _diff_critique(*sides)
        serious = _serious(diff)
        if serious and serious != _serious(_diff_critique(*sides, process="fdm")):
            diff["ask_how_made"] = ("Judged as CNC milling, which is an assumption. 3D printing would be judged "
                                    "differently. Ask the user how the part is made, then pass made_by.")
        return diff
    diff = _diff_critique(*sides, process=record["process"], mode="engineering")
    diff["process"] = record["process"]
    if record["process"] == "cnc":
        _add_cutter_access(diff, package, before_topo, topo, stl, {k: v for k, v in record.items() if k != "process"})
    return diff


def _serious(diff: dict[str, Any]) -> set[tuple[Any, Any]]:
    return {(f["rule"], f["feature"]) for f in diff["introduced"] if f["severity"] in ("high", "medium")}


def _drilled(topo: dict[str, Any], cutter: dict[str, Any]) -> Callable[[np.ndarray], np.ndarray]:
    """Mark points in round holes no wider than the cutter that run along a cutter direction.

    A drill makes those. A hole along no direction stays in the cutter check.
    """
    turns: dict[tuple, float] = defaultdict(float)
    for face in topo.get("entities", []):
        axis, point, radius, box = (face.get(k) for k in ("axis", "axis_point", "radius", "bounding_box"))
        if (face.get("cylinder_facing") != "inward" or not (axis and point and radius and box)
                or 2 * radius > cutter["tool_diameter_mm"] * 1.001):
            continue
        for direction in cutter["directions"]:
            along = np.array(direction, dtype=float)
            along /= np.linalg.norm(along)
            if abs(along @ axis) < 1 - 1e-6:
                continue
            foot = np.array(point) - (along @ point) * along
            corners = np.array(np.meshgrid(*zip(box[:3], box[3:]))).reshape(3, -1).T @ along
            # The two halves of a split wall share this key; the corners of a pocket do not.
            key = (tuple(along), tuple(foot.round(3) + 0.0), radius, *(np.round((corners.min(), corners.max()), 3)))
            turns[key] += face.get("sweep_radians") or 0
            break
    holes = [key for key, turn in turns.items() if turn > 0.99 * math.tau]

    def inside(points: np.ndarray) -> np.ndarray:
        found = np.zeros(len(points), bool)
        for along, foot, radius, low, high in holes:
            height = points @ along
            away = np.linalg.norm(points - np.outer(height, along) - foot, axis=1)
            # A drill leaves a cone up to about 0.6 radii past the wall.
            found |= (away < radius * 1.01) & (height > low - radius) & (height < high + radius)
        return found

    return inside


def _add_cutter_access(diff: dict[str, Any], package: Path, before_topo: dict[str, Any], topo: dict[str, Any],
                       stl: bytes | None, cutter: dict[str, Any]) -> None:
    from .cnc_access import screen_cnc_access

    if not cutter:
        diff["cutter_access"] = {"status": "not_checked",
                                 "reason": "Give made_by a tool_diameter_mm and directions to check cutter reach."}
        return
    after = screen_cnc_access(stl or b"", cutter, _drilled(topo, cutter))
    access = {"status": after["status"], "reason": after["reason"]}
    diff["cutter_access"] = access
    if after["status"] != "blocked":
        return
    point = [round(x, 2) for x in after["evidence"]["witness"]["point_mm"]]
    access["point_mm"] = point
    try:
        with zipfile.ZipFile(package) as archive:
            before = screen_cnc_access(
                archive.read("geometry/preview.stl"), cutter, _drilled(before_topo, cutter))["status"]
    except (OSError, KeyError, zipfile.BadZipFile):
        before = "unknown"
    access["before_edit"] = before
    if before != "clear":
        return  # Not shown to be this edit's doing.
    diff["introduced"].insert(0, {
        "rule": _ACCESS_RULE, "severity": "high", "category": "manufacturability", "feature": None, "feature_id": None,
        "observation": f"A {cutter['tool_diameter_mm']:g} mm cutter reached every sampled point before this edit. "
                       f"It cannot reach {point} mm from the given directions now.",
        "suggested_fix": "Open the feature toward a cutter direction, or widen it and its inner corners for this cutter.",
    })
    diff["introduced_count"] += 1
    for counts in (diff["after_counts"], diff["delta"]):
        counts["high"] = counts.get("high", 0) + 1
    diff["verdict"] = "fail"
    diff["headline"] = "WARNING: this edit made a surface that the user's cutter cannot reach."
