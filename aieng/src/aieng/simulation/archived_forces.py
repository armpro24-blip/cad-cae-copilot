"""Optional mesh-based evidence for archived linear static displacement peaks."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable

from .force_balance import _cards
from .frd_result_extractor import _parse_step_header
from .static_setup_summary import _bounds, _simple_cards
from .surface_loads import parse_mesh


def _mesh(deck: str, coords: dict, lines: list[str]):
    # parse_mesh skips malformed rows; require complete single-line records.
    counts = defaultdict(int)
    section = ""
    for raw in deck.splitlines():
        line = raw.strip().upper()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            section = line.split(",")[0].strip()
            if section in {"*NODE", "*NSET", "*ELEMENT"} and not re.fullmatch(
                r"\*NODE|\*NSET,NSET=[A-Z_][A-Z_0-9-]{0,79}|"
                r"\*ELEMENT,TYPE=C3D(?:4|10)(?:,ELSET=[A-Z_0-9-]+)?", line.replace(" ", "")
            ):
                raise ValueError
        else:
            counts[section] += 1
            if section == "*NODE" and line.count(",") != 3:
                raise ValueError
            if section == "*STATIC" and (counts[section] > 1 or list(map(float, line.split(","))) != [1, 1]):
                raise ValueError
    nodes, elements, sets = parse_mesh(deck, strict_nsets=True)
    if (len(nodes) != counts["*NODE"] or not elements or len(elements) != counts["*ELEMENT"]
            or nodes.keys() != coords.keys()
            or any(not math.isclose(x, y, rel_tol=6e-6, abs_tol=1e-9)
                   for n in nodes for x, y in zip(nodes[n], coords[n]))):
        raise ValueError

    # Compare topology too: the patch partition depends on element membership.
    start, = [i for i, line in enumerate(lines) if line.lstrip().startswith("3C")]
    if (lines[start].split() != ["3C", str(len(elements)), "1"]
            or lines[start + 2 * len(elements) + 1].strip() != "-3"
            or lines[-1].strip() != "9999"):
        raise ValueError
    seen = set()
    connected = set()
    for i, (eid, kind, ids) in enumerate(elements):
        row = start + 1 + 2 * i
        code = "6" if kind == "C3D10" else "3"
        if (eid <= 0 or eid in seen or len(set(ids)) != len(ids)
                or lines[row].split()[:3] != ["-1", str(eid), code]
                or lines[row + 1].split() != ["-2", *map(str, ids)]):
            raise ValueError
        seen.add(eid)
        connected.update(ids)
    if connected != nodes.keys():
        raise ValueError
    for line in lines:
        if line.lstrip().startswith("1PSTEP") and line.split()[2:] != ["1", "1"]:
            raise ValueError
        if line.lstrip().startswith("100C"):
            step = _parse_step_header(line)
            if (step["analysis_code"] != 0 or step["step_number"] != 1
                    or step["analysis_text"] or step["value"] != 1):
                raise ValueError
    return nodes, elements, sets


def _groups(elements: list, loaded: set[int]) -> list[set[int]]:
    neighbors = {n: set() for n in loaded}
    for _, _, ids in elements:
        shared = loaded.intersection(ids)
        for n in shared:
            neighbors[n].update(shared)
    groups = []
    for n in sorted(loaded):
        if n not in neighbors:
            continue
        group = set()
        pending = {n}
        while pending:
            node = pending.pop()
            group.add(node)
            pending.update(neighbors.pop(node) - group)
        groups.append(group)
    return groups


def _reaction(deck: str, support: str, data: bytes) -> list[float]:
    rows = [s.strip().upper().replace(" ", "") for s in deck.splitlines()
            if s.strip() and not s.lstrip().startswith("**")]
    index, = [i for i, s in enumerate(rows) if s.startswith("*NODEPRINT")]
    if (rows[index:index + 2] != [f"*NODEPRINT,NSET={support},TOTALS=ONLY", "RF"]
            or not rows[index + 2].startswith("*") or index < rows.index("*STATIC")):
        raise ValueError
    # Only the single final CalculiX total, not a per-node listing or another increment.
    step, increment, header, vector = [s.strip() for s in data.decode("ascii").splitlines() if s.strip()]
    match = re.fullmatch(r"total force \(fx,fy,fz\) for set (\S+) and time\s+(\S+)", header, re.I)
    if (step.split() != ["S", "T", "E", "P", "1"] or increment.split() != ["INCREMENT", "1"]
            or not match or match[1].upper() != support or float(match[2]) != 1):
        raise ValueError
    values = vector.split()
    if len(values) != 3 or not all(re.fullmatch(r"[+-]?\d\.\d{6}E[+-]\d{2}", v) for v in values):
        raise ValueError
    return list(map(float, values))


def _load_response(name: str, loads: dict, fixed: set[int], values: dict) -> dict:
    if any(any(values[n][:3]) for n in fixed):
        return {}
    axes = {axis for _, axis in loads}
    if len(axes) != 1:
        return {}
    component = int(axes.pop()) - 1
    # Quadratic face corner weights may oppose the resultant. Keep their sign.
    force = math.fsum(loads.values())
    work = math.fsum(f * values[n][component] for (n, _), f in loads.items())
    if not force or not 0 < work < math.inf:
        return {}
    displacement = work / abs(force)
    if not 0 < displacement < math.inf:
        return {}
    stiffness = abs(force) / displacement
    if not 0 < stiffness < math.inf:
        return {}
    return {
        "nset": name, "global_axis": "XYZ"[component], "signed_force_n": force,
        "nodal_work_n_mm": work, "force_weighted_displacement_mm": displacement,
        "effective_stiffness_n_per_mm": stiffness,
        "scope": "Archived CLOAD·DISP / |resultant| along pull; mesh only, not convergence or acceptance.",
    }


def static_forces(deck: str, units: dict, coords: dict, lines: list[str],
                  dat: str, read_dat: Callable[[], bytes], *,
                  response_set: str | None = None, displacements: dict | None = None) -> dict:
    """Summarize explicit CLOAD and, independently, the requested fixed-set RF total."""
    deck = deck.upper()
    if units.get("force") != "N" or units["length"] != "mm" or not _simple_cards(deck):
        return {"status": "unavailable", "reason": "Requires mm/N and simple static CLOAD deck"}
    nodes, elements, sets = _mesh(deck, coords, lines)
    supports = []
    loads = {}
    for key, fields in _cards(deck):
        if key == "*BOUNDARY":
            name, first, last, *value = fields
            if (first, last) != ("1", "3") or value and (len(value) != 1 or float(value[0]) != 0):
                raise ValueError
            supports.append(name)
        elif key == "*CLOAD":
            target, axis, value = fields
            n, force = int(target), float(value)
            if (not target.isdecimal() or axis not in {"1", "2", "3"}
                    or n not in nodes or (n, axis) in loads or not math.isfinite(force)):
                raise ValueError
            loads[n, axis] = force
    support, = supports
    fixed = set(sets[support])
    loaded = {n for (n, _), v in loads.items() if v}
    if not loaded or any(n in fixed for n, _ in loads):
        raise ValueError

    def region(ids: set[int]) -> dict:
        total = [math.fsum(loads.get((n, axis), 0) for n in ids) for axis in "123"]
        return {**_bounds(ids, nodes), "applied_n": total}

    groups = _groups(elements, loaded)
    result = {
        "status": "available", "unit_source": "manifest.json:units (mm, N)",
        "support": {"nset": support, "fixed_translations": ["X", "Y", "Z"], **_bounds(fixed, nodes)},
        "loaded": region(loaded), "group_count": len(groups),
        "groups": [region(ids) for ids in groups[:10]],
        "limitations": (
            "Global XYZ; undeformed deck bounds. Nonzero CLOAD nodes linked by shared tetrahedra; "
            "first 10 groups by minimum node ID, not CAD bindings. Residual = applied + DAT RF "
            "at archived precision; no moment check or engineering acceptance."
        ),
    }
    try:
        reaction = _reaction(deck, support, read_dat())
        residual = [a + r for a, r in zip(result["loaded"]["applied_n"], reaction)]
        if not math.isfinite(math.hypot(*residual)):
            raise ValueError
    except Exception:
        result["reaction_status"] = "unavailable"
        result["reaction_reason"] = "Missing or unsupported matching final DAT RF total"
    else:
        result.update(reaction_status="available", dat_member=dat, reaction_n=reaction,
                      residual_xyz_n=residual, residual_n=math.hypot(*residual))
    if response_set and displacements is not None and len(groups) == 1:
        try:
            response = _load_response(response_set, loads, fixed, displacements)
        except ArithmeticError:
            response = {}
        if response:
            result["load_response"] = response
    return result
