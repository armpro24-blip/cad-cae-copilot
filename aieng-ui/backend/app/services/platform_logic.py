from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from app import aieng_bridge
from app.design_review import read_design_review
from app.package_inspection import enrich_project_result, inspection_plan
from app.providers.build123d_preview import export_face_glb, select_triangulation


def sync_main_symbols() -> None:
    """Refresh globals from app.main before executing legacy-compatible helpers."""
    from app import main as api

    local_helpers = {
        "sync_main_symbols",
        "runtime_status",
        "compact_chat_output",
        "find_patch_json",
        "build_chat_plan",
        "import_aieng_file",
        "validate_aieng_file",
        "convert_asset",
        "recent_logs",
        "package_summary",
        "mcp_check",
        "parse_patch",
        "prepare_patch_execution",
        "execute_chat_step",
        "chat_orchestrator",
        "_resolve_frd_in_package",
        "_extract_frd_field_data",
    }
    updates: dict[str, Any] = {}
    for name, value in vars(api).items():
        if name.startswith("__") and name.endswith("__"):
            continue
        if name in local_helpers:
            is_main_wrapper = (
                callable(value)
                and getattr(value, "__module__", None) == "app.main"
                and getattr(value, "__name__", None) == name
            )
            if is_main_wrapper:
                continue
        updates[name] = value
    globals().update(updates)


def runtime_status(settings: Settings) -> dict[str, Any]:
    return runtime_config_snapshot(settings)


def compact_chat_output(tool: str, result: dict[str, Any]) -> dict[str, Any]:
    if tool == "project.summary":
        return {
            "status": "ok",
            "member_count": result.get("package", {}).get("member_count"),
            "feature_count": result.get("derived", {}).get("feature_graph", {}).get("count"),
            "topology_count": result.get("derived", {}).get("topology", {}).get("count"),
            "validation_ok": result.get("validation", {}).get("report_ok"),
            "viewer_url": result.get("viewer_url"),
        }
    if tool == "aieng.import":
        return {
            "status": result.get("status"),
            "aieng_file": result.get("aieng_file"),
            "topology_backend": result.get("topology_backend"),
            "generated_resources": result.get("generated_resources", []),
            "validation_ok": result.get("validation", {}).get("ok"),
        }
    if tool == "viewer.convert":
        return {
            "status": result.get("status"),
            "asset_format": result.get("asset_format"),
            "viewer_url": result.get("viewer_url"),
        }
    if tool == "aieng.validate":
        return {
            "ok": result.get("ok"),
            "counts": result.get("counts"),
        }
    if tool == "mcp.check":
        guard = result.get("guard", {})
        return {
            "allowed": guard.get("allowed"),
            "mode": guard.get("mode"),
            "warnings": guard.get("warnings"),
            "reasons": guard.get("reasons"),
        }
    if tool == "mcp.parse_patch":
        return {
            "supported_operation_count": result.get("supported_operation_count"),
            "unsupported_operation_count": result.get("unsupported_operation_count"),
            "warnings": result.get("plan", {}).get("warnings", []),
        }
    if tool == "mcp.prepare_execution":
        return {
            "status": result.get("status"),
            "preflight_status": result.get("preflight", {}).get("status"),
            "step_count": len(result.get("preflight", {}).get("steps", [])),
            "warnings": result.get("preflight", {}).get("warnings", []),
            "errors": result.get("preflight", {}).get("errors", []),
        }
    return result


def find_patch_json(explicit_patch: Any, message: str) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(explicit_patch, dict):
        return explicit_patch, None
    if isinstance(explicit_patch, str) and explicit_patch.strip():
        try:
            return json.loads(explicit_patch), None
        except json.JSONDecodeError as exc:
            return None, f"patch_json is not valid JSON: {exc}"
    block_match = re.search(r"```json\\s*(\\{.*?\\})\\s*```", message, flags=re.DOTALL)
    if block_match:
        try:
            return json.loads(block_match.group(1)), None
        except json.JSONDecodeError as exc:
            return None, f"embedded patch JSON is invalid: {exc}"
    return None, None


def build_chat_plan(project: dict[str, Any], message: str, patch_json: dict[str, Any] | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    text = message.lower()
    wants_summary = (
        not message.strip()
        or any(token in text for token in ["summary", "manifest", "feature", "topology", "semantic", "package"])
    )
    wants_import = "aieng" in text or ("import" in text and "step" in text) or ("package" in text and not project.get("aieng_file"))
    wants_convert = any(token in text for token in ["preview", "viewer", "glb", "stl", "convert", "render", "view"])
    wants_validate = any(token in text for token in ["validate", "validation"])
    wants_whitelist = any(token in text for token in ["whitelist", "guard", "safe", "allowed", "policy", "check"])
    wants_patch = patch_json is not None or "patch" in text
    wants_prepare = wants_patch and any(token in text for token in ["prepare", "execute", "apply", "audit", "run", "preflight"])

    steps: list[dict[str, Any]] = []
    if wants_summary:
        steps.append(
            {
                "id": "summary",
                "title": "Refresh project summary",
                "tool": "project.summary",
                "status": "planned",
                "safe": True,
                "reason": "Load the latest package, topology, validation, and viewer state.",
            }
        )
    if wants_import and not project.get("aieng_file"):
        steps.append(
            {
                "id": "import",
                "title": "Import STEP into .aieng",
                "tool": "aieng.import",
                "status": "planned",
                "safe": True,
                "reason": "Create a semantic engineering package from the current STEP source.",
            }
        )
    if wants_convert:
        steps.append(
            {
                "id": "convert",
                "title": "Build web preview asset",
                "tool": "viewer.convert",
                "status": "planned",
                "safe": True,
                "reason": "Generate an inspectable web asset, preferring GLB with fallback when needed.",
            }
        )
    if wants_validate:
        steps.append(
            {
                "id": "validate",
                "title": "Validate current package",
                "tool": "aieng.validate",
                "status": "planned",
                "safe": True,
                "reason": "Run .aieng package validation and collect pass/warn/fail messages.",
            }
        )
    if wants_whitelist or wants_prepare:
        operation = "cad_set_parameter" if wants_patch else "cad_export_step"
        target_feature_id = None
        if patch_json:
            operations = patch_json.get("operations", [])
            if isinstance(operations, list) and operations:
                first = operations[0]
                if isinstance(first, dict):
                    target_feature_id = first.get("target_feature_id") or first.get("feature_id")
        steps.append(
            {
                "id": "mcp-check",
                "title": "Check MCP guardrails",
                "tool": "mcp.check",
                "status": "planned",
                "safe": True,
                "inputs": {
                    "operation": operation,
                    "target_feature_id": target_feature_id,
                    "is_modification": wants_patch,
                },
                "reason": "Inspect whitelist, package context, and protected-region guard behavior.",
            }
        )
    if wants_patch:
        steps.append(
            {
                "id": "parse-patch",
                "title": "Parse patch proposal",
                "tool": "mcp.parse_patch",
                "status": "planned",
                "safe": True,
                "reason": "Validate supported and unsupported patch operations without executing them.",
            }
        )
    if wants_prepare:
        steps.append(
            {
                "id": "prepare-execution",
                "title": "Prepare patch execution",
                "tool": "mcp.prepare_execution",
                "status": "planned",
                "safe": True,
                "reason": "Run a dry-run preflight for auditable execution readiness.",
            }
        )
    if not steps:
        steps.append(
            {
                "id": "summary",
                "title": "Refresh project summary",
                "tool": "project.summary",
                "status": "planned",
                "safe": True,
                "reason": "No explicit action detected, so load the current project state.",
            }
        )
    return steps, {
        "wants_summary": wants_summary,
        "wants_import": wants_import,
        "wants_convert": wants_convert,
        "wants_validate": wants_validate,
        "wants_whitelist": wants_whitelist,
        "wants_patch": wants_patch,
        "wants_prepare": wants_prepare,
    }


def import_aieng_file(settings: Settings, project_id: str) -> dict[str, Any]:
    project = get_project(settings, project_id)
    source = ensure_step_source(settings, project_id, project)
    out_path = project_dir(settings, project_id) / "packages" / f"{source.stem}{AIENG_EXT}"
    runtime_config = resolve_runtime_config(settings)
    import_result = aieng_bridge.import_step_to_aieng(
        source,
        out_path,
        aieng_root=settings.aieng_root,
        overwrite=True,
    )
    enrich_result = aieng_bridge.enrich_imported_package(
        out_path,
        aieng_root=settings.aieng_root,
        topology_backend=runtime_config["topology_backend"],
    )
    validation_result = aieng_bridge.validate_package(out_path, aieng_root=settings.aieng_root)
    project["aieng_file"] = project_relpath(settings, project_id, out_path)
    project["last_validation_ok"] = validation_result.get("ok")
    project["status"] = "validated" if validation_result.get("ok") else "validation_failed"
    validation_error = None if validation_result.get("ok") else "package validation reported failures"
    enrich_warnings = enrich_result.get("warnings") or []
    project["last_error"] = validation_error or (str(enrich_warnings[0]) if enrich_warnings else None)
    save_project(settings, project)
    return {
        "status": import_result["status"],
        "aieng_file": project["aieng_file"],
        "package_size": enrich_result.get("package_size", import_result.get("package_size")),
        "topology_backend": enrich_result.get("topology_backend"),
        "generated_resources": enrich_result.get("generated_resources", []),
        "warnings": enrich_result.get("warnings", []),
        "validation": validation_result,
    }


def summarize_validation_failures(result: dict[str, Any]) -> dict[str, Any]:
    """Group a validation report's failures by the artifact that produced them.

    `ok: false` plus 117 undifferentiated messages is not an actionable answer.
    Measured on eight real packages, the failures cluster hard by member —
    `simulation/cae_mapping.json` (36), `manifest.json` (23), … — so naming the
    members and counting them is the difference between "something is wrong" and
    "these six artifacts do not match their schemas".
    """
    failures = [
        message
        for message in (result.get("messages") or [])
        if isinstance(message, dict) and "fail" in str(message.get("level", "")).lower()
    ]
    by_member: dict[str, dict[str, Any]] = {}
    for message in failures:
        text = str(message.get("text") or "")
        member = _failure_group(text)
        entry = by_member.setdefault(member, {"member": member, "failures": 0, "first": text[:200]})
        entry["failures"] += 1
    return {
        "failure_count": len(failures),
        "failing_artifacts": sorted(
            by_member.values(), key=lambda e: (-int(e["failures"]), str(e["member"]))
        ),
    }


#: A package member path, wherever it appears in a message.
_MEMBER_TOKEN = re.compile(r"[\w./-]+\.(?:json|yaml|yml|step|stl|glb|py|md|inp|frd)\b")


def _failure_group(text: str) -> str:
    """The artifact a failure is about, or the rule family when it is not one.

    Schema failures lead with the member (`manifest.json schema error at $: …`),
    but the rule checks do not: `required resource geometry/x.json missing`
    carries the member mid-sentence, and `units are missing or incomplete` names
    no member at all. Bucketing all of those as "other" would hide exactly the
    ones a reader most needs named, so look for a member anywhere first and fall
    back to the rule's leading word (`units`, `feature`, `topology`, `CAE`)
    rather than to a single opaque pile.
    """
    match = _MEMBER_TOKEN.search(text)
    if match:
        return match.group(0)
    head = text.split(" ", 1)[0].strip()
    return head or "other"


def validate_aieng_file(settings: Settings, project_id: str) -> dict[str, Any]:
    project = get_project(settings, project_id)
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        raise HTTPException(status_code=400, detail=".aieng package not found")
    result = aieng_bridge.validate_package(package_path, aieng_root=settings.aieng_root)
    project["last_validation_ok"] = result.get("ok")
    # Deliberately NOT touching `status` or `last_error`.
    #
    # Format conformance and "is there a viewable model" are different axes, and
    # conflating them made a read-only re-validation destructive: measured, every
    # one of eight real agent-built packages fails this validation (writer/schema
    # drift, #513), so calling this tool turned a `viewer_ready_glb` project into
    # `validation_failed` — which the sidebar renders as "Needs attention" — while
    # fixing nothing. The verdict belongs in `last_validation_ok`, where a caller
    # can read it, not in the lifecycle field the UI trusts.
    #
    # `status: "validated"` was also the wrong word regardless: this repo's own
    # honesty tests list "validated" among the claim-advancing terms a status may
    # not assert. Schema conformance is not engineering validation.
    save_project(settings, project)
    return {**result, "validation_summary": summarize_validation_failures(result)}


def _step_to_stl_via_build123d(step_path: Path, stl_path: Path) -> dict[str, Any]:
    """Read a STEP file with build123d and export it to STL.

    Handles both pre-0.9 and 0.9+ build123d APIs so the fallback works across
    installed versions. Returns a dict shaped like the provider response so
    ``convert_asset`` can consume it uniformly.
    """
    try:
        import build123d as b123d
    except Exception as exc:
        return {"status": "unavailable", "code": "build123d_missing", "message": f"build123d not installed: {exc}"}

    try:
        # build123d 0.9+ moved import_step to a module-level free function.
        fn = getattr(b123d, "import_step", None)
        if fn is None:
            # Pre-0.9: class method on Shape
            fn = getattr(getattr(b123d, "Shape", None), "import_step", None)
        if fn is None:
            return {"status": "error", "code": "import_step_missing", "message": "build123d has no import_step API"}
        shape = fn(str(step_path))

        stl_path.parent.mkdir(parents=True, exist_ok=True)

        select_triangulation(shape)
        # STL export: prefer module-level free function (0.9+), fall back to instance method.
        export_fn = getattr(b123d, "export_stl", None)
        if export_fn is not None:
            export_fn(shape, str(stl_path))
        else:
            method = getattr(shape, "export_stl", None)
            if method is not None:
                method(str(stl_path))
            else:
                return {"status": "error", "code": "export_stl_missing", "message": "build123d has no export_stl API"}

        return {
            "status": "ok",
            "provider": "build123d",
            "object_count": 1,
            "stl_path": str(stl_path),
            "glb_path": export_face_glb(shape, stl_path.with_suffix(".glb")),
        }
    except Exception as exc:
        return {"status": "error", "code": "build123d_step_export_failed", "message": f"{type(exc).__name__}: {exc}"}


def _publish_package_preview_asset(
    settings: Settings,
    project_id: str,
    project: dict[str, Any],
    metadata_path: Path | None = None,
) -> dict[str, Any] | None:
    """Publish an embedded package preview to the viewer directory if present."""
    import zipfile

    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        return None

    candidates = (
        ("geometry/preview.glb", "glb"),
        ("preview.glb", "glb"),
        ("viewer/model.glb", "glb"),
        ("geometry/preview.stl", "stl"),
        ("preview.stl", "stl"),
        ("viewer/model.stl", "stl"),
    )
    try:
        with zipfile.ZipFile(package_path, "r") as archive:
            names = set(archive.namelist())
            selected = next(((member, fmt) for member, fmt in candidates if member in names), None)
            if selected is None:
                return None
            member, asset_format = selected
            data = archive.read(member)
    except Exception as exc:
        return {
            "status": "error",
            "asset_path": None,
            "asset_format": None,
            "viewer_url": None,
            "message": f"Failed to read embedded preview asset: {type(exc).__name__}: {exc}",
        }

    viewer_root = project_dir(settings, project_id) / "viewer"
    viewer_root.mkdir(parents=True, exist_ok=True)
    asset_path = viewer_root / f"model.{asset_format}"
    asset_path.write_bytes(data)
    rel_asset = project_relpath(settings, project_id, asset_path)

    source_step = resolve_project_path(settings, project_id, project.get("source_step"))
    preview_info = {
        "source_step": project_relpath(settings, project_id, source_step) if source_step and source_step.exists() else None,
        "selected_asset": rel_asset,
        "selected_format": asset_format,
        "preview": {
            "status": "ok",
            "provider": "package_preview",
            "member": member,
            "package": project_relpath(settings, project_id, package_path),
        },
        "glb_attempt": None,
    }
    if metadata_path is not None:
        write_json(metadata_path, preview_info)

    project["web_asset"] = rel_asset
    project["web_asset_format"] = asset_format
    project["preview_info"] = preview_info
    project["status"] = f"viewer_ready_{asset_format}"
    project["last_error"] = None
    save_project(settings, project)
    return {
        "status": "ok",
        "asset_path": rel_asset,
        "asset_format": asset_format,
        "viewer_url": f"/assets/projects/{project_id}/{rel_asset}",
        "preview_info": preview_info,
        "source": "package_preview",
    }


def convert_asset(settings: Settings, project_id: str) -> dict[str, Any]:
    project = get_project(settings, project_id)
    viewer_root = project_dir(settings, project_id) / "viewer"
    stl_path = viewer_root / "model.stl"
    glb_path = viewer_root / "model.glb"
    metadata_path = viewer_root / "preview.json"

    embedded_preview = _publish_package_preview_asset(settings, project_id, project, metadata_path)
    if embedded_preview is not None:
        return embedded_preview

    source = ensure_step_source(settings, project_id, project)

    _, _, provider = resolve_provider_bundle(settings)
    preview_result = provider.export_step_preview_to_stl(step_path=source, stl_path=stl_path)
    preview_status = str(preview_result.get("status") or "error")

    # Fallback to build123d/OCP when the CAD provider is unavailable (e.g. FreeCAD
    # is not installed). build123d can read STEP and export STL directly.
    if preview_status == "unavailable":
        fallback = _step_to_stl_via_build123d(source, stl_path)
        if fallback.get("status") == "ok" and stl_path.exists():
            preview_result = fallback
            preview_status = "ok"
        else:
            preview_result = fallback
            preview_status = str(fallback.get("status") or "unavailable")

    if preview_status != "ok" or not stl_path.exists():
        failure_status = "unavailable" if preview_status == "unavailable" else "error"
        preview_info = {
            "source_step": project_relpath(settings, project_id, source),
            "selected_asset": None,
            "selected_format": None,
            "preview": preview_result,
            "glb_attempt": None,
        }
        write_json(metadata_path, preview_info)
        project["web_asset"] = None
        project["web_asset_format"] = None
        project["preview_info"] = preview_info
        project["status"] = "preview_unavailable" if failure_status == "unavailable" else "preview_failed"
        project["last_error"] = str(preview_result.get("message") or "preview generation failed")
        save_project(settings, project)
        return {
            "status": failure_status,
            "asset_path": None,
            "asset_format": None,
            "viewer_url": None,
            "preview_info": preview_info,
            "message": project["last_error"],
        }
    if preview_result.get("glb_path"):
        glb_attempt = {"ok": True, "glb_path": str(glb_path), "glb_size": glb_path.stat().st_size}
    else:
        glb_attempt = convert_stl_to_glb(stl_path, glb_path)

    if glb_attempt.get("ok"):
        asset_path = glb_path
        asset_format = "glb"
    else:
        asset_path = stl_path
        asset_format = "stl"

    preview_info = {
        "source_step": project_relpath(settings, project_id, source),
        "selected_asset": project_relpath(settings, project_id, asset_path),
        "selected_format": asset_format,
        "preview": preview_result,
        "glb_attempt": glb_attempt,
    }
    write_json(metadata_path, preview_info)

    project["web_asset"] = project_relpath(settings, project_id, asset_path)
    project["web_asset_format"] = asset_format
    project["preview_info"] = preview_info
    project["status"] = f"viewer_ready_{asset_format}"
    project["last_error"] = None if asset_format == "glb" else glb_attempt.get("error")
    save_project(settings, project)
    return {
        "status": "ok",
        "asset_path": project["web_asset"],
        "asset_format": asset_format,
        "viewer_url": f"/assets/projects/{project_id}/{project['web_asset']}",
        "preview_info": preview_info,
    }


def recent_logs(settings: Settings, project_id: str, limit: int = 8) -> list[dict[str, Any]]:
    logs_root = project_dir(settings, project_id) / "logs"
    items: list[dict[str, Any]] = []
    log_entries = [(path.stat(), path) for path in logs_root.glob("*.json")]
    for stat_result, path in sorted(log_entries, key=lambda item: item[0].st_mtime, reverse=True)[:limit]:
        items.append(
            {
                "name": path.name,
                "path": project_relpath(settings, project_id, path),
                "url": f"/assets/projects/{project_id}/{project_relpath(settings, project_id, path)}",
                "size": stat_result.st_size,
                "updated_at": datetime.fromtimestamp(stat_result.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return items


def _file_exists_and_size(path: Path | None) -> tuple[bool, int | None]:
    if path is None:
        return False, None
    try:
        stat_result = path.stat()
    except OSError:
        return False, None
    return True, stat_result.st_size


def package_summary(settings: Settings, project_id: str) -> dict[str, Any]:
    project = get_project(settings, project_id)
    source_path = resolve_project_path(settings, project_id, project.get("source_step"))
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    viewer_path = resolve_project_path(settings, project_id, project.get("web_asset"))
    viewer_metadata_path = project_dir(settings, project_id) / "viewer" / "preview.json"
    source_exists, source_size = _file_exists_and_size(source_path)
    package_exists, package_size = _file_exists_and_size(package_path)
    viewer_exists, viewer_size = _file_exists_and_size(viewer_path)

    summary: dict[str, Any] = {
        "project": project,
        "files": {
            "source_step": {
                "path": project.get("source_step"),
                "exists": source_exists,
                "size": source_size,
            },
            "aieng_file": {
                "path": project.get("aieng_file"),
                "exists": package_exists,
                "size": package_size,
            },
            "web_asset": {
                "path": project.get("web_asset"),
                "exists": viewer_exists,
                "size": viewer_size,
            },
        },
        "viewer": {
            "asset_format": project.get("web_asset_format"),
            "asset_path": project.get("web_asset"),
            "asset_exists": viewer_exists,
            "metadata": read_json(viewer_metadata_path, None),
        },
        "viewer_url": f"/assets/projects/{project_id}/{project['web_asset']}" if project.get("web_asset") else None,
        "package": {
            "path": project.get("aieng_file"),
            "member_count": 0,
        },
        "members": [],
        "manifest": None,
        "feature_graph": None,
        "topology": None,
        "interfaces": None,
        "constraints": None,
        "task_spec": None,
        "external_tool_requirements": None,
        "claim_map": None,
        "evidence_index": None,
        "tool_trace": None,
        "completeness_report": None,
        "evidence_report": None,
        "cae": {
            "present": False,
            "constraints_count": 0,
            "constraint_types": {},
            "materials_count": 0,
            "boundary_conditions_count": 0,
            "loads_count": 0,
            "evidence_count": 0,
            "result_evidence_count": 0,
            "results_available": False,
            "available_fields": [],
            "simulation_targets": [],
            "protected_regions": [],
            "materials": [],
            "boundary_conditions": [],
            "loads": [],
            "evidence": [],
            "mapping": None,
            "solver_status": {},
            "solver_fields": [],
        },
        "validation": {
            "report_ok": None,
            "messages": [],
            "counts": {},
            "status": None,
        },
        "ai_summary": None,
        "derived": {},
        "summary_error": None,
        "summary_mode": "none",
        "integration": runtime_status(settings),
        "recent_logs": recent_logs(settings, project_id),
    }
    if package_path and package_exists:
        try:
            _, _, provider = resolve_provider_bundle(settings)
            result = provider.package_summary_snapshot(package_path=package_path)
            if isinstance(result, dict) and result.get("status") == "unavailable":
                if result.get("operation") != "package_summary_snapshot" or result.get("code") not in {
                    "build123d_preview_provider_minimal", "no_cad_provider",
                }:
                    raise RuntimeError(str(result.get("message") or "package summary unavailable"))
            else:
                summary["members"] = result.get("members", [])
                summary["package"]["member_count"] = result.get("member_count", 0)
                summary["manifest"] = result.get("manifest")
                summary["feature_graph"] = result.get("feature_graph")
                summary["topology"] = result.get("topology")
                summary["interfaces"] = result.get("interfaces")
                summary["constraints"] = result.get("constraints")
                summary["task_spec"] = result.get("task_spec")
                summary["external_tool_requirements"] = result.get("external_tool_requirements")
                summary["claim_map"] = result.get("claim_map")
                summary["evidence_index"] = result.get("evidence_index")
                summary["tool_trace"] = result.get("tool_trace")
                summary["completeness_report"] = result.get("completeness_report")
                summary["evidence_report"] = result.get("evidence_report")
                summary["cae"] = result.get("cae") or summarize_cae_payload(
                    package_members=result.get("members"),
                    # Without this, `metrics_parsed` is always None in bridge mode —
                    # a state defined and then never computed on one of its paths.
                    computed_metrics=result.get("computed_metrics"),
                    constraints=result.get("constraints"),
                    parsed_materials=result.get("parsed_materials"),
                    parsed_boundary_conditions=result.get("parsed_boundary_conditions"),
                    parsed_loads=result.get("parsed_loads"),
                    cae_mapping=result.get("cae_mapping"),
                    evidence_index=result.get("evidence_index"),
                    validation_status=result.get("validation_status"),
                )
                summary["validation"] = {
                    "report_ok": result.get("validation_report", {}).get("ok"),
                    "messages": result.get("validation_report", {}).get("messages", []),
                    "counts": result.get("validation_report", {}).get("counts", {}),
                    "status": result.get("validation_status"),
                }
                summary["ai_summary"] = result.get("ai_summary")
                summary["derived"] = result.get("derived", {})
                summary["summary_mode"] = "bridge"
        except Exception as exc:
            summary["summary_error"] = f"{type(exc).__name__}: {exc}"
        if summary["summary_mode"] != "bridge":
            try:
                fallback = package_summary_fallback(package_path)
            except Exception as fallback_exc:
                summary["validation"] = {
                    "report_ok": None,
                    "messages": [
                        {
                            "level": "WARN",
                            "text": "Archive inspection failed; no validation performed.",
                        },
                        {"level": "WARN", "text": f"{type(fallback_exc).__name__}: {fallback_exc}"},
                    ],
                    "counts": {"WARN": 2},
                    "status": "degraded",
                }
                archive_error = f"{type(fallback_exc).__name__}: {fallback_exc}"
                summary["summary_mode"] = "error_fallback"
            else:
                archive_error = fallback["manifest_error"]
                summary["members"] = fallback["members"]
                summary["package"]["member_count"] = fallback["member_count"]
                summary["manifest"] = fallback["manifest"]
                summary["feature_graph"] = fallback["feature_graph"]
                summary["topology"] = fallback["topology"]
                summary["interfaces"] = fallback["interfaces"]
                summary["constraints"] = fallback["constraints"]
                summary["task_spec"] = fallback["task_spec"]
                summary["external_tool_requirements"] = fallback["external_tool_requirements"]
                summary["claim_map"] = fallback["claim_map"]
                summary["evidence_index"] = fallback["evidence_index"]
                summary["tool_trace"] = fallback["tool_trace"]
                summary["completeness_report"] = fallback["completeness_report"]
                summary["evidence_report"] = fallback["evidence_report"]
                summary["cae"] = fallback["cae"]
                summary["ai_summary"] = fallback["ai_summary"]
                summary["derived"] = fallback["derived"]
                summary["validation"] = {
                    "report_ok": None,
                    "messages": [
                        {
                            "level": "WARN",
                            "text": (
                                "Provider summary unavailable; limited ZIP inspection only. "
                                "No validation was performed during this inspection. "
                                "For current status, run aieng_validate and check validation_ok."
                            ),
                        },
                        *[
                            {"level": "WARN", "text": f"{member_name} missing"}
                            for member_name in fallback["warnings"]
                        ],
                    ],
                    "counts": {"WARN": len(fallback["warnings"]) + 1},
                    "status": "degraded",
                }
                summary["summary_mode"] = "zip_fallback"
            if archive_error:
                provider_error = summary["summary_error"]
                summary["summary_error"] = (
                    f"{provider_error} | fallback failed: {archive_error}" if provider_error else archive_error
                )
        if plan := inspection_plan(package_path, summary["members"], project_id):
            summary["package"]["inspection_plan"] = plan

    _cae = summary.get("cae")
    if isinstance(_cae, dict):
        # Default metadata for every selectable CAE result field. These are
        # overridden by real FRD extrema when a result file is present.
        _field_defaults: dict[str, dict[str, Any]] = {
            "von_mises": {"min_value": 0.0, "max_value": 250.0, "unit": "MPa"},
            "stress": {"min_value": 0.0, "max_value": 250.0, "unit": "MPa"},
            "sxx": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "syy": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "szz": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "sxy": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "sxz": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "syz": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "s1": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "s2": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "s3": {"min_value": -250.0, "max_value": 250.0, "unit": "MPa"},
            "tresca": {"min_value": 0.0, "max_value": 250.0, "unit": "MPa"},
            "max_shear": {"min_value": 0.0, "max_value": 250.0, "unit": "MPa"},
            "disp_magnitude": {"min_value": 0.0, "max_value": 5.0, "unit": "mm"},
            "displacement": {"min_value": 0.0, "max_value": 5.0, "unit": "mm"},
            "ux": {"min_value": -5.0, "max_value": 5.0, "unit": "mm"},
            "uy": {"min_value": -5.0, "max_value": 5.0, "unit": "mm"},
            "uz": {"min_value": -5.0, "max_value": 5.0, "unit": "mm"},
            "safety_factor": {"min_value": 0.0, "max_value": 10.0, "unit": ""},
        }
        # Legacy aliases share the same FRD data as their canonical names.
        # Keep them in defaults for fallback metadata, but only extract each
        # physical field once to avoid redundant FRD parsing.
        _FIELD_NAME_ALIASES: dict[str, str] = {
            "stress": "von_mises",
            "displacement": "disp_magnitude",
        }

        def _canonical_field_name(name: str) -> str:
            return _FIELD_NAME_ALIASES.get(name, name)

        _SELECTABLE_FIELD_NAMES: tuple[str, ...] = tuple(
            name for name in _field_defaults if name not in _FIELD_NAME_ALIASES
        )

        # Check whether a real FRD exists so solver_fields can advertise the
        # correct format upfront.
        review = displacement = None
        if package_path and package_path.exists():
            review, displacement, _ = read_design_review(package_path, settings.aieng_root)
        if review is not None:
            summary["design_review"] = review
            if displacement is None:
                _cae.update(results_available=False, available_fields=[], solver_fields=[])
                return summary

        _available_fields = list(_cae.get("available_fields") or [])
        _real_field_cache: dict[str, dict[str, Any]] = {}
        _has_frd = displacement is not None
        if displacement is not None:
            # Saved reviews advertise only the verified field; do not reparse
            # a potentially large result once per catalog entry.
            _available_fields = ["disp_magnitude"]
            _real_field_cache["disp_magnitude"] = displacement
        elif package_path and package_path.exists() and _resolve_frd_in_package(package_path):
            _has_frd = True
            try:
                with zipfile.ZipFile(package_path) as zf:
                    _frd_raw = zf.read(str(_resolve_frd_in_package(package_path)))
            except (KeyError, zipfile.BadZipFile):
                _frd_raw = b""
            for candidate in _SELECTABLE_FIELD_NAMES:
                try:
                    real_field = _frd_field_arrays(package_path, candidate, settings.aieng_root, None, _frd_raw)
                except Exception:
                    real_field = None
                if real_field is not None:
                    _real_field_cache[candidate] = real_field
                    if candidate not in _available_fields:
                        _available_fields.append(candidate)
        _cae["available_fields"] = _available_fields
        if _has_frd:
            _cae["present"] = True
            _cae["results_available"] = True

        _solver_fields: list[dict[str, Any]] = []
        for f in _available_fields:
            _meta = _field_defaults.get(f, {"min_value": 0.0, "max_value": 1.0, "unit": ""})
            _field_entry: dict[str, Any] = {
                "field_name": f,
                "descriptor_url": f"/api/projects/{project_id}/fields/{f}",
                **_meta,
                "format": "vertex_json" if _has_frd else "vertex_synthetic",
                "available": True,
            }
            # If FRD is present, try to fetch real extrema so the frontend
            # legend is accurate before the first descriptor fetch. Aliases
            # reuse the canonical field's cached extraction.
            if _has_frd:
                try:
                    canonical = _canonical_field_name(f)
                    _real = _real_field_cache.get(canonical)
                    if _real is None and package_path and package_path.exists():
                        _real = _extract_frd_field_data(package_path, canonical, settings.aieng_root)
                        if _real is not None:
                            _real_field_cache[canonical] = _real
                    if _real is not None:
                        _field_entry["min_value"] = _real["min_value"]
                        _field_entry["max_value"] = _real["max_value"]
                        _field_entry["unit"] = _real["unit"]
                except Exception:
                    pass
            _solver_fields.append(_field_entry)
        _cae["solver_fields"] = _solver_fields
        if package_path and package_path.exists():
            _artifact_detection = _detect_cae_artifacts(settings, package_path)
            if _artifact_detection is not None:
                _cae["artifact_detection"] = _artifact_detection
            _result_summary = _generate_cae_result_summary(settings, package_path)
            if _result_summary is not None:
                enrich_project_result(settings, project_id, package_path, _result_summary)
                if "revalidation_status" in _result_summary:
                    summary["validation"]["revalidation_status"] = _result_summary["revalidation_status"]
                _cae["result_summary"] = _result_summary
            _preprocessing_summary = _generate_cae_preprocessing_summary(settings, package_path)
            if _preprocessing_summary is not None:
                _cae["preprocessing_summary"] = _preprocessing_summary
            _simulation_run_summary = _generate_cae_simulation_run_summary(settings, package_path)
            if _simulation_run_summary is not None:
                _cae["simulation_run_summary"] = _simulation_run_summary

    return summary


def mcp_check(settings: Settings, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    project = get_project(settings, project_id)
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    _, _, provider = resolve_provider_bundle(settings)
    result = provider.check_mcp_operation(
        package_path=str(package_path) if package_path and package_path.exists() else None,
        payload=payload,
        whitelisted_tools=TOOLS_ALLOWED,
    )
    result["project_id"] = project_id
    result["package_path"] = project.get("aieng_file")
    return result


def parse_patch(settings: Settings, payload: dict[str, Any]) -> dict[str, Any]:
    _, _, provider = resolve_provider_bundle(settings)
    return provider.parse_patch_proposal(patch_json=payload.get("patch_json") or {})


def prepare_patch_execution(settings: Settings, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    project = get_project(settings, project_id)
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    _, _, provider = resolve_provider_bundle(settings)
    result = provider.prepare_patch_preflight(
        package_path=str(package_path) if package_path and package_path.exists() else None,
        payload=payload,
    )
    result["project_id"] = project_id
    return result


def execute_chat_step(
    settings: Settings,
    project_id: str,
    step: dict[str, Any],
    patch_json: dict[str, Any] | None,
) -> dict[str, Any]:
    tool = step["tool"]
    if tool == "project.summary":
        return package_summary(settings, project_id)
    if tool == "aieng.import":
        return import_aieng_file(settings, project_id)
    if tool == "viewer.convert":
        return convert_asset(settings, project_id)
    if tool == "aieng.validate":
        return validate_aieng_file(settings, project_id)
    if tool == "mcp.check":
        return mcp_check(settings, project_id, step.get("inputs", {}))
    if tool == "mcp.parse_patch":
        return parse_patch(settings, {"patch_json": patch_json or {}})
    if tool == "mcp.prepare_execution":
        return prepare_patch_execution(settings, project_id, {"patch_json": patch_json or {}})
    return {"status": "unsupported"}


def chat_orchestrator(settings: Settings, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    project = get_project(settings, project_id)
    message = str(payload.get("message") or "").strip()
    execute = bool(payload.get("execute", False))
    patch_json, patch_error = find_patch_json(payload.get("patch_json"), message)
    plan, intent = build_chat_plan(project, message, patch_json)
    errors: list[str] = []

    if patch_error:
        errors.append(patch_error)

    if execute and not patch_error:
        for step in plan:
            try:
                output = execute_chat_step(settings, project_id, step, patch_json)
                step["output"] = compact_chat_output(step["tool"], output)
                step["status"] = "done"
            except Exception as exc:
                step["status"] = "failed"
                step["error"] = f"{type(exc).__name__}: {exc}"
                errors.append(step["error"])
                break

    executed_steps = [step for step in plan if step.get("status") == "done"]
    if execute and not errors:
        reply = f"Executed {len(executed_steps)} safe step(s) and refreshed the project state."
    elif execute and errors:
        reply = f"Stopped after {len(executed_steps)} safe step(s) because a later step failed."
    else:
        reply = f"Built a guarded plan with {len(plan)} step(s)."

    audit_payload = {
        "kind": "chat",
        "project_id": project_id,
        "message": message,
        "intent": intent,
        "execute": execute,
        "patch_json": patch_json,
        "plan": plan,
        "errors": errors,
        "created_at": now_iso(),
    }
    audit_meta = write_audit_log(settings, project_id, "chat", audit_payload)
    project["last_chat_audit"] = audit_meta["audit_path"]
    save_project(settings, project)
    return {
        "reply": reply,
        "intent": intent,
        "plan": plan,
        "executed": execute,
        "errors": errors,
        "audit_id": audit_meta["audit_id"],
        "audit_log_url": audit_meta["audit_url"],
        "patch_json": patch_json,
    }


def _resolve_frd_in_package(package_path: Path) -> str | None:
    """Return only a usable member for extraction and package summaries."""
    return _field_frd_source(package_path)[0]


def _field_frd_source(package_path: Path) -> tuple[str | None, str | None]:
    """Distinguish absent FRD data from a broken in-package metrics link."""
    metrics = "results/computed_metrics.json"
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            names = zf.namelist()
            doc = json.loads(zf.read(metrics)) if metrics in names else {}
    except (FileNotFoundError, zipfile.BadZipFile):
        return None, None
    except ValueError:
        return None, "Cannot read computed metrics to verify FRD provenance."

    candidates = [name for name in names if name.endswith("/outputs/result.frd")]
    source = doc.get("metrics_source") if isinstance(doc, dict) else None
    source = source if isinstance(source, dict) else {}
    files = source.get("source_files") or []
    if not isinstance(files, list) or not all(isinstance(path, str) for path in files):
        return None, "Invalid computed metrics source_files."
    # Older exports recorded absolute solver temp files, not package links.
    frds = {path for path in files if path.lower().endswith(".frd")}
    linked = {path for path in frds if path.startswith("simulation/runs/")}
    run_id = source.get("run_id")
    if run_id and (frds or not files or source.get("tool") == "frd_parser_v1"):
        linked.add(f"simulation/runs/{run_id}/outputs/result.frd")
    if not linked:
        return max(candidates, default=None), None
    if len(linked) != 1:
        return None, "Computed metrics reference conflicting FRD members."
    member = linked.pop()
    if candidates.count(member) != 1:
        return None, "The FRD referenced by computed metrics is missing or duplicated."
    return member, None


def _resolve_material_yield(package_path: Path) -> float | None:
    """Best-effort material yield strength (MPa) for the safety-factor field.

    Reads the CAE setup material: an explicit ``yield_strength_mpa`` / ``yield_mpa``
    wins; otherwise the material name is looked up against the known-materials table.
    Returns None if it cannot be determined (the field is then reported unavailable).
    """
    import yaml

    from ..post_processing import _lookup_yield_strength

    setup: dict[str, Any] | None = None
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            for member in ("simulation/setup.yaml", "simulation/setup.yml", "cae/setup.yaml"):
                try:
                    setup = yaml.safe_load(zf.read(member).decode("utf-8"))
                    break
                except KeyError:
                    continue
                except Exception:
                    continue
    except Exception:
        return None
    if not isinstance(setup, dict):
        return None

    # Find a material name + optional explicit yield.
    name: str | None = setup.get("material_name")
    mat_obj: Any = None
    materials = setup.get("materials")
    if isinstance(materials, dict) and materials:
        first_name, first_obj = next(iter(materials.items()))
        name = name or str(first_name)
        mat_obj = first_obj
    elif isinstance(setup.get("material"), dict):
        mat_obj = setup["material"]
        name = name or mat_obj.get("name")

    if isinstance(mat_obj, dict):
        for key in ("yield_strength_mpa", "yield_mpa", "yield_strength"):
            val = mat_obj.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                return float(val)

    return _lookup_yield_strength(name) if name else None


def _frd_step_index_from_load_case_id(load_case_id: str | None, max_steps: int) -> int:
    """Map a load-case id to a 0-based FRD step index.

    Supports conventions like ``load_case_001`` (→ 0), ``mode_1`` (→ 0),
    ``mode_01`` (→ 0), and ``buckling_001`` (→ 0).  Unknown or missing ids
    default to step 0.  Out-of-range indices are clamped to the last step.
    """
    if not load_case_id:
        return 0
    match = re.search(r"(\d+)\s*$", load_case_id)
    if not match:
        return 0
    try:
        index = int(match.group(1)) - 1
    except ValueError:
        return 0
    if max_steps <= 0:
        return 0
    return max(0, min(index, max_steps - 1))


class FrdFieldNotInStep(LookupError):
    """The requested load case / FRD step exists but carries no such field."""


def _extract_frd_field_data(
    package_path: Path,
    field_name: str,
    aieng_root: Path,
    load_case_id: str | None = None,
) -> dict[str, Any] | None:
    """Extract per-node scalar values and coordinates from an FRD inside a package.

    Args:
        package_path: Path to the .aieng package.
        field_name: CAE field name to extract.
        aieng_root: Root of the aieng repository checkout.
        load_case_id: Optional load-case / mode identifier used to select the
            corresponding FRD step. Defaults to the first step.

    Returns a dict with ``values``, ``node_coords``, ``min_value``,
    ``max_value``, ``unit``, ``warnings`` — or ``None`` if no usable FRD.
    """
    frd_entry = _resolve_frd_in_package(package_path)
    if frd_entry is None:
        return None

    # Extract FRD to temp file for parsing
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            frd_bytes = zf.read(str(frd_entry))
    except (KeyError, zipfile.BadZipFile):
        return None

    return _extract_frd_bytes(package_path, field_name, aieng_root, load_case_id, frd_bytes)


#: The last parsed result: ``(sha256 of the FRD, steps)``. Keyed by content, so
#: a new or edited result is never answered from an old one.
_last_frd: tuple[bytes, list[dict[str, Any]]] | None = None


def _frd_steps(frd_bytes: bytes) -> list[dict[str, Any]]:
    """The FRD's steps, each ``{block name: node arrays}``, parsed once per content.

    A block has ``ids`` (ascending, only nodes with coordinates), ``coords``,
    ``columns`` (six stresses or three displacements) and ``present``, which is
    false where the file has no number.
    """
    global _last_frd
    import numpy as np

    from aieng.simulation.field_derivation import stress_tensor_from_frd
    from aieng.simulation.field_region_extractor import _extract_node_coords_from_frd
    from aieng.simulation.frd_result_extractor import _parse_frd_text, _read_frd_text, _step_groups

    digest = hashlib.sha256(frd_bytes).digest()
    cached = _last_frd
    if cached is not None and cached[0] == digest:
        return cached[1]

    with tempfile.NamedTemporaryFile(mode="wb", suffix=".frd", delete=False) as fh:
        fh.write(frd_bytes)
        temp_frd = Path(fh.name)
    try:
        groups = _step_groups(_parse_frd_text(_read_frd_text(temp_frd)))
        coords = _extract_node_coords_from_frd(temp_frd)
    finally:
        try:
            temp_frd.unlink(missing_ok=True)
        except OSError:
            pass

    def _block(name: str, field: dict[str, Any]) -> dict[str, Any]:
        rows: dict[int, Any] = {}
        components = field.get("components") or []
        # By component NAME: ccx writes SXY,SYZ,SZX, and reading the last two
        # positionally as Sxz,Syz corrupts the principals.
        axes = [components.index(c) if c in components else None for c in ("D1", "D2", "D3")]
        for nid, vals in field["node_data"].items():
            if nid not in coords:
                continue
            row = (
                [vals[i] if i is not None and i < len(vals) else None for i in axes]
                if name == "DISP" else stress_tensor_from_frd(components, vals)
            )
            if row is not None:
                rows[nid] = row
        ids = sorted(rows)
        columns = np.array([rows[i] for i in ids], dtype=object).reshape(len(ids), -1)
        present = columns != None  # noqa: E711 - elementwise
        return {
            "ids": ids,
            "coords": np.array([coords[i] for i in ids], dtype=float),
            "columns": np.where(present, columns, np.nan).astype(float),
            "present": present,
        }

    steps = [
        {name: _block(name, field) for name, field in group["fields"].items() if name in ("S", "STRESS", "DISP")}
        for group in groups
    ] if coords else []
    _last_frd = (digest, steps)
    return steps


def _extract_frd_bytes(
    package_path: Path, field_name: str, aieng_root: Path, load_case_id: str | None, frd_bytes: bytes
) -> dict[str, Any] | None:
    field = _frd_field_arrays(package_path, field_name, aieng_root, load_case_id, frd_bytes)
    if field is None:
        return None
    return {key: value.tolist() if hasattr(value, "tolist") else value for key, value in field.items()}


def _frd_field_arrays(
    package_path: Path, field_name: str, aieng_root: Path, load_case_id: str | None, frd_bytes: bytes
) -> dict[str, Any] | None:
    """:func:`_extract_frd_bytes` before its node arrays become lists."""
    injected = False
    try:
        aieng_src = aieng_root / "src"
        if str(aieng_src) not in sys.path:
            sys.path.insert(0, str(aieng_src))
            injected = True

        from aieng.simulation.field_derivation import (
            FIELD_CATALOG,
            canonical_field_name,
            derive_node_values,
        )

        # Steps as the FRD declares them (100C headers): a step is not the n-th
        # block of one field. Counting stress blocks served step 2's stress for
        # a request for step 1 whenever step 1 wrote displacements only.
        steps = _frd_steps(frd_bytes)

        warnings: list[str] = []

        name = canonical_field_name(field_name)
        meta = FIELD_CATALOG.get(name)
        if meta is None:
            warnings.append(f"Field '{field_name}' is not supported for FRD extraction.")
            return None
        unit = meta["unit"]

        def _field_of(step: dict[str, Any]) -> dict[str, Any] | None:
            if meta["source"] == "stress":
                # CalculiX names the stress field "STRESS"; some exports use "S".
                return step.get("S") or step.get("STRESS")
            return step.get("DISP")

        n_steps = max(len(steps), 1)
        step_index = _frd_step_index_from_load_case_id(load_case_id, n_steps)
        # The id is clamped / defaulted so the viewer still gets a field, but the
        # response echoes the REQUESTED id — so say when the step shown is not
        # the one asked for, instead of serving another step under its name.
        if load_case_id:
            if not re.search(r"(\d+)\s*$", load_case_id):
                warnings.append(
                    f"Load case {load_case_id!r} names no step number; showing FRD step 1."
                )
            else:
                requested = _frd_step_index_from_load_case_id(load_case_id, 10**9)
                if requested != step_index:
                    warnings.append(
                        f"Load case {load_case_id!r} asks for FRD step {requested + 1}, "
                        f"but the result has {n_steps}; showing step {step_index + 1}."
                    )

        block_name = "STRESS" if meta["source"] == "stress" else "DISP"
        if load_case_id:
            selected = _field_of(steps[step_index]) if step_index < len(steps) else None
            if selected is None:
                # Asked for this step: serving another step's field under its
                # name is the asked-a-got-b this endpoint used to do.
                raise FrdFieldNotInStep(
                    f"FRD step {step_index + 1} (load case {load_case_id!r}) has no "
                    f"{block_name} block; '{field_name}' cannot be shown for it."
                )
        else:
            selected = next((f for f in map(_field_of, steps) if f is not None), None)
            if selected is None:
                warnings.append(f"{block_name} field not found in FRD.")
                return None

        yield_strength: float | None = None
        if name == "safety_factor":
            yield_strength = _resolve_material_yield(package_path)
            if yield_strength is None:
                warnings.append(
                    "Material yield strength unknown — safety-factor field unavailable."
                )
                return None

        # One displacement axis needs only its own number; the rest need the row.
        axis = {"ux": 0, "uy": 1, "uz": 2}.get(name)
        present = selected["present"]
        keep = present.all(axis=1) if axis is None else present[:, axis]
        columns = selected["columns"][keep]
        node_values, defined = derive_node_values(name, columns, yield_strength=yield_strength)
        value_list = node_values[defined].tolist()
        if not value_list:
            warnings.append(f"No valid '{field_name}' values could be extracted from FRD.")
            return None

        min_val = min(value_list)
        max_val = max(value_list)

        result: dict[str, Any] = {
            "values": node_values[defined],
            "node_coords": selected["coords"][keep][defined],
            "min_value": min_val,
            "max_value": max_val,
            "unit": unit,
            "warnings": warnings,
        }
        if meta["source"] == "displacement":
            columns[~present[keep].all(axis=1)] = 0.0
            result["vectors"] = columns[defined]
        return result
    except FrdFieldNotInStep:
        raise
    except Exception:
        return None
    finally:
        if injected:
            try:
                sys.path.remove(str(aieng_src))
            except ValueError:
                pass
