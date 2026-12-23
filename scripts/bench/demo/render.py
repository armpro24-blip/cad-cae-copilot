"""Draw demo/*.webp from the meshes and results record.py kept: python render.py WORK_DIR"""
import re
import sys
from pathlib import Path

import numpy as np
import pyvista as pv
from PIL import Image

DEMO = Path(__file__).resolve().parents[3] / "demo"
SIZE = (1600, 1200)
CHANGED, METAL, LOAD, HELD = "#1453c0", "#c3ccd6", "#c2410c", "#102644"
MAGNIFIED = 100


def shot(name: str, *parts: tuple[pv.DataSet, dict], outline: pv.DataSet) -> None:
    plot = pv.Plotter(off_screen=True, window_size=[2 * n for n in SIZE])
    plot.enable_parallel_projection()
    for mesh, look in parts:
        plot.add_mesh(mesh, **{"ambient": .35, "diffuse": .7, "specular": .15, "show_scalar_bar": False, **look})
    edges = outline.extract_feature_edges(30, manifold_edges=False, non_manifold_edges=False)
    plot.add_mesh(edges, color="#12243e", line_width=4)
    plot.camera_position = [(400, -430, 330), (57, 0, 38), (0, 0, 1)]
    plot.camera.parallel_scale = 78
    image = plot.screenshot(None, transparent_background=True, return_img=True)
    plot.close()
    Image.fromarray(image).resize(SIZE, Image.Resampling.LANCZOS).save(DEMO / f"{name}.webp", quality=88)


def solved(work: Path, name: str) -> tuple[pv.PolyData, float]:
    """Outer surface of the solved mesh with its displacement."""
    def block(text: str, columns: int) -> dict[int, list[float]]:
        return {int(line[3:13]): [float(line[13 + 12 * i:25 + 12 * i]) for i in range(columns)]
                for line in text.split("\n -3", 1)[0].splitlines() if line.startswith(" -1")}

    frd = (work / f"{name}.frd").read_text()
    nodes, moved = block(frd.split("    2C", 1)[1], 3), block(frd.split(" -4  DISP", 1)[1], 3)
    ids = sorted(nodes)
    row = {n: i for i, n in enumerate(ids)}
    tets = []
    for text in re.findall(r"\*ELEMENT[^\n]*C3D10[^\n]*\n([^*]*)", (work / f"{name}.inp").read_text(), re.I):
        numbers = np.array(re.findall(r"\d+", text), dtype=int).reshape(-1, 11)
        tets.append(np.vectorize(row.__getitem__)(numbers[:, 1:5]))
    cells = np.vstack(tets)
    grid = pv.UnstructuredGrid(np.insert(cells, 0, 4, axis=1).ravel(), np.full(len(cells), pv.CellType.TETRA),
                               np.array([nodes[n] for n in ids]))
    vectors = np.array([moved[n] for n in ids])
    grid["mm"] = np.linalg.norm(vectors, axis=1)
    peak = float(grid["mm"].max())
    grid.points = grid.points + MAGNIFIED * vectors
    return grid.extract_surface(algorithm="dataset_surface"), peak


def changed(before: pv.PolyData, part: pv.PolyData) -> list[tuple[pv.DataSet, dict]]:
    """The part, with the faces that were not there before in blue."""
    distance = part.cell_centers().compute_implicit_distance(before)["implicit_distance"]
    new = np.abs(distance) > .05
    return [(part.extract_cells(~new), {"color": METAL}), (part.extract_cells(new), {"color": CHANGED})]


def arrows() -> list[tuple[pv.DataSet, dict]]:
    look = {"color": LOAD, "ambient": .6}
    return [(pv.Arrow(start=(-3, y, 76), direction=(-1, 0, 0), scale=26, shaft_radius=.05, tip_radius=.13, tip_length=.35), look)
            for y in (-30, 0, 30)]


def bolts() -> list[tuple[pv.DataSet, dict]]:
    return [(pv.Cylinder(center=(x, y, 15), direction=(0, 0, 1), radius=9, height=7, resolution=6), {"color": HELD})
            for x in (40, 105) for y in (-28, 28)]


if __name__ == "__main__":
    work = Path(sys.argv[1])
    before = None
    for number in range(1, 6):
        part = pv.read(work / f"operation-{number}.stl")
        looks = [(part, {"color": METAL})]
        if number in (2, 3, 4):
            looks = changed(before, part)
        if number == 5:
            looks += arrows() + bolts()
        shot(f"operation-{number}", *looks, outline=part)
        before = part
    thicker = pv.read(work / "second.stl")
    shot("fix", *changed(before, thicker), outline=thicker)
    results = {name: solved(work, name) for name in ("first", "second")}
    top = max(peak for _, peak in results.values())
    for name, (surface, peak) in results.items():
        print(name, peak)
        shot(f"check-{name}", (surface, {"scalars": "mm", "cmap": "viridis", "clim": (0, top), "smooth_shading": False}),
             outline=surface)
