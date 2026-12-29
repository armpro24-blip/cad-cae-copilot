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
        written = receipt.get("artifacts_written")
        if written and [a.get("path") for a in written] == reply.get("written_artifacts"):
            del out["receipt"]["artifacts_written"]
        if isinstance(receipt.get("next_actions"), list):
            out["receipt"]["next_actions"] = _other_actions(
                receipt["next_actions"], [*(reply.get("next_actions") or []), *(recommended or [])])
    _state_topology_change_once(out)
    _shorten_study(out)
    return out


def _shorten_study(out: dict[str, Any]) -> None:
    """Keep what tells the solves of a sizing or convergence study apart.

    Three solves came with 12,000 characters, mostly the same mesh, balance and
    credibility records. A failed balance and an inverted mesh stay whole.
    """
    if out.get("tool") in ("opt.sizing_sweep", "opt.doe_sizing_study") and isinstance(out.get("variants"), list):
        overall = _claim(out.get("credibility"))
        out["variants"] = [_short_solve(row, overall) for row in out["variants"]]
        winner = out.get("recommended")
        if isinstance(winner, dict) and any(row.get("value") == winner.get("value") for row in out["variants"]):
            out["recommended"] = {k: winner[k] for k in ("value", "rank", "metrics") if k in winner}
    elif out.get("tool") == "cae.mesh_convergence" and isinstance(out.get("solves"), list):
        rows = [_short_solve(row, None) for row in out["solves"]]
        for row in rows:  # each size was meshed for its own solve, so its age is no question
            row["warnings"] = [w for w in row.get("warnings") or []
                               if not w.startswith("The mesh records no geometry revision")]
        shared = [w for w in rows[0]["warnings"] if all(w in row["warnings"] for row in rows)] if rows[1:] else []
        if shared:
            out["warnings_of_every_solve"] = shared
            for row in rows:
                row["warnings"] = [w for w in row["warnings"] if w not in shared]
        out["solves"] = rows
        if isinstance(out.get("convergence"), dict):
            out["convergence"] = {
                name: {**{k: v for k, v in metric.items() if k not in ("metric", "honesty")},
                       "levels": [{k: v for k, v in level.items() if k != "node_count"}
                                  for level in metric.get("levels") or []]}
                for name, metric in out["convergence"].items()}


def _claim(credibility: Any) -> dict[str, Any]:
    return {k: v for k, v in (credibility or {}).items() if k in ("tier", "downgrade_reason", "qualifications") and v}


def _short_solve(row: dict[str, Any], overall: dict[str, Any] | None) -> dict[str, Any]:
    row = {k: v for k, v in row.items() if v is not None}
    if overall is not None and "credibility" in row:
        row["credibility"] = _claim(row["credibility"])
        if row["credibility"] == overall:
            del row["credibility"]
    if (row.get("force_balance") or {}).get("status") == "balanced":
        row["force_balance"] = {"status": "balanced"}
    peak = row.get("stress_peak")
    if isinstance(peak, dict) and peak.get("examined"):
        row["stress_peak"] = {k: peak[k] for k in ("location_mm", "causes") if k in peak}
    mesh = row.get("mesh_accuracy")
    if isinstance(mesh, dict) and not (mesh.get("jacobian") or {}).get("inverted_element_count"):
        row["mesh_accuracy"] = {k: mesh[k] for k in ("band", "reason", "recommended_action") if k in mesh}
    return row


def _state_topology_change_once(out: dict[str, Any]) -> None:
    """Keep the entity kinds whose ids changed, and the risk an edit states twice."""
    change = out.get("topology_change")
    if not isinstance(change, dict):
        return
    kinds = change.get("entity_id_changes")
    out["topology_change"] = {k: v for k, v in change.items() if k not in out or v != out[k]}
    if isinstance(kinds, dict):
        out["topology_change"]["entity_id_changes"] = {
            kind: ids for kind, ids in kinds.items() if ids.get("added_count") or ids.get("removed_count")}
    verification = out.get("geometry_verification")
    if isinstance(verification, dict):
        risk = {"stale_reference_risk": change.get("stale_reference_risk"),
                "topology_preserved": change.get("topology_changed") is False}
        out["geometry_verification"] = {
            k: v for k, v in verification.items() if k not in risk or v is not risk[k]}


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
