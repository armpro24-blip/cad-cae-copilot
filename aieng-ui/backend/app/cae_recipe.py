"""Agent-authored static checks. Only the two registered entry points accept input."""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
import zipfile
from itertools import combinations
from uuid import uuid4
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import cae_setup_intent, materials_bridge, simulation_runner
from .project_io import project_dir, require_project_package
from .step_import_summary import declared_length_unit


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Check(_Input):
    metric: Literal["fix_area_mm2", "load_area_mm2", "max_displacement_mm",
                    "loaded_face_abs_uz_bound_mm", "peak_ip_mises_mpa"]
    exclusion_mm: float | None = Field(default=None, ge=0, description="Required only for IP stress: minimum 3D distance to fixed patches.")
    limit: float = Field(gt=0, description="Minimum area or maximum metric value.")


class _Draft(_Input):
    material: str
    fix: Literal["two_bottom", "left", "right", "top", "bottom", "front", "back"]
    load_at: Literal["highest_top", "left", "right", "top", "bottom", "front", "back"]
    force_n: float = Field(gt=0)
    direction: Literal["+X", "-X", "+Y", "-Y", "+Z", "-Z"]
    mesh_size_mm: float = Field(ge=1)
    local_hotspot: Literal["seed_plus_two", "competing_peaks"] | None = Field(
        default=None, description="Scoped pair only. Seed then two refinements of one peak or up to four competing peaks.")
    checks: list[_Check] = Field(min_length=2, max_length=4)


class _Request(_Input):
    project_id: str
    total_solver_budget: int | None = Field(
        default=None, ge=0, description="Required for scoped preview/trial/replay only. Project lifetime "
        "ceiling including failed launches. Obtain explicit authorization before raising it.")


class _Preview(_Request):
    draft: _Draft | None = Field(default=None, description="Omit to preview the saved recipe.")
    solver_budget: int = Field(ge=0, le=3, description="1 normally, 3 for local_hotspot.")


class _Run(_Request):
    action: Literal["trial", "save", "replay"]
    token: str = Field(description="Preview token for trial/replay, tested token for save.")
    draft: _Draft | None = Field(default=None, description="Required only for trial.")
    solver_budget: int = Field(ge=0, le=3, description="1 normally, 3 for local_hotspot, 0 for save.")


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _step_topology(step: bytes) -> dict:
    from aieng.geometry.backend import get_backend

    return get_backend("occ").extract_topology(step)


def _coordinates(entity: dict, field: str, size: int) -> list:
    values = entity.get(field) or []
    if len(values) != size or not all(math.isfinite(x) for x in values):
        raise ValueError(f"Topology: missing or invalid {field} on {entity['id']}.")
    return [round(x, 7) for x in values]


def _bind(topology: dict, draft: _Draft) -> tuple[dict, list]:
    meta = topology.get("metadata") or {}
    if meta.get("extraction_backend") != "occ" or meta.get("real_step_parsing") is not True:
        raise ValueError("Reimport with OpenCASCADE to obtain real faces.")
    entities = topology["entities"]
    if sum(e["type"] == "solid" for e in entities) != 1:
        raise ValueError("Provide real single-solid topology before drafting.")
    faces = {e["id"]: e for e in entities if e["type"] == "face"}
    edges = {e["id"]: e for e in entities if e["type"] == "edge"}
    if len({e["id"] for e in entities}) != len(entities):
        raise ValueError("Topology: duplicate entity ids. Reimport the part.")
    body = next(e for e in entities if e["type"] == "solid")
    bounds = _coordinates(body, "bounding_box", 6)
    bound = {}
    selections = {}
    for role, selector in (("fix", draft.fix), ("load", draft.load_at)):
        if selector in ("two_bottom", "highest_top"):
            bottom = selector == "two_bottom"
            index = 2 if bottom else 5
            hits = sorted((f for f in faces.values() if f.get("surface_type") == "plane"
                           and f.get("normal") == [0, 0, -1 if bottom else 1]
                           and _coordinates(f, "bounding_box", 6)[index] == bounds[index]),
                          key=lambda f: f["bounding_box"])
            if len(hits) != (2 if bottom else 1):
                raise ValueError(f"Topology: {role} selector {selector} found {len(hits)} faces. Check extremal planes.")
            for i, face in enumerate(hits):
                selections[role if not i else "fix2"] = "@face:" + face["id"]
        else:
            selections[role] = selector
    for role, selector in selections.items():
        hit = cae_setup_intent.resolve_face_intent(topology, selector)
        if hit["status"] != "ok" or hit["confidence"] != "high" or len(hit["face_ids"]) != 1:
            raise ValueError(f"Choose one unambiguous {role} face: {hit['reason']}")
        face = faces[hit["face_ids"][0]]
        if str(face.get("surface_type")).lower() != "plane" or not math.isfinite(face["area"]) or face["area"] <= 0:
            raise ValueError(f"Select a planar {role} face with known area in mm².")
        edge_ids = face.get("edge_ids")
        if face.get("body_id") != body["id"] or not edge_ids or not edges.keys() >= set(edge_ids):
            raise ValueError(f"Topology: missing body or boundary edges for {role} face.")
        normal = _coordinates(face, "normal", 3)
        bbox = _coordinates(face, "bounding_box", 6)
        end = any(abs(x) == 1 and bbox[j] == bounds[j] for i, x in enumerate(normal)
                  for j in [i + 3 if x > 0 else i])
        bound[role] = {"id": face["id"], "area_mm2": face["area"], "reason": hit["reason"],
                       "normal": normal, "bbox": bbox, "axial_end": end,
                       "boundary": sorted(_coordinates(edges[i], "bounding_box", 6) for i in edge_ids)}
    if len({f["id"] for f in bound.values()}) != len(bound):
        raise ValueError("Select distinct fix and load faces.")
    # OCC traversal IDs can change. Compare neighbouring surfaces, not their numbers.
    surfaces = {key: [face.get("surface_type", ""), face.get("normal", [])] for key, face in faces.items()}
    inventory = sorted([surfaces[key], len(face.get("edge_ids", [])),
                        sorted(surfaces[i] for i in face.get("adjacent_entity_ids", []))]
                       for key, face in faces.items())
    return bound, inventory


def _read_tested(path: Path) -> dict:
    record = json.loads(path.read_bytes())
    if record.get("version") != 2 or not record.get("bindings"):
        raise ValueError("Missing physical region evidence. Run a fresh trial and save before replay.")
    if record.get("intent_digest") != _digest({k: v for k, v in record.items() if k != "intent_digest"}):
        raise ValueError("Saved load, fix, material or region evidence changed. Run a fresh trial and save.")
    return record


def _revalidate(previous: dict, current: dict) -> dict:
    for key in ("project_id", "draft", "properties", "units", "frame", "fixed_dofs"):
        if current[key] != previous.get(key):
            raise ValueError(f"Recipe {key} changed. Review material and setup before a new trial.")
    before, after = previous["bindings"], current["bindings"]
    normal = before["fix"]["normal"]
    opposed = before["load"]["normal"] == [-x for x in normal]
    ends = all(face["axial_end"] for pair in (before, after) for face in pair.values())
    axis = normal.index(1 if 1 in normal else -1) if opposed and ends and "fix2" not in before else None
    shifts = {}
    for role, face in after.items():
        old = before[role]
        shift = 0 if axis is None else round(face["bbox"][axis] - old["bbox"][axis], 7)
        shifts[role] = shift
        boxes = [face["bbox"], *face["boundary"]]
        expected = [[round(x + shift, 7) if i % 3 == axis else x for i, x in enumerate(box)]
                    for box in [old["bbox"], *old["boundary"]]]
        if old["normal"] != face["normal"] or old["area_mm2"] != face["area_mm2"] or boxes != expected:
            raise ValueError(f"Topology: {role} normal, area or physical footprint changed. Review the face.")
    if all(shifts.values()) and sum(shifts.values()) != 0:
        raise ValueError("Topology: fix and load moved without an anchored end or midpoint.")
    if previous["inventory"] != current["inventory"]:
        raise ValueError("Topology: face inventory changed. Review fix and load before a new trial.")
    return {role: {"from": before[role]["id"], "to": face["id"], "axial_shift_mm": shifts[role],
                   "reason": "Unique selector, matching normal, area and boundary footprint."}
            for role, face in after.items()}


def _prepare(package: Path, project_id: str, draft: _Draft) -> tuple[dict, dict, bytes, bytes]:
    metrics = [c.metric for c in draft.checks]
    scoped = metrics[-2:] == ["loaded_face_abs_uz_bound_mm", "peak_ip_mises_mpa"]
    if draft.local_hotspot and not scoped:
        raise ValueError("local_hotspot requires the loaded-face bound and IP stress pair.")
    areas = draft.checks[:-2 if scoped else -1]
    if (len(metrics) != len(set(metrics)) or any(not c.metric.endswith("_area_mm2") for c in areas)
            or not scoped and metrics[-1] != "max_displacement_mm"
            or any((c.metric == "peak_ip_mises_mpa") != (c.exclusion_mm is not None) for c in draft.checks)):
        raise ValueError("Use distinct area gates first, then max_displacement_mm or the loaded face bound "
                         "and IP stress pair with explicit stress exclusion_mm.")
    material = materials_bridge.get_material_details(draft.material)
    if material.get("status") != "ok":
        raise ValueError("Choose a material from aieng.list_materials.")
    with zipfile.ZipFile(package) as source:
        topo = source.read("geometry/topology_map.json")
        step = next((source.read(n) for n in simulation_runner.GEOMETRY_STEP_MEMBERS if n in source.namelist()), None)
    if not step:
        raise ValueError("Build or import STEP geometry before preview.")
    if declared_length_unit(step) != "millimetre":
        raise ValueError("STEP length units must be declared in millimetres. Check the export.")
    bound, inventory = _bind(json.loads(topo), draft)
    current, actual_inventory = _bind(_step_topology(step), draft)
    for role, face in bound.items():
        if any(face[k] != current[role][k] for k in ("area_mm2", "normal", "bbox", "boundary", "axial_end")):
            raise ValueError(f"Topology: {role} face does not match the current STEP. Reimport the part.")
    if inventory != actual_inventory:
        raise ValueError("Topology: face inventory does not match the current STEP.")
    record = {"version": 2, "project_id": project_id, "draft": draft.model_dump(exclude_none=True),
              "inventory": inventory, "bindings": bound, "units": "mm-N-MPa-tonne",
              "frame": "global", "fixed_dofs": [1, 2, 3],
              "properties": material["properties"]}
    if draft.local_hotspot:
        from .recipe_mesh import local_rules

        record["local_rules"] = local_rules(draft.mesh_size_mm)
        if draft.local_hotspot == "competing_peaks":
            from .recipe_hotspots import competition_rules

            record["local_rules"].update(competition_rules())
    record["intent_digest"] = _digest(record)
    evidence = []
    for check in areas:
        area = sum(f["area_mm2"] for role, f in bound.items() if role.startswith(check.metric.split("_")[0]))
        evidence.append({**check.model_dump(exclude_none=True), "actual": area, "passed": area >= check.limit})
        if area < check.limit:
            break
    preview = {"draft": record["draft"], "bindings": bound, "checks": evidence, "solver_budget": 1,
               "stop": "First failed area gate, setup or solve failure, over 30000 elements, "
                       "mesh band other than reliable, missing result.",
               "token": _digest({"recipe": record, "geometry": hashlib.sha256(step).hexdigest(),
                                 "topology": hashlib.sha256(topo).hexdigest()})}
    preview.update(properties=record["properties"], units=record["units"], frame=record["frame"],
                   fixed_dofs=record["fixed_dofs"], step_sha256=hashlib.sha256(step).hexdigest())
    return preview, record, step, topo


def _solve(setup, draft: _Draft, step: bytes, topo: bytes, intent: dict) -> dict:
    # Only current geometry enters the trial. Prior settings, decks and results stay out.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trial.aieng"
        with zipfile.ZipFile(path, "w") as clean:
            clean.writestr("geometry/generated.step", step)
            clean.writestr("geometry/topology_map.json", topo)
        from .recipe_deck import selectors

        fix, load = selectors(intent["draft"], intent["bindings"])
        result = setup({"package_path": str(path), "material": draft.material, "fix": fix,
                        "load": {"at": load, "force_n": draft.force_n, "direction": draft.direction}}, {})
        if result["status"] != "ok":
            raise ValueError(f"Static setup failed: {result.get('message')}")
        return simulation_runner.solve_package_static(path, mesh_size_mm=draft.mesh_size_mm, recipe_intent=intent,
                                                       allow_crash_retry=False, refinement_counts=(None, 30000),
                                                       element_order=2 if "distance_mm" in intent else None)


def _scoped_tools() -> dict:
    import gmsh
    import OCP
    from aieng.simulation.scoped_measurements import measure_verified_static

    command = simulation_runner._find_ccx()
    if not command or not callable(measure_verified_static):
        raise ValueError("Missing scoped measurements or CalculiX.")
    return {"measurement_version": 1, "gmsh": gmsh.__version__, "occ": OCP.__version__,
            "command_digest": _digest({"argv": command}),
            "launcher_sha256": hashlib.sha256(Path(command[0]).read_bytes()).hexdigest()}


def _budget(base: Path, ceiling: int) -> dict:
    # Each slot is permanent, even after a crash. Never reuse a previous
    # slot if a reservation or audit write was interrupted.
    consumed = 0
    for path in base.iterdir():
        if path.name.startswith("scoped_attempt_"):
            consumed = max(consumed, int(path.name.removeprefix("scoped_attempt_")))
    return {"total_solver_budget": ceiling, "consumed": consumed, "remaining": max(0, ceiling - consumed)}


def _reserve(base: Path, budget: dict, run_id: str) -> None:
    slot = budget["consumed"] + 1
    if slot > budget["total_solver_budget"]:
        raise ValueError("Scoped budget exhausted.")
    try:
        # Atomic exclusive creation arbitrates even across workbench processes.
        with (base / f"scoped_attempt_{slot}").open("x", encoding="ascii") as out:
            budget.update(consumed=slot, remaining=budget["remaining"] - 1)
            out.write(run_id)
            out.flush()
            os.fsync(out.fileno())
    except FileExistsError:
        budget.update(_budget(base, budget["total_solver_budget"]))
        raise ValueError("Another scoped attempt consumed this slot. Preview again.") from None


def _local_decision(rows, rules):
    """Empirical three-mesh ranges, including the seed. No assumed symmetries."""
    verdict = dict(displacement="insufficient", stress="insufficient", drift="insufficient")
    if len(rows) != 3:
        return verdict
    for metric in ("displacement", "stress"):
        values = [row[metric] for row in rows]
        if min(values) > 0:
            span = (max(values) - min(values)) / values[-1]
            verdict[metric + "_relative_span"] = span
            verdict[metric] = "stable" if span <= rules[metric + "_relative_span"] else "unstable"
    drift = max(math.dist(a["peak_mm"], b["peak_mm"]) for a, b in combinations(rows, 2))
    verdict.update(max_peak_drift_mm=drift, drift="stable" if drift <= rules["max_peak_drift_mm"] else "unstable")
    return verdict


def _study(setup, draft, step, topo, intent, preview):
    evidence = intent["evidence"]
    rows = []
    rules = preview.get("local_rules")
    if rules:
        intent["local"] = {"rules": rules}
        evidence.update(levels=[], sensitivity=_local_decision(rows, rules))
    for level in range(preview["solver_budget"]):
        if rules:
            intent["local"]["level"] = level
            current = dict(level=level, solver_calls=0, target_mm=rules["targets_mm"][level])
            evidence["levels"].append(current)
            intent["evidence"] = current
        else:
            current = evidence
        started = time.monotonic()
        try:
            solve = _solve(setup, draft, step, topo, intent)
            if solve.get("solver_executed"):
                current["solver_calls"] = 1
        finally:
            if rules:
                current["elapsed_s"] = time.monotonic() - started
                evidence["solver_calls"] += current["solver_calls"]
        accuracy = solve.get("mesh_accuracy") or {}
        preview.update(mesh_accuracy=accuracy, warnings=solve.get("warnings", []))
        if not solve.get("solver_executed") or solve["status"] != "success":
            raise ValueError(solve.get("error") or solve["status"])
        if accuracy.get("band") != "reliable":
            raise ValueError("Check mesh evidence before retrying.")
        if "distance_mm" in intent:
            values = [current["displacement"]["bernstein_upper_bound"], current["stress"]["sampled_max"]]
        else:
            values = [solve["metrics"].get("max_displacement")]
        for check, value in zip(draft.checks[-len(values):], values):
            if value is None or not math.isfinite(value) or value < 0:
                raise ValueError(f"Invalid evidence for {check.metric}")
            item = {**check.model_dump(exclude_none=True), "actual": value, "passed": value <= check.limit}
            if rules:
                item["level"] = level
            preview["checks"].append(item)
        if rules:
            peak = current["stress"]["sampled_location_mm"]
            if len(peak) != 3 or not all(map(math.isfinite, peak)) or min(values) <= 0:
                raise ValueError("Invalid local sensitivity evidence.")
            if draft.local_hotspot == "competing_peaks":
                if not current["competitors_covered"]:
                    raise ValueError("Competing stress outside the selected cores. Review hotspot coverage.")
                if level == 2:
                    from .recipe_hotspots import fixed_profiles, localization, summarize

                    evidence["hotspot_trends"] = summarize(evidence["levels"], rules, draft.checks[-1].limit)
                    fields = intent["local"]["_site_fields"]
                    evidence["peak_localization"] = localization(evidence["levels"], fields, rules)
                    evidence["fixed_profiles"] = fixed_profiles(fields, rules)
            elif level == 0:
                intent["local"]["center_mm"] = peak
            elif math.dist(peak, intent["local"]["center_mm"]) > rules["core_radius_mm"]:
                evidence["sensitivity"]["drift"] = "unstable"
                raise ValueError("Peak left the refined core. Stop; local sensitivity unresolved.")
            rows.append(dict(displacement=values[0], stress=values[1], peak_mm=peak))
            evidence["sensitivity"] = _local_decision(rows, rules)


def _handle(settings, setup, request: _Preview | _Run, evidence: dict) -> dict:
    pid = request.project_id
    package = require_project_package(settings, pid)
    base = project_dir(settings, pid)
    saved = base / "static_recipe.json"
    pending = base / "tested_recipe.json"
    action = request.action if isinstance(request, _Run) else "preview"
    draft = request.draft
    if action == "save":
        if draft or request.solver_budget or request.total_solver_budget is not None or not pending.is_file():
            raise ValueError("Save a tested trial with its token, budget 0, no total_solver_budget and no draft.")
        if _digest(_read_tested(pending)) != request.token:
            raise ValueError("Trial changed. Review the latest trial before saving.")
        pending.replace(saved)
        return {"status": "saved"}
    if not request.solver_budget:
        raise ValueError("Solver budget exhausted. Authorize one solve before running.")
    if (action == "trial" and not draft) or (action == "replay" and draft):
        raise ValueError("Include draft for trial only. Replay uses the saved recipe.")
    previous = None
    if draft is None:
        if not saved.is_file():
            raise ValueError("No saved recipe. Preview and test a draft first.")
        previous = _read_tested(saved)
        draft = _Draft.model_validate(previous["draft"])
    preview, record, step, topo = _prepare(package, pid, draft)
    if draft.local_hotspot:
        preview.update(local_rules=record["local_rules"], solver_budget=3)
        if previous and previous.get("local_rules") != record["local_rules"]:
            raise ValueError("Local rules changed. Run a fresh trial.")
    if request.solver_budget != preview["solver_budget"]:
        raise ValueError(f"Authorize solver_budget={preview['solver_budget']} for this recipe.")
    if previous is not None:
        preview["revalidation"] = _revalidate(previous, record)
        preview["token"] = _digest({"approved": previous["intent_digest"], "current": preview["token"]})
    if preview["checks"] and not preview["checks"][-1]["passed"]:
        return {**preview, "status": "blocked", "message": "Area below minimum. Revise geometry before solving."}
    tools = simulation_runner.check_simulation_tools()
    if not tools["ready"]:
        raise ValueError("Configure missing simulation tools: " + ", ".join(tools["missing"]))
    distance = None
    if draft.checks[-1].metric == "peak_ip_mises_mpa":
        from .recipe_distance import support_distance

        if request.total_solver_budget is None:
            raise ValueError("Supply the explicitly authorized project lifetime total_solver_budget.")
        budget = _budget(base, request.total_solver_budget)
        evidence["budget"] = preview["budget"] = budget
        if budget["remaining"] < request.solver_budget:
            return {**preview, "status": "blocked",
                    "message": "Scoped budget exhausted. Obtain explicit authorization to raise "
                               "total_solver_budget, then preview again."}

        def scoped_tools():
            identity = _scoped_tools()
            if draft.local_hotspot == "competing_peaks":
                from inspect import signature
                from aieng.simulation.scoped_measurements import measure_verified_static

                if "observe_ips" not in signature(measure_verified_static).parameters:
                    raise ValueError("Update scoped measurements for competing hotspot support.")
            return identity

        identity = scoped_tools()
        if previous is not None and previous.get("tools") != identity:
            raise ValueError("Scoped measurement, mesher or solver changed. Run a fresh trial before replay.")
        preview["tools"] = record["tools"] = identity
        preview["token"] = _digest({"preview": preview["token"], "tools": identity, "budget": budget})
        record.pop("intent_digest")
        record["intent_digest"] = _digest(record)
        distance = support_distance(step, [f for k, f in record["bindings"].items() if k.startswith("fix")])
        preview.update(scope="Whole loaded FE face |Uz| Bernstein upper bound and unaveraged EALL von Mises "
                       "at IPs at least exclusion_mm from fixed trims. Global convergence not established.")
        if draft.local_hotspot:
            preview["scope"] += (" Local sensitivity only: two Ball refinements, remeshed far field "
                                 "(density checked, not frozen connectivity). Three-level range / final, "
                                 "maximum pairwise peak drift. Design limits checked separately at each level.")
            preview["stop"] += " Stop on weak core refinement, far density change or peak outside core."
            if draft.local_hotspot == "competing_peaks":
                preview["scope"] += (" Track up to four disjoint seed regions formed by unions of up to "
                                     f"{record['local_rules']['max_seed_balls']} balls total. "
                                     "Spare balls guard exposed seed points at a fixed offset of one "
                                     "drift limit toward them without joining regions. Check refinement "
                                     "per ball. Regions must cover all eligible points at "
                                     "90% or more of each level's peak. Compare peaks with volume-weighted "
                                     "mean stress in each fixed core. Diagnostic only.")
                preview["stop"] += " Stop on uncovered competitors."
    elif request.total_solver_budget is not None:
        raise ValueError("total_solver_budget applies only to scoped measurements.")
    if action == "preview":
        return {**preview, "status": "ready", "solver_calls": 0}
    if request.token != preview["token"]:
        raise ValueError("Preview changed. Preview the current revision and review bindings again.")
    intent = {"draft": record["draft"], "properties": record["properties"],
              "bindings": preview["bindings"], "evidence": evidence}
    if distance:
        evidence.update(run_id=uuid4().hex, step_sha256=preview["step_sha256"])
        intent["distance_mm"] = distance

        def reserve():
            if scoped_tools() != identity:
                raise ValueError("Solver tools changed during preparation. Preview again.")
            _reserve(base, budget, evidence["run_id"])

        intent["reserve"] = reserve
    try:
        _study(setup, draft, step, topo, intent, preview)
    except ValueError as exc:
        return {**preview, "status": "blocked", "message": str(exc)}
    if action == "trial":
        with tempfile.NamedTemporaryFile(dir=base, delete=False) as out:
            out.write(json.dumps(record, allow_nan=False).encode())
        Path(out.name).replace(pending)
        preview["tested_token"] = _digest(record)
    within_limits = all(c["passed"] for c in preview["checks"])
    if draft.local_hotspot:
        preview["design_limits_met"] = within_limits
        within_limits &= all(evidence["sensitivity"][key] == "stable" for key in ("displacement", "stress", "drift"))
        if draft.local_hotspot == "competing_peaks":
            within_limits &= all(site["stable"] for site in evidence["hotspot_trends"])
    return {**preview, "status": "completed", "passed": within_limits}


def register_recipe_tools(rt, settings, setup) -> None:
    """Keep preparation read-only and use normal approval for every write or solve."""
    def handler(model):
        def invoke(inp, _ctx):
            request = None
            evidence = {"solver_calls": 0}
            try:
                request = model.model_validate(inp)
                result = _handle(settings, setup, request, evidence)
            except ValidationError as exc:
                errors = exc.errors(include_url=False)
                for error in errors:
                    value = error.pop("input", None)
                    if error["loc"][-1:] == ("metric",) and isinstance(value, str):
                        error["requested"] = value
                result = {"status": "blocked", "code": "unsupported_recipe",
                          "message": "Check steps and units. Use supported area, displacement and stress checks. Do not substitute metrics.",
                          "errors": errors}
            except (ValueError, KeyError, TypeError, OSError, RuntimeError, ImportError, zipfile.BadZipFile) as exc:
                result = {"status": "blocked", "message": str(exc)}
            if "budget" in evidence:
                result["budget"] = evidence["budget"]
            result["solver_calls"] = evidence["solver_calls"]
            if isinstance(request, _Run):
                result["evidence"] = evidence
                log = project_dir(settings, request.project_id) / "recipe_runs.jsonl"
                event = {"action": request.action, "intervention": result.get("message"), **result}
                try:
                    with log.open("a", encoding="utf-8") as out:
                        out.write(json.dumps(event, allow_nan=False) + "\n")
                except (OSError, ValueError, TypeError) as exc:
                    result["audit_error"] = f"Could not record recipe evidence: {exc}"
            return result
        return invoke

    rt.register_tool("cae.preview_recipe", handler(_Preview), read_only=True,
                     input_schema=_Preview.model_json_schema(),
                     description="Draft with my agent when no preset fits. Preview static uniform traction. "
                     "Optional minimum areas (fix sums patches), then loaded_face_abs_uz_bound_mm and "
                     "peak_ip_mises_mpa with exclusion_mm from fixed trims; or area then max_displacement_mm. "
                     "Scoped pair requires total_solver_budget including all prior project scoped attempts. "
                     "Use draft.local_hotspot=seed_plus_two or competing_peaks and solver_budget=3 for local sensitivity. "
                     "two_bottom = both lowest planar patches, highest_top = unique highest plane. Omit draft for saved recipe. No writes or solve.")
    rt.register_tool("cae.run_recipe", handler(_Run), requires_approval=True,
                     input_schema=_Run.model_json_schema(),
                     description="Trial on isolated geometry with preview token and draft, or replay with fresh "
                     "preview token. Repeat the preview total_solver_budget for scoped trial/replay. "
                     "One solve or three for local_hotspot. Save with tested_token as token and budget 0 to replace "
                     "the project recipe after review. Each successful trial replaces the pending draft.")
