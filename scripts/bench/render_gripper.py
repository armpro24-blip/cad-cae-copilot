"""Rebuild demo/*.webp with Python, NumPy, Pillow, Matplotlib and SciPy.

Use the published carrier.aieng preview and fine solve without a CAD installation.
"""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from matplotlib import colormaps
from PIL import Image, ImageDraw
from scipy.ndimage import gaussian_filter, minimum_filter
from scipy.spatial import cKDTree

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "scripts/bench/agent_ab/step_handover/robot_plate"
SIZE = (2400, 1440)
SCALE = 11
# Orthographic camera: screen right, down, looking towards the top face.
RIGHT = np.array([1., .28, 0])
RIGHT /= np.linalg.norm(RIGHT)
DOWN = np.cross(RIGHT, [.28, -1, .9])
DOWN /= np.linalg.norm(DOWN)
PROJECTION = SCALE * np.array([RIGHT, DOWN])


def top_mask(triangles, bores):
    """Project the flat STL top, or the original drilled blank from carrier.py."""
    mask = Image.new("L", SIZE)
    draw = ImageDraw.Draw(mask)

    def polygon(points, value):
        screen = (np.array(points) - [0, 0, 6]) @ PROJECTION.T + np.array(SIZE)/2
        draw.polygon(screen.flatten().tolist(), value)

    if triangles is None:
        polygon([(-90,-62,12), (90,-62,12), (90,62,12), (-90,62,12)], 1)
        theta = np.linspace(0, 2*np.pi, 160)
        for x, y, r, _ in bores:
            polygon([(x+r*np.cos(t), y+r*np.sin(t), 12) for t in theta], 0)
    else:
        for triangle in triangles[(triangles[:, :, 2] == 12).all(axis=1)]:
            polygon(triangle, 1)
    return np.asarray(mask, dtype=bool)


def displacement(frd, points, peak):
    """Interpolate saved displacement magnitude at undeformed surface pixels."""
    def records(block):
        rows = [line for line in block.split(" -3\n", 1)[0].splitlines()
                if line.startswith(" -1")]
        return np.array([[line[3:13], line[13:25], line[25:37], line[37:49]]
                         for line in rows], dtype=float)

    nodes = records(frd.split("    2C", 1)[1])
    vectors = records(frd.split(" -4  DISP", 1)[1])
    assert np.array_equal(nodes[:, 0], vectors[:, 0])
    magnitude = np.linalg.norm(vectors[:, 1:], axis=1)
    assert np.isclose(magnitude.max(), peak)
    distance, index = cKDTree(nodes[:, 1:]).query(points, k=4)
    weights = 1 / np.maximum(distance, 1e-6)**2
    ratio = (magnitude[index]*weights).sum(axis=1) / weights.sum(axis=1) / peak
    return colormaps["viridis"](.2+.8*ratio, bytes=True)


def render(top, name, field=None):
    # Both profiles are constant through the thickness. Track each visible
    # pixel's vertical distance from the projected top in the same column.
    y, x = np.indices(top.shape, dtype=np.int32)
    offset = y - np.maximum.accumulate(np.where(top, y, -SIZE[1]), axis=0)
    visible = offset <= -12*PROJECTION[1, 2]
    row, col = y[visible], x[visible]
    depth = offset[visible]
    edge = top & ~minimum_filter(top, size=5)

    def save(filename, rgba):
        image = Image.fromarray(rgba).resize((1600, 960), Image.Resampling.LANCZOS)
        image.save(ROOT / "demo" / filename, quality=95)

    # Softbox and strip highlights following robot_plate/render.py.
    gy, gx = np.gradient(gaussian_filter(top.astype("f"), 6))
    angle = np.arctan2(-gx[row-depth, col], -gy[row-depth, col])
    u, v = col/1200-1, row/720-1
    face = .51 + .49*np.exp(-2*(u+.48*v+.32)**2) - .08*v
    wall = .17 + .11*np.cos(5*angle + 1.8*u) + .21*np.exp(-((u+.4*v+.29)/.22)**2)
    for center, width, gain in [(-.47,.24,.63), (.70,.13,.62), (1.42,.45,.5)]:
        wall += gain*np.exp(-((angle-center+.09*v)/width)**2)
    light = np.where(depth == 0, face, wall*(1-depth*.003))
    pixels = np.zeros((*top.shape, 4), dtype=np.uint8)
    pixels[visible, :3] = np.clip([23,48,79]+light[:, None]*[205,191,169], 0, 255)
    pixels[visible, 3] = 255
    pixels[edge] = [244, 251, 255, 255]
    save(name, pixels)

    if field:
        frd, peak = field
        z = 12 + depth/PROJECTION[1, 2]
        screen = np.column_stack((col, row)) - np.array(SIZE)/2
        xy = (screen - (z-6)[:, None]*PROJECTION[:, 2]) @ np.linalg.inv(PROJECTION[:, :2]).T
        pixels[visible] = displacement(frd, np.column_stack((xy, z)), peak)
        pixels[edge] = [202, 232, 247, 255]
        save("field.webp", pixels)


if __name__ == "__main__":
    geometry = json.loads((CASE / "geometry.json").read_text())
    fine = json.loads((CASE / "fine.json").read_text())
    with ZipFile(ROOT / "docs/assets/gripper/carrier.aieng") as archive:
        for stage, source in [("before", "blank"), ("after", "source")]:
            step = archive.read(f"geometry/{source}.step")
            assert hashlib.sha256(step).hexdigest() == geometry[stage]["sha256"]
        assert fine["step_sha256"] == geometry["after"]["sha256"]
        stl = archive.read("geometry/preview.stl")
        triangles = np.frombuffer(stl, offset=84, dtype="<12f,<u2")["f0"][:, 3:].reshape(-1, 3, 3)
        frd = archive.read("simulation/runs/run_002/outputs/result.frd").decode()
    bores = geometry["bores_xy_r_keep_mm"]
    render(top_mask(None, bores), "before.webp")
    render(top_mask(triangles, bores), "after.webp", (frd, fine["peak_mm"]))
