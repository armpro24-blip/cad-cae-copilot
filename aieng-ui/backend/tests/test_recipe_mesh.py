"""Local sizing and deck evidence without a solver."""
import json
from unittest.mock import Mock, call

import numpy as np
import pytest

from app.recipe_mesh import install_field, probe_mesh


@pytest.mark.parametrize("level,target", [(0, None), (1, 1.68), (2, 1.)])
def test_ball(level, target):
    field = Mock()
    install_field(field, dict(level=level, center_mm=[1, 2, 3]), 4)
    if not level:
        assert not field.mock_calls
        return
    field.add.assert_called_once_with("Ball")
    field.setAsBackgroundMesh.assert_called_once_with(field.add.return_value)
    assert {key: value for (_, key, value), _ in field.setNumber.call_args_list} == dict(
        XCenter=1, YCenter=2, ZCenter=3, Radius=6, Thickness=6, VIn=target, VOut=4)


@pytest.mark.parametrize("level,target,n", [(0, None, 2), (1, 1.68, 1), (2, 1., 4)])
def test_simultaneous_balls(level, target, n):
    centers = [[i, i+1, i+2] for i in range(n)]
    field = Mock()
    field.add.side_effect = range(1, n+2)
    install_field(field, dict(level=level, centers_mm=centers), 4)
    if not level:
        assert not field.mock_calls
        return
    assert field.add.call_args_list == [call("Ball")] * n + [call("Min")]
    for tag, (x, y, z) in enumerate(centers, 1):
        assert {k: v for (t, k, v), _ in field.setNumber.call_args_list if t == tag} == dict(
            XCenter=x, YCenter=y, ZCenter=z, Radius=6, Thickness=6, VIn=target, VOut=4)
    field.setNumbers.assert_called_once_with(n+1, "FieldsList", list(range(1, n+1)))
    field.setAsBackgroundMesh.assert_called_once_with(n+1)


@pytest.mark.parametrize("centers", [[], [[0, 0, 0]] * 5, [[1, 2]]])
def test_invalid_centers(centers):
    field = Mock()
    with pytest.raises(ValueError, match="centers_mm"):
        install_field(field, dict(level=1, centers_mm=centers), 4)
    assert not field.mock_calls


def _mesh(core=2., far=2., count=10):
    # Corner centroid on each cutoff; midsides deliberately outside the core.
    def tet(x, h):
        return [[x, -h/2, 0], [x, h/2, 0], [x-.1, 0, .1], [x+.1, 0, .1]] + [[100]*3]*6

    return np.array([tet(3, core), tet(8, 8)] + [tet(9+i, far) for i in range(count)]) - [0, 0, .05]


def test_seed_and_two_refinements():
    local, seed, first, last = dict(level=0), {}, {}, {}
    probe_mesh(local, seed, 2, _mesh())
    json.dumps(seed)
    local.update(level=1, center_mm=[0, 0, 0])
    probe_mesh(local, first, 2, _mesh(core=1.7, count=9, far=1.8))
    local.update(level=2)
    probe_mesh(local, last, 2, _mesh(core=1.4, count=11, far=2.2))
    baseline = dict(core_count=1, core_h_mm=2, far_count=10, far_h_mm=2)
    assert seed["mesh_probe"]["current"] == last["mesh_probe"]["baseline"] == baseline
    assert last["mesh_probe"]["current"]["core_h_mm"] == 1.4
    json.dumps([seed, first, last], allow_nan=False)


@pytest.mark.parametrize("changes,error", [
    (dict(core=1.6), "Core median"),
    (dict(core=1.4, count=12), "far_count"),
    (dict(core=1.4, far=1.79), "far_h_mm"),
    (dict(core=1.4, count=0), "Empty"),
])
def test_reject_bad_second_mesh(changes, error):
    local, evidence = dict(level=0), {}
    probe_mesh(local, {}, 2, _mesh())
    local.update(level=1, center_mm=[0, 0, 0])
    probe_mesh(local, {}, 2, _mesh(core=1.7))
    local.update(level=2)
    with pytest.raises(ValueError, match=error):
        probe_mesh(local, evidence, 2, _mesh(**changes))
    assert "current" in evidence["mesh_probe"]


def _pair(left=2., right=2., **far):
    # Mirror only the near tets: each core and its 4H boundary are far from the other center.
    second = _mesh(core=right, count=0) * [-1, 1, 1] - [20, 0, 0]
    return np.concatenate((_mesh(core=left, **far), second))


@pytest.mark.parametrize("changes,error", [
    ({}, None),
    (dict(left=1.3), "Core median"),
    (dict(right=1.5), "Core median"),
    (dict(count=12), "far_count"),
    (dict(far=2.21), "far_h_mm"),
    (dict(count=0), "Empty"),
])
def test_competing_cores(changes, error):
    local, seed, first, last = dict(level=0), {}, {}, {}
    probe_mesh(local, seed, 2, _pair())
    local.update(level=1, centers_mm=[[0, 0, 0], [-20, 0, 0]])
    probe_mesh(local, first, 2, _pair(1.5, 1.7))
    local.update(level=2)
    mesh = _pair(**dict(dict(left=1., right=1.4), **changes))
    if error:
        with pytest.raises(ValueError, match=error):
            probe_mesh(local, last, 2, mesh)
    else:
        probe_mesh(local, last, 2, mesh)
    baseline = dict(cores=[dict(core_count=1, core_h_mm=2)] * 2, far_count=10, far_h_mm=2)
    for evidence in (seed, first, last):
        probe = evidence["mesh_probe"]
        assert probe["centers_mm"] == local["centers_mm"]
        assert probe["baseline"] == baseline
        assert len(probe["current"]["cores"]) == 2
    assert [c["core_h_mm"] for c in first["mesh_probe"]["current"]["cores"]] == [1.5, 1.7]
    json.dumps([seed, first, last], allow_nan=False)


def test_empty_second_core():
    local = dict(level=0)
    probe_mesh(local, {}, 2, _pair())
    local.update(level=1, centers_mm=[[0, 0, 0], [-20, 0, 0]])
    with pytest.raises(ValueError, match="Empty"):
        probe_mesh(local, {}, 2, _mesh(core=1.5))
