"""Line pictures of a STEP model for the report: the whole model, and each overlap of two parts in red.

Run as a script by ``app.engineering_report``, like ``assembly_guide``, because hidden lines of many parts can be slow.
"""
from __future__ import annotations

import base64
import io
import json
import math
import sys
from pathlib import Path

from assembly_guide import _lines

EYE = (1, -1, 0.8)


def _png(groups: list[list], overlaps: list[tuple[int | None, object]], width: float) -> str:
    """Each group of solids in its own grey; overlaps are filled on top, because they lie inside the parts."""
    from matplotlib.collections import LineCollection, PolyCollection
    from matplotlib.figure import Figure

    drawn, flat = _lines([[s.wrapped for s in group] for group in groups], EYE)
    figure = Figure(figsize=(width, width), dpi=150)
    ax = figure.add_axes((0, 0, 1, 1))
    for lines, colour in zip(drawn, ("#333333", "#8a8a8a")):
        ax.add_collection(LineCollection(lines, colors=colour, linewidths=0.8, capstyle="round"))
    points = [p for lines in drawn for line in lines for p in line]
    low, high = [min(p[i] for p in points) for i in (0, 1)], [max(p[i] for p in points) for i in (0, 1)]
    size = max(h - l for l, h in zip(low, high))
    labels: dict[int, list] = {-1: [], 1: []}
    for number, solid in overlaps:
        corners, triangles = solid.tessellate(size / 500)
        corners = [flat(tuple(c)) for c in corners]
        ax.add_collection(PolyCollection([[corners[i] for i in t] for t in triangles], facecolors="#d62828",
                                         edgecolors="#d62828", linewidths=0.6))
        if number is not None:
            middle = [(min(c[i] for c in corners) + max(c[i] for c in corners)) / 2 for i in (0, 1)]
            side = 1 if middle[0] >= (low[0] + high[0]) / 2 else -1
            labels[side].append((middle, str(number)))
    for side, found in labels.items():  # one column beside the model on each side, so that no two cover each other
        level = -math.inf
        for middle, number in sorted(found, key=lambda one: one[0][1]):
            level = max(level + 0.08 * size, middle[1] + 0.04 * size)
            ax.annotate(number, middle, xytext=(high[0] + 0.03 * size if side > 0 else low[0] - 0.03 * size, level), fontsize=11,
                        ha="center", va="center", bbox={"boxstyle": "circle,pad=0.3", "fc": "white", "ec": "#d62828", "lw": 1},
                        arrowprops={"arrowstyle": "-", "color": "#d62828", "lw": 0.8})
    ax.set_xlim(low[0] - 0.08 * size, high[0] + 0.08 * size)
    ax.set_ylim(low[1] - 0.08 * size, high[1] + 0.08 * size)
    ax.set_aspect("equal")
    ax.axis("off")
    out = io.BytesIO()
    figure.savefig(out, format="png", bbox_inches="tight", pad_inches=0.05)
    return base64.b64encode(out.getvalue()).decode("ascii")


def draw(step: Path, pairs: list[list[list[float]]]) -> dict:
    """``pairs``: the bounding boxes of each two parts that overlap. A pair that cannot be drawn gets None."""
    from build123d import import_step

    solids = import_step(step).solids()
    boxes = [(*s.bounding_box().min, *s.bounding_box().max) for s in solids]

    def solid(box: list[float]):
        off = [max(abs(a - b) for a, b in zip(own, box)) for own in boxes]
        return solids[off.index(min(off))] if off and min(off) <= 0.05 else None

    return _draw_pairs(solids, [(solid(one), solid(other)) for one, other in pairs])


def _indexed(step: Path, request: dict) -> dict:
    """Use the same STEP explorer order as the direct interference check."""
    from build123d import Solid
    from OCP.TopoDS import TopoDS
    from step_check import IFSelect_RetDone, STEPControl_Reader, TopAbs_SOLID, _parts

    reader = STEPControl_Reader()
    if reader.ReadFile(str(step)) != IFSelect_RetDone or reader.TransferRoots() != reader.NbRootsForTransfer():
        raise ValueError("Incomplete STEP transfer")
    solids = [Solid(TopoDS.Solid_s(s)) for s in _parts(reader.OneShape(), TopAbs_SOLID)]
    if len(solids) != request["count"]:
        raise ValueError("STEP count changed")
    return _draw_pairs(solids, [(solids[a - 1], solids[b - 1]) for a, b in request["indices"]])


def _draw_pairs(solids, pairs) -> dict:
    shown: list[dict | None] = []
    overlaps = []
    for number, (a, b) in enumerate(pairs, 1):
        common = a & b if a and b else None
        pieces = [s for s in (common.solids() if common is not None and not isinstance(common, list) else
                              [s for c in common or [] for s in c.solids()])]
        if not pieces:
            shown.append(None)
            continue
        ends = [s.bounding_box() for s in pieces]
        box = [min(tuple(e.min)[i] for e in ends) for i in range(3)] + [max(tuple(e.max)[i] for e in ends) for i in range(3)]
        overlaps += [(number if i == 0 else None, piece) for i, piece in enumerate(pieces)]
        shown.append({"png": _png([[a], [b]], [(None, piece) for piece in pieces], 3.2), "box": [round(v, 3) for v in box]})
    return {"whole": _png([solids], overlaps, 5.0) if solids else None, "pairs": shown}


if __name__ == "__main__":
    model, info_file, result_file = map(Path, sys.argv[1:4])
    request = json.loads(info_file.read_text("utf-8"))
    render = _indexed if isinstance(request, dict) else draw
    result_file.write_text(json.dumps(render(model, request)), "utf-8")
