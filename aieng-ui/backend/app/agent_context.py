"""Agent-facing CAD/CAE context package.

This module builds the compact semantic state that a connected AI agent needs
before deciding the next CAD/CAE action. It is intentionally read-only: no CAD
tools, meshers, solvers, package writes, or claim advancement are performed.
"""

from __future__ import annotations

import math
import zipfile
from typing import Any, Callable

from fastapi import HTTPException

from . import action_selector
from . import cad_observation
from . import cae_load_cases
from . import cae_recipe
from . import computed_metrics as computed_metrics_module
from . import design_targets as design_targets_module
from . import snapshots
from . import target_comparison as target_comparison_module
from .agent_context_trim import SHORTENED_NOTE, trim_cae_block
from .config import Settings, now_iso
from .cae_payload_profile import compact_cae_block, profile_payload
from .external_study import SUMMARY as EXTERNAL_STUDY
from .package_inspection import (
    PackageReadCache,
    STEP_TOPOLOGY_WARNING,
    _detect_cae_artifacts,
    _generate_cae_preprocessing_summary,
    _generate_cae_result_summary,
    _generate_cae_simulation_run_summary,
    attach_current_target_comparison,
    inspection_plan,
    needs_revalidation,
    package_summary_fallback,
    read_package_json,
)
from .project_io import get_project, project_dir, resolve_project_path
from .selection import selection_context

SCHEMA_VERSION = "0.1"

CLAIM_BOUNDARY = (
    "Agent context is a read-only CAD/CAE understanding package. It may guide "
    "next engineering actions, but it does not execute tools, mutate CAD/CAE "
    "artifacts, or certify engineering correctness."
)


def build_agent_context(
    settings: Settings,
    project_id: str,
    *,
    package_reader: PackageReadCache | None = None,
) -> dict[str, Any]:
    """Build a compact CAD/CAE semantic context for connected AI agents."""

    project = get_project(settings, project_id)
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    package_exists = bool(package_path and package_path.exists())
    warnings: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    package_error: str | None = None

    owns_reader = package_reader is None and package_exists and package_path is not None
    reader = package_reader
    if owns_reader and package_path is not None:
        try:
            reader = PackageReadCache(package_path)
        except Exception as exc:  # pragma: no cover - exercised by corrupt packages
            diagnostics.append({
                "code": "package_unreadable" if isinstance(exc, (zipfile.BadZipFile, OSError)) else "package_inspection_failed",
                "component": "package", "error_type": type(exc).__name__,
            })
            package_error = f"{type(exc).__name__}: {exc}"
            warnings.append(f"Could not inspect package zip members: {package_error}")
            reader = None
    try:
        fallback: dict[str, Any] | None = None
        if package_exists and package_path is not None and reader is not None:
            try:
                fallback = package_summary_fallback(package_path, archive=reader)
            except Exception as exc:  # pragma: no cover - exercised by corrupt packages
                package_error = f"{type(exc).__name__}: {exc}"
                warnings.append(f"Could not inspect package zip members: {package_error}")
        elif package_exists and package_path is not None and package_error is None:
            try:
                fallback = package_summary_fallback(package_path)
            except Exception as exc:  # pragma: no cover - exercised by corrupt packages
                package_error = f"{type(exc).__name__}: {exc}"
                warnings.append(f"Could not inspect package zip members: {package_error}")
        else:
            warnings.append("Project has no readable .aieng package.")

        if fallback and fallback["manifest_error"]:
            package_error = fallback["manifest_error"]
            warnings.append(package_error)

        cad = cad_observation.observe_cad_state(settings, project_id, package_reader=reader)
        if cad.get("topology_unavailable"):
            warnings.append(STEP_TOPOLOGY_WARNING)
        design_targets = _safe_call(
            lambda: design_targets_module.get_design_targets(settings, project_id, package_reader=reader),
            warnings,
            "design_targets",
            default=None,
        )
        result = _generate_cae_result_summary(settings, package_path) if package_exists else None
        core_comparisons = (result or {}).get("design_target_comparisons") or {}
        computed_metrics = _safe_call(
            lambda: computed_metrics_module.get_computed_metrics(
                settings, project_id, package_reader=reader, core_items=core_comparisons.get("items") or [],
            ),
            warnings,
            "computed_metrics",
            default=None,
        )
        # Only packages with authored load cases can trigger duplicate run verification.
        has_cases = reader and reader.has_member(cae_load_cases.PACKAGE_MEMBER)
        comparison = _safe_call(
            lambda: target_comparison_module.compare_package_targets(
                settings, project_id, diagnostics=diagnostics,
                targets_response=design_targets, metrics_response=computed_metrics,
                fresh_result_summary=result if has_cases else None,
            ),
            warnings,
            "target_comparison",
            default=None,
        )

        cae_summaries = _build_cae_summaries(
            settings,
            package_path if package_exists else None,
            warnings,
            result=result,
            package_reader=reader,
            diagnostics=diagnostics,
        )
        raw_members = fallback.get("members", []) if isinstance(fallback, dict) else []
        impact = _edit_impact_block(package_path if package_exists else None, package_reader=reader)
        live = _target_comparison_block(comparison)
        recorded_run = impact.get("validated_by_run_id")
        if isinstance(recorded_run, str) and recorded_run.strip():
            unresolved = [
                item["target_id"] for item in live["unknown_targets"]
                if item.get("reason_code") == "load_case_evidence_required"
                and isinstance(item.get("target_id"), str)
            ]
            if unresolved:
                impact["guidance"] = (
                    f"edit_impact.stale=false records revision validation by {recorded_run}, "
                    "not target acceptance or solver input readiness. "
                    f"For {', '.join(unresolved)}, treat that run's readings as historical only. "
                    "Check target_comparison for evidence linking results to the current STEP "
                    "and matching loads and supports."
                )
        if package_path:
            attach_current_target_comparison(cae_summaries.get("result"), package_path, lambda: live)

        context = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": now_iso(),
            "project_id": project_id,
            **selection_context(project_dir(settings, project_id), reader),
            "shortened": SHORTENED_NOTE,
            "project": _project_block(project),
            "package": {
                "path": project.get("aieng_file"),
                "exists": package_exists,
                "member_count": len(raw_members),
                "summary_error": package_error,
            },
            "cad": cad,
            "brep_graph": _brep_graph_block(
                package_path if package_exists and not cad.get("topology_unavailable") else None,
                package_reader=reader,
            ),
            "assembly": _assembly_block(
                package_path if package_exists else None, package_reader=reader,
                solids=cad["topology_references"].get("solids"),
            ),
            "edit_impact": impact,
            "cae": {**_cae_block(fallback, cae_summaries, impact), **_setup_origin_block(reader)},
            "design_targets": _design_targets_block(design_targets),
            "computed_metrics": _computed_metrics_block(computed_metrics),
            "target_comparison": live,
            "agent_brief": {},
            "available_actions": action_selector.annotate_available_actions(
                _available_actions(cad, computed_metrics, comparison)
            ),
            "warnings": _dedupe_keep_order(warnings),
            "diagnostics": _context_diagnostics(
                diagnostics, package_exists, reader, comparison, cae_summaries, package_error,
            ),
            "claim_advancement": "none",
            "claim_boundary": CLAIM_BOUNDARY,
        }
        if "current_target_comparison" in (context["cae"]["result_summary"] or {}):
            context["cae"]["result_summary"]["revalidation_status"] = {"requires_revalidation": impact["stale"]}
            context["computed_metrics"]["target_mapping_scope"] = (
                "Archived scalar metric mapping only; use target_comparison for current acceptance."
            )
        if reader and reader.has_member(EXTERNAL_STUDY):
            # Archived inputs do not describe later edits. Never replay imported face numbers.
            context["package"]["external_import"] = {
                "scope": "original_import_only",
                "members": [name for name in (
                    "geometry/source.step", "simulation/study.json", "simulation/ccx.inp",
                    "simulation/result.vtu", EXTERNAL_STUDY,
                ) if reader.has_member(name)],
                "next_variant": (
                    "Recheck the current selection and match support and load faces on the edited STEP. "
                    "For an authorized local solve, use python -m app.text_to_cad_import "
                    "NEW_PREFIX --solve --previous PROJECT_ID with this project's ID."
                ),
            }
        if package_path and reader and (plan := inspection_plan(package_path, reader.namelist(), project_id)):
            context["package"]["inspection_plan"] = plan
        if package_exists:
            base = project_dir(settings, project_id)
            for state, discover in (("saved", cae_recipe.has_saved_multi_load),
                                    ("pending", cae_recipe.has_pending_multi_load)):
                if discover(base, project_id):
                    context[f"{state}_multi_load"] = {
                        "status": "unverified",
                        "note": f"Standard run counts exclude project-local {state} recipe trials. "
                                "Preview does not authorize a solve or confirm a current verdict.",
                        "next_action": {"tool": "cae_preview_recipe", "read_only": True,
                                        "arguments": {"project_id": project_id, "solver_budget": 0}},
                    }
                    break
        refused = [
            c for c in (context["assembly"].get("attention") or [])
            if c.get("geometry_status") == "invalid"
        ]
        for conn in refused:
            context["warnings"].append(
                f"assembly connection '{conn.get('connection_id')}' is geometrically invalid "
                f"({', '.join(conn.get('reasons') or [])}) and is NOT solver-enabled."
            )
        if impact.get("stale"):
            names = ", ".join(impact.get("affected_artifacts") or []) or "downstream evidence"
            change = "CAE setup" if impact.get("reason") == "setup_changed" else "geometry"
            context["warnings"].append(
                f"EDIT IMPACT: {change} changed ({impact.get('triggering_tool') or 'unknown tool'}) "
                f"and downstream evidence is stale — {names}. Revalidate before citing results."
            )
        ifaces = context["assembly"].get("interfaces") or {}
        if ifaces.get("safe_for_solver") is False:
            context["warnings"].append(
                "assembly interface(s) resolve to an empty node set: "
                f"{', '.join(ifaces.get('blocking') or []) or 'unnamed'} — "
                "the assembly is not safe to solve."
            )
        context["agent_brief"] = _agent_brief(
            context, _cad_acceptance(settings, project_id), _package_acceptance(reader, package_exists)
        )
        context["agent_brief"]["cad_recovery"] = _cad_recovery(settings, context)
        if has_cases:
            try:
                cases = packaged_load_requirements(reader)
                context["agent_brief"]["load_case_requirements"] = cases
                indices = {case["name"]: i for i, case in enumerate(cases)}
                for item in live["unknown_targets"]:
                    name = str(item.get("target_id")).removesuffix(f"__{item.get('metric')}")
                    if item.get("reason_code") == "load_case_evidence_required" and name in indices:
                        item["notes"] = (
                            f"Requirement recorded in agent_brief.load_case_requirements[{indices[name]}]. "
                            f"{item['notes']} Check its loads and supports."
                        )
            except Exception:
                context["warnings"].append("Invalid packaged load case requirements; confirm them before use.")
        # Last, because the blocks above read the full record.
        context["cae"] = compact_cae_block(trim_cae_block(context["cae"]), label="agent_context.cae_block")
        return context
    finally:
        if owns_reader and reader is not None:
            reader.close()


def _safe_call(
    func: Callable[[], Any],
    warnings: list[str],
    label: str,
    *,
    default: Any,
) -> Any:
    try:
        return func()
    except HTTPException as exc:
        warnings.append(f"{label} unavailable: HTTP {exc.status_code}: {exc.detail}")
        return default
    except Exception as exc:
        warnings.append(f"{label} unavailable: {type(exc).__name__}: {exc}")
        return default


def _build_cae_summaries(
    settings: Settings,
    package_path: Any,
    warnings: list[str],
    *,
    result: dict[str, Any] | None,
    package_reader: PackageReadCache | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if package_path is None:
        return {
            "artifact_detection": None,
            "preprocessing": None,
            "simulation_run": None,
            "result": None,
        }
    summaries = {
        "artifact_detection": _detect_cae_artifacts(settings, package_path, diagnostics=diagnostics),
        "preprocessing": _generate_cae_preprocessing_summary(settings, package_path),
        "simulation_run": _generate_cae_simulation_run_summary(settings, package_path),
        "result": result,
        "fea_setup_draft": _read_package_member(package_path, "task/fea_setup_draft.json", package_reader=package_reader),
        "template_fixture": _read_package_member(package_path, "geometry/template_cad_fixture.json", package_reader=package_reader),
    }
    if summaries["artifact_detection"] is None:
        warnings.append("CAE artifact detector unavailable or no artifact-detection summary could be generated.")
    return summaries


def _context_diagnostics(
    diagnostics: list[dict[str, Any]],
    package_exists: bool,
    reader: PackageReadCache | None,
    comparison: Any,
    summaries: dict[str, Any],
    package_error: str | None,
) -> list[dict[str, Any]]:
    """Explain observed failures without inferring load failures from missing data."""
    facts = list(diagnostics)
    if not package_exists:
        facts.append({"code": "package_missing", "component": "package"})
    elif reader is not None and package_error is None:
        detection = summaries.get("artifact_detection") or {}
        if (
            isinstance(comparison, dict)
            and comparison.get("source") == "aieng.core.compare_design_targets_for_package"
            and "task/design_targets.yaml" not in reader.namelist()
            and any(str(warning).startswith("task/design_targets.yaml not found in package:")
                    for warning in comparison.get("warnings") or [])
        ):
            alternate_paths = [member for member in (
                "task/design_targets.yml", "targets/design_targets.json",
            ) if member in reader.namelist()]
            if alternate_paths:
                facts.append({
                    "code": "target_artifact_path_unsupported", "component": "target_comparator",
                    "artifact_paths": alternate_paths,
                })
            elif detection.get("mode") == "cad_only":
                facts.append({"code": "cad_only_no_targets", "component": "target_comparator"})
    actions = {
        "core_source_missing": (
            "Ask the runtime operator to verify AIENG_ROOT and its src directory in this runtime, "
            "then retry aieng.agent_context. Adding CAE artifacts will not restore this capability."
        ),
        "capability_load_failed": (
            "Ask the runtime operator to inspect the named component's imports and dependencies "
            "in this runtime, then retry aieng.agent_context; this is not evidence of missing targets."
        ),
        "core_source_mismatch": (
            "This component loaded outside the configured AIENG_ROOT/src. Ask the runtime operator "
            "to verify the intended core modules and startup import configuration, align the "
            "configured source with the active core, and restart the runtime. Changing sys.path "
            "does not replace already imported modules."
        ),
        "target_artifact_path_unsupported": (
            "Targets exist under the reported alternate artifact_paths, but this comparator requires "
            "task/design_targets.yaml. Explicitly author or import the intended targets at that path "
            "and retry aieng.agent_context. Do not treat this as absent targets or a failed capability load."
        ),
        "package_unreadable": (
            "Restore or reimport a readable .aieng ZIP package, then retry aieng.agent_context. "
            "Do not infer absent CAE evidence from this failed inspection."
        ),
        "package_inspection_failed": (
            "Ask the runtime operator to inspect the package-reader failure before using this context; "
            "the cause is not established by this response."
        ),
        "detector_failed": (
            "Ask the runtime operator to inspect the detector failure, then retry aieng.agent_context. "
            "The detector loaded, but artifact detection did not complete."
        ),
        "package_missing": "Select or import a readable .aieng package before requesting package evidence.",
        "cad_only_no_targets": (
            "Continue CAD work; add task/design_targets.yaml only if acceptance-target comparison is needed. "
            "No targets is an expected CAD-only state, not a missing comparator or solver validation."
        ),
    }
    return [dict(fact, next_action=actions[fact["code"]]) for fact in facts]


def _read_package_member(
    package_path: Any,
    member: str,
    *,
    package_reader: PackageReadCache | None = None,
) -> Any:
    try:
        if package_reader is not None:
            return read_package_json(package_reader, member)
        with zipfile.ZipFile(package_path, "r") as zf:
            return read_package_json(zf, member)
    except Exception:
        return None


def _brep_graph_block(
    package_path: Any,
    *,
    package_reader: PackageReadCache | None = None,
) -> dict[str, Any]:
    if package_path is None:
        return {"present": False}
    try:
        from . import brep_graph

        # Derived members may predate the current topology. Build all three together.
        topology = _read_package_member(package_path, "geometry/topology_map.json", package_reader=package_reader)
        if isinstance(topology, dict) and isinstance(topology.get("entities"), list):
            features = _read_package_member(package_path, "graph/feature_graph.json", package_reader=package_reader)
            built = brep_graph.build_brep_graph_from_topology(topology, feature_graph=features, digest_limit=16)
            graph, index, digest = built["brep_graph"], built["entity_index"], built["digest"]
        else:
            graph = _read_package_member(package_path, brep_graph.BREP_GRAPH_MEMBER, package_reader=package_reader)
            if not graph:
                return {"present": False}
            index = _read_package_member(package_path, brep_graph.ENTITY_INDEX_MEMBER, package_reader=package_reader)
            index = index if isinstance(index, dict) else {}
            digest = brep_graph.build_brep_digest(graph, index, max_items=16)
        entities = graph["entities"]
        return {
            "present": True,
            "face_count": len(entities["faces"]),
            "edge_count": len(entities["edges"]),
            "selection_group_count": len(graph.get("selection_groups") or []),
            "pointer_syntax": graph.get("pointer_syntax") or {"face": "@face:<face_id>", "edge": "@edge:<edge_id>"},
            # The adjacency pairs are low-confidence box contacts, not needed to pick a face.
            "digest": digest.partition("\n\nAdjacency examples:")[0],
        }
    except Exception as exc:
        return {"present": False, "error": f"{type(exc).__name__}: {exc}"}


def _edit_impact_block(
    package_path: Any,
    *,
    package_reader: PackageReadCache | None = None,
) -> dict[str, Any]:
    """Whether downstream evidence is stale relative to the current geometry.

    AGENTS.md promises this tool reports it — "After a geometry edit,
    `aieng.agent_context` includes an EDIT IMPACT section listing `@artifact:`
    references needing revalidation. Treat these as hard blockers before running
    a simulation" — and so does the tool's own description. It was never
    implemented here: the EDIT IMPACT text lives in `geometry_providers`, which
    built prompt context for the LLM path removed in the MCP-first cutover.

    Measured on a package whose geometry had just been replaced by a topology
    optimization writeback: `requires_revalidation: true` in the package,
    `warnings: []` in this tool.
    """
    if package_path is None:
        return {"stale": False, "available": False}
    status = _read_package_member(
        package_path, "state/revalidation_status.json", package_reader=package_reader
    )
    if not isinstance(status, dict):
        return {"stale": False, "available": False}
    stale = needs_revalidation(status)
    block: dict[str, Any] = {
        "available": True,
        "stale": stale,
        "geometry_revision": status.get("current_geometry_revision"),
        "last_validated_geometry_revision": status.get("last_validated_geometry_revision"),
        "triggering_tool": status.get("triggering_tool"),
        "reason": status.get("reason"),
    }
    if stale:
        artifacts = [a for a in (status.get("affected_artifacts") or []) if a][:12]
        block["affected_artifacts"] = [f"@artifact:{a}" for a in artifacts]
        block["affected_domains"] = status.get("affected_domains") or []
        block["guidance"] = (
            "do not cite these artifacts as evidence until a fresh solver run "
            "validates the current geometry and CAE setup"
        )
    else:
        block["validated_by_run_id"] = status.get("validated_by_run_id")
    return block


def _assembly_block(
    package_path: Any,
    *,
    solids: int | None = None,
    package_reader: PackageReadCache | None = None,
) -> dict[str, Any]:
    """Report authored assembly IR separately from multi-solid topology (#496).

    Measured on the dogfood gearbox: after three parts, four interfaces and three
    mates were authored, `agent_context` reported nothing about any of it — an
    agent reading its session context could not tell an assembly from a single
    part, let alone that one connection was refused. Deliberately compact: counts,
    a status tally, and only the connections that are NOT plausible.
    """
    if package_path is None:
        return {"present": False}
    try:
        if (isinstance(solids, int) and solids > 1 and package_reader is not None
                and not package_reader.has_member("assembly/assembly_ir.json")):
            return {"present": False, "topology_solid_count": solids,
                    "note": "present refers to authored assembly IR, not solid count."}
        assembly = _read_package_member(
            package_path, "assembly/assembly_ir.json", package_reader=package_reader
        )
        if not isinstance(assembly, dict) or not assembly.get("parts"):
            return {"present": False}
        geometry = _read_package_member(
            package_path,
            "diagnostics/assembly_connection_geometry.json",
            package_reader=package_reader,
        )
        connections = (geometry or {}).get("connections") or []
        tally: dict[str, int] = {}
        blocking: list[dict[str, Any]] = []
        for conn in connections:
            status = conn.get("geometry_status") or "unknown"
            tally[status] = tally.get(status, 0) + 1
            if status != "plausible":
                blocking.append({
                    "connection_id": conn.get("connection_id"),
                    "type": conn.get("type"),
                    "geometry_status": status,
                    "reasons": conn.get("reasons") or [],
                })
        draft = _read_package_member(
            package_path,
            "simulation/assembly_cae_setup_draft.json",
            package_reader=package_reader,
        )
        # Interface coverage is only worth reporting now that a warning means a
        # defect rather than a geometry (#497) — before, every correct interface
        # warned, so forwarding it would have been pure noise.
        mesh_diag = _read_package_member(
            package_path,
            "diagnostics/assembly_mesh_interface_diagnostics.json",
            package_reader=package_reader,
        )
        interfaces = {
            "safe_for_solver": (mesh_diag or {}).get("safe_for_solver"),
            "summary": (mesh_diag or {}).get("summary") or {},
            "blocking": (mesh_diag or {}).get("blocking_interfaces") or [],
        } if mesh_diag else None
        return {
            "present": True,
            "part_count": len(assembly.get("parts") or []),
            "interface_count": len(assembly.get("interfaces") or []),
            "connection_count": len(assembly.get("connections") or []),
            "connection_status": tally,
            "attention": blocking[:8],
            "cae_draft_status": (draft or {}).get("status"),
            "needs_user_input": ((draft or {}).get("needs_user_input") or [])[:8],
            "interfaces": interfaces,
            "honesty": {
                "contact_physics_modeled": False,
                "bolt_preload_modeled": bool(
                    ((geometry or {}).get("provenance") or {}).get("bolt_preload_modeled")
                ),
                "note": "Assembly connections are simplified proxies, not nonlinear contact.",
            },
        }
    except Exception as exc:
        return {"present": False, "error": f"{type(exc).__name__}: {exc}"}


def _project_block(project: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": project.get("id"),
        "name": project.get("name"),
        "status": project.get("status"),
        "source_step": project.get("source_step"),
        "aieng_file": project.get("aieng_file"),
        "web_asset": project.get("web_asset"),
    }


def _current_solve_completed(summary: dict[str, Any], impact: dict[str, Any]) -> bool:
    # A historical success can coexist with a newer failed run or a geometry edit.
    run_id = impact.get("validated_by_run_id")
    revision = impact.get("geometry_revision")
    if not run_id or impact.get("stale") or revision is None or revision != impact.get("last_validated_geometry_revision"):
        return False
    if (summary.get("status") or {}).get("latest_run_id") != run_id:
        return False
    return any(
        run.get("run_id") == run_id and run.get("state") == "completed"
        and run.get("solved") is True and not run.get("errors")
        for run in summary.get("runs") or []
    )


def _setup_origin_block(reader: PackageReadCache | None) -> dict[str, Any]:
    from . import setup_origin

    origin = setup_origin.load(reader) if reader is not None else None
    return {"setup_origin": origin} if origin else {}


def _cae_block(
    fallback: dict[str, Any] | None,
    summaries: dict[str, Any],
    impact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cae = fallback.get("cae") if isinstance(fallback, dict) else None
    if not isinstance(cae, dict):
        cae = {}
    # validation/status.yaml is a conversion snapshot, not updated by solver runs.
    solver_status = cae.get("solver_status") or {}
    mapping = cae.get("mapping")
    if _current_solve_completed(summaries.get("simulation_run") or {}, impact or {}):
        done = {key: "completed" for key in ("solver_execution", "mesh_generation")
                if solver_status.get(key) == "not_run"}
        solver_status = {**solver_status, **done}
        # The solved deck bound these faces on the current geometry, after the edit that set the flag.
        if isinstance(mapping, dict):
            mapping = {key: value for key, value in mapping.items() if key not in ("stale", "stale_reason")}
    block = {
        "present": bool(cae.get("present")),
        "materials": cae.get("materials") or [],
        "loads": cae.get("loads") or [],
        "boundary_conditions": cae.get("boundary_conditions") or [],
        "constraints_count": cae.get("constraints_count") or 0,
        "materials_count": cae.get("materials_count") or 0,
        "loads_count": cae.get("loads_count") or 0,
        "boundary_conditions_count": cae.get("boundary_conditions_count") or 0,
        # Not `bool(...)`: that collapses None ("this package records no
        # evidence index at all") into False ("recorded, and there is none"),
        # which is the distinction this field was just given.
        "results_available": cae.get("results_available"),
        #: The other separated states. This block is an explicit allow-list, so
        #: a state the producer defines but nobody lists here never reaches the
        #: agent — which is how `evidence_index_shape` was defined and then
        #: silently dropped one call later.
        "metrics_parsed": cae.get("metrics_parsed"),
        "parsed_metric_names": cae.get("parsed_metric_names") or [],
        "evidence_index_shape": cae.get("evidence_index_shape"),
        "available_fields": cae.get("available_fields") or [],
        "solver_status": solver_status,
        "mapping": mapping,
        "artifact_detection": summaries.get("artifact_detection"),
        "preprocessing_summary": _compact_summary(summaries.get("preprocessing")),
        "simulation_run_summary": _compact_summary(summaries.get("simulation_run")),
        "result_summary": _compact_summary(summaries.get("result")),
        "fea_setup_draft": summaries.get("fea_setup_draft"),
        "template_fixture": summaries.get("template_fixture"),
    }
    return block


def _compact_summary(summary: Any) -> Any:
    if not isinstance(summary, dict):
        return summary
    keep = (
        "status",
        "summary",
        "computed_values",
        "design_target_comparisons",
        "design_target_comparisons_scope",
        "current_target_comparison",
        "recommended_next_actions",
        "limitations",
        "warnings",
        "errors",
        "artifacts",
        "runs",
    )
    out = {k: summary.get(k) for k in keep if k in summary}
    return out or summary


def _design_targets_block(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        response = {}
    targets = [t for t in response.get("targets") or [] if isinstance(t, dict)]
    return {
        "ok": bool(response.get("ok")),
        "artifact_path": response.get("artifact_path"),
        "count": len(targets),
        "targets": targets,
        "warnings": response.get("warnings") or [],
    }


def _computed_metrics_block(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        response = {}
    doc = response.get("document") if isinstance(response.get("document"), dict) else {}
    return {
        "ok": bool(response.get("ok")),
        "artifact_path": response.get("artifact_path"),
        "metrics_count": response.get("metrics_count") or 0,
        "load_case_count": response.get("load_case_count") or 0,
        "global_metrics": doc.get("global_metrics") or {},
        "load_cases": doc.get("load_cases") or [],
        "target_mapping": response.get("target_mapping") or [],
        "warnings": response.get("warnings") or [],
        "errors": response.get("errors") or [],
    }


def _target_comparison_block(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {
            "available": False,
            "summary": {"total": 0, "pass": 0, "fail": 0, "unknown": 0},
            "items": [],
            "failed_targets": [],
            "unknown_targets": [],
            "warnings": ["Target comparison unavailable."],
        }
    # `target_comparison._response` emits the block under "comparison" (singular)
    # AND flattens summary/items to the top level. Reading only "comparisons"
    # (plural) silently matched nothing, so this block reported
    # `available: false` with no warning for EVERY project — the design-target
    # verdict never reached the surface agents actually read (measured
    # 2026-08-11: the core comparator returned pass/unknown correctly while
    # agent_context showed nothing). Accept every shape it can arrive in.
    comparisons: dict[str, Any] = {}
    for key in ("comparison", "comparisons"):
        value = response.get(key)
        if isinstance(value, dict) and (value.get("items") or value.get("summary")):
            comparisons = value
            break
    items = [i for i in comparisons.get("items") or [] if isinstance(i, dict)]
    if not items:
        items = [i for i in response.get("items") or [] if isinstance(i, dict)]
        if items and not comparisons:
            comparisons = {"summary": response.get("summary") or {}, "items": items}
    failed = [i for i in items if i.get("status") == "fail"]
    unknown = [i for i in items if i.get("status") not in {"pass", "fail"}]
    return {
        "available": bool(items),
        "summary": comparisons.get("summary") or {},
        "items": items,
        "failed_targets": failed,
        "unknown_targets": unknown,
        "warnings": response.get("warnings") or [],
    }


def _available_actions(
    cad: dict[str, Any],
    computed_metrics: Any,
    comparison: Any,
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for rec in cad.get("next_recommended_actions") or []:
        if not isinstance(rec, dict):
            continue
        reference = rec.get("reference")
        actions.append({
            "id": rec.get("kind") or reference or "cad_next_step",
            "label": rec.get("label") or "CAD next step",
            "tool_hint": reference,
            "rationale": rec.get("rationale"),
            "requires_approval": _requires_approval(str(reference or "")),
        })

    if not isinstance(computed_metrics, dict) or not computed_metrics.get("document"):
        actions.append({
            "id": "import_computed_metrics",
            "label": "Import or extract computed metrics from solver results.",
            "tool_hint": "cae.extract_solver_results",
            "rationale": "No computed metrics are available for target comparison.",
            "requires_approval": False,
        })
    if not _target_comparison_block(comparison)["available"]:
        actions.append({
            "id": "compare_targets",
            "label": "Record design targets to get a pass/fail verdict.",
            "tool_hint": "aieng.inspect_package",
            "rationale": "No design target has been compared. Take limits such as a maximum stress or "
                         "displacement from the user, record them, then inspect the package for the verdict.",
            "requires_approval": False,
        })
    return _dedupe_actions(actions)


def _requires_approval(tool_hint: str) -> bool:
    return tool_hint in {
        "cae.run_solver",
    }


def packaged_load_requirements(reader: PackageReadCache | zipfile.ZipFile) -> list[dict[str, Any]]:
    """Read the recorded requirements for inspection, independently of solver evidence."""
    document = cae_load_cases.read_package_load_cases(reader)
    return [_requirement_fields("case", case) for case in document["load_cases"]] if document else []


_REQUIREMENT_FIELDS = {
    "case": ("name", "description", "material", "fix", "load", "acceptance", "analysis_type", "mesh_size_mm"),
    "fix": ("at", "type", "axes", "temperature_c"),
    "load": ("at", "type", "direction", "force_n", "pressure_mpa", "torque_n_m", "point_mm", "acceleration_g", "mass_kg"),
    "material": (
        "name", "elastic", "youngs_modulus", "youngs_modulus_pa", "youngs_modulus_mpa", "poisson_ratio",
        "density", "density_kg_m3", "yield_strength", "yield_strength_pa", "yield_strength_mpa",
        "specific_heat_j_kg_k", "conductivity", "thermal_conductivity_w_mk", "thermal_conductivity",
        "expansion", "thermal_expansion_per_k", "thermal_expansion",
    ),
    "elastic": ("youngs_modulus", "poisson_ratio"),
}


def _requirement_fields(field: str, value: Any) -> Any:
    """Keep authored intent, never imported resolution, readiness or result metadata."""
    if isinstance(value, list):
        return [_requirement_fields(field, item) for item in value]
    if isinstance(value, dict):
        # read_package_load_cases validates acceptance keys, including the nodal criterion.
        keys = value if field in ("acceptance", "loaded_face_nodal_displacement") else _REQUIREMENT_FIELDS[field]
        return {key: _requirement_fields(key, value[key]) for key in keys if key in value}
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Non-finite requirement")
    return value


def _package_acceptance(reader: PackageReadCache | None, package_exists: bool) -> dict[str, Any]:
    from .cad_acceptance import MEMBER, inspect_acceptance

    if reader is None and package_exists:
        return {"scope": "package", "status": "invalid",
                "guidance": "Unreadable package. Stop and restore a readable copy before checking requirements."}
    if reader is None or not any(name.rstrip("/").casefold() == MEMBER for name in reader.namelist()):
        return {"scope": "package", "status": "absent",
                "guidance": "No portable CAD checks available. Confirm requirements; this is not approval."}
    checks = inspect_acceptance(reader)
    if checks["status"] == "invalid":
        checks["guidance"] = checks.pop("message")
    return {"scope": "package", **checks}


def _cad_acceptance(settings: Settings, project_id: str) -> dict[str, Any]:
    from .cad_generation import _checked_cad_brief

    brief, error = _checked_cad_brief(settings, project_id)
    if error:
        return {
            "scope": "project_local", "status": "invalid",
            "guidance": "Do not rely on this CAD brief. Confirm the original acceptance conditions before restoring it.",
        }
    if brief is None or not brief["validation_targets"]:
        return {
            "scope": "project_local", "status": "absent" if brief is None else "empty", "count": 0,
            "guidance": "No saved CAD targets. This is not approval; confirm the acceptance conditions.",
        }
    return {
        "scope": "project_local", "status": "unverified", "count": len(brief["validation_targets"]),
        "guidance": "Read cad_get_brief, then run cad_validate_targets on the model. Pass only project_id to both.",
    }


def _cad_recovery(settings: Settings, context: dict[str, Any]) -> dict[str, Any]:
    revision = context["revision_id"]
    flags = snapshots.history_flags(settings, context["project_id"])
    recovery = {"scope": "project_local", "revision_id": revision, **flags}
    if flags["can_undo"] or flags["can_redo"]:
        recovery["guidance"] = (
            "For cad.undo use the current revision_id as expected_revision_id"
            + (" and set redo=true." if flags["can_redo"] else ".")
            if revision is not None else "Refresh context before recovery; revision unavailable."
        )
    elif (revision not in (None, "0") or context["cad"].get("last_edit")
          or (context["cae"].get("simulation_run_summary") or {}).get("runs")):
        recovery["guidance"] = (
            "Do not attempt undo or redo here. Solver runs and edit history are not restore points. "
            "For undo, ask for the original workbench project or ask its owner to undo."
        )
    return recovery


def _agent_brief(
    context: dict[str, Any], cad_acceptance: dict[str, Any], package_acceptance: dict[str, Any]
) -> dict[str, Any]:
    cad = context.get("cad") if isinstance(context.get("cad"), dict) else {}
    cae = context.get("cae") if isinstance(context.get("cae"), dict) else {}
    targets = context.get("design_targets") if isinstance(context.get("design_targets"), dict) else {}
    comparison = context.get("target_comparison") if isinstance(context.get("target_comparison"), dict) else {}
    assembly = context.get("assembly") if isinstance(context.get("assembly"), dict) else {}

    failed_count = len(comparison.get("failed_targets") or [])
    unknown_count = len(comparison.get("unknown_targets") or [])
    focus: list[str] = []
    for item in comparison.get("items") or []:
        if item.get("reason_code") == "load_intent_conflict":
            focus.append(item["notes"])
            break
    for state in ("saved", "pending"):
        if f"{state}_multi_load" in context:
            focus.append(f"Inspect matching history for the project-local {state} multi-load check via "
                         "cae_preview_recipe with solver_budget=0 and no draft or imported flag.")
    plan = context["package"].get("inspection_plan")
    if plan:
        focus.append("Inspect the unverified multi-load plan via cae_preview_recipe with "
                     "imported=true and solver_budget=0. " + plan["edit_guidance"]
                     if "next_action" in plan else plan["note"])
    impact = context.get("edit_impact") if isinstance(context.get("edit_impact"), dict) else {}
    if impact.get("stale"):
        focus.append("revalidate downstream evidence against the current geometry")
    elif impact.get("guidance"):
        focus.append(impact["guidance"])
    invalid_joints = [
        c for c in (assembly.get("attention") or [])
        if c.get("geometry_status") == "invalid"
    ]
    if invalid_joints:
        focus.append(
            "fix the refused assembly connection(s): "
            + ", ".join(str(c.get("connection_id")) for c in invalid_joints[:3])
        )
    if cad.get("geometry_evidence_level") in {"none", "metadata"}:
        focus.append("obtain real CAD geometry or live CAD snapshot")
    fresh_step = (
        assembly.get("topology_solid_count")
        and cad.get("status") == "available"
        and any(path.lower().endswith((".step", ".stp")) for path in cad["source_artifacts"])
        and not context["package"]["summary_error"]
        and cad_acceptance["status"] in {"absent", "empty"}
        and package_acceptance["status"] == "absent"
    )
    if fresh_step:
        focus.append(
            "For fit/travel, match solid IDs by location; run read-only cad_validate_targets with explicit "
            "targets (e.g. no_interference, radial_fit_within, clearance_within): starting pose only. "
            "For continuous rotation, repeat with the same ordered targets, expected_acceptance_id set to "
            "the returned acceptance_id and top-level preview_motion (motion_criteria format). "
            "Review travel_clearance for moving vs clearance bodies only; unknown is not a pass."
        )
    # A STEP conversion alone records solver_mesh_status=not_run and sets cae.present.
    artifacts = cae.get("artifact_detection") or {}
    has_analysis = any(artifacts.get(key) for key in (
        "has_cae_setup", "has_mesh", "has_solver_settings", "has_results", "has_fields",
    ))
    if not fresh_step or has_analysis or cae.get("fea_setup_draft") or targets.get("count"):
        if not cae.get("materials") and not cae.get("fea_setup_draft"):
            focus.append("define material and FEA setup")
        if not targets.get("count"):
            focus.append("define design targets")
    if failed_count:
        focus.append("propose CAD/CAE changes for failed targets")
    elif unknown_count and not (impact.get("guidance") and not impact.get("stale")):
        focus.append("resolve unknown target comparisons")
    if not focus:
        focus.append("inspect current evidence and select the next engineering action")

    return {
        "cad_acceptance": cad_acceptance,
        "package_acceptance": package_acceptance,
        "part_summary": _part_summary(context),
        "physics_summary": _physics_summary(cae),
        "target_status_summary": {
            "target_count": targets.get("count") or 0,
            "failed_count": failed_count,
            "unknown_count": unknown_count,
            "summary": comparison.get("summary") or {},
        },
        "next_decision_focus": focus,
    }


def _part_summary(context: dict[str, Any]) -> str:
    project = context.get("project") if isinstance(context.get("project"), dict) else {}
    cad = context.get("cad") if isinstance(context.get("cad"), dict) else {}
    geometry = cad.get("known_geometry") if isinstance(cad.get("known_geometry"), dict) else {}
    assembly = context.get("assembly") if isinstance(context.get("assembly"), dict) else {}
    name = project.get("name") or project.get("id") or "project"
    kind = geometry.get("geometry_kind") or geometry.get("primitive")
    evidence = cad.get("geometry_evidence_level") or "unknown"
    if kind:
        base = f"{name}: {kind} geometry with {evidence} evidence."
    else:
        base = f"{name}: CAD geometry evidence level is {evidence}."
    if assembly.get("present"):
        base += (
            f" Assembly IR: {assembly.get('part_count')} part(s), "
            f"{assembly.get('connection_count')} connection(s)."
        )
    elif solids := assembly.get("topology_solid_count"):
        base += f" Multi-solid topology: {solids} solids; no authored assembly IR. Do not infer parts, mates or motion."
    return base


def _physics_summary(cae: dict[str, Any]) -> str:
    materials = len(cae.get("materials") or [])
    loads = len(cae.get("loads") or [])
    bcs = len(cae.get("boundary_conditions") or [])
    if cae.get("fea_setup_draft"):
        return "FEA setup draft is available for agent interpretation."
    if materials or loads or bcs:
        return f"CAE setup has {materials} material(s), {loads} load(s), and {bcs} boundary condition(s)."
    return "CAE physics setup is not yet explicit."


def _dedupe_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _dedupe_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for action in actions:
        key = str(action.get("id") or action.get("tool_hint") or action.get("label"))
        if key in seen:
            continue
        seen.add(key)
        out.append(action)
    return out


__all__ = ["CLAIM_BOUNDARY", "SCHEMA_VERSION", "build_agent_context"]
