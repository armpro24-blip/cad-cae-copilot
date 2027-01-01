"""The thinnest wall of each solid of a STEP file, measured through the material.

The manufacturing check knew a wall only when a part was called "wall" or "plate",
so an imported part passed for 3D printing with nothing measured. Here a ray goes
into the material from points spread over every face; its length to the face
opposite is the wall there. Wedges, where the two faces are far from parallel,
have no thickness in this sense and are left out.
"""
from __future__ import annotations

import hashlib
import math
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

MAX_SOLIDS = 60
_POINTS = 4000  # over all solids
_PARALLEL = -0.985  # 10 degrees: cosine between the two outward normals of a wall


def _mesh(solid: Any, size: float) -> tuple[Any, Any, Any] | None:
    """Triangle corners, outward unit normals and the face each triangle belongs to."""
    import numpy as np

    corners, owner = [], []
    solid.tessellate(size / 500, 0.2)  # so that neighbouring faces share their edge points
    for number, face in enumerate(solid.faces()):
        points, triangles = face.tessellate(size / 500, 0.2)
        places = np.array([tuple(p) for p in points], dtype=float)
        corners.extend(places[list(t)] for t in triangles)
        owner.extend([number] * len(triangles))
    if not corners:
        return None
    tri = np.array(corners)
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    twice_area = np.linalg.norm(normal, axis=1)
    keep = twice_area > 1e-12
    tri, normal, owner = tri[keep], normal[keep] / twice_area[keep, None], np.array(owner)[keep]
    if (np.einsum("ij,ij->i", tri[:, 0], normal) * twice_area[keep]).sum() < 0:  # the volume
        normal = -normal
    return tri, normal, owner


def _starts(tri: Any, owner: Any, count: int) -> list[tuple[int, Any]]:
    """Points spread by area, with at least three on every face."""
    import numpy as np

    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    found = []
    for face in np.unique(owner):
        mine = np.flatnonzero(owner == face)
        reach = np.cumsum(area[mine])
        n = max(3, round(count * reach[-1] / area.sum()))
        for i in range(n):
            at = mine[min(np.searchsorted(reach, (i + 0.5) / n * reach[-1]), len(mine) - 1)]
            u, v = (0.5 + (i + 1) * 0.7548776662466927) % 1, (0.5 + (i + 1) * 0.5698402909980532) % 1  # even, repeatable
            if u + v > 1:
                u, v = 1 - u, 1 - v
            a, b, c = tri[at]
            found.append((at, a + u * (b - a) + v * (c - a)))
    return found


def _thinnest(solid: Any, count: int) -> tuple[float, tuple[float, float, float]] | None:
    import numpy as np

    b = solid.bounding_box()
    size = math.dist(tuple(b.min), tuple(b.max))
    meshed = _mesh(solid, size)
    if not meshed:
        return None
    tri, normal, owner = meshed
    locate = _first_hit(tri)
    best: tuple[float, tuple[float, float, float]] | None = None
    for at, point in _starts(tri, owner, count):
        into = -normal[at]
        if (hit := locate(point + 1e-5 * size * into, point + 2 * size * into)) is None:
            continue
        other, end = hit
        wall = float(np.linalg.norm(end - point))
        if normal[other] @ normal[at] < _PARALLEL and (best is None or wall < best[0]):
            best = wall, tuple(round(float(x), 2) for x in (point + end) / 2)
    return best


def _first_hit(tri: Any) -> Any:
    """A search for the first triangle a line meets: its number and the place, or None."""
    import numpy as np
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import mutable, vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData, vtkStaticCellLocator

    points, cells, mesh = vtkPoints(), vtkCellArray(), vtkPolyData()
    points.SetData(numpy_to_vtk(tri.reshape(-1, 3), deep=True))
    cells.SetData(numpy_to_vtkIdTypeArray(np.arange(0, 3 * len(tri) + 1, 3, dtype=np.int64), deep=True),
                  numpy_to_vtkIdTypeArray(np.arange(3 * len(tri), dtype=np.int64), deep=True))
    mesh.SetPoints(points)
    mesh.SetPolys(cells)
    locator = vtkStaticCellLocator()
    locator.SetDataSet(mesh)
    locator.BuildLocator()

    def search(start: Any, stop: Any) -> tuple[int, Any] | None:
        share, place, inside, part, cell = mutable(0.0), [0.0] * 3, [0.0] * 3, mutable(0), mutable(-1)
        if not locator.IntersectWithLine(start, stop, 0.0, share, place, inside, part, cell):
            return None
        return int(cell), np.array(place)

    return search


def thinnest_walls(step: bytes) -> list[dict[str, Any]] | None:
    """For each solid its box, its thinnest wall and where that is. None for an assembly with too many solids."""
    return _measured(hashlib.sha256(step).hexdigest(), _Bytes(step))


class _Bytes(bytes):
    """File content that the cache tells apart by its hash alone."""

    def __hash__(self) -> int:
        return 0

    def __eq__(self, other: object) -> bool:
        return True


@lru_cache(maxsize=8)
def _measured(_sha256: str, step: _Bytes) -> list[dict[str, Any]] | None:
    from build123d import import_step

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "part.step"
        path.write_bytes(step)
        solids = import_step(path).solids()
    if len(solids) > MAX_SOLIDS:
        return None
    walls = []
    for solid in solids:
        if found := _thinnest(solid, _POINTS // len(solids)):
            b = solid.bounding_box()
            walls.append({"box": [*tuple(b.min), *tuple(b.max)], "thinnest_mm": round(found[0], 2), "at_mm": list(found[1])})
    return walls
