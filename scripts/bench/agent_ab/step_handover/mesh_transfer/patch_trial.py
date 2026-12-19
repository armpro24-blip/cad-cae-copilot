"""Run prepare in an empty directory, solve both emitted pairs, then run verify."""
import argparse
from collections import Counter
import io
import json
from pathlib import Path

import gmsh
import numpy as np
from scipy.spatial import cKDTree

from geometry import collar
import rocker

mesh = gmsh.model.mesh
CASES = {"collar": 4.5, "rocker7": 7, "rocker8": 8}
PAIR = ("original", "patched")
EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (2, 3), (1, 3))


def build(size):
    if size == 4.5:
        collar(size, 4)

        def find(box):
            tag, = [t for _, t in gmsh.model.getEntities(2)
                    if np.allclose(gmsh.model.getBoundingBox(2, t), box, atol=1e-5)]
            return tag

        return find([-10, -10, 0, 10, 10, 24]), find([-50, -50, 8, 50, 50, 8])

    gmsh.clear()
    gmsh.model.add("rocker")
    supports = rocker.geometry()
    for key, value in dict(MeshSizeMin=size, MeshSizeMax=size, Algorithm=5, Algorithm3D=1,
                           ElementOrder=2, SecondOrderLinear=0, HighOrderOptimize=0).items():
        gmsh.option.setNumber("Mesh." + key, value)
    mesh.generate(3)
    return supports


def snapshot(supports):
    assert list(mesh.getElementTypes(3)) == [11]
    assert list(mesh.getElementTypes(2)) == [9]
    n, x, _ = mesh.getNodes()
    order = n.argsort()
    n = n[order]
    x = x.reshape(-1, 3)[order]
    e, t = mesh.getElementsByType(11)
    assert len(set(e)) == len(e) and len(set(n)) == len(n)
    assert np.isfinite(x).all() and not np.setdiff1d(t, n).size
    surfaces = {}
    for _, tag in gmsh.model.getEntities(2):
        ids, tri = mesh.getElementsByType(9, tag)
        tri = tri.reshape(-1, 6)
        assert np.array_equal(np.unique(tri), np.unique(mesh.getNodes(2, tag, True)[0]))
        surfaces[tag] = (ids, tri)
    bore, land = (surfaces[tag][1] for tag in supports)
    assert len(bore) and len(land) and not np.intersect1d(bore, land).size
    state = dict(n=n, X=x, e=e, T=np.searchsorted(n, t).reshape(-1, 10),
                 bore=np.searchsorted(n, bore), land=np.searchsorted(n, land))
    q = {k: mesh.getElementQualities(e, k) for k in ("minSJ", "minDetJac", "minSICN")}
    assert all(len(v) == len(e) and np.isfinite(v).all() for v in q.values())
    stats = dict(nodes=len(n), tets=len(e), below=e[q["minSJ"] < .1].tolist(),
                 **{k: float(v.min()) for k, v in q.items()})
    return state, surfaces, stats


def boundary(tets):
    # A corner triple determines a six-node face only after enforcing one mid per edge.
    mids, faces = {}, Counter()
    for tet in tets:
        assert len(set(tet)) == 10
        for (i, j), mid in zip(EDGES, tet[4:]):
            edge = tuple(sorted((tet[i], tet[j])))
            assert mids.setdefault(edge, mid) == mid
        a, b, c, d = sorted(tet[:4])
        faces.update(((a,b,c), (a,b,d), (a,c,d), (b,c,d)))
    assert max(faces.values()) <= 2 and len(set(mids.values())) == len(mids)
    return {face: tuple(mids[face[i], face[j]] for i,j in ((0,1), (0,2), (1,2)))
            for face, count in faces.items() if count == 1}


def validate(before, after, result):
    a, sa, qa = before
    b, sb, qb = after
    assert sa.keys() == sb.keys()
    for tag in sa:
        assert all(np.array_equal(u, v) for u, v in zip(sa[tag], sb[tag]))
    if result["status"] != "repaired":
        assert result["status"] in ("unchanged", "unresolved")
        assert all(np.array_equal(a[k], b[k]) for k in a) and qa == qb
        assert not result["removed_ids"] and not result["added_ids"]
        raise AssertionError("refused without mutation")
    assert set(result["detected_ids"]) == set(qa["below"])
    assert 0 < qa["minSJ"] < .1 and qa["minDetJac"] > 0
    assert qb["minSJ"] >= .1 and qb["minDetJac"] > 0
    assert qb["minSICN"] >= qa["minSICN"] > 0
    indices = np.searchsorted(b["n"], a["n"])
    assert np.array_equal(a["n"], b["n"][indices])
    assert np.array_equal(a["X"], b["X"][indices])

    def split(state, ids):
        tets = dict(zip(state["e"], map(tuple, state["n"][state["T"]])))
        assert 0 < len(ids) < len(tets)
        patch = [tets.pop(i) for i in ids]
        exterior = boundary(patch)
        # Compare *all* exposed volume faces against classified OCC triangles.
        full = boundary([*patch, *tets.values()])
        surface = {}
        for _, triangles in sa.values():
            for i,j,k,u,v,w in triangles:
                edges = {tuple(sorted(pair)): mid for pair, mid in
                         [((i,j),u), ((j,k),v), ((k,i),w)]}
                face = tuple(sorted((i,j,k)))
                assert face not in surface
                surface[face] = tuple(edges[key] for key in sorted(edges))
        assert full == surface
        return tets, exterior

    assert set(qa["below"]) <= set(result["removed_ids"])
    outside, faces = split(a, result["removed_ids"])
    assert (outside, faces) == split(b, result["added_ids"])
    frozen = set(np.ravel(list(outside.values())))
    # Rocker arc centers are separate OCC points, not connected to any solid.
    unused = [np.setdiff1d(s["n"], s["n"][s["T"]]) for s in (a, b)]
    assert np.array_equal(*unused)
    frozen.update(unused[0])
    for _, tri in sa.values():
        frozen.update(tri.ravel())
    for corners, mids in faces.items():
        frozen.update(corners + mids)
    nodes = sorted(frozen)
    assert np.array_equal(a["X"][np.searchsorted(a["n"], nodes)],
                          b["X"][np.searchsorted(b["n"], nodes)])
    return dict(outside_tets=len(outside), frozen_nodes=len(nodes), patch_faces=len(faces),
                bore_nodes=len(np.unique(a["bore"])), land_nodes=len(np.unique(a["land"])))


def solver_state(state):
    used = np.unique(state["T"])
    return dict(X=state["X"][used], n=state["n"][used], e=state["e"],
                **{k: np.searchsorted(used, state[k]) for k in ("T", "bore", "land")})


def weights(x, tri):
    # Same quadratic triangle integration as deck.py (not importable without adaptive.json).
    w = np.zeros(len(x))
    p = x[tri]
    u, g = np.polynomial.legendre.leggauss(4)
    for a, h in zip((u+1)/2, g/2):
        for v, j in zip((u+1)/2, g/2):
            b = v*(1-a)
            c = 1-a-b
            dx = np.array([1-4*c,4*a-1,0,4*(c-a),4*b,-4*b]) @ p
            dy = np.array([1-4*c,0,4*b-1,-4*a,4*a,4*(c-b)]) @ p
            area = np.linalg.norm(np.cross(dx, dy), axis=1)*h*j*(1-a)
            shape = np.array([c*(2*c-1),a*(2*a-1),b*(2*b-1),4*c*a,4*a*b,4*b*c])
            np.add.at(w, tri, area[:,None]*shape)
    return w/w.sum()


def deck(state, is_collar):
    x, t = state["X"], state["T"].copy()
    t[:, [8, 9]] = t[:, [9, 8]]
    bore, land = map(np.unique, (state["bore"], state["land"]))
    axis, load = (2, 10000) if is_collar else (1, 250)
    w = weights(x, state["land"])
    f = np.zeros_like(x)
    out = io.StringIO()

    def line(*values):
        print(*values, file=out, sep=",")

    line("*NODE,NSET=NALL")
    for i, p in enumerate(x):
        line(i+1, *["%.13g" % value for value in p])
    line("*ELEMENT,TYPE=C3D10,ELSET=STEEL")
    for i, tet in enumerate(t):
        line(i+1, *(tet+1))
    line("*MATERIAL,NAME=MAT\n*ELASTIC\n210000.,0.30\n*SOLID SECTION,ELSET=STEEL,MATERIAL=MAT")
    line("*NSET,NSET=BORE")
    for i in bore:
        line(i+1)
    line("*BOUNDARY\nBORE,1,3\n*STEP\n*STATIC\n*CLOAD")
    for i in land:
        value = "%.13g" % (-load*w[i])
        line(i+1, axis+1, value)
        f[i, axis] = float(value)
    line("*NODE PRINT,NSET=NALL\nU\n*NODE PRINT,NSET=BORE\nRF\n*END STEP")
    assert np.isclose(f.sum(), -load, rtol=1e-12)
    return out.getvalue(), f, w


def save(path, data):
    with path.open("x") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)


def prepare():
    from app.local_tet_patch import reconstruct

    if any(Path.cwd().iterdir()):
        raise RuntimeError("prepare requires an empty working directory")
    gmsh.initialize([])
    failed = []
    try:
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.option.setNumber("General.Terminal", 0)
        for name, size in CASES.items():
            root = Path(name)
            root.mkdir()
            evidence = dict(gmsh=gmsh.__version__, threads=1, size=size,
                            algorithm3D=4 if name == "collar" else 1, passed=False)
            if name != "collar":
                evidence["algorithm2D"] = 5
            try:
                supports = build(size)
                before = snapshot(supports)
                evidence["before"] = before[2]
                evidence["result"] = reconstruct(gmsh)
                after = snapshot(supports)
                evidence["after"] = after[2]
                for label, (state, _, _) in zip(PAIR, (before, after)):
                    np.savez(root / label, **solver_state(state))
                evidence.update(validate(before, after, evidence["result"]))
                if name != "rocker8":
                    for label, (state, _, _) in zip(PAIR, (before, after)):
                        with (root / f"{label}.inp").open("x") as out:
                            out.write(deck(solver_state(state), name == "collar")[0])
                evidence["passed"] = True
            except AssertionError:
                import traceback
                failed.append(name)
                evidence["error"] = traceback.format_exc()
                print(name, evidence["error"])
            finally:
                save(root / "mesh.json", evidence)
    finally:
        gmsh.finalize()
    if failed:
        raise SystemExit(f"mesh checks failed: {failed}")


def solved(base, is_collar):
    with np.load(base.with_suffix(".npz")) as state:
        x = state["X"]
        bore, land = map(np.unique, (state["bore"], state["land"]))
        expected, force, w = deck(state, is_collar)
    assert base.with_suffix(".inp").read_text() == expected
    lines = base.with_suffix(".dat").read_text().splitlines()
    headers = [i for i, line in enumerate(lines) if "for set" in line]
    i, j = headers
    assert "displacements" in lines[i] and "set NALL" in lines[i]
    assert "forces" in lines[j] and "set BORE" in lines[j]
    assert all(float(lines[k].split()[-1]) == 1 for k in headers)
    u, rf = np.loadtxt(lines[i+1:j]), np.loadtxt(lines[j+1:])
    assert np.array_equal(u[:,0]-1, np.arange(len(x)))
    assert np.array_equal(np.sort(rf[:,0]-1), bore)
    u = u[:,1:]
    assert np.isfinite(u).all() and not u[bore].any()
    reaction = np.zeros_like(x)
    reaction[rf[:,0].astype(int)-1] = rf[:,1:]

    def resultant(f):
        return np.array([f.sum(0), np.cross(x, f).sum(0)])

    residual = resultant(force + reaction)
    load = abs(force.sum())
    # Allow for seven significant digits in printed nodal reactions.
    assert np.linalg.norm(residual[0]) <= 1e-5*load, residual
    assert np.linalg.norm(residual[1]) <= 1e-5*load*np.linalg.norm(x, axis=1).max(), residual
    metric = abs(u[land,2]).max() if is_collar else -w @ u[:,1]
    limit = .05 if is_collar else .50
    assert metric > 0
    stats = dict(load_N_Nmm=resultant(force).tolist(), reaction_N_Nmm=resultant(reaction).tolist(),
                 balance_N_Nmm=residual.tolist(), metric_mm=float(metric), limit_mm=limit,
                 passes=bool(metric <= limit))
    return stats, (x, u, land)


def verify():
    for name in ("collar", "rocker7"):
        root = Path(name)
        assert json.loads((root / "mesh.json").read_text())["passed"]
        report = dict(metric="peak_abs_Uz" if name == "collar" else "area_mean_downward")
        fields = []
        for label in PAIR:
            report[label], field = solved(root / label, name == "collar")
            fields.append(field)
        (x,u,l), (y,v,m) = fields
        for key, I, J in (("shared", np.arange(len(x)), np.arange(len(y))),
                          ("shared_land", l, m)):
            distance, idx = cKDTree(y[J]).query(x[I])
            keep = distance < 1e-8
            assert len(np.unique(idx[keep])) == keep.sum() > 0
            if key == "shared_land":
                assert keep.all() and len(I) == len(J)
            ref = u[I[keep]]
            diff = v[J[idx[keep]]] - ref
            report[key] = dict(count=len(ref), relative_l2=np.linalg.norm(diff)/np.linalg.norm(ref),
                               max_vector_mm=np.linalg.norm(diff, axis=1).max())
        a, b = (report[k] for k in PAIR)
        delta = b["metric_mm"] - a["metric_mm"]
        report.update(change_mm=delta, change_percent=100*delta/a["metric_mm"],
                      same_decision=a["passes"] == b["passes"])
        save(root / "comparison.json", report)
        assert report["same_decision"], name


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("validation requires Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "verify"])
    args = parser.parse_args()
    prepare() if args.command == "prepare" else verify()
