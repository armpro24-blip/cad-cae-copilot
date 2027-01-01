"""Local comparison for two trusted, freshly generated linear shell decks."""
from __future__ import annotations

import ctypes
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

from .process_limits import contain
from .runtime_tool_registry import resolve_ccx_command

_slot = threading.Lock()
_JOB_MB = 512
_TIMEOUT = 20
_MIB = 1 << 20


def _requests(deck: str, corners: set[int], clamp: set[int]) -> str:
    if len(deck) > _MIB:
        raise ValueError("Reduce the comparison deck to 1 MiB or less.")
    counts = {"*NODE": 0, "*ELEMENT": 0}
    section = ""
    for line in deck.splitlines():
        first = line.partition(",")[0]
        if first.startswith("*"):
            section = first
        elif section in counts:
            counts[section] += 1
            if not 1 <= int(first) <= 100000:
                raise ValueError("Comparison needs node and element IDs in 1..100000.")
    if counts["*NODE"] > 10000 or counts["*ELEMENT"] > 4096:
        raise ValueError("Reduce the model to at most 10000 nodes and 4096 triangles.")
    output = "*NODE FILE\nU, RF\n*END STEP\n"
    if not deck.endswith(output) or deck.count("*STEP\n") != 1:
        raise ValueError("Expected one generated CalculiX shell step with U, RF output.")
    sets = ["*NSET,NSET=CORNERS", *map(str, sorted(corners)),
            "*NSET,NSET=CLAMP", *map(str, sorted(clamp)), "*STEP"]
    requests = "*NODE PRINT,NSET=CORNERS\nU\n*NODE PRINT,NSET=CLAMP,TOTALS=YES\nRF\n*END STEP\n"
    return deck.removesuffix(output).replace("*STEP", "\n".join(sets)) + requests


def _reserve(extra_mb: int) -> None:
    if os.name == "nt":
        # MEMORYSTATUSEX: length/load, total/available pairs for physical, commit and virtual.
        status = (ctypes.c_ulonglong * 8)()
        status[0] = ctypes.sizeof(status)
        if (not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
                or min(status[2], status[4], status[6]) < (9216 + extra_mb) * _MIB):
            raise ValueError("Insufficient Windows memory; preserve 9 GiB physical, commit and virtual free.")


def _run(cmd: list[str], deck: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "shell.inp").write_text(deck, encoding="ascii")
        argv = [*cmd, "shell"]
        windows = os.name == "nt"
        flags = 0
        if windows:
            # Do not let a .cmd/conda launcher spawn CCX before Job assignment.
            gate = ("import sys, subprocess; sys.stdin.read(1)=='1' or sys.exit(1); "
                    "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))")
            argv = [sys.executable, "-I", "-S", "-c", gate, *argv]
            flags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS
        env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        log = root / "shell.log"
        with log.open("wb") as stream:
            _reserve(_JOB_MB)
            proc = subprocess.Popen(argv, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                    stdin=subprocess.PIPE if windows else subprocess.DEVNULL,
                                    creationflags=flags, start_new_session=not windows)
            job = contain(proc, _JOB_MB)
            try:
                if windows:
                    proc.stdin.write(b"1")
                    proc.stdin.close()
                deadline = time.monotonic() + _TIMEOUT
                while True:
                    _reserve(64)
                    if sum(p.stat().st_size for p in root.iterdir()) > 16 * _MIB:
                        raise ValueError("Comparison exceeded 16 MiB output budget; reduce the model.")
                    if time.monotonic() >= deadline:
                        raise ValueError(f"CalculiX timed out after {_TIMEOUT}s; reduce the model.")
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                if job.cap_hit():
                    raise ValueError(f"CalculiX exceeded the {_JOB_MB} MiB memory limit; reduce the model.")
            finally:
                job.close()
                if not windows and proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        output = log.read_text(errors="replace")
        if re.search(r"warning|fatal|\berror\b|singular|zero pivot", output, re.I):
            raise ValueError("CalculiX warning or error; check shell properties, mesh and restraints.")
        if proc.returncode or "Job finished" not in output:
            raise ValueError(f"CalculiX did not finish (exit {proc.returncode}); check the launcher and model.")
        dat = root / "shell.dat"
        if not dat.is_file():
            raise ValueError("Missing CalculiX DAT; check support for NODE PRINT.")
        return dat.read_text(encoding="ascii")


def _read(dat, corners, clamp, normal):
    def vector(values):
        xyz = tuple(map(float, values))
        if len(xyz) != 3 or not all(map(math.isfinite, xyz)):
            raise ValueError
        return xyz

    def project(xyz):
        value = sum(a * b for a, b in zip(xyz, normal))
        if not math.isfinite(value):
            raise ValueError
        return value

    rows = iter(line.strip() for line in dat.splitlines() if line.strip())

    def header(label):
        name, _, timestamp = next(rows).partition(" and time ")
        if name != label or float(timestamp) != 1.0:
            raise ValueError

    def block(label, ids):
        header(label)
        result = {}
        for _ in ids:
            node, *values = next(rows).split()
            result[int(node)] = vector(values)
        if result.keys() != ids:
            raise ValueError
        return result

    try:
        if next(rows).replace(" ", "") != "STEP1" or next(rows).split() != ["INCREMENT", "1"]:
            raise ValueError
        u = block("displacements (vx,vy,vz) for set CORNERS", corners)
        rf = block("forces (fx,fy,fz) for set CLAMP", clamp)
        header("total force (fx,fy,fz) for set CLAMP")
        total = vector(next(rows).split())
        if next(rows, None) is not None:
            raise ValueError
        projected = {n: project(v) for n, v in u.items()}
        force = project(total)
        components = list(zip(*rf.values(), strict=True))
        sums = list(map(math.fsum, components))
    except (ValueError, StopIteration, OverflowError) as exc:
        raise ValueError("Invalid or incomplete CalculiX DAT; check finite corner U and clamp RF totals.") from exc

    magnitude, node = max((math.hypot(*u[n]), n) for n in corners & clamp)
    scale = max(math.hypot(*u[n]) for n in corners - clamp)
    # Some CCX builds report tiny clamp residuals. Allow one binary64
    # spacing at the free response scale, independent of the model units.
    if not math.isfinite(scale) or magnitude > math.ulp(scale):
        raise ValueError(
            f"Nonzero displacement at a clamped corner: node {node}, U={u[node]}, "
            f"|U|={magnitude}, max free corner |U|={scale}; check restraints and DAT output."
        )
    for values, summed, printed in zip(components, sums, total):
        # CCX prints seven significant digits. Allow half a last place per
        # component, including the total, even when large opposing terms cancel.
        tolerance = math.fsum(0.5 * 10.0 ** (math.floor(math.log10(abs(x))) - 6)
                              for x in (*values, printed) if x)
        if abs(summed - printed) > tolerance:
            raise ValueError("Clamp RF sum disagrees with the DAT total; check solver output.")
    return projected, force


def compare(s3: str, s6: str, *, node_ids: list[int], normal: tuple[float, float, float],
            clamped: list[int], applied: float, held_s3: float, held_s6: float) -> dict:
    """Compare signed normal response at original corners, not mesh convergence.

    Only accepts trusted _write_shell_inp output. Held loads are signed shares
    applied directly to clamped nodes; DAT RF includes these external loads.
    """
    corners, clamp = set(node_ids), set(clamped)
    if not corners & clamp or not corners - clamp:
        raise ValueError("Comparison needs both clamped and free original corners.")
    if (not applied or not all(map(math.isfinite, (applied, held_s3, held_s6)))
            or len(normal) != 3 or not math.isclose(math.hypot(*normal), 1)):
        raise ValueError("Comparison needs a unit normal and a finite nonzero total pressure force.")
    cases = [("s3", _requests(s3, corners, clamp & corners), clamp & corners, held_s3),
             ("s6", _requests(s6, corners, clamp), clamp, held_s6)]
    cmd, reason = resolve_ccx_command()
    if not cmd:
        raise ValueError(f"CalculiX unavailable; configure AIENG_CCX_CMD. {reason}")
    if not _slot.acquire(blocking=False):
        raise ValueError("Another shell comparison is running; retry when it finishes.")
    results = {}
    displacements = {}
    try:
        for name, deck, fixed, held in cases:
            try:
                u, force = _read(_run(cmd, deck), corners, fixed, normal)
                peak = max(sorted(corners - fixed), key=lambda n: abs(u[n]))
                if not u[peak]:
                    raise ValueError("Zero transverse response; check load and restraints.")
                reaction = force - held
                imbalance = abs((reaction + applied) / applied)
                if not imbalance <= 0.001:
                    raise ValueError("Normal reaction imbalance exceeds 0.1%; check loads and restraints.")
                results[name] = dict(peak_node=peak, peak_displacement=u[peak], clamp_force=force,
                                     held_load=held, reaction=reaction, relative_imbalance=imbalance)
                displacements[name] = u
            except OSError as exc:
                raise ValueError(f"{name.upper()}: check the CalculiX launcher and temporary storage: {exc}") from exc
            except ValueError as exc:
                raise ValueError(f"{name.upper()}: {exc}") from exc
    finally:
        _slot.release()
    probe = results["s6"]["peak_node"]
    for name in results:
        results[name]["probe_displacement"] = displacements[name][probe]
    delta = displacements["s6"][probe] - displacements["s3"][probe]
    if not math.isfinite(delta):
        raise ValueError("Non-finite displacement difference; check model scale.")
    return dict(applied=applied, probe_node=probe, displacement_delta=delta, **results)
