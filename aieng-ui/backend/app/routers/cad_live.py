"""Live CAD preview, activity-stream, project health and invoke-tool routes."""

from __future__ import annotations

import base64
import threading
import time
import uuid
from ipaddress import IPv6Address, ip_address
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response

from ..legacy_app_symbols import sync_main_symbols


def _is_loopback_peer(request: Request) -> bool:
    client = request.client
    if client is None:
        return False
    try:
        peer = ip_address(client.host)
    except ValueError:
        return False
    if isinstance(peer, IPv6Address) and peer.ipv4_mapped:
        peer = peer.ipv4_mapped
    return peer.is_loopback


def _sync_main_symbols() -> None:
    sync_main_symbols(globals())


def register_cad_live_routes(
    app: FastAPI,
    *,
    active_settings: Any,
    app_context: Any,
) -> None:
    _sync_main_symbols()

    # Keep only recent thumbnails, never image bytes in the global activity feed.
    Version = tuple[str, int, int]
    proposals: dict[str, tuple[str, float, bytes, Version]] = {}
    pending: dict[str, str] = {}
    proposal_lock = threading.Lock()

    def project_version(project_id: str) -> Version | None:
        from ..project_io import resolve_project_path

        try:
            project = get_project(active_settings, project_id)
            package = resolve_project_path(active_settings, project_id, project.get("aieng_file"))
            # A package can be replaced before project metadata is refreshed.
            stamp = package.stat() if package else None
            return project["updated_at"], stamp.st_ino if stamp else 0, stamp.st_mtime_ns if stamp else 0
        except (HTTPException, OSError):
            return None

    def current_proposal(project_id: str):
        with proposal_lock:
            item = proposals.get(project_id)
        if item and time.monotonic() < item[1] and item[3] == project_version(project_id):
            return item
        return None

    @app.get("/api/projects/{project_id}/cad-proposal")
    def latest_cad_proposal(project_id: str, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        item = current_proposal(project_id)
        return {"proposal_id": item[0], "updated_at": item[3][0]} if item else {}

    @app.get("/api/projects/{project_id}/cad-proposal/{proposal_id}")
    def cad_proposal(project_id: str, proposal_id: str) -> Response:
        item = current_proposal(project_id)
        if not item or item[0] != proposal_id:
            raise HTTPException(status_code=404, detail="Proposal unavailable")
        return Response(item[2], media_type="image/png", headers={"Cache-Control": "no-store"})

    def _agent_tool_failure_diagnostic(tool: str, result: dict[str, Any]) -> dict[str, Any]:
        """Normalize an invoke-tool failure for activity/timeline consumers."""
        raw_diagnostic = result.get("diagnostic")
        if isinstance(raw_diagnostic, dict):
            diagnostic = dict(raw_diagnostic)
        else:
            diagnostic = {}
        code = str(diagnostic.get("code") or result.get("code") or "tool_error")
        message = str(
            diagnostic.get("message")
            or result.get("message")
            or result.get("error")
            or f"{tool} failed."
        )
        remediation = diagnostic.get("remediation") or result.get("remediation")
        if not remediation:
            remediation = "Review the tool input and the returned error details before retrying."
        diagnostic.update({
            "code": code,
            "message": message,
            "remediation": str(remediation),
            "tool_name": str(diagnostic.get("tool_name") or tool),
        })
        return diagnostic

    def _agent_tool_failure_payload(tool: str, result: dict[str, Any]) -> dict[str, Any]:
        diagnostic = _agent_tool_failure_diagnostic(tool, result)
        return {
            "tool": tool,
            "error": diagnostic["message"],
            "code": diagnostic["code"],
            "message": diagnostic["message"],
            "remediation": diagnostic.get("remediation"),
            "diagnostic": diagnostic,
        }

    @app.get("/api/projects/{project_id}/cad-preview")
    def get_cad_preview(project_id: str):
        """Stream GLB (preferred) or STL preview from the project's .aieng package."""
        from fastapi.responses import Response
        from .. import cad_generation

        content, fmt = cad_generation.serve_cad_preview(active_settings, project_id)
        media_type = "model/gltf-binary" if fmt == "glb" else "model/stl"
        return Response(content=content, media_type=media_type)

    # ── live agent activity (Phase 2: external agents drive the workbench) ────

    @app.get("/api/agent-activity/stream")
    async def agent_activity_stream(request: Request):
        """SSE stream of live agent activity for the React UI to subscribe to.

        When an external agent (Claude Code/Codex/Copilot) forwards a tool call
        through /api/agent/invoke-tool, the resulting activity events are fanned
        out here so the UI can render them live (e.g. the CAD build animation).
        """
        import asyncio as _asyncio
        import json as _json
        import queue as _queue
        from fastapi.responses import StreamingResponse
        from .. import agent_activity

        async def gen():
            q = agent_activity.subscribe()
            try:
                yield f"data: {_json.dumps({'type': 'connected'})}\n\n"
                last_keepalive = 0.0
                while True:
                    if await request.is_disconnected():
                        break

                    emitted = False
                    try:
                        event = q.get_nowait()
                        emitted = True
                        yield f"data: {_json.dumps(event)}\n\n"
                    except _queue.Empty:
                        pass

                    now = _asyncio.get_running_loop().time()
                    if not emitted and now - last_keepalive >= 15:
                        # SSE comment keeps the connection alive through proxies.
                        last_keepalive = now
                        yield ": keepalive\n\n"

                    await _asyncio.sleep(0.25)
            except _asyncio.CancelledError:
                raise
            finally:
                agent_activity.unsubscribe(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/agent-activity/recent")
    def recent_agent_activity(
        project_id: str | None = None,
        limit: int = 50,
        since_ts: float | None = None,
    ) -> dict[str, Any]:
        """Return buffered live activity without publishing a new activity event."""
        from .. import agent_activity

        events = agent_activity.recent(project_id, limit=limit, since_ts=since_ts)
        latest_ts = None
        if events:
            try:
                latest_ts = max(float(event.get("ts") or 0.0) for event in events)
            except Exception:
                latest_ts = None
        return {
            "project_id": project_id,
            "count": len(events),
            "events": events,
            "latest_ts": latest_ts,
        }

    @app.post("/api/projects/{project_id}/undo")
    def undo_endpoint(project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Undo or redo the project's latest reversible CAD change."""
        from ..snapshots import undo

        return undo(active_settings, project_id, payload)

    @app.post("/api/agent/invoke-tool")
    def agent_invoke_tool(request: Request, payload: dict[str, Any] = Body(default=None)) -> dict[str, Any]:
        """Run a runtime tool on behalf of an external agent and publish activity.

        This is the bridge endpoint the MCP server forwards to when
        AIENG_BACKEND_URL is configured, so that the single backend process
        owns all state mutations AND emits the live UI events.

        Body: { "tool": "<tool.name>", "input": { ... } }
        """
        data = payload or {}
        tool = str(data.get("tool") or "").strip()
        inp = data.get("input") if isinstance(data.get("input"), dict) else {}
        if not tool:
            return {"status": "error", "code": "missing_tool", "message": "tool is required."}
        # The local adapter owns approval. Trust only the ASGI peer, not headers.
        if tool == "cad.edit_parameters" and not _is_loopback_peer(request):
            raise HTTPException(status_code=403, detail="Grouped edits require a local adapter.")

        return invoke(tool, inp)

    def is_preview(tool: str, inp: dict[str, Any]) -> bool:
        return (tool == "cad.validate_subpart" and inp.get("thumbnail") is True) or (
            tool == "cad.execute_build123d" and not inp.get("write_files", True)
        )

    def invoke_local_tool(tool: str, inp: dict[str, Any]) -> Any:
        # Before open_workbench there is no HTTP bridge. Keep runtime receipts
        # and share just the preview lifecycle with the app that will be served.
        if inp.get("project_id") and is_preview(tool, inp):
            return invoke(tool, inp, local=True)
        return _rt.invoke_tool(tool, inp)

    app.state.invoke_local_tool = invoke_local_tool

    def invoke(tool: str, inp: dict[str, Any], *, local: bool = False) -> dict[str, Any]:
        import time as _time
        from .. import agent_activity

        project_id = inp.get("project_id")
        unsaved = is_preview(tool, inp)
        visual = unsaved and tool == "cad.validate_subpart"
        call_id = f"call_{uuid.uuid4().hex}" if unsaved else f"call_{int(_time.time() * 1000)}"
        scoped = isinstance(project_id, str) and bool(project_id)
        version = project_version(project_id) if scoped and unsaved else None
        if scoped and (visual or tool == "cad.execute_build123d"):
            with proposal_lock:
                proposals.pop(project_id, None)
                if unsaved:
                    pending[project_id] = call_id
                else:
                    pending.pop(project_id, None)
        agent_activity.publish({
            "type": "tool_started",
            "call_id": call_id,
            "tool": tool,
            "project_id": project_id,
            **({"write_files": False} if visual else {}),
            # Surface the agent-written build123d code so the UI can show it live.
            "code_preview": (str(inp.get("code"))[:2000] if tool == "cad.execute_build123d" and not unsaved and inp.get("code") else None),
        })

        try:
            if not local and tool == "cad.execute_build123d":
                from .. import cad_generation

                def _on_progress(evt: dict[str, Any]) -> None:
                    agent_activity.publish({
                        "type": "cad_build_progress",
                        "call_id": call_id,
                        "project_id": project_id,
                        **evt,
                    })

                if not project_id:
                    result = {"status": "error", "code": "missing_project_id", "message": "project_id is required."}
                else:
                    result = cad_generation.execute_build123d_code(
                        active_settings, project_id, inp, on_progress=_on_progress
                    )
            else:
                result = _rt.invoke_tool(tool, inp)
                if not isinstance(result, dict):
                    result = {"status": "ok", "result": result}
        except KeyError:
            result = {"status": "error", "code": "tool_not_found", "message": f"tool not registered: {tool}"}
        except Exception as exc:  # noqa: BLE001
            result = {"status": "error", "code": "tool_exception", "message": f"{type(exc).__name__}: {exc}"}

        status = result.get("status", "ok") if isinstance(result, dict) else "ok"
        preview_url = result.get("preview_url") if isinstance(result, dict) else None
        preview_format = result.get("preview_format") if isinstance(result, dict) else None
        proposal_id = None
        show_proposal = False
        if unsaved and scoped:
            with proposal_lock:
                # A newer request or saved change supersedes an in-flight preview.
                if pending.get(project_id) == call_id:
                    pending.pop(project_id)
                    show_proposal = (
                        status == "ok" and (not visual or result.get("valid") is True)
                        and version is not None and version == project_version(project_id)
                    )
                    if show_proposal and result.get("thumbnail_png_base64"):
                        proposal_id = uuid.uuid4().hex
                        image = base64.b64decode(result["thumbnail_png_base64"])
                        proposals[project_id] = (proposal_id, time.monotonic() + 60, image, version)
                        if len(proposals) > 8:
                            proposals.pop(next(iter(proposals)))
        activity_result = {"code": result.get("code")} if visual else result
        agent_activity.publish({
            "type": "tool_completed",
            "call_id": call_id,
            "tool": tool,
            "project_id": project_id,
            "status": status,
            "preview_url": preview_url,
            "preview_format": preview_format,
            **({"write_files": False} if unsaved else {"topology_summary": result.get("topology_summary")}),
            **({"proposal_id": proposal_id, "updated_at": version[0]} if show_proposal else {}),
            "message": activity_result.get("message"),
        })
        if isinstance(result, dict) and status == "error":
            agent_activity.publish({
                "type": "tool_failed",
                "call_id": call_id,
                "project_id": project_id,
                **_agent_tool_failure_payload(tool, activity_result),
            })
        project_change_tools = {
            "cad.execute_build123d",
            "cad.refine",
            "cad.edit_parameter",
            "cad.edit_parameters",
            "cad.set_reference_image",
            "aieng.convert",
            "aieng.generate_preview",
            "aieng.refresh_semantics",
            "aieng.update_validation_status",
            "aieng.write_completeness_report",
            "aieng.write_evidence_scaffold",
            "cae.apply_setup_patch",
            "cae.generate_solver_input",
            "cae.write_mesh_handoff",
            "cae.import_solver_evidence",
            "cae.extract_solver_results",
            "cae.extract_field_regions",
            "postprocess.generate_computed_metrics",
            "postprocess.refresh_cae_summary",
        }
        # A failed solve can also return ok=True; require the terminal success status.
        completed = (
            tool in {"cae.run_solver", "aieng.convert"} and status == "completed" and result.get("ok") is True
        )
        if project_id and not unsaved and (completed or (status == "ok" and (preview_url or tool in project_change_tools))):
            with proposal_lock:
                proposals.pop(project_id, None)
                pending.pop(project_id, None)
            agent_activity.publish({
                "type": "project_changed",
                "call_id": call_id,
                "tool": tool,
                "project_id": project_id,
                "source": "agent.invoke_tool",
                "status": status,
                "preview_url": preview_url,
                "preview_format": preview_format,
            })
            if preview_url:
                agent_activity.publish({
                    "type": "viewer_asset_changed",
                    "call_id": call_id,
                    "tool": tool,
                    "project_id": project_id,
                    "source": "agent.invoke_tool",
                    "preview_url": preview_url,
                    "preview_format": preview_format,
                })
        return result

    @app.get("/api/projects/{project_id}/health-check")
    def get_project_health_check(project_id: str) -> dict[str, Any]:
        """Read-only health check for a project's readiness for Copilot Loop.

        Does not mutate the package, run solvers, or advance claims.
        """
        from .. import project_health

        return project_health.run_project_health_check(active_settings, project_id)
