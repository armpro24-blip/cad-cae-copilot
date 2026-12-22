"""Analytic controls for face traces of the displacement gradient."""
import numpy as np
import pytest

pytest.importorskip("skfem")
from skfem import MeshTet2

from surface import face_samples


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
