"""Analytic controls for face traces of the displacement gradient."""
import numpy as np
import pytest

pytest.importorskip("skfem")
from skfem import MeshTet2

from surface import _printed_displacements, face_samples


def test_precise_print_keeps_last_digit_and_requires_matching_field():
    header = b"displacements (vx,vy,vz) for set NALL and time 1\r\n"
    data = header + b"\r\n1 0 0 0\r\n3 0 -0.001234567 0.09876543\r\n"
    frd = np.array([[0, 0, 0], [0, -.00123457, .0987654]])
    u = _printed_displacements(data, [1, 3], frd)
    np.testing.assert_array_equal(u[1], [0, -.001234567, .09876543])
    for bad in (b"", data * 2, data.replace(b"time 1", b"time 2"),
                data.replace(b"3 0", b"1 0"), data.replace(b"0.09876543", b"nan")):
        with pytest.raises(ValueError):
            _printed_displacements(bad, [1, 3], frd)
    with pytest.raises(AssertionError):
        _printed_displacements(data, [1, 3], -frd)


@pytest.mark.parametrize("curved", [False, True])
def test_pure_bending_and_curved_uniform_tension(curved):
    mesh = MeshTet2()
    if curved:
        mesh.p[0, mesh.dofs.edge_dofs[0, 0]] += .015
    x, y, z = mesh.p
    young, nu, k = 69000., .33, .001
    if curved:
        u = k * np.column_stack((x, -nu*y, -nu*z))
    else:
        # Equilibrated pure bending: sigma_xx = E*k*y, all other components zero.
        u = k * np.column_stack((x*y, -(x*x + nu*(y*y-z*z))/2, -nu*y*z))
    points, mises, _ = face_samples(mesh, mesh.boundary_facets(), u.ravel(), young, nu, 8)
    expected = young*k if curved else young*k*np.abs(points[:, :, 1])
    np.testing.assert_allclose(mises, expected, atol=1e-9, rtol=1e-10)
