"""Consistent nodal body loads for generated, single-material tetrahedral decks."""
from __future__ import annotations

import math

import numpy as np


def _density(deck, elements):
    # parse_mesh skips unsupported blocks and malformed connectivity. Verify
    # coverage before using its elements as the entire gravitating domain.
    materials, sections, densities = [], [], []
    count = 0
    key = ""
    for line in deck.upper().splitlines():
        line = line.strip().replace(" ", "")
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            key, *params = line.split(",")
            options = dict(p.split("=", 1) for p in params if "=" in p)
            if key == "*ELEMENT":
                if options.get("ELSET") != "EALL" or options.get("TYPE") not in {"C3D4", "C3D10"}:
                    raise ValueError("unsupported GRAV element block")
            elif key == "*MATERIAL":
                materials.append(options["NAME"])
            elif key == "*SOLIDSECTION":
                sections.append((options.get("ELSET"), options.get("MATERIAL")))
            elif key == "*DENSITY" and (not materials or params):
                raise ValueError("unsupported GRAV density")
        elif key == "*DENSITY":
            densities.append(float(line.rstrip(",")))
        elif key == "*ELEMENT" and not line.endswith(","):
            count += 1
    if (len(materials) != 1 or sections != [("EALL", materials[0])]
            or len(densities) != 1 or not 0 < densities[0] < math.inf
            or not elements or count != len(elements) or len({e[0] for e in elements}) != count):
        raise ValueError("incomplete or ambiguous GRAV mass")
    return densities[0]


def _volumes(xyz):
    """Integrate shape functions times Jacobian, including curved C3D10 edges."""
    # Barycentric derivatives with respect to the three natural coordinates.
    grad = np.vstack((-np.ones(3), np.eye(3)))
    if xyz.shape[1] == 4:
        shape = np.full((1, 4), 0.25)
        derivatives = grad[None]
    else:
        # Four symmetric integration points used by CalculiX for C3D10.
        a = 1 / math.sqrt(5)
        bary = (1 - a) / 4 + a * np.eye(4)
        i, j = np.array([(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]).T
        shape = np.hstack((bary * (2 * bary - 1), 4 * bary[:, i] * bary[:, j]))
        derivatives = np.concatenate((
            (4 * bary[:, :, None] - 1) * grad,
            4 * (bary[:, i, None] * grad[j] + bary[:, j, None] * grad[i]),
        ), axis=1)
    jacobian = (xyz - xyz[:, :1]).transpose(0, 2, 1)[:, None] @ derivatives
    det = np.linalg.det(jacobian)
    if not np.all(np.isfinite(det) & (det > 0)):
        raise ValueError("invalid GRAV element Jacobian")
    return det @ shape / (6 * len(shape))


def gravity_loads(deck, nodes, elements, fields):
    """Yield (node, axis), force in N, including loads on constrained nodes."""
    target, _, magnitude, *direction = fields
    unit = np.array(direction, dtype=float)
    if target.upper() != "EALL" or len(unit) != 3 or not math.isclose(math.hypot(*unit), 1, abs_tol=1e-6):
        raise ValueError("unsupported GRAV target or direction")
    body_force = _density(deck, elements) * float(magnitude) * unit
    components = body_force.tolist()
    for kind in {e[1] for e in elements}:
        cells = [ids for _, t, ids in elements if t == kind]
        xyz = np.array([[nodes[n] for n in ids] for ids in cells])
        volumes = _volumes(xyz)
        for ids, weights in zip(cells, volumes.tolist()):
            for node, volume in zip(ids, weights):
                for axis, value in enumerate(components):
                    if value:
                        yield (node, axis), volume * value
