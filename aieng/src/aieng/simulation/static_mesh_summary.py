"""Geometric evidence from generated static tetrahedral meshes."""
from __future__ import annotations

import numpy as np

from .parse_once import parse_once
from .surface_loads import Vec, _TET_TYPES

DEGENERATE_VOL_RATIO = 1e-4


def _check_coverage(deck: str, node_count: int, element_count: int) -> None:
    if parse_once(_count_records, deck) != (node_count, element_count):
        raise ValueError("Incomplete mesh or duplicate nodes")


def _count_records(deck: str) -> tuple[int, int]:
    # parse_mesh overwrites duplicate nodes and skips malformed or unsupported
    # records. Count logical records without parsing the numbers a second time.
    node_count = element_count = 0
    section = ""
    pending = False
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            if pending:
                raise ValueError("Incomplete element block")
            section, *params = line.upper().replace(" ", "").split(",")
            if section in {"*INCLUDE", "*SYSTEM", "*NGEN", "*ELGEN", "*NFILL", "*NCOPY", "*ELCOPY"}:
                raise ValueError("Unsupported mesh directive")
            if section == "*ELEMENT":
                types = [p[5:] for p in params if p.startswith("TYPE=")]
                if len(types) != 1 or types[0] not in _TET_TYPES:
                    raise ValueError("Unsupported element type")
                pending = True
            if section in {"*NODE", "*ELEMENT"} and any(p.startswith(("INPUT=", "SYSTEM=")) for p in params):
                raise ValueError("Unsupported mesh source or coordinates")
        elif section == "*NODE":
            node_count += 1
            if line.count(",") != 3:
                raise ValueError("Invalid node record")
        elif section == "*ELEMENT":
            pending = line.endswith(",")
            if any(not field.strip() for field in line.removesuffix(",").split(",")):
                raise ValueError("Incomplete element connectivity")
            if not pending:
                element_count += 1
    if pending:
        raise ValueError("Incomplete mesh or duplicate nodes")
    return node_count, element_count


def mesh_summary(
    deck: str, nodes: dict[int, Vec], elements: list[tuple[int, str, list[int]]],
    *, analysis_type: str = "static",
) -> dict:
    """Report flat corner tets and, when supported, bounds and straight tet volume in mm."""
    try:
        _check_coverage(deck, len(nodes), len(elements))
        if not elements or not nodes:
            raise ValueError("Missing mesh")
        points = np.array(list(nodes.values()))
        if not np.isfinite(points).all():
            raise ValueError("Nonfinite mesh coordinates")
        seen_ids = set()
        seen_cells = set()
        used = set()
        for eid, kind, ids in elements:
            if len(ids) != _TET_TYPES.get(kind) or len(set(ids)) != len(ids):
                raise ValueError("Invalid tetrahedral connectivity")
            if not all(i in nodes for i in ids):
                raise ValueError("Missing mesh node")
            cell = tuple(sorted(nodes[i] for i in ids[:4]))
            if eid in seen_ids or cell in seen_cells:
                raise ValueError("Duplicate mesh element")
            seen_ids.add(eid)
            seen_cells.add(cell)
            used.update(ids)
        if len(used) != len(nodes):
            raise ValueError("Unreferenced mesh nodes")

        volume = 0.0
        reason = None
        flat_count = 0
        sample = []
        a, b = [0, 1, 2, 0, 1, 2], [1, 2, 0, 3, 3, 3]
        with np.errstate(over="raise", invalid="raise"):
            for kind in sorted({t for _, t, _ in elements}):
                group = [e for e in elements if e[1] == kind]
                xyz = np.array([[nodes[i] for i in ids] for _, _, ids in group])
                edges = xyz[:, 1:4] - xyz[:, :1]
                scale = np.abs(edges).max(axis=(1, 2))
                det = np.linalg.det(edges)
                mean_edge = np.linalg.norm(xyz[:, a] - xyz[:, b], axis=2).mean(axis=1)
                flat = np.flatnonzero((mean_edge == 0) | (np.abs(det) / 6 < DEGENERATE_VOL_RATIO * mean_edge**3))
                flat_count += len(flat)
                sample.extend(group[i][0] for i in flat[:10 - len(sample)])
                if np.any(det <= 1e-12 * scale**3):
                    reason = "Degenerate or inverted tetrahedron"
                if kind == "C3D10":
                    # Allow deck rounding relative to local size, not distance from origin.
                    mid = (xyz[:, a] + xyz[:, b]) / 2
                    if np.any(np.abs(xyz[:, 4:] - mid) > 1e-10 * scale[:, None, None]):
                        reason = reason or "Non-midpoint C3D10 nodes"
                volume += float((det / 6).sum())
        evidence = {}
        # Curved quadratic tets still have known node and element counts.
        if analysis_type == "modal":
            evidence.update(node_count=len(nodes), element_count=len(elements),
                            element_types=sorted({kind for _, kind, _ in elements}))
        if flat_count:
            evidence["warning"] = {
                "code": "degenerate_tetrahedra", "count": flat_count,
                "element_ids": sample, "threshold": DEGENERATE_VOL_RATIO,
            }
        if reason:
            return {"status": "unknown", "reason": reason, **evidence}
        if not 0 < volume < np.inf:
            raise ValueError("Invalid mesh volume")
        return {
            "status": "computed",
            "bounds_mm": {"min": points.min(axis=0).tolist(), "max": points.max(axis=0).tolist()},
            "volume_mm3": volume,
            **evidence,
        }
    except FloatingPointError:
        return {"status": "unknown", "reason": "Mesh geometry outside numerical range"}
    except ValueError as exc:
        return {"status": "unknown", "reason": str(exc)}
