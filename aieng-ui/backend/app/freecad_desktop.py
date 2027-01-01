"""One operator-selected native document per local MCP server; no listener or add-on."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Lock
import time
from uuid import uuid4

from .cad_convert import _freecad_command, _freecad_launch


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Desktop:
    def __init__(self, source: str):
        self.source = Path(source)
        self.lock = Lock()
        self.process = None
        self.key = uuid4().hex

    def _open(self):
        from .freecad_desktop_macro import MACRO

        source = self.source
        if (not source.is_absolute() or source.drive.startswith("\\\\") or source.suffix.lower() != ".fcstd"
                or not source.is_file() or source.resolve() != source):
            raise ValueError("Select one trusted, local FCStd file at server startup.")
        command, reason = _freecad_command()
        if not command:
            raise ValueError(reason)
        gui = command.with_name("FreeCAD.exe" if os.name == "nt" else "FreeCAD")
        if not gui.is_file():
            raise ValueError("No sibling FreeCAD desktop executable.")
        self.folder = Path(tempfile.mkdtemp(prefix="aieng-desktop-"))
        self.copy = self.folder / "input.FCStd"
        shutil.copyfile(source, self.copy)
        self.revision = _digest(self.copy)
        script = self.folder / "session.FCMacro"
        script.write_text(MACRO, encoding="utf-8")
        args, options = _freecad_launch(gui, self.folder, script)
        self.process = subprocess.Popen(args, **options, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _wait(self, name):
        limit = time.monotonic() + 40
        path = self.folder / name
        while not path.exists():
            if (self.folder / "done.json").exists():
                return self._result()
            if self.process.poll() is not None or time.monotonic() >= limit:
                raise ValueError("No confirmed desktop reply. Inspect session state; do not repeat an edit.")
            time.sleep(0.1)
        if name == "done.json":
            return self._result()
        return json.loads(path.read_text(encoding="utf-8"))

    def _result(self):
        reply = json.loads((self.folder / "done.json").read_text(encoding="utf-8"))
        if reply.get("status") == "completed":
            out = self.folder / "revision.FCStd"
            reply.update(path=str(out), sha256=_digest(out), original_unchanged=_digest(self.source) == self.revision)
        return reply

    def __call__(self, args):
        with self.lock:
            try:
                if self.process is None:
                    if args:
                        raise ValueError("Inspect the selected document first.")
                    self._open()
                result = self._dispatch(args)
                return dict(result, session=self.key, source=self.source.name, revision=self.revision, unit="mm")
            except (OSError, ValueError, TypeError, OverflowError) as exc:
                return {"status": "error", "code": "desktop_session", "message": str(exc)}

    def _dispatch(self, args):
        edit = self.folder / "edit.json"
        if (self.folder / "done.json").exists() or edit.exists():
            if args:
                raise ValueError("Session already used. Query without arguments for the outcome.")
            return self._wait("done.json")
        state = self._wait("ready.json")
        if state.get("status") != "ready" or self.process.poll() is not None:
            raise ValueError(state.get("message", "The desktop session is closed."))
        if not args:
            return state
        if args.get("session") != self.key:
            raise ValueError("Expected this session.")
        payload = {k: v for k, v in args.items() if k != "session"}
        changes = payload["changes"] if set(payload) == {"changes"} else [payload]
        if not isinstance(changes, list) or not 1 <= len(changes) <= 12:
            raise ValueError("Submit one to twelve dimensions.")
        available = {(row["object"], row["property"]) for row in state["dimensions"]}
        for change in changes:
            if not isinstance(change, dict) or set(change) != {"object", "property", "mm"}:
                raise ValueError("Expected object, property and mm.")
            target = change["object"], change["property"]
            if target not in available:
                raise ValueError("Choose each listed dimension at most once.")
            available.remove(target)
            value = change["mm"]
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("Expected a finite positive length in mm.")
        if _digest(self.source) != self.revision or _digest(self.copy) != self.revision:
            raise ValueError("Document changed. Start over from the current revision.")
        request = edit.with_suffix(".tmp")
        with request.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream)
        request.rename(edit)
        return self._wait("done.json")
