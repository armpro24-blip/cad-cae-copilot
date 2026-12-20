"""conda run -n aieng311 python -B search.py; requires CONDA_EXE and calculix-env."""
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

import build123d as b
import gmsh
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import solve as trial

bar = trial.bar
SIZES = (5, 3.5)


def shape(root, tip, x, y):
    """Mill one underside ramp, leaving the full 24 mm end pad."""
    blank = bar(root, x, y)
    if root == tip:
        return blank
    cut = b.Plane.XZ * b.Polygon((0, -root), (136, -tip), (160, -tip),
                                 (160, -root), align=None)
    return blank - b.extrude(cut, amount=16, both=True)


def ramp_mesh(path, tip, size):
    """Split the reimported boom at the load boundary before meshing."""
    gmsh.initialize()
    try:
        for option, value in [("General.Terminal", 0), ("General.NumThreads", 1),
                              ("Mesh.MeshSizeMax", size), ("Mesh.MeshSizeFromCurvature", 14)]:
            gmsh.option.setNumber(option, value)
        occ = gmsh.model.occ
        volumes = occ.importShapes(str(path))
        pad = occ.addBox(136, -15, -tip, 24, 30, tip)
        hole = occ.addCylinder(148, 0, -tip, 0, 0, tip, 3.15)
        tail, _ = occ.cut([(3, pad)], [(3, hole)])
        occ.fragment(volumes, tail)
        occ.synchronize()
        solids = gmsh.model.getEntities(3)
        assert len(solids) == 2
        assert abs(sum(occ.getMass(*s) for s in solids) - b.import_step(path).volume) < 1e-5
        mesh = gmsh.model.mesh
        mesh.generate(3)
        mesh.setOrder(2)
        ids, coords, _ = mesh.getNodes()
        xyz = np.zeros((len(ids)+1, 3))
        xyz[ids] = coords.reshape(-1, 3)
        assert list(mesh.getElementTypes(3)) == [11]
        _, nodes = mesh.getElementsByType(11)
        # Gmsh to C3D10 ordering, as in trial.mesh.
        return xyz, nodes.reshape(-1, 10)[:, [0,1,2,3,4,5,6,7,9,8]]
    finally:
        gmsh.finalize()


def check(path, tip=None):
    """Reuse the original inspection and solver; only swap ramp geometry hooks."""
    if tip is None:
        _, cad = trial.inspect(path)
        simulations = [trial.solve(cad, size) for size in SIZES]
    else:
        with patch.object(trial, "bar", lambda t, x, y: shape(t, tip, x, y)):
            _, cad = trial.inspect(path)
        with tempfile.TemporaryDirectory() as tmp:
            boom = next(p for p in b.import_step(path).children if p.label == "Boom")
            solid = Path(tmp)/"boom.step"
            assert b.export_step(boom, solid)
            with patch.object(trial, "mesh", lambda cad, size: ramp_mesh(solid, tip, size)):
                simulations = [trial.solve(cad, size) for size in SIZES]
    assert cad["cad_pass"] and cad["repo"]["no_interference"]["measured"] == 0
    assert np.allclose(cad["bore_xy_mm"], [148, 0], rtol=0, atol=1e-7)
    cad["overlap_mm3"] = cad.pop("repo")["no_interference"]["measured"]
    cad["root_mm"] = cad.pop("t_mm")
    cad["pad_mm"] = tip if tip is not None else cad["root_mm"]
    return dict(**cad, fea=simulations)


def screen(grid, baseline):
    """Rank by exact nominal mass; screen by calibrated unit-load bending."""
    # Point resultant at seat centroid. Tip compliance proportional to
    # integral (148-x)(160-x)/t(x)^3 dx, neglecting shear and bore.
    x = np.arange(.25, 148, .5)
    w = (148-x)*(160-x)
    ref = baseline["fea"][-1]["max_U_mm"] * baseline["root_mm"]**3 / w.sum()
    ranked = []
    for root, tip in grid:
        t = root + (tip-root)*np.minimum(x/136, 1)
        mass = .0027*(30*68*(root+tip) + baseline["seat_mm2"]*tip)
        u = float(ref*np.sum(w/t**3))
        if mass < baseline["mass_g"] and u <= .16:
            ranked.append((mass, root, tip, u))
    return sorted(ranked)


def search(name, grid, baseline, head):
    start = time.perf_counter()
    ranked = screen(grid, baseline)
    attempts = []
    for mass, root, tip, u in ranked:
        boom = shape(root, tip, 148, 0).solid()
        boom.label = "Boom"
        path = HERE/f"{name}.step"
        assert b.export_step(b.Compound(children=[boom, head], label="OpticalStation"),
                             path, timestamp="2026-01-01T00:00:00")
        result = check(path, tip if root != tip else None)
        assert abs(result["mass_g"] - mass) < 1e-6 and abs(result["root_mm"] - root) < 1e-6
        if all(case["service_pass"] for case in result["fea"]):
            return dict(**result, saved_g=baseline["mass_g"]-result["mass_g"],
                        screened=len(grid), shortlisted=len(ranked), estimated_U_mm=u,
                        rejected=attempts, search_s=time.perf_counter()-start)
        attempts.append(dict(root_mm=root, pad_mm=tip, estimated_U_mm=u,
                             mass_g=mass, fea=result["fea"]))
    raise RuntimeError(f"No passing {name} candidate")


def main():
    """Recheck the previous release, then search two distinct design spaces."""
    if not __debug__:
        raise RuntimeError("Run without -O: verification needs assertions")
    start = time.perf_counter()
    baseline = check(HERE.parent/"final.step")
    assert all(case["service_pass"] for case in baseline["fea"])
    head = next(p for p in b.import_step(HERE.parent/"incoming.step").children
                if p.label == "OpticalHead")
    bars = [(i/10, i/10) for i in range(60, 141)]
    ramps = [(i/10, j/10) for i in range(61, 141) for j in range(60, i)]
    uniform = search("uniform", bars, baseline, head)
    tapered = search("tapered", ramps, baseline, head)
    assert tapered["mass_g"] < uniform["mass_g"]
    report = dict(baseline=baseline, uniform=uniform, tapered=tapered,
                  elapsed_s=time.perf_counter()-start)
    (HERE/"result.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n",
                                    encoding="utf8")


if __name__ == "__main__":
    main()
