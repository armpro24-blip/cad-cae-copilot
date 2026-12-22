"""Local sizing and deck evidence without a solver."""
import json
from unittest.mock import Mock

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
