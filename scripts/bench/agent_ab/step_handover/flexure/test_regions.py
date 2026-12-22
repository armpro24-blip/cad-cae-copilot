"""Physical sampling and hotspot motion controls."""
import numpy as np
import pytest

pytest.importorskip("skfem")
from skfem import MeshTet2

from regions import compare, sample


def test_bending_and_missing_support():
    mesh = MeshTet2()
    x, y, z = mesh.p
    young, nu, k = 69000., .33, .001
    u = k * np.column_stack((x*y, -(x*x + nu*(y*y-z*z))/2, -nu*y*z))
    xyz = mesh.p.T[mesh.t.T].mean(axis=1)
    actual = sample(mesh, u, (young, nu), xyz)
    np.testing.assert_allclose(actual, young*k*xyz[:, 1])
    with pytest.raises(ValueError, match="support"):
        sample(mesh, u, (young, nu), xyz + 2)


def test_same_peak_jump_different_regions():
    xyz = np.mgrid[-4:5, -2:3, -2:3].reshape(3, -1).T
    distance = np.linalg.norm(xyz - [-2, 0, 0], axis=1)
    a = np.where(distance <= 1, 100 - distance, 60)
    b = a[::-1]
    motion = compare(xyz, a, b, 95, 1.)
    switch = compare(xyz, np.maximum(a, b-1), np.maximum(a-1, b), 95, 1.)
    assert motion["peak_shift_mm"] == switch["peak_shift_mm"] == 4
    assert motion["volume_mm3"] == [7, 7]
    assert switch["volume_mm3"] == [14, 14]
    assert motion["centroid_shift_mm"] == 4 and motion["iou"] == 0
    assert motion["retention"] == [.6, .6]
    assert switch["centroid_shift_mm"] == 0 and switch["iou"] == 1
    assert switch["retention"] == [.99, .99]
    sparse = xyz[:, 1] == 2
    np.testing.assert_equal(a[sparse], b[sparse])
    with pytest.raises(ValueError, match="Missing"):
        compare(xyz[sparse], a[sparse], b[sparse], 95, 1.)
