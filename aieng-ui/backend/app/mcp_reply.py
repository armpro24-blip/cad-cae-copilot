"""Shorten tool replies for MCP agents by stating each fact once.

The runtime stores the complete reply for the workbench. An agent pays for every
character it reads, and a readiness check stated each next step three times.
"""
from __future__ import annotations

from typing import Any

# What an agent needs to make the call. The rest is for the workbench's buttons.
_ACTION_KEYS = ("tool", "input", "reason", "blocked_reason", "blocked_reason_codes",
                "resolves_blocked_reason_codes")


def without_repeats(reply: dict[str, Any]) -> dict[str, Any]:
    """Return ``reply`` without repeated values; ``response_detail: "full"`` keeps all."""
    if reply.get("response_detail") == "full":
        return reply
    out = dict(reply)
    if out.get("geometry_report") == out.get("geometry_report_summary"):
        out.pop("geometry_report", None)
    if isinstance(out.get("mesh_meta"), dict):  # triangle counts of the preview, per part
        out["mesh_meta"] = {k: v for k, v in out["mesh_meta"].items() if k != "bodies"}
        if not out["mesh_meta"]:
            del out["mesh_meta"]

    recommended = out.get("recommended_next_calls")
    if recommended and isinstance(out.get("next_actions"), list):
        out["next_actions"] = _other_actions(out["next_actions"], recommended)
        if not out["next_actions"]:
            del out["next_actions"]
    preflight = out.get("preflight")
    if isinstance(preflight, dict):
        out["preflight"] = {
            k: v for k, v in preflight.items()
            if not (k.startswith("blocked_reason_code") and v == reply.get(k))
        }
    receipt = out.get("receipt")
    if isinstance(receipt, dict):
        stated = [v for k, v in reply.items() if k != "receipt" and v]
        out["receipt"] = {k: v for k, v in receipt.items() if v not in stated or isinstance(v, (bool, str))}
        if isinstance(receipt.get("next_actions"), list):
            out["receipt"]["next_actions"] = _other_actions(
                receipt["next_actions"], [*(reply.get("next_actions") or []), *(recommended or [])])
    return out


def without_empty(value: Any) -> Any:
    """Drop keys holding an empty list or object. ``null`` stays: it means "not recorded"."""
    if isinstance(value, dict):
        kept = {key: without_empty(item) for key, item in value.items()}
        return {key: item for key, item in kept.items() if item != [] and item != {}}
    return [without_empty(item) for item in value] if isinstance(value, list) else value


def _other_actions(actions: list[Any], shown: list[Any]) -> list[Any]:
    """The actions no entry of ``shown`` already names, as calls."""
    named = [(a.get("tool"), a.get("input")) for a in shown if isinstance(a, dict)]
    return [
        {k: a[k] for k in _ACTION_KEYS if a.get(k)}
        for a in actions
        if isinstance(a, dict) and (a.get("tool"), a.get("input")) not in named
    ]
