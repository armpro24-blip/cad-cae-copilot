"""Project artifact and conversion routes.

The chat-session, chat-message, agent-event and mcp/* routes that lived here
served the in-app chat removed in the MCP-first cutover; they were deleted in
the 2026-12 trim (#579). Agent runs still write chat rows through app_context.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from ..legacy_app_symbols import sync_main_symbols


def _sync_main_symbols() -> None:
    sync_main_symbols(globals())


def register_project_chat_routes(
    app: FastAPI,
    *,
    active_settings: Any,
    db_path: Any,
    app_context: Any,
) -> None:
    _sync_main_symbols()

    @app.get("/api/projects/{project_id}/artifact")
    def get_project_artifact(project_id: str, path: str = "") -> dict[str, Any]:
        """Read a single artifact from the project's .aieng package.

        Phase 26 — evidence review groundwork. Read-only. Does NOT execute
        solvers, mutate packages, or advance claims.

        Query parameters:
            path: Artifact path inside the package, e.g.
                  ``results/computed_metrics.json``. Must be a relative path
                  with forward slashes; leading ``/``, backslashes, ``.``,
                  and ``..`` segments are rejected with 400.

        Returns:
            ``{path, exists, media_type, size_bytes?, parsed_json?, text?, warnings}``.
            ``exists=false`` returns 200, not 404, so callers can probe
            artifact presence without exception handling. The package
            itself missing returns 404.
        """
        if not _is_safe_artifact_path(path):
            raise HTTPException(
                status_code=400,
                detail=(
                    "invalid artifact path: must be a relative archive path "
                    "with no leading '/', no '..' segments, and no backslashes"
                ),
            )
        project = get_project(active_settings, project_id)
        package_path = resolve_project_path(
            active_settings, project_id, project.get("aieng_file")
        )
        if package_path is None or not package_path.exists():
            raise HTTPException(status_code=404, detail=".aieng package not found")
        return _read_artifact_from_package(package_path, path)

    @app.post("/api/projects/{project_id}/solver-input")
    def import_solver_input(
        project_id: str,
        payload: dict[str, Any] = Body(default=None),
    ) -> dict[str, Any]:
        """Import a CalculiX `.inp` solver input deck into the package.

        Phase 29 — closes the biggest functional gap in the vertical CAE MVP
        (the runtime previously required a pre-existing deck inside the
        package). This endpoint writes a caller-supplied deck to the
        canonical run path so ``cae.run_solver`` and ``cae.prepare_solver_run``
        can find it.

        Import only. Does NOT execute the solver, generate a mesh, generate a
        deck, or validate physical correctness. The minimal parse below just
        scans for CalculiX keyword lines so obviously empty or wrong-format
        bodies are rejected with a 400.

        Body:
            ``text`` (str, required): the `.inp` content as utf-8 text.
            ``run_id`` (str, optional): defaults to ``"run_001"``.
                Must match ``^[a-zA-Z0-9_-]{1,64}$``.
            ``overwrite`` (bool, optional): defaults to ``True``.

        Returns:
            ``{ok, package_path, artifact, keyword_count, keywords, warnings}``.
            The deck lands at ``simulation/runs/{run_id}/solver_input.inp``.
        """
        body = payload or {}
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(
                status_code=400,
                detail="body must contain a non-empty 'text' string with the .inp content",
            )
        size_bytes = len(text.encode("utf-8"))
        if size_bytes > _SOLVER_INPUT_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"solver input deck {size_bytes} bytes exceeds cap "
                    f"{_SOLVER_INPUT_MAX_BYTES}"
                ),
            )
        run_id = str(body.get("run_id") or "run_001")
        if not _is_safe_run_id(run_id):
            raise HTTPException(
                status_code=400,
                detail=(
                    "run_id must match ^[a-zA-Z0-9_-]{1,64}$ "
                    "(no path separators, no traversal)"
                ),
            )
        overwrite = bool(body.get("overwrite", True))

        parse = _parse_calculix_input_deck(text)
        if parse["keyword_count"] == 0:
            raise HTTPException(
                status_code=400,
                detail=(
                    "no CalculiX keywords found in body 'text'; "
                    "expected at least one line starting with '*'"
                ),
            )

        project = get_project(active_settings, project_id)
        package_path = resolve_project_path(
            active_settings, project_id, project.get("aieng_file")
        )
        if package_path is None or not package_path.exists():
            raise HTTPException(status_code=404, detail=".aieng package not found")

        artifact_path = f"simulation/runs/{run_id}/solver_input.inp"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".inp", delete=False, encoding="utf-8", newline=""
        ) as fh:
            fh.write(text)
            tmp_path = Path(fh.name)
        try:
            try:
                artifact = write_artifact_to_package(
                    package_path,
                    artifact_path,
                    tmp_path,
                    overwrite=overwrite,
                )
            except FileExistsError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            tmp_path.unlink(missing_ok=True)

        artifact["kind"] = "solver_input"
        artifact["role"] = "solver_input_deck"
        artifact["size_bytes"] = size_bytes
        artifact.pop("source_path", None)

        return {
            "ok": True,
            "package_path": str(package_path),
            "run_id": run_id,
            "artifact": artifact,
            "keyword_count": parse["keyword_count"],
            "keywords": parse["keywords"],
            "warnings": parse["warnings"],
        }

    @app.post("/api/projects/{project_id}/artifact/diff")
    def diff_project_artifact(
        project_id: str,
        payload: dict[str, Any] = Body(default=None),
    ) -> dict[str, Any]:
        """Compute changed JSON pointer paths between two arbitrary JSON values.

        Phase 26 — paired with the artifact read endpoint so callers can
        capture before/after JSON snapshots themselves and ask the server
        for a structural diff. Pure computation; no package access.

        Body:
            ``{"before": <any>, "after": <any>}``

        Returns:
            ``{"changed_paths": [...], "added_paths": [...], "removed_paths": [...]}``.
            Paths are RFC-6901 JSON pointers.
        """
        get_project(active_settings, project_id)
        body = payload or {}
        if "before" not in body or "after" not in body:
            raise HTTPException(
                status_code=400,
                detail="body must contain both 'before' and 'after' keys",
            )
        changed, added, removed = _json_diff_paths(body["before"], body["after"])
        return {
            "changed_paths": changed,
            "added_paths": added,
            "removed_paths": removed,
        }

    @app.post("/api/projects/{project_id}/import-aieng")
    def import_project(project_id: str) -> dict[str, Any]:
        result = import_aieng_file(active_settings, project_id)
        audit_meta = write_audit_log(active_settings, project_id, "import", result)
        return {**result, **audit_meta}

    @app.post("/api/projects/{project_id}/validate")
    def validate_project(project_id: str) -> dict[str, Any]:
        result = validate_aieng_file(active_settings, project_id)
        audit_meta = write_audit_log(active_settings, project_id, "validate", result)
        return {**result, **audit_meta}

    @app.post("/api/projects/{project_id}/convert")
    def convert_project(project_id: str) -> dict[str, Any]:
        result = convert_asset(active_settings, project_id)
        audit_meta = write_audit_log(active_settings, project_id, "convert", result)
        return {**result, **audit_meta}
