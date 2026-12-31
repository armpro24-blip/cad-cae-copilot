"""Compare two revisions of a part from the browser, without a project."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from ..cad_import import READABLE
from ..cad_convert import PROGRAMS, CadConvertError, plain_name, to_step

SECONDS = 300
# Started as its own process and never imported here: it needs the CAD kernel, and the server also runs without one.
PROGRAM = Path(__file__).parents[1] / "step_diff.py"


def _as_step(source: Path, target: Path) -> dict[str, Any] | None:
    """Write the file as STEP, or say why it cannot be read."""
    suffix = plain_name(source).suffix.lower()
    if suffix in (".step", ".stp"):
        target.write_bytes(source.read_bytes())
        return None
    if suffix not in PROGRAMS.keys() | READABLE:
        return {"code": "file_type"}
    try:
        target.write_bytes(to_step(source)[0])
    except CadConvertError as exc:
        return {"code": exc.code, "message": str(exc), **exc.details}
    return None


def compare_files(old: Path, new: Path) -> str:
    """The answer of ``step_diff.compare`` as JSON text. It can hold several megabytes of triangles."""
    with tempfile.TemporaryDirectory(prefix="aieng-compare-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        steps = {"old": folder / "old.step", "new": folder / "new.step"}
        with ThreadPoolExecutor(2) as pool:  # reading a native part can take half a minute
            problems = list(pool.map(_as_step, (old, new), steps.values()))
        for side, problem in zip(steps, problems):
            if problem:
                return json.dumps({"status": "error", "side": side, **problem})
        answer = folder / "answer.json"
        try:
            ran = subprocess.run([sys.executable, "-I", str(PROGRAM), str(steps["old"]), str(steps["new"]), str(answer)],
                                 capture_output=True, stdin=subprocess.DEVNULL, timeout=SECONDS, cwd=folder)
        except subprocess.TimeoutExpired:
            return json.dumps({"status": "error", "code": "too_long"})
        if ran.returncode or not answer.is_file():
            return json.dumps({"status": "error", "code": "stopped"})
        return answer.read_text(encoding="utf-8")


def register_comparison_routes(app: FastAPI) -> None:
    @app.post("/api/comparisons")
    async def compare(old: UploadFile = File(...), new: UploadFile = File(...)) -> Response:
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
            return Response(await run_in_threadpool(compare_files, *paths), media_type="application/json")
