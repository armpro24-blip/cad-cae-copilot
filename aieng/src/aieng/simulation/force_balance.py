"""Global translational equilibrium for one generated CalculiX static step."""
from __future__ import annotations

import math
from collections import defaultdict

from .surface_loads import facet_area, free_facets, outward_normal, parse_mesh


def _cards(deck: str):
    keyword = ""
    for line in deck.splitlines():
        line = line.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            keyword = line.upper().split(",")[0].strip()
            if keyword in {"*STEP", "*STATIC"}:
                yield keyword, []
            elif keyword in {"*TRANSFORM", "*MPC", "*EQUATION", "*INCLUDE", "*DSLOAD", "*TIE"}:
                raise ValueError(f"unsupported card {keyword}")
        elif keyword in {"*BOUNDARY", "*CLOAD", "*DLOAD"}:
            yield keyword, [field.strip() for field in line.split(",")]


def _loads_and_supports(deck: str):
    nodes, elements, sets = parse_mesh(deck)
    supports = defaultdict(set)
    loads = defaultdict(float)
    facets = None
    steps = []
    for key, fields in _cards(deck):
        if not fields:
            steps.append(key)
            continue
        if key == "*DLOAD":
            if facets is None:
                facets = {(f.element_id, f"P{f.face_number}"): f for f in free_facets(elements)}
            element, label, pressure = fields
            face = facets[int(element), label]
            # For a straight quadratic triangle only mid-side nodes carry pressure.
            for i, mid in enumerate(face.midsides):
                ends = (nodes[face.corners[i]], nodes[face.corners[(i + 1) % 3]])
                centre = [sum(pair) / 2 for pair in zip(*ends)]
                if math.dist(nodes[mid], centre) > 1e-8 * math.dist(*ends):
                    raise ValueError("curved pressure face")
            for axis, component in enumerate(outward_normal(face, nodes)):
                for node in face.midsides or face.corners:
                    loads[node, axis] -= float(pressure) * facet_area(face, nodes) * component / 3
            continue
        target = fields[0]
        ids = {int(target)} if target.isdigit() else set(sets[target])
        if not ids or not ids.issubset(nodes):
            raise ValueError("missing deck nodes")
        if key == "*BOUNDARY":
            _, start, end, value = fields
            if not 1 <= int(start) <= int(end) <= 3 or float(value) != 0:
                raise ValueError("unsupported restraint")
            supports[target].update((n, i) for n in ids for i in range(int(start) - 1, int(end)))
        else:
            _, dof, value = fields
            if not 1 <= int(dof) <= 3:
                raise ValueError("unsupported force component")
            for n in ids:
                loads[n, int(dof) - 1] += float(value)
    if steps != ["*STEP", "*STATIC"] or not supports or not any(loads.values()):
        raise ValueError("expected one static step with forces and restraints")
    return nodes, supports, loads


def force_balance(deck: str, datasets: list[dict]) -> dict:
    """Compare support RF with independently summed loads from the solved deck."""
    try:
        nodes, supports, loads = _loads_and_supports(deck)
        fields = [d for d in datasets if d["field_name"] == "FORC"]
        if len(fields) != 1:
            raise ValueError("expected one RF field")
        field = fields[0]
        values = field["node_data"]
        if ((field.get("step") or {}).get("value") != 1
                or field["components"][:3] != ["F1", "F2", "F3"]
                or nodes.keys() != values.keys()
                or any(len(row) < 3 or not all(map(math.isfinite, row[:3])) for row in values.values())):
            raise ValueError("incomplete final force field")
        seen = set()
        reactions = {}
        for name, dofs in supports.items():
            if seen.intersection(dofs):
                raise ValueError("shared restraint DOF cannot be attributed uniquely")
            seen.update(dofs)
            # RF includes the external load on a constrained DOF.
            reactions[name] = [
                math.fsum(values[n][i] - loads.get((n, i), 0) for n, i in dofs if i == axis)
                for axis in range(3)
            ]
        applied = [math.fsum(v for (_, i), v in loads.items() if i == axis) for axis in range(3)]
        reaction = [math.fsum(row) for row in zip(*reactions.values())]
        residual = math.dist(reaction, [-v for v in applied])
        # Scale by total load components so opposing forces do not erase the tolerance.
        tolerance = 0.001 * math.fsum(map(abs, loads.values()))
        if not all(map(math.isfinite, [residual, tolerance])):
            raise ValueError("nonfinite force")
        return {"status": "balanced" if residual <= tolerance else "unbalanced",
                "supports_n": reactions, "applied_n": applied, "reaction_n": reaction,
                "residual_n": residual, "tolerance_n": tolerance}
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"status": "unknown", "reason": f"Missing or unsupported force evidence: {exc}"}
