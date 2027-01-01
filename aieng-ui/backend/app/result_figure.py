"""Contour pictures of a solved run, for the engineering report: von Mises stress and temperature.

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
import math
import tempfile
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Corner-node faces of a tetrahedron, each with the index of the opposite node.
_TET_FACES = (((0, 1, 2), 3), ((0, 3, 1), 2), ((1, 3, 2), 0), ((2, 3, 0), 1))
# (elevation, azimuth) in degrees. The first one that shows the peak is used.
_VIEWS = tuple((elevation, azimuth) for elevation in (25.0, -25.0) for azimuth in (-55.0, 125.0, 35.0, -145.0))
_OPPOSITE_VIEWS = ((25.0, -55.0), (-25.0, 125.0))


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


def _fields(frd_bytes: bytes) -> dict[str, Any]:
    from aieng.simulation.frd_result_extractor import parse_frd

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "result.frd"
        path.write_bytes(frd_bytes)
        return parse_frd(path)


def _nodal_temperature(frd_bytes: bytes) -> dict[int, float]:
    fields = _fields(frd_bytes)
    found = (fields.get("NDTEMP") or fields.get("TEMP") or {}).get("node_data") or {}
    return {int(node): values[0] for node, values in found.items() if values and values[0] is not None}


def _nodal_von_mises(frd_bytes: bytes) -> dict[int, float]:
    from aieng.simulation.field_derivation import stress_tensor_from_frd, von_mises

    fields = _fields(frd_bytes)
    stress = fields.get("STRESS") or fields.get("S") or {}
    components = stress.get("components")
    out: dict[int, float] = {}
    for nid, vals in (stress.get("node_data") or {}).items():
        tensor = stress_tensor_from_frd(components, vals)
        if tensor is not None and all(v is not None for v in tensor):
            out[int(nid)] = von_mises(tensor)
    return out


Face = tuple[tuple[int, int, int], tuple[float, float, float]]


def _outer_surface(nodes: dict[int, tuple[float, float, float]], tets: list[tuple[int, ...]]) -> list[Face]:
    """Tetrahedron faces that belong to exactly one element, each with its outward unit normal."""
    keyed = [(tuple(sorted((tet[a], tet[b], tet[c]))), (tet[a], tet[b], tet[c]), tet[o])
             for tet in tets if all(n in nodes for n in tet)
             for (a, b, c), o in _TET_FACES]
    counts = Counter(key for key, _tri, _opp in keyed)
    surface: list[Face] = []
    for key, tri, opposite in keyed:
        if counts[key] != 1:
            continue
        p0, p1, p2 = (nodes[n] for n in tri)
        u, v = [b - a for a, b in zip(p0, p1)], [b - a for a, b in zip(p0, p2)]
        normal = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        length = math.hypot(*normal) or 1.0
        if _dot(normal, [b - a for a, b in zip(p0, nodes[opposite])]) > 0:  # it must point away from the element
            length = -length
        surface.append((tri, tuple(value / length for value in normal)))
    return surface


def _dot(a: Any, b: Any) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _eye(view: tuple[float, float]) -> tuple[float, float, float]:
    """Unit vector from the part towards the camera."""
    elev, azim = map(math.radians, view)
    return math.cos(elev) * math.cos(azim), math.cos(elev) * math.sin(azim), math.sin(elev)


def _in_sight(point: tuple[float, float, float], corners: Any, view: tuple[float, float]) -> bool:
    """Whether no surface triangle lies between the point and the camera (Moeller-Trumbore, all triangles at once)."""
    import numpy as np

    eye = np.array(_eye(view))
    first, second, from_corner = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0], point - corners[:, 0]
    p, q = np.cross(eye, second), np.cross(from_corner, first)
    with np.errstate(divide="ignore", invalid="ignore"):
        scale = 1 / (first * p).sum(1)
        u, v, distance = (from_corner * p).sum(1) * scale, q @ eye * scale, (second * q).sum(1) * scale
    # The triangles around the point itself are met at distance zero.
    nearest = 1e-3 * np.ptp(corners.reshape(-1, 3), axis=0).max()
    return not np.any((u >= 0) & (v >= 0) & (u + v <= 1) & (distance > nearest))


def _facing(surface: list[Face], view: tuple[float, float]) -> list[Face]:
    """The faces turned towards the camera.

    matplotlib sorts polygons by depth only roughly, and hidden faces bled through as dark speckles.
    """
    eye = _eye(view)
    return [face for face in surface if _dot(face[1], eye) > 0]


def _touches(node: int, tri: tuple[int, int, int], nodes: dict) -> bool:
    """Whether the node is a corner of the triangle or lies in the middle of an edge, as in a quadratic element."""
    if node in tri:
        return True
    return any(math.dist(nodes[node], [(p + q) / 2 for p, q in zip(nodes[a], nodes[b])]) < 0.1 * math.dist(nodes[a], nodes[b])
               for a, b in (tri[:2], tri[1:], tri[::2]))


def _draw(ax: Any, nodes: dict, faces: list[Face], rgba: Any, view: tuple[float, float]) -> None:
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    light = _eye((math.copysign(54.0, view[0]), view[1]))
    rgba[:, :3] *= [[0.55 + 0.45 * max(0.0, _dot(normal, light))] for _tri, normal in faces]
    # Edges in each triangle's own colour close the hairline seams matplotlib
    # leaves between polygons, through which hidden faces showed as a grid.
    ax.add_collection3d(Poly3DCollection([[nodes[n] for n in tri] for tri, _normal in faces],
                                         facecolors=rgba, edgecolors=rgba, linewidths=0.4))
    axes = list(zip(*(nodes[n] for tri, _normal in faces for n in tri)))
    for limit, values in zip((ax.set_xlim, ax.set_ylim, ax.set_zlim), axes):
        limit(min(values), max(values))
    ax.set_box_aspect([max(values) - min(values) or 1.0 for values in axes])
    ax.view_init(elev=view[0], azim=view[1])
    ax.set_axis_off()


def _png(fig: Any) -> str:
    import matplotlib.pyplot as plt

    from PIL import Image, ImageChops

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    picture = Image.open(buf).convert("RGB")
    # A flat part leaves most of its plot empty.
    drawn = ImageChops.difference(picture, Image.new("RGB", picture.size, "white")).getbbox()
    buf = io.BytesIO()
    picture.crop(drawn).save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def render_von_mises_figure(package_path: str | Path) -> dict[str, Any] | None:
    """Render the source run's surface von Mises. None when there is nothing to draw.

    Returns ``{png_base64, run_id, peak_mpa, peak_xyz, min_mpa, surface_triangles}``.
    """
    return _contour(package_path, _nodal_von_mises, "von Mises stress (MPa)")


def render_temperature_figure(package_path: str | Path, unit: str) -> dict[str, Any] | None:
    """The same picture of the temperatures; ``peak_mpa`` and ``min_mpa`` are then in ``unit``."""
    return _contour(package_path, _nodal_temperature, f"Temperature ({unit})")


def _contour(package_path: str | Path, read_values: Callable[[bytes], dict[int, float]], label: str) -> dict[str, Any] | None:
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
    vm = read_values(frd)
    if not nodes or not tets or not vm:
        return None

    import numpy as np

    surface = [face for face in _outer_surface(nodes, tets) if all(n in vm for n in face[0])]
    if not surface:
        return None
    peak_node = max(vm, key=vm.get)
    peak_xyz = nodes.get(peak_node)
    peak_visible = False
    corners = np.array([[nodes[n] for n in tri] for tri, _normal in surface])
    for view in _VIEWS:
        faces = _facing(surface, view)
        if peak_visible := (any(_touches(peak_node, tri, nodes) for tri, _normal in faces)
                            and _in_sight(peak_xyz, corners, view)):
            break
    else:
        view = _VIEWS[0]
        faces = _facing(surface, view)

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import cm, colors

    # The scale spans every node, so the colour bar agrees with the reported peak
    # even when the peak sits inside the part.
    lo, hi = min(vm.values()), max(vm.values())
    norm = colors.Normalize(vmin=lo, vmax=hi if hi > lo else lo + 1e-9)
    cmap = matplotlib.colormaps["turbo"]
    fig = plt.figure(figsize=(8.0, 5.6), dpi=110)
    ax = fig.add_subplot(111, projection="3d")
    _draw(ax, nodes, faces, cmap(norm([sum(vm[n] for n in tri) / 3.0 for tri, _normal in faces])), view)
    if peak_xyz and peak_visible:
        ax.computed_zorder = False  # else matplotlib may draw the dot behind the part
        ax.scatter(*peak_xyz, color="white", edgecolor="black", linewidth=1.5, s=55, depthshade=False, zorder=10,
                   clip_on=False)
    fig.colorbar(cm.ScalarMappable(norm=norm, cmap=cmap), ax=ax, shrink=0.7, pad=0.02, label=label)
    return {
        "png_base64": _png(fig),
        "run_id": run_id,
        "peak_mpa": round(vm[peak_node], 4),
        "peak_xyz": [round(c, 3) for c in peak_xyz] if peak_xyz else None,
        "min_mpa": round(lo, 4),
        "peak_visible": peak_visible,
        "surface_triangles": len(faces),
    }


def _node_sets(deck: str, wanted: set[str]) -> dict[str, set[int]]:
    """The node numbers of the named sets of a deck. Names are compared in capitals, as CalculiX does."""
    sets: dict[str, set[int]] = {}
    current: set[int] | None = None
    for raw in deck.splitlines():
        line = raw.strip()
        if line.startswith("**"):
            continue
        if line.startswith("*"):
            fields = dict(part.split("=", 1) for part in line.upper().replace(" ", "").split(",") if "=" in part)
            name = fields.get("NSET") if line.upper().startswith("*NSET") else None
            current = sets.setdefault(name, set()) if name in wanted else None
        elif current is not None:
            current.update(int(part) for part in line.split(",") if part.strip().isdigit())
    return sets


def _held_one_by_one(deck: str) -> set[int]:
    """Nodes restrained by their own number: a sliding, symmetry or hinge support, or one held in some directions."""
    held: set[int] = set()
    card = ""
    for raw in deck.splitlines():
        line = raw.strip()
        if line.startswith("*"):
            card = card if line.startswith("**") else line.upper().split(",")[0].strip()
        elif card in ("*BOUNDARY", "*EQUATION"):
            fields = line.split(",")
            if len(fields) > 1 and fields[0].strip().isdigit():
                held.add(int(fields[0]))
    return held


def render_setup_figure(package_path: str | Path) -> dict[str, Any] | None:
    """Where the source run was held (blue) and loaded (red), from two opposite sides.

    The faces are the node sets of that run's own deck. None when the run did not record what they were for.
    """
    try:
        with zipfile.ZipFile(package_path) as zf:
            run_id = _source_run(zf)
            if not run_id:
                return None
            deck = zf.read(f"simulation/runs/{run_id}/solver_input.inp").decode("utf-8", "replace")
            record = json.loads(zf.read(f"simulation/runs/{run_id}/deck_provenance.json"))
        restrained = record["restraint_dofs"]
        entities = {name.upper(): ids for name, ids in record["setup_nsets"].items()}
    except (KeyError, OSError, ValueError, AttributeError, TypeError, zipfile.BadZipFile):
        return None
    nodes, tets = _deck_mesh(deck)
    sets = _node_sets(deck, set(entities))
    single = _held_one_by_one(deck)
    colours = {name: (0.16, 0.42, 0.85, 1.0) if any(i in restrained for i in entities[name]) or (ids and ids <= single)
               else (0.88, 0.2, 0.16, 1.0) for name, ids in sets.items()}
    surface = _outer_surface(nodes, tets)
    if not surface or not sets:
        return None

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    fig = plt.figure(figsize=(8.0, 3.9), dpi=110)
    for place, view in enumerate(_OPPOSITE_VIEWS, 1):
        faces = _facing(surface, view)
        rgba = np.array([next((colours[name] for name, members in sets.items() if members.issuperset(tri)),
                              (0.8, 0.82, 0.85, 1.0)) for tri, _normal in faces])
        ax = fig.add_subplot(1, 2, place, projection="3d")
        _draw(ax, nodes, faces, rgba, view)
        low = [limits[0] for limits in (ax.get_xlim(), ax.get_ylim(), ax.get_zlim())]
        reach = 0.2 * max(b - a for a, b in (ax.get_xlim(), ax.get_ylim(), ax.get_zlim()))
        start = [value - 0.3 * reach for value in low]
        # Room for the arrows, so that nothing is cut off at the edge of the picture.
        limits = [(first, limit[1]) for first, limit in zip(start, (ax.get_xlim(), ax.get_ylim(), ax.get_zlim()))]
        ax.set(xlim=limits[0], ylim=limits[1], zlim=limits[2])
        ax.set_box_aspect([b - a for a, b in limits], zoom=0.85)
        for axis, name in enumerate("XYZ"):
            tip = [value + reach * (i == axis) for i, value in enumerate(start)]
            ax.plot(*zip(start, tip), color="#334155", linewidth=1.2)
            ax.text(*[value + 0.35 * reach * (i == axis) for i, value in enumerate(tip)], name, fontsize=8,
                    ha="center", va="center", color="#334155")
    fig.subplots_adjust(0, 0, 1, 1, 0, 0)
    return {"png_base64": _png(fig), "run_id": run_id}
