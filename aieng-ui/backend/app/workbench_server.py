"""Serve the browser workbench from inside the MCP server process.

An installed package has no separate backend to start. ``aieng.open_workbench``
serves the FastAPI app the MCP server already built, on localhost and for as
long as the MCP server runs. Later tool calls are forwarded to it, which is what
makes the open page follow the agent's work.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

HOST = "127.0.0.1"
#: The browser keeps language and theme per address, so prefer the same port each time.
PREFERRED_PORT = 8000
PORTS_TO_TRY = 20

_PACKAGED_BUILD = Path(__file__).resolve().parent / "data" / "workbench"
_lock = threading.Lock()
_running: tuple[Any, threading.Thread, str] | None = None


def workbench_build(platform_root: Path) -> Path | None:
    """The built interface: a checkout's own build, else the one in the package."""
    for build in (platform_root / "frontend" / "dist", _PACKAGED_BUILD):
        if (build / "index.html").is_file():
            return build
    return None


def _bind() -> socket.socket:
    for port in (*range(PREFERRED_PORT, PREFERRED_PORT + PORTS_TO_TRY), 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows would share a busy port otherwise.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:  # Elsewhere a port just closed stays reserved; reopening must get the same address.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
            return sock
        except OSError:
            sock.close()
    raise OSError("no free local port for the workbench")


def serve(app: Any) -> str:
    """Start serving ``app`` once per process and return its address."""
    global _running
    import uvicorn
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    with _lock:
        if _running and _running[1].is_alive():
            return _running[2]
        sock = _bind()
        # The API can run code, so a web page must not reach it through a host
        # name that resolves to this machine (DNS rebinding).
        guarded = TrustedHostMiddleware(app, allowed_hosts=[HOST, "localhost"])
        server = uvicorn.Server(uvicorn.Config(
            guarded, log_level="warning", access_log=False, timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, args=([sock],), name="workbench", daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                server.should_exit = True
                raise RuntimeError("the workbench server did not start")
            time.sleep(0.02)
        url = f"http://{HOST}:{sock.getsockname()[1]}"
        _running = (server, thread, url)
        return url


def is_running() -> bool:
    return bool(_running and _running[1].is_alive())


def stop() -> None:
    """Stop serving; the MCP server calls this when its client disconnects."""
    global _running
    with _lock:
        if _running:
            server, thread, _ = _running
            server.should_exit = True
            thread.join(timeout=5)
            _running = None


def page_url(base: str, project_id: str | None, comparison: str | None = None) -> str:
    query = f"?{urlencode({'project': project_id})}" if project_id else ""
    return f"{base}/app/{query}" + (f"#compare={quote(comparison, safe='')}" if comparison else "")


def show_in_open_window(base: str, project_id: str) -> bool:
    """Switch a workbench that is already open, wherever it is, instead of adding a tab."""
    request = Request(f"{base}/api/workbench/show/{quote(project_id, safe='')}", method="POST")
    try:
        with urlopen(request, timeout=5) as response:  # noqa: S310 - our own local address
            return json.load(response)["windows"] > 0
    except Exception:  # noqa: BLE001 - an older backend; the caller opens the browser
        return False


def open_in_browser(url: str) -> bool:
    try:
        return webbrowser.open(url)
    except Exception:  # noqa: BLE001 - no usable browser; the caller still returns the address
        return False
