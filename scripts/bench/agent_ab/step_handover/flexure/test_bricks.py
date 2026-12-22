"""Controls for the independent brick diagnostic."""
import numpy as np

from bricks import corners, mises


def test_both_faces_from_gauss_stresses():
    # Axial bending plus varying shear. Include a mixed term to check tensor products.
    z, y, x = np.indices((2, 2, 2)).reshape(3, -1)*2 - 1
    ip = np.zeros((8, 6))
    ip[:, 2] = 100 + 10*x/np.sqrt(3) + 3*x*y*z/np.sqrt(27)
    ip[:, 4] = 5*z/np.sqrt(3)
    for sign in (-1, 1):
        axial = 100 + sign*(10 + 3*np.array([1, -1, -1, 1]))
        np.testing.assert_allclose(mises(corners(ip, sign)), np.sqrt(axial**2 + 75))


def test_hydrostatic():
    assert mises(np.array([150., 150., 150., 0., 0., 0.])) == 0
