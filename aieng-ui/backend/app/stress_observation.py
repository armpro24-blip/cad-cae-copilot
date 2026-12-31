"""Best-effort peak evidence for one freshly solved static deck."""
from __future__ import annotations

import json
import math
from collections.abc import Collection
from pathlib import Path
from typing import Any


def verified_static_fields(frd: Path, value: float | None, deck: str) -> tuple[dict[int, float], dict]:
    """Return nodal von Mises and the matching static FRD fields, checked against deck and peak."""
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
    values = {}
    for node, row in stress["node_data"].items():
        tensor = stress_tensor_from_frd(stress["components"], row)
        if not tensor or None in tensor or not math.isfinite(vm := von_mises(tensor)):
            raise ValueError("Incomplete stress tensor")
        values[node] = vm
    # Match the metrics extractor's precision, not a second approximate maximum.
    if round(max(values.values()), 4) != value:
        raise ValueError("FRD peak disagrees with global metric")
    return values, fields


def _restraints(model: list[str], surfaces: Any) -> tuple[set[int], set[int]]:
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
    return {node for node, axes in constrained.items() if {1, 2, 3} <= axes}, set(constrained)


def _load_nodes(step: list[str], surfaces: Any, setup: dict, mapping: dict,
                parsed: bytes | None) -> tuple[set[int], set[int]]:
    from aieng.simulation.deck_generator import BODY_AND_RESULTANT_LOADS, _resolve_loads, _step_block

    # A face traction is also emitted as numeric CLOAD rows (even omitting
    # quadratic corners). Require the entire emitted step to match the split.
    source = json.loads(parsed) if parsed else {}
    # The emitter otherwise interprets unknown load types as forces.
    for load in (setup.get("loads") or []) + (source.get("loads") or []):
        if str(load.get("type", "force")).strip().lower() not in {"force", "pressure", *BODY_AND_RESULTANT_LOADS}:
            raise ValueError("Unsupported load type")
    loads = _resolve_loads(setup, source, mapping, [])
    if not loads or step != _step_block("static", None, loads, [], surfaces):
        raise ValueError("Unsupported step or load mismatch")
    points, loaded = set(), set()
    for load in loads:
        target = str(load["target"])
        ids = [int(target)] if target.isdecimal() else surfaces.nsets.get(target)
        loaded.update(ids or [])
        if load.get("kind") == "point_force":
            from aieng.simulation.surface_loads import point_forces

            points.update(point_forces(surfaces.facets(target), surfaces.nodes, load["vector"], load["point"]))
        if "pressure" in load or "kind" in load:
            continue  # spread over covered facets, or over the whole part for gravity
        if int(load["dof"]) not in (1, 2, 3) or not math.isfinite(float(load["value"])):
            raise ValueError("Unsupported force")
        if not float(load["value"]) or surfaces.nodal_shares(target):
            continue
        if not ids or len(ids) != 1 or ids[0] not in surfaces.nodes:
            raise ValueError("Ambiguous point or line load")
        points.add(ids[0])
    return points, loaded


def _regions(graph: bytes, mapping: dict, methods: dict, surfaces: Any,
             values: dict[int, float], interfaces: set[int]) -> dict[str, tuple[set[int], bool]]:
    """Union exact NSETs by unique CAD face owner, not the legacy CAE target id."""
    owners: dict[str, set[str]] = {}
    seen = set()
    for feature in json.loads(graph)["features"]:
        key = feature["id"]
        if not isinstance(key, str) or not key.strip() or key in seen:
            return {}
        seen.add(key)
        refs = feature.get("geometry_refs")
        faces = refs.get("faces") if isinstance(refs, dict) else refs
        if isinstance(faces, list):
            for face in faces:
                owners.setdefault(face, set()).add(key)

    nodes: dict[str, set[int]] = {}
    invalid = set()
    names = set()
    for row in mapping["mappings"]:
        name = row["cae_entity"]
        canonical = name.replace(" ", "").upper()
        if canonical in names or canonical == "NALL":
            return {}
        names.add(canonical)
        members = set(surfaces.nsets.get(name, []))
        target = row.get("maps_to") or {}
        analysis = target.get("role") == "analysis_region"
        if not analysis or target.get("interface_id") or row.get("cae_type") in (
            "boundary_condition_target", "load_target"
        ):
            interfaces.update(members)
        faces = row.get("face_ids")
        if not isinstance(faces, list) or not faces:
            continue
        candidates = set().union(*(owners.get(face, set()) for face in faces))
        if (len(candidates) != 1 or not all(face in owners for face in faces)
                or row.get("mapping_status", "mapped") != "mapped"
                or methods.get(name) != "mesh_surface" or not members or not members <= values.keys()):
            invalid.update(candidates)
            continue
        key, = candidates
        if analysis and target.get("feature_id") != key:
            invalid.update((key, target.get("feature_id")))
            continue
        nodes.setdefault(key, set()).update(members)
    return {key: (ids, not ids.isdisjoint(interfaces))
            for key, ids in nodes.items() if key not in invalid}


def _screen(result: dict, ids: Collection[int], values: dict[int, float], surfaces: Any,
            step: Path, size_mm: float, fixed: set[int], points: set[int], error: str | None) -> None:
    try:
        from .stress_peak_check import concave_edge_evidence, judge_stress_peak

        node = max(ids, key=values.__getitem__)
        # Use the matched deck node to avoid FRD coordinate rounding at large offsets.
        location = list(surfaces.nodes[node])
        result.update(value_mpa=round(values[node], 4), location_mm=location, causes=[], examined=False)
        if any(other != node and values[other] == values[node] for other in ids):
            raise ValueError("Tied stress peaks")
        if error:
            result["reason"] = error
            return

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


def observe_stress_peak(value_mpa: float | None, frd: Path, step: Path, deck: str,
                        size_mm: float, setup: dict, mapping: dict,
                        parsed_loads: bytes | None, *, region_peaks: dict | None = None,
                        methods: dict | None = None, graph: bytes | None = None) -> dict[str, Any]:
    """Screen the global peak and optionally populate regional evidence from the same verified field."""
    result: dict[str, Any] = {"value_mpa": value_mpa, "location_mm": None, "causes": [], "examined": False}
    try:
        from aieng.simulation.deck_generator import _LoadSurfaces

        values, _ = verified_static_fields(frd, value_mpa, deck)
        surfaces = _LoadSurfaces(deck)
    except Exception as exc:
        result["reason"] = f"{type(exc).__name__}: {exc}"
        return result

    error = None
    try:
        if not math.isfinite(size_mm) or size_mm <= 0:
            raise ValueError("Invalid element size")
        lines = [s for raw in deck.splitlines() if (s := raw.strip()) and not s.startswith("**")]
        start = next(i for i, line in enumerate(lines) if line.startswith("*STEP"))
        if not surfaces.free:
            raise ValueError("Unverified deck surfaces")
        fixed, constrained = _restraints(lines[:start], surfaces)
        points, loaded = _load_nodes(lines[start:], surfaces, setup, mapping, parsed_loads)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        fixed, points = set(), set()
        constrained, loaded = set(values), set()  # unknown interfaces: protect every region

    _screen(result, values.keys(), values, surfaces, step, size_mm, fixed, points, error)
    if region_peaks is not None and graph and methods:
        try:
            regions = _regions(graph, mapping, methods, surfaces, values, constrained | loaded)
            for key, (ids, protected) in regions.items():
                peak = {"protected": protected}
                _screen(peak, ids, values, surfaces, step, size_mm, fixed, points, error)
                region_peaks[key] = peak
        except Exception:  # malformed optional CAD evidence must not invalidate the global observation
            region_peaks.clear()
    return result
