"""The server answers first and loads the CAD libraries behind it.

On Windows a native library that loads while another thread blocks reading fd 0
never finishes loading: 2 of 2 trials hung with stdin on fd 0, and 2 of 2
loaded in 2 s with the pipe moved off it.
"""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app import mcp_server

_BACKEND = Path(__file__).resolve().parents[1]
_CHILD = """
import os, sys, threading, time
sys.path.insert(0, {backend!r})
from app.mcp_server import _reserve_stdin_for_protocol
_reserve_stdin_for_protocol()
got = []
reader = threading.Thread(target=lambda: got.append(sys.stdin.buffer.readline()), daemon=True)
reader.start()
time.sleep(0.5)                       # the reader now blocks, as the SDK's does
assert os.read(0, 1) == b""           # fd 0 no longer waits for the client
import numpy, numpy.linalg
print("loaded", flush=True)
reader.join(30)
print(got[0].decode().strip(), flush=True)
os._exit(0)
"""


def test_native_libraries_load_while_the_server_waits_for_the_client() -> None:
    pytest.importorskip("numpy")
    proc = subprocess.Popen([sys.executable, "-c", _CHILD.format(backend=str(_BACKEND))],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    kill = threading.Timer(90, proc.kill)
    kill.start()
    try:
        assert proc.stdout.readline().strip() == "loaded"
        proc.stdin.write("message\n")
        proc.stdin.flush()
        assert proc.stdout.readline().strip() == "message"
    finally:
        kill.cancel()
        proc.kill()
        proc.communicate()


def test_tool_calls_wait_until_the_libraries_are_loaded(monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(mcp_server, "_preload_native_runtime", lambda: release.wait(30))

    mcp_server._preload_native_runtime_in_background()
    assert not mcp_server._native_stack_loaded.wait(0.05)
    release.set()
    assert mcp_server._native_stack_loaded.wait(10)


def test_a_failed_load_does_not_block_tool_calls(monkeypatch) -> None:
    def fail() -> None:
        raise SystemExit

    monkeypatch.setattr(mcp_server, "_preload_native_runtime", fail)
    mcp_server._preload_native_runtime_in_background()
    assert mcp_server._native_stack_loaded.wait(10)
