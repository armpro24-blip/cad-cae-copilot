"""A von Mises contour picture of a solved run, for the engineering report.

The first thing an engineer looks for in an analysis report is where the stress
is. The report carried only the geometry thumbnail. This renders the run's own
nodal von Mises on the outer surface of the mesh that run solved, read from the
run's deck and FRD (never `simulation/mesh/mesh.inp`, which is the LATEST mesh
and may belong to a later edit). Values are CalculiX's nodal-averaged stresses,
the same basis as `max_von_mises_stress`.
"""
from __future__ import annotations

import base64
import io
import json
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

# Corner-node faces of a tetrahedron, each with the index of the opposite node.
_TET_FACES = (((0, 1, 2), 3), ((0, 3, 1), 2), ((1, 3, 2), 0), ((2, 3, 0), 1))
_ELEVATION_DEG, _AZIMUTH_DEG = 25.0, -55.0


def _source_run(zf: zipfile.ZipFile) -> str | None:
    """The run the package's metrics came from, else the newest run with a result."""
    names = set(zf.namelist())
    try:
        metrics = json.loads(zf.read("results/computed_metrics.json"))
        run_id = (metrics.get("metrics_source") or {}).get("run_id")
        if run_id and f"simulation/runs/{run_id}/outputs/result.frd" in names:
            return str(run_id)
    except (KeyError, ValueError, AttributeError):
        pass
    runs = sorted(n.split("/")[2] for n in names
                  if n.startswith("simulation/runs/") and n.endswith("/outputs/result.frd"))
    return runs[-1] if runs else None


def _deck_mesh(deck: str) -> tuple[dict[int, tuple[float, float, float]], list[tuple[int, ...]]]:
    """Nodes and tetrahedra (corner nodes) of a CalculiX deck."""
    nodes: dict[int, tuple[float, float, float]] = {}
    tets: list[tuple[int, ...]] = []
    section, pending, width = "", [], 0
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            upper = line.upper().replace(" ", "")
            if upper.startswith("*NODE") and not upper.startswith("*NODEPRINT") and not upper.startswith("*NODEFILE"):
                section = "node"
            elif upper.startswith("*ELEMENT") and ("TYPE=C3D10" in upper or "TYPE=C3D4" in upper):
                # id + 10 nodes for C3D10, id + 4 for C3D4; a record may wrap lines.
                section, pending, width = "tet", [], (11 if "TYPE=C3D10" in upper else 5)
            else:
                section = ""
            continue
        parts = [p for p in line.split(",") if p.strip()]
        if section == "node" and len(parts) >= 4:
            nodes[int(parts[0])] = (float(parts[1]), float(parts[2]), float(parts[3]))
        elif section == "tet":
            pending.extend(int(p) for p in parts)
            if len(pending) >= width:
                tets.append(tuple(pending[1:5]))
                pending = []
    return nodes, tets


def _nodal_von_mises(frd_bytes: bytes) -> dict[int, float]:
    from aieng.simulation.field_derivation import stress_tensor_from_frd, von_mises
    from aieng.simulation.frd_result_extractor import parse_frd

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "result.frd"
        path.write_bytes(frd_bytes)
        fields = parse_frd(path)
    stress = fields.get("STRESS") or fields.get("S") or {}
    components = stress.get("components")
    out: dict[int, float] = {}
    for nid, vals in (stress.get("node_data") or {}).items():
        tensor = stress_tensor_from_frd(components, vals)
        if tensor is not None and all(v is not None for v in tensor):
            out[int(nid)] = von_mises(tensor)
    return out


def render_von_mises_figure(package_path: str | Path) -> dict[str, Any] | None:
    """Render the source run's surface von Mises. None when there is nothing to draw.

    Returns ``{png_base64, run_id, peak_mpa, peak_xyz, min_mpa, surface_triangles}``.
    """
    try:
        with zipfile.ZipFile(package_path) as zf:
            run_id = _source_run(zf)
            if not run_id:
                return None
            deck = zf.read(f"simulation/runs/{run_id}/solver_input.inp").decode("utf-8", "replace")
            frd = zf.read(f"simulation/runs/{run_id}/outputs/result.frd")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    nodes, tets = _deck_mesh(deck)
    vm = _nodal_von_mises(frd)
    if not nodes or not tets or not vm:
        return None

    import math

    def sub(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
        return (a[0] - b[0], a[1] - b[1], a[2] - b[2])

    def cross(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])

    def dot(a: tuple[float, ...], b: tuple[float, ...]) -> float:
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    # The outer surface: tetrahedron faces that belong to exactly one element,
    # each with its outward unit normal (pointing away from the opposite node).
    keyed = [(tuple(sorted((tet[a], tet[b], tet[c]))), (tet[a], tet[b], tet[c]), tet[o])
             for tet in tets if all(n in nodes for n in tet)
             for (a, b, c), o in _TET_FACES]
    counts = Counter(key for key, _tri, _opp in keyed)
    elev, azim = math.radians(_ELEVATION_DEG), math.radians(_AZIMUTH_DEG)
    view = (math.cos(elev) * math.cos(azim), math.cos(elev) * math.sin(azim), math.sin(elev))
    light = (0.3, -0.5, 0.8)
    surface: list[tuple[int, int, int]] = []
    shade: list[float] = []
    for key, tri, opposite in keyed:
        if counts[key] != 1 or not all(n in vm for n in tri):
            continue
        p0, p1, p2 = (nodes[n] for n in tri)
        normal = cross(sub(p1, p0), sub(p2, p0))
        length = math.sqrt(dot(normal, normal)) or 1.0
        if dot(normal, sub(nodes[opposite], p0)) > 0:
            normal = tuple(-c for c in normal)
        normal = tuple(c / length for c in normal)
        # Drop faces turned away from the camera: matplotlib sorts polygons by
        # depth only roughly, and hidden faces bled through as dark speckles.
        if dot(normal, view) <= 0:
            continue
        surface.append(tri)
        shade.append(0.55 + 0.45 * max(0.0, dot(normal, light) / math.sqrt(dot(light, light))))
    if not surface:
        return None

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import cm, colors
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    values = [sum(vm[n] for n in tri) / 3.0 for tri in surface]
    # The scale spans every node, so the colour bar agrees with the reported peak
    # even when the peak sits on a face turned away from this view.
    lo, hi = min(vm.values()), max(vm.values())
    norm = colors.Normalize(vmin=lo, vmax=hi if hi > lo else lo + 1e-9)
    cmap = matplotlib.colormaps["turbo"]
    peak_node = max(vm, key=vm.get)
    peak_xyz = nodes.get(peak_node)
    peak_visible = any(peak_node in tri for tri in surface)

    fig = plt.figure(figsize=(8.0, 5.6), dpi=110)
    ax = fig.add_subplot(111, projection="3d")
    polys = [[nodes[n] for n in tri] for tri in surface]
    rgba = cmap(norm(values))
    rgba[:, :3] *= [[s] for s in shade]
    # Edges in each triangle's own colour close the hairline seams matplotlib
    # leaves between polygons, through which hidden faces showed as a grid.
    ax.add_collection3d(Poly3DCollection(polys, facecolors=rgba, edgecolors=rgba, linewidths=0.4))
    xs, ys, zs = zip(*(nodes[n] for tri in surface for n in tri))
    spans = [max(v) - min(v) or 1.0 for v in (xs, ys, zs)]
    ax.set_xlim(min(xs), max(xs)); ax.set_ylim(min(ys), max(ys)); ax.set_zlim(min(zs), max(zs))
    ax.set_box_aspect(spans)
    ax.view_init(elev=_ELEVATION_DEG, azim=_AZIMUTH_DEG)
    ax.set_axis_off()
    if peak_xyz and peak_visible:
        ax.scatter(*peak_xyz, color="red", s=40, depthshade=False, zorder=10)
    mappable = cm.ScalarMappable(norm=norm, cmap=cmap)
    fig.colorbar(mappable, ax=ax, shrink=0.7, pad=0.02, label="von Mises stress (MPa)")
    where = "red dot" if peak_visible else "on a face not visible from this side"
    ax.set_title(f"Von Mises stress, {run_id} (nodal-averaged); peak {vm[peak_node]:.4g} MPa ({where})",
                 fontsize=10)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return {
        "png_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
        "run_id": run_id,
        "peak_mpa": round(vm[peak_node], 4),
        "peak_xyz": [round(c, 3) for c in peak_xyz] if peak_xyz else None,
        "min_mpa": round(lo, 4),
        "peak_visible": peak_visible,
        "surface_triangles": len(surface),
    }
