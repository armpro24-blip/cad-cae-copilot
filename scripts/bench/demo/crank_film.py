"""Draw the crank film from the run crank.py kept.

    python scripts/bench/demo/crank_film.py WORK_DIR en|zh OUT.webp

Every shape, mass and stress comes from WORK_DIR. The pedal, the axle and the camera are added.
"""
import json
import re
import sys
from pathlib import Path

import matplotlib
import numpy as np
import pyvista as pv
from PIL import Image, ImageChops, ImageDraw, ImageFont

SIZE, RATE, SECONDS = (1280, 720), 15, 32
PAPER, BUBBLE, INK, QUIET, GOOD, BAD = "#f6f7f9", "#dfe8f7", "#16202e", "#4d5a6b", "#1d6b3a", "#b3321f"
METAL, CHANGED, LOAD, CONTEXT = "#c3ccd6", "#1453c0", "#c2410c", "#7d8896"
MAGNIFIED = 6
PEDAL = np.array([170.0, 0.0, 64.0])
FONTS = {"en": ("segoeui.ttf", "seguisb.ttf"), "zh": ("msyh.ttc", "msyhbd.ttc")}
WORDS = {
    "en": {
        "file": "This is a crank arm. All I have is the STEP file.",
        "slot": "Cut a slot through it to save weight.",
        "load": "A rider stands on the pedal: 1,500 N.\nWill it hold?",
        "fix": "Make it hold, but keep it light.",
        "grams": "{0:.0f} g",
        "fails": "No. It would stay bent.", "fails_why": "{0:.0f} MPa. The metal yields at {1:.0f}.",
        "milled": "If you mill it", "printed": "If you print it in metal",
        "milled_how": "Both faces cut 2 mm lower", "printed_how": "Hollow, with powder outlets",
        "holds": "{0:.0f} g. It holds.", "holds_why": "{0:.0%} lighter. {1:.0f} MPa, yields at {2:.0f}.",
        "yields": "yields", "magnified": "Movement drawn {0}×",
        "end": "Say it. Your agent changes the part and checks it.",
        "end_why": "Real STEP files. Real simulation. On your computer.",
    },
    "zh": {
        "file": "这是一根自行车曲柄，我手里只有 STEP 文件。",
        "slot": "中间开个槽，减轻重量。",
        "load": "人站在踏板上，1500 N。\n撑得住吗？",
        "fix": "让它撑住，但要轻。",
        "grams": "{0:.0f} 克",
        "fails": "撑不住，会永久变形。", "fails_why": "{0:.0f} MPa，超过材料的屈服强度 {1:.0f} MPa。",
        "milled": "用铣床加工", "printed": "用金属 3D 打印",
        "milled_how": "两面各铣低 2 mm", "printed_how": "里面掏空，留孔倒出粉末",
        "holds": "{0:.0f} 克，撑住了。", "holds_why": "轻 {0:.0%}。{1:.0f} MPa，屈服强度 {2:.0f}。",
        "yields": "屈服", "magnified": "变形放大 {0} 倍",
        "end": "你来说，AI 助手改零件，再验算。",
        "end_why": "真实的 STEP 文件，真实的仿真，就在你的电脑上。",
    },
}


def solved(work: Path, name: str) -> tuple[pv.PolyData, np.ndarray]:
    """Outer surface of the solved mesh, its von Mises stress and its movement."""
    def block(text: str, columns: int) -> dict[int, list[float]]:
        return {int(line[3:13]): [float(line[13 + 12 * i:25 + 12 * i]) for i in range(columns)]
                for line in text.split("\n -3", 1)[0].splitlines() if line.startswith(" -1")}

    frd = (work / f"{name}.frd").read_text()
    nodes = block(frd.split("    2C", 1)[1], 3)
    moved, stress = block(frd.split(" -4  DISP", 1)[1], 3), block(frd.split(" -4  STRESS", 1)[1], 6)
    ids = sorted(nodes)
    row = {n: i for i, n in enumerate(ids)}
    cells = np.vstack([
        np.vectorize(row.__getitem__)(np.array(re.findall(r"\d+", text), dtype=int).reshape(-1, 11)[:, 1:])
        for text in re.findall(r"\*ELEMENT[^\n]*C3D10[^\n]*\n([^*]*)", (work / f"{name}.inp").read_text(), re.I)])
    grid = pv.UnstructuredGrid(np.insert(cells, 0, 10, axis=1).ravel(),
                               np.full(len(cells), pv.CellType.QUADRATIC_TETRA), np.array([nodes[n] for n in ids]))
    x, y, z, xy, yz, zx = np.array([stress[n] for n in ids]).T
    grid["MPa"] = np.sqrt(((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2) / 2 + 3 * (xy ** 2 + yz ** 2 + zx ** 2))
    grid["moved"] = np.array([moved[n] for n in ids])
    surface = grid.extract_surface(algorithm="dataset_surface", nonlinear_subdivision=1)
    return surface, float(grid["MPa"].max())


def ease(t: float) -> float:
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


class Film:
    def __init__(self, work: Path, language: str) -> None:
        self.text, faces = WORDS[language], FONTS[language]
        self.facts = json.loads((work / "crank.json").read_text("utf-8"))
        self.limit = self.facts["yield_mpa"]
        self.shape = {name: pv.read(work / f"{name}.stl") for name in ("original", "slot", "milled", "printed")}
        self.result = {name: solved(work, name) for name in ("slot", "milled", "printed")}
        self.plot = pv.Plotter(off_screen=True, window_size=SIZE)
        self.plot.enable_anti_aliasing("ssaa")
        self.plot.enable_parallel_projection()
        self.regular, self.small = (ImageFont.truetype(faces[0], size) for size in (32, 24))
        self.bold, self.link = (ImageFont.truetype(faces[1], size) for size in (46, 32))

    # -- 3D -----------------------------------------------------------------
    def part(self, name: str, before: str | None = None, height: float | None = None) -> None:
        """Draw a shape. Faces it does not share with BEFORE are blue. HEIGHT cuts it open from the front."""
        mesh, look = self.shape[name], {"color": METAL, "ambient": .35, "diffuse": .7, "specular": .2}
        if height is not None:
            mesh = mesh.clean().clip_closed_surface(normal=(0, 0, -1), origin=(0, 0, height)).triangulate()
        shown = mesh
        if before:
            new = np.abs(mesh.cell_centers().compute_implicit_distance(self.shape[before])["implicit_distance"]) > .05
            if height is not None:
                new &= mesh.cell_centers().points[:, 2] < height - .01
            self.plot.add_mesh(mesh.extract_cells(new), **{**look, "color": CHANGED})
            mesh = mesh.extract_cells(~new)
        self.plot.add_mesh(mesh, **look)
        self.outline(shown)

    def outline(self, mesh: pv.PolyData) -> None:
        edges = mesh.extract_feature_edges(30, manifold_edges=False, non_manifold_edges=False, boundary_edges=False)
        self.plot.add_mesh(edges, color="#12243e", line_width=1.5)

    def stressed(self, name: str, share: float) -> None:
        surface, _ = self.result[name]
        mesh = surface.copy()
        mesh.points = mesh.points + MAGNIFIED * share * surface["moved"]
        mesh["MPa"] = surface["MPa"] * share
        self.plot.add_mesh(mesh, scalars="MPa", cmap="viridis", clim=(0, self.limit[name]), above_color="#e0301e",
                           show_scalar_bar=False, ambient=.45, diffuse=.6)

    def rider(self, share: float, moved: np.ndarray) -> None:
        """Axle, pedal and the force, for orientation only."""
        look = {"color": CONTEXT, "ambient": .4, "opacity": .55}
        self.plot.add_mesh(pv.Cylinder(center=(0, 0, -16), direction=(0, 0, 1), radius=11.8, height=60), **look)
        at = PEDAL + moved
        self.plot.add_mesh(pv.Cylinder(center=at - [0, 0, 26], direction=(0, 0, 1), radius=6.5, height=76), **look)
        self.plot.add_mesh(pv.Cube(center=at + [0, 0, 4], x_length=46, y_length=11, z_length=60), **look)
        if share > .02:
            self.plot.add_mesh(pv.Arrow(start=at + [0, 6 + 50, 0], direction=(0, -1, 0), scale=50, shaft_radius=.055,
                                        tip_radius=.14, tip_length=.33), color=LOAD, ambient=.6)

    def view(self, turn: float) -> np.ndarray:
        angle = np.radians(turn)
        focus = np.array([98.0, -3.0, 20.0])
        self.plot.camera_position = [focus + 600 * np.array([np.sin(angle), .42, np.cos(angle)]), focus, (0, 1, 0)]
        self.plot.camera.parallel_scale = 80
        self.plot.set_background(PAPER)
        return self.plot.screenshot(None, return_img=True)

    # -- words ----------------------------------------------------------------
    def words(self, page: Image.Image, said: str, typed: float, got: str, colour: str, small: str, limit: str) -> None:
        draw = ImageDraw.Draw(page)
        font = self.regular
        box = draw.multiline_textbbox((0, 0), said, font=font, spacing=8)
        draw.rounded_rectangle((40, 32, 40 + box[2] + 52, 32 + box[3] + 40), 20, fill=BUBBLE)
        draw.multiline_text((66, 48), said[:round(typed * len(said))], font=font, fill=INK, spacing=8)
        draw.text((66, 592), got, font=self.bold, fill=colour)
        draw.text((68, 652), small, font=self.small, fill=QUIET)
        if limit:
            left, top, width = 912, 640, 300
            for i in range(width):
                draw.line((left + i, top, left + i, top + 14), fill=matplotlib.colors.to_hex(matplotlib.colormaps["viridis"](i / width)))
            draw.rectangle((left + width, top, left + width + 34, top + 14), fill="#e0301e")
            draw.text((left + width + 34, top - 36), self.text["magnified"].format(MAGNIFIED), font=self.small, fill=QUIET, anchor="ra")
            draw.text((left, top + 18), "0", font=self.small, fill=QUIET)
            draw.text((left + width, top + 18), limit, font=self.small, fill=QUIET, anchor="ma")

    def end(self) -> Image.Image:
        page = Image.new("RGB", SIZE, PAPER)
        draw = ImageDraw.Draw(page)
        draw.text((640, 270), self.text["end"], font=self.bold, fill=INK, anchor="mm")
        draw.text((640, 350), self.text["end_why"], font=self.regular, fill=QUIET, anchor="mm")
        draw.text((640, 440), "github.com/armpro24-blip/cad-cae-copilot", font=self.link, fill=CHANGED, anchor="mm")
        return page

    def frame(self, t: float) -> Image.Image:
        grams, words = self.facts["grams"], self.text
        peak = {name: value for name, (_, value) in self.result.items()}
        self.plot.clear_actors()
        turn = -30 + 7 * np.sin(t / 30 * 2 * np.pi)
        typed, got, colour, small, limit = 1.0, "", QUIET, "", ""
        if t < 4:
            said, typed = words["file"], t / 1.6
            turn -= 70 * (1 - ease(t / 2.6))
            self.part("original")
            if t > 2:
                got = words["grams"].format(grams["original"])
        elif t < 8.5:
            said, typed = words["slot"], (t - 4) / 1.3
            done = t > 5.8
            self.part("slot" if done else "original", "original" if done else None)
            now = grams["original"] + (grams["slot"] - grams["original"]) * ease((t - 5.8) / .8)
            got = words["grams"].format(now)
        elif t < 16:
            said, typed = words["load"], (t - 8.5) / 1.8
            share = ease((t - 11) / 1.8)
            self.act("slot", share, t > 10.4)
            limit = f"{self.limit['slot']} MPa" if share > 0 else ""
            if share >= 1:
                got, colour, small = words["fails"], BAD, words["fails_why"].format(peak["slot"], self.limit["slot"])
        elif t < 17.8:
            said, typed = words["fix"], (t - 16) / 1.3
            self.part("slot")
        elif t < 28.5:
            return self.both(t, turn)
        else:
            return self.end()
        page = Image.fromarray(self.view(turn))
        self.words(page, said, min(max(typed, 0), 1), got, colour, small, limit)
        return page

    def both(self, t: float, turn: float) -> Image.Image:
        """The same request, answered for two ways of making the part."""
        words, page = self.text, Image.new("RGB", SIZE, PAPER)
        share = ease((t - 22.4) / 1.8)
        for name, top in (("milled", 112), ("printed", 366)):
            self.plot.clear_actors()
            if t < 21.8:
                cut = 14.01 - 7 * ease((t - 18.6) / 1) + 7 * ease((t - 21) / .7) if name == "printed" else None
                self.part(name, "original", cut)
            else:
                self.act(name, share, True)
            shot = Image.fromarray(self.view(turn)).resize((832, 468), Image.LANCZOS)
            layer = Image.new("RGB", SIZE, PAPER)
            layer.paste(shot, (448, top - 96))
            page = ImageChops.darker(page, layer)
            draw = ImageDraw.Draw(page)
            draw.text((66, top + 52), words[name], font=self.link, fill=INK)
            if share < 1:
                draw.text((66, top + 100), words[f"{name}_how"], font=self.small, fill=QUIET)
            else:
                grams, peak = self.facts["grams"], self.result[name][1]
                draw.text((66, top + 96), words["holds"].format(grams[name]), font=self.bold, fill=GOOD)
                draw.text((68, top + 158), words["holds_why"].format(1 - grams[name] / grams["original"], peak, self.limit[name]),
                          font=self.small, fill=QUIET)
        self.words(page, words["fix"], 1, "", QUIET, "", words["yields"] if share > 0 else "")
        return page

    def act(self, name: str, share: float, rider: bool) -> None:
        if share > 0:
            self.stressed(name, share)
        else:
            self.part(name)
        if rider:
            surface, _ = self.result[name]
            near = surface.find_closest_point((170, 7, 14))
            self.rider(share, MAGNIFIED * share * surface["moved"][near])


if __name__ == "__main__":
    work, language, target = sys.argv[1:]
    film = Film(Path(work), language)
    frames = [film.frame(number / RATE) for number in range(SECONDS * RATE)]
    frames[0].save(target, save_all=True, append_images=frames[1:], duration=round(1000 / RATE), loop=0, quality=72, method=4)
