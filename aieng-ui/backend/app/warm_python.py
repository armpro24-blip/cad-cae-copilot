"""One spare Python process with build123d already imported.

Starting Python and importing build123d is most of the time a parametric edit
takes. A spare does that ahead of the next CAD run. Each spare runs one script
and exits, so every run still gets a process no earlier script has touched.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Any

_IDLE_SECONDS = 600

# Reads one JSON argv from stdin, then behaves like `python script.py args`.
# End of input means the owner closed the pipe or died: exit without running.
_WAIT_THEN_RUN = """\
import json, os, sys, types
for name in ("build123d", *("bd_warehouse." + part for part in (
        "fastener", "bearing", "gear", "thread", "pipe", "flange", "sprocket"))):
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

_lock = threading.Lock()
_spare: subprocess.Popen | None = None
_spare_env: dict[str, str] | None = None
_idle: threading.Timer | None = None


def _take() -> tuple[subprocess.Popen | None, dict[str, str] | None]:
    global _spare, _spare_env, _idle
    with _lock:
        taken = _spare, _spare_env
        if _idle is not None:
            _idle.cancel()
        _spare = _spare_env = _idle = None
    return taken


def discard() -> None:
    """Stop the spare, if there is one."""
    spare, _ = _take()
    if spare is not None:
        spare.kill()
        spare.communicate()


def prepare(env: dict[str, str]) -> None:
    """Start a spare for the next run, unless one is waiting."""
    global _spare, _spare_env, _idle
    with _lock:
        if _spare is not None:
            return
        try:
            _spare = subprocess.Popen(
                [sys.executable, "-c", _WAIT_THEN_RUN], env=env, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError:
            return  # The next run starts its own process and reports the reason.
        _spare_env = env
        _idle = threading.Timer(_IDLE_SECONDS, discard)
        _idle.daemon = True
        _idle.start()


def popen(cmd: list[str], *, env: dict[str, str], **kwargs: Any) -> subprocess.Popen:
    """``subprocess.Popen([sys.executable, script, *args])``, on the spare when it fits."""
    spare, spare_env = _take()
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
