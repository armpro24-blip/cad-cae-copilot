import numpy as np


def support_distance(points):
    """Distance to planar rounded ends minus bore interiors (disjoint cutouts)."""
    x, y, z = np.abs(points.T)
    corner = np.hypot(np.maximum(x-84, 0), np.maximum(y-18, 0))-6
    hole = 4.5-np.hypot(x-75, y-12)
    return np.sqrt(z*z + np.maximum(60-x, 0)**2 + np.maximum(corner, 0)**2
                   + np.maximum(hole, 0)**2)
