"""Read-only, bounded min-mass edit review; the same gates drive live and replay runs."""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml

from aieng.converters.mesh_convergence import analyze_mesh_convergence
from aieng.simulation.cae_mapping_writer import mapping_target_id

from .adaptive_convergence import assess, refinement_skip
from .sizing_sweep_runner import make_default_evaluate_value, mass_metrics, screen_variant
from .stress_trend import STRESS, diagnose_stress

DISP = "max_displacement"
MAX_SOLVES = 12
MAX_ELEMENTS = 90_000


def _number(x: Any) -> bool:
    return type(x) in (float, int) and math.isfinite(x)


def _positive(x: Any) -> bool:
    return _number(x) and x > 0


def _vector(v: Any, length: int = 3) -> bool:
    return isinstance(v, list) and len(v) == length and all(map(_number, v)) and any(v)


def _interfaces(raw: dict, density: float) -> dict:
    setup = raw["setup"]
    name, = setup["materials"]
    mat = setup["materials"][name]
    if (not name or setup.get("material_name", name) != name or setup.get("assumed_properties")
            or setup.get("unresolved_targets") or not _positive(mat["youngs_modulus_mpa"])
            or not _number(mat["poisson_ratio"]) or not -1 < mat["poisson_ratio"] < 0.5
            or not _positive(mat["density_kg_m3"])
            or not math.isclose(mat["density_kg_m3"], density, rel_tol=1e-12)):
        raise ValueError("material or density mismatch")
    if not setup["loads"] or not setup["boundary_conditions"]:
        raise ValueError("missing loads or restraints")
    for bc in setup["boundary_conditions"]:
        if (bc.get("type") not in {"fixed", "clamp", "encastre", "pinned", "hinge", "rollers"}
                or bc.get("value", 0) != 0):
            raise ValueError("unsupported restraint")
    for load in setup["loads"]:
        if load.get("type", "force") == "force":
            if (not _number(load["value_n"]) or not load["value_n"]
                    or not _vector(load["direction"]) or "pressure_mpa" in load):
                raise ValueError("invalid force")
        elif (load["type"] != "pressure" or not _number(load["pressure_mpa"])
              or not load["pressure_mpa"] or load.get("value_n")):
            raise ValueError("invalid pressure or unsupported load")
    faces = {f["id"]: f for f in raw["topology"]["entities"] if f["type"] == "face"}
    mappings = raw["mapping"]["mappings"]
    if len({r["cae_entity"].replace(" ", "").upper() for r in mappings}) != len(mappings):
        raise ValueError("ambiguous CAE binding")
    targets = {}
    for item in setup["boundary_conditions"] + setup["loads"]:
        key = item["target_feature"]
        row, = [r for r in mappings if mapping_target_id(r) == key]
        ids = row["face_ids"]
        if (not key or not row["cae_entity"] or row.get("mapping_status", "mapped") != "mapped"
                or not isinstance(ids, list) or not ids or len(ids) != len(set(ids))):
            raise ValueError("unbound interface")
        targets[key] = (row["cae_entity"], ids)
    protected = set(raw.get("protected_face_ids", []))
    for _, ids in targets.values():
        protected.update(ids)
    signatures = {}
    for fid in sorted(protected):
        f = faces[fid]
        if (not _positive(f["area"]) or not _vector(f["bounding_box"], 6)
                or not (f["surface_type"] == "plane" and _vector(f["normal"])
                        or f["surface_type"] == "cylinder" and _vector(f["axis"])
                        and _positive(f["radius"]))):
            raise ValueError("incomplete protected face geometry")
        signatures[fid] = {k: f[k] for k in (
            "surface_type", "area", "bounding_box", "normal", "axis", "axis_point",
            "radius", "center", "sweep_radians", "body_id",
        ) if k in f}
    return {"targets": targets, "faces": signatures}


def _screen(raw: dict, before: dict | None, row: dict, density: float) -> None:
    if raw.get("error"):
        raise ValueError(raw["error"])
    if before is not None and not before["verified"]:
        raise ValueError("baseline not verified")
    if raw.get("protected") or raw.get("stale") or raw["mapping"].get("stale") or raw["setup"].get("stale"):
        raise ValueError("protected feature or stale evidence")
    if not _number(raw["value"]):
        raise ValueError("missing parameter value")
    topology = raw["topology"]
    for doc in (raw["mapping"], raw["setup"]):
        if doc.get("topology_hash"):
            from .project_io import compute_topology_hash

            if doc["topology_hash"] != compute_topology_hash(topology):
                raise ValueError("stale topology hash")
    entities = topology["entities"]
    solids = [e for e in entities if e["type"] == "solid"]
    if (not solids or any(not _positive(e["volume"]) for e in solids)
            or len({e["id"] for e in entities}) != len(entities)):
        raise ValueError("invalid solid volume or ambiguous topology")
    row["metrics"] = mass_metrics(topology, density)
    mass = row["mass_kg"] = row["metrics"]["mass"]
    if not _positive(mass):
        raise ValueError("invalid mass")
    if raw["cnc_access"]["status"] != "clear":
        raise ValueError("CNC access not clear")
    row["setup"] = {k: v for k, v in raw["setup"].items() if k != "topology_hash"}
    row["interfaces"] = _interfaces(raw, density)
    if before is not None:
        if raw["value"] == before["value"] or mass >= before["mass_kg"]:
            raise ValueError("no lighter edit")
        if row["setup"] != before["setup"]:
            raise ValueError("material, loading or restraint changed")
        if row["interfaces"] != before["interfaces"]:
            raise ValueError("protected face geometry or binding changed")


def _judge(raw: dict, before: dict | None, density: float, limits: dict, budget: int) -> dict:
    """An incomplete prefix requests another grid only if every prior gate passed."""
    solves = raw.get("solves")
    if not isinstance(solves, list):
        solves = []
    row = {"value": raw.get("value"), "verified": False, "solve_count": len(solves),
           "cnc_access": raw.get("cnc_access"), "levels": [], "solver_executed": False}
    try:
        _screen(raw, before, row, density)
        if len(solves) > min(3, budget):
            raise ValueError("solve budget exceeded")
        previous = None
        for result in solves:
            if (result.get("solver_executed") is not True or result.get("status") != "success"
                    or result.get("solver_retry") or result.get("assumed_properties")
                    or result.get("error") or result.get("stale")):
                raise ValueError(result.get("error") or f"invalid solve: {result.get('status')}")
            row["solver_executed"] = True
            size, count = result["mesh_size_mm"], result["element_count"]
            if (not _positive(size) or type(count) is not int or count < 1
                    or refinement_skip(count, previous, MAX_ELEMENTS)
                    or previous and size >= row["levels"][-1]["size"]
                    or result["mesh_accuracy"]["band"] != "reliable"
                    or result["element_order"] not in (1, 2)):
                raise ValueError("unreliable or insufficiently refined grid")
            previous = count
            metrics = {k: result["metrics"][k] for k in limits}
            if not all(map(_positive, metrics.values())):
                raise ValueError("invalid metrics")
            row["metrics"].update(metrics)
            row["margins"] = {k: limits[k] - metrics[k] for k in limits}
            level = {k: result.get(k) for k in ("element_count", "element_order", "mesh_accuracy",
                                               "stress_peak", "solver_executed")}
            row["levels"].append(dict(level, size=size, solve_status="success", metrics=metrics))
            if min(row["margins"].values()) < 0:
                raise ValueError("limit exceeded")
            if "max_von_mises_stress" in limits and (
                    result["mesh_accuracy"].get("jacobian") or {}).get("peak_beside_fold"):
                raise ValueError("stress peak beside a folded element")
            peak = result["stress_peak"]
            if (peak["examined"] is not True or peak["causes"] != []
                    or peak["value_mpa"] != metrics[STRESS] or peak.get("reason")
                    or len(peak["location_mm"]) != 3 or not all(map(_number, peak["location_mm"]))):
                raise ValueError("suspect or unexamined stress peak")
        if len(solves) < 3:
            row["needs_grid"] = budget >= 3
            row["reason"] = "solve budget exhausted" if budget < 3 else "incomplete grids"
            return row
        finer = iter(solves[1:])
        convergence = row["convergence"] = assess(
            solves[0], lambda _: next(finer), limits=limits, max_extra_solves=2,
        )
        stress = analyze_mesh_convergence(
            [dict(level, value=level["metrics"][STRESS]) for level in row["levels"]], metric_name=STRESS,
        )
        diagnosis = row["stress_diagnosis"] = diagnose_stress(row["levels"], stress)
        if diagnosis["classification"] != "resolved_hotspot":
            raise ValueError(diagnosis["reason"])
        if not convergence["verified"]:
            raise ValueError("stress or displacement GCI not verified within limits")
        row["bounded_margins"] = {
            k: limit - convergence["metrics"][k]["upper_bound"] for k, limit in limits.items()
        }
        row.update(verified=True, reason="verified")
        if before is not None:
            saved = before["mass_kg"] - row["mass_kg"]
            row.update(saved_kg=saved, saved_percent=100 * (saved / before["mass_kg"]))
    except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        row["reason"] = str(exc) if isinstance(exc, ValueError) else f"missing or invalid evidence: {exc}"
    return row


def review_edits(baseline: dict, proposals: list[dict], *, density: float, stress_limit: float,
                 displacement_limit: float, safety_factor: float = 1.0) -> dict:
    """Replay trusted raw observations, not stored decisions or computed savings.

    Each record carries value, topology, setup (setup.yaml shape), mapping
    (cae_mapping.json), cnc_access screen and solves (three coarse-to-fine
    solve_package_static results with inspected peaks). Optional protected,
    stale or error vetoes a record. Stress in MPa, displacement in mm, density
    in kg/m³. The producer owns provenance and correspondence to each part.
    """
    if not all(map(_positive, (density, stress_limit, displacement_limit, safety_factor))) or not _positive(
        stress_limit / safety_factor
    ):
        raise ValueError("positive finite density, limits and safety factor required")
    limits = {STRESS: stress_limit / safety_factor, DISP: displacement_limit}
    before = _judge(baseline, None, density, limits, MAX_SOLVES)
    used = before["solve_count"]
    rows = []
    for raw in proposals:
        row = _judge(raw, before, density, limits, MAX_SOLVES - used)
        used += row["solve_count"]
        rows.append(row)
    winners = [row for row in rows if row["verified"]]
    return {"baseline": before, "proposals": rows, "verified": bool(winners),
            "recommended": min(winners, key=lambda row: row["mass_kg"], default=None),
            "solve_count": used, "solve_budget": MAX_SOLVES, "limits": limits,
            "density_kg_m3": density, "verified_count": len(winners), "rejected_count": len(rows) - len(winners)}


def _package_record(pkg: Path, value: float, access: dict, protected_faces: list,
                    before: dict | None) -> dict:
    from aieng.cae_setup_view import synthesize_setup_from_parsed
    from aieng.simulation.deck_generator import _resolve_boundary_conditions, _resolve_loads
    from . import simulation_runner as sr

    if sr.normalize_cae_bindings(pkg)["rebound_from_selector"]:
        raise ValueError("stale face selector")
    if not sr.validate_cae_topology_references(pkg)["valid"]:
        raise ValueError("stale face references")
    with zipfile.ZipFile(pkg) as z:
        def document(path: str) -> dict:
            return json.loads(z.read(path)) if path in z.namelist() else {}

        topology = document(sr._TOPOLOGY_PATH)
        mapping = document(sr._CAE_MAPPING_PATH)
        # CAD writes mark every copy stale. Require binding revalidation above
        # and a full comparison of protected face signatures in _interfaces.
        setup = (yaml.safe_load(z.read("simulation/setup.yaml")) if "simulation/setup.yaml" in z.namelist()
                 else synthesize_setup_from_parsed(z))
        if not setup:
            raise ValueError("missing setup")
        if before is not None:
            mapping.pop("stale", None)
            mapping.pop("topology_hash", None)
            setup.pop("topology_hash", None)
        # A modern mapping can make the deck fall back to parsed loads. Compare
        # actual deck inputs against the same setup resolved by its target IDs.
        expected = {"mappings": [
            dict(m, maps_to={"feature_id": mapping_target_id(m)}) for m in mapping["mappings"]
        ]}
        for resolve, path in ((_resolve_loads, sr._PARSED_LOADS_PATH),
                              (_resolve_boundary_conditions, sr._PARSED_BCS_PATH)):
            actual = resolve(setup, document(path), mapping, [])
            intended = resolve(setup, {}, expected, [])
            fields = ("target", "dof", "value", "pressure") if resolve is _resolve_loads else (
                "target", "dof_start", "dof_end", "value",
            )
            if not intended or [[r.get(k) for k in fields] for r in intended] != [
                [r.get(k) for k in fields] for r in actual
            ]:
                raise ValueError("deck loading or restraint differs from setup")
    return dict(value=value, topology=topology, setup=setup, mapping=mapping, cnc_access=access,
                protected_face_ids=protected_faces, solves=[])


def _protection(pkg: Path, contract: dict, evidence: dict) -> list:
    from aieng.cae_recommendation import generate_cad_modification_recommendations
    from aieng.validate import _protected_feature_ids_from_resources

    suggestions = generate_cad_modification_recommendations(pkg)
    summary = suggestions["evidence"]
    feature = contract["feature"]
    fid = feature["id"]
    with zipfile.ZipFile(pkg) as z:
        def optional(path: str) -> dict:
            return json.loads(z.read(path)) if path in z.namelist() else {}

        protected = _protected_feature_ids_from_resources(
            optional("graph/constraints.json"), optional("ai/protected_regions.json")
        )
        protected.update(summary["preserved_feature_ids"])
        graph = optional("graph/feature_graph.json")
        for f in graph["features"]:
            if f.get("protected") or f.get("type") in (
                "mounting_hole_pattern", "mounting_hole", "interface_face", "load_interface",
            ):
                protected.add(f["id"])
        if fid in protected or contract["parameter"].get("protected"):
            raise ValueError("protected feature")
        region = summary.get("region_strength")
        if region is not None:
            decision = region["regions"].get(fid)
            evidence.update(region=decision, reasons=region["reasons"], suggestions=[
                p for p in suggestions["proposals"] if p["feature_ref"] == fid
            ])
            if not decision or decision["protected"] or decision["action"] != "reduce_candidate":
                raise ValueError("regional reduction withheld or stale")
        faces = []
        for key in sorted(protected):
            owner, = [f for f in graph["features"] if f["id"] == key]
            refs = owner.get("geometry_refs")
            ids = refs.get("faces") if isinstance(refs, dict) else refs
            if not ids or not isinstance(ids, list):
                raise ValueError("unresolved protected feature")
            faces.extend(ids)
    return faces


def package_sha256(path: Path) -> str:
    """Fingerprint the exact package bytes, before any normalization or solve."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _label(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _case_name(setup: dict) -> str | None:
    for key in ("case_name", "load_case_name", "load_case_id"):
        if name := _label(setup.get(key)):
            return name
    loads = setup.get("loads")
    if isinstance(loads, list) and len(loads) == 1 and isinstance(loads[0], dict):
        return _label(loads[0].get("name")) or _label(loads[0].get("id"))
    return None


def save_review(directory: Path, report: dict) -> None:
    """Save an independent audit record next to the project, leaving its package intact."""
    from uuid import uuid4

    path = directory / f"edit_review_{uuid4().hex}.json"
    try:
        payload = json.dumps(report, allow_nan=False, indent=2)
        with path.open("x", encoding="utf-8") as out:
            out.write(payload)
        report["review_file"] = path.name
    except (OSError, ValueError, TypeError) as exc:
        report["artifact_write_error"] = str(exc)
        report["recommended"] = None
        report["recommendation_reason"] = "Review could not be saved. No recommendation issued."


def run_edit_review(settings: Any, source: Path, project_id: str, feature_id: str, parameter: str,
                    values: list, interval: dict | None, density: float, constraint: dict,
                    cnc_access: dict, mesh_size_mm: float, timeout: int) -> dict:
    """Screen and solve one immutable snapshot and its throwaway variants."""
    from .project_io import _validate_cad_parameter_edit_contract
    from .simulation_runner import solve_package_static

    limits = {STRESS: constraint["allowable_stress"], DISP: constraint["displacement_limit"]}
    regional = {}
    remaining = MAX_SOLVES
    before = None

    def observe(pkg: Path, value: float, access: dict) -> dict:
        nonlocal remaining
        raw = _package_record(pkg, value, access, protected_faces, before)
        grids = raw["solves"]
        budget = remaining
        while _judge(raw, before, density, limits, budget).get("needs_grid"):
            size = mesh_size_mm / 2 ** len(grids)
            previous = grids[-1]["element_count"] if grids else None
            remaining -= 1
            try:
                result = solve_package_static(
                    pkg, mesh_size_mm=size, timeout=timeout, allow_crash_retry=False,
                    inspect_stress_peak=True, refinement_counts=(previous, MAX_ELEMENTS),
                    repair_marginal_tets=True, elements_per_circle=12 * 2 ** len(grids),
                )
                if result.get("mesh_size_mm", size) != size:
                    result = {"error": "returned grid differs from requested grid"}
            except Exception as exc:
                result = {"error": str(exc)}
            grids.append(result)
        return raw

    with TemporaryDirectory(prefix="aieng_edit_review_") as folder:
        pkg = Path(folder) / "baseline.aieng"
        shutil.copyfile(source, pkg)
        snapshot = package_sha256(pkg)
        unit = None
        baseline = {}
        try:
            contract = _validate_cad_parameter_edit_contract(pkg, feature_id, parameter, None)
            unit = _label(contract["parameter"].get("unit"))
            baseline["value"] = contract["parameter"]["current_value"]
            protected_faces = _protection(pkg, contract, regional)
            with zipfile.ZipFile(pkg) as z:
                # replace_constants edits a numeric prefix. Never label an
                # expression such as T = 4 * SCALE as a literal T = 4 edit.
                name = re.escape(contract["cad_parameter_name"])
                literal, = re.findall(
                    rf"^[ \t]*{name}[ \t]*=[ \t]*([0-9]+\.?[0-9]*)[ \t]*(?:#.*)?\r?$",
                    z.read("geometry/source.py").decode(), re.MULTILINE,
                )
                if float(literal) != baseline["value"]:
                    raise ValueError("stale baseline parameter")
                access = screen_variant(z.read("geometry/preview.stl"), cnc_access)["cnc_access"]
            baseline = observe(pkg, baseline["value"], access)
        except Exception as exc:
            baseline.update(error=f"{type(exc).__name__}: {exc}")
        before = _judge(baseline, None, density, limits, MAX_SOLVES)
        evaluate = make_default_evaluate_value(
            settings, pkg, feature_id=feature_id, parameter_name=parameter, density=density,
            mesh_size_mm=mesh_size_mm, timeout=timeout, cnc_access=cnc_access, review_variant=observe,
        )
        proposals = []
        for value in values:
            try:
                if not before["verified"]:
                    raise ValueError("baseline: " + before["reason"])
                if remaining < 3:
                    raise ValueError("solve budget exhausted")
                proposals.append(evaluate(value))
            except Exception as exc:
                proposals.append({"value": value, "error": str(exc)})
    review = review_edits(
        baseline, proposals, density=density, stress_limit=constraint["stress_limit"],
        displacement_limit=constraint["displacement_limit"], safety_factor=constraint["safety_factor"],
    )
    review.update(baseline_sha256=snapshot, unit=unit,
                  case_name=_case_name(review["baseline"].get("setup", {})),
                  regional=regional, cnc_config=cnc_access, mesh_size_mm=mesh_size_mm)
    reason = "Verified mass reduction; manual review required" if review["verified"] else "No verified mass reduction"
    return dict(status="ok", tool="opt.sizing_sweep", project_id=project_id, feature_id=feature_id,
                parameter_name=parameter, objective="min_mass", constraint=constraint, swept_values=values,
                range=interval, baseline_modified=False, safe_to_apply=False, recommended=review["recommended"],
                recommendation_reason=reason, variants=review["proposals"], variant_count=len(values),
                feasible_count=review["verified_count"], edit_review=review)
