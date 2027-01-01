"""The parts of a model as rows: one per different body, with its size and volume."""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .bar_cuts import bar_cuts


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-4 * max(abs(a), abs(b))


def _round(box: list[float], faces: list[dict[str, Any]]) -> list[float] | None:
    """Diameter and length of a turned part along an axis of the model: one cylinder fills its box, and no flat side does."""
    for face in faces:
        axis, radius = face.get("axis"), face.get("radius")
        if face.get("surface_type") != "cylinder" or not axis or not radius:
            continue
        along = max(range(3), key=lambda i: abs(axis[i]))
        across = [i for i in range(3) if i != along]
        if abs(axis[along]) < 0.9999 or any(abs(box[i + 3] - box[i] - 2 * radius) > 0.02 for i in across):
            continue
        sides = [f["bounding_box"] for f in faces if f.get("surface_type") == "plane" and f.get("bounding_box")]
        if not any(abs(side[i + 3] - side[i]) < 0.01 and min(abs(side[i] - box[i]), abs(side[i] - box[i + 3])) < 0.01
                   for side in sides for i in across):
            return [round(2 * radius, 2), round(box[along + 3] - box[along], 2)]
    return None


def size_text(row: dict[str, Any]) -> str:
    """``40 x 20 x 10``, or ``Ø18 x 50`` of a turned part."""
    return "Ø" + " x ".join(f"{v:g}" for v in row["round_mm"]) if row.get("round_mm") else " x ".join(
        f"{v:g}" for v in row.get("size_mm") or [])


def part_rows(topology: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Group bodies that share name, volume and area. A mirrored part has both in common too."""
    rows: list[dict[str, Any]] = []
    cuts = bar_cuts(topology)
    faces: dict[str, list[dict[str, Any]]] = {}
    for item in (topology or {}).get("entities") or []:
        if isinstance(item, dict) and item.get("type") == "face" and item.get("body_id"):
            faces.setdefault(item["body_id"], []).append(item)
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
            if turned := _round(box, faces.get(body["id"], [])):
                row["round_mm"] = turned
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
