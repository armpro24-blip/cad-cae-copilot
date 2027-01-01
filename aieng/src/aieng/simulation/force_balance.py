"""Global force and moment equilibrium for one generated CalculiX static step."""
from __future__ import annotations

import math
import re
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


def _loads_and_supports(deck: str, *, strict_nsets: bool = False):
    nodes, elements, sets = parse_mesh(deck, strict_nsets=strict_nsets)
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
        if not ids or not ids <= nodes.keys():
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
    return nodes, supports, loads, equations, sets, gravity, elements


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


def _face_block(rows, shares: dict[int, float], axis: str) -> float:
    """Validate one complete component before shared node contributions are added."""
    low, high = -math.inf, math.inf
    values = []
    for target, dof, field in rows:
        if dof != axis:
            raise ValueError("Unexpected CLOAD component")
        value = float(field)
        if not math.isfinite(value) or field != f"{value:.8g}":
            raise ValueError("Expected generated force")
        values.append(value)
        if value == 0:
            # Zero fixes the candidate total exactly. The final formatting
            # check still verifies every weighted row, including signed zeros.
            low, high = max(low, 0.0), min(high, 0.0)
            continue
        # All rows must admit the same total at the generator's .8g precision.
        # Reformatting the rounded rows' sum alone can shift a last digit.
        mantissa, exponent = f"{abs(value):.7e}".split("e")
        half_step = 0.5 * 10.0 ** (int(exponent) - 7)
        share = shares[int(target)]
        # At a power of ten the preceding decimal step is ten times smaller.
        inward = half_step / 10 if mantissa == "1.0000000" else half_step
        sign = math.copysign(1, value)
        a = (value - sign * inward) / share
        b = (value + sign * half_step) / share
        low, high = max(low, min(a, b)), min(high, max(a, b))
    total = math.fsum(values)
    candidate = low + (high - low) / 2
    if (low > high or not math.isclose(total, candidate, rel_tol=1e-7)
            or any(f"{candidate * shares[n]:.8g}" != f"{v:.8g}"
                   for n, v in zip(sorted(shares), values))):
        raise ValueError("Inconsistent uniform traction")
    return total


def _uniform_blocks(deck, names, nodes, elements, sets):
    """Optional consistency check, independent of the nodal partition."""
    from .surface_loads import consistent_weights, facets_within
    from .static_mesh_summary import _check_coverage

    cards = [line.strip().upper() for line in deck.splitlines()
             if line.strip().startswith("*") and not line.strip().startswith("**")]
    step = [card for card in cards if card.startswith(
        ("*STEP", "*STATIC", "*CLOAD", "*DLOAD", "*END STEP"))]
    if (len(step) != 4 or not re.fullmatch(r"\*STEP(?:,\s*NAME=[^,]+)?", step[0])
            or step[1:] != ["*STATIC", "*CLOAD", "*END STEP"]
            or names != sorted(k for k in sets if k.upper().startswith("LOAD_"))):
        return {}
    _check_coverage(deck, len(nodes), len(elements))
    if (len({eid for eid, _, _ in elements}) != len(elements)
            or any(len(set(ids)) != len(ids) or any(n not in nodes for n in ids)
                   for _, _, ids in elements)):
        return {}
    boundary = free_facets(elements)
    rows = [fields for card, fields in _cards(deck) if card == "*CLOAD"]
    start = 0
    seen = set()
    totals = {}
    for name in names:
        faces = facets_within(boundary, sets[name])
        covered = {n for face in faces for n in face.corners + face.midsides}
        if (not faces or covered != set(sets[name]) or len(covered) != len(sets[name])
                or not seen.isdisjoint(faces)
                or any(not facet_area(face, nodes) > 0 for face in faces)):
            return {}
        seen.update(faces)
        shares = consistent_weights(faces, nodes)
        if not shares:
            return {}
        # The generator repeats the sorted nodes for each component in DOF
        # order. Compare the whole sequence: adjacent faces may share nodes.
        targets = [str(n) for n in sorted(shares)]
        vector = [0.0] * 3
        first = start
        for i, axis in enumerate(("1", "2", "3")):
            if start == len(rows) or rows[start][1] != axis:
                continue
            block = rows[start:start + len(targets)]
            if [row[0] for row in block] != targets:
                break
            vector[i] = _face_block(block, shares, axis)
            start += len(block)
        if start == first:
            return {}
        totals[name] = vector
    return totals if start == len(rows) else {}


def _moment(nodes: dict, forces: dict, origin: list[float]) -> tuple[list[float], float]:
    """Sum r cross F and the uncancelled scale of the nodal moments (N mm)."""
    terms = [[], [], []]
    for (node, axis), force in forces.items():
        # A force along X contributes +z Fx about Y and -y Fx about Z, cyclically.
        j, k = (axis + 1) % 3, (axis + 2) % 3
        terms[j].append((nodes[node][k] - origin[k]) * force)
        terms[k].append((origin[j] - nodes[node][j]) * force)
    return [math.fsum(row) for row in terms], math.fsum(abs(t) for row in terms for t in row)


def _cload_resultant(nodes: dict, loads: dict) -> dict:
    force = [math.fsum(v for (_, i), v in loads.items() if i == axis) for axis in range(3)]
    moment, _ = _moment(nodes, loads, [0, 0, 0])
    if not all(map(math.isfinite, force + moment)):
        raise ValueError
    return {"force_n": force, "moment_about_origin_n_mm": moment}


def _archived_load_sets(nodes: dict, sets: dict, loads: dict) -> dict:
    # Check every explicit target, even when repeated components cancel.
    unassigned = {node for node, _ in loads}
    by_set = {}
    for name, ids in sets.items():
        if not name.upper().startswith("LOAD_"):
            continue
        if len(by_set) >= 32 or len(name) > 80:
            return {"load_sets_reason": "Archived load sets exceed reporting limits"}
        if (not re.fullmatch(r"LOAD_[0-9]+", name) or not ids
                or len(set(ids)) != len(ids) or not all(node in nodes for node in ids)):
            return {"load_sets_reason": "Invalid archived load set name or membership"}
        subset = {(node, axis): loads[node, axis] for node in ids for axis in range(3)
                  if (node, axis) in loads}
        members = {node for node, _ in subset}
        if not members <= unassigned:
            return {"load_sets_reason": "Loaded node shared by archived load sets"}
        unassigned -= members
        try:
            by_set[name] = _cload_resultant(nodes, subset)
        except (ValueError, ArithmeticError):
            return {"load_sets_reason": "Non-finite archived load set resultant"}
    if unassigned:
        return {"load_sets_reason": "Loaded node outside archived load sets"}
    return {"load_sets": by_set}


def archived_cload_resultant(deck: str, nodes: dict, sets: dict) -> dict:
    """Sum explicit generated static loads on a checked mm/N deck mesh."""
    # _cards intentionally skips unknown cards/options. Admit only generated
    # model cards, a single static step and plain global nodal forces.
    model = re.compile(
        r"\*(?:HEADING|NODE|ELEMENT,TYPE=C3D(?:4|10)(?:,ELSET=[\w-]+)?|"
        r"NSET,NSET=[\w-]+|ELSET,ELSET=[\w-]+|SOLIDSECTION,ELSET=[\w-]+,MATERIAL=[\w.-]+|"
        r"MATERIAL,NAME=[\w.-]+|ELASTIC|DENSITY|BOUNDARY)"
    )
    section = ""
    sequence = []
    loaded_step = ["*STEP", "*STATIC", "*CLOAD"]
    static_data = False
    for raw in deck.splitlines():
        line = raw.strip().upper()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            section = line.split(",")[0].strip()
            if not sequence and model.fullmatch(line.replace(" ", "")):
                continue
            if line in {"*CLOAD", "*NODE FILE", "*EL FILE"} and sequence == loaded_step:
                continue
            if line != section and not re.fullmatch(r"\*STEP,\s*NAME=[\w.-]+", line):
                raise ValueError
            sequence.append(section)
        elif section == "*STATIC":
            if static_data or list(map(float, line.split(","))) != [1, 1]:
                raise ValueError
            static_data = True
        elif section in {"*STEP", "*END STEP"} or (section == "*NODE" and "_" in line):
            raise ValueError
    if sequence != [*loaded_step, "*END STEP"] or min(nodes) <= 0:
        raise ValueError

    terms = defaultdict(list)
    for key, fields in _cards(deck):
        if key == "*BOUNDARY":
            target, first, last, *value = fields
            ids = [int(target)] if target.isdecimal() else sets[target]
            if (not ids or not set(ids) <= nodes.keys() or not 1 <= int(first) <= int(last) <= 3
                    or value and (len(value) != 1 or float(value[0]) != 0)):
                raise ValueError
        elif key == "*CLOAD":
            target, axis, value = fields
            if (not target.isdecimal() or int(target) not in nodes or axis not in {"1", "2", "3"}
                    or "_" in value or not math.isfinite(float(value))):
                raise ValueError
            terms[int(target), int(axis) - 1].append(float(value))
    if not terms:
        raise ValueError
    loads = {dof: math.fsum(values) for dof, values in terms.items()}
    return {"status": "available", **_cload_resultant(nodes, loads),
            **_archived_load_sets(nodes, sets, loads),
            "scope": "Archived CLOAD, global XYZ, undeformed coordinates; manifest mm/N. "
                     "Archived node sets only; not CAD face forces, areas or proof of uniformity."}


def _by_set(reactions: dict[str, list[float]], sets: dict) -> dict[str, list[float]]:
    """Add up reactions stated node by node under the restraint set that holds the nodes.

    A direction held on an inclined or sliding face is written for each node. One plate
    then listed a reaction for every one of its 1,900 edge nodes. Nodes on the edge
    between two faces belong to both sets and are listed under both names.
    """
    held = {name: set(ids) for name, ids in sets.items() if name.upper().startswith("BC_") and name not in reactions}
    grouped: dict[str, list[list[float]]] = defaultdict(list)
    for name, force in reactions.items():
        owners = [s for s, ids in held.items() if int(name) in ids] if name.isdigit() else []
        grouped["+".join(sorted(owners)) or name].append(force)
    return {name: [math.fsum(axis) for axis in zip(*forces)] for name, forces in grouped.items()}


def force_balance(deck: str, datasets: list[dict], *, load_set_names: list[str] | None = None) -> dict:
    """Compare support RF with independently summed loads from the solved deck."""
    try:
        nodes, supports, loads, equations, sets, gravity, elements = _loads_and_supports(deck)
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
        if load_set_names and not gravity:
            try:
                blocks = _uniform_blocks(deck, load_set_names, nodes, elements, sets)
            except (ArithmeticError, KeyError, StopIteration, ValueError):
                # Unsupported meshes or incomplete blocks do not invalidate equilibrium.
                blocks = {}
            if blocks:
                split["uniform_face_loads_n"] = blocks
        return {"status": "balanced" if balanced else "unbalanced", **split,
                "moment_origin_mm": origin, "applied_moment_n_mm": applied_moment,
                "reaction_moment_n_mm": reaction_moment,
                "moment_residual_n_mm": moment_residual, "moment_tolerance_n_mm": moment_tolerance,
                "supports_n": _by_set(reactions, sets), "applied_n": applied, "reaction_n": reaction,
                "residual_n": residual, "tolerance_n": tolerance}
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"status": "unknown", "reason": f"Missing or unsupported force evidence: {exc}"}
