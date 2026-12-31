"""Compare two revisions of a part from the browser, without a project."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from ..file_compare import compare_files, stored


def register_comparison_routes(app: FastAPI, *, active_settings: Any) -> None:
    @app.post("/api/comparisons")
    async def compare(old: UploadFile = File(...), new: UploadFile = File(...)) -> JSONResponse:
        with tempfile.TemporaryDirectory(prefix="aieng-compare-", ignore_cleanup_errors=True) as folder:
            paths = []
            for side, file in (("old", old), ("new", new)):
                name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", file.filename or "")[-150:].strip(". ")
                path = Path(folder) / side / (name or "file")
                path.parent.mkdir()
                with path.open("wb") as handle:
                    while chunk := await file.read(1024 * 1024):
                        handle.write(chunk)
                paths.append(path)
            return JSONResponse(await run_in_threadpool(compare_files, *paths))

    @app.get("/api/comparisons/{name}")
    def kept(name: str) -> FileResponse:
        """What ``aieng.compare_files`` found, with its triangles."""
        path = stored(Path(active_settings.data_root) / "comparisons", name)
        if path is None:
            raise HTTPException(status_code=404, detail="This comparison is no longer stored. Compare the files again.")
        return FileResponse(path, media_type="application/json")
