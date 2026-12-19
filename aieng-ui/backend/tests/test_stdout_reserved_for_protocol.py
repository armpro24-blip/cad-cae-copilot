"""Over stdio, only the protocol may reach stdout; native code's prints go to stderr.

gmsh's 3D boundary recovery printf()s to fd 1 regardless of `General.Terminal`
(measured: 1402 lines during one mesh of a 1018-face STEP part), and over stdio
every such line is an invalid JSON-RPC frame to the client.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
_CHILD = """
import os, sys
sys.path.insert(0, {backend!r})
from app.mcp_server import _reserve_stdout_for_protocol
_reserve_stdout_for_protocol()
os.write(1, b"native-noise\\n")          # what gmsh's printf does
sys.stdout.buffer.write(b'{{"jsonrpc":"2.0"}}\\n')   # what the SDK does
sys.stdout.buffer.flush()
"""


def test_native_writes_to_fd1_land_in_stderr_and_the_protocol_keeps_stdout() -> None:
    proc = subprocess.run([sys.executable, "-c", _CHILD.format(backend=str(_BACKEND))],
                          capture_output=True, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-2000:]
    assert proc.stdout.decode().splitlines() == ['{"jsonrpc":"2.0"}']
    assert "native-noise" in proc.stderr.decode(errors="replace")
