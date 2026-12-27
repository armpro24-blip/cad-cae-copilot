"""Attribute authored scalar targets only to a matching archived static run."""

import json
import math
import re
import tempfile
import zipfile
from pathlib import Path

from .cae_artifact_detector import audit_only_paths, solver_run_completed

_LIMITS = {
    "max_displacement": ("max_displacement_mm", "mm"),
    "max_von_mises_stress": ("max_stress_mpa", "MPa"),
    "minimum_safety_factor": ("min_safety_factor", None),
}
_AXES = {sign + axis: [value if a == axis else 0 for a in "XYZ"]
         for axis in "XYZ" for sign, value in (("+", 1), ("-", -1))}


def mark_unverified_targets(zf: zipfile.ZipFile, targets: list, metrics: dict | None) -> None:
    """Mark the in-memory targets shared by legacy and structured comparisons."""
    authored = []
    for t in targets:
        if not isinstance(t, dict):
            continue
        metric = t.get("target_type") or t.get("metric")
        t["_unverified_case"] = None
        if (str(t.get("source")).endswith("(cae.author_load_case)")
                and str(metric).replace("maximum_", "max_") in _LIMITS):
            t["_unverified_case"] = "No verified result for this authored load case."
            authored.append(t)
    if not authored or not metrics:
        return
    try:
        case, verified, link_issue = _verified_case(zf, metrics)
        name = case["name"]
        for t in authored:
            metric = t.get("target_type") or t.get("metric")
            if metric not in _LIMITS:
                continue
            limit, unit = _LIMITS[metric]
            key = f"{name}__{metric}"
            if (t["source"] != f"load case {name!r} (cae.author_load_case)"
                    or t.get("load_case_id", name) != name or not t.get("target_id", key) == t.get("id") == key):
                continue
            if link_issue:
                t["_unverified_case"] = link_issue
                continue
            operator = ">=" if metric == "minimum_safety_factor" else "<="
            if (t.get("operator") == t.get("comparator", operator) == operator
                    and t.get("unit") == unit and t.get("value") == case["acceptance"].get(limit)
                    and t.get("threshold", t.get("value")) == t.get("value")
                    and metric in verified and verified[metric] == metrics["load_cases"][0]["metrics"].get(metric)):
                t["_unverified_case"] = None
    except Exception:
        # Malformed evidence or unavailable optional FRD reader: no attribution.
        return


def _verified_case(zf: zipfile.ZipFile, metrics: dict) -> tuple[dict, dict, str | None]:
    from . import cae_run_comparison as runs

    source = metrics["metrics_source"]
    run = source["run_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", run):
        raise ValueError("Invalid run ID")
    prefix = f"simulation/runs/{run}/"
    frd = prefix + "outputs/result.frd"
    inp = prefix + "solver_input.inp"
    names = zf.namelist()
    audit = audit_only_paths(zf)

    def unique(path):
        if names.count(path) != 1 or path in audit:
            raise ValueError(f"Missing or ambiguous evidence: {path}")
        return path

    def record(path):
        return json.loads(zf.read(unique(path)))

    unique("results/computed_metrics.json")
    unique(inp)
    if zf.getinfo(unique(frd)).file_size > 64 * 1024**2:
        raise ValueError("Unsupported run")
    stored, = metrics["load_cases"]
    name = stored["id"]
    doc = record("task/cae_load_cases.json")
    case, = [c for c in doc["load_cases"] if c["name"] == name]
    solver = record(prefix + "solver_run.json")
    deck = record(prefix + "deck_provenance.json")
    state = record("state/revalidation_status.json")
    if not (doc["format_version"] == "0.1" and name and stored.get("load_case_id", name) == name
            and solver_run_completed(solver) and solver["analysis_type"] == case["analysis_type"] == "static"
            and solver["run_id"] == deck["run_id"] == state["validated_by_run_id"] == run
            and solver["input_files"] == [inp] and deck["solver_input"] == inp and frd in solver["output_files"]
            and state["requires_revalidation"] is False and state["geometry_modified"] is False
            and state["current_geometry_revision"] == state["last_validated_geometry_revision"] == deck["geometry_revision"]
            and case.get("mesh_size_mm", deck["element_size_mm"]) == deck["element_size_mm"]):
        raise ValueError("Unlinked run")
    selected = dict(run_id=run, frd_member=frd, geometry_relation="current", **runs._solver_status(solver))
    link = selected["geometry_link"] = runs._geometry_link(zf, selected)
    if link["status"] != "matched" or link["matches_current_step"] is not True:
        if link["status"] == "mismatch" or link["matches_current_step"] is False:
            return case, {}, "Archived run evidence does not match the current STEP or solver artifacts."
        return case, {}, "Missing evidence linking the archived run to the current STEP and solver artifacts."
    with tempfile.TemporaryDirectory() as tmp:
        evidence = runs._run_metrics(Path(zf.filename), selected, runs._stage_frd(zf, frd, Path(tmp)))
    parsed, = evidence["load_cases"]
    if (source != evidence["metrics_source"] or evidence["force_balance"]["status"] != "balanced"
            or not _matches_setup(case, deck, record("geometry/topology_map.json")["entities"], evidence)):
        raise ValueError("Unverified static setup")
    return case, parsed["metrics"], None


def _matches_setup(case: dict, deck: dict, entities: list, evidence: dict) -> bool:
    model = evidence["static_model"]
    material = model["material"]
    requested = case["material"]
    if not (requested["youngs_modulus_mpa"] == material["youngs_modulus_mpa"]
            and requested["poisson_ratio"] == material["poisson_ratio"]
            and requested["density_kg_m3"] / 1e12 == material["density_tonne_per_mm3"]):
        return False

    # Cross-check each binding against the node extent, not just its ordinal or face label.
    faces = [e for e in entities if e["type"] == "face"]
    sets = model["setup"]["sets"]
    forces = evidence["force_balance"]["uniform_face_loads_n"]
    support, = evidence["force_balance"]["supports_n"]
    if set(sets) != {support, *forces} or sets[support]["fixed_dofs"] != [1, 2, 3]:
        return False
    applied = {}
    for key, nodes in sets.items():
        role, = deck["setup_nsets"][key]
        face, = deck["setup_bindings"][role]
        entity, = [e for e in faces if e["id"] == face]
        if math.dist(nodes["min_mm"] + nodes["max_mm"], entity["bounding_box"]) > 1e-5:
            return False
        if key == support:
            fix = case["fix"]
            if fix != "@face:" + face and [e for e in faces if e.get("normal") == _AXES[fix]] != [entity]:
                return False
        else:
            applied["@face:" + face] = forces[key]
    loads = case["load"] if isinstance(case["load"], list) else [case["load"]]
    if len(applied) != len(forces) or len(loads) != len(applied):
        return False
    for load in loads:
        size = load["force_n"]
        if (load.get("type", "force") != "force" or load.keys() - {"type", "at", "direction", "force_n"}
                or type(size) not in (int, float) or not math.isfinite(size) or not size):
            return False
        expected = [v * size for v in _AXES[load.get("direction", "-Z")]]
        if math.dist(applied.pop(load["at"]), expected) > abs(size) * 1e-7:
            return False
    return True
