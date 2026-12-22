"""Compare R22 stress regions on a common physical lattice using retained C3D10 fields."""
from itertools import combinations
import json
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree
from skfem import ElementTetP2
from skfem.models.elasticity import lame_parameters

from surface import verified_field


def _edge(z):
    return 33 - np.sqrt(22**2 - np.maximum(12 + np.sqrt(195) - z, 0)**2)


def grid(sign, step):
    """Cell centers in (inward x depth, y, z). The curved shear preserves volume."""
    depth, y, z = np.meshgrid(*(np.arange(a + h/2, b, h) for a, b, h in
                                zip((0, -2, 19), (1.6, 2, 28), step)), indexing="ij")
    return np.stack((sign * (_edge(z) - depth), y, z), axis=-1)


def _basis(ref):
    pairs = [ElementTetP2().lbasis(ref.T, i) for i in range(10)]
    return np.stack([v for v, _ in pairs], axis=1), np.stack([g.T for _, g in pairs], axis=1)


def sample(mesh, displacement, material, points):
    """Evaluate von Mises from P2 gradients only inside confirmed physical elements."""
    nodes = mesh.dofs.element_dofs.T
    coords = mesh.p.T[nodes]
    tree = cKDTree(coords[:, :4].mean(axis=1))
    u = displacement.reshape(-1, 3)
    _, mu = lame_parameters(*material)
    result = np.full(len(points), np.nan)
    for rank in range(1, min(64, len(nodes)) + 1):
        ids = np.flatnonzero(np.isnan(result))
        if not len(ids):
            break
        cells = tree.query(points[ids], k=[rank])[1][:, 0]
        x = coords[cells]
        ref = np.full((len(ids), 3), .25)
        # Invert the curved element map without clipping exterior candidates.
        for _ in range(6):
            phi, grad = _basis(ref)
            jac = x.transpose(0, 2, 1) @ grad
            residual = points[ids] - (phi[:, None] @ x)[:, 0]
            if np.abs(residual).max() < 1e-10:
                break
            ref += np.linalg.solve(jac, residual[..., None])[..., 0]
        else:
            raise ValueError("Curved inverse failed")
        inside = (ref.min(axis=1) >= -1e-10) & (ref.sum(axis=1) <= 1 + 1e-10)
        gradient = u[nodes[cells[inside]]].transpose(0, 2, 1) @ grad[inside] @ np.linalg.inv(jac[inside])
        strain = (gradient + gradient.transpose(0, 2, 1)) / 2
        dev = strain - np.eye(3) * np.trace(strain, axis1=1, axis2=2)[:, None, None] / 3
        result[ids[inside]] = 2 * mu * np.sqrt(1.5 * (dev**2).sum(axis=(1, 2)))
    if not np.isfinite(result).all():
        raise ValueError("Incomplete physical grid support")
    return result


def compare(xyz, earlier, later, threshold, volume):
    """Measure fixed superlevel sets and reciprocal peak retention on one lattice."""
    a, b = earlier >= threshold, later >= threshold
    if not a.any() or not b.any():
        raise ValueError("Missing high-stress region")
    i, j = earlier.argmax(), later.argmax()
    return dict(volume_mm3=[a.sum()*volume, b.sum()*volume],
                iou=(a & b).sum() / (a | b).sum(),
                centroid_shift_mm=np.linalg.norm(xyz[a].mean(0) - xyz[b].mean(0)),
                peak_shift_mm=np.linalg.norm(xyz[i] - xyz[j]),
                retention=[earlier[j]/earlier[i], later[i]/later[j]],
                max_change_mpa=np.abs(earlier-later).max())


def main():
    """Replay the guarded R22 trial without changing evidence or acceptance."""
    trial = json.loads(Path("result.json").read_text())
    levels = trial["evidence"]["levels"]
    assert trial["status"] == "completed" and len(levels) == 3
    assert trial["local_rules"]["seed_guard"] == "one_drift"
    props = trial["properties"]
    material = props["youngs_modulus_mpa"], props["poisson_ratio"]
    fields = []
    coverage = []
    for i, level in enumerate(levels):
        mesh, u, printed, points, error = verified_field(i, level, material)
        a, b, c, d, e, f = printed.T
        vm = np.sqrt(((a-b)**2 + (b-c)**2 + (a-c)**2)/2 + 3*(d*d + e*e + f*f))
        eligible = points[:, 2] >= 8
        np.testing.assert_allclose(vm[eligible].max(), level["stress"]["sampled_max"])
        active = eligible & (vm >= .9 * vm[eligible].max())
        x, y, z = points[active].T
        assert z.min() >= 19 and z.max() <= 28 and np.abs(y).max() <= 2
        depth = _edge(z) - np.abs(x)
        assert depth.min() >= 0 and depth.max() <= 1.6
        coverage.append(dict(ips=len(z), max_component_error_mpa=error[active].max()))
        fields.append((mesh, u))
    winners = np.array([[s["peak_mm"] for s in level["hotspots"]] for level in levels])
    stresses = np.array([sample(mesh, u, material, winners.reshape(-1, 3)).reshape(3, 2)
                         for mesh, u in fields])
    for i, level in enumerate(levels):
        np.testing.assert_allclose(stresses[i, i], [s["peak_mpa"] for s in level["hotspots"]],
                                   atol=.15)
    rows = []
    for sign in (1, -1):
        for step in ((.1, .25, .25), (.05, .125, .125), (.025, .0625, .0625)):
            lattice = grid(sign, step)
            xyz = lattice.reshape(-1, 3)
            batches = np.array_split(xyz, max(1, len(xyz)//73728))
            values = [np.concatenate([sample(mesh, u, material, batch) for batch in batches])
                      for mesh, u in fields]
            edge = [v.reshape(lattice.shape[:-1]) for v in values]
            boundary = max(max(v[-1].max(), v[:, :, [0, -1]].max()) for v in edge)
            for threshold in (123, 130, 135):
                for i, j in combinations(range(3), 2):
                    rows.append(dict(sign=sign, step_mm=step, samples=len(xyz),
                                     cut_boundary_max_mpa=boundary, threshold_mpa=threshold,
                                     levels=[i, j], **compare(xyz, values[i], values[j],
                                                              threshold, np.prod(step))))
    print(json.dumps(dict(coverage=coverage, winners_mm=winners.tolist(),
                          stress_at_winners_mpa=stresses.tolist(), pairs=rows), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
