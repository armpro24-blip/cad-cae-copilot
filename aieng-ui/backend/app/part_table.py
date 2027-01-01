"""The parts of a model as rows: one per different body, with its size and volume."""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .bar_cuts import bar_cuts


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-4 * max(abs(a), abs(b))


def part_rows(topology: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Group bodies that share name, volume and area. A mirrored part has both in common too."""
    rows: list[dict[str, Any]] = []
    cuts = bar_cuts(topology)
    for body in (topology or {}).get("entities") or []:
        if not isinstance(body, dict) or body.get("type") != "solid" or body.get("assembly") or not body.get("id"):
            continue
        name, volume, area, box = (body.get(key) for key in ("name", "volume", "area", "bounding_box"))
        sized = all(isinstance(value, (int, float)) for value in (volume, area))
        twin = next((row for row in rows if sized and row["_key"] and row["_key"][0] == name
                     and _same(row["_key"][1], volume) and _same(row["_key"][2], area)), None)
        if twin:
            twin["bodies"].append(body["id"])
            twin["quantity"] += 1
            continue
        row = {"name": name or body["id"], "quantity": 1, "bodies": [body["id"]],
               "_key": (name, volume, area) if sized else None}
        if isinstance(box, list) and len(box) == 6:
            row["size_mm"] = [round(box[i + 3] - box[i], 2) for i in range(3)]
        if sized:
            row["volume_mm3"] = round(volume, 1)
        if body["id"] in cuts:
            row["saw"] = cuts[body["id"]]
        rows.append(row)
    return [{key: value for key, value in row.items() if key != "_key"} for row in rows]


MAX_GEOMETRY_CHARACTERS = 40_000
MAX_LISTED = 100


def readable_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Keep the package summary readable: a bought gear motor listed 4,000 faces in 2.3 million characters."""
    topology, graph = summary.get("topology"), summary.get("feature_graph")
    if len(json.dumps([topology, graph], default=str)) <= MAX_GEOMETRY_CHARACTERS:
        return summary
    summary = dict(summary)
    if isinstance(topology, dict):
        entities = [e for e in topology.get("entities") or [] if isinstance(e, dict)]
        solids = [e for e in entities if e.get("type") == "solid"]
        summary["topology"] = {
            **topology, "entities": solids[:MAX_LISTED], "entity_counts": Counter(e.get("type") for e in entities),
            "parts": part_rows(topology)[:MAX_LISTED],
            "note": f"Too large to list. At most {MAX_LISTED} solids are shown; use face_query for the faces.",
        }
    if isinstance(graph, dict):
        features = [f for f in graph.get("features") or [] if isinstance(f, dict)]
        named = [f for f in features if f.get("type") in ("named_part", "standard_part")]
        summary["feature_graph"] = {**graph, "features": [
            {key: f[key] for key in ("id", "type", "name", "parameters") if key in f} for f in named[:MAX_LISTED]
        ], "feature_counts": Counter(f.get("type") for f in features)}
    if isinstance(summary.get("ai_summary"), str):
        summary["ai_summary"] = summary["ai_summary"][:2000]
    return summary
