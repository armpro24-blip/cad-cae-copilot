"""Assembly instructions as a PDF: one picture per step, with the new parts in blue and pulled out the way they go in.

Run as a script by ``app.drawings``, like ``drawing_sheet``, because hidden lines of many parts can be slow.
"""
from __future__ import annotations

import json
import math
import re
import sys
import textwrap
from pathlib import Path

AXES = {"+Z": (0, 0, 1), "-Z": (0, 0, -1), "+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0)}
# A word, or one Chinese character, with the brackets and punctuation that must not be parted from it.
PIECE = re.compile(r"[（《“【]*(?:[!-\u2e7f]+|\S)[，。、；：）》”】！？]*")
BLOCKED = 0.15  # share of a part's points that meet another part on the way out
CJK = ("Microsoft YaHei", "Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans SC", "SimHei", "PingFang SC", "WenQuanYi Micro Hei")
WORDS = {"en": ("Assembly instructions", "Item", "Qty", "Part", "Size (mm)", "Material", "Step"),
         "zh": ("装配说明", "序号", "数量", "零件", "尺寸 (mm)", "材料", "步骤")}


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


class Body:
    """One solid of the assembly, where it ends up."""

    def __init__(self, solid, item: int):
        box = solid.bounding_box()
        self.solid, self.item = solid, item
        self.low, self.high = tuple(box.min), tuple(box.max)

    def reach(self, axis) -> tuple[float, float]:
        ends = [_dot(self.low, axis), _dot(self.high, axis)]
        return min(ends), max(ends)

    def inner_points(self) -> list[tuple]:
        """Points just under the surface, deep enough that a thread modelled at its nominal size does not count as contact."""
        solid = self.solid
        depth = min(0.1 * min(b - a for a, b in zip(self.low, self.high)), 0.5 * solid.volume / solid.area)
        points = []
        for face in sorted(solid.faces(), key=lambda f: -f.area)[:20]:
            for uv in ((0.5, 0.5), (0.2, 0.2), (0.8, 0.8), (0.2, 0.8), (0.8, 0.2)):
                try:
                    at, normal = face.position_at(*uv), face.normal_at(face.position_at(*uv))
                except Exception:  # noqa: BLE001 - a pole or seam has no normal; the other points remain
                    continue
                under = tuple(a - depth * n for a, n in zip(at, normal))
                if solid.is_inside(under):  # a wall thinner than the depth would be left through its back
                    points.append(under)
        return points or [tuple((a + b) / 2 for a, b in zip(self.low, self.high))]


def _ways(body: Body, present: list[Body]) -> dict[str, float]:
    """For each axis the share of the part's points that meet a present part when it is pulled out that way."""
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

    points = body.inner_points()
    met = {name: [False] * len(points) for name in AXES}
    for other in present:
        ray = None
        for name, axis in AXES.items():
            if other.reach(axis)[1] <= body.reach(axis)[0] + 1e-3 or not _in_the_way(body, other, axis):
                continue
            if ray is None:
                ray = IntCurvesFace_ShapeIntersector()
                ray.Load(other.solid.wrapped, 1e-4)
            for i, point in enumerate(points):
                if not met[name][i]:
                    ray.PerformNearest(gp_Lin(gp_Pnt(*point), gp_Dir(*axis)), 0, 1e6)
                    met[name][i] = ray.NbPnt() > 0
    return {name: sum(hits) / max(len(hits), 1) for name, hits in met.items()}


def _in_the_way(body: Body, other: Body, axis) -> bool:
    return all(a or (hi > lo2 + 1e-3 and lo < hi2 - 1e-3)
               for a, lo, hi, lo2, hi2 in zip(axis, body.low, body.high, other.low, other.high))


def _pull_out(new: list[Body], present: list[Body], wanted: str | None, gap: float) -> tuple[list[tuple], list[str], dict[int, tuple[str, bool]]]:
    """How far each new part is drawn from its place, from which side it comes, and each blocked part's best side and whether that is free."""
    ways, blocked = [], {}
    for i, body in enumerate(new):
        share = _ways(body, present)
        free = min(share.values())
        best = next(name for name in AXES if share[name] <= free + 0.02)
        ways.append(wanted or best)
        if share[ways[i]] > BLOCKED:
            blocked[i] = (best, free <= BLOCKED)
    shifts = [(0.0, 0.0, 0.0)] * len(new)
    for name, axis in AXES.items():
        front: list[tuple[Body, float]] = [(body, 0.0) for body in present]
        mine = [i for i, way in enumerate(ways) if way == name]
        for i in sorted(mine, key=lambda i: new[i].reach(axis)[1]):
            tops = [other.reach(axis)[1] + moved for other, moved in front if _in_the_way(new[i], other, axis)]
            far = max(0.0, max(tops) - new[i].reach(axis)[0] + gap) if tops else 0.0
            shifts[i] = tuple(far * a for a in axis)
            front.append((new[i], far))
    return shifts, ways, blocked


def _lines(groups: list[list], eye) -> tuple[list[list], callable]:
    """Visible lines of each group of solids, hidden by all of them, and the projection of a point."""
    from build123d import Edge
    from OCP.BRep import BRep_Builder
    from OCP.BRepLib import BRepLib
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.HLRAlgo import HLRAlgo_Projector
    from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound

    size = math.hypot(*eye)
    eye = tuple(e / size for e in eye)
    right = (-eye[1], eye[0], 0.0)
    right = tuple(r / math.hypot(*right) for r in right)
    up = (eye[1] * right[2] - eye[2] * right[1], eye[2] * right[0] - eye[0] * right[2], eye[0] * right[1] - eye[1] * right[0])
    algo, shapes = HLRBRep_Algo(), []
    for solids in groups:
        shape = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(shape)
        for solid in solids:
            builder.Add(shape, solid)
        shapes.append(shape)
        if solids:
            algo.Add(shape)
    algo.Projector(HLRAlgo_Projector(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*eye), gp_Dir(*right))))
    algo.Update()
    algo.Hide()
    seen, drawn = HLRBRep_HLRToShape(algo), []
    for shape, solids in zip(shapes, groups):
        lines: list[list[tuple[float, float]]] = []
        for read in (seen.VCompound, seen.OutLineVCompound) if solids else ():
            found = read(shape)
            if found is None or found.IsNull():
                continue
            BRepLib.BuildCurves3d_s(found)
            explorer = TopExp_Explorer(found, TopAbs_EDGE)
            while explorer.More():
                edge = Edge(TopoDS.Edge_s(explorer.Current()))
                straight = edge.geom_type.name == "LINE"
                lines.append([(p.X, p.Y) for p in edge.positions([0, 1] if straight else [i / 16 for i in range(17)])])
                explorer.Next()
        drawn.append(lines)
    return drawn, lambda p: (_dot(p, right), _dot(p, up))


def _picture(ax, done: list[Body], new: list[Body], shifts: list[tuple], ways: list[str], numbers: bool) -> None:
    from matplotlib.collections import LineCollection

    # Look from the side the new parts come from, so the finished part does not hide them.
    eye = (-1 if "-X" in ways and "+X" not in ways else 1, 1 if "+Y" in ways and "-Y" not in ways else -1,
           -0.8 if ways and set(ways) == {"-Z"} else 0.8)
    moved = [body.solid.translate(shift).wrapped for body, shift in zip(new, shifts)]
    (old, fresh), flat = _lines([[b.solid.wrapped for b in done], moved], eye)
    ax.add_collection(LineCollection(old, colors="#555555", linewidths=0.45, capstyle="round"))
    ax.add_collection(LineCollection(fresh, colors="#0b57c5", linewidths=0.9, capstyle="round"))
    points = [p for line in (*old, *fresh) for p in line]
    left, right = min(p[0] for p in points), max(p[0] for p in points)
    low, high = min(p[1] for p in points), max(p[1] for p in points)
    tips: dict[int, tuple[tuple[float, float], int]] = {}
    for body, shift in zip(new, shifts):
        middle = tuple((a + b) / 2 for a, b in zip(body.low, body.high))
        start, end = flat(tuple(m + s for m, s in zip(middle, shift))), flat(middle)
        if math.dist(start, end) > 1e-6:
            ax.plot(*zip(start, end), color="#0b57c5", linewidth=0.5, linestyle=(0, (6, 4)))
        if numbers and body.item not in tips:
            beside = 1 if start[0] >= (left + right) / 2 else -1
            spots = [flat(tuple(p + s for p, s in zip(point, shift))) for point in body.inner_points()]
            tips[body.item] = max(spots, key=lambda p: beside * p[0] + 0.4 * p[1]), beside
    margin = 0.06 * max(right - left, high - low)
    ax.set_xlim(left - margin, right + margin)
    ax.set_ylim(low - margin, high + margin)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.apply_aspect()
    points = [tuple(v * 72 / ax.figure.dpi for v in ax.transData.transform(tip)) for tip, _ in tips.values()]
    spots = _apart([(x + 30 * beside, y + 12) for (x, y), (_, beside) in zip(points, tips.values())])
    for (item, (tip, _)), at, spot in zip(tips.items(), points, spots):
        ax.annotate(str(item), tip, xytext=(spot[0] - at[0], spot[1] - at[1]), textcoords="offset points", fontsize=9, ha="center",
                    va="center", bbox={"boxstyle": "circle,pad=0.3", "fc": "white", "ec": "#0b57c5", "lw": 0.8},
                    arrowprops={"arrowstyle": "-", "color": "#0b57c5", "lw": 0.6})


def _apart(spots: list[tuple[float, float]], gap: float = 22.0) -> list[tuple[float, float]]:
    """The same places, moved up or down until no two item numbers cover each other."""
    spots = sorted(([x, y, i] for i, (x, y) in enumerate(spots)), key=lambda s: s[1])
    for _ in range(200):
        for i, low in enumerate(spots):
            for high in spots[i + 1:]:
                short = gap - (high[1] - low[1])
                if short > 0.1 and abs(high[0] - low[0]) < gap:
                    low[1] -= short / 2
                    high[1] += short / 2
    return [(x, y) for x, y, _ in sorted(spots, key=lambda s: s[2])]


def _needed(one: dict, listed: list[dict]) -> list[tuple[int, str]]:
    """Item number and "4x leg" for each row of the parts list a step uses, also where the step names leg_1 to leg_4."""
    rows: dict[int, list[dict]] = {}
    for part in one["parts"]:
        rows.setdefault(part["item"], []).append(part)
    found = []
    for item, parts in rows.items():
        names = {part["name"] for part in parts}
        if len(names) > 1:
            names = {re.sub(r"[ _-]+\d+$", "", name) for name in names}
        name = names.pop() if len(names) == 1 else listed[item - 1]["name"]
        found.append((item, f"{sum(len(part['boxes']) for part in parts)}x {name}"))
    return found


def _wrap(text: str, width: int) -> list[str]:
    """Chinese breaks between any two characters, which are twice as wide; names and numbers in it stay whole."""
    lines = []
    for paragraph in text.splitlines():
        line, used, end = "", 0, 0
        for piece in PIECE.finditer(paragraph):
            word, space = piece[0], " " if line and piece.start() > end else ""
            wide, end = sum(2 if ord(c) > 0x2E7F else 1 for c in word), piece.end()
            if line and used + len(space) + wide > width:
                lines.append(line)
                line, used, space = "", 0, ""
            line, used = line + space + word, used + len(space) + wide
        lines.append(line)
    return lines


def draw(step: Path, pdf: Path, info: dict) -> dict:
    """Write the instructions. ``info``: title, date, parts (rows of the parts list with their boxes), steps."""
    import matplotlib

    matplotlib.use("Agg")
    from build123d import import_step
    from matplotlib import font_manager
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure

    have = {font.name for font in font_manager.fontManager.ttflist}
    matplotlib.rcParams["font.family"] = ["DejaVu Sans", *(name for name in CJK if name in have)]
    words = " ".join(s["text"] for s in info["steps"]) + str(info.get("title"))
    chinese = any(ord(c) > 0x2E7F for c in words)
    heading, *columns, step_word = WORDS["zh" if chinese else "en"]
    warnings = [] if not chinese or have & set(CJK) else ["No font on this machine has the characters used in the text."]

    model = import_step(step)
    solids = [*model.solids(), *model.descendants]  # a part of several solids is a branch of the assembly
    boxes = [(*s.bounding_box().min, *s.bounding_box().max) for s in solids]

    def body(box: list[float], item: int) -> Body:
        off = [max(abs(a - b) for a, b in zip(own, box)) for own in boxes]
        if min(off) > 0.05:
            raise ValueError("A part was not found in the geometry. Rebuild the model and try again.")
        return Body(solids[off.index(min(off))], item)

    plan = [[body(box, part["item"]) for part in one["parts"] for box in part["boxes"]] for one in info["steps"]]
    everything = [b for new in plan for b in new]
    size = math.dist([min(b.low[i] for b in everything) for i in range(3)], [max(b.high[i] for b in everything) for i in range(3)])
    page = (8.27, 11.69)
    came = []
    with PdfPages(pdf) as out:
        sheet = Figure(figsize=page)
        sheet.text(0.08, 0.945, info["title"], fontsize=17, weight="bold")
        sheet.text(0.08, 0.92, "   ".join(t for t in (heading, info.get("date")) if t), fontsize=10, color="#555555")
        _picture(sheet.add_axes((0.08, 0.5, 0.84, 0.4)), everything, [], [], [], False)
        rows = [[str(p["item"]), str(p["quantity"]), "\n".join(textwrap.wrap(p["name"], 36)),
                 " x ".join(f"{v:g}" for v in p["size_mm"]), "\n".join(textwrap.wrap(p["material"] or "", 20))] for p in info["parts"]]
        heights = [max(0.02, 0.012 * (max(cell.count("\n") for cell in row) + 1) + 0.005) for row in rows]
        top = 0.48
        while rows:
            fits = next((n for n in range(len(rows), 1, -1) if 0.02 + sum(heights[:n]) <= top - 0.04), 1)
            some, high, rows, heights = rows[:fits], [0.02, *heights[:fits]], rows[fits:], heights[fits:]
            ax = sheet.add_axes((0.08, top - sum(high), 0.84, sum(high)))
            ax.axis("off")
            table = ax.table(cellText=some, colLabels=columns, colWidths=(0.08, 0.08, 0.4, 0.26, 0.18), cellLoc="left", bbox=(0, 0, 1, 1))
            table.auto_set_font_size(False)
            table.set_fontsize(8)
            for (row, _), cell in table.get_celld().items():
                cell.set_height(high[row])
                cell.set_linewidth(0.4)
                cell.PAD = 0.02
            if rows:
                out.savefig(sheet)
                sheet, top = Figure(figsize=page), 0.94
        out.savefig(sheet)
        for i, (one, new) in enumerate(zip(info["steps"], plan)):
            if i % 2 == 0:
                sheet = Figure(figsize=page)
                sheet.text(0.92, 0.03, f"{info['title']}   {i // 2 + 2}", fontsize=8, color="#555555", ha="right")
            bottom = 0.52 if i % 2 == 0 else 0.06
            done = [b for earlier in plan[:i] for b in earlier]
            shifts, ways, stuck = _pull_out(new, done, one.get("from"), 0.04 * size)
            for side, free in sorted(set(stuck.values())):
                names = ", ".join(sorted({info["parts"][new[j].item - 1]["name"] for j in stuck if stuck[j] == (side, free)}))
                warnings.append(
                    f"Step {i + 1}: {names} cannot come from {one['from']}, parts of earlier steps are in the way; from {side} it goes in freely. Correct the side and the text." if free
                    else f"Step {i + 1}: {names} finds no free straight way to its place past the parts of earlier steps; least is in the way from {side}. Check the order and the side, unless it is sprung or pressed in.")
            if done and all(max(max(a.low[k] - b.high[k], b.low[k] - a.high[k]) for k in range(3)) > 1 for a in new for b in done):
                warnings.append(f"Step {i + 1}: nothing here touches the parts of earlier steps. The pictures show the model as it is, "
                                "so build it with its parts put together and write this again.")
            came.append({"step": i + 1, "parts": [text for _, text in _needed(one, info["parts"])],
                         "from": sorted(set(ways)) if done else []})
            sheet.text(0.08, bottom + 0.405, f"{step_word} {i + 1}", fontsize=14, weight="bold")
            needed = [line for item, text in _needed(one, info["parts"])
                      for line in textwrap.wrap(f"{item}   {text}", 38, subsequent_indent="      ")]
            # The heading already carries the number.
            written = _wrap(re.sub(rf"^\s*(?:第\s*{i + 1}\s*步|(?:step\s*)?{i + 1}(?=\s*[:.)：、])(?!\.\d))\s*[:.)：、]?\s*", "", one["text"], flags=re.I), 46)
            sheet.text(0.08, bottom + 0.39, "\n".join(written), fontsize=10, va="top", linespacing=1.4)
            sheet.text(0.62, bottom + 0.39, "\n".join(needed), fontsize=9, va="top", linespacing=1.4, color="#0b57c5")
            tall = 0.35 - 0.019 * max(len(written), len(needed))
            if tall < 0.18:
                raise ValueError(f"Step {i + 1} has too much text or too many parts for its picture. Split it into two steps.")
            _picture(sheet.add_axes((0.08, bottom, 0.84, tall)), done, new, shifts, ways, True)
            if i % 2 or i == len(plan) - 1:
                out.savefig(sheet)
    return {"steps": came, "warnings": warnings}


if __name__ == "__main__":
    model, target, info_file, result_file = map(Path, sys.argv[1:5])
    result_file.write_text(json.dumps(draw(model, target, json.loads(info_file.read_text("utf-8")))), "utf-8")
