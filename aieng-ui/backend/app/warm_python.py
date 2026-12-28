"""Spare Python processes with the CAD libraries already imported.

Starting Python and importing them is most of the time a parametric edit takes.
A spare does that ahead of the next run. Each spare runs one script and exits,
so every run still gets a process no earlier script has touched.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Any

_IDLE_SECONDS = 600

# Imports the modules named in argv, reads one JSON argv from stdin, then behaves
# like `python script.py args`.
# End of input means the owner closed the pipe or died: exit without running.
_WAIT_THEN_RUN = """\
import json, os, sys, types
for name in sys.argv[1:]:
    try:
        __import__(name)
    except Exception:
        pass  # The script reports a missing module itself, if it needs it.
line = sys.stdin.readline()
if not line:
    os._exit(0)
null = os.open(os.devnull, os.O_RDONLY)
os.dup2(null, 0)
sys.stdin = open(os.devnull)
sys.argv = json.loads(line)
sys.path[0] = os.path.dirname(sys.argv[0])
main = types.ModuleType("__main__")
main.__file__ = sys.argv[0]
sys.modules["__main__"] = main
with open(sys.argv[0], encoding="utf-8") as script:
    code = compile(script.read(), sys.argv[0], "exec")
exec(code, main.__dict__)
"""


class WarmPython:
    """At most one waiting process that has imported ``modules``."""

    def __init__(self, *modules: str) -> None:
        self._modules = modules
        self._lock = threading.Lock()
        self._spare: subprocess.Popen | None = None
        self._spare_env: dict[str, str] | None = None
        self._idle: threading.Timer | None = None

    def _take(self) -> tuple[subprocess.Popen | None, dict[str, str] | None]:
        with self._lock:
            taken = self._spare, self._spare_env
            if self._idle is not None:
                self._idle.cancel()
            self._spare = self._spare_env = self._idle = None
        return taken

    def discard(self) -> None:
        """Stop the spare, if there is one."""
        spare, _ = self._take()
        if spare is not None:
            spare.kill()
            spare.communicate()

    def prepare(self, env: dict[str, str]) -> None:
        """Start a spare for the next run, unless one is waiting."""
        with self._lock:
            if self._spare is not None:
                return
            try:
                self._spare = subprocess.Popen(
                    [sys.executable, "-c", _WAIT_THEN_RUN, *self._modules], env=env, text=True,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError:
                return  # The next run starts its own process and reports the reason.
            self._spare_env = env
            self._idle = threading.Timer(_IDLE_SECONDS, self.discard)
            self._idle.daemon = True
            self._idle.start()

    def popen(self, cmd: list[str], *, env: dict[str, str], **kwargs: Any) -> subprocess.Popen:
        """``subprocess.Popen([sys.executable, script, *args])``, on the spare when it fits."""
        spare, spare_env = self._take()
        if spare is not None:
            if spare_env == env and spare.poll() is None:
                try:
                    spare.stdin.write(json.dumps(cmd[1:]) + "\n")
                    spare.stdin.close()
                    spare.stdin = None
                    spare.args = cmd
                    return spare
                except OSError:
                    pass  # It died between the check and the write.
            spare.kill()
            spare.stdin = None
            spare.communicate()
        return subprocess.Popen(cmd, env=env, **kwargs)


builds = WarmPython("build123d", *("bd_warehouse." + part for part in (
    "fastener", "bearing", "gear", "thread", "pipe", "flange", "sprocket")))
# The interference check needs only the geometry kernel.
checks = WarmPython("OCP")
