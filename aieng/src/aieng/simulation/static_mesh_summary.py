"""Geometric evidence from generated static tetrahedral meshes."""
from __future__ import annotations

import numpy as np

from .surface_loads import Vec, _TET_TYPES


def _check_coverage(deck: str, node_count: int, element_count: int) -> None:
    # parse_mesh overwrites duplicate nodes and skips malformed or unsupported
    # records. Count logical records without parsing the numbers a second time.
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
            node_count -= 1
            if line.count(",") != 3:
                raise ValueError("Invalid node record")
        elif section == "*ELEMENT":
            pending = line.endswith(",")
            if any(not field.strip() for field in line.removesuffix(",").split(",")):
                raise ValueError("Incomplete element connectivity")
            if not pending:
                element_count -= 1
    if pending or node_count or element_count:
        raise ValueError("Incomplete mesh or duplicate nodes")


def mesh_summary(
    deck: str, nodes: dict[int, Vec], elements: list[tuple[int, str, list[int]]],
) -> dict:
    """Return XYZ bounds and summed straight tet volumes for parse_mesh(deck) in mm."""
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
        with np.errstate(over="raise", invalid="raise"):
            for kind in {t for _, t, _ in elements}:
                xyz = np.array([[nodes[i] for i in ids] for _, t, ids in elements if t == kind])
                edges = xyz[:, 1:4] - xyz[:, :1]
                scale = np.abs(edges).max(axis=(1, 2))
                det = np.linalg.det(edges)
                if np.any(det <= 1e-12 * scale**3):
                    raise ValueError("Degenerate or inverted tetrahedron")
                if kind == "C3D10":
                    # Allow deck rounding relative to local size, not distance from origin.
                    a, b = [0, 1, 2, 0, 1, 2], [1, 2, 0, 3, 3, 3]
                    mid = (xyz[:, a] + xyz[:, b]) / 2
                    if np.any(np.abs(xyz[:, 4:] - mid) > 1e-10 * scale[:, None, None]):
                        raise ValueError("Non-midpoint C3D10 nodes")
                volume += float((det / 6).sum())
        if not 0 < volume < np.inf:
            raise ValueError("Invalid mesh volume")
        return {
            "status": "computed",
            "bounds_mm": {"min": points.min(axis=0).tolist(), "max": points.max(axis=0).tolist()},
            "volume_mm3": volume,
        }
    except FloatingPointError:
        return {"status": "unknown", "reason": "Mesh geometry outside numerical range"}
    except ValueError as exc:
        return {"status": "unknown", "reason": str(exc)}
