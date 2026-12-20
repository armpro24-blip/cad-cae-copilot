"""Run in aieng311 with the parent of design/ as the sole argument."""
import hashlib
from io import StringIO
import json
from pathlib import Path
import sys

import cadquery as cq
from matplotlib import colormaps
import numpy as np
from PIL import Image
import pyvista as pv
from scipy.ndimage import gaussian_filter, minimum_filter

from aieng.simulation.frd_result_extractor import parse_frd

SIZE = (1600, 928)
CENTER = np.array([0, 0, 6])
EYE = np.array([0.28, -1, 0.9])
PALETTE = colormaps["viridis"](np.linspace(.2, 1, 256), bytes=True)


def raster(mesh, colors):
    # Use the same unlit, supersampled orthographic pass for normals and scalars.
    mesh["rgb"] = colors
    plot = pv.Plotter(off_screen=True, window_size=[2*s for s in SIZE])
    try:
        plot.disable_anti_aliasing()
        plot.add_mesh(mesh, scalars="rgb", rgb=True, lighting=False)
        plot.camera_position = [CENTER + 300*EYE, CENTER, (0, 0, 1)]
        plot.enable_parallel_projection()
        plot.camera.parallel_scale = 62
        plot.reset_camera_clipping_range()
        return plot.screenshot(transparent_background=True), plot.get_image_depth()
    finally:
        plot.close()


def metal(step):
    body = cq.importers.importStep(str(step)).val()
    vertices, triangles = body.tessellate(.001, .025)
    mesh = pv.PolyData.from_regular_faces([v.toTuple() for v in vertices], np.array(triangles))
    mesh = mesh.clean().compute_normals(split_vertices=True, feature_angle=30)
    pixels, depth = raster(mesh, np.rint(127.5*(1+mesh.point_normals)).astype('uint8'))
    nx, ny, nz = (pixels[:, :, :3].astype('float32') / 127.5 - 1).transpose(2, 0, 1)
    top = nz > .5
    y, x = np.ogrid[-1:1:complex(len(nx)), -1:1:complex(nx.shape[1])]
    # Broad softbox on the face; vertical strip reflections along turned walls.
    face = .57 + .39*np.exp(-1.5*(x+.48*y+.32)**2) - .08*y
    angle = np.arctan2(nx, -ny)
    wall = .19 + .13*np.cos(5*angle + 1.8*x)
    wall += .26*np.exp(-((x+.4*y+.29)/.22)**2)
    for center, width, gain in [(-.47,.24,.63), (.70,.13,.62), (1.42,.45,.5)]:
        wall += gain*np.exp(-((angle-center+.09*y)/width)**2)

    # Screen-space occlusion from nearby foreground samples, especially in bores.
    depth = np.nan_to_num(depth, nan=-1000)
    occlusion = np.zeros_like(depth)
    for dy, dx in [(-75,0), (-45,45), (-45,-45), (0,64), (0,-64)]:
        dz = np.roll(depth, (dy,dx), axis=(0,1)) - depth
        occlusion += np.clip((dz-4)/8, 0, 1)*np.clip((35-dz)/12, 0, 1)
    wall *= 1 - .18*gaussian_filter(occlusion, 6)
    light = np.where(top, face, wall)
    rim = top & ~minimum_filter(top, size=5)
    light[rim] = 1.12
    pixels[:, :, :3] = np.clip([23,48,79]+light[...,None]*[205,191,169], 0, 255)
    return Image.fromarray(pixels).resize(SIZE, Image.Resampling.LANCZOS)


def displacement(run, report):
    # Read solve.py's CCX deck in original node numbering (C3D10 = VTK quadratic tet).
    deck = (run / "plate.inp").read_text()
    nodes, rest = deck.split("*ELEMENT,TYPE=C3D10,ELSET=BODY\n")
    coords = np.loadtxt(StringIO(nodes.removeprefix("*NODE\n")), delimiter=",")
    cells = np.loadtxt(StringIO(rest.split("*MATERIAL")[0]), delimiter=",", dtype=np.int64)
    cells[:, 0] = 10
    ids = coords[:, 0].astype(int)
    index = np.full(ids.max()+1, -1)
    index[ids] = np.arange(len(ids))
    cells[:, 1:] = index[cells[:, 1:]]
    assert cells.min() >= 0
    grid = pv.UnstructuredGrid(cells, np.full(len(cells), pv.CellType.QUADRATIC_TETRA, np.uint8),
                               coords[:, 1:])
    field = parse_frd(run / "plate.frd")["DISP"]
    assert field["components"][:3] == ["D1", "D2", "D3"]
    grid["u"] = np.linalg.norm([field["node_data"][i][:3] for i in ids], axis=1)
    peak = grid["u"].max()
    assert np.isclose(peak, report["peak_mm"])
    surface = grid.extract_surface(nonlinear_subdivision=1, algorithm="dataset_surface")
    values = np.rint(255*surface["u"]/peak).astype(np.uint8)
    # Carry height separately to trace the top edges without shading the field.
    height = np.rint(255*surface.points[:, 2]/surface.points[:, 2].max()).astype(np.uint8)
    pixels, _ = raster(surface, np.column_stack((values, height, height)))
    top = (pixels[:, :, 1] == 255) & (pixels[:, :, 3] != 0)
    pixels[:, :, :3] = PALETTE[pixels[:, :, 0], :3]
    pixels[top & ~minimum_filter(top, size=7), :3] = [202, 232, 247]
    print(run, "linear magnitude 0 to", peak, "mm")
    return Image.fromarray(pixels).resize(SIZE, Image.Resampling.LANCZOS)


def render(out):
    """Write registered CAD views and linear displacement map plus legend."""
    root = out / "design"
    metal(root / "before.step").save(out / "stock.png")
    metal(root / "after.step").save(out / "design.png")
    runs = [(p.parent, json.loads(p.read_text())) for p in root.glob("h*/result.json")]
    run, report = min(runs, key=lambda pair: pair[1]["h_mm"])
    assert report["step_sha256"] == hashlib.sha256((root / "after.step").read_bytes()).hexdigest()
    displacement(run, report).save(out / "displacement.png")
    Image.fromarray(PALETTE[None]).resize((1024, 32)).save(out / "scale.png")


if __name__ == "__main__":
    render(Path(sys.argv[1]))
