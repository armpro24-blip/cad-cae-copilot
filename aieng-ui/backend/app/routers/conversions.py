"""Convert one file for another program from the browser, without a project."""

from __future__ import annotations

import json
import re
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from ..analysis_convert import convert_file

KEEP_SECONDS = 24 * 3600


def register_conversion_routes(app: FastAPI, *, active_settings: Any) -> None:
    store = Path(active_settings.data_root) / "conversions"

    def keep(folder: Path) -> str:
        """Pack the result for the download, and drop results older than a day."""
        store.mkdir(parents=True, exist_ok=True)
        for old in store.glob("*.zip"):
            if old.stat().st_mtime < time.time() - KEEP_SECONDS:
                old.unlink(missing_ok=True)
        name = uuid.uuid4().hex
        # The comment holds the name that the download gets.
        with zipfile.ZipFile(store / f"{name}.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.comment = folder.name.encode("utf-8")[:60000]
            for path in sorted(folder.iterdir()):
                archive.write(path, path.name)
        return name

    @app.post("/api/conversions")
    async def convert(file: UploadFile = File(...), target: str = Form(...), file_case: int | None = Form(None),
                      accept_not_read: str = Form("[]"), k_factor: float | None = Form(None)) -> dict[str, Any]:
        """The answer of ``aieng.convert_file``, with a ``download`` id in place of the folder."""
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", file.filename or "")[-150:]
        try:
            accepted = json.loads(accept_not_read)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="accept_not_read must be a JSON list.") from exc
        with tempfile.TemporaryDirectory(prefix="aieng-convert-", ignore_cleanup_errors=True) as folder:
            source = Path(folder) / "in" / (name.strip(". ") or "file")
            source.parent.mkdir()
            with source.open("wb") as handle:
                while chunk := await file.read(1024 * 1024):
                    handle.write(chunk)
            said = await run_in_threadpool(convert_file, {
                "source_path": str(source), "target": target, "file_case": file_case, "accept_not_read": accepted,
                "k_factor": k_factor})
            if made := said.pop("path", None):
                said["download"] = await run_in_threadpool(keep, Path(made))
        return said

    def stored(name: str) -> Path:
        path = store / f"{name}.zip"
        if not re.fullmatch(r"[0-9a-f]{32}", name) or not path.is_file():
            raise HTTPException(status_code=404, detail="This result is no longer stored. Convert the file again.")
        return path

    @app.get("/api/conversions/{name}/model.step")
    def model(name: str) -> Response:
        """The STEP file alone, so that the workbench can open it."""
        with zipfile.ZipFile(stored(name)) as archive:
            step = next((n for n in archive.namelist() if n.endswith(".step")), None)
            if step is None:
                raise HTTPException(status_code=404, detail="This result holds no STEP file.")
            return Response(archive.read(step), media_type="model/step")

    @app.get("/api/conversions/{name}.zip")
    def download(name: str) -> FileResponse:
        path = stored(name)
        with zipfile.ZipFile(path) as archive:
            title = archive.comment.decode("utf-8", errors="replace") or "converted"
        return FileResponse(path, media_type="application/zip", filename=f"{title}.zip")
