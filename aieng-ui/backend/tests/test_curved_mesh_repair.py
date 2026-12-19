import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.curved_mesh_repair import repair_curved_tets

gmsh = pytest.importorskip("gmsh")


@pytest.fixture
def box():
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("box")
        occ = model.occ
        volume = occ.addBox(0, 0, 0, 1, 1, 1)
        curve = occ.addLine(occ.addPoint(0.5, 0.5, 0.25), occ.addPoint(0.5, 0.5, 0.75))
        occ.synchronize()
        mesh = model.mesh
        mesh.embed(1, [curve], 3, volume)
        mesh.setSize(model.getEntities(0), 0.6)
        mesh.generate(3)
        mesh.setOrder(2)
        yield mesh, int(mesh.getElementsByType(8, curve)[1][2])
    finally:
        gmsh.finalize()


@pytest.fixture
def distorted(box):
    mesh, node = box
    tags, conn = mesh.getElementsByType(11)
    _, uv, _, curve = mesh.getNode(node)
    # Moving one midpoint by 24% gives a minimum edge derivative of 1 - 4*0.24.
    u = uv + 0.24 * 0.5
    mesh.setNode(node, gmsh.model.getValue(1, curve, u), u)
    patch = [int(t) for t, row in zip(tags, conn.reshape(-1, 10)) if node in row]
    assert len(patch) > 1
    assert all(0 < q < 0.1 for q in mesh.getElementQualities(patch, "minSJ"))
    return mesh, node, patch


def test_repair(distorted):
    mesh, node, patch = distorted
    before = mesh.getNode(node)[0]
    report = repair_curved_tets(gmsh, set())
    json.dumps(report, allow_nan=False)
    assert sorted(report["detected_element_ids"]) == sorted(patch)
    assert report["moved_node_ids"] == [node]
    assert report["unresolved_element_ids"] == []
    xyz, uv, dim, tag = mesh.getNode(node)
    assert 0 < math.dist(before, xyz) <= 0.05 * 0.5
    assert xyz == pytest.approx(gmsh.model.getValue(dim, tag, uv))
    for metric, minimum in (("minSJ", 0.1), ("minDetJac", 0), ("minSICN", 0)):
        assert min(mesh.getElementQualities(patch, metric)) > minimum


def test_clean(box):
    mesh, _ = box
    before = mesh.getNodes()[1]
    report = repair_curved_tets(gmsh, set())
    assert report["detected_element_ids"] == report["moved_node_ids"] == []
    assert (mesh.getNodes()[1] == before).all()


def test_protected(distorted):
    mesh, node, patch = distorted
    before = mesh.getNodes()[1]
    report = repair_curved_tets(gmsh, {node})
    assert sorted(report["unresolved_element_ids"]) == sorted(patch)
    assert not report["moved_node_ids"]
    assert (mesh.getNodes()[1] == before).all()


@pytest.mark.parametrize("failure", ["minSICN", "minDetJac", "exception"])
def test_rollback(distorted, monkeypatch, failure):
    mesh, node, patch = distorted
    xyz, uv, *_ = mesh.getNode(node)
    qualities = mesh.getElementQualities
    tried = []

    def fault(tags, metric):
        values = qualities(tags, metric)
        if not (mesh.getNode(node)[0] == xyz).all():
            tried.append(metric)
            if failure == "exception":
                raise RuntimeError("quality failure")
            if metric == failure:
                values[list(tags).index(patch[-1])] = 0
        return values

    monkeypatch.setattr(mesh, "getElementQualities", fault)
    protected = set(mesh.getNodes(1)[0]) - {node}
    if failure == "exception":
        with pytest.raises(RuntimeError, match="quality failure"):
            repair_curved_tets(gmsh, protected)
    else:
        assert not repair_curved_tets(gmsh, protected)["moved_node_ids"]
    assert tried
    assert (mesh.getNode(node)[0] == xyz).all()
    assert (mesh.getNode(node)[1] == uv).all()
