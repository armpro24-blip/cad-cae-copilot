"""cad runtime tool registrations.

Extracted from runtime_tool_registry.py to keep domain logic focused.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from .. import operation_receipt as _receipt
from fastapi import HTTPException

from ..legacy_app_symbols import sync_main_symbols

LOGGER = logging.getLogger("app.app_factory")

_SHAPE_COMPARISON_HINT = (
    "For shape comparisons, check both cut directions. "
    "A cut can return a ShapeList: sum disjoint solid volumes (empty means zero)."
)

STEP_EDIT_HINT = (
    "Imported STEP can be edited geometrically without parameters or Shape IR. "
    "Call cad.get_source; if has_base=true, use cad.execute_build123d under an approved "
    "plan with mode='append' (not replace). Apply only the intended local cut or union "
    "to previous_result and assign the updated shape to result."
)


def register_cad_tools(rt: Any, active_settings: Any, app_context: Any, _schema: Any) -> dict[str, Any]:
    """Register cad runtime tools."""
    sync_main_symbols(globals())
    _delete_project_everywhere = app_context.delete_project_everywhere
    _load_project_feature_parameters = app_context.load_project_feature_parameters

    def _tool_cad_confirm_modeling_plan(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": "ok",
            "plan_confirmed": True,
            "project_id": str(inp.get("project_id") or ""),
            "summary": str(inp.get("summary") or ""),
            "steps": list(inp.get("steps") or []),
            "assumptions": list(inp.get("assumptions") or []),
            "scope": str(inp.get("scope") or ""),
            "message": (
                "This receipt alone does not establish consent. "
                "Proceed within the plan if the user explicitly approved it. Otherwise stop."
            ),
        }

    rt.register_tool(
        "cad.confirm_modeling_plan",
        _tool_cad_confirm_modeling_plan,
        requires_approval=True,
        input_schema=_schema("cad.confirm_modeling_plan"),
        description=(
            "[APPROVAL REQUIRED] Confirm a modeling plan only if a native interactive plan question "
            "is unavailable. Show the project, changes, dimensions and assumptions first. "
            "This call does not write files or execute CAD. A successful response alone is not consent. "
            "Stop on denial, cancellation or missing approval. After explicit approval, continue ordinary "
            "CAD edits within that plan without a second chat confirmation. Confirm material changes "
            "to scope again. Separate tool approvals still apply."
        ),
    )

    def _tool_cad_plan_build123d_skill(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_skill_planner as _planner

        return _planner.plan_build123d_skill(inp)

    rt.register_tool(
        "cad.plan_build123d_skill",
        _tool_cad_plan_build123d_skill,
        read_only=True,
        input_schema=_schema("cad.plan_build123d_skill"),
        description=(
            "Read-only CAD skill planner. Use this before cad.execute_build123d for common "
            "create-new parts — mechanical (flange, mounting plate, L-bracket, enclosure, "
            "bushing) and organic starters (aircraft, vehicle/car, wheel, built from the "
            "fuselage_profile/naca_airfoil/wheel/rounded_box primitives). It interprets the "
            "request, records assumptions, and returns a parameterized build123d execute_input "
            "(UPPER_SNAKE_CASE constants, named parts) for the agent to review and then pass to "
            "cad.execute_build123d after the modeling plan is explicitly confirmed. It does not mutate the "
            "package and does not bypass Autopilot."
        ),
    )

    def _record_cad_snapshot(result: dict[str, Any], project_id: Any, tool_name: str) -> None:
        # Best-effort undo timeline: snapshot the package after a successful CAD
        # mutation so cad.restore_snapshot can roll back. Never affects the tool.
        if isinstance(result, dict) and result.get("status") == "ok" and project_id:
            from .. import snapshots as _snap

            _snap.record_snapshot(active_settings, str(project_id), tool_name)

    def _tool_cad_execute_build123d(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        result = _cg.execute_build123d_code(active_settings, project_id, inp)
        if result.get("written_artifacts"):
            _record_cad_snapshot(result, project_id, "cad.execute_build123d")
        return _receipt.receipt_from_execute_build123d(result)

    rt.register_tool(
        "cad.execute_build123d",
        _tool_cad_execute_build123d,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.execute_build123d"),
        description=(
            "Execute caller-supplied build123d Python code under an explicitly approved modeling plan. "
            "Reuse that approval only for the same project and scope. If missing or changed, "
            "obtain interactive plan approval before executing. "
            "For replace or append based on existing geometry, pass cad.get_source's revision_id "
            "as expected_revision_id. On stale_revision, reread cad.get_source and reconsider the edit. "
            "Omitting expected_revision_id skips this check. "
            "The agent writes the full build123d script and this tool runs it in a sandboxed subprocess — "
            "no LLM API key needed. "
            "Saved require() checks run again on every edit. Keep design limits fixed, derive "
            "expected dimensions and volumes from editable parameters, and check one-off targets outside the script. "
            f"{_SHAPE_COMPARISON_HINT} "
            "Code contract: bind the final model to a variable named `result`; omit all export calls "
            "(the runner adds export_step/export_stl/export_gltf automatically). "
            "Name parts by setting `.label` on shapes and combining with `Compound(children=[...])` — "
            "labels become named parts in topology_map/feature_graph you can reference later. "
            "For persistent concentric + flush assembly mates use the pre-bound mate_concentric_flush "
            "in source (see code schema); cad.edit_parameter rebuilds it from faces. For paired bores "
            "(exactly two matching cylindrical faces required on every rebuild), "
            "use fixed_axis_side='+X' or moving_axis_side='-X' for a unique world extremum in the "
            "seat plane; ties, axial directions and missing seat contact fail. For stepped parts "
            "set moving_seat_radius or fixed_seat_radius to the radius of a unique cylinder sharing "
            "an edge with the intended seat, e.g. a flange's outer radius. Assembly IR "
            "metadata alone does not move parts. "
            "Color parts by setting `.color = Color(r, g, b)` (RGB 0..1) — colors render in both "
            "the agent thumbnail AND the GLB the UI viewer displays. "
            "The runner also accepts legacy `Compound([...])` and preserves child labels. "
            "For incremental edits including imported STEP, check cad.get_source for has_base=true. "
            "Use mode='append' and assign the edited previous_result to result (e.g. result = previous_result - cutter). "
            "Returns a 2x2 contact-sheet image (front/side/top/iso views) so you can visually verify "
            "alignment from multiple angles — inspect all four views, alignment problems hide in iso. "
            "Also returns named_parts (all named parts now in the model), parts_added (what this step "
            "introduced), mode, and used_base — so you get text-side feedback even if the image isn't rendered. "
            "For iterative loops, pass response_detail='compact' to return a one-line geometry summary "
            "and suppress the thumbnail unless thumbnail=true. Identical source re-runs may return cache_hit=true "
            "without re-running build123d. "
            "Writes source.py, generated.step, preview.stl/.glb, topology_map.json, and feature_graph.json "
            "into the .aieng package; sets project status to viewer_ready_glb."
        ),
    )

    def _tool_cad_get_source(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.read_cad_source(active_settings, project_id)

    rt.register_tool(
        "cad.get_source",
        _tool_cad_get_source,
        read_only=True,
        input_schema=_schema("cad.get_source"),
        description=(
            "Read-only: return the project's accumulated build123d source code plus a "
            "state summary {source, named_parts, has_base, revision_id}. "
            "Pass revision_id (a decimal string, including '0') as expected_revision_id to "
            "cad.execute_build123d; omit it when revision_id is null (no base). "
            "Call this before cad.execute_build123d "
            "to decide replace vs append, see which named parts already exist, and avoid "
            "re-adding prior logic. has_base=true enables append even on an imported STEP: "
            "edit previous_result directly, without copying the returned source into your code."
        ),
    )

    def _with_edit_parameter_keys(entry: dict[str, Any]) -> dict[str, Any]:
        """Name each target the way `cad.edit_parameter` accepts it.

        This listing is documented as the "point" of point-and-shoot: read it,
        then pass a parameter to `cad.edit_parameter`. But it emitted
        `feature_id` / `parameter_name` while that tool requires `featureId` /
        `parameterName`, so passing an entry through as documented returned
        `invalid_contract` — the documented loop did not close.

        Both spellings are emitted rather than renaming: the frontend panel
        (`useEditableParameters` -> `editableParameters.ts`) and the
        `/editable-parameters` endpoint read the snake_case keys.
        """
        entry = dict(entry)
        if "feature_id" in entry:
            entry.setdefault("featureId", entry["feature_id"])
        if "parameter_name" in entry:
            entry.setdefault("parameterName", entry["parameter_name"])
        return entry

    def _tool_cad_list_editable_parameters(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..agent_autopilot.parameter_binding import summarize_parameter_index
        from ..cad_generation import _parameter_scope_risk_details

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        # An id that names no project is a different answer from a project with
        # no feature graph, and this tool used to give both the same one:
        # `status: ok` with "no editable-parameter index available", which reads
        # as "your model has no editable dimensions" for a project that does not
        # exist at all.
        from ..project_io import get_project

        try:
            get_project(active_settings, str(project_id))
        except HTTPException as exc:
            if exc.status_code == 404:
                return {"status": "error", "code": "project_not_found",
                        "message": f"{exc.status_code}: {exc.detail}"}
            raise
        # Reuse the same package read the /modify slot binding uses (single source).
        index = _load_project_feature_parameters(str(project_id))
        if index is None:
            return {
                "status": "ok",
                "project_id": project_id,
                "parameters": [],
                "summary": {"total": 0, "by_scope": {"local": 0, "global": 0, "unscoped": 0}},
                "message": (
                    "No editable-parameter index available. " + STEP_EDIT_HINT
                    + " For new build123d dimensions, use UPPER_SNAKE_CASE constants."
                ),
            }
        # Drop the internal search_tokens; keep the user/agent-facing fields.
        parameters = [
            _with_edit_parameter_keys({k: v for k, v in entry.items() if k != "search_tokens"})
            for entry in index
        ]
        for entry in parameters:
            entry["scope_risk"] = _parameter_scope_risk_details(
                entry["feature_type"], entry["feature_name"], entry["cad_parameter_name"],
                shared_in_graph=entry.get("scope_source") == "feature_graph",
                shared_in_source=entry.get("scope_source") == "source_usage",
            )
        summary = summarize_parameter_index(index)
        message = (
            f"{summary['total']} editable parameter(s): "
            f"{summary['by_scope']['local']} local, {summary['by_scope']['global']} global "
            f"(shared — edits ripple), {summary['by_scope']['unscoped']} unscoped."
            if summary["total"]
            else (
                "No editable parameters found. " + STEP_EDIT_HINT
                + " Declare build123d dimensions as UPPER_SNAKE_CASE constants for cad.edit_parameter."
            )
        )
        if any(entry["scope_risk"] for entry in parameters):
            message += (
                " For parameters with scope_risk, set confirmScopeRisk=true only after the "
                "approved modeling plan explicitly authorizes the edit and accepts its risk "
                "to multiple parts or unscoped geometry."
            )
        return {
            "status": "ok",
            "project_id": project_id,
            "parameters": parameters,
            "summary": summary,
            "message": message,
        }

    rt.register_tool(
        "cad.list_editable_parameters",
        _tool_cad_list_editable_parameters,
        read_only=True,
        input_schema=_schema("cad.list_editable_parameters"),
        description=(
            "Read-only: list the CAD parameters that can be edited fast and deterministically "
            "via cad.edit_parameter (the 'point' half of point-and-shoot editing). Reads the "
            "project's feature graph and returns, per parameter, its featureId / parameterName / "
            "editable constant (cad_parameter_name) / current value / min-max range, plus a "
            "`scope`: 'local' (one named part — the safe local edit), 'global' (a shared "
            "constant — editing ripples across parts) or 'unscoped'. Use this to answer 'what "
            "can I change here?' and to pick a precise cad.edit_parameter target before editing. "
            "An empty list does not rule out geometric edits: for imported STEP check cad.get_source "
            "for an append base (previous_result)."
        ),
    )

    def _tool_cad_critique(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.critique(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.critique",
        _tool_cad_critique,
        read_only=True,
        input_schema=_schema("cad.critique"),
        description=(
            "Run a deterministic engineering critique of the project geometry. Walks the "
            "feature graph + topology bounding boxes and checks them against process-aware "
            "manufacturing rule packs: cnc (default 3mm wall / 2mm corner / standard drills), "
            "sheet_metal (2mm / 0.5mm / standard drills), fdm (1.2mm / 1mm / no standard-hole "
            "check), sla (0.8mm / 0.4mm / no standard-hole check). Each finding reports the "
            "rule pack and thresholds used. Also detects floating components and missing "
            "mounting interfaces on plate-like parts. Returns structured findings (severity, "
            "category, rule, affected feature, observation, suggested fix) plus a "
            "fail_first_objections list of the top blocking issues. Call after "
            "cad.execute_build123d for engineering parts (brackets, housings, fixtures) "
            "to catch manufacturability problems before user review or FEA setup. "
            "Read-only — does not modify the package."
        ),
    )

    def _tool_cad_design_review(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.design_review(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.design_review",
        _tool_cad_design_review,
        read_only=True,
        input_schema=_schema("cad.design_review"),
        description=(
            "Read-only self-review that synthesizes the deterministic critique, structural "
            "geometry signals, and editable parameters into ONE prioritized, actionable list "
            "so you can self-correct before presenting a result — not just fix what the user "
            "points out. On top of cad.critique it adds the left/right symmetry checks critique "
            "lacks (broken / missing mirror pairs from the geometry report) and, for each "
            "fixable finding, binds the concrete cad.edit_parameter target (featureId / "
            "parameterName / current value / allowed range) you would edit. Returns a merged "
            "verdict, a severity-ranked `actions` list (findings with a fast parameter fix), and "
            "a recommendation. Changes NOTHING — applying a fix still goes through the "
            "approved modeling-plan cad.edit_parameter / cad.execute_build123d path. "
            "response_detail='compact' returns actions + summary only; 'full' (default) also "
            "returns every finding. Call after building/editing an engineering part."
        ),
    )

    def _tool_cad_export_step(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..step_export import export_step

        return export_step(active_settings, inp)

    rt.register_tool(
        "cad.export_step",
        _tool_cad_export_step,
        destructive=True,
        description=(
            "Export the current project geometry. Supply a .step or .stp filename, or an absolute "
            "path directly in the project's exports/ folder. Only set overwrite=true with explicit "
            "permission to replace an existing export. Returns path, geometry_id and bytes. "
            "For nonmutating readback use cad.validate_subpart with build123d.import_step on the "
            "returned path, print measurements and leave result unassigned. Do not re-convert into this project."
        ),
        input_schema=_schema("cad.export_step"),
    )

    def _tool_cad_generate_drawing(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import drawings

        try:
            made = drawings.generate(active_settings, str(inp.get("project_id") or ""), inp)
        except drawings.DrawingError as exc:
            return {"status": "error", "code": "drawing_failed", "message": str(exc)}
        return {"status": "completed", "drawing": {k: v for k, v in made.items() if k not in ("options", "shown")}}

    from .. import drawings as _drawings

    rt.set_after_write(lambda project_id: _drawings.follow_model(active_settings, project_id))
    rt.register_tool(
        "cad.generate_drawing",
        _tool_cad_generate_drawing,
        description=(
            "Make a workshop drawing of the current geometry as PDF and DXF: three views, overall and step "
            "dimensions, hole callouts with positions, title block. Written to the project's drawings/ folder. "
            "Later changes to the model update it automatically. Tell the user what `not_dimensioned` lists. "
            "No GD&T."
        ),
        input_schema=_schema("cad.generate_drawing"),
    )

    def _tool_cad_tolerance_stackup(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..tolerance_analysis import analyze_tolerance_stackup

        contributors = inp.get("contributors")
        if not isinstance(contributors, list) or not contributors:
            return {
                "status": "error",
                "code": "bad_input",
                "message": "contributors must be a non-empty list of dimension/tolerance entries.",
            }
        confidence = inp.get("confidence_level", 0.95)
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.95
        return analyze_tolerance_stackup(contributors, confidence_level=confidence)

    rt.register_tool(
        "cad.tolerance_stackup",
        _tool_cad_tolerance_stackup,
        read_only=True,
        input_schema=_schema("cad.tolerance_stackup"),
        description=(
            "Read-only 1D tolerance stack-up analysis. Pass an ordered list of contributors "
            "(each with name, nominal, plus, minus, and optional distribution) and get back "
            "worst-case arithmetic min/max, statistical RSS sigma and confidence-band min/max, "
            "the controlling contributors for each method, and explicit honesty notes about "
            "independence and the +/- 3-sigma assumption. No solver, no geometry mutation."
        ),
    )

    def _tool_cad_validate_subpart(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        return _cg.validate_subpart(active_settings, inp)

    rt.register_tool(
        "cad.validate_subpart",
        _tool_cad_validate_subpart,
        read_only=True,
        input_schema=_schema("cad.validate_subpart"),
        description=(
            "Use aieng.inspect_package with face_query for stored dimensions. "
            "Use require(condition, message) in saved builds for persistent design rules. Check one-off values here. "
            "Use this tool for ambiguous evidence and final STEP readback. "
            "For a preview from the original import, pass project_id and use the imported_step(sha256) "
            "call from cad.get_source in your own code. This loads the original STEP, not later edits; "
            "no saved code runs automatically. "
            "Read-only: execute a build123d fragment in an isolated subprocess (no package "
            "write, no project mutation). Returns stdout up to 12,000 characters, with "
            "stdout_truncated and stdout_chars (full length) when truncated. If execution "
            "leaves no result variable, mode=inspect skips export and makes no validity "
            "claim; use import_step on the path from cad.export_step and print measurements "
            "to stdout to verify changed and preserved features. "
            f"{_SHAPE_COMPARISON_HINT} "
            "Errors remain "
            "errors. With result, reports whether it builds into a usable solid — "
            "build success or the exact error, a non-empty-solid check, solid/face counts, "
            "per-part + total volume/area, and the union bounding box. Use it to verify a "
            "sub-structure (a sketch->solid, a boolean, one sub-assembly) BEFORE committing it "
            "via cad.execute_build123d or cad.replace_part, instead of one-shotting a whole "
            "complex model. 'valid' means it builds into a non-empty solid — NOT a "
            "manifold/watertight or manufacturability guarantee."
        ),
    )

    def _save_acceptance(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..cad_acceptance import save_acceptance

        return save_acceptance(active_settings, inp)

    rt.register_tool(
        "cad.save_acceptance",
        _save_acceptance,
        requires_approval=True,
        input_schema=_schema("cad.save_acceptance"),
        description=(
            "With explicit permission save a separate .aieng copy in exports/ with unverified CAD checks. "
            "Includes original package source and metadata; review before sharing. Pass exact reviewed "
            "cad_validate_targets input targets (ordered, only kind-specific fields, unique IDs, 64 KiB "
            "record limit) and its acceptance_id as expected_acceptance_id. Not approval or a verdict. "
            "After edits revalidate first; set replace_existing=true only with permission to replace "
            "previous checks in the new copy. Resupply any stored static_criteria and motion_criteria. "
            "Both are optional unverified requirements outside acceptance_id. Save computes motion_id "
            "for integrity only. Discover via aieng_inspect_package after import."
        ),
    )

    def _tool_cad_validate_targets(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.validate_targets(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.validate_targets",
        _tool_cad_validate_targets,
        read_only=True,
        input_schema=_schema("cad.validate_targets"),
        description=(
            "Read-only geometry checks on builds and STEP imports. through_bore checks one solid "
            "for a straight, full, continuous cylindrical through hole. Supply distinct rim centers "
            "start_mm and end_mm (finite world XYZ, either order) and positive diameter_mm. "
            "Optional part selects an exact, case-sensitive current leaf solid ID, never a name or index. "
            "Other solids (including shafts) are ignored. Missing or ambiguous matches and multi-solid "
            "models without part return unknown. Nominal CAD comparison only (1e-6 mm). For exact pair checks "
            "(no_interference, coaxial_within, faces_flush_within, clearance_within, radial_fit_within), "
            "supply both part_a and part_b. Get solid IDs from aieng_inspect_package → "
            "topology.entities (type solid). Match by location before use. "
            "faces_flush_within defaults to the best facing pair. Set face_a and face_b by "
            "extreme, height rank (:N) or location (max_z@-30,0 and min_z@-30,0). "
            "With both selectors, optionally specify an inclusive gap range on opposing planar faces with "
            "overlapping projections via min_plane_distance_mm and explicit tolerance_mm (maximum). "
            "Check no_interference separately. "
            "coaxial_within checks the best cylinder pair only. clearance_within measures whole-solid "
            "distance. radial_fit_within requires fit_point_mm and min_clearance_mm for one local "
            "parallel pin/bore pair (either order); tolerance_mm optionally caps axis offset. "
            "fit_point_frame defaults to world (absolute). Use part_a_center or part_b_center "
            "for a world-axis offset from that solid's current axis-aligned bounding box center. "
            "Optional max_clearance_mm caps the widest radial gap. See measured.min_radial_clearance_mm and measured.max_radial_clearance_mm. Also checks features, "
            "part count, size, position and bounding-box overlap. Each target returns "
            "pass / fail / unknown with measurements. Not a GD&T solver. "
            "geometry_id identifies topology; acceptance_id also covers the feature graph, "
            "current STEP bytes or absence, and ordered targets. It identifies inputs even "
            "on failure, not approval. It excludes prose, CAE and unlisted requirements. "
            "For handoff, pass the prior acceptance_id as expected_acceptance_id with the "
            "same ordered targets (explicit or from the CAD brief). Default: starting pose only. "
            "For a fresh STEP import, first validate explicit targets, then repeat with the same "
            "ordered targets, expected_acceptance_id and preview_motion (same object as save_acceptance "
            "motion_criteria). Adds travel_clearance for moving vs clearance bodies only; unknown is "
            "not a pass. Saves nothing, returns no motion_id. Never combine with expected_motion_id "
            "or bypass invalid checks or saved motion. "
            "After reviewing saved motion_criteria, pass motion_id as expected_motion_id with "
            "explicit saved targets and expected_acceptance_id to add travel_clearance over the "
            "continuous rotation for moving vs clearance bodies only, not general interference "
            "or motion approval. On mismatch, stop and review; "
            "never retry without the ID or substitute a new one."
        ),
    )

    def _tool_cad_author_brief(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.author_brief(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.author_brief",
        _tool_cad_author_brief,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.author_brief"),
        description=(
            "Author the pre-code CAD brief + validation-target list: declare units, model type, "
            "parts, and key dimensions BEFORE building. Stored as a project sidecar; auto-derives "
            "validation_targets that cad.validate_targets checks the built model against — the "
            "plan→build→verify loop. Planning artifact only; no geometry, no guarantee. "
            "For a local variant without a brief, get permission to read the source with cad.get_brief. "
            "Review whether all checks apply before passing its project_id and targets_id in "
            "reuse_targets_from. Match units and coordinate convention. Only checks carry over, "
            "not approvals. Specify new requirements separately and revalidate the variant."
        ),
    )

    def _tool_cad_get_brief(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.get_brief(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.get_brief",
        _tool_cad_get_brief,
        read_only=True,
        input_schema=_schema("cad.get_brief"),
        description=(
            "Read-only: return the project's authored CAD brief and targets_id (digest of ordered "
            "validation_targets, units and coordinate convention) for cad.author_brief reuse, or not_found."
        ),
    )

    def _tool_cad_diagnose(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.diagnose(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.diagnose",
        _tool_cad_diagnose,
        read_only=True,
        input_schema=_schema("cad.diagnose"),
        description=(
            "Read-only diagnostic snapshot + repair verdict: composes design_review (critique + "
            "symmetry + modeling fidelity + fix targets), structural geometry checks, and the CAD "
            "brief's validation_targets into one snapshot with risk triggers, a ready / "
            "needs_repair verdict, and prioritized repair_actions. Repair-loop contract: for a "
            "high-risk build, fix every blocking issue and re-diagnose until 'ready' before "
            "presenting the result. Mutates nothing."
        ),
    )

    def _tool_cad_define_part(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.define_assembly_part(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.define_part",
        _tool_cad_define_part,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.define_part"),
        description=(
            "Author one part into the project's Assembly IR v0 (assembly/assembly_ir.json), "
            "initialising it if absent and refreshing the derived part registry / connection "
            "graph / CAE setup draft. Link it to a named CAD part via geometry_ref (verified "
            "against the model topology and reported honestly). Decompose a multi-part model "
            "into assembly parts, then connect them with cad.define_mate. Representation + "
            "validation only — no contact physics, no bolt preload, no solver is implied."
        ),
    )

    def _tool_cad_define_mate(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.define_assembly_mate(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.define_mate",
        _tool_cad_define_mate,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.define_mate"),
        description=(
            "Author one connection (mate) between two already-defined assembly parts "
            "(rigid_tie / bonded / bolted_proxy / welded_proxy / contact_proxy / spring_proxy). "
            "Refuses dangling connections (both parts must exist — call cad.define_part first) and "
            "never records a proxy connection without honest limitations. v0 proxy boundary: "
            "positioning + simplified load transfer only; no contact mechanics, no bolt preload, no solver."
        ),
    )

    def _tool_cad_define_interface(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.define_assembly_interface(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.define_interface",
        _tool_cad_define_interface,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.define_interface"),
        description=(
            "Author one interface binding an assembly part to specific B-Rep entities (@face:* from "
            "the brep graph / agent_context). This makes a mate geometric: once both parts carry "
            "interfaces, a cad.define_mate referencing interface_a/interface_b is resolved to world "
            "coordinates and gets a geometry_status (plausible / warning / invalid). Face refs are "
            "verified against the model topology and reported honestly (face_ids_known), never "
            "fabricated. Geometry validation only — no contact physics, no preload, no solver."
        ),
    )

    def _tool_cad_set_reference_image(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.set_reference_image(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.set_reference_image",
        _tool_cad_set_reference_image,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.set_reference_image"),
        description=(
            "Attach a reference image (real-world photo, drawing, or render) to a project so "
            "subsequent cad.execute_build123d thumbnails include it in a right-hand column for "
            "side-by-side comparison. Pass image_url (HTTP/HTTPS) or image_path (local file). "
            "The image is downscaled to 800x800 max and stored as geometry/reference.png in the "
            ".aieng package — set once, used by every future build. Use this when the user names "
            "a real product/character/vehicle and supplies a picture, or when you want the agent "
            "to calibrate proportions against an actual reference instead of memory."
        ),
    )

    def _tool_cad_search_reference_image(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.search_reference_image(active_settings, str(project_id), inp)

    rt.register_tool(
        "cad.search_reference_image",
        _tool_cad_search_reference_image,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.search_reference_image"),
        description=(
            "Search Wikimedia Commons for a reference image matching a free-text query "
            "(e.g. 'Boeing 747 side view') and attach the best raster match to the project "
            "as its reference image — a convenience wrapper around cad.set_reference_image "
            "for when the user names a real product/character/vehicle but supplies no picture. "
            "Returns the matched page_url so the source and its license can be verified. "
            "Degrades gracefully: status='no_results' means proceed without a reference. "
            "Like cad.set_reference_image, the image is stored as geometry/reference.png and "
            "every future cad.execute_build123d thumbnail tiles it for side-by-side calibration."
        ),
    )

    def _tool_cad_get_named_part_bbox(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        part_name = inp.get("part_name")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        if not part_name:
            return {"status": "error", "code": "missing_part_name", "message": "part_name is required."}
        return _cg.get_named_part_bbox(active_settings, str(project_id), str(part_name))

    rt.register_tool(
        "cad.get_named_part_bbox",
        _tool_cad_get_named_part_bbox,
        read_only=True,
        input_schema=_schema("cad.get_named_part_bbox"),
        description=(
            "Read-only: get a solid's bounding box and center by exact name or solid ID. "
            "For imported STEP, read the current solid IDs from aieng_inspect_package "
            "under topology.entities (type solid)."
        ),
    )

    def _tool_cad_insert_fasteners(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _cg.insert_fasteners(active_settings, str(project_id), dict(inp))

    rt.register_tool(
        "cad.insert_fasteners",
        _tool_cad_insert_fasteners,
        requires_approval=True,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.insert_fasteners"),
        description=(
            "Insert semantic standard-part fasteners for selected hole features. "
            "Matches hole diameter to the metric clearance-hole catalog, chooses screw length "
            "from the mating stack thickness, and appends screw/nut standard_part features plus "
            "a fastener_insertion_report to the .aieng package. Pass explicit hole_feature_ids "
            "or set auto_select_holes=true to populate every feature that carries hole_metadata. "
            "Does not rebuild CAD geometry or claim B-Rep fastener solids exist — it records "
            "semantic placement for downstream BOM and assembly CAE."
        ),
    )

    def _tool_cad_refine(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        if not str(inp.get("feedback") or "").strip():
            return {"status": "error", "code": "missing_feedback", "message": "feedback is required."}
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return {
                "status": "error",
                "message": "ANTHROPIC_API_KEY not configured; cad.refine requires LLM access",
            }
        try:
            return _cg.refine_cad_generation(active_settings, str(project_id), dict(inp))
        except HTTPException as exc:
            return {"status": "error", "message": str(exc.detail)}
        except Exception as exc:
            return {"status": "error", "message": f"{type(exc).__name__}: {exc}"}

    rt.register_tool(
        "cad.refine",
        _tool_cad_refine,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.refine"),
        description=(
            "Refine the existing build123d model within an explicitly approved modeling plan. "
            "Reads geometry/source.py, asks Claude to edit the code, re-executes it, and writes updated "
            "geometry/topology/preview artifacts back into the .aieng package."
        ),
    )

    def _tool_cad_propose_edit_parameter(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import parametric_edit_proposal as _pep

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        proposal = _pep.propose_parametric_edit(
            settings=active_settings,
            project_id=str(project_id),
            feature_id=str(inp.get("featureId") or ""),
            parameter_name=str(inp.get("parameterName") or ""),
            new_value=inp.get("newValue"),
            reason=str(inp.get("reason") or ""),
            timeout=int(inp.get("timeout", 120)),
        )
        if proposal.get("status") != "ok":
            return proposal
        return _pep.save_parametric_edit_proposal(active_settings, str(project_id), proposal)

    rt.register_tool(
        "cad.propose_edit_parameter",
        _tool_cad_propose_edit_parameter,
        read_only=False,
        input_schema=_schema("cad.propose_edit_parameter"),
        description=(
            "Build a structured, reviewable parametric edit proposal for user review before "
            "mutating CAD. Returns target feature/parameter, old/new values, unit, scope, "
            "protected-feature risks, design-target impacts, and an in-memory geometry preview "
            "(regression/critique diffs) without writing the CAD package. The proposal is "
            "persisted for review; the edit is applied only by a separate approved "
            "cad.edit_parameter call with the returned proposal_id."
        ),
    )

    def _tool_cad_edit_parameter(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg
        if "edits" in inp:
            return {"status": "error", "code": "invalid_request",
                    "message": "Use cad.edit_parameters for a separately approved edit group."}
        expected = inp.get("expected_revision_id")
        if "expected_revision_id" in inp and (
            not isinstance(expected, str) or not re.fullmatch(r"0|[1-9][0-9]*", expected)
        ):
            return {"status": "error", "code": "invalid_request",
                    "message": "Pass expected_revision_id as the decimal string returned by cad.get_source."}
        result = _cg.edit_build123d_parameter(
            expected_revision_id=expected,
            settings=active_settings,
            project_id=str(inp.get("project_id") or ""),
            feature_id=str(inp.get("featureId") or ""),
            parameter_name=str(inp.get("parameterName") or ""),
            new_value=inp.get("newValue"),
            timeout=int(inp.get("timeout", 120)),
            response_detail=str(inp.get("response_detail") or "full"),
            thumbnail=inp.get("thumbnail") if isinstance(inp.get("thumbnail"), bool) else None,
            confirm_scope_risk=inp.get("confirmScopeRisk") is True,
            proposal_id=str(inp.get("proposal_id")) if inp.get("proposal_id") else None,
        )
        # edit_build123d_parameter already records a pre-edit snapshot before mutating
        # the package; that is the restore point for this command.
        return _receipt.receipt_from_edit_parameter(result)

    rt.register_tool(
        "cad.edit_parameter",
        _tool_cad_edit_parameter,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.edit_parameter"),
        description=(
            "Apply an approved parametric edit to a CAD model feature. "
            "The encompassing modeling plan must already be explicitly approved. "
            "Pass cad.get_source's revision_id as expected_revision_id to guard against stale edits. "
            "On stale_revision, reread cad.get_source and reconsider the edit. "
            "Records a pre-edit package snapshot (restore point), performs a fast deterministic "
            "text replacement in geometry/source.py (no LLM round-trip), re-executes build123d, "
            "and marks downstream CAE evidence stale. The feature graph must carry editable "
            "parameters (UPPER_SNAKE_CASE constants). Pass proposal_id from "
            "cad.propose_edit_parameter to link the accepted edit to its proposal; stale or "
            "mismatched proposals are rejected before any rebuild/write."
        ),
    )

    def _tool_cad_edit_parameters(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..cad_generation import edit_build123d_parameters

        if inp.keys() - {"project_id", "featureId", "edits", "expected_revision_id", "confirmScopeRisk"}:
            return {"status": "error", "code": "invalid_request",
                    "message": "Unexpected group fields. Single edits and proposals cannot authorize a group."}
        return edit_build123d_parameters(
            active_settings, inp.get("project_id"), inp.get("featureId"), inp.get("edits"),
            inp.get("expected_revision_id"), confirm_scope_risk=inp.get("confirmScopeRisk", False),
            response_detail="compact", thumbnail=False,
        )

    rt.register_tool(
        "cad.edit_parameters",
        _tool_cad_edit_parameters,
        requires_approval=True,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.edit_parameters"),
        description=(
            "Apply two or more related numeric dimensions on one feature and scope in one rebuild. "
            "Requires explicit approval of the entire group and modeling plan. Pass the current "
            "decimal revision_id. Returns edits with previous/new values, can_undo and "
            "affected_parts detected by the geometry regression diff."
        ),
    )

    def _tool_cad_remove_part(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg
        result = _cg.remove_build123d_part(
            settings=active_settings,
            project_id=str(inp.get("project_id") or ""),
            label=str(inp.get("label") or ""),
            timeout=int(inp.get("timeout", 120)),
            response_detail=str(inp.get("response_detail") or "full"),
            thumbnail=inp.get("thumbnail") if isinstance(inp.get("thumbnail"), bool) else None,
        )
        _record_cad_snapshot(result, inp.get("project_id"), "cad.remove_part")
        return result

    rt.register_tool(
        "cad.remove_part",
        _tool_cad_remove_part,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.remove_part"),
        description=(
            "Remove a named part from the model by its build123d label. "
            "Appends a filter step to geometry/source.py (keeping the script "
            "self-consistent) and re-executes — no LLM. Returns a regression_diff "
            "confirming only that part was dropped. The encompassing modeling plan must already be approved."
        ),
    )

    def _tool_cad_replace_part(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import cad_generation as _cg
        if "rotation" in inp or "translation_mm" in inp:
            if (len(inp.keys() & {"code", "rotation", "translation_mm"}) != 1
                    or inp.keys() - _schema("cad.replace_part")["properties"].keys()
                    or inp.get("rotation", inp.get("translation_mm")) is None):
                return {"status": "error", "code": "invalid_rotation" if "rotation" in inp else "invalid_translation",
                        "message": "Use rotation or translation_mm alone, without code or extra fields."}
        result = _cg.replace_build123d_part(
            settings=active_settings,
            project_id=str(inp.get("project_id") or ""),
            label=str(inp.get("label") or ""),
            code=inp.get("code"),
            translation_mm=inp.get("translation_mm"),
            rotation=inp.get("rotation"),
            timeout=int(inp.get("timeout", 120)),
            response_detail=str(inp.get("response_detail") or "full"),
            thumbnail=inp.get("thumbnail") if isinstance(inp.get("thumbnail"), bool) else None,
        )
        _record_cad_snapshot(result, inp.get("project_id"), "cad.replace_part")
        return result

    rt.register_tool(
        "cad.replace_part",
        _tool_cad_replace_part,
        read_only=False,
        destructive=False,
        input_schema=_schema("cad.replace_part"),
        description=(
            "Move or replace a named build123d part. Supply one per call: "
            "translation_mm=[dx,dy,dz] or rotation={pivot_mm:[x,y,z], axis:[x,y,z], angle_deg:number} "
            "(right-hand). Both apply in world coordinates to the current pose of a unique top-level "
            "leaf (single part or child of an untransformed compound). Or supply code to replace it "
            "(reassign `result` to the new part and set result.label). "
            "Rebuilds the model and returns a regression_diff. The encompassing modeling plan must already be approved."
        ),
    )

    def _tool_cad_list_snapshots(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import snapshots as _snap

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        limit = inp.get("limit")
        return _snap.list_snapshots(active_settings, str(project_id), int(limit) if limit else 20)

    rt.register_tool(
        "cad.list_snapshots",
        _tool_cad_list_snapshots,
        read_only=True,
        input_schema=_schema("cad.list_snapshots"),
        description=(
            "Read-only: list the recent CAD snapshots (undo timeline). A snapshot is "
            "recorded automatically after every successful cad.execute_build123d / "
            "edit_parameter / replace_part / remove_part. Returns tiny metadata only "
            "(snapshot_id, created_at, tool_name, part_count, named_parts) — never "
            "package bytes. Pair with cad.restore_snapshot to roll back."
        ),
    )

    def _tool_cad_undo(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..snapshots import undo

        return undo(active_settings, inp.get("project_id"),
                    {key: value for key, value in inp.items() if key != "project_id"})

    rt.register_tool(
        "cad.undo",
        _tool_cad_undo,
        read_only=False,
        requires_approval=False,
        input_schema=_schema("cad.undo"),
        description=(
            "Reverse only the latest reversible CAD edit in the authorized project. "
            "Pass the current decimal revision_id as expected_revision_id. Set redo=true "
            "to reapply an undone edit. Retained analysis needs revalidation."
        ),
    )

    def _tool_cad_restore_snapshot(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import snapshots as _snap

        project_id = inp.get("project_id")
        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        return _snap.restore_snapshot(active_settings, str(project_id), str(inp.get("snapshot_id") or ""))

    rt.register_tool(
        "cad.restore_snapshot",
        _tool_cad_restore_snapshot,
        requires_approval=True,
        input_schema=_schema("cad.restore_snapshot"),
        description=(
            "[APPROVAL REQUIRED] Roll the project back to an earlier CAD snapshot by "
            "snapshot_id (from cad.list_snapshots). Saves the current package first, "
            "restores CAD only and republishes the preview. Current CAE setup and "
            "solver runs are retained but require revalidation."
        ),
    )


    return {}
