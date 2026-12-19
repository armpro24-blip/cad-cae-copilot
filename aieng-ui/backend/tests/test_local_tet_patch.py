"""Exercise reconstruction on a small quadratic bipyramid, without CAD fixtures."""

import json
from collections import Counter

import numpy as np
import pytest

from app.local_tet_patch import reconstruct


@pytest.fixture
def gmsh():
    g = pytest.importorskip("gmsh")
    g.initialize()
    try:
        g.option.setNumber("General.NumThreads", 1)
        g.model.add("bipyramid")
        volume = g.model.addDiscreteEntity(3)
        g.model.addPhysicalGroup(3, [volume], name="solid")
        _star(g.model.mesh, volume)
        yield g
    finally:
        g.finalize()


def _star(mesh, volume, count=4, offset=0):
    # The vertical interior edge has a displaced midpoint. Its endpoint
    # derivative drops to 1 - 4 * 0.24 = 0.04 of the straight derivative.
    xyz = np.array([(0, 0, -1), (0, 0, 1), (1, 0, 0), (0, 1, 0),
                    (-1, 0, 0), (0, -1, 0), (0, 0, 0.48),
                    (0.5, 0, -0.5), (0, 0.5, -0.5), (-0.5, 0, -0.5), (0, -0.5, -0.5),
                    (0.5, 0, 0.5), (0, 0.5, 0.5), (-0.5, 0, 0.5), (0, -0.5, 0.5),
                    (0.5, 0.5, 0), (-0.5, 0.5, 0), (-0.5, -0.5, 0), (0.5, -0.5, 0)])
    rows = []
    for i in range(count):
        j = (i + 1) % 4
        rows.append([1, 2, 3+i, 3+j, 7, 12+i, 8+i, 8+j, 16+i, 12+j])
    mesh.addNodes(3, volume, np.arange(1, 20) + offset, (xyz + [offset, 0, 0]).ravel())
    mesh.addElementsByType(volume, 11, np.arange(11, 11+count) + offset, np.ravel(rows) + offset)


def _snapshot(mesh):
    nodes, x, _ = mesh.getNodes()
    tags, rows = mesh.getElementsByType(11)
    return dict(zip(nodes, map(tuple, x.reshape(-1, 3)))), dict(zip(tags, map(tuple, rows.reshape(-1, 10))))


def _boundary(mesh):
    faces = mesh.getElementFaceNodes(11, 3).reshape(-1, 6)
    counts = Counter(tuple(sorted(face)) for face in faces)
    assert max(counts.values()) == 2
    return {f for f, n in counts.items() if n == 1}


def test_split_preserves_quadratic_boundary_and_nodes(gmsh):
    model = gmsh.model
    mesh = model.mesh
    nodes, cells = _snapshot(mesh)
    boundary = _boundary(mesh)
    group, = model.getPhysicalGroups()
    floor = min(mesh.getElementQualities(list(cells), "minSICN"))
    report = reconstruct(gmsh)
    json.dumps(report)
    assert report["status"] == "repaired"
    assert set(report["detected_ids"]) == set(report["removed_ids"]) == cells.keys()
    after, added = _snapshot(mesh)
    assert nodes.items() <= after.items()
    assert added.keys() == set(report["added_ids"])
    assert not cells.keys() & added.keys()
    assert _boundary(mesh) == boundary
    assert model.getPhysicalName(*group) == "solid"
    assert min(mesh.getElementQualities(list(added), "minSJ")) >= 0.1
    assert min(mesh.getElementQualities(list(added), "minDetJac")) > 0
    assert min(mesh.getElementQualities(list(added), "minSICN")) >= floor
    assert reconstruct(gmsh)["status"] == "unchanged"
    assert _snapshot(mesh) == (after, added)


def test_open_second_star_refuses_entire_plan(gmsh):
    model = gmsh.model
    mesh = model.mesh
    _star(mesh, model.addDiscreteEntity(3), count=3, offset=100)
    before = _snapshot(mesh)
    report = reconstruct(gmsh)
    assert report["status"] == "unresolved"
    assert set(report["detected_ids"]) == before[1].keys()
    assert report["added_ids"] == report["removed_ids"] == []
    assert _snapshot(mesh) == before


def test_commit_error_restores_volume(gmsh, monkeypatch):
    mesh = gmsh.model.mesh
    before = _snapshot(mesh)

    def simulate_failure(*args):
        raise RuntimeError("remove failed")

    monkeypatch.setattr(mesh, "removeElements", simulate_failure)
    with pytest.raises(RuntimeError, match="remove failed"):
        reconstruct(gmsh)
    assert _snapshot(mesh) == before
