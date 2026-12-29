"""Compare against the independent press fixture geometry without a solver."""
from pathlib import Path
import runpy

import numpy as np
import pytest

from app.recipe_distance import support_distance

pytest.importorskip("OCP")

FIXTURE = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover/press_fixture"


def _planes(step, *, legacy=False):
    from aieng.geometry.backend import _extract_topology_ocp, get_backend

    topology = (_extract_topology_ocp(step, legacy_bounds=True) if legacy
                else get_backend("occ").extract_topology(step))
    entities = topology["entities"]
    boxes = {e["id"]: e["bounding_box"] for e in entities if e["type"] == "edge"}
    return [dict(id=e["id"], bbox=e["bounding_box"], area_mm2=e["area"], normal=e["normal"],
                 boundary=[boxes[i] for i in e["edge_ids"]])
            for e in entities if e["type"] == "face" and e.get("surface_type") == "plane"]


@pytest.fixture(scope="module")
def bridge():
    step = (FIXTURE / "bridge.step").read_bytes()
    faces = [f for f in _planes(step) if np.allclose(np.array(f["bbox"])[[2, 5]], 0, atol=1e-5)]
    assert len(faces) == 2
    return step, faces


def test_bridge(bridge):
    distance = support_distance(*bridge)
    reference = runpy.run_path(str(FIXTURE / "fixture_distance.py"))["support_distance"]
    grid = np.stack(np.meshgrid([-90, -84, -75, -60, 0, 60, 70.5, 75, 84, 90],
                                [-24, -18, -12, 0, 12, 18, 24], [0, 3]), axis=-1).reshape(-1, 3)
    random = np.random.default_rng(42).uniform([-100, -30, -10], [100, 30, 10], (5000, 3))
    chords = [[x, y, 0] for x in (-87, 87) for y in (-21, 21)]
    points = np.vstack((grid, random, chords))
    np.testing.assert_allclose(distance(points), reference(points), rtol=0, atol=1e-8)


def test_disk_support_conventions():
    step = (FIXTURE / "part.step").read_bytes()
    current, legacy = [max(_planes(step, legacy=old), key=lambda f: f["bbox"][2])
                       for old in (False, True)]
    for face in (current, legacy):
        distance = support_distance(step, [face])
        np.testing.assert_allclose(distance([[0, 0, 30], [21, 0, 34]]), [0, 5])
    with pytest.raises(ValueError, match="matching planar support"):
        support_distance(step, [dict(current, boundary=legacy["boundary"])])


def test_reject_incorrect_support(bridge):
    step, faces = bridge
    face = faces[0]
    for change in (dict(boundary=face["boundary"][:-1]), dict(area_mm2=face["area_mm2"] + 1),
                   dict(normal=[-v for v in face["normal"]])):
        with pytest.raises(ValueError, match="matching planar support"):
            support_distance(step, [dict(face, **change)])


def test_reject_duplicate_geometry(bridge):
    step, (face, other) = bridge
    with pytest.raises(ValueError, match="distinct"):
        support_distance(step, [face, dict(face, id=other["id"])])
