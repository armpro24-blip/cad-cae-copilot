"""Render two STEP models at a common orthographic scale, without overwriting."""

import argparse
from pathlib import Path

import numpy as np
import pyvista as pv
from build123d import import_step
from PIL import Image


def view_mesh(path: Path, direction: np.ndarray) -> pv.PolyData:
    vertices, triangles = import_step(str(path)).tessellate(0.001)
    if not triangles:
        raise ValueError(f"No surfaces in {path}")

    # Rotate into camera coordinates so framing uses projected surface bounds.
    up = (0, 0, 1) if abs(direction[2]) < 0.999 else (0, 1, 0)
    right = np.cross(up, direction)
    right /= np.linalg.norm(right)
    basis = np.column_stack((right, np.cross(direction, right), direction))
    points = np.array([tuple(v) for v in vertices]) @ basis
    mesh = pv.PolyData.from_regular_faces(points, np.asarray(triangles)).clean()
    mesh.points -= mesh.center
    return mesh


def main() -> None:
    """Write a slate baseline and teal revision side by side."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("final", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--view", type=float, nargs=3, default=(1, -1.6, 2),
                        metavar=("X", "Y", "Z"), help="direction from model to camera")
    args = parser.parse_args()
    length = np.linalg.norm(args.view)
    if not np.isfinite(length) or length == 0:
        parser.error("--view must be a finite nonzero vector")
    direction = np.asarray(args.view) / length
    meshes = [view_mesh(path, direction) for path in (args.baseline, args.final)]

    width, height = 960, 720
    x, y, z = np.max([np.ptp(m.points, axis=0) for m in meshes], axis=0)
    scale = 0.56 * max(y, x * height / width)
    plot = pv.Plotter(off_screen=True, shape=(1, 2), border=False,
                      window_size=(4 * width, 2 * height))
    for i, (mesh, color) in enumerate(zip(meshes, ("#8195AC", "#38A49B"))):
        plot.subplot(0, i)
        plot.set_background("#FAFBFC")
        plot.add_mesh(mesh, color=color, smooth_shading=True, split_sharp_edges=True,
                      ambient=0.22, diffuse=0.78, specular=0.15)
        edges = mesh.extract_feature_edges(feature_angle=30, manifold_edges=False)
        if edges.n_cells:
            plot.add_mesh(edges, color="#263947", opacity=0.55, line_width=2,
                          lighting=False, scalars=None)
        plot.camera_position = [(0, 0, z + 2 * scale), (0, 0, 0), (0, 1, 0)]
        plot.camera.parallel_projection = True
        plot.camera.parallel_scale = scale
        plot.reset_camera_clipping_range()

    pixels = plot.screenshot()
    plot.close()
    image = Image.fromarray(pixels).resize((2 * width, height), Image.Resampling.LANCZOS)
    with args.output.open("xb") as output:
        image.save(output, format="PNG")


if __name__ == "__main__":
    main()
