"""Physical sampling and hotspot motion controls."""
import numpy as np
import pytest

pytest.importorskip("skfem")
from skfem import MeshTet, MeshTet2

from regions import CELLS, compare, corners, gap, grid, sample, slide, track

STEEL = 69000., .33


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


@pytest.fixture(scope="module")
def solid():
    return MeshTet2.from_mesh(MeshTet.init_tensor(np.arange(-4, 4.1, .25), *2*[np.arange(-1.5, 1.6, .25)]))


def _field(solid, *spots):
    """Nodal displacement with one decaying stress peak per (x center, width, peak MPa).

    Uniaxial strain e at the center gives von Mises stress 2 mu e. Side lobes reach 45%.
    """
    x, y, z = solid.p
    u = np.zeros((x.size, 3))
    for center, width, peak in spots:
        strain = peak * (1 + STEEL[1]) / STEEL[0]
        u[:, 0] += strain * (x - center) * np.exp(-((x - center)**2 + y*y + z*z)/width**2)
    return u


def _see(solid, u, xyz, threshold):
    values = sample(solid, u, STEEL, xyz)
    return values, gap(corners(solid, u, STEEL), xyz, values, threshold)


def _lattice(step):
    """Cover the whole solid, faces included."""
    axes = (np.linspace(-a, a, round(2*a/step) + 1) for a in (4, 1.5, 1.5))
    return np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, 3)


def _judge(solid, before, after, xyz, threshold, limit=.6):
    (a, ga), (b, gb) = (_see(solid, _field(solid, *f), xyz, threshold) for f in (before, after))
    return track(xyz, a, b, threshold, (ga, gb), limit)


def test_a_moving_hotspot_and_a_switching_one_jump_equally_far(solid):
    """Same 3 mm peak jump, opposite meaning: only the first one relocates the region."""
    xyz = _lattice(.125)
    motion = _judge(solid, [(-1.5, 1, 100)], [(1.5, 1, 100)], xyz, 80)
    switch = _judge(solid, [(-1.5, 1, 100), (1.5, 1, 98)], [(-1.5, 1, 98), (1.5, 1, 100)], xyz, 80)
    assert motion["peak_shift_mm"] == pytest.approx(3) == switch["peak_shift_mm"]
    assert motion["verdict"] == "moved" and not motion["winners_kept"]
    assert motion["region_distance_mm"] == pytest.approx(3, abs=.13)
    assert switch["verdict"] == "near_tie" and switch["winners_kept"]
    assert switch["region_distance_mm"] <= .13
    # A runner-up that falls below the cutoff is a lost region, not a tie.
    lost = _judge(solid, [(-1.5, 1, 100), (1.5, 1, 98)], [(-1.5, 1, 60), (1.5, 1, 100)], xyz, 80)
    assert lost["verdict"] == "moved"


def test_region_distance_sees_what_the_peak_check_would_excuse(solid):
    xyz = _lattice(.125)
    assert _judge(solid, [(0, 1, 100)], [(.25, 1, 100)], xyz, 80)["verdict"] == "stable"
    # Both winners stay hot inside a broad region that itself moved past the limit.
    fields = [(-.375, 2, 100)], [(.375, 2, 100)]
    broad = _judge(solid, *fields, xyz, 50, limit=.4)
    assert broad["winners_kept"] and broad["verdict"] == "moved"
    assert broad["region_distance_mm"] == pytest.approx(.75, abs=.13)
    # A 0.6 mm limit lies within the sampling gaps of that distance.
    assert _judge(solid, *fields, xyz, 50, limit=.6)["verdict"] == "undersampled"


def test_a_hotspot_between_samples_is_reported_not_called_stable(solid):
    """The second mesh grows a narrow peak that a coarse lattice steps over."""
    before, after = [(-1.5, 1, 100)], [(-1.5, 1, 100), (2.25, .3, 120)]
    coarse = _lattice(.5)
    a, b = (sample(solid, _field(solid, *f), STEEL, coarse) for f in (before, after))
    assert track(coarse, a, b, 80, (0, 0), .6)["verdict"] == "stable"  # The lattice alone.
    assert _judge(solid, before, after, coarse, 80)["verdict"] == "undersampled"
    assert _judge(solid, before, after, _lattice(.125), 80)["verdict"] == "moved"


def test_corners_carry_the_element_maximum(solid):
    """Linear stress: no interior sample exceeds the largest corner of the solid."""
    u = _field(solid, (0, 1, 100))
    points, stress = corners(solid, u, STEEL)
    rng = np.random.default_rng(0)
    weights = rng.dirichlet(np.ones(4), 500)
    cells = rng.integers(solid.t.shape[1], size=500)
    inside = np.einsum("ij,ijk->ik", weights, solid.p.T[solid.t.T[cells]])
    assert (sample(solid, u, STEEL, inside) <= stress.reshape(-1, 4)[cells].max(1) + 1e-6).all()
    assert len(points) == 4*solid.t.shape[1]


def test_bounds_decide_when_the_lattice_cannot():
    xyz = np.column_stack([np.arange(0, 5, .5), *2*[np.zeros(10)]])
    hot = lambda *on: np.where(np.isin(np.arange(10), on), 100., 0.)
    judge = lambda a, b, *gaps: track(xyz, a, b, 90, gaps, 1.)["verdict"]
    assert judge(hot(2), hot(3), 0, 0) == "stable"
    assert judge(hot(2), hot(3), .3, .3) == "undersampled"
    assert judge(hot(2), hot(5), .2, .2) == "moved"
    assert judge(hot(2), hot(5), .3, .3) == "undersampled"
    # Growth on one side only counts, whichever mesh comes first.
    assert judge(hot(2), hot(*range(2, 7)), 0, 0) == judge(hot(*range(2, 7)), hot(2), 0, 0) == "moved"
    # The regions nearly coincide, but the new winner sits where the old field was cool.
    early, late = hot(*range(9)), hot(*range(10))
    early[0] = late[9] = 110
    assert judge(early, late, 0, 0) == "moved"
    late[8:] = 110, 100
    assert judge(early, late, 0, 0) == "near_tie"
    # A region that vanished differs from one the lattice never sampled.
    assert judge(hot(2), hot(), .1, 0) == "moved"
    assert judge(hot(2), hot(), .1, np.inf) == "undersampled"
    assert judge(hot(), hot(), 0, 0) == "absent"
    assert track(xyz, hot(2), hot(), 90, (.1, np.inf), 1.)["gaps_mm"] == [.1, None]


def test_skin_samples_leave_the_published_cells_unchanged():
    step = .4, .5, .75
    full = grid(-1, step, skin=True)
    np.testing.assert_array_equal(full[CELLS], grid(-1, step))
    assert abs(full[..., 1]).max() == pytest.approx(2, abs=2e-4)
    values = full[..., 2]
    xyz, a, b = slide(full, values, 2)
    np.testing.assert_allclose(a - b, 1.5)
    np.testing.assert_array_equal(xyz[:, 2], a)
