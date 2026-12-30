"""Refuse a solve that would push the computer into its page file."""
from __future__ import annotations

import math
import re
import sys
from pathlib import Path

#: Smaller solves always run. A slightly low estimate must not block everyday work.
ALWAYS_RUN_GB = 4.0
_NODE_BLOCK = re.compile(rb"^\*NODE[ \t]*(?:,[^\r\n]*)?\r?\n([^*]*)", re.IGNORECASE | re.MULTILINE)
_uses_pardiso = False


class SolverMemoryError(RuntimeError):
    """The solve needs more memory than is free."""


def available_gb() -> float | None:
    """Physical memory programs can still get, or None where it cannot be read."""
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in (
                    "total", "available", "page_total", "page_available", "virtual_total",
                    "virtual_available", "extended")]

        status = Status(length=ctypes.sizeof(Status))
        return status.available / 2**30 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
    try:
        found = re.search(r"MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text())
    except OSError:
        return None
    return int(found[1]) / 2**20 if found else None


def note_solver(log: str) -> None:
    """Remember that this CalculiX uses PARDISO, which needs more memory than SPOOLES."""
    global _uses_pardiso
    _uses_pardiso = _uses_pardiso or "pardiso solver" in log


def estimated_gb(nodes: int) -> float:
    """Memory of a static C3D10 solve, from the fill of a sparse 3D factorization (n^(4/3)).

    Fitted to peak memory measured on 13 decks of 10,000 to 237,000 nodes. It is the lower side:
    a solid block needs about 1.4 times as much as the brackets and plates it was fitted to.
    """
    fill = (nodes / 1000) ** (4 / 3)
    return 1.1 + 0.0067 * fill if _uses_pardiso else 0.004 * fill


def require_memory(deck: bytes) -> None:
    nodes = sum(block.count(b"\n") for block in _NODE_BLOCK.findall(deck))
    need = estimated_gb(nodes)
    free = available_gb() if need > ALWAYS_RUN_GB else None
    if free is None or need <= free:
        return
    # Nodes grow with 1/size^3, so memory grows with 1/size^4.
    coarser = math.ceil(10 * (need / max(free, 1.0)) ** 0.25 + 0.5) / 10
    raise SolverMemoryError(
        f"Not started: this mesh has {nodes:,} nodes and needs about {need:.0f} GB of memory or more, and "
        f"{free:.0f} GB is free. Solving it would slow the whole computer down. Use a mesh size about "
        f"{coarser:g} times larger, or close other programs or wait for another solve to end, then try again.")
