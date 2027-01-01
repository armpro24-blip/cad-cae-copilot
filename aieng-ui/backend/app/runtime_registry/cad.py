"""cad runtime tool registrations.

Extracted from runtime_tool_registry.py to keep domain logic focused.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from .. import operation_receipt as _receipt
from fastapi import HTTPException

from ..beside_original import copies, export
from ..project_io import project_dir
from ..legacy_app_symbols import sync_main_symbols
from ..made_by import remember

LOGGER = logging.getLogger("app.app_factory")

_SHAPE_COMPARISON_HINT = (
    "Check both cut directions. ShapeList & and - are set operations. "
    "For geometry, intersect or cut each solid separately. Sum disjoint volumes (None or empty = 0)."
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
            "Read-only starter planner for mechanical and organic parts. Review assumptions and "
            "parameterized execute_input before cad.execute_build123d. Requires explicit modeling plan "
            "confirmation. No Autopilot bypass."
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
        if refused := remember(active_settings, inp):
            return refused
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
            "Run sandboxed build123d only after interactive approval of the modeling plan for this "
            "project and scope. Renew missing or changed approval. On existing geometry pass "
            "cad.get_source revision_id as expected_revision_id (omission skips guard). On "
            "stale_revision reread and reconsider. Saved require() checks rerun on edits: fix design "
            f"limits, derive dimensions/volumes from parameters, check one-offs externally. {_SHAPE_COMPARISON_HINT} Bind "
            "result, omit exports. Use mate_concentric_flush in code: Assembly IR alone cannot move "
            "parts. With has_base append edits to previous_result. Inspect all four thumbnail views for "
            "alignment. Returns named_parts, parts_added, mode and used_base. cache_hit may skip "
            "execution. Writes package source, STEP, STL/GLB, topology and feature graph "
            "(viewer_ready_glb)."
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
            "Read source, named_parts, has_base and revision_id before cad.execute_build123d. Pass "
            "decimal revision_id including '0' as expected_revision_id unless null. With has_base "
            "append to previous_result even for imported STEP without repeating source."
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
        if inp.get("response_detail") == "compact":
            parameters = _once_per_constant(parameters)
            if any("also_sets" in entry for entry in parameters):
                message += (
                    " Each constant is listed once: editing it changes the feature named and "
                    "every part in also_sets."
                )
        return {
            "status": "ok",
            "project_id": project_id,
            "parameters": parameters,
            "summary": summary,
            "message": message,
        }

    def _once_per_constant(parameters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge entries that differ only in the feature carrying the constant.

        One radius used by 40 pins was listed 40 times. Any of the features edits
        the same constant, so the first one's id serves for all.
        """
        per_feature = ("feature_id", "featureId", "feature_name")
        aliases = ("feature_id", "parameter_name")  # featureId / parameterName stay
        groups: dict[str, dict[str, Any]] = {}
        for entry in parameters:
            key = json.dumps(
                {k: v for k, v in entry.items() if k not in per_feature}, sort_keys=True, default=str)
            key = key.replace(f"'{entry['feature_name']}'", "")  # the scope texts name the feature
            if key in groups:
                groups[key].setdefault("also_sets", []).append(entry["feature_name"])
            else:
                groups[key] = {
                    k: v for k, v in entry.items() if k not in aliases and v is not None}
        return list(groups.values())

    rt.register_tool(
        "cad.list_editable_parameters",
        _tool_cad_list_editable_parameters,
        read_only=True,
        input_schema=_schema("cad.list_editable_parameters"),
        description=(
            "Read cad.edit_parameter targets, constants, values, ranges and scope: local (one part), "
            "global (shared), unscoped. If empty on imported STEP check cad.get_source for "
            "previous_result append base."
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
            "Read-only manufacturing check after build, before review/FEA. Flags floating parts, "
            "missing plate mounts and process violations with thresholds, fixes and "
            "fail_first_objections. Wall/corner mm: CNC 3/2, sheet 2/0.5 (also standard drills), FDM "
            "1.2/1, SLA 0.8/0.4."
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
            "After build/edit review critique and mirror symmetry. Returns verdict, recommendation and "
            "severity-ranked actions with editable targets and ranges. Read-only. Fixes require "
            "approved modeling plan via cad.edit_parameter or cad.execute_build123d."
        ),
    )

    def _tool_cad_export_step(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        result = export(active_settings, inp)
        if inp.get("step_member") == "undo":
            result["drawing"] = None  # Suppress the runtime's live drawing refresh, even on rejection.
        return result

    rt.register_tool(
        "cad.export_step",
        _tool_cad_export_step,
        destructive=True,
        description=(
            "STEP, or STL for 3D printing (one file per part): current (default), source (original + SHA256), undo (one undo without "
            "applying; live expected_revision_id required, no overwrite). "
            "include_changes: new current only, measured source → generated .changes.md. "
            "Overwrite only with explicit permission. Check returned "
            "path via cad.validate_subpart build123d.import_step, print measurements without result. "
            "Never re-convert into this project."
        ),
        input_schema=_schema("cad.export_step"),
    )

    def _tool_export_handoff(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..software_handoff import export_handoff

        result = export_handoff(active_settings, inp)
        if result["status"] == "completed":
            result.update(copies(active_settings, inp["project_id"], [result["path"]], prefix=True))
        return result

    rt.register_tool(
        "aieng.export_handoff",
        _tool_export_handoff,
        description=(
            "Files for another CAD/CAE program in a new exports/ folder: STEP; for abaqus/ansys/nastran also "
            "the solved mesh, material, supports and loads; README.md with units and values to compare "
            "after import. Files are read back and checked. Never opened in the target: say so, and pass on warnings."
        ),
        input_schema=_schema("aieng.export_handoff"),
    )

    def _tool_convert_file(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..analysis_convert import convert_file

        return convert_file(inp)

    rt.register_tool(
        "aieng.convert_file",
        _tool_convert_file,
        description=(
            "Sibling output. Relay warnings/not_read. Static/modal solids. STEP: IGES/BREP(mm)/FCStd/cadmpeg; "
            "CATProduct+CATParts V5R20 SP0 HF0 loses mates/colours. freecad: boxes ± bores. flat: sheet DXF. "
            "parts: STEP ZIP; previous_step + revision resend edits. envelope: fill sealed STEP voids, not redaction."
        ),
        input_schema=_schema("aieng.convert_file"),
    )

    def _tool_compare_files(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from ..file_compare import tell_agent

        return tell_agent(Path(active_settings.data_root) / "comparisons", inp)

    rt.register_tool(
        "aieng.compare_files",
        _tool_compare_files,
        description=(
            "What changed between two versions of a part, without a project: holes, faces, roundings, solids, size and "
            "volume. Reads STEP and the native CAD parts that aieng.convert_file reads. Shape only. Pass on cautions."
        ),
        input_schema=_schema("aieng.compare_files"),
    )

    def _tool_cad_generate_drawing(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import drawings
        from ..beside_original import place, wanted_file

        try:
            wanted = wanted_file(inp["output_path"], (".pdf",)) if inp.get("output_path") else None
        except ValueError as exc:
            return {"status": "error", "code": "invalid_output_path", "message": str(exc)}
        project = project_dir(active_settings, str(inp.get("project_id") or ""))
        if inp.get("assembly_steps") or inp.get("exploded"):
            try:
                guide = drawings.assembly_guide(active_settings, str(inp.get("project_id") or ""), inp)
            except drawings.DrawingError as exc:
                return {"status": "error", "code": "drawing_failed", "message": str(exc)}
            return {"status": "completed", "instructions" if inp.get("assembly_steps") else "exploded": guide, "message": "Made for the model as it is now; call again after a change.",
                    **(place(Path(guide["pdf_path"]).read_bytes(), wanted, project) if wanted
                       else copies(active_settings, inp["project_id"], [guide["pdf_path"]], prefix=True))}
        try:
            made = drawings.generate(active_settings, str(inp.get("project_id") or ""), inp)
        except drawings.DrawingError as exc:
            return {"status": "error", "code": "drawing_failed", "message": str(exc)}
        drawing = {k: v for k, v in made.items() if k not in ("options", "shown")}
        if drawing.get("flat_pattern") or drawing.get("flat_plate"):
            drawing["for_cutting"] = ("This DXF is the drawing. For a laser or waterjet cutter, give the DXF with the cut lines only: "
                                      "cad.export_step (with part, if only one is flat), then aieng.convert_file target flat on that STEP.")
        if len(names := [part["name"] for part in made["shown"].get("parts") or []]) > 1:
            drawing["message"] = ("This sheet shows how the parts go together. For each part that is to be made, "
                                  f"call again with part: {', '.join(names)}.")
        if wanted:
            placed = [place(Path(made[key]).read_bytes(), wanted.with_name(wanted.stem + suffix), project)
                      for key, suffix in (("pdf_path", ".pdf"), ("dxf_path", ".dxf"), ("csv_path", ".csv"), ("xlsx_path", "-inspection.xlsx")) if key in made]
            failed = next((p for p in placed if "user_files" not in p), None)
            return {"status": "completed", "drawing": drawing,
                    **(failed or {key: paths for key in ("user_files", "replaced_our_earlier_version") if (paths := [path for p in placed for path in p.get(key, [])])})}
        return {"status": "completed", "drawing": drawing,
                **copies(active_settings, inp["project_id"], [made[key] for key in ("pdf_path", "dxf_path", "csv_path", "xlsx_path") if key in made], prefix=True)}

    from .. import drawings as _drawings

    rt.set_after_write(lambda project_id: _drawings.follow_model(active_settings, project_id))
    rt.register_tool(
        "cad.generate_drawing",
        _tool_cad_generate_drawing,
        description=(
            "Write auto-updating PDF/DXF workshop drawing, picture assembly "
            "instructions or exploded view to drawings/. Disclose not_dimensioned. No GD&T."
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
            "Read-only 1D stack: worst-case bounds, RSS sigma, confidence bounds and controlling "
            "contributors. Review independence and ±3σ assumptions."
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
            "Read-only build123d sandbox; no saved code replay. With project_id: original STEP via "
            "cad.get_source imported_step(sha256); saved edits via preview-only generated_step(sha256) "
            "from aieng.inspect_package face_query step_member=generated. Check through-holes with an "
            "axial nominal pin against the whole part; report changed chamfers. Respect blind/segment limits. "
            "Save rules via require(condition,message). For final STEP import_step on "
            "cad.export_step path, print changed and preserved measurements without result. "
            f"{_SHAPE_COMPARISON_HINT} With result: build/error, solid/face counts, per-part and total "
            "area/volume, union bounds. Valid needs a nonempty solid and no reported BRepCheck failure. "
            "Unknown means build sanity only. No manifold or manufacturing guarantee."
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
            "With explicit permission export a separate .aieng with unverified checks and original "
            "source/metadata. Review before sharing. Repeat reviewed ordered cad_validate_targets "
            "inputs (kind-specific fields, unique IDs, 64 KiB) and acceptance_id as "
            "expected_acceptance_id. No approval/verdict. Revalidate edits first. replace_existing "
            "requires permission. Resupply saved static_criteria and motion_criteria (outside ID). "
            "motion_id checks integrity only. Inspect after import."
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
            "Read-only build/STEP checks: features, count, size, pose, overlap and exact pairs (part_a "
            "and part_b). Match solid IDs by location via aieng_inspect_package topology.entities. "
            "through_bore: exact hole; pin_passage: centered pin through whole solid, contact OK. "
            "Both: full cylindrical rims (1e-6 mm), one solid (part ID if multiple), others ignored. "
            "coaxial_within tests best pair. "
            "faces_flush_within: min_plane_distance_mm needs explicit selectors and tolerance_mm. Check "
            "interference separately. radial_fit_within needs fit_point_mm and min_clearance_mm in "
            "either part order and measures local min/max radial gaps. Returns pass/fail/unknown per "
            "target, not GD&T. geometry_id covers topology. acceptance_id adds feature graph, STEP "
            "bytes/absence and ordered targets even on failure, excludes prose/CAE/other requirements "
            "and grants no approval. For handoff repeat identical ordered targets (explicit or brief) "
            "with prior expected_acceptance_id. Default starting pose only. On fresh STEP validate "
            "explicit targets first, then repeat with ID and preview_motion (save_acceptance "
            "motion_criteria). Saves nothing, no motion_id. Never combine with expected_motion_id or "
            "bypass invalid checks or saved motion. For reviewed saved motion pass motion_id as "
            "expected_motion_id with explicit saved targets and expected_acceptance_id. Both add "
            "continuous travel_clearance only for moving vs clearance bodies. Unknown never passes. No "
            "general interference or motion approval. On mismatch stop and review, never drop or "
            "replace IDs."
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
            "Before building save sidecar brief and derive cad.validate_targets checks, no geometry or "
            "guarantee. For variants get permission to read cad.get_brief. Review all checks, units and "
            "coordinates before reuse_targets_from. Approvals never transfer. Add new requirements and "
            "revalidate."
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
            "Read brief and targets_id (ordered checks, units and coordinates digest) or not_found."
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
            "Read-only diagnosis combines design review, structural checks and brief targets into risk "
            "triggers and prioritized repair_actions. For high risk fix all blockers and repeat until "
            "ready before presenting."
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
            "Attach local or HTTP(S) image for side-by-side reference in all future build thumbnails. "
            "Stores geometry/reference.png (max 800×800)."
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
            "Without supplied image search Wikimedia Commons and attach best raster via "
            "cad.set_reference_image for future thumbnails. Verify source and license at page_url. On "
            "no_results proceed without image."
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
            "Read box and center by exact name or solid ID (STEP: aieng_inspect_package "
            "topology.entities)."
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
            "Add semantic metric screws/nuts sized by clearance holes and stack thickness, plus "
            "insertion report for BOM/CAE. Select hole_feature_ids or auto_select_holes for all "
            "hole_metadata. No rebuild or B-Rep solids."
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
            "Within explicitly approved modeling plan Claude edits source.py. Rebuilds and writes "
            "geometry/topology/preview."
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
            "Save proposal with values, scope, risks, target impacts and in-memory regression/critique "
            "preview. CAD unchanged until separate approved cad.edit_parameter with proposal_id."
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
        if refused := remember(active_settings, inp):
            return refused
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
            "Requires explicitly approved modeling plan. Pass cad.get_source revision_id as "
            "expected_revision_id. On stale_revision reread and reconsider. Snapshots package, replaces "
            "editable UPPER_SNAKE_CASE constant, rebuilds and marks CAE stale. Optional "
            "cad.propose_edit_parameter proposal_id must match and be current before writes."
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
            "Requires explicit group and modeling plan approval. Rebuild ≥2 dimensions on one "
            "feature/scope at current decimal revision_id. Returns changes, can_undo and "
            "affected_parts."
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
            "Requires approved modeling plan. Append label filter to source, rebuild and verify only "
            "intended removal via regression_diff."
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
            "Requires approved modeling plan. Move unique top-level leaf (single or untransformed "
            "compound child) from current pose via world translation_mm or right-hand rotation, or "
            "replace with code assigning result and result.label. Choose one. Rebuilds and returns "
            "regression_diff."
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
            "Local CAD checkpoints. An edit may have before and after snapshots. "
            "Roll back via cad.restore_snapshot."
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
            "Undo latest reversible CAD edit in authorized project at current decimal "
            "expected_revision_id. Redo via redo=true. Revalidate retained analysis."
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
            "[APPROVAL REQUIRED] Save current package then restore CAD snapshot and preview. Revalidate "
            "retained CAE setup and runs."
        ),
    )


    return {}
