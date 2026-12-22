"""Independent tapered flexure convergence diagnostic. Run in empty scratch with ccx on PATH."""
import argparse
from itertools import product
from math import sqrt
from pathlib import Path
import subprocess

import numpy as np


def shoulder_end(radius):
    """Axial station where the circular shoulder meets the web."""
    return 12 + sqrt(10*radius - 25)


def width(z, radius):
    """Half-width in mm from build_tapered's two circular arcs."""
    end = shoulder_end(radius)
    if z <= 12:
        return 16
    if z <= end:
        return 11 + radius - sqrt(radius**2 - (z - end)**2)
    if z <= 45:
        return 11
    return 11 - 4513 + sqrt(4513**2 - (z - 45)**2)


def _graded(length, h):
    # Starting at zero, expand away from the peak and absorb any short tail.
    points = [0.]
    while points[-1] + 1.5*h < length:
        points.append(points[-1] + h)
        h = min(h*1.35, 3.)
    return np.array([*points, length])


def _quadratic(points):
    return np.interp(np.arange(2*len(points)-1)/2, np.arange(len(points)), points)


def deck(n, radius=13):
    """Mesh both shoulders, using symmetry only at mid-thickness."""
    end = shoulder_end(radius)
    h = 2/n
    half = 11 - _graded(11, h)
    x = _quadratic(np.r_[-half[:-1], half[::-1]] / 11)
    y = np.linspace(0, 2, 2*n+1)
    z = _quadratic(np.r_[0:12:2, 12, 14, 16, np.linspace(17, end, 3*n+1),
                          end + _graded(45-end, h)[1:], np.linspace(45, 140, 33)[1:]])
    lines = ["*NODE"]
    nodes = {}
    for i, j, k in np.ndindex(len(x), len(y), len(z)):
        if i%2 + j%2 + k%2 <= 1:
            nodes[i, j, k] = tag = len(nodes)+1
            lines.append(f"{tag},{x[i]*width(z[k], radius):.12f},{y[j]:.12f},{z[k]:.12f}")

    lines.append("*ELEMENT,TYPE=C3D20R,ELSET=ALL")
    ring = [(0, 0), (2, 0), (2, 2), (0, 2)]
    mid = [(1, 0), (2, 1), (1, 2), (0, 1)]
    faces = {-1: {}, 1: {}}
    lines_top = []
    count = 0
    for i, j, k in product(range(0, len(x)-1, 2), range(0, len(y)-1, 2), range(0, len(z)-1, 2)):
        conn = [str(nodes[i+a, j+b, k+c]) for corners, layers in [(ring, (0, 2)), (mid, (0, 2)), (ring, (1,))]
                for c in layers for a, b in corners]
        count += 1
        lines.extend([f"{count}," + ",".join(conn[:12]) + ",", ",".join(conn[12:])])
        if k == len(z)-3:
            lines_top.append(count)
        if i in (0, len(x)-3) and 12 <= z[k] < end:
            faces[1 if i else -1][count] = (y[j:j+3:2], z[k:k+3:2])

    for name, ids in [
        ("FIX", [v for (_, _, k), v in nodes.items() if not k]),
        ("SYM", [v for (_, j, _), v in nodes.items() if not j]),
        ("TOP", [v for (_, _, k), v in nodes.items() if k == len(z)-1]),
        ("LOAD", lines_top),
        ("SIDE", [*faces[-1], *faces[1]]),
    ]:
        kind = "ELSET" if name in ("SIDE", "LOAD") else "NSET"
        lines.extend([f"*{kind},{kind}={name}", *map(str, ids)])
    lines.extend(["*MATERIAL,NAME=AL", "*ELASTIC", "69000.,0.33", "*SOLID SECTION,ELSET=ALL,MATERIAL=AL",
                  "*BOUNDARY", "FIX,1,3", "SYM,2,2", "*STEP", "*STATIC", "*DLOAD", "LOAD,P2,-120.",
                  "*EL PRINT,ELSET=SIDE", "S", "COORD", "*NODE PRINT,NSET=FIX,TOTALS=ONLY", "RF",
                  "*NODE PRINT,NSET=TOP", "U", "*END STEP"])
    return "\n".join(lines)+"\n", faces, count


# CalculiX orders the Gauss points with x varying fastest.
SIGNS = np.array(list(product((-1, 1), repeat=3)))[:, ::-1]


def corners(stress, sign):
    """Extrapolate all six components to the four outer corners before taking norms."""
    targets = SIGNS[SIGNS[:, 0] == sign]
    weights = ((1 + sqrt(3)*targets[:, None, :]*SIGNS)/2).prod(axis=2)
    return weights @ stress


def mises(stress):
    """Von Mises stress for CCX component order xx yy zz xy xz yz."""
    normal = stress[..., :3]
    return np.sqrt(1.5*((normal - normal.mean(axis=-1, keepdims=True))**2).sum(axis=-1)
                   + 3*(stress[..., 3:]**2).sum(axis=-1))


def report(dat, faces, radius=13):
    """Validate equilibrium and point ordering and report each shoulder separately."""
    blocks = dat.split("\n\n")

    def table(header):
        i, = [i for i, block in enumerate(blocks) if block.strip().startswith(header)]
        values = np.loadtxt(blocks[i+1].splitlines())
        assert np.isfinite(values).all()
        return values

    np.testing.assert_allclose(table("total force")[2], -4800, atol=.01)
    print("Maximum top nodal Uz (mm)", table("displacements")[:, 3].max())
    stress = table("stresses").reshape(-1, 8, 8)
    coords = table("global coordinates").reshape(-1, 8, 5)
    np.testing.assert_array_equal(stress[:, :, :2], coords[:, :, :2])
    np.testing.assert_array_equal(np.sort(stress[:, 0, 0]), sorted([*faces[-1], *faces[1]]))
    for sign, side in faces.items():
        rows = np.isin(stress[:, 0, 0], list(side))
        xyz = coords[rows, :, 2:]
        limits = np.array([side[tag] for tag in stress[rows, 0, 0]])
        center = limits.mean(axis=2)
        span = limits[:, :, 1] - limits[:, :, 0]
        np.testing.assert_allclose(xyz[:, :, 1:], center[:, None] + SIGNS[:, 1:]*span[:, None]/sqrt(12),
                                   atol=6e-6)
        assert (sign*xyz[:, :, 0] > 0).all() and (xyz[:, 1::2, 0] > xyz[:, ::2, 0]).all()
        ip = stress[rows, :, 2:]
        traces = corners(ip, sign)
        vm = mises(traces)
        yz = center[:, None] + SIGNS[SIGNS[:, 0] == sign, 1:]*span[:, None]/2
        peak = np.unravel_index(vm.argmax(), vm.shape)
        y, z = yz[peak]
        incident = vm[np.linalg.norm(yz - yz[peak], axis=2) < 1e-8]
        xx, yy, zz, xy, xz, yz_shear = traces[peak]
        normal = np.array([sign*(11 + radius - width(z, radius)), 0, shoulder_end(radius)-z])/radius
        traction = np.linalg.norm(np.array([[xx, xy, xz], [xy, yy, yz_shear], [xz, yz_shear, zz]]) @ normal)
        print(f"x sign {sign}: {len(side)} faces, outer layer IP {mises(ip).max():.5f}, "
              f"surface {vm[peak]:.5f} MPa at y={y:.5f}, z={z:.5f} mm, "
              f"incident min {incident.min():.5f}, traction {traction:.5f} MPa")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--radius", type=int, choices=(13, 22), default=13)
    radius = parser.parse_args().radius
    if any(Path.cwd().iterdir()):
        raise SystemExit("Run in an empty directory")
    for n in (3, 5, 7):
        model, faces, count = deck(n, radius)
        job = f"b{n}"
        print(job, count, "elements")
        Path(job + ".inp").write_text(model)
        subprocess.run(["ccx", job], check=True)
        report(Path(job + ".dat").read_text(), faces, radius)
