"""Recover unaveraged tapered flexure face stresses from verified C3D10 nodal displacements."""
import argparse
import hashlib
import io
from itertools import combinations
import json
import math
from pathlib import Path
import sys

import numpy as np
from skfem import Basis, ElementTetP2, ElementVector, FacetBasis, MeshTet2
from skfem.helpers import sym_grad
from skfem.models.elasticity import lame_parameters, linear_stress

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "aieng/src"))
from aieng.simulation.field_region_extractor import _extract_node_coords_from_frd
from aieng.simulation.frd_result_extractor import parse_frd_steps
from aieng.simulation.scoped_measurements import _printed_fields
from aieng.simulation.surface_loads import parse_mesh

NODE_PRINT = "*NODE PRINT,NSET=NALL\nU\n"


def _printed_displacements(data, ids, frd):
    # CCX prints seven significant digits here versus six in ASCII FRD.
    header = "displacements (vx,vy,vz) for set NALL and time"
    _, block = data.decode("ascii").replace("\r\n", "\n").split(header)
    time, body = block.split("\n", 1)
    rows = np.loadtxt(io.StringIO(body.strip()), comments=None, ndmin=2)
    if (float(time) != 1 or rows.shape != (len(ids), 4) or not np.isfinite(rows).all()
            or not np.array_equal(rows[:, 0], ids)):
        raise ValueError("Invalid NALL displacement print")
    values = rows[:, 1:]
    np.testing.assert_allclose(values, frd, rtol=5.5e-6, atol=0)
    return values


def stress_tensor(basis, displacement, young, poisson):
    """Return small-strain stress at the basis evaluation points, MPa."""
    strain = sym_grad(basis.interpolate(displacement))
    return linear_stress(*lame_parameters(young, poisson))(strain)


def _shoulder(mesh, sign, radius):
    # Shoulder arcs run from the 32 mm base at z=12 to the tangent 22 mm web.
    x, _, z = mesh.p
    end = 12 + math.sqrt(10*radius - 25)
    on = ((np.abs(np.hypot(sign*x - (11 + radius), z - end) - radius) < 1e-6)
          & (z >= 12 - 1e-6) & (z <= end + 1e-6))
    free = mesh.boundary_facets()
    nodes = np.vstack([mesh.facets[:, free], mesh.dofs.edge_dofs[0, mesh.f2e[:, free]]])
    selected = on[nodes].all(axis=0)
    assert selected.any() and np.array_equal(np.unique(nodes[:, selected]), np.flatnonzero(on))
    return free[selected]


def face_samples(mesh, facets, displacement, young, poisson, divisions):
    """Evaluate every incident face separately, including edges and vertices."""
    grid = np.array([(i, j) for i in range(divisions+1) for j in range(divisions+1-i)]).T / divisions
    # Custom evaluation grid only. The weights are never used for integration.
    fb = FacetBasis(mesh, ElementVector(ElementTetP2()), facets=facets,
                    quadrature=(grid, np.ones(grid.shape[1])))
    stress = stress_tensor(fb, displacement, young, poisson)
    mean = np.trace(stress, axis1=0, axis2=1) / 3
    dev = stress - np.eye(3)[:, :, None, None] * mean
    mises = np.sqrt(1.5 * (dev**2).sum(axis=(0, 1)))
    traction = np.linalg.norm(np.einsum("ijfq,jfq->ifq", stress, fb.normals), axis=0)
    return fb.global_coordinates().transpose(1, 2, 0), mises, traction


def verified_field(index, level, material):
    """Load the curved displacement field and compare with printed integration stresses."""
    deck = Path(f"{index}.inp").read_text()
    assert level["deck_verified"] and hashlib.sha256(deck.encode()).hexdigest() == level["stress"]["deck_sha256"]
    elastic = deck.split("*ELASTIC\n")
    assert len(elastic) == 2 and tuple(map(float, elastic[1].splitlines()[0].split(","))) == material
    nodes, elements, _ = parse_mesh(deck)
    assert len(elements) == level["elements"] and all(kind == "C3D10" for _, kind, _ in elements)
    ids = np.array(sorted(nodes))
    coords = np.array([nodes[n] for n in ids])
    conn = np.searchsorted(ids, [e[2] for e in elements]).T
    mesh = MeshTet2(coords.T, conn)
    # scikit-fem renumbers shared midside DOFs. Check the full curved map.
    dofs = mesh.dofs.element_dofs
    np.testing.assert_allclose(mesh.p[:, dofs], coords[conn].transpose(2, 0, 1), atol=1e-10, rtol=0)
    frd = Path(f"{index}.frd")
    printed_nodes = _extract_node_coords_from_frd(frd)
    np.testing.assert_allclose([printed_nodes[n] for n in ids], coords, rtol=6e-6, atol=1e-9)
    disp, = parse_frd_steps(frd)["DISP"]
    assert disp["components"][:3] == ["D1", "D2", "D3"] and disp["step"]["value"] == 1
    nodal = np.array([disp["node_data"][n][:3] for n in ids])
    assert np.isfinite(nodal).all()
    data = Path(f"{index}.dat").read_bytes()
    if NODE_PRINT in deck:
        nodal = _printed_displacements(data, ids, nodal)
    u = np.empty_like(mesh.p.T)
    u[dofs] = nodal[conn]
    np.testing.assert_array_equal(u[dofs], nodal[conn])
    u = u.ravel()  # ElementVector interleaves D1,D2,D3.

    # Check all six components at the four CCX integration points, in print order.
    printed, points = _printed_fields(data, [e[0] for e in elements], coords[conn.T])
    bary = np.eye(4) * math.sqrt(.2) + (1 - math.sqrt(.2)) / 4
    basis = Basis(mesh, ElementVector(ElementTetP2()), quadrature=(bary[:, 1:].T, np.ones(4)))
    stress = stress_tensor(basis, u, *material)
    recovered = stress[[0, 1, 2, 0, 0, 1], [0, 1, 2, 1, 2, 2]].reshape(6, -1).T
    error = np.abs(recovered - printed)
    return mesh, u, printed, points, error


def _level(index, level, material, radius):
    mesh, u, printed, points, error = verified_field(index, level, material)
    row = dict(ip_count=len(printed), max_component_error_mpa=float(error.max()),
               max_component_error_at_mm=points[error.argmax() // 6].tolist(),
               rms_component_error_mpa=float(np.sqrt(np.mean(error**2))))
    for side, sign in [("positive_x", 1), ("negative_x", -1)]:
        facets = _shoulder(mesh, sign, radius)
        xyz, vm, traction = face_samples(mesh, facets, u, *material, divisions=8)
        i, j = np.unravel_index(vm.argmax(), vm.shape)
        traces = vm[np.linalg.norm(xyz - xyz[i, j], axis=2) < 1e-8]
        local_error = error.reshape(-1, 4, 6)[mesh.f2t[0, facets]]
        row[side] = dict(facets=len(facets), samples=vm.size, peak_mpa=float(vm[i, j]),
                         max_ip_component_error_mpa=float(local_error.max()),
                         incident_traces_mpa=sorted(traces.tolist()),
                         peak_mm=xyz[i, j].tolist(), traction_at_peak_mpa=float(traction[i, j]),
                         max_traction_mpa=float(traction.max()))
    return row


def main():
    """Read the three retained tapered flexure levels and print diagnostic evidence only."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--r22", action="store_true", help="Diagnose R22 even if final core coverage failed")
    radius = 22 if parser.parse_args().r22 else 13
    result = json.loads(Path("result.json").read_text())
    evidence = result["evidence"]
    assert result["solver_calls"] == len(evidence["levels"]) == 3
    if result["status"] != "completed":
        assert radius == 22 and result["status"] == "blocked"
        assert evidence["levels"][-1]["uncovered_competitors"]["ips"] > 0
    step_hash = result["step_sha256"]
    step = Path("spring.step") if radius == 22 else Path(__file__).with_name("tapered.step")
    assert hashlib.sha256(step.read_bytes()).hexdigest() == step_hash
    props = result["properties"]
    material = props["youngs_modulus_mpa"], props["poisson_ratio"]
    levels = [_level(i, level, material, radius) for i, level in enumerate(evidence["levels"])]
    drift = {s: max(math.dist(a[s]["peak_mm"], b[s]["peak_mm"]) for a, b in combinations(levels, 2))
             for s in ("positive_x", "negative_x")}
    report = dict(levels=levels, drift_mm=drift)
    if radius == 22:
        report["trial_status"] = result["status"]
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
