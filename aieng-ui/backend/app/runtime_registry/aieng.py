"""aieng runtime tool registrations.

Extracted from runtime_tool_registry.py to keep domain logic focused.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException
from filelock import FileLock

from ..beside_original import is_users_file
from ..legacy_app_symbols import sync_main_symbols
from ..logging_utils import log_exception
from ..runtime_tool_schemas import MAX_BODY_PAIRS
from .cad import STEP_EDIT_HINT

LOGGER = logging.getLogger("app.app_factory")
_MAX_RECEIVE_BYTES = 512 * 1024**2
_MAX_RECEIVE_MEMBERS = 10_000


def _validate_body_map(mapping: Any) -> None:
    if not isinstance(mapping, dict) or mapping.keys() != {"reference_sha256", "delivered_sha256", "pairs"}:
        raise HTTPException(422, "body_map requires only reference_sha256, delivered_sha256 and pairs")
    for key in ("reference_sha256", "delivered_sha256"):
        if not isinstance(mapping[key], str) or not re.fullmatch("[a-f0-9]{64}", mapping[key]):
            raise HTTPException(422, f"Use the face_query sha256 for {key}")
    pairs = mapping["pairs"]
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= MAX_BODY_PAIRS:
        raise HTTPException(422, f"body_map requires 1 to {MAX_BODY_PAIRS} pairs")
    for pair in pairs:
        if (not isinstance(pair, dict) or pair.keys() != {"reference", "delivered"}
                or not all(isinstance(v, str) and re.fullmatch("body_[0-9]{3}", v) for v in pair.values())):
            raise HTTPException(422, "Each pair requires only reference and delivered face_query body IDs")


def _copy_valid_package(source: Path, destination: Path, *, hash_package: bool = False) -> str | None:
    digest = hashlib.sha256() if hash_package else None
    with source.open("rb") as src:
        # Exclusive creation protects originals even if another writer races the project lock.
        dst = destination.open("xb")
        try:
            with dst:
                while chunk := src.read(1024 * 1024):
                    if dst.tell() + len(chunk) > _MAX_RECEIVE_BYTES:
                        raise ValueError("Package exceeds 512 MiB")
                    dst.write(chunk)
                    if digest is not None:
                        digest.update(chunk)
            _validate_received_package(destination)
            return digest.hexdigest() if digest is not None else None
        except Exception as exc:
            destination.unlink()
            raise ValueError(f"Cannot receive .aieng package: {exc}") from exc


def _validate_received_package(path: Path) -> None:
    import json
    import stat
    from zipfile import ZipFile

    from ..project_io import _is_safe_artifact_path
    from aieng.validate import Level, validate_package

    with ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > _MAX_RECEIVE_MEMBERS or sum(m.file_size for m in members) > _MAX_RECEIVE_BYTES:
            raise ValueError("Package exceeds 10,000 entries or 512 MiB expanded")
        seen = set()
        for info in members:
            name = info.filename.removesuffix("/")
            if (info.filename != info.orig_filename or ":" in name or not _is_safe_artifact_path(name)
                    or stat.S_ISLNK(info.external_attr >> 16) or name.casefold() in seen):
                raise ValueError("Unsafe or duplicate package member")
            seen.add(name.casefold())
        if archive.testzip() is not None:
            raise ValueError("Corrupt package member")
        # Core treats JSON null like an absent parse result without recording a failure.
        if not isinstance(json.loads(archive.read("manifest.json")), dict):
            raise ValueError("Expected a manifest.json object")
    report = validate_package(path)
    if not report.ok:
        failure = next(m for m in report.messages if m.level is Level.FAIL)
        raise ValueError(failure.render()[:300])


def _convergence_scope(analysis: dict[str, Any]) -> dict[str, Any] | None:
    """Whether the report's convergence study describes the current geometry.

    Same comparison the report's HTML applies: `current` when the study's
    revision equals the design's, `stale` when it differs, `unknown` when the
    study records none. The design's revision is 0 when the package records no
    geometry edit — the convention every revision reader here shares (see
    `cae_result_summary._package_geometry_revision`): each edit writes
    `state/revalidation_status.json`, so its absence IS "no edit recorded".
    """
    convergence = analysis.get("convergence")
    if not isinstance(convergence, dict):
        return None
    study = convergence.get("geometry_revision")
    current = analysis.get("current_revision")
    if not isinstance(study, int):
        status = "unknown"
    else:
        status = "current" if study == current else "stale"
    return {"study_revision": study, "current_revision": current, "status": status}


def _has_occ_faces(package_path: str) -> bool:
    from ..package_inspection import read_package_json

    with ZipFile(package_path) as archive:
        return _contains_occ_faces(read_package_json(archive, "geometry/topology_map.json"))


def _contains_occ_faces(topology: Any) -> bool:
    if not isinstance(topology, dict):
        return False
    metadata = topology.get("metadata")
    entities = topology.get("entities")
    # OCC can emit a synthetic root solid even when no faces were parsed.
    return (
        isinstance(metadata, dict)
        and metadata.get("extraction_backend") == "occ"
        and metadata.get("real_step_parsing") is True
        and isinstance(entities, list)
        and any(isinstance(e, dict) and e.get("type") == "face" and e.get("id") for e in entities)
    )


def _step_import_summary(package: Path) -> dict[str, Any] | None:
    from ..package_inspection import read_package_json
    from ..step_import_summary import imported_summary

    try:
        with ZipFile(package) as archive:
            topology = read_package_json(archive, "geometry/topology_map.json")
            if not _contains_occ_faces(topology):
                return None
            # A partial set of boxes can understate the assembly's extent.
            boxes = [e.get("bounding_box") for e in topology["entities"] if e.get("type") == "solid"]
            if not boxes:
                return None
            for box in boxes:
                if (not isinstance(box, list) or len(box) != 6
                        or not all(math.isfinite(v) for v in box)
                        or any(box[i] > box[i + 3] for i in range(3))):
                    return None
            summary = imported_summary(package, archive.read("geometry/source.step"), topology=topology)
            return summary if all(math.isfinite(v) for v in summary["size_mm"]) else None
    except Exception:  # Optional evidence must not invalidate a completed import.
        LOGGER.warning("Could not summarize imported STEP", exc_info=True)
        return None


_FACE_FIELDS = (
    "id", "body_id", "surface_type", "bounding_box", "area", "normal", "center",
    "radius", "axis", "axis_point", "cylinder_facing", "sweep_radians",
)


def _import_warnings(archive: ZipFile) -> dict:
    source, normalized = "geometry/source.step", "geometry/normalized.step"
    names = archive.namelist()
    for member in (source, normalized):
        if names.count(member) > 1:
            raise HTTPException(422, f"Ambiguous duplicate member: {member}")
    # Edited builds may retain the import as construction input.
    if source not in names or normalized not in names or any(
        name in names for name in ("geometry/generated.step", "geometry/source.py", "geometry/shape_ir.json")
    ):
        return {}
    left, right = archive.getinfo(source), archive.getinfo(normalized)
    if left.file_size == right.file_size and left.CRC == right.CRC:
        # Matching ZIP metadata isn't proof of equality. Don't cache either STEP.
        with archive.open(left) as a, archive.open(right) as b:
            while chunk := a.read(1024 * 1024):
                if chunk != b.read(len(chunk)):
                    break
            else:
                return {}
    return {"warnings": [
        "source.step and normalized.step differ in bytes, not necessarily geometry. "
        "Import topology uses normalized.step. Measure both independently with face_query.step_member "
        "(source and normalized). If measurements conflict, withhold project-level acceptance pending clarification."
    ]}


def _stored_faces(package: Path) -> tuple[dict, list]:
    from ..model_identity import model_snapshot
    from ..package_inspection import PackageReadCache

    try:
        with PackageReadCache(package) as reader:
            identity, topology = model_snapshot(reader)
            identity.update(_import_warnings(reader._archive))
    except (ValueError, BadZipFile, OSError, RuntimeError) as exc:
        raise HTTPException(422, "Invalid package topology or revision") from exc
    entities = topology.get("entities")
    if not isinstance(entities, list):
        raise HTTPException(422, "Missing or invalid entities in geometry/topology_map.json")
    metadata = topology.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    return {
        **identity,
        "provenance": {key: metadata.get(key) for key in ("extraction_backend", "extraction_mode", "real_step_parsing")},
    }, entities


def _inspect_faces(settings: Any, project_id: str, query: Any) -> dict[str, Any]:
    from ..project_io import require_project_package

    fields = {"step_member", "surface_type", "body_id", "offset", "limit", "measure_lands"}
    if not isinstance(query, dict) or query.keys() - fields:
        raise HTTPException(422, f"face_query must be an object with only {', '.join(sorted(fields))}")
    if "measure_lands" in query and ("step_member" not in query or type(query["measure_lands"]) is not bool):
        raise HTTPException(422, "face_query.measure_lands must be boolean and requires step_member")
    land_faces = {} if query.get("measure_lands") else None
    if "step_member" in query and query["step_member"] not in ("source", "normalized", "generated"):
        raise HTTPException(422, "face_query.step_member must be source, normalized or generated")
    for key in ("surface_type", "body_id"):
        if key in query and (not isinstance(query[key], str) or not query[key].strip()):
            raise HTTPException(422, f"face_query.{key} must be a nonempty string")
    offset = query.get("offset", 0)
    limit = query.get("limit", 50)
    if type(offset) is not int or offset < 0:
        raise HTTPException(422, "face_query.offset must be a nonnegative integer")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise HTTPException(422, "face_query.limit must be an integer from 1 to 100")

    package = require_project_package(settings, project_id)
    if "step_member" in query:
        try:
            from .step_pair import measure_lands, read_step_faces
        except ImportError as exc:
            raise HTTPException(422, "STEP inspection requires the backend CAD extra (OCP)") from exc
        try:
            with TemporaryDirectory() as tmp:
                snapshot = Path(tmp) / "snapshot.aieng"
                _copy_valid_package(package, snapshot)
                info, entities = read_step_faces(snapshot, query["step_member"], land_faces)
                if query["step_member"] != "generated":
                    with ZipFile(snapshot) as archive:
                        info.update(_import_warnings(archive))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(422, "Cannot read package or measure OCC STEP faces") from exc
    else:
        info, entities = _stored_faces(package)

    faces = []
    total = unknown = 0
    for entity in entities:
        if not isinstance(entity, dict) or entity.get("type") != "face":
            continue
        if "body_id" in query and entity.get("body_id") != query["body_id"]:
            continue
        surface = entity.get("surface_type")
        if not isinstance(surface, str) or surface.strip().lower() in ("", "unknown"):
            unknown += 1
        if "surface_type" in query and surface != query["surface_type"]:
            continue
        if offset <= total < offset + limit:
            faces.append({key: entity[key] for key in _FACE_FIELDS if key in entity})
        total += 1
    if land_faces is not None:
        try:
            measure_lands(faces, land_faces)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(422, "Cannot measure STEP lands") from exc
        info["scope"] += (
            " Lands: full circular inner rims (one or more circular edges) on returned planes only; minimum in-plane "
            "gap to any other boundary on that face, not wall thickness or fit."
        )
    return {
        **info,
        "unknown_surface_count": unknown,
        "total": total,
        "next_offset": offset + limit if offset + limit < total else None,
        "faces": faces,
    }


def register_aieng_tools(rt: Any, active_settings: Any, app_context: Any, _schema: Any) -> dict[str, Any]:
    """Register aieng runtime tools."""
    sync_main_symbols(globals())
    _delete_project_everywhere = app_context.delete_project_everywhere
    _load_project_feature_parameters = app_context.load_project_feature_parameters

    from ..part_table import readable_summary

    def _tool_inspect_package(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        pid = inp.get("project_id")
        target = inp.get("compare_step_to")
        if "compare_step_to" in inp:
            if _ctx.get("project_id"):
                raise HTTPException(403, "Cannot compare projects in a single-project context")
            if inp.keys() - {"project_id", "compare_step_to"}:
                raise HTTPException(422, "Cannot combine compare_step_to with other options")
            required = {"project_id", "reference_member"}
            optional = {"delivered_member", "body_map"}
            if not isinstance(target, dict) or not required <= target.keys() <= required | optional:
                raise HTTPException(422, "compare_step_to requires project_id and reference_member; "
                                         "delivered_member and body_map are optional")
            if "body_map" in target:
                _validate_body_map(target["body_map"])
            other = target["project_id"]
            if not all(isinstance(p, str) and p for p in (pid, other)):
                raise HTTPException(422, "compare_step_to requires both project IDs")
            for key in ("reference_member", "delivered_member"):
                if key in target and target[key] not in ("source", "generated"):
                    raise HTTPException(422, f"{key} must be source or generated")
            if pid == other and target.get("delivered_member") in (None, target["reference_member"]):
                raise HTTPException(422, "Same project requires explicit, distinct reference_member and delivered_member")
        if not pid:
            raise ValueError(
                "project_id is required for aieng.inspect_package. With import permission, "
                "use aieng.create_project then aieng.convert with project_id and sourcePath (.aieng)."
            )
        from ..project_io import require_project_package

        if "include_static_setup" in inp:
            if "stress_peak_run" not in inp:
                raise HTTPException(422, "include_static_setup requires stress_peak_run")
            if not isinstance(inp["include_static_setup"], bool):
                raise HTTPException(422, "include_static_setup must be boolean")
        if "stress_peak_run" in inp and inp.keys() - {"project_id", "stress_peak_run", "include_static_setup"}:
            raise HTTPException(422, "Cannot combine stress_peak_run with other options")
        if "compare_step_pair" in inp:
            if inp["compare_step_pair"] is not True:
                raise HTTPException(422, "compare_step_pair must be true or omitted")
            if "face_query" in inp or "displacement_peak_run" in inp:
                raise HTTPException(422, "Cannot combine compare_step_pair with face_query or displacement_peak_run")
        if "compare_step_pair" in inp or target:
            package = require_project_package(active_settings, pid)
            delivery = None
            if target and target["project_id"] != pid:
                delivery = require_project_package(active_settings, target["project_id"])
            try:
                from .step_pair import compare_step_pair, compare_step_to
            except ImportError as exc:
                raise HTTPException(422, "STEP comparison requires the backend CAD extra (OCP)") from exc
            try:
                with TemporaryDirectory() as tmp:
                    snapshot = Path(tmp) / "snapshot.aieng"
                    _copy_valid_package(package, snapshot)
                    if target:
                        candidate = snapshot
                        if delivery is not None:
                            candidate = Path(tmp) / "delivery.aieng"
                            _copy_valid_package(delivery, candidate)
                        return compare_step_to(snapshot, pid, target["reference_member"], candidate,
                                               target["project_id"], target.get("body_map"),
                                               delivered_member=target.get("delivered_member", "source"))
                    return compare_step_pair(snapshot)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except Exception as exc:
                raise HTTPException(422, "Cannot read package or compute OCC STEP differences") from exc

        if "displacement_peak_run" in inp or "stress_peak_run" in inp:
            from aieng.simulation.displacement_peak import archived_displacement_peak, archived_stress_peak

            if "face_query" in inp:
                raise HTTPException(422, "Choose displacement_peak_run or face_query, not both")
            package = require_project_package(active_settings, pid)
            try:
                if "stress_peak_run" in inp:
                    return archived_stress_peak(
                        package, inp["stress_peak_run"], include_static_setup=inp.get("include_static_setup", False)
                    )
                return archived_displacement_peak(package, inp["displacement_peak_run"])
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except (BadZipFile, OSError, RuntimeError, OverflowError) as exc:
                raise HTTPException(422, "Cannot read archived peak evidence") from exc
        if "face_query" in inp:
            return _inspect_faces(active_settings, pid, inp["face_query"])
        summary = readable_summary(package_summary(active_settings, pid))
        from ..cad_acceptance import MEMBER, inspect_acceptance

        if MEMBER in summary.get("members", []):
            summary["cad_acceptance"] = inspect_acceptance(require_project_package(active_settings, pid))
        from ..cae_load_cases import PACKAGE_MEMBER

        if PACKAGE_MEMBER in summary.get("members", []):
            from ..agent_context import packaged_load_requirements

            try:
                with ZipFile(require_project_package(active_settings, pid)) as archive:
                    cases = packaged_load_requirements(archive)
                summary = {"load_case_requirements": cases, **summary}
            except (BadZipFile, OSError, RuntimeError, ValueError, TypeError, KeyError):
                summary.setdefault("warnings", []).append("Cannot verify packaged load requirements.")
        results = summary.get("manifest")
        for key in ("resources", "results"):
            results = results.get(key) if isinstance(results, dict) else None
        if not isinstance(results, dict) or "step_load_cases" not in results:
            return summary

        from ..engineering_report import read_case_summary

        screen = read_case_summary(require_project_package(active_settings, pid))
        if screen is None:
            return summary
        # Keep independent loads and run links, not per-run observations and hashes.
        screen["cases"] = {
            name: {k: case[k] for k in ("run_id", "reused_from", "simultaneous_loads") if k in case}
            for name, case in screen["cases"].items()
        }
        if screen["status"] != "ok":
            screen.update(whole_part={}, regions=[])
        return {"step_load_cases": screen, **summary}

    def _tool_agent_context(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import agent_context
        from ..viewing import last_viewed

        if pid := inp.get("project_id"):
            return agent_context.build_agent_context(active_settings, str(pid))
        viewed = last_viewed(active_settings)
        if viewed is None:
            return {"status": "error", "code": "no_project_on_screen",
                    "message": "No project was opened in the workbench yet. Pass a project_id from aieng.list_projects."}
        return {**agent_context.build_agent_context(active_settings, viewed["project_id"]), "on_screen": viewed}

    def _tool_refresh_semantics(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        pid = inp.get("project_id")
        if not pid:
            raise ValueError("project_id is required for aieng.refresh_semantics")
        return validate_aieng_file(active_settings, pid)

    def _tool_generate_preview(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        pid = inp.get("project_id")
        if not pid:
            return {"status": "error", "code": "missing_project_id",
                    "message": "project_id is required."}
        # convert_asset first publishes embedded package previews (GLB/STL), then
        # falls back to STEP conversion when the package has no viewer asset.
        try:
            return convert_asset(active_settings, pid)
        except HTTPException as exc:
            # The exact detail `ensure_step_source` raises. A substring test
            # would also swallow some future 400 that merely mentions STEP and
            # report it as "no geometry", which is a different, wrong answer.
            if exc.status_code == 400 and str(exc.detail) == "STEP source not found":
                # This tool is the documented fix for "the viewer shows
                # nothing", and the most common cause of that is a project with
                # no geometry yet — so the most likely call gets the least
                # useful answer unless it says what to do.
                return {
                    "status": "error",
                    "code": "no_geometry",
                    "message": (
                        "This project has no geometry to preview yet. Build some "
                        "with cad.execute_build123d, or import a STEP file with "
                        "aieng.convert, then call this again."
                    ),
                }
            raise

    def _read_package_audit_entries(
        project_id: str, limit: int
    ) -> tuple[list[dict[str, Any]], bool]:
        """The package's own `audit_log.jsonl`, newest last. `(entries, present)`.

        `present` distinguishes "this package records no audit log" from "the
        log is there and empty" — different facts, and the caller cannot tell
        them apart from an empty list.
        """
        import json as _json
        import zipfile as _zipfile

        try:
            project = get_project(active_settings, project_id)
            pkg = resolve_project_path(
                active_settings, project_id, project.get("aieng_file")
            )
        except Exception:  # noqa: BLE001 - an unknown project has no audit log
            return [], False
        if pkg is None or not pkg.exists():
            return [], False

        try:
            with _zipfile.ZipFile(pkg, "r") as zf:
                if "audit_log.jsonl" not in zf.namelist():
                    return [], False
                raw = zf.read("audit_log.jsonl").decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - an unreadable package is not an action list
            log_exception(
                LOGGER,
                "Could not read the package audit log.",
                subsystem="aieng.read_audit_log",
                context={"project_id": project_id},
            )
            return [], False

        entries: list[dict[str, Any]] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = _json.loads(line)
            except ValueError:
                # A malformed line is reported, not dropped: silently skipping
                # it would under-report the history this tool exists to show.
                entries.append({"unparsed_line": line[:500]})
                continue
            entries.append(entry if isinstance(entry, dict) else {"entry": entry})
        return entries[-limit:], True

    def _tool_read_audit_log(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Recent recorded actions on this project.

        Three things were wrong with this tool, all measured across the 50
        projects on disk:

        1. It read `<project_dir>/logs/*.json` — files written by the in-app
           chat and agent-autopilot layer that the MCP-first cutover (#17, #8)
           DELETED. The 6 projects that have any are pre-cutover leftovers
           (`agent_autopilot_*.json`, `chat_*.json`); every project built through
           today's path returns nothing. The reader outlived its writer.
        2. The package's `audit_log.jsonl` — the location AGENTS.md documents as
           the "append-only action history", and the one `cad.edit_parameter`
           actually appends to — was read by nothing at all.
        3. The schema declares a `limit` (default 50) that the body never read,
           so every call returned `recent_logs`' own default of 8.

        Coverage is stated rather than implied: only `cad.edit_parameter` writes
        entries today, so an absent or empty log means "no parametric edit was
        recorded", NOT "nothing happened". Reporting `[]` for that is how a
        reader concludes a project has no history.
        """
        pid = inp.get("project_id")
        if not pid:
            return {
                "status": "error",
                "code": "missing_project_id",
                "message": "project_id is required for aieng.read_audit_log.",
            }
        try:
            limit = int(inp.get("limit", 50))
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(limit, 500))

        entries, present = _read_package_audit_entries(str(pid), limit)
        legacy = recent_logs(active_settings, pid)
        return {
            "project_id": pid,
            "audit_log_present": present,
            "entries": entries,
            "entry_count": len(entries),
            "limit": limit,
            # Kept under its historical key so existing readers keep working,
            # and named for what it is: file metadata from a removed subsystem.
            "recent_logs": legacy,
            "legacy_log_file_count": len(legacy),
            "coverage": (
                "Entries come from the package's audit_log.jsonl. Only "
                "cad.edit_parameter appends to it today, so an absent or empty "
                "log means no parametric edit was recorded — not that nothing "
                "happened. Geometry and solver history are traceable through "
                "state/revalidation_status.json, "
                "simulation/runs/*/deck_provenance.json, "
                "simulation/runs/*/solver_run.json and cae.compare_runs. "
                "`recent_logs` lists leftover files from the removed in-app "
                "chat / autopilot layer, not current actions."
            ),
        }

    def _tool_open_workbench(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """The MCP server opens the workbench itself; a REST caller already has this backend."""
        return {"status": "error", "code": "mcp_only",
                "message": "aieng.open_workbench runs in the MCP server. This backend serves the workbench at /app/."}

    def _tool_recent_activity(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Recent CAD build/activity events for a project (#227).

        Headless build feedback: a CLI/IDE agent sees build progress + iteration
        errors without the web viewer's SSE connection. Reads the backend's
        bounded in-memory ring buffer (current process; live, not persisted).
        """
        from .. import agent_activity

        pid = inp.get("project_id")
        try:
            limit = int(inp.get("limit", 50))
        except (TypeError, ValueError):
            limit = 50
        raw_since = inp.get("since_ts")
        try:
            since_ts = float(raw_since) if raw_since is not None else None
        except (TypeError, ValueError):
            since_ts = None
        events = agent_activity.recent(pid, limit=limit, since_ts=since_ts)
        latest_ts = events[-1].get("ts") if events else since_ts
        return {
            "project_id": pid,
            "events": events,
            "count": len(events),
            "latest_ts": latest_ts,  # pass back as since_ts to poll for newer events
            "note": (
                "Recent in-memory build/activity events from the current backend "
                "process (bounded ring buffer) — live feedback, not a persisted history."
            ),
        }

    def _tool_refresh_cae_summary(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")

        if not package_path and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path = str(pkg)

        if not package_path:
            return {
                "status": "error",
                "code": "missing_cae_summary_package_path",
                "message": (
                    "No package path provided and no project_id could be resolved. "
                    "Pass packagePath or a project_id with an .aieng file."
                ),
            }

        if not _Path(package_path).exists():
            return {
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path}",
            }

        overwrite = bool(inp.get("overwrite", True))
        result = aieng_bridge.refresh_cae_result_summary(
            package_path,
            aieng_root=active_settings.aieng_root,
            overwrite=overwrite,
        )

        if result.get("status") == "ok":
            try:
                _pkg = _Path(package_path)
                _written = [a["path"] for a in result.get("artifacts", [])]
                _evidence = [
                    a["path"] for a in result.get("artifacts", [])
                    if a.get("kind") in ("cae_result_summary", "evidence_index", "field")
                ]
                _append_audit_event_to_package(
                    _pkg,
                    _build_audit_event(
                        tool="postprocess.refresh_cae_summary",
                        event_type="cae_summary_refreshed",
                        status="completed",
                        artifacts_written=_written,
                        evidence_created=_evidence,
                        state_changes={},
                        geometry_revision=None,
                        revalidation_status=None,
                    ),
                )
            except Exception:
                log_exception(
                    LOGGER,
                    "Failed to write computed-metrics audit artifact.",
                    subsystem="app_factory.audit.computed_metrics",
                    context={"project_id": project_id},
                )

        return result

    def _tool_generate_computed_metrics(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import computed_metrics as _cm
        from pathlib import Path as _Path

        project_id: str | None = inp.get("project_id")
        input_path: str | None = inp.get("inputPath") or inp.get("input_path")

        if not project_id:
            return {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
        if not input_path:
            return {"status": "error", "code": "missing_input_path", "message": "inputPath is required."}

        p = _Path(input_path)
        if not p.exists():
            return {"status": "error", "code": "file_not_found", "message": f"Input file not found: {input_path}"}

        text = p.read_text(encoding="utf-8")
        fmt = "csv" if input_path.lower().endswith(".csv") else "json"
        payload: dict[str, Any] = {"format": fmt, "text": text}
        if inp.get("loadCaseId"):
            payload["load_case_id"] = inp["loadCaseId"]
        if inp.get("software"):
            payload["software"] = inp["software"]

        try:
            result = _cm.save_computed_metrics(active_settings, project_id, payload)
        except Exception as exc:
            return {"status": "error", "code": "save_failed", "message": str(exc)}

        return {**result, "status": "ok"}

    # These three raised `ValueError` at a missing argument. The rule (#528) is
    # that a tool ANSWERS a wrong input rather than raising at it, and the
    # dispatch boundary only converts `HTTPException` — a `ValueError` reaches
    # the caller as `code: "tool_exception"`, indistinguishable from a crash.
    #
    # They escaped the sweep in `test_tools_refuse_rather_than_raise.py` only
    # because it selects tools whose SCHEMA requires `project_id`, and these had
    # no schema at all. A missing parameter contract bought exemption from the
    # rule as well as invisibility to the agent.
    def _tool_aieng_validate(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "aieng.validate",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "aieng.validate",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        try:
            result = aieng_bridge.validate_package(
                package_path,
                aieng_root=active_settings.aieng_root,
            )
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "aieng.validate",
                "status": "error",
                "code": "validation_failed",
                "message": str(exc),
            }

        return {
            "ok": True,
            "tool": "aieng.validate",
            "status": "completed",
            "package_path": str(package_path),
            "validation_ok": result.get("ok"),
            "messages": result.get("messages", []),
            "counts": result.get("counts", {}),
        }

    def _tool_aieng_convert(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        try:
            with ExitStack() as stack:
                return _convert(inp, stack)
        except (BadZipFile, OSError, ValueError) as exc:
            return {"ok": False, "tool": "aieng.convert", "status": "error",
                    "code": "conversion_failed", "message": str(exc)}

    def _fresh_project(pid: str, stack: ExitStack | None = None) -> tuple[Path, dict[str, Any]]:
        folder = project_dir(active_settings, pid)
        if folder.resolve() != active_settings.projects_root.resolve() / pid:
            raise ValueError("Invalid project directory")
        metadata = folder / "metadata.json"
        lock = folder / "selection.json.lock"
        if (not metadata.is_file() or metadata.is_symlink() or metadata.stat().st_nlink != 1
                or lock.is_symlink() or (lock.exists() and lock.stat().st_nlink != 1)):
            raise ValueError("Invalid or missing project metadata or lock")
        if stack is not None:
            stack.enter_context(FileLock(str(lock), timeout=30))
        project = get_project(active_settings, pid)
        if (project["id"] != pid or project["status"] != "empty"
                or any(project.get(key) for key in ("source_step", "aieng_file", "web_asset"))):
            raise ValueError("Receive into a fresh project created with aieng_create_project")
        for entry in folder.iterdir():
            if entry in (metadata, lock):
                continue
            if (entry.name not in {"packages", "source", "viewer", "logs"}
                    or entry.resolve() != folder.resolve() / entry.name
                    or not entry.is_dir() or any(entry.iterdir())):
                raise ValueError("Project is not empty; use aieng_create_project first")
        return folder, project

    def _receive_package(inp: dict[str, Any], source: Path) -> dict[str, Any]:
        pid = inp.get("project_id")
        if not isinstance(pid, str) or not pid:
            raise ValueError("Receiving a .aieng package requires the ID of an empty project")
        if inp.get("overwrite", False) is not False or any(
            key in inp for key in ("outPath", "out_path", "converterId", "converter_id")
        ):
            raise ValueError("Package receipt cannot use overwrite, outPath or converterId")
        if not source.is_absolute() or source.drive.startswith("\\\\") or not source.is_file():
            raise ValueError("Provide an absolute local .aieng file path")

        with ExitStack() as stack:
            folder, project = _fresh_project(pid, stack)
            destination = folder / "packages" / f"{source.stem}.aieng"
            package_sha256 = _copy_valid_package(source, destination, hash_package=True)
            relative = project_relpath(active_settings, pid, destination)
            project.update(aieng_file=relative, status="converted")
            save_project(active_settings, project)
            if get_project(active_settings, pid).get("aieng_file") != relative:
                raise ValueError("Project did not retain the received package")
        return {
            "ok": True, "tool": "aieng.convert", "status": "completed",
            "source_type": "aieng", "out_path": str(destination), "package_sha256": package_sha256,
            "cad_recovery": {"scope": "project_local", "can_undo": False, "can_redo": False},
            "message": (
                "Copied unchanged. Package structure validation passed at import only for the "
                "exact archive bytes identified by package_sha256. Warnings may remain; "
                "this is not engineering approval. "
                "Undo and redo history and sidecars stay with the sender. "
                "For prior edits, request the original workbench project. An embedded source STEP "
                "does not establish the previous revision. Inspect with aieng_inspect_package "
                "before editing. No code ran and no approvals were granted."
            ),
        }

    def _convert(inp: dict[str, Any], stack: ExitStack) -> dict[str, Any]:
        from .. import aieng_bridge, cad_import
        from ..model_identity import model_identity
        from pathlib import Path as _Path

        source_path_str: str | None = inp.get("sourcePath") or inp.get("source_path")
        out_path_str: str | None = inp.get("outPath") or inp.get("out_path")
        project_id: str | None = inp.get("project_id")
        converter_id: str | None = inp.get("converterId") or inp.get("converter_id")
        overwrite: bool = bool(inp.get("overwrite", False))
        runtime_mode: str = inp.get("runtimeMode") or inp.get("runtime_mode") or "auto"
        model_id: str | None = inp.get("modelId") or inp.get("model_id")
        execute_shape_ir: bool = bool(inp.get("executeShapeIr", inp.get("execute_shape_ir", True)))

        pair = "secondStepPath" in inp
        if pair and (not isinstance(project_id, str) or not project_id
                     or inp.keys() != {"project_id", "sourcePath", "secondStepPath"}):
            raise ValueError("Use only project_id, sourcePath and secondStepPath for a STEP pair")

        new_revision = inp.get("newRevision", False)
        if not isinstance(new_revision, bool):
            raise ValueError("newRevision must be a boolean")
        if new_revision:
            if not isinstance(project_id, str) or not project_id:
                raise ValueError("newRevision requires project_id")
            source_path_str = inp.get("sourcePath")
            if not isinstance(source_path_str, str) or _Path(source_path_str).suffix.lower() not in {
                    ".step", ".stp", *cad_import.READABLE}:
                raise ValueError("newRevision requires an explicit STEP, IGES, BREP or FreeCAD sourcePath")
            if inp.get("overwrite", False) is not False or any(
                key in inp for key in ("outPath", "out_path", "converterId", "converter_id")
            ):
                raise ValueError("newRevision cannot use overwrite, outPath or converterId")
            # Check existence before creating any project directories or lock files.
            get_project(active_settings, project_id)

        if pair:
            # Preflight without creating a lock file, then recheck under lock after parsing.
            _fresh_project(project_id)
            paths = []
            for key in ("sourcePath", "secondStepPath"):
                path = Path(inp[key]) if isinstance(inp[key], str) else Path()
                if (not path.is_absolute() or path.drive.startswith("\\\\")
                        or path.suffix.lower() not in {".step", ".stp"}
                        or path.resolve().drive.startswith("\\\\") or not path.is_file()):
                    raise ValueError(f"{key} must be an absolute local STEP/STP file")
                paths.append(path)
            if paths[0].samefile(paths[1]):
                raise ValueError("Provide two different STEP files")
            from ..step_pair_import import combine_step_pair

            combined = combine_step_pair(*paths)
            _fresh_project(project_id, stack)
            stage = stack.enter_context(TemporaryDirectory())
            source = Path(stage) / "combined.step"
            source.write_bytes(combined)
            source_path_str = str(source)
            execute_shape_ir = False

        # Resolve source_path from project.source_step if not provided
        if not source_path_str and project_id:
            proj = get_project(active_settings, project_id)
            src = resolve_project_path(active_settings, project_id, proj.get("source_step"))
            if src is not None and src.exists():
                source_path_str = str(src)

        if not source_path_str:
            return {
                "ok": False,
                "tool": "aieng.convert",
                "status": "error",
                "code": "missing_source_path",
                "message": "No source path provided and no project source_step could be resolved.",
            }

        source_path = _Path(source_path_str)
        if source_path.suffix.lower() == ".aieng":
            return _receive_package(inp, source_path)
        if not source_path.exists():
            return {
                "ok": False,
                "tool": "aieng.convert",
                "status": "error",
                "code": "source_not_found",
                "message": f"Source file not found: {source_path_str}",
            }

        original_file = str(source_path.resolve()) if is_users_file(active_settings, source_path) else None
        cad_import.refuse_native(source_path)
        converted_from = None
        if cad_import.needs_conversion(source_path):
            folder = Path(stack.enter_context(TemporaryDirectory()))
            step_path = folder / f"{source_path.stem}.step"
            converted_from = {"file": source_path.name, **cad_import.convert_to_step(source_path, step_path)}
            source_path, source_path_str = step_path, str(step_path)
        elif new_revision and source_path.suffix.lower() in cad_import.READABLE:
            raise ValueError("The FreeCAD document stores no shapes. Export the part as STEP.")

        # Resolve out_path: default to project packages dir
        if not out_path_str and project_id:
            proj_name = _Path(source_path_str).stem
            out_path_str = str(project_dir(active_settings, project_id) / "packages" / f"{proj_name}.aieng")

        if not out_path_str:
            return {
                "ok": False,
                "tool": "aieng.convert",
                "status": "error",
                "code": "missing_out_path",
                "message": "No output path provided and could not infer one from project.",
            }

        out_path = _Path(out_path_str)
        if not new_revision:
            out_path.parent.mkdir(parents=True, exist_ok=True)

        destination = out_path
        next_revision = None
        if pair:
            out_path = Path(stage) / destination.name
        elif project_id:
            folder = project_dir(active_settings, project_id)
            # Serialize package switches with other imports and viewer writes.
            stack.enter_context(FileLock(str(folder / "selection.json.lock")))
            proj = get_project(active_settings, project_id)
            predecessor = proj.get("aieng_file")
            current = resolve_project_path(active_settings, project_id, predecessor)
            if new_revision:
                if not current or not current.is_file():
                    raise ValueError("newRevision requires an active project package")
                if out_path.parent.resolve() != folder.resolve() / "packages":
                    raise ValueError("Invalid project packages directory")
            if new_revision or (current and current.exists() and out_path.resolve().is_relative_to(folder.resolve())):
                stack.enter_context(FileLock(str(current) + ".lock", timeout=30))
                next_revision = int(model_identity(current)["revision_id"]) + 1
                if new_revision:
                    packages = out_path.parent
                    packages.mkdir(exist_ok=True)
                    stem = f"{source_path.stem}-r{next_revision}"
                    destination = packages / f"{stem}.aieng"
                    suffix = 1
                    while destination.exists() or destination.is_symlink():
                        destination = packages / f"{stem}-{suffix}.aieng"
                        suffix += 1
                if new_revision or (overwrite and out_path.resolve() == current):
                    # Never expose a transient revision zero at the live path.
                    stage = stack.enter_context(TemporaryDirectory(dir=out_path.parent))
                    out_path = _Path(stage) / destination.name

        try:
            result = aieng_bridge.convert_source_to_package(
                source_path,
                out_path,
                aieng_root=active_settings.aieng_root,
                model_id=model_id,
                converter_id=converter_id,
                overwrite=overwrite,
                runtime_mode=runtime_mode,
            )
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "aieng.convert",
                "status": "error",
                "code": "bridge_error",
                "message": str(exc),
            }

        # A STEP import gets the same topology / feature-graph enrichment the REST
        # upload gives it (platform_logic.import_aieng_file): without
        # geometry/topology_map.json no face can be named, so cae.setup_static
        # refused every MCP-imported STEP with `no_topology`.
        step_enrichment: dict[str, Any] | None = None
        if result.get("source_type") == "step":
            try:
                step_enrichment = aieng_bridge.enrich_imported_package(
                    out_path, aieng_root=active_settings.aieng_root, topology_backend="auto"
                )
            except (RuntimeError, FileNotFoundError) as exc:
                # Best-effort, as in the REST upload: the import stands, and the
                # warning below says no face can be named from it.
                step_enrichment = {"status": "error", "topology_backend": None, "warnings": [str(exc)]}
            if step_enrichment.get("topology_backend") != "occ":
                step_enrichment.setdefault("warnings", []).append(
                    "No real B-Rep topology was extracted (placeholder or none): faces cannot be "
                    "named for a CAE setup from this import."
                )

        if new_revision and (
            not step_enrichment or step_enrichment.get("topology_backend") != "occ"
            or not _has_occ_faces(str(out_path))
        ):
            raise ValueError(
                "newRevision requires real OCC topology with faces. Check that the STEP file "
                "is readable and the OCP STEP runtime is available. Active package unchanged."
            )

        shape_ir_execution: dict[str, Any] | None = None

        class _ShapeIRRepresentationHandled(Exception):
            """Internal: a non-build123d representation was already handled (run or
            skipped) — break out before the default build123d execution path,
            without falling into the generic error handler."""

        if result.get("source_type") == "shape_ir" and execute_shape_ir:
            try:
                import zipfile as _zipfile
                from .. import cad_generation as _cad_generation
                from aieng.converters.shape_ir import (
                    representation_runtime as _shape_ir_runtime,
                    shape_ir_representation as _shape_ir_rep,
                )

                with _zipfile.ZipFile(out_path, "r") as _archive:
                    names = set(_archive.namelist())
                    _ir_payload = (
                        json.loads(_archive.read("geometry/shape_ir.json").decode("utf-8"))
                        if "geometry/shape_ir.json" in names else {}
                    )
                    representation = _shape_ir_rep(_ir_payload) if isinstance(_ir_payload, dict) else "brep_build123d"
                    runtime = _shape_ir_runtime(representation)
                    # build123d-runtime representations (brep_build123d, nurbs_brep)
                    # all execute the generated geometry/source.py through the
                    # build123d runner — exact STEP/B-Rep with per-face topology.
                    if runtime == "build123d":
                        if "geometry/source.py" not in names:
                            raise RuntimeError("Shape IR package did not contain geometry/source.py")
                        source_code = _archive.read("geometry/source.py").decode("utf-8")

                # Mesh backends (SDF / Manifold): run the field/CSG, write mesh-only
                # artifacts, and reconcile provenance (geometry_kind=mesh). Shared path.
                _mesh_backends = {
                    "implicit_sdf": ("geometry/sdf_source.py", _cad_generation._execute_sdf_code, "sdf"),
                    "manifold_mesh": ("geometry/manifold_source.py", _cad_generation._execute_manifold_code, "manifold"),
                }
                if representation in _mesh_backends:
                    src_member, runner_fn, backend_name = _mesh_backends[representation]
                    if src_member not in names:
                        raise RuntimeError(f"{representation} package did not contain {src_member}")
                    with _zipfile.ZipFile(out_path, "r") as _archive:
                        mesh_code = _archive.read(src_member).decode("utf-8")
                    stl_bytes, glb_bytes, mesh_topo = runner_fn(mesh_code, timeout=int(inp.get("timeout") or 120))
                    mesh_fg = _cad_generation._mesh_feature_graph(mesh_topo)
                    _cad_generation._write_mesh_artifacts(out_path, stl_bytes, glb_bytes, mesh_topo, mesh_fg)
                    _cad_generation.reconcile_shape_ir_provenance(
                        out_path, mesh_topo, mesh_fg,
                        representation=representation, backend=backend_name, geometry_kind="mesh",
                    )
                    mesh_named = _cad_generation._named_parts_from_feature_graph(mesh_fg)
                    shape_ir_execution = {
                        "status": "ok",
                        "representation": representation,
                        "backend": backend_name,
                        "geometry_kind": "mesh",
                        "written_artifacts": [
                            "geometry/preview.stl",
                            "geometry/topology_map.json",
                            "graph/feature_graph.json",
                        ] + (["geometry/preview.glb"] if glb_bytes else []),
                        "named_parts": mesh_named,
                        "part_count": len(mesh_named),
                        "geometry_report": _cad_generation._compute_geometry_report(mesh_topo),
                    }
                    raise _ShapeIRRepresentationHandled()

                if runtime != "build123d":
                    # Representations whose runner isn't wired yet (future targets).
                    shape_ir_execution = {
                        "status": "skipped",
                        "code": "runtime_not_wired",
                        "representation": representation,
                        "message": (
                            f"Shape IR uses the '{representation}' representation; its compiled "
                            "source was emitted but no matching runner is wired yet, so no executed "
                            "geometry/preview was produced."
                        ),
                    }
                    raise _ShapeIRRepresentationHandled()

                step_bytes, stl_bytes, glb_bytes, topo, mesh_meta = _cad_generation._execute_build123d_code(
                    source_code,
                    timeout=int(inp.get("timeout") or 60),
                )
                feature_graph = _cad_generation._topology_to_feature_graph(
                    topo,
                    source_code=source_code,
                    model_kind=str(inp.get("model_kind") or "organic"),
                )
                _cad_generation._write_cad_artifacts(
                    out_path,
                    step_bytes=step_bytes,
                    stl_bytes=stl_bytes,
                    topology_map=topo,
                    feature_graph=feature_graph,
                    generated_code=source_code,
                    glb_bytes=glb_bytes,
                )
                # The projected topology/feature were just replaced with REAL
                # executed geometry; refresh object_registry + stamp provenance so
                # they don't dangle against the converter's pre-execution slug ids.
                _cad_generation.reconcile_shape_ir_provenance(
                    out_path, topo, feature_graph,
                    representation=representation, backend="build123d", geometry_kind="brep",
                )
                named_parts = _cad_generation._named_parts_from_feature_graph(feature_graph)
                shape_ir_execution = {
                    "status": "ok",
                    "representation": representation,
                    "written_artifacts": [
                        "geometry/generated.step",
                        "geometry/preview.stl",
                        "geometry/topology_map.json",
                        "graph/feature_graph.json",
                        "geometry/source.py",
                    ] + (["geometry/preview.glb"] if glb_bytes else []),
                    "named_parts": named_parts,
                    "part_count": len(named_parts),
                    "geometry_report": _cad_generation._compute_geometry_report(topo),
                    "mesh_meta_available": mesh_meta is not None,
                }
            except _ShapeIRRepresentationHandled:
                pass  # shape_ir_execution already holds the ok/skipped status
            except Exception as exc:  # noqa: BLE001 - return structured tool error, don't throw
                shape_ir_execution = {
                    "status": "error",
                    "code": "shape_ir_execution_failed",
                    "message": f"{type(exc).__name__}: {exc}",
                }

        # Unified Shape IR verification: audit the (now final) package and write
        # diagnostics/shape_ir_verification.json. Best-effort — never fails convert.
        shape_ir_verification: dict[str, Any] | None = None
        shape_ir_object_registry: dict[str, Any] | None = None
        if result.get("source_type") == "shape_ir":
            try:
                from aieng.converters.shape_ir_verification import write_shape_ir_verification
                shape_ir_verification = write_shape_ir_verification(out_path)
            except Exception as exc:  # noqa: BLE001
                shape_ir_verification = {"status": "error", "message": f"{type(exc).__name__}: {exc}"}
            # Object registry (depends on verification): links Shape IR nodes to
            # topology/mesh/viewer entities + editable parameters.
            try:
                from aieng.converters.shape_ir_object_registry import write_shape_ir_object_registry
                shape_ir_object_registry = write_shape_ir_object_registry(out_path)
            except Exception as exc:  # noqa: BLE001
                shape_ir_object_registry = {"error": f"{type(exc).__name__}: {exc}"}

        if next_revision is not None:
            from aieng.revalidation_status import default_revalidation_status
            from ..project_io import _write_revalidation_status_dict

            # A fresh conversion has no validation history from the prior model.
            status = default_revalidation_status()
            status.update(current_geometry_revision=next_revision, triggering_tool="aieng.convert")
            _write_revalidation_status_dict(out_path, status)
        if out_path != destination:
            if new_revision or pair:
                # Publish exclusively even if another writer raced our lock.
                from shutil import copyfileobj

                with out_path.open("rb") as src, destination.open("xb") as dst:
                    copyfileobj(src, dst)
            else:
                out_path.replace(destination)
            out_path = destination
            result["out_path"] = str(destination)
            if step_enrichment and "package_path" in step_enrichment:
                step_enrichment["package_path"] = str(destination)

        preview_result: dict[str, Any] | None = None

        replacing_step = next_revision is not None and result.get("source_type") == "step"
        if project_id:
            try:
                proj = get_project(active_settings, project_id)
                rel_out = project_relpath(active_settings, project_id, out_path)
                if new_revision:
                    proj["previous_aieng_file"] = predecessor
                proj["aieng_file"] = rel_out
                if original_file:
                    proj["original_file"] = original_file
                if replacing_step:
                    # convert_asset prefers a cached source over extracting the active STEP.
                    proj.update(source_step=None, web_asset=None, web_asset_format=None, preview_info=None)
                # Reimporting an export makes it the source: cad.export_step must not replace it.
                if result.get("source_type") == "step":
                    imported = source_path.resolve()
                    if imported.parent == project_dir(active_settings, project_id).resolve() / "exports":
                        proj["source_step"] = f"exports/{imported.name}"
                        # A restore can clear source_step. Keep protecting imported originals.
                        sources = proj.setdefault("imported_exports", [])
                        if imported.name not in sources:
                            sources.append(imported.name)
                proj["status"] = "converted"
                save_project(active_settings, proj)
                if (replacing_step or pair) and get_project(active_settings, project_id).get("aieng_file") != rel_out:
                    raise ValueError("Project did not retain the new active package")
                if shape_ir_execution and shape_ir_execution.get("status") == "ok":
                    preview_result = convert_asset(active_settings, project_id)
            except Exception as exc:
                if replacing_step or pair:
                    raise ValueError(f"Failed to activate {out_path}: {exc}") from exc
                log_exception(
                    LOGGER,
                    "Failed to persist converted project metadata; keeping tool result.",
                    subsystem="app_factory.convert_asset.project_update",
                    context={"project_id": project_id},
                )

            if replacing_step:
                # Static viewer URLs and package_summary's preview.json outlive metadata.
                viewer = resolve_project_path(active_settings, project_id, "viewer")
                for name in ("model.glb", "model.stl", "preview.glb", "preview.stl", "preview.json"):
                    (viewer / name).unlink(missing_ok=True)
                try:
                    preview_result = convert_asset(active_settings, project_id)
                except Exception as exc:
                    # The revision is already active. Leave it usable without a preview.
                    preview_result = {"status": "error", "message": str(exc)}

        step_summary = None
        if step_enrichment and step_enrichment.get("topology_backend") == "occ":
            step_summary = _step_import_summary(out_path)
        from ..step_import_summary import imported_picture

        picture = imported_picture(source_path) if step_summary and inp.get("thumbnail") is not False else None
        return {
            "ok": True,
            **({"thumbnail_png_base64": picture} if picture else {}),
            "tool": "aieng.convert",
            "status": "completed",
            **({"geometry_warning": "Packaged only. No real STEP topology. Check the source or supply a readable copy."}
               if step_enrichment and step_enrichment.get("topology_backend") != "occ" else {}),
            "out_path": result.get("out_path"),
            **({"imported": step_summary} if step_summary else {}),
            **({"mounting_on_this": f"Making a part that mounts on this one? Build it in these coordinates, then check it "
                                    f"with cad.diagnose {{fits_onto: \"{project_id}\"}} before you hand it over."}
               if step_summary else {}),
            **({"converted_from": converted_from} if converted_from else {}),
            "source_type": result.get("source_type"),
            "converter_id": result.get("converter_id"),
            "step_enrichment": step_enrichment,
            "shape_ir_execution": shape_ir_execution,
            "shape_ir_verification": shape_ir_verification,
            "shape_ir_object_registry": shape_ir_object_registry,
            "preview": preview_result,
        }

    def _tool_report_generate(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from fastapi import HTTPException

        from .. import engineering_report

        project_id = str(inp.get("project_id") or "").strip()
        if not project_id:
            return {
                "ok": False,
                "tool": "report.generate",
                "status": "error",
                "code": "missing_project_id",
                "message": "project_id is required.",
            }
        from ..beside_original import place, wanted_file

        wanted = None
        if inp.get("output_path"):
            try:
                wanted = wanted_file(inp["output_path"], (".pdf", ".html", ".xlsx"))
            except ValueError as exc:
                return {"ok": False, "tool": "report.generate", "status": "error",
                        "code": "invalid_output_path", "message": str(exc)}
            inp = {**inp, "format": wanted.suffix.lower()[1:]}
        validated = None
        try:
            envelope = inp.get("load_envelope")
            if "load_envelope" in inp and not isinstance(envelope, dict):
                raise HTTPException(422, "load_envelope must be an object.")
            calculation = inp.get("calculation")
            if calculation is not None and not (isinstance(calculation, str) and 0 < len(calculation.strip()) <= 50_000):
                raise HTTPException(422, "calculation must be Markdown text of up to 50000 characters.")
            if wanted and wanted.suffix.lower() == ".xlsx":
                if not calculation or envelope or inp.get("cad_review"):
                    raise HTTPException(422, "An Excel file holds only the text and tables given in calculation.")
                from ..project_io import get_project, project_dir
                from ..sheet_formulas import FormulaError

                get_project(active_settings, project_id)
                try:
                    sheet, calculated, left = engineering_report.calculation_workbook(calculation)
                except FormulaError as exc:
                    raise HTTPException(422, str(exc)) from exc
                return {"ok": True, "tool": "report.generate", "status": "completed", "project_id": project_id, "format": "xlsx",
                        "calculated": calculated or "Nothing: every number is fixed. If the user will change inputs, write results as =[row]*[row][column].",
                        **({"stayed_text": left} if left else {}),
                        **place(sheet, wanted, project_dir(active_settings, project_id))}
            if calculation and re.search(r"\|\s*=([^|]*[-+*/(,])?\s*\[[^|]*\|", calculation):
                raise HTTPException(422, "Formulas with [names] calculate in an .xlsx only. Write their results for this format.")
            if "cad_review" in inp:
                from .. import cad_acceptance, cad_generation
                from ..edit_review import package_sha256
                from ..project_io import require_project_package

                review = inp["cad_review"]
                if not isinstance(review, dict) or review.keys() != {"targets", "expected_acceptance_id"}:
                    raise HTTPException(422, "cad_review requires only targets and expected_acceptance_id.")
                try:
                    cad_acceptance._check_inputs({"project_id": project_id, **review})
                except cad_acceptance.InvalidTargetId as exc:
                    raise HTTPException(
                        422, f"Invalid cad_review.{exc}. Omit the ID or use a unique nonblank label "
                        "of up to 128 characters (letters, numbers, spaces or _ . ( ) + -). "
                        "After editing, rerun cad_validate_targets and use its matching acceptance_id.",
                    ) from exc
                except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                    raise HTTPException(422, "Invalid CAD review targets or acceptance ID.") from exc

                def fingerprint() -> tuple[Path, str]:
                    package = require_project_package(active_settings, project_id)
                    try:
                        return package, package_sha256(package)
                    except OSError as exc:
                        raise HTTPException(409, "Cannot verify the project package.") from exc

                before = fingerprint()
                validated = cad_generation.validate_targets(active_settings, project_id, review)
                if validated.get("status") != "ok":
                    return {"ok": False, "tool": "report.generate", **validated}
                if fingerprint() != before:
                    raise HTTPException(409, "Project package changed during CAD review.")
            result = engineering_report.generate_engineering_report(
                active_settings, project_id, cad_review=validated, load_envelope=envelope, calculation=calculation,
                cad_targets=(inp.get("cad_review") or {}).get("targets"),
            )
            if validated is not None and fingerprint() != before:
                raise HTTPException(409, "Project package changed during report generation.")
        except HTTPException as exc:
            return {
                "ok": False,
                "tool": "report.generate",
                "status": "error",
                "code": "missing_package" if exc.status_code == 404 else "report_error",
                "message": str(exc.detail),
            }
        # The HTML runs to ~60 KB, over Claude Code's MCP output cap: a
        # cold-agent trial had to fish it out of a spill file. It is written to
        # the project's reports/ folder (never into the package) and the
        # response carries the path and what a reader needs at a glance.
        from datetime import datetime, timezone

        from ..project_io import project_dir

        html_text = str(result.get("html") or "")
        import uuid

        # Unique per call: two calls in one second must not overwrite each
        # other's report ("x" mode refuses an existing file outright).
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        reports_dir = project_dir(active_settings, project_id) / "reports"
        report_file = reports_dir / f"engineering_report_{stamp}_{uuid.uuid4().hex[:8]}.html"
        try:
            reports_dir.mkdir(parents=True, exist_ok=True)
            with report_file.open("x", encoding="utf-8") as handle:
                handle.write(html_text)
            written: str | None = str(report_file)
            write_error: str | None = None
        except OSError as exc:
            written, write_error = None, f"{type(exc).__name__}: {exc}"
        pdf_path = pdf_error = None
        if inp.get("format") == "pdf" and written:
            from ..html_pdf import PdfUnavailable, html_to_pdf, pages

            try:
                report_file.with_suffix(".pdf").write_bytes(html_to_pdf(html_text))
                pdf_path = str(report_file.with_suffix(".pdf"))
            except (PdfUnavailable, OSError) as exc:
                pdf_error = str(exc)
        placed: dict[str, Any] = {}
        if wanted and inp["format"] == "html":
            placed = place(html_text.encode("utf-8"), wanted, project_dir(active_settings, project_id))
        elif wanted and pdf_path:
            placed = place(Path(pdf_path).read_bytes(), wanted, project_dir(active_settings, project_id))
        include_html = bool(inp.get("include_html") or inp.get("includeHtml")) or written is None
        analysis = result.get("analysis") if isinstance(result.get("analysis"), dict) else {}
        margin = analysis.get("margin") if isinstance(analysis.get("margin"), dict) else None
        comparison = result.get("run_comparison") or {}
        response: dict[str, Any] = {
            "ok": True,
            "tool": "report.generate",
            "status": "completed",
            "project_id": project_id,
            "format": "pdf" if pdf_path else "html",
            "report_path": written,
            **({"pdf_path": pdf_path, "pdf_pages": pages(Path(pdf_path).read_bytes())} if pdf_path else {}),
            **placed,
            "report_relpath": f"reports/{report_file.name}" if written else None,
            "html_bytes": len(html_text.encode("utf-8")),
            "summary": {
                **({"load_envelope": result["load_envelope"]} if "load_envelope" in result else {}),
                **({"step_load_cases": result["step_load_cases"]} if "step_load_cases" in result else {}),
                "simulation_checks": engineering_report.simulation_checks_summary(result),
                "claim_tier": analysis.get("claim_tier"),
                "qualifications": analysis.get("qualifications") or [],
                "setup": analysis.get("setup_lines") or [],
                "mesh": analysis.get("mesh"),
                "convergence_verdict": (analysis.get("convergence") or {}).get("verdict"),
                # Which geometry the verdict is about; the HTML states it, and
                # the summary is what a caller reads by default.
                "convergence_scope": _convergence_scope(analysis),
                # Unrounded: 0.9996 rounded to 1.0 would read as passing a
                # yield threshold it fails. Rounding is presentation's job.
                "yield_margin": margin["ratio"] if margin else None,
                "results_scope": result.get("results_scope", engineering_report.RESULTS_SCOPE),
                "run_comparison": {
                    "baseline_run": comparison["baseline"]["run_id"],
                    "current_run": comparison["current"]["run_id"],
                } if comparison.get("status") == "ok" else None,
                "key_results": (result.get("credibility", {}).get("result_evidence") or {}).get(
                    "key_results"
                ),
            },
            "claim_advancement": result.get("report", {}).get("claim_advancement"),
            "claim_boundary": result.get("report", {}).get("claim_boundary"),
            "credibility_summary": result.get("credibility", {}).get("summary"),
            "thumbnail_embedded": result.get("report", {}).get("thumbnail_embedded"),
            **({"overlap_pictures_in_report": result["overlaps_drawn"]} if result.get("overlaps_drawn") else {}),
            "stress_figure_embedded": bool(result.get("report", {}).get("stress_figure")),
            "warnings": result.get("report", {}).get("warnings") or [],
        }
        if validated is not None:
            response["summary"]["cad_review"] = engineering_report.cad_review_summary(validated)
        if pdf_error:
            response["warnings"] = [f"No PDF was written. {pdf_error}", *response["warnings"]]
        if write_error:
            response["warnings"] = [
                f"The report could not be written to the project folder ({write_error}); "
                "it is returned inline instead.",
                *response["warnings"],
            ]
        if include_html:
            response["html"] = html_text
        return response

    def _tool_value_demo_check(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        import importlib.util
        from pathlib import Path as _Path

        package_path: str | None = inp.get("package_path") or inp.get("packagePath")
        project_id = str(inp.get("project_id") or "").strip()
        if not package_path and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None:
                package_path = str(pkg)
        if not package_path:
            return {
                "ok": False,
                "tool": "aieng.value_demo_check",
                "status": "error",
                "code": "missing_package",
                "message": "Pass project_id for a project with an .aieng package, or pass package_path.",
            }

        script_path = _Path(__file__).resolve().parents[2] / "scripts" / "value_demo_packet.py"
        spec = importlib.util.spec_from_file_location("value_demo_packet", script_path)
        if spec is None or spec.loader is None:
            return {
                "ok": False,
                "tool": "aieng.value_demo_check",
                "status": "error",
                "code": "checker_unavailable",
                "message": f"Could not load value demo checker from {script_path}.",
            }
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        report = module.check_package(package_path)
        status = str(report.get("status") or "blocked")
        return {
            "ok": status in {"pass", "warning"},
            "tool": "aieng.value_demo_check",
            "status": status,
            "project_id": project_id or None,
            "package_path": report.get("package_path"),
            "checks": report.get("checks", []),
            "missing_evidence": report.get("missing_evidence", []),
            "honesty_boundaries": report.get("honesty_boundaries", []),
            "claim_advancement": "none",
            "message": (
                "Value demo evidence check passed."
                if status == "pass"
                else "Value demo evidence check has warnings." if status == "warning"
                else "Value demo evidence check is blocked by missing or invalid evidence."
            ),
        }

    def _tool_aieng_write_completeness_report(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        overwrite: bool = bool(inp.get("overwrite", False))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "aieng.write_completeness_report",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "aieng.write_completeness_report",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        try:
            result = aieng_bridge.write_completeness_report(
                package_path,
                aieng_root=active_settings.aieng_root,
                overwrite=overwrite,
            )
        except (FileNotFoundError, ValueError) as exc:
            return {
                "ok": False,
                "tool": "aieng.write_completeness_report",
                "status": "error",
                "code": "write_failed",
                "message": str(exc),
            }
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "aieng.write_completeness_report",
                "status": "error",
                "code": "bridge_error",
                "message": str(exc),
            }

        return {
            "ok": True,
            "tool": "aieng.write_completeness_report",
            "status": "completed",
            "package_path": str(package_path),
            "artifacts": result.get("artifacts", []),
        }

    def _tool_aieng_update_validation_status(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        overwrite: bool = bool(inp.get("overwrite", False))
        extra_status: dict[str, Any] | None = inp.get("extraStatus") or inp.get("extra_status")

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "aieng.update_validation_status",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "aieng.update_validation_status",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        try:
            result = aieng_bridge.update_validation_status(
                package_path,
                aieng_root=active_settings.aieng_root,
                overwrite=overwrite,
                extra_status=extra_status,
            )
        except (FileNotFoundError, ValueError) as exc:
            return {
                "ok": False,
                "tool": "aieng.update_validation_status",
                "status": "error",
                "code": "update_failed",
                "message": str(exc),
            }
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "aieng.update_validation_status",
                "status": "error",
                "code": "bridge_error",
                "message": str(exc),
            }

        return {
            "ok": True,
            "tool": "aieng.update_validation_status",
            "status": "completed",
            "package_path": str(package_path),
            "artifacts": result.get("artifacts", []),
        }

    def _tool_aieng_write_evidence_scaffold(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        from .. import aieng_bridge
        from pathlib import Path as _Path

        package_path_str: str | None = inp.get("packagePath") or inp.get("package_path")
        project_id: str | None = inp.get("project_id")
        overwrite: bool = bool(inp.get("overwrite", False))

        if not package_path_str and project_id:
            proj = get_project(active_settings, project_id)
            pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
            if pkg is not None and pkg.exists():
                package_path_str = str(pkg)

        if not package_path_str:
            return {
                "ok": False,
                "tool": "aieng.write_evidence_scaffold",
                "status": "error",
                "code": "missing_package_path",
                "message": "No package path provided and no project_id could be resolved.",
            }

        package_path = _Path(package_path_str)
        if not package_path.exists():
            return {
                "ok": False,
                "tool": "aieng.write_evidence_scaffold",
                "status": "error",
                "code": "file_not_found",
                "message": f"Package not found: {package_path_str}",
            }

        try:
            result = aieng_bridge.write_evidence_scaffold(
                package_path,
                aieng_root=active_settings.aieng_root,
                overwrite=overwrite,
            )
        except FileExistsError as exc:
            return {
                "ok": False,
                "tool": "aieng.write_evidence_scaffold",
                "status": "error",
                "code": "scaffold_exists",
                "message": str(exc),
            }
        except RuntimeError as exc:
            return {
                "ok": False,
                "tool": "aieng.write_evidence_scaffold",
                "status": "error",
                "code": "scaffold_write_failed",
                "message": str(exc),
            }

        return {
            "ok": True,
            "tool": "aieng.write_evidence_scaffold",
            "status": "completed",
            "package_path": str(package_path),
            "claims_advanced": False,
            "artifacts": result.get("artifacts", []),
        }

    def _tool_aieng_list_projects(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """List all .aieng projects the workbench knows about.

        Broken projects (missing or unreadable metadata) are filtered out so the
        agent never receives a project_id that would later return 404.
        """
        projects: list[dict[str, Any]] = []
        for path in active_settings.projects_root.glob("*/metadata.json"):
            metadata = read_json(path, None)
            if metadata is None:
                continue  # unreadable / broken metadata
            if not isinstance(metadata, dict):
                continue
            if not metadata.get("id"):
                continue  # missing project_id — would cause 404 downstream
            projects.append(normalize_project(metadata))
        projects.sort(key=lambda p: p.get("updated_at", ""), reverse=True)
        from ..viewing import last_viewed

        viewed = last_viewed(active_settings)
        return {"projects": projects, "count": len(projects), **({"on_screen": viewed} if viewed else {})}

    rt.register_tool(
        "aieng.list_projects",
        _tool_aieng_list_projects,
        read_only=True,
        description=(
            "Find project_id by name, status, modification time and agent-built part labels/counts. For "
            "labels also use aieng.find_projects_by_part. on_screen is the one the user last viewed."
        ),
        input_schema=_schema("aieng.list_projects"),
    )

    def _tool_aieng_create_project(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Create a new empty project."""
        from .. import warm_python
        from ..cad_generation import _runner_subprocess_env
        from ..project_io import default_project, save_project

        name = str(_inp.get("name") or "").strip() or "Untitled project"
        project = save_project(active_settings, default_project(name))
        # A build usually follows, and the agent writes its code meanwhile.
        warm_python.builds.prepare(_runner_subprocess_env())
        return {
            "id": project["id"],
            "name": project["name"],
            "status": project.get("status", "empty"),
            "created_at": project.get("created_at"),
            "message": f"Project '{project['name']}' created successfully.",
        }

    rt.register_tool(
        "aieng.create_project",
        _tool_aieng_create_project,
        description=(
            "Create empty project, use id as project_id. Unless quickstart covers it read package "
            "before aieng_convert or cad before modeling."
        ),
        input_schema=_schema("aieng.create_project"),
    )

    def _tool_aieng_find_projects_by_part(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Find projects whose geometry contains a named part matching the query.

        Scans each project's metadata ``named_parts`` (cheap; populated on every
        agent build); for older projects without that field it falls back to
        reading the package's feature graph. Substring, case-insensitive.
        """
        from ..cad_generation import _named_parts_from_package
        from ..project_io import resolve_project_path

        query = str(_inp.get("query") or "").strip().lower()
        if not query:
            return {"query": "", "matches": [], "count": 0}
        matches: list[dict[str, Any]] = []
        for path in active_settings.projects_root.glob("*/metadata.json"):
            proj = normalize_project(read_json(path, {}))
            parts = proj.get("named_parts")
            if not isinstance(parts, list):
                parts = []
                pkg_path = resolve_project_path(active_settings, proj["id"], proj.get("aieng_file"))
                if pkg_path and pkg_path.exists():
                    parts = _named_parts_from_package(pkg_path)
            hits = [str(p) for p in parts if query in str(p).lower()]
            if hits:
                matches.append({
                    "id": proj["id"],
                    "name": proj["name"],
                    "status": proj.get("status"),
                    "matched_parts": hits,
                    "part_count": len(parts),
                })
        matches.sort(key=lambda m: (-len(m["matched_parts"]), m["name"]))
        return {"query": query, "matches": matches, "count": len(matches)}

    rt.register_tool(
        "aieng.find_projects_by_part",
        _tool_aieng_find_projects_by_part,
        read_only=True,
        description=(
            "Find projects by case-insensitive substring of part labels."
        ),
        input_schema=_schema("aieng.find_projects_by_part"),
    )

    def _tool_aieng_delete_project(_inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Permanently delete a project: its directory + chat sessions/messages."""
        pid = str(_inp.get("project_id") or "").strip()
        if not pid:
            return {"status": "error", "message": "project_id is required"}
        try:
            result = _delete_project_everywhere(pid)
        except HTTPException:
            return {"status": "error", "code": "not_found", "message": f"project not found: {pid}"}
        if not result.get("deleted"):
            # Partial. Saying `ok` here would tell a user their data was
            # destroyed while it sits on disk — the one claim a delete tool must
            # never get wrong. The message names only what actually happened:
            # a failed record cleanup is reported as failed, not as removed.
            remaining = result.get("remaining_files") or []
            failed = result.get("failed_cleanups") or []
            parts: list[str] = []
            if remaining:
                parts.append(
                    f"{len(remaining)} file(s) could not be removed — most often "
                    "because something still has them open"
                )
            if failed:
                parts.append(f"cleanup failed for: {', '.join(failed)}")
            return {
                "status": "error",
                "code": "partial_delete",
                "message": (
                    "This project was not fully deleted (" + "; ".join(parts) + "). "
                    "It is still listed; resolve the cause and call this again."
                ),
                **result,
            }
        return {"status": "ok", **result}

    rt.register_tool(
        "aieng.delete_project",
        _tool_aieng_delete_project,
        description=(
            "[APPROVAL REQUIRED] Permanently delete a project — its .aieng package, "
            "metadata, viewer assets, and all chat sessions/messages. Irreversible. "
            "Confirm with the user before calling."
        ),
        input_schema=_schema("aieng.delete_project"),
        requires_approval=True,
    )

    def _tool_aieng_apply_shape_ir_patch(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Apply a surgical patch to a project's Shape IR (atomic + validated),
        then recompile through runtime routing. dry_run validates + reports only."""
        import zipfile as _zipfile
        from aieng.converters import shape_ir_patch as _patch
        from .. import cad_generation as _cad_generation
        from ..project_io import get_project, resolve_project_path

        pid = str(inp.get("project_id") or "").strip()
        patch = inp.get("patch") if isinstance(inp.get("patch"), dict) else None
        dry_run = bool(inp.get("dry_run", False))
        if not pid or patch is None:
            return {"status": "error", "code": "bad_input", "message": "project_id and patch are required"}
        project = get_project(active_settings, pid)
        pkg = resolve_project_path(active_settings, pid, project.get("aieng_file"))
        if pkg is None or not pkg.exists():
            return {"status": "error", "code": "no_package", "message": ".aieng package not found"}
        try:
            with _zipfile.ZipFile(pkg, "r") as zf:
                if "geometry/shape_ir.json" not in zf.namelist():
                    return {"status": "error", "code": "not_shape_ir",
                            "message": "project has no geometry/shape_ir.json. " + STEP_EDIT_HINT}
                payload = json.loads(zf.read("geometry/shape_ir.json").decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "code": "read_failed", "message": f"{type(exc).__name__}: {exc}"}

        result = _patch.apply_shape_ir_patch(payload, patch, dry_run=dry_run)
        report = _patch.build_patch_report(patch, result)
        recompile: dict[str, Any] | None = None

        if result["ok"] and not dry_run:
            # Commit the patched Shape IR, then re-run the full pipeline.
            _cad_generation._replace_member(
                pkg, "geometry/shape_ir.json",
                (json.dumps(result["new_payload"], indent=2, sort_keys=True) + "\n").encode(),
            )
            recompile = _cad_generation.recompile_shape_ir_package(pkg, timeout=int(inp.get("timeout") or 120))
            report["recompile"] = recompile
            # This tool recompiles the body from the patched Shape IR, so the
            # geometry really changes (measured: `geometry/source.py` and
            # `generated.step` both differ afterwards) and every downstream CAE
            # artifact is stale. `cad.edit_parameter` and
            # `opt.writeback_to_shape_ir` both record that; this one did not, so
            # `agent_context.edit_impact` stayed `available: false` and no
            # warning reached the agent — the same gap #521 closed for the
            # optimization writeback.
            try:
                from ..project_io import _record_geometry_edit_in_package

                report["geometry_revision"] = _record_geometry_edit_in_package(
                    pkg,
                    triggering_tool="aieng.apply_shape_ir_patch",
                    affected_artifacts=[
                        "results/computed_metrics.json",
                        "results/result_summary.json",
                        "simulation/cae_mapping.json",
                        "simulation/mesh/mesh_metadata.json",
                        "analysis/field_regions.json",
                        "cae/*",
                    ],
                )
            except Exception:
                log_exception(
                    LOGGER,
                    "Failed to record the geometry edit after a Shape IR patch.",
                    subsystem="app_factory.shape_ir_patch.revalidation",
                    context={"project_id": pid},
                )
            _patch.write_patch_report(pkg, report)  # persist only when committed
            # Publish the recompiled preview to viewer/model.* so the UI viewer shows
            # the patched geometry (recompile only refreshes the in-package preview, not
            # the on-disk viewer asset the frontend defaults to). Mirrors cad.execute.
            try:
                glb_bytes = stl_bytes = None
                with _zipfile.ZipFile(pkg, "r") as zf:
                    names = zf.namelist()
                    if "geometry/preview.glb" in names:
                        glb_bytes = zf.read("geometry/preview.glb")
                    if "geometry/preview.stl" in names:
                        stl_bytes = zf.read("geometry/preview.stl")
                proj = get_project(active_settings, pid)
                if glb_bytes or stl_bytes:
                    proj["status"] = "viewer_ready_glb" if glb_bytes else "viewer_ready_stl"
                    _cad_generation._publish_preview_to_viewer(active_settings, pid, proj, glb_bytes, stl_bytes)
                proj["updated_at"] = now_iso()
                save_project(active_settings, proj)
            except Exception:
                log_exception(
                    LOGGER,
                    "Failed to persist project metadata after Shape IR patch.",
                    subsystem="app_factory.shape_ir_patch.project_update",
                    context={"project_id": pid},
                )

        return {
            "status": "ok" if result["ok"] else "rejected",
            "dry_run": dry_run,
            "patch_report": report,
            "recompile": recompile,
        }

    rt.register_tool(
        "aieng.apply_shape_ir_patch",
        _tool_aieng_apply_shape_ir_patch,
        description=(
            "[APPROVAL REQUIRED] Atomically validate Shape IR patch before overwrite, recompile and "
            "refresh verification/object registry. Preview via dry_run. Without STEP Shape IR check "
            "cad.get_source for append base."
        ),
        input_schema=_schema("aieng.apply_shape_ir_patch"),
        requires_approval=True,
    )

    def _guide_part(inp: dict[str, Any]) -> int:
        """The requested full-guide part; 0 (reported as out of range) for an invalid value."""
        from .. import agent_guides

        part = agent_guides.parse_part(inp.get("part"))
        return 0 if part is None else part  # 0 is reported by full_result as out of range

    def _tool_aieng_agent_readme(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Return compact onboarding by default, with a full-guide compatibility mode."""
        from .. import agent_guides

        include_package = inp.get("include_package", False)
        detail = inp.get("detail", "quickstart")
        if not isinstance(include_package, bool):
            return {"status": "error", "code": "invalid_input", "message": "include_package must be a boolean."}
        if include_package and (detail != "quickstart" or "part" in inp):
            return {
                "status": "error",
                "code": "invalid_input",
                "message": "include_package=true requires quickstart without part.",
            }
        if include_package:
            result = agent_guides.quickstart_result(include_package=True)
        elif str(detail).lower() == "full":
            result = agent_guides.full_result(_guide_part(inp))
        else:
            result = agent_guides.quickstart_result()
        # Registry identity so an agent can tell if this long-lived MCP session
        # is serving a stale tool set (#29) — compare against GET /api/health.
        result["registry"] = rt.registry_identity()
        return result

    rt.register_tool(
        "aieng.agent_readme",
        _tool_aieng_agent_readme,
        read_only=True,
        description=(
            "Read quickstart and CAD/CAE contracts once per session to unlock cad.*, cae.*, opt.* and "
            "postprocess.*. Add include_package=true for package tools. Use aieng.guide for topics or "
            "detail=full for AGENTS.md by part."
        ),
        input_schema=_schema("aieng.agent_readme"),
    )

    def _tool_aieng_guide(inp: dict[str, Any], _ctx: dict[str, Any]) -> dict[str, Any]:
        """Return one detailed guide topic extracted from canonical AGENTS.md."""
        from .. import agent_guides

        return agent_guides.guide_result(str(inp.get("topic") or ""), _guide_part(inp))

    rt.register_tool(
        "aieng.guide",
        _tool_aieng_guide,
        read_only=True,
        description=(
            "One topic per call and session. Unless quickstart covers it, read package before "
            "aieng_convert, cad before cad_*, cae before cae_*/opt_*/postprocess_*. Reference topics "
            "unlock nothing. Reconnect resets reads."
        ),
        input_schema=_schema("aieng.guide"),
    )

    rt.register_tool(
        "aieng.inspect_package",
        _tool_inspect_package,
        read_only=True,
        description=(
            "project_id alone: setup, geometry and results. One query per call. With permission import each .aieng: "
            "aieng_create_project, aieng_guide package once, aieng_convert(project_id, sourcePath). "
            "Use project_id=original, compare_step_to={project_id:edited, reference_member:source} for STEP "
            "changes and nominal mass when available. Map assemblies via body_map. compare_step_pair "
            "compares source/generated. Neither proves history. For archived runs read "
            "cae.simulation_run_summary. cae.solver_status with execution_scope=aieng_core covers core only. "
            "Check revision and geometry_link before using results. For loaded faces use cae_compare_runs "
            "load_envelope. displacement_peak_run gives global nodal vector peak and undeformed location by "
            "run ID. Check static_model, force_balance, load_set_displacements per set and static_forces for "
            "deck loads, restraints and DAT reactions. Review unverified cad_acceptance before explicit "
            "cad_validate_targets replay (starting pose). Separate static_criteria and motion_criteria. Pass "
            "expected_motion_id for travel clearance (untrusted integrity only, no approval). See "
            "step_load_cases for governing loads, limits and caveats. Incomplete screens cannot decide. For "
            "dimensions use face_query. Check provenance and pre-filter unknown_surface_count."
        ),
        input_schema=_schema("aieng.inspect_package"),
    )
    rt.register_tool(
        "aieng.agent_context",
        _tool_agent_context,
        read_only=True,
        description=(
            "Read pointers, stale warnings, setup, results, targets and next steps at project start. "
            "For \"this\" or no named project, omit project_id: you get the project and selection on the user's screen. "
            "Reuse unchanged reads. Refresh before edits/solves, after changes and on possible external "
            "changes or reselection."
        ),
        input_schema=_schema("aieng.agent_context"),
    )
    rt.register_tool(
        "aieng.refresh_semantics",
        _tool_refresh_semantics,
        description=(
            "Re-run the .aieng schema + rule validation and report it, grouped by the "
            "artifact that failed (`validation_summary`). Read-only with respect to the "
            "package: it does NOT re-extract semantic labels, rebuild the feature graph, "
            "or clear stale-artifact flags — a stale EDIT IMPACT is cleared by a "
            "successful CAD write, and stale CAE bindings are re-verified by "
            "cae.prepare_solver_run or rebound via cae.apply_setup_patch."
        ),
        input_schema=_schema("aieng.refresh_semantics"),
    )
    rt.register_tool(
        "aieng.generate_preview",
        _tool_generate_preview,
        description=(
            "Refresh viewer from STEP after builds (GLB or STL fallback)."
        ),
        input_schema=_schema("aieng.generate_preview"),
    )
    rt.register_tool(
        "aieng.read_audit_log",
        _tool_read_audit_log,
        read_only=True,
        description="Return the most recent audit log entries for this project",
        input_schema=_schema("aieng.read_audit_log"),
    )
    rt.register_tool(
        "aieng.open_workbench",
        _tool_open_workbench,
        read_only=True,
        description=(
            "When asked to show the model open local interactive 3D viewer for this session. A window "
            "already open switches to project_id. Share returned url if browser fails."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project to show."},
                "comparison": {"type": "string", "description": "Id from aieng.compare_files, to show in 3D."},
                "open_browser": {"type": "boolean", "description": "Default true. false only returns the address."},
            },
        },
    )
    rt.register_tool(
        "aieng.recent_activity",
        _tool_recent_activity,
        read_only=True,
        description=(
            "Page CAD events and errors by limit/since_ts. Poll from latest_ts."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Project to filter events for."},
                "limit": {"type": "integer", "description": "Max events (most recent); default 50, cap 500."},
                "since_ts": {"type": "number", "description": "Return only events with ts > since_ts (poll for new)."},
            },
        },
    )
    rt.register_tool(
        "aieng.write_completeness_report",
        _tool_aieng_write_completeness_report,
        description=(
            "Write validation/completeness_report.json covering missing geometry through evidence."
        ),
        input_schema=_schema("aieng.write_completeness_report"),
    )
    rt.register_tool(
        "report.generate",
        _tool_report_generate,
        description=(
            "Write existing evidence and limitations to reports/ as HTML (+PDF if "
            "requested). Returns path and summary. No build, mesh or solve. It never "
            "writes into the .aieng package. load_envelope checks archived loaded-face Ux/Uy/Uz "
            "absolute limits (mm). For coverage include ALL requested load_cases_n even "
            "missing/unsolved directions, else unchecked. cad_review rechecks ordered targets with "
            "expected_acceptance_id at starting pose only."
        ),
        input_schema=_schema("report.generate"),
    )
    rt.register_tool(
        "aieng.value_demo_check",
        _tool_value_demo_check,
        read_only=True,
        description=(
            "Read-only CAD→CAE value-demo evidence checks on existing package members. No execution."
        ),
        input_schema=_schema("aieng.value_demo_check"),
    )
    rt.register_tool(
        "aieng.update_validation_status",
        _tool_aieng_update_validation_status,
        description=(
            "Record geometry through CAE validation with claim policy in validation/status.yaml."
        ),
        input_schema=_schema("aieng.update_validation_status"),
    )
    rt.register_tool(
        "aieng.write_evidence_scaffold",
        _tool_aieng_write_evidence_scaffold,
        description=(
            "Write results/evidence_index.json before external mesh/solver import. No claim changes."
        ),
        input_schema=_schema("aieng.write_evidence_scaffold"),
    )
    rt.register_tool(
        "aieng.validate",
        _tool_aieng_validate,
        read_only=True,
        description=(
            "Validate a .aieng package against AIENG schemas and rules. "
            "Returns PASS/WARN/FAIL messages and an overall validation_ok boolean."
        ),
        input_schema=_schema("aieng.validate"),
    )
    rt.register_tool(
        "aieng.convert",
        _tool_aieng_convert,
        description=(
            "Import STEP/STP, FCStd or Shape JSON/IR. Shape IR by "
            "default executes build123d to publish STEP/STL/GLB. For .aieng use "
            "aieng_create_project then project_id and absolute sourcePath (unchanged copy, no execution "
            "or approval, omit newRevision). For active package use newRevision=true with STEP/STP to "
            "switch without overwrite. Both omit overwrite/outPath/converterId. Check "
            "aieng.agent_context and revalidate conditions. Before STEP edits inspect face_query "
            "dimensions and cad.get_source has_base. Derive persistent require() checks from "
            "parameters. Verify final export by cad.validate_subpart reimport. "
            "For assembly fit, state which parts you checked. If a protrusion enters unmodeled space, "
            "give the required clearance and ask for the available distance before approving the assembly."
        ),
        input_schema=_schema("aieng.convert"),
    )
    rt.register_tool(
        "postprocess.generate_computed_metrics",
        _tool_generate_computed_metrics,
        description=(
            "Import CSV/JSON metrics to results/computed_metrics.json."
        ),
        input_schema=_schema("postprocess.generate_computed_metrics"),
    )
    rt.register_tool(
        "postprocess.refresh_cae_summary",
        _tool_refresh_cae_summary,
        description="Regenerate CAE result summary, evidence index, and markdown inside the .aieng package",
        input_schema=_schema("postprocess.refresh_cae_summary"),
    )
    return {
        "apply_shape_ir_patch": _tool_aieng_apply_shape_ir_patch,
    }
