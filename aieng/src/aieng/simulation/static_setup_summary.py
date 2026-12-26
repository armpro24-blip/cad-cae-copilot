"""Nodal setup evidence for generated, single-step static and modal runs."""
from __future__ import annotations

import math
import re
from collections import defaultdict

from .force_balance import _cards, _uniform_blocks
from .surface_loads import Vec, parse_mesh


def _simple_cards(deck: str, analysis_type: str = "static") -> bool:
    # _cards ignores unknown keywords and options; neither may change the loads.
    sequence = []
    for raw in deck.splitlines():
        line = raw.strip().upper()
        if not line.startswith("*") or line.startswith("**"):
            continue
        key = line.split(",")[0].strip()
        if key in {"*HEADING", "*NODE", "*ELEMENT", "*SOLID SECTION", "*NSET", "*ELSET",
                   "*MATERIAL", "*ELASTIC", "*DENSITY", "*NODE FILE", "*EL FILE",
                   "*NODE PRINT", "*EL PRINT"}:
            continue
        if analysis_type == "modal" and line.replace(" ", "") == "*FREQUENCY,STORAGE=YES":
            line = key
        if line != key and not re.fullmatch(r"\*STEP,\s*NAME=[^,]+", line):
            return False
        sequence.append(key)
    if analysis_type == "modal":
        return sequence == ["*BOUNDARY", "*STEP", "*FREQUENCY", "*END STEP"]
    return sequence == ["*BOUNDARY", "*STEP", "*STATIC", "*CLOAD", "*END STEP"]


def _bounds(ids: set[int], nodes: dict[int, Vec]) -> dict:
    if not ids or any(len(nodes[n]) != 3 or not all(map(math.isfinite, nodes[n])) for n in ids):
        raise ValueError
    return {
        "node_count": len(ids),
        "min_mm": [min(nodes[n][i] for n in ids) for i in range(3)],
        "max_mm": [max(nodes[n][i] for n in ids) for i in range(3)],
    }


def setup_summary(deck: str, nodes: dict[int, Vec], sets: dict[str, list[int]],
                  *, analysis_type: str = "static", elements: list | None = None) -> dict:
    """Describe a verified mm/N deck using its strict parse_mesh nodes and sets."""
    modal = analysis_type == "modal"
    if not _simple_cards(deck, analysis_type):
        if modal:
            return {"status": "unknown", "reason": "Expected simple modal restraints only"}
        return {"status": "unknown", "reason": "Expected simple static restraints and CLOAD only"}
    try:
        prefixes = ("BC_",) if modal else ("BC_", "LOAD_")
        members = {k: set(v) for k, v in sets.items() if k.startswith(prefixes)}
        regions = {k: _bounds(ids, nodes) for k, ids in members.items()}
        fixed = {k: set() for k in members if k.startswith("BC_")}
        targets = {k: ids for k, ids in members.items() if k.startswith("LOAD_")}
        if not fixed or (not modal and not targets):
            raise ValueError
        allowed = set().union(*targets.values())
        forces = defaultdict(float)
        explicit_zero = False
        for key, fields in _cards(deck):
            if key == "*BOUNDARY":
                name, first, last, value = fields
                if not 1 <= int(first) <= int(last) <= 3 or float(value) != 0:
                    raise ValueError
                fixed[name].update(range(int(first), int(last) + 1))
            elif key == "*CLOAD":
                target, component, value = fields
                dof, force = int(component), float(value)
                ids = {int(target)} if target.isdigit() else targets[target]
                if not 1 <= dof <= 3 or not math.isfinite(force) or not ids <= allowed:
                    raise ValueError
                explicit_zero |= force == 0
                for n in ids:
                    forces[n, dof] += force

        # Flat quadratic faces can have zero corner shares. Report the actual
        # loaded nodes separately; don't attribute shared nodes to a CAD face.
        loaded = {n for (n, _), force in forces.items() if force}
        if not all(fixed.values()):
            raise ValueError
        if explicit_zero:
            # Only a complete generated block can establish a zero face load.
            if elements is None:
                _, elements, _ = parse_mesh(deck)
            if not loaded or not _uniform_blocks(deck, sorted(targets), nodes, elements, sets):
                raise ValueError
        elif any(ids.isdisjoint(loaded) for ids in targets.values()):
            raise ValueError
        for name, dofs in fixed.items():
            regions[name]["fixed_dofs"] = sorted(dofs)
        summary = {
            "status": "available",
            "scope": "Mesh nodes only (XYZ; DOFs 1–3), not continuous coverage or setup equivalence",
            "sets": regions,
        }
        if not modal:
            total = [math.fsum(f for (_, i), f in forces.items() if i == d) for d in (1, 2, 3)]
            if not all(map(math.isfinite, total)):
                raise ValueError
            summary["concentrated_force"] = {**_bounds(loaded, nodes), "total_n": total}
        return summary
    except (KeyError, TypeError, ValueError, ArithmeticError, StopIteration):
        return {"status": "unknown", "reason": "Unsupported or incomplete restraint/load mapping"}
