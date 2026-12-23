"""Controls for the two-shoulder feedback rule."""
import numpy as np
import pytest

pytest.importorskip("skfem")
pytest.importorskip("cadquery")
import extend
from extend import targets


def test_sizing_requires_covered_competitors_and_all_components(monkeypatch):
    points = np.array([[11, 0, 23], [-11, 0, 24], [10, 0, 20]])
    printed = np.zeros((3, 6))
    printed[:, 0] = [150, 135, 135]
    errors = np.zeros_like(printed)
    monkeypatch.setattr(extend, "verified_field", lambda *_: (None, None, printed, points, errors))
    row = dict(stress={"sampled_max": 150}, competitors_covered=True)
    errors[-1, -1] = .2
    assert len(extend.plan(2, row)) == 2
    errors[-1, -1] = np.nextafter(.2, 1)
    with pytest.raises(ValueError, match="Unverified"):
        extend.plan(2, row)
    errors.fill(0)
    row["competitors_covered"] = False
    with pytest.raises(ValueError, match="uncovered"):
        extend.plan(2, row)


def test_both_cores_include_ties_and_exclude_support():
    points = np.array([[11, -1, 23], [11, 1, 23], [-11, 0, 24], [11, 0, 0], [-9, 0, 20]])
    stress = np.array([135, 135, 136, 200, 134])
    assert targets(points, stress) == [([11, 0, 23], 1.5), ([-11, 0, 24], .5)]
    stress[2] = 134
    with pytest.raises(ValueError, match="Missing"):
        targets(points, stress)
    stress[2] = 136
    points[1, 2] += 6
    with pytest.raises(ValueError, match="spread"):
        targets(points, stress)
