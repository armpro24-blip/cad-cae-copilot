"""Budgeted clearance sizing with fresh, generated frictionless CalculiX models."""
from __future__ import annotations

import hashlib
import math
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from time import perf_counter

import numpy as np

from aieng.assembly.clearance import _check_faces, _relative_motion, _screen_approach
from aieng.nafems_verification import _find_ccx, _run_ccx


def _bars(gap, force, contact, *, length_mm, stop_length_mm, width_mm, height_mm,
          modulus_mpa, stop_modulus_mpa):
    lines = ["*NODE"]
    stop = length_mm + gap
    for i, x in enumerate((0, length_mm, stop, stop + stop_length_mm)):
        for j, (y, z) in enumerate(((0, 0), (width_mm, 0), (width_mm, height_mm), (0, height_mm))):
            lines.append(f"{4*i+j+1},{x:.12g},{y:.12g},{z:.12g}")
    for i, modulus in enumerate((modulus_mpa, stop_modulus_mpa)):
        lines += [f"*ELEMENT,TYPE=C3D8,ELSET=BAR{i}",
                  ",".join(map(str, [i+1, *range(8*i+1, 8*i+9)])),
                  f"*MATERIAL,NAME=M{i}", "*ELASTIC", f"{modulus:.12g},0.",
                  f"*SOLID SECTION,ELSET=BAR{i},MATERIAL=M{i}"]
    lines += [
        "*NSET,NSET=CLAMP", "1,2,3,4", "*NSET,NSET=BOLT", "13,14,15,16",
        "*NSET,NSET=WALL", "5,6,7,8", "*NSET,NSET=END", "5,6,7,8",
        "*NSET,NSET=TIPS", "5,6,7,8,9,10,11,12",
        "*BOUNDARY", "CLAMP,1,3", "BOLT,1,3", "TIPS,2,3",
    ]
    if contact:
        lines += [
            "*SURFACE,NAME=LEFT", "1,S2", "*SURFACE,NAME=RIGHT", "2,S1",
            "*SURFACE INTERACTION,NAME=FIT",
            "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR", "200000.",
            "*CONTACT PAIR,INTERACTION=FIT,TYPE=SURFACE TO SURFACE", "LEFT,RIGHT",
            "*STEP,NLGEOM,INC=100", "*STATIC", "0.25,1.,1.e-6,0.25",
        ]
    else:
        lines += ["*STEP", "*STATIC"]
    lines += ["*CLOAD", f"END,1,{force/4:.12g}"]
    for name in ("CLAMP", "BOLT", "WALL", "END"):
        lines += [f"*NODE PRINT,NSET={name},FREQUENCY=9999",
                  "U" if name in ("WALL", "END") else "RF"]
    return "\n".join(lines + ["*END STEP", ""])


def strip_deck(g, force, h, contact):
    """Build the clamped slotted strip with an optional fixed square neck."""
    # Structured full strip; align cell boundaries with the slot corners.
    dy_mm = 1 if contact else h  # resolve both neck edges at y = +/-5
    nx, ny, nz = 80//h, 24//dy_mm, 4//h
    a, b = 44//h, 54//h
    xs = np.interp(np.arange(nx+1), [0, a, b, nx], [0, 45-g, 55+g, 80])
    lines = ["*NODE"]
    nodes = {}
    sets = {s: [] for s in ("CLAMP", "END", "WALL", "BOLT")}
    loads = []
    for i, x in enumerate(xs):
        for j in range(ny+1):
            y = j*dy_mm - 12
            if a < i < b and abs(y) < 6:
                continue
            for k in range(nz+1):
                n = len(nodes)+1
                nodes[i, j, k] = n
                lines.append(f"{n},{x:.9f},{y},{k*h-2}")
                if i == 0:
                    sets["CLAMP"].append(n)
                if i == a and abs(y) <= 6:
                    sets["WALL"].append(n)
                if i == nx:
                    sets["END"].append(n)
                    weight = (1 if 0 < j < ny else .5)*(1 if 0 < k < nz else .5)
                    loads.append(f"{n},1,{force*weight/(ny*nz):.10f}")

    corners = [(0,0), (1,0), (1,1), (0,1)]
    if contact:
        for z in (-2, 2):
            for dx, dy in corners:
                n = len(nodes)+len(sets["BOLT"])+1
                lines.append(f"{n},{45+10*dx},{10*dy-5},{z}")
                sets["BOLT"].append(n)
    lines.append("*ELEMENT,TYPE=C3D8,ELSET=STRIP")
    count = 0
    wall = []
    for i in range(nx):
        for j in range(ny):
            inside = 6 <= j*dy_mm < 18
            if a <= i < b and inside:
                continue
            for k in range(nz):
                count += 1
                ids = [nodes[i+dx,j+dy,k+dz] for dz in (0,1) for dx,dy in corners]
                lines.append(",".join(map(str, [count]+ids)))
                if i == a-1 and inside:
                    wall.append(f"{count},S4")
    lines += ["*MATERIAL,NAME=POLYMER", "*ELASTIC", "2000.,0.35",
              "*SOLID SECTION,ELSET=STRIP,MATERIAL=POLYMER"]
    for name, ids in sets.items():
        if ids:
            lines += [f"*NSET,NSET={name}", *map(str, ids)]
    lines += ["*BOUNDARY", "CLAMP,1,3"]
    if contact:
        count += 1
        lines += ["BOLT,1,3", "*ELEMENT,TYPE=C3D8,ELSET=NECK",
                  ",".join(map(str, [count]+sets["BOLT"])),
                  "*SOLID SECTION,ELSET=NECK,MATERIAL=POLYMER",
                  "*SURFACE,NAME=SLAVE", *wall, "*SURFACE,NAME=MASTER", "NECK,S6",
                  "*SURFACE INTERACTION,NAME=FIT", "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR",
                  "200000.", "*CONTACT PAIR,INTERACTION=FIT,TYPE=SURFACE TO SURFACE",
                  "SLAVE,MASTER", "*STEP,NLGEOM,INC=100", "*STATIC", "0.25,1.,1.e-6,0.25"]
    else:
        lines += ["*STEP", "*STATIC"]
    lines += ["*CLOAD", *loads]
    for name, ids in sets.items():
        if ids:
            lines += [f"*NODE PRINT,NSET={name},FREQUENCY=9999",
                      "U" if name in ("WALL", "END") else "RF"]
    return "\n".join(lines + ["*END STEP", ""]), count


def _read_result(data, counts, force, contact):
    fields = {}
    for line in data.splitlines():
        if " for set " in line:
            name, time = line.split(" for set ")[1].split(" and time ")
            if name in fields or name not in counts or float(time) != 1:
                raise ValueError("Unexpected or incomplete load step")
            fields[name] = {}
        elif fields and line.strip():
            node, *values = line.split()
            if (len(values) != 3 or int(node) in fields[name]
                    or not all(math.isfinite(float(x)) for x in values)):
                raise ValueError("Invalid nodal output")
            fields[name][int(node)] = float(values[0])
    if {k: len(v) for k, v in fields.items()} != counts:
        raise ValueError("Incomplete displacement or reaction output")
    clamp = -math.fsum(fields["CLAMP"].values())
    stop = -math.fsum(fields.get("BOLT", {}).values())
    balance = abs(force - clamp - stop) / force
    end = math.fsum(fields["END"].values()) / counts["END"]
    wall = max(fields["WALL"].values())
    if not (0 < end and 0 < wall and balance < .001 and stop >= -.001 and clamp > 0):
        raise ValueError("Invalid motion or axial equilibrium")
    result = dict(mean_end_mm=end, max_wall_mm=wall, clamp_N=clamp, axial_residual_fraction=balance)
    if contact:
        result["stop_reaction_N"] = stop
    return result


def _solve(cmd, gap, force, bars, contact):
    start = perf_counter()
    if bars:
        source = _bars(gap, force, contact, **bars)
        counts = dict(CLAMP=4, WALL=4, END=4, BOLT=4)
    elif contact:
        source, _ = strip_deck(gap, force, 1, True)
        counts = dict(CLAMP=125, WALL=65, END=125, BOLT=8)
    else:
        source, _ = strip_deck(gap, force, 2, False)
        counts = dict(CLAMP=39, WALL=21, END=39)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        deck = source.encode("ascii")
        (path / "fit.inp").write_bytes(deck)
        run = _run_ccx(cmd, path, "fit")
        if run["returncode"] or "Job finished" not in run["stdout"] or "*ERROR" in (
                run["stdout"] + run["stderr"]):
            raise RuntimeError("CalculiX timed out" if run["timed_out"] else "CalculiX did not finish cleanly")
        result = _read_result((path / "fit.dat").read_text(), counts, force, contact)
    result.update(seconds=perf_counter() - start, deck_sha256=hashlib.sha256(deck).hexdigest())
    return result


def _check_scope(revision, allowance_revision, solve_budget):
    if not isinstance(revision, str) or not revision.strip() or revision != allowance_revision:
        raise ValueError("Require current revision and matching allowance revision")
    if type(solve_budget) is not int or solve_budget < 0:
        raise ValueError("Expected nonnegative integer solve budget")


def _resolve(screen, solve_contact, remaining):
    route = screen["loaded_clearance"]["route"]
    if route == "assume_open":
        return dict(screen, status="open", contact_solves=0)
    if route != "nonlinear_contact":
        return dict(screen, status="blocked", reason=screen["loaded_clearance"]["detail"], contact_solves=0)
    if not remaining or solve_contact is None:
        reason = "Budget exhausted before contact" if not remaining else "Missing frictionless contact solver"
        return dict(screen, status="blocked", reason=reason, contact_solves=0)
    try:
        job = solve_contact()
        if not isinstance(job, dict) or not job:
            raise ValueError("Missing contact results")
    except (OSError, RuntimeError, ValueError, OverflowError) as exc:
        return dict(screen, status="blocked", reason=f"contact: {exc}", contact_solves=1)
    return dict(screen, status="contact_solved", contact=job, contact_solves=1)


def resolve_clearance(
    *, nodes: Mapping[int, Sequence[float]], motion: Mapping[int, Sequence[float]],
    surface_a: Collection[int], surface_b: Collection[int], normal: Sequence[float],
    gap_mm: float, gap_tolerance_mm: float, load_fraction: float, model_fraction: float,
    revision: str, allowance_revision: str, load_case_id: str, source: str,
    solve_contact: Callable[[], dict] | None, remaining_budget: int,
) -> dict:
    """Resolve a fresh free solve for a trusted assembly with two planar faces.

    Supply global XYZ coordinates and linear displacements in mm keyed by node,
    complete opposing face IDs and the A-to-B normal. Both faces may move.
    The caller verifies free stability, units, pairing and revision coverage.
    The approved callback must solve the same nominal case once, check completion
    and equilibrium, then return metrics or raise RuntimeError. Budget excludes
    the existing free solve. Never substitute free metrics on a blocked result.
    """
    _check_scope(revision, allowance_revision, remaining_budget)
    if not all(isinstance(s, str) and s.strip() for s in (source, load_case_id)):
        raise ValueError("Require free solve source and load case")
    axis = _check_faces(surface_a, surface_b, normal, gap_mm, gap_tolerance_mm,
                        load_fraction, model_fraction)
    screen = _relative_motion(nodes, motion, surface_a, surface_b, axis, gap_mm, gap_tolerance_mm,
                              load_fraction, model_fraction, load_case_id, f"{revision}: {source}")
    return _resolve(screen, solve_contact, remaining_budget)


def size_clearance(
    *, model: str, gaps_mm: list[float], force_N: float, max_mean_end_mm: float,
    revision: str, allowance_revision: str, gap_tolerance_mm: float,
    load_fraction: float, model_fraction: float, solve_budget: int,
    bars: dict[str, float] | None = None,
) -> dict:
    """Try gaps in preference order until nominal mean end travel meets the limit.

    Calling authorizes up to solve_budget local CalculiX launches. See
    scripts/bench/agent_ab/step_handover/bolted_contact/contact-sizing.md for model definitions and required allowances.
    """
    _check_scope(revision, allowance_revision, solve_budget)
    if not isinstance(gaps_mm, list) or not gaps_mm:
        raise ValueError("Specify ordered candidate gaps")
    gaps = gaps_mm.copy()
    if model == "guided_bars":
        if not isinstance(bars, dict) or set(bars) != {
            "length_mm", "stop_length_mm", "width_mm", "height_mm", "modulus_mpa", "stop_modulus_mpa"
        }:
            raise ValueError("Require guided bar dimensions and moduli")
        bars = bars.copy()
    elif model != "fixed_square_neck" or bars is not None:
        raise ValueError("Expected fixed_square_neck or guided_bars frictionless model")
    values = [*gaps, force_N, max_mean_end_mm, gap_tolerance_mm, load_fraction, model_fraction,
              *(bars or {}).values()]
    if any(type(x) not in (int, float) or not 0 <= x < math.inf for x in values):
        raise ValueError("Expected finite nonnegative numbers in N, mm, MPa")
    if (max(load_fraction, model_fraction) > 1 or min(gaps) <= gap_tolerance_mm
            or min(gaps) < 1e-6 or force_N < .001 or max_mean_end_mm <= 0):
        raise ValueError("Check fractions, positive gap envelope, load and travel limit")
    if bars:
        if min(bars.values()) < .001 or max(bars.values()) > 1e6 or max(gaps) > 1000:
            raise ValueError("Bar dimensions or moduli outside supported range")
        strain = force_N / (bars["width_mm"] * bars["height_mm"] * min(
            bars["modulus_mpa"], bars["stop_modulus_mpa"]))
        if strain * (1 + load_fraction) > .01:
            raise ValueError("Require small-strain bar loading")
    elif max(gaps) + gap_tolerance_mm > 1 or force_N > 600:
        raise ValueError("Outside strip gap or load scope")

    trials = []
    result = dict(model=model, revision=revision, force_N=force_N, bars=bars,
                  max_mean_end_mm=max_mean_end_mm, trials=trials, solves=0, selected_gap_mm=None)
    cmd = _find_ccx()
    if not cmd:
        return dict(result, status="blocked", reason="CalculiX unavailable")
    for gap in gaps:
        trial = dict(gap_mm=gap)
        trials.append(trial)
        if result["solves"] == solve_budget:
            return dict(result, status="blocked", reason="Budget exhausted before free")
        result["solves"] += 1
        try:
            free = _solve(cmd, gap, force_N, bars, False)
        except (OSError, RuntimeError, ValueError, OverflowError) as exc:
            return dict(result, status="blocked", reason=f"free: {exc}")
        trial["free"] = free
        screen = _screen_approach(
            free["max_wall_mm"], gap, gap_tolerance_mm, load_fraction, model_fraction,
            f"{force_N} N", f"{revision} {model} free WALL +x vs stationary stop SHA256 {free['deck_sha256']}",
        )
        decision = _resolve(screen, lambda: _solve(cmd, gap, force_N, bars, True),
                            solve_budget - result["solves"])
        result["solves"] += decision["contact_solves"]
        trial.update(decision)
        if decision["status"] == "blocked":
            return dict(result, status="blocked", reason=decision["reason"])
        job = decision.get("contact", free)
        trial["meets_nominal_limit"] = job["mean_end_mm"] <= max_mean_end_mm
        if trial["meets_nominal_limit"]:
            return dict(result, status="recommended", selected_gap_mm=gap)
    return dict(result, status="no_match")
