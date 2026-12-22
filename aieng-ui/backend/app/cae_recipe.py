"""Agent-authored static checks. Only the two registered entry points accept input."""
from __future__ import annotations

import hashlib
import json
import math
import tempfile
import zipfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import cae_setup_intent, materials_bridge, simulation_runner
from .project_io import project_dir, require_project_package
from .step_import_summary import declared_length_unit


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Check(_Input):
    metric: Literal["fix_area_mm2", "load_area_mm2", "max_displacement_mm"]
    limit: float = Field(gt=0, description="Minimum area or maximum global displacement magnitude.")


class _Draft(_Input):
    material: str
    fix: Literal["left", "right", "top", "bottom", "front", "back"]
    load_at: Literal["left", "right", "top", "bottom", "front", "back"]
    force_n: float = Field(gt=0)
    direction: Literal["+X", "-X", "+Y", "-Y", "+Z", "-Z"]
    mesh_size_mm: float = Field(ge=1)
    checks: list[_Check] = Field(min_length=2, max_length=3)


class _Preview(_Input):
    project_id: str
    draft: _Draft | None = Field(default=None, description="Omit to preview the saved recipe.")
    solver_budget: int = Field(ge=0, le=1, description="One solver call per trial or replay.")


class _Run(_Input):
    project_id: str
    action: Literal["trial", "save", "replay"]
    token: str = Field(description="Preview token for trial/replay, tested token for save.")
    draft: _Draft | None = Field(default=None, description="Required only for trial.")
    solver_budget: int = Field(ge=0, le=1, description="1 for trial or replay, 0 for save.")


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
    for role, selector in (("fix", draft.fix), ("load", draft.load_at)):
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
    if bound["fix"]["id"] == bound["load"]["id"]:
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
    axis = normal.index(1 if 1 in normal else -1) if opposed and ends else None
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
    if metrics[-1] != "max_displacement_mm" or len(metrics) != len(set(metrics)):
        raise ValueError("Use distinct area gates first, then max_displacement_mm once.")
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
    record = {"version": 2, "project_id": project_id, "draft": draft.model_dump(),
              "inventory": inventory, "bindings": bound, "units": "mm-N-MPa-tonne",
              "frame": "global", "fixed_dofs": [1, 2, 3],
              "properties": material["properties"]}
    record["intent_digest"] = _digest(record)
    evidence = []
    for check in draft.checks[:-1]:
        area = bound[check.metric.split("_")[0]]["area_mm2"]
        evidence.append({**check.model_dump(), "actual": area, "passed": area >= check.limit})
        if area < check.limit:
            break
    preview = {"draft": record["draft"], "bindings": bound, "checks": evidence, "solver_budget": 1,
               "stop": "First failed area gate, setup or solve failure, over 30000 elements, "
                       "mesh band other than reliable, missing result.",
               "token": _digest({"recipe": record, "geometry": hashlib.sha256(step).hexdigest(),
                                 "topology": hashlib.sha256(topo).hexdigest()})}
    return preview, record, step, topo


def _solve(setup, draft: _Draft, step: bytes, topo: bytes, intent: dict) -> dict:
    # Only current geometry enters the trial. Prior settings, decks and results stay out.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trial.aieng"
        with zipfile.ZipFile(path, "w") as clean:
            clean.writestr("geometry/generated.step", step)
            clean.writestr("geometry/topology_map.json", topo)
        result = setup({"package_path": str(path), "material": draft.material, "fix": draft.fix,
                        "load": {"at": draft.load_at, "force_n": draft.force_n, "direction": draft.direction}}, {})
        if result["status"] != "ok":
            raise ValueError(f"Static setup failed: {result.get('message')}")
        return simulation_runner.solve_package_static(path, mesh_size_mm=draft.mesh_size_mm, recipe_intent=intent,
                                                       allow_crash_retry=False, refinement_counts=(None, 30000))


def _handle(settings, setup, request: _Preview | _Run, evidence: dict) -> dict:
    pid = request.project_id
    package = require_project_package(settings, pid)
    base = project_dir(settings, pid)
    saved = base / "static_recipe.json"
    pending = base / "tested_recipe.json"
    action = request.action if isinstance(request, _Run) else "preview"
    draft = request.draft
    if action == "save":
        if draft or request.solver_budget or not pending.is_file():
            raise ValueError("Save a tested trial with its token, budget 0 and no draft.")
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
    if previous is not None:
        preview["revalidation"] = _revalidate(previous, record)
        preview["token"] = _digest({"approved": previous["intent_digest"], "current": preview["token"]})
    if not preview["checks"][-1]["passed"]:
        return {**preview, "status": "blocked", "message": "Area below minimum. Revise geometry before solving."}
    tools = simulation_runner.check_simulation_tools()
    if not tools["ready"]:
        raise ValueError("Configure missing simulation tools: " + ", ".join(tools["missing"]))
    if action == "preview":
        return {**preview, "status": "ready", "solver_calls": 0}
    if request.token != preview["token"]:
        raise ValueError("Preview changed. Preview the current revision and review bindings again.")
    intent = {"draft": record["draft"], "properties": record["properties"],
              "bindings": preview["bindings"], "evidence": evidence}
    solve = _solve(setup, draft, step, topo, intent)
    if solve.get("solver_executed"):
        evidence["solver_calls"] = 1
    accuracy = solve.get("mesh_accuracy") or {}
    preview.update(mesh_accuracy=accuracy, warnings=solve.get("warnings", []))
    if not solve.get("solver_executed") or solve["status"] != "success":
        return {**preview, "status": "blocked", "message": solve.get("error") or solve["status"]}
    value = solve["metrics"].get("max_displacement")
    if accuracy.get("band") != "reliable" or value is None or not math.isfinite(value) or value < 0:
        return {**preview, "status": "blocked", "message": "Check mesh and displacement evidence before retrying."}
    check = draft.checks[-1]
    preview["checks"].append({**check.model_dump(), "actual": value, "passed": value <= check.limit})
    if action == "trial":
        with tempfile.NamedTemporaryFile(dir=base, delete=False) as out:
            out.write(json.dumps(record, allow_nan=False).encode())
        Path(out.name).replace(pending)
        preview["tested_token"] = _digest(record)
    return {**preview, "status": "completed", "passed": value <= check.limit, "solver_calls": 1}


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
                          "message": "Check steps and units. Only face area in mm² and global maximum "
                                     "displacement magnitude in mm are supported. Do not substitute metrics.",
                          "errors": errors}
            except (ValueError, KeyError, TypeError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
                result = {"status": "blocked", "message": str(exc)}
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
                     description="Draft with my agent when no preset fits. Preview ordered minimum face area "
                     "checks then a static global displacement limit. Omit draft for saved recipe. No writes or solve.")
    rt.register_tool("cae.run_recipe", handler(_Run), requires_approval=True,
                     input_schema=_Run.model_json_schema(),
                     description="Trial on isolated geometry with preview token and draft, or replay with fresh "
                     "preview token only. One solve. Save with tested_token as token and budget 0 to replace "
                     "the project recipe after review. Each successful trial replaces the pending draft.")
