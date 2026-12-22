"""Audit one static C3D10 recipe run, not convergence. Requires numpy and aieng."""
import argparse
import io
import json
from pathlib import Path

import numpy as np
from aieng.simulation.surface_loads import parse_mesh
from fixture_distance import support_distance


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pad_pressure(x, faces):
    # Degree-five triangle quadrature as in convergence.pressure; integrate
    # shape functions on the curved-edge pad, independent of deck generation.
    force = np.zeros(len(x))
    xy = x[faces, :2]
    d = np.array([[-1, -1], [1, 0], [0, 1]])
    for p, w in [(1/3, .225/3), (.470142064105115, .132394152788506),
                 (.101286507323456, .125939180544827)]:
        for t in np.eye(3)*(1-3*p)+p:
            edges = [(0, 1), (1, 2), (2, 0)]
            shape = np.r_[t*(2*t-1), [4*t[i]*t[j] for i, j in edges]]
            grad = np.vstack([d*(4*t[:, None]-1),
                              [4*(t[i]*d[j]+t[j]*d[i]) for i, j in edges]])
            jac = np.abs(np.linalg.det(grad.T @ xy))
            np.add.at(force, faces, w*jac[:, None]*shape/2)
    area = force.sum()
    require(abs(area/(np.pi*18**2)-1) < .001, "incomplete pad")
    return area, -4000*force/area


def check_case(deck, x, tet, sets):
    def block(keyword):
        _, body = deck.split("*" + keyword + "\n")
        return body.split("*")[0].strip().splitlines()

    require("*DLOAD" not in deck, "unexpected distributed load")
    fixed = set()
    for row in block("BOUNDARY"):
        name, start, end, value = row.split(",")
        require((int(start), int(end), float(value)) == (1, 3, 0), "not fixed")
        fixed.update(sets[name.strip()])
    expected = np.flatnonzero((abs(x[:, 2]) < 1e-7) & (abs(x[:, 0]) >= 60-1e-7))
    require(fixed == set(expected) and min(x[expected, 0]) < 0 < max(x[expected, 0]),
            "fixed patches mismatch")

    # z=30 is the extreme plane, so complete tet faces there are exterior.
    pad = abs(x[:, 2]-30) < 1e-7
    require(np.all(np.linalg.norm(x[pad, :2], axis=1) <= 18+1e-7), "pad radius")
    local = [[0,1,2,4,5,6], [0,3,1,7,8,4], [1,3,2,8,9,5], [2,3,0,9,7,6]]
    faces = np.vstack([f[pad[f].all(axis=1)] for f in (tet[:, ids] for ids in local)])
    require(np.array_equal(np.unique(faces), np.flatnonzero(pad)), "pad nodes")
    area, target = pad_pressure(x, faces)
    loads = np.loadtxt(block("CLOAD"), delimiter=",", ndmin=2)
    ids = loads[:, 0].astype(int)
    require(np.array_equal(ids, loads[:, 0]) and np.all(ids > 0) and pad[ids].all()
            and np.all(loads[:, 1] == 3), "load location or direction")
    force = np.bincount(ids, weights=loads[:, 2], minlength=len(x))
    require(np.allclose(force, target, atol=1e-8, rtol=1e-7)
            and abs(force.sum()+4000) < .001, "not uniform 4000 N pressure")
    return faces, expected, dict(fixed=len(fixed), pad_faces=len(faces),
                                 area_mm2=area, force_z_N=force.sum())


def frd_bounds(path, x, elements, faces, fixed):
    # CalculiX ASCII FRD: 10-column IDs and adjacent 12-column real fields.
    with path.open(encoding="ascii") as lines:
        def records(label):
            for row in lines:
                if row.startswith(label):
                    break
            else:
                raise ValueError("missing " + label)
            for row in lines:
                if row.startswith(" -3"):
                    return
                if row.startswith(" -1"):
                    yield row
            raise ValueError("incomplete " + label)

        def vectors(label):
            data = np.array([[s[3:13], s[13:25], s[25:37], s[37:49]]
                             for s in records(label)], dtype=float)
            require(np.array_equal(data[:, 0], np.arange(1, len(x)))
                    and np.isfinite(data).all(), "invalid FRD " + label)
            return np.vstack([np.zeros(3), data[:, 1:]])

        # Six significant digits plus float32 rounding below 100 mm.
        require(np.allclose(vectors("    2C")[1:], x[1:], atol=5.5e-5, rtol=0),
                "FRD coordinates mismatch")
        for s, (eid, _, conn) in zip(records("    3C"), elements, strict=True):
            require(int(s[3:13]) == eid and int(s[13:18]) == 6 and
                    list(map(int, next(lines).split())) == [-2, *conn], "FRD mesh mismatch")
        u = vectors(" -4  DISP")
        require(not u[fixed].any() and not any(s.startswith(" -4  DISP") for s in lines),
                "expected one displacement field with fixed supports")
    z = u[faces, 2]
    # Quadratic Bernstein controls at corners and on edges 12, 23, 31.
    edge = 2*z[:, 3:] - (z[:, :3] + z[:, [1, 2, 0]])/2
    lower = abs(z).max()
    require(lower > 0, "zero pad response")
    return dict(uz_lower_mm=lower, uz_upper_mm=max(lower, abs(edge).max()))


def dat_peak(path, x, tet, ids):
    data = path.read_text(encoding="ascii")

    def field(label):
        _, block = data.split(label + " for set EALL and time")
        time, rows = block.split("\n", 1)
        require(float(time) == 1, "not full load")
        # Reaction prints can follow the IP blocks.
        return np.loadtxt(io.StringIO(rows.strip().split("\n\n", 1)[0]))

    s = field("stresses (elem, integ.pnt.,sxx,syy,szz,sxy,sxz,syz)")
    c = field("global coordinates (elem, integ.pnt.,x,y,z)")
    require(np.isfinite(s).all() and np.array_equal(s[:, :2], c[:, :2])
            and np.array_equal(s[:, 0], np.repeat(ids, 4))
            and np.array_equal(s[:, 1], np.tile(np.arange(1, 5), len(ids))), "DAT IP coverage")
    t = np.eye(4)*np.sqrt(.2)+(1-np.sqrt(.2))/4
    shape = np.column_stack([t*(2*t-1), 4*t[:, [0,1,2,0,1,2]]*t[:, [1,2,0,3,3,3]]])
    points = (shape @ x[tet]).reshape(-1, 3)
    require(np.allclose(points, c[:, 2:], atol=5.1e-6, rtol=0), "DAT mesh mismatch")
    # Use unrounded mesh positions for the inclusive distance cutoff.
    distance = support_distance(points)
    eligible = distance >= 5
    a, b, d, xy, xz, yz = s[:, 2:].T
    vm = np.sqrt(((a-b)**2+(b-d)**2+(d-a)**2)/2 + 3*(xy**2+xz**2+yz**2))
    require(eligible.any() and np.isfinite(vm).all(), "invalid stress scope")
    i = np.where(eligible, vm, -1).argmax()
    return dict(vm_mpa=vm[i], peak_mm=points[i].tolist(), distance_mm=distance[i],
                eligible=int(eligible.sum()), element=int(s[i, 0]), ip=int(s[i, 1]))


def check(base):
    """Check a matching INP/FRD/DAT triplet by common file stem."""
    deck = base.with_suffix(".inp").read_text(encoding="utf-8")
    nodes, elements, sets = parse_mesh(deck)
    require(all(kind == "C3D10" for _, kind, _ in elements), "expected C3D10")
    x = np.array([(np.nan,)*3] + [nodes[i] for i in range(1, len(nodes)+1)])
    tet = np.array([conn for _, _, conn in elements])
    ids = [eid for eid, _, _ in elements]
    faces, fixed, case = check_case(deck, x, tet, sets)
    uz = frd_bounds(base.with_suffix(".frd"), x, elements, faces, fixed)
    vm = dat_peak(base.with_suffix(".dat"), x, tet, ids)
    return dict(nodes=len(nodes), element_count=len(elements), **case, **uz, **vm,
                within_limits=bool(uz["uz_upper_mm"] <= .120 and vm["vm_mpa"] <= 100))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    result = check(parser.parse_args().directory / "aieng_run")
    print(json.dumps(result, indent=2, allow_nan=False))
    raise SystemExit(0 if result["within_limits"] else 2)
