"""Controls for the two-shoulder feedback rule."""
import numpy as np
import pytest

pytest.importorskip("skfem")
pytest.importorskip("cadquery")
from extend import targets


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
