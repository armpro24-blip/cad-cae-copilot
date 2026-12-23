"""Compare R22 stress regions on a common physical lattice using retained C3D10 fields.

Each mesh pair also gets a diagnostic verdict per stress cutoff. The Hausdorff
distance between two sampled regions measures how far the region moved. The lattice
can miss part of a region, so each mesh reports a gap: how far its hot element
corners lie from its hot samples. The distance is known to within the summed gaps
(triangle inequality). A corner places its hot patch only to within one element, so
this is an estimate rather than a bound on field error.

- ``stable``: distance plus gaps and the peak shift both stay within the drift limit.
- ``near_tie``: distance plus gaps stays, the peak jumps, and both meshes keep both
  winners above the cutoff.
- ``moved``: distance minus gaps exceeds the limit, a region appears or vanishes, or
  a displaced winner drops below the cutoff.
- ``undersampled``: the limit falls inside that range, or a mesh with hot corners has
  no hot sample.

Verdicts never change the trial's own gates. `regions.json` keeps the densest-lattice
tracks and slide controls for both retained R22 trials.
"""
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


def grid(sign, step, skin=False):
    """Cell centers in (inward x depth, y, z). The curved shear preserves volume.

    `skin` adds samples just inside the shoulder and both y faces. Bending peaks sit
    there, half a cell outside the outermost centers. `CELLS` recovers the centers.
    """
    axes = [np.arange(a + h/2, b, h) for a, b, h in zip((0, -2, 19), (1.6, 2, 28), step)]
    if skin:
        axes[0] = np.r_[1e-4, axes[0]]
        axes[1] = np.r_[-2 + 1e-4, axes[1], 2 - 1e-4]
    depth, y, z = np.meshgrid(*axes, indexing="ij")
    return np.stack((sign * (_edge(z) - depth), y, z), axis=-1)


CELLS = np.s_[1:, 1:-1]


def _basis(ref):
    pairs = [ElementTetP2().lbasis(ref.T, i) for i in range(10)]
    return np.stack([v for v, _ in pairs], axis=1), np.stack([g.T for _, g in pairs], axis=1)


def _mises(gradient, mu):
    """Von Mises stress from displacement gradients. Volumetric strain drops out."""
    strain = (gradient + gradient.swapaxes(-1, -2)) / 2
    dev = strain - np.eye(3) * np.trace(strain, axis1=-2, axis2=-1)[..., None, None] / 3
    return 2 * mu * np.sqrt(1.5 * (dev**2).sum(axis=(-2, -1)))


def corners(mesh, displacement, material):
    """Evaluate every element at its own four corners, without averaging.

    On a straight-sided P2 tetrahedron stress is linear, and von Mises stress is a
    convex function of it, so each element's maximum sits at a corner. Curved
    elements satisfy this only approximately.
    """
    nodes = mesh.dofs.element_dofs.T
    x, u = mesh.p.T[nodes], displacement.reshape(-1, 3)[nodes]
    _, grad = _basis(np.vstack([np.zeros(3), np.eye(3)]))
    jac = np.einsum("eni,cnj->ecij", x, grad)
    gradient = np.einsum("eni,cnj->ecij", u, grad) @ np.linalg.inv(jac)
    return x[:, :4].reshape(-1, 3), _mises(gradient, lame_parameters(*material)[1]).ravel()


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
        result[ids[inside]] = _mises(gradient, mu)
    if not np.isfinite(result).all():
        raise ValueError("Incomplete physical grid support")
    return result


def gap(witness, xyz, values, threshold):
    """Farthest hot element corner from a hot lattice sample, mm. Infinite if none is hot."""
    points, stress = witness
    hot, active = points[stress >= threshold], xyz[values >= threshold]
    if not len(hot):
        return 0.
    return cKDTree(active).query(hot)[0].max() if len(active) else np.inf


def track(xyz, earlier, later, threshold, gaps, limit):
    """Name what a peak jump means, given how well the lattice saw each region."""
    a, b = earlier >= threshold, later >= threshold
    i, j = earlier.argmax(), later.argmax()
    shift, slack = np.linalg.norm(xyz[i] - xyz[j]), sum(gaps)
    kept, distance = bool(a[j] and b[i]), None
    if not a.any() or not b.any():
        verdict = "undersampled" if slack == np.inf else "moved" if a.any() or b.any() else "absent"
    else:
        distance = max(cKDTree(xyz[q]).query(xyz[p & ~q])[0].max(initial=0) for p, q in ((a, b), (b, a)))
        if distance - slack > limit or (distance + slack <= limit < shift and not kept):
            verdict = "moved"
        elif distance + slack > limit:
            verdict = "undersampled"
        else:
            verdict = "stable" if shift <= limit else "near_tie"
    return dict(verdict=verdict, region_distance_mm=distance, peak_shift_mm=shift, winners_kept=kept,
                gaps_mm=[g if np.isfinite(g) else None for g in gaps])


def slide(lattice, values, cells):
    """Translate a sampled field along the shoulder by whole cells, keeping the overlap."""
    return tuple(v.reshape(-1, *v.shape[3:]) for v in
                 (lattice[:, :, cells:], values[:, :, cells:], values[:, :, :-cells]))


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
    limit = trial["local_rules"]["max_peak_drift_mm"]
    fields = []
    witnesses = []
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
        xyz, stress = corners(mesh, u, material)
        keep = xyz[:, 2] >= 8
        witnesses.append((xyz[keep], stress[keep]))
    winners = np.array([[s["peak_mm"] for s in level["hotspots"]] for level in levels])
    stresses = np.array([sample(mesh, u, material, winners.reshape(-1, 3)).reshape(3, 2)
                         for mesh, u in fields])
    for i, level in enumerate(levels):
        np.testing.assert_allclose(stresses[i, i], [s["peak_mpa"] for s in level["hotspots"]],
                                   atol=.15)
    rows, tracks, controls = [], [], []
    for step in ((.1, .25, .25), (.05, .125, .125), (.025, .0625, .0625)):
        sides = {}
        for sign in (1, -1):
            lattice = grid(sign, step, skin=True)
            points = lattice.reshape(-1, 3)
            batches = np.array_split(points, max(1, len(points)//73728))
            full = [np.concatenate([sample(mesh, u, material, batch) for batch in batches])
                    for mesh, u in fields]
            sides[sign] = points, full
            edge = [v.reshape(lattice.shape[:-1])[CELLS] for v in full]
            xyz, values = lattice[CELLS].reshape(-1, 3), [v.ravel() for v in edge]
            boundary = max(max(v[-1].max(), v[:, :, [0, -1]].max()) for v in edge)
            for threshold in (123, 130, 135):
                for i, j in combinations(range(3), 2):
                    rows.append(dict(sign=sign, step_mm=step, samples=len(xyz),
                                     cut_boundary_max_mpa=boundary, threshold_mpa=threshold,
                                     levels=[i, j], **compare(xyz, values[i], values[j],
                                                              threshold, np.prod(step))))
        sides[0] = np.vstack([sides[s][0] for s in (1, -1)]), [
            np.concatenate(pair) for pair in zip(sides[1][1], sides[-1][1])]
        for sign, (points, full) in sides.items():
            seen = [(xyz[xyz[:, 0]*sign >= 0], stress[xyz[:, 0]*sign >= 0]) for xyz, stress in witnesses]
            for threshold in (123, 130, 135):
                gaps = [gap(w, points, v, threshold) for w, v in zip(seen, full)]
                for i, j in combinations(range(3), 2):
                    tracks.append(dict(sign=sign, step_mm=step, threshold_mpa=threshold, levels=[i, j],
                                       **track(points, full[i], full[j], threshold,
                                               (gaps[i], gaps[j]), limit)))
                # Positive control: slide the finest real field by a known distance.
                for applied in (.25, .5, .75, 1.) if sign else ():
                    shape = grid(sign, step, skin=True).shape
                    moved = slide(points.reshape(shape), full[2].reshape(shape[:-1]), round(applied/step[2]))
                    controls.append(dict(sign=sign, step_mm=step, threshold_mpa=threshold, applied_z_mm=applied,
                                         **track(*moved, threshold, (gaps[2], gaps[2]), limit)))
    rows.sort(key=lambda r: -r["sign"])  # Keep the published order, by shoulder then step.
    print(json.dumps(dict(coverage=coverage, winners_mm=winners.tolist(),
                          stress_at_winners_mpa=stresses.tolist(), pairs=rows,
                          tracks=tracks, slide_controls=controls), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
