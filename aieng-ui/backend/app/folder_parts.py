"""A folder of STEP files as one table: size, volume, weight, and which files hold the same shape.

Run as a script it prints one line of JSON for each file named on the command line, so a file that stops
OpenCASCADE costs its own row and not the table.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

MAX_FILES = 300
_TIMEOUT_S = 300


def measure(path: str) -> dict[str, Any]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone or not reader.TransferRoots():
        return {"problem": "The STEP file could not be read."}
    shape, bodies = reader.OneShape(), 0
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    while solids.More():
        bodies += 1
        solids.Next()
    if not bodies:
        return {"problem": "The file holds no solid body."}
    box, mass, skin = Bnd_Box(), GProp_GProps(), GProp_GProps()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    BRepGProp.VolumeProperties_s(shape, mass)
    BRepGProp.SurfaceProperties_s(shape, skin)
    corners = box.Get()
    return {"size_mm": [round(corners[i + 3] - corners[i], 2) for i in range(3)], "bodies": bodies,
            "volume_mm3": round(mass.Mass(), 1),
            # These stay the same wherever the part sits and however it is turned.
            "shape": [mass.Mass(), skin.Mass(), *sorted(mass.PrincipalProperties().Moments())]}


def _same(a: list[float], b: list[float]) -> bool:
    return all(abs(x - y) <= 1e-4 * max(abs(x), abs(y)) for x, y in zip(a, b))


def folder_rows(folder: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """A row for each STEP file below ``folder``, and the names of the files that are no STEP."""
    from .process_limits import run_limited

    found = sorted((p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(("~$", "."))),
                   key=lambda p: str(p).casefold())
    files = [p for p in found if p.suffix.lower() in (".step", ".stp")]
    if not files:
        raise ValueError("No STEP file is in this folder.")
    if len(files) > MAX_FILES:
        raise ValueError(f"The folder holds {len(files)} STEP files. At most {MAX_FILES} fit in one table.")
    rows: list[dict[str, Any]] = []
    until = time.monotonic() + _TIMEOUT_S
    while len(rows) < len(files):
        left = files[len(rows):]
        try:
            said = run_limited([sys.executable, str(Path(__file__)), *map(str, left)], capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=max(1.0, until - time.monotonic()),
                               memory_mb=4096, label="parts table").stdout
            stopped = "OpenCASCADE stopped on this file."
        except subprocess.TimeoutExpired as exc:
            said, stopped = exc.stdout or b"", "Not read in time."
        for line in (raw for raw in said.decode("utf-8", "replace").splitlines() if raw.startswith('{"')):
            rows.append(json.loads(line))
        if stopped == "Not read in time.":
            rows += [{"problem": stopped} for _ in files[len(rows):]]
        elif len(rows) < len(files):
            rows.append({"problem": stopped})
    for i, row in enumerate(rows):
        row["file"] = files[i].relative_to(folder).as_posix()
        if "shape" in row and (twin := next((r for r in rows[:i] if "shape" in r and _same(r["shape"], row["shape"])), None)):
            row["same_as"] = twin.get("same_as", twin["file"])
    for row in rows:
        row.pop("shape", None)
    return rows, [p.relative_to(folder).as_posix() for p in found if p not in files]


if __name__ == "__main__":
    for name in sys.argv[1:]:
        try:
            print(json.dumps(measure(name)), flush=True)
        except Exception as exc:  # The next file still has to be read.
            print(json.dumps({"problem": str(exc)[:200] or type(exc).__name__}), flush=True)
