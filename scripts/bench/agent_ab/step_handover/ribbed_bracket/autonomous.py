"""Replay autonomous mesh repair on the ribbed bracket in a fresh directory."""
import hashlib
import json
from pathlib import Path
import sys

import gmsh
import numpy as np

import audit
import judge

HERE = Path(__file__).resolve().parent
ROOT = next(parent for parent in HERE.parents if (parent / "aieng-ui/backend/app").is_dir())
sys.path[:0] = [str(ROOT / "aieng-ui/backend"), str(ROOT / "aieng/src")]
from app import simulation_runner as sr
from app.curved_mesh_repair import repair_curved_tets

BASE = Path("baseline.inp")
NEW = Path("job.inp")
STEP = HERE / "final.step"


def diagnostics(path):
    return sr.compute_mesh_quality(sr._parse_inp_nodes(path), sr._parse_inp_elements(path))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def surface_error(before, after, moved):
    """Sample affected quadratic triangles against their original CAD surfaces."""
    uv = np.array([(i, j) for i in range(101) for j in range(101-i)]) / 100
    a, b = uv.T
    c = 1-a-b
    shape = np.column_stack([a*(2*a-1), b*(2*b-1), c*(2*c-1), 4*a*b, 4*b*c, 4*c*a])
    errors = []
    for _, surface in gmsh.model.getEntities(2):
        _, conn = gmsh.model.mesh.getElementsByType(9, surface)
        faces = conn.reshape(-1, 6)
        for face in faces[np.isin(faces, moved).any(axis=1)]:
            pair = []
            for coords in (before, after):
                samples = shape @ np.array([coords[i] for i in face])
                closest, _ = gmsh.model.getClosestPoint(2, surface, samples.ravel())
                pair.append(float(np.linalg.norm(closest.reshape(-1, 3)-samples, axis=1).max()))
            errors.append(pair)
    judge.require(errors and np.isfinite(errors).all(), "Missing surface comparison")
    return np.max(errors, axis=0).tolist()


def prepare():
    judge.require(not NEW.exists() and not Path("job.dat").exists(), "Use a fresh directory")
    original = diagnostics(BASE)
    judge.require(original["verdict"] == "warning", "Expected a baseline warning")
    ids, points, _, fixed, force = audit.deck(BASE)
    protected = {int(ids[i]) for i in fixed} | set(map(int, ids[np.any(force != 0, axis=1)]))
    old = dict(zip(ids, points))
    report = {"step_sha256": digest(STEP), "gmsh": gmsh.__version__,
              "baseline_findings": original["findings"]}

    def improve():
        mesh = gmsh.model.mesh
        tags, _ = mesh.getElementsByType(11)
        def minima():
            return {key: float(mesh.getElementQualities(tags, key).min())
                    for key in ("minSJ", "minSICN", "minDetJac")}
        report["before"] = minima()
        trial = repair_curved_tets(gmsh, protected)
        report["repair"] = trial
        report["after"] = minima()
        judge.require(trial["moved_node_ids"] and report["after"]["minSJ"] >= 0.1
                      and report["after"]["minSICN"] >= report["before"]["minSICN"]
                      and report["after"]["minDetJac"] > 0, "Unresolved mesh quality")

    gmsh.initialize(readConfigFiles=False)
    try:
        nodes, _, meta = judge.prepare(STEP, Path.cwd(), after_generate=improve)
        moved = report["repair"]["moved_node_ids"]
        judge.require(not protected.intersection(moved), "Modified boundary conditions")
        report["surface_error_mm_before_after"] = surface_error(old, nodes, moved)
    finally:
        gmsh.finalize()
    lines = BASE.read_text().splitlines()
    changed = [i for i, (x, y) in enumerate(zip(lines, NEW.read_text().splitlines(), strict=True))
               if x != y]
    judge.require(all(1 <= i <= len(ids) for i in changed)
                  and {int(ids[i-1]) for i in changed} == set(moved)
                  and np.array_equal(audit.deck(NEW)[0], ids), "Unexpected deck changes")
    updated = diagnostics(NEW)
    judge.require(updated["verdict"] == "ok", "Exported mesh failed diagnostics")
    report.update(nodes=meta["nodes"], elements=meta["C3D10"], verdict=updated["verdict"],
                  input_hashes={p.name: digest(p) for p in (BASE, NEW, Path("baseline.dat"))})
    with Path("prepared.json").open("x") as out:
        json.dump(report, out, indent=2, allow_nan=False)
    print(json.dumps(report, indent=2))


def verify():
    report = json.loads(Path("prepared.json").read_text())
    judge.require(all(digest(Path(k)) == v for k, v in report["input_hashes"].items())
                  and report["step_sha256"] == digest(STEP), "Inputs changed")
    ids, xyz, _, fixed, _ = audit.deck(NEW)
    result = judge.results(Path.cwd(), dict(zip(ids, xyz)), set(ids[list(fixed)]))
    a, x, u, c = audit.audit(BASE, Path("baseline.dat"))
    b, y, v, d = audit.audit(NEW, Path("job.dat"))
    reference = json.loads((HERE / "result.json").read_text())
    stock = json.loads((HERE / "stock.json").read_text())
    judge.require(reference["sha256"] == digest(STEP) and np.isclose(a, reference["peak_mm"], rtol=1e-6, atol=0)
                  and max(a, b) <= 1.25 * stock["peak_mm"], "Reference or design check failed")
    shared = u.keys() & v.keys()
    delta = np.linalg.norm([v[k]-u[k] for k in shared], axis=1)
    report.update(result=result, baseline_peak_mm=a, peak_change_pct=100*(b-a)/a,
                  peak_shift_mm=(y-x).tolist(), limit_mm=1.25*stock["peak_mm"],
                  shared_positions=len(shared), max_vector_delta_mm=float(delta.max()),
                  rms_vector_delta_mm=float(np.sqrt(np.mean(delta**2))),
                  pad_center_delta_mm=(d-c).tolist())
    with Path("autonomous.json").open("x") as out:
        json.dump(report, out, indent=2, allow_nan=False)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    if sys.argv[1:] == ["prepare"]:
        prepare()
    elif sys.argv[1:] == ["verify"]:
        verify()
    else:
        raise SystemExit("Expected prepare or verify")
