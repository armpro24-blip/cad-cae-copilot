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
_parsed_runs: dict[str, dict] = {}
_NO_RESULT = "No verified result for this authored load case"


class Unverified(ValueError):
    """A failed check, worded for the person who recorded the requirement."""


def _plain_setup(case: dict, topology: dict) -> tuple[dict, list, list]:
    """Read a case as (material, fixed faces, [(faces, force vector in N)]).

    Understands ``@face:`` pointers and axis words. The workbench replaces this
    with its own reader, which also knows words such as "bolt holes".
    """
    from .context.materials import get_material_properties

    def faces_at(words):
        if str(words).startswith("@face:"):
            return [words.removeprefix("@face:")]
        if words not in _AXES:
            raise Unverified(f"the words {words!r} can only be checked in the workbench")
        return [e["id"] for e in topology["entities"] if e["type"] == "face" and e.get("normal") == _AXES[words]]

    material = case["material"]
    loads = []
    for load in case["load"] if isinstance(case["load"], list) else [case["load"]]:
        size = load["force_n"]
        if (load.get("type", "force") != "force" or load.keys() - {"type", "at", "direction", "force_n"}
                or type(size) not in (int, float)):
            raise Unverified("only plain forces can be checked")
        loads.append((faces_at(load["at"]), [v * size for v in _AXES[load.get("direction", "-Z")]]))
    return (get_material_properties(material) if isinstance(material, str) else material,
            faces_at(case["fix"]), loads)


read_setup = _plain_setup


def mark_unverified_targets(zf: zipfile.ZipFile, targets: list, metrics: dict | None) -> None:
    """Mark the in-memory targets shared by legacy and structured comparisons."""
    authored = []
    for t in targets:
        if not isinstance(t, dict):
            continue
        metric = t.get("target_type") or t.get("metric")
        t["_unverified_case"] = None
        t["_case_values"] = None
        if (str(t.get("source")).endswith("(cae.author_load_case)")
                and str(metric).replace("maximum_", "max_") in _LIMITS):
            t["_unverified_case"] = _NO_RESULT + "."
            authored.append(t)
    if not authored or not metrics:
        return
    try:
        run = _verified_run(zf, metrics)
    except Unverified as exc:
        for t in authored:
            t["_unverified_case"] = f"{_NO_RESULT}: {exc}."
        return
    except Exception:
        # Malformed evidence or unavailable optional FRD reader: no attribution.
        return
    checked = {}
    for t in authored:
        metric = t.get("target_type") or t.get("metric")
        if metric not in _LIMITS:
            continue
        limit, unit = _LIMITS[metric]
        operator = ">=" if metric == "minimum_safety_factor" else "<="
        for case in run["cases"]:
            name = case["name"]
            key = f"{name}__{metric}"
            if (t["source"] != f"load case {name!r} (cae.author_load_case)"
                    or t.get("load_case_id", name) != name or not t.get("target_id", key) == t.get("id") == key):
                continue
            if name not in checked:
                checked[name] = _judge(case, run)
            reason, values = checked[name]
            if reason:
                t["_unverified_case"] = reason
            elif not (t.get("operator") == t.get("comparator", operator) == operator
                      and t.get("unit") == unit and t.get("value") == case["acceptance"].get(limit)
                      and t.get("threshold", t.get("value")) == t.get("value")):
                t["_unverified_case"] = f"{_NO_RESULT}: the target no longer matches the recorded requirement."
            elif metric == "minimum_safety_factor":
                if metric in values:
                    t["_unverified_case"], t["_case_values"] = None, {metric: values[metric]}
                else:
                    t["_unverified_case"] = f"{_NO_RESULT}: the material has no yield strength."
            elif metric in values and values[metric] == metrics["load_cases"][0]["metrics"].get(metric):
                t["_unverified_case"] = None


def _judge(case: dict, run: dict) -> tuple[str | None, dict]:
    """Why this case has no verified result, or the values the run proves for it."""
    if run["link_issue"]:
        return run["link_issue"], {}
    try:
        size = run["deck"]["element_size_mm"]
        if case["analysis_type"] != "static":
            raise Unverified("only static cases can be checked")
        if case.get("mesh_size_mm", size) != size:
            raise Unverified(f"it asks for a {case['mesh_size_mm']} mm mesh, but the run used {size} mm")
        material = _check_setup(case, run["deck"], run["topology"], run["evidence"])
        parsed, = run["evidence"]["load_cases"]
        values = dict(parsed["metrics"])
        strength = material.get("yield_strength_mpa")
        stress = values.get("max_von_mises_stress", {}).get("value")
        if strength and stress:
            values["minimum_safety_factor"] = {"value": round(strength / stress, 4)}
        return None, values
    except Unverified as exc:
        return f"{_NO_RESULT}: {exc}.", {}
    except Exception:
        return _NO_RESULT + ".", {}


def _verified_run(zf: zipfile.ZipFile, metrics: dict) -> dict:
    """The archived run behind the metrics, and the recorded cases it may answer."""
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
        raise Unverified("the result file is over 64 MB, so it was not checked")
    stored, = metrics["load_cases"]
    name = stored["id"]
    doc = record("task/cae_load_cases.json")
    recorded = [c["name"] for c in doc["load_cases"]]
    if len(set(recorded)) != len(recorded):
        raise ValueError("Ambiguous load cases")
    # The solver labels its result "load_case_001" whatever the case is called.
    # A label that names a recorded case selects it; otherwise the solved setup decides.
    cases = [c for c in doc["load_cases"] if c["name"] == name or name not in recorded]
    solver = record(prefix + "solver_run.json")
    deck = record(prefix + "deck_provenance.json")
    state = record("state/revalidation_status.json")
    if not (doc["format_version"] == "0.1" and name and stored.get("load_case_id", name) == name
            and solver_run_completed(solver) and solver["analysis_type"] == "static"
            and solver["run_id"] == deck["run_id"] == run
            and solver["input_files"] == [inp] and deck["solver_input"] == inp and frd in solver["output_files"]):
        raise ValueError("Unlinked run")
    if not (state["validated_by_run_id"] == run
            and state["requires_revalidation"] is False and state["geometry_modified"] is False
            and state["current_geometry_revision"] == state["last_validated_geometry_revision"] == deck["geometry_revision"]):
        raise Unverified(f"the geometry or setup changed after {run}; solve again")
    selected = dict(run_id=run, frd_member=frd, geometry_relation="current", **runs._solver_status(solver))
    found = dict(cases=cases, deck=deck, link_issue=None)
    link = selected["geometry_link"] = runs._geometry_link(zf, selected)
    if link["status"] != "matched" or link["matches_current_step"] is not True:
        if link["status"] == "mismatch" or link["matches_current_step"] is False:
            issue = "Archived run evidence does not match the current STEP or solver artifacts."
        else:
            issue = "Missing evidence linking the archived run to the current STEP and solver artifacts."
        return dict(found, link_issue=issue)
    # Reading a result file takes seconds, and every status call asks for the verdict.
    inputs = sorted((i.filename, i.CRC, i.file_size) for i in zf.infolist()
                    if i.filename.startswith(("simulation/", "geometry/", "results/")))
    key = json.dumps([selected, inputs], sort_keys=True)
    evidence = _parsed_runs.pop(key, None)
    if evidence is None:
        with tempfile.TemporaryDirectory() as tmp:
            evidence = runs._run_metrics(Path(zf.filename), selected, runs._stage_frd(zf, frd, Path(tmp)))
    _parsed_runs[key] = evidence
    while len(_parsed_runs) > 8:
        _parsed_runs.pop(next(iter(_parsed_runs)), None)
    if source != evidence["metrics_source"]:
        raise ValueError("Unverified metrics source")
    if evidence["force_balance"]["status"] != "balanced":
        raise Unverified("the support reactions do not balance the loads")
    return dict(found, evidence=evidence, topology=record("geometry/topology_map.json"))


def _check_setup(case: dict, deck: dict, topology: dict, evidence: dict) -> dict:
    """Compare what the solver was given with what the case asks for. Returns its material."""
    model = evidence["static_model"]
    solved = model["material"]
    material, fixed, loads = read_setup(case, topology)
    if solved.get("status") != "reported":
        raise Unverified("the solved model has no single material")
    if not all(math.isclose(a, b, rel_tol=1e-9) for a, b in (
            (material["youngs_modulus_mpa"], solved["youngs_modulus_mpa"]),
            (material["poisson_ratio"], solved["poisson_ratio"]),
            (material["density_kg_m3"] / 1e12, solved["density_tonne_per_mm3"]))):
        raise Unverified("the run used another material")

    faces = {e["id"]: e for e in topology["entities"] if e["type"] == "face"}
    sets = model["setup"]["sets"]
    forces = evidence["force_balance"]["uniform_face_loads_n"]
    supports = evidence["force_balance"]["supports_n"]
    if set(sets) != {*supports, *forces} or set(supports) & set(forces):
        raise Unverified("the run has loads or supports that cannot be checked")
    if any(sets[key]["fixed_dofs"] != [1, 2, 3] for key in supports):
        raise Unverified("the run has a support that is not fully fixed")
    bound = {}
    for key, nodes in sets.items():
        role, = deck["setup_nsets"][key]
        bound[key], = deck["setup_bindings"][role]
        # Cross-check each binding against the node extent, not just its ordinal or face label.
        if not _covers(nodes, faces[bound[key]]["bounding_box"], deck["element_size_mm"]):
            raise Unverified(f"the solved nodes do not cover {bound[key]}")
    held = [bound[key] for key in supports]
    if sorted(held) != sorted(set(fixed)):
        raise Unverified("the run is held at other faces")
    expected = {}
    for ids, force in loads:
        size = math.hypot(*force)
        if not ids or not math.isfinite(size) or not size:
            raise Unverified("only plain forces can be checked")
        areas = [faces[i].get("area") or 0 for i in ids] if len(ids) > 1 else [1]
        if not all(areas):
            raise Unverified("a loaded face has no recorded area")
        for i, area in zip(ids, areas, strict=True):
            total, scale = expected.get(i, ([0, 0, 0], 0))
            share = area / sum(areas)
            # Recorded areas are rounded, so a force split by area matches less closely.
            expected[i] = ([a + b * share for a, b in zip(total, force)],
                           scale + size * share * (1e-7 if len(ids) == 1 else 1e-4))
    applied = {bound[key]: force for key, force in forces.items()}
    if len(applied) != len(forces) or applied.keys() != expected.keys():
        raise Unverified("the run is loaded at other faces")
    if any(math.dist(applied[i], force) > slack for i, (force, slack) in expected.items()):
        raise Unverified("the run used another force")
    return material


def _covers(nodes: dict, box: list, element_size: float) -> bool:
    """Whether a node extent spans a face's box.

    No node need sit at the widest point of a curved edge, so the nodes may stop
    short of the box by a fraction of an element. They may never reach outside it.
    """
    for low, high, start, end in zip(nodes["min_mm"], nodes["max_mm"], box[:3], box[3:], strict=True):
        slack = min(element_size, end - start) / 4
        if not (-1e-5 <= low - start <= slack + 1e-5 and -1e-5 <= end - high <= slack + 1e-5):
            return False
    return True
