"""Global force and moment equilibrium for one generated CalculiX static step."""
from __future__ import annotations

import math
from collections import defaultdict

from .surface_loads import facet_area, free_facets, outward_normal, parse_mesh


def _equation(lines):
    """Read one reduced, single-node support row emitted by constraint_lines."""
    count = next(lines, "").strip()
    fields = next(lines, "").split(",")
    if count not in {"2", "3"} or len(fields) != 3 * int(count):
        raise ValueError("unsupported *EQUATION format")
    node = int(fields[0])
    row = {}
    for n, component, coefficient in zip(fields[::3], fields[1::3], fields[2::3]):
        axis = int(component) - 1
        value = float(coefficient)
        if int(n) != node or axis not in range(3) or axis in row or not 0 < abs(value) < math.inf:
            raise ValueError("unsupported *EQUATION terms")
        row[axis] = value
    if row[next(iter(row))] != 1:
        raise ValueError("unsupported *EQUATION pivot")
    return node, row


def _cards(deck: str):
    keyword = ""
    lines = iter(deck.splitlines())
    for line in lines:
        line = line.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            keyword = line.upper().split(",")[0].strip()
            if keyword in {"*STEP", "*STATIC"}:
                yield keyword, []
            elif keyword == "*EQUATION":
                yield keyword, _equation(lines)
            elif keyword in {"*TRANSFORM", "*MPC", "*INCLUDE", "*DSLOAD", "*TIE"}:
                raise ValueError(f"unsupported card {keyword}")
        elif keyword == "*EQUATION":
            raise ValueError("unexpected extra *EQUATION data")
        elif keyword in {"*BOUNDARY", "*CLOAD", "*DLOAD"}:
            yield keyword, [field.strip() for field in line.split(",")]


def _loads_and_supports(deck: str):
    nodes, elements, sets = parse_mesh(deck)
    supports = defaultdict(set)
    loads = defaultdict(float)
    equations = defaultdict(list)
    gravity = False
    facets = None
    steps = []
    for key, fields in _cards(deck):
        if not fields:
            steps.append(key)
            continue
        if key == "*EQUATION":
            node, row = fields
            if node not in nodes:
                raise ValueError("missing *EQUATION node")
            equations[node].append(row)
            continue
        if key == "*DLOAD":
            if len(fields) >= 2 and fields[1].upper() == "GRAV":
                from .gravity_balance import gravity_loads

                gravity = True
                for dof, force in gravity_loads(deck, nodes, elements, fields):
                    loads[dof] += force
                continue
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
    prescribed = set().union(*supports.values())
    for node, rows in equations.items():
        # Shared edges can have multiple rows. Attribute the measured vector
        # once to the deck node, not to an inferred CAD face or each row.
        axes = [i for row in rows for i in row]
        if (any(axes.count(next(iter(row))) != 1 for row in rows)
                or any((node, i) in prescribed for i in axes)):
            raise ValueError("overlapping *EQUATION constraints")
        supports[str(node)].update((node, i) for i in axes)
    if steps != ["*STEP", "*STATIC"] or not supports or not any(loads.values()):
        raise ValueError("expected one static step with forces and restraints")
    return nodes, supports, loads, equations, sets, gravity


def _load_set_resultants(deck, sets, names, loads, gravity):
    """Partition equivalent nodal forces by membership, not by load source."""
    if gravity:
        return {"load_sets_reason": "Gravity cannot be attributed to LOAD_ sets"}
    cards = {line.strip().upper() for line in deck.splitlines()
             if line.strip().upper().startswith(("*CLOAD", "*DLOAD"))}
    if cards not in ({"*CLOAD"}, {"*DLOAD"}):
        return {"load_sets_reason": "Mixed or unsupported load cards"}
    if set(names) != {name for name in sets if name.upper().startswith("LOAD_")}:
        return {"load_sets_reason": "Deck and provenance LOAD_ sets differ"}

    loaded = {node for (node, _), force in loads.items() if force}
    assigned = set()
    totals = {}
    for name in names:
        members = loaded.intersection(sets[name])
        shared = members & assigned
        if shared:
            return {"load_sets_reason": f"Loaded node {min(shared)} shared by LOAD_ sets"}
        assigned.update(members)
        totals[name] = [math.fsum(loads.get((node, axis), 0) for node in members)
                        for axis in range(3)]
    if loaded != assigned:
        return {"load_sets_reason": f"Loaded node {min(loaded - assigned)} outside all LOAD_ sets"}
    return {"load_sets_n": totals}


def _moment(nodes: dict, forces: dict, origin: list[float]) -> tuple[list[float], float]:
    """Sum r cross F and the uncancelled scale of the nodal moments (N mm)."""
    terms = [[], [], []]
    for (node, axis), force in forces.items():
        # A force along X contributes +z Fx about Y and -y Fx about Z, cyclically.
        j, k = (axis + 1) % 3, (axis + 2) % 3
        terms[j].append((nodes[node][k] - origin[k]) * force)
        terms[k].append((origin[j] - nodes[node][j]) * force)
    return [math.fsum(row) for row in terms], math.fsum(abs(t) for row in terms for t in row)


def force_balance(deck: str, datasets: list[dict], *, load_set_names: list[str] | None = None) -> dict:
    """Compare support RF with independently summed loads from the solved deck."""
    try:
        nodes, supports, loads, equations, sets, gravity = _loads_and_supports(deck)
        fields = [d for d in datasets if d["field_name"] == "FORC"]
        if not fields:
            return {
                "status": "unknown",
                "code": "missing_rf",
                "reason": "Missing or unsupported force evidence: expected one RF field",
            }
        if len(fields) != 1:
            raise ValueError("expected one RF field")
        field = fields[0]
        values = field["node_data"]
        if ((field.get("step") or {}).get("value") != 1
                or field["components"][:3] != ["F1", "F2", "F3"]
                or nodes.keys() != values.keys()
                or any(len(row) < 3 or not all(map(math.isfinite, row[:3])) for row in values.values())):
            raise ValueError("incomplete final force field")
        support_forces = {}
        reactions = {}
        for name, dofs in supports.items():
            if any(dof in support_forces for dof in dofs):
                raise ValueError("shared restraint DOF cannot be attributed uniquely")
            # RF includes the external load on a constrained DOF.
            for n, i in dofs:
                support_forces[n, i] = values[n][i] - loads.get((n, i), 0)
            reactions[name] = [
                math.fsum(support_forces[n, i] for n, i in dofs if i == axis)
                for axis in range(3)
            ]
        applied = [math.fsum(v for (_, i), v in loads.items() if i == axis) for axis in range(3)]
        reaction = [math.fsum(row) for row in zip(*reactions.values())]
        residual = math.dist(reaction, [-v for v in applied])
        # Scale by total load components so opposing forces do not erase the tolerance.
        tolerance = 0.001 * math.fsum(map(abs, loads.values()))
        if not all(map(math.isfinite, [residual, tolerance])):
            raise ValueError("nonfinite force")

        # A local origin keeps the check independent of the CAD world offset.
        held = {n for n, _ in support_forces}
        origin = [math.fsum(nodes[n][i] for n in held) / len(held) for i in range(3)]
        applied_moment, _ = _moment(nodes, loads, origin)
        reaction_moment, support_scale = _moment(nodes, support_forces, origin)
        moment_residual = math.dist(reaction_moment, [-v for v in applied_moment])
        # Scale by the resultant couple: opposing forces far down a shaft
        # must not inflate the torque budget. Allow rounding of individual
        # six-significant-digit FRD reactions even when their moments cancel.
        moment_tolerance = 0.001 * math.hypot(*applied_moment) + 1e-5 * support_scale
        if not math.isfinite(moment_residual) or not math.isfinite(moment_tolerance):
            raise ValueError("nonfinite moment")
        balanced = residual <= tolerance and moment_residual <= moment_tolerance
        # A reduced row has a unique pivot. Its measured reaction is the
        # multiplier, never implicitly zero. Check all remaining components.
        for node, rows in equations.items():
            for axis in {i for row in rows for i in row}:
                expected = math.fsum(row.get(axis, 0) * support_forces[node, next(iter(row))]
                                     for row in rows)
                if balanced and abs(expected - support_forces[node, axis]) > tolerance:
                    raise ValueError("inconsistent *EQUATION reaction")
        split = (_load_set_resultants(deck, sets, load_set_names, loads, gravity)
                 if load_set_names is not None else {})
        return {"status": "balanced" if balanced else "unbalanced", **split,
                "moment_origin_mm": origin, "applied_moment_n_mm": applied_moment,
                "reaction_moment_n_mm": reaction_moment,
                "moment_residual_n_mm": moment_residual, "moment_tolerance_n_mm": moment_tolerance,
                "supports_n": reactions, "applied_n": applied, "reaction_n": reaction,
                "residual_n": residual, "tolerance_n": tolerance}
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"status": "unknown", "reason": f"Missing or unsupported force evidence: {exc}"}
