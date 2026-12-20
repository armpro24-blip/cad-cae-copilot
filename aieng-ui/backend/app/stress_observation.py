"""Best-effort peak evidence for one freshly solved static deck."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any


def _peak(frd: Path, value: float | None, deck: str) -> tuple[int, bool]:
    from aieng.simulation.field_derivation import stress_tensor_from_frd, von_mises
    from aieng.simulation.field_region_extractor import _deck_matches_frd_mesh, _extract_node_coords_from_frd
    from aieng.simulation.frd_result_extractor import parse_frd_steps

    fields = parse_frd_steps(frd)
    stresses = fields.get("STRESS", []) + fields.get("S", [])
    if len(stresses) != 1 or any(
        len(blocks) != 1 or not (header := blocks[0]["step"])
        or (header["analysis_code"], header["step_number"], header["value"]) != (0, 1, 1.0)
        for blocks in fields.values()
    ):
        raise ValueError("Expected one static FRD step")
    stress = stresses[0]
    coords = _extract_node_coords_from_frd(frd)
    if not coords or coords.keys() != stress["node_data"].keys():
        raise ValueError("Incomplete nodal stress or coordinates")
    if not all(math.isfinite(v) for p in coords.values() for v in p) or not _deck_matches_frd_mesh(
        deck, set(coords), coords
    ):
        raise ValueError("Unverified FRD/deck mesh")
    highest = -1.0
    tied = False
    for node, row in stress["node_data"].items():
        tensor = stress_tensor_from_frd(stress["components"], row)
        if not tensor or None in tensor or not math.isfinite(vm := von_mises(tensor)):
            raise ValueError("Incomplete stress tensor")
        if vm > highest:
            highest, peak_node, tied = vm, node, False
        elif vm == highest:
            tied = True
    # Match the metrics extractor's precision, not a second approximate maximum.
    if round(highest, 4) != value:
        raise ValueError("FRD peak disagrees with global metric")
    return peak_node, tied


def _fixed_nodes(model: list[str], surfaces: Any) -> set[int]:
    constrained: dict[int, set[int]] = {}
    card = ""
    for line in model:
        if line.startswith("*"):
            card = line.split(",")[0].upper()
            if card not in {"*HEADING", "*NODE", "*ELEMENT", "*SOLID SECTION", "*NSET",
                            "*MATERIAL", "*DENSITY", "*ELASTIC", "*CONDUCTIVITY",
                            "*EXPANSION", "*BOUNDARY"}:
                raise ValueError("Unsupported model card")
            if card == "*BOUNDARY" and line != card:
                raise ValueError("Unsupported boundary options")
        elif card == "*BOUNDARY":
            target, start, end, displacement = (s.strip() for s in line.split(","))
            if not 1 <= int(start) <= int(end) <= 6 or float(displacement):
                raise ValueError("Unsupported restraint")
            ids = [int(target)] if target.isdecimal() else surfaces.nsets.get(target)
            if not ids or not surfaces.nodes.keys() >= set(ids):
                raise ValueError("Unknown restraint nodes")
            for node in ids:
                constrained.setdefault(node, set()).update(range(int(start), int(end) + 1))
    if not constrained:
        raise ValueError("Missing restraints")
    return {node for node, axes in constrained.items() if {1, 2, 3} <= axes}


def _point_loads(step: list[str], surfaces: Any, setup: dict, mapping: dict,
                 parsed: bytes | None) -> set[int]:
    from aieng.simulation.deck_generator import _resolve_loads, _step_block

    # A face traction is also emitted as numeric CLOAD rows (even omitting
    # quadratic corners). Require the entire emitted step to match the split.
    source = json.loads(parsed) if parsed else {}
    # The emitter otherwise interprets unknown load types as forces.
    for load in (setup.get("loads") or []) + (source.get("loads") or []):
        if str(load.get("type", "force")).strip().lower() not in {"force", "pressure"}:
            raise ValueError("Unsupported load type")
    loads = _resolve_loads(setup, source, mapping, [])
    if not loads or step != _step_block("static", None, loads, [], surfaces):
        raise ValueError("Unsupported step or load mismatch")
    points = set()
    for load in loads:
        target = str(load["target"])
        if "pressure" in load:
            continue  # generator requires covered facets for DLOAD pressures
        if int(load["dof"]) not in (1, 2, 3) or not math.isfinite(float(load["value"])):
            raise ValueError("Unsupported force")
        if not float(load["value"]) or surfaces.nodal_shares(target):
            continue
        ids = [int(target)] if target.isdecimal() else surfaces.nsets.get(target)
        if not ids or len(ids) != 1 or ids[0] not in surfaces.nodes:
            raise ValueError("Ambiguous point or line load")
        points.add(ids[0])
    return points


def observe_stress_peak(value_mpa: float | None, frd: Path, step: Path, deck: str,
                        size_mm: float, setup: dict, mapping: dict,
                        parsed_loads: bytes | None) -> dict[str, Any]:
    """Screen the unique maximum; never turn missing auxiliary evidence into a failed solve."""
    result: dict[str, Any] = {"value_mpa": value_mpa, "location_mm": None, "causes": [], "examined": False}
    try:
        from aieng.simulation.deck_generator import _LoadSurfaces
        from .stress_peak_check import concave_edge_evidence, judge_stress_peak

        node, tied = _peak(frd, value_mpa, deck)
        surfaces = _LoadSurfaces(deck)
        # Use the matched deck node to avoid FRD coordinate rounding at large offsets.
        location = list(surfaces.nodes[node])
        result["location_mm"] = location
        if tied:
            raise ValueError("Tied stress peaks")
        if not math.isfinite(size_mm) or size_mm <= 0:
            raise ValueError("Invalid element size")
        lines = [s for raw in deck.splitlines() if (s := raw.strip()) and not s.startswith("**")]
        start = next(i for i, line in enumerate(lines) if line.startswith("*STEP"))
        if not surfaces.free:
            raise ValueError("Unverified deck surfaces")
        fixed = _fixed_nodes(lines[:start], surfaces)
        points = _point_loads(lines[start:], surfaces, setup, mapping, parsed_loads)

        def nearby(nodes: set[int]) -> bool:
            return any(math.dist(location, surfaces.nodes[n]) <= size_mm for n in nodes)

        try:
            samples, evidence = concave_edge_evidence(step, size_mm / 4, location, size_mm)
        except Exception:  # noqa: BLE001 - retain fixed and loaded node evidence
            samples = None
        verdict = judge_stress_peak(
            dict(zip("xyz", location)), concave_samples=samples, element_size_mm=size_mm,
            restraint_id="fixed nodes" if nearby(fixed) else None,
        )
        result["causes"] = verdict["causes"]
        if "concave_edge" in result["causes"]:
            result.update(evidence)
        if nearby(points):
            result["causes"].append("concentrated_load")
        result["examined"] = samples is not None
        if samples is None:
            result["reason"] = "Could not examine STEP edges"
    except Exception as exc:  # noqa: BLE001 - optional inspection only
        result["reason"] = f"{type(exc).__name__}: {exc}"
    return result
