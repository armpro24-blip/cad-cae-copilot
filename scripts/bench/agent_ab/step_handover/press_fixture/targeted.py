"""Local sensitivity study, plan D-20261221-142504-3b7cf7967228b403.

Run like convergence.py. Exit 0 means local stability only; 2 unresolved.
"""
import hashlib
import itertools
import json
import sys
import time

import numpy as np

import convergence as c

BASE = 4.
CORE = 5.
# Mesh-only preflight revision D-20261221-142615-dd76d12d927f1e4b:
# 2 mm failed the core reduction gate, .65 mm failed the Jacobian gate.
TARGETS = (1.65, 1.15, .85)
TOLERANCE = {"vm_mpa": .05, "uz_upper_mm": .01}


def centers(seed):
    """Cover both computed peaks and their exact load/geometry symmetries."""
    signs = np.array(list(itertools.product((-1, 1), (-1, 1), (1,))))
    return np.unique(np.vstack([signs*r["peak_mm"] for r in seed]), axis=0)


def local_mesh(sites, target):
    """Change only the background size within compact neighborhoods."""
    def install(field):
        balls = []
        for point in sites:
            ball = field.add("Ball")
            balls.append(ball)
            for axis, value in zip("XYZ", point):
                field.setNumber(ball, axis+"Center", value)
            for name, value in (("Radius", CORE), ("Thickness", 8.),
                                ("VIn", target), ("VOut", BASE)):
                field.setNumber(ball, name, value)
        combined = field.add("Min")
        field.setNumbers(combined, "FieldsList", balls)
        field.setAsBackgroundMesh(combined)

    return c.mesh(BASE, size_field=install)


def resolution(grid, sites):
    """Sample by corner centroid. Overlapping cores counted separately per site."""
    x, tet = grid[:2]
    corners = x[tet[:, :4]]
    mid = corners.mean(axis=1)
    h = np.maximum.reduce([np.linalg.norm(corners[:, i]-corners[:, j], axis=1)
                           for i, j in c.EDGES])
    distances = np.array([np.linalg.norm(mid-s, axis=1) for s in sites])
    exterior = distances.min(axis=0) > 17
    cores = distances <= CORE
    c.require(exterior.any() and cores.any(axis=1).all(), "empty sampling region")
    return dict(elements=len(h), exterior_count=int(exterior.sum()),
                exterior_h_mm=float(np.median(h[exterior])),
                core_counts=cores.sum(axis=1).tolist(),
                core_h_mm=[float(np.median(h[mask])) for mask in cores])


def inspect(base, previous, current):
    """Reject weak local steps, exterior density changes or excessive solve work."""
    c.require(current["elements"] <= 50000, "element budget")
    for key in ("exterior_count", "exterior_h_mm"):
        c.require(.9 <= current[key]/base[key] <= 1.1, "exterior changed: "+key)
    c.require(np.all(np.array(current["core_h_mm"]) <= .85*np.array(previous["core_h_mm"])),
              "insufficient local refinement")


def decision(rows, sites):
    """Test stability of brief outputs, not extrapolated continuum error."""
    latest = rows[-1]
    distance = np.linalg.norm(sites-latest["peak_mm"], axis=1).min()
    out = dict(nearest_site_mm=distance, action="continue")
    if distance > CORE:
        out.update(action="stop", reason="peak outside refined cores")
    elif not all(0 < latest[k] <= limit for k, limit in c.LIMITS.items()):
        out.update(action="stop", reason="invalid response or brief violation")
    elif len(rows) >= 3:
        window = rows[-3:]
        folded = [np.abs(r["peak_mm"]) for r in window]
        drift = max(np.linalg.norm(a-b) for a,b in itertools.combinations(folded, 2))
        out.update(folded_drift_mm=drift, location_ok=bool(drift <= latest["target_mm"]))
        passed = out["location_ok"]
        for key, tol in TOLERANCE.items():
            span = np.ptp([r[key] for r in window])
            relative = span/latest[key]
            guarded = latest[key]+span
            ok = bool(relative <= tol and guarded <= c.LIMITS[key])
            out[key] = dict(relative_range=relative, guarded_upper=guarded, ok=ok)
            passed &= ok
        if passed:
            out.update(action="locally stable")
        elif len(rows) == len(TARGETS):
            out.update(action="stop", reason="solve budget")
    return out


def work(rows):
    """Sum assembled C3D10 counts and unconstrained translational DOFs."""
    return dict(elements=sum(r["element_count"] for r in rows),
                free_dofs=sum(3*(r["nodes"]-r["fixed"]) for r in rows))


def study(ccx):
    """Branch from the first two prior rows; later rows only for cost comparison."""
    start = time.perf_counter()
    prior = c.STEP.with_name("convergence_results.json").read_bytes().replace(b"\r\n", b"\n")
    c.require(hashlib.sha256(prior).hexdigest() ==
              "b3d3a4dd04eb2875a218b14abdaab47dd186a6fd0cdfedc0dc62d02377540f63",
              "unexpected seed record")
    record = json.loads(prior)
    c.require(hashlib.sha256(c.STEP.read_bytes()).hexdigest() == record["step_sha256"]
              == c.DIGEST and record["gmsh"] == c.gmsh.__version__, "study mismatch")
    global_rows = record["rows"]
    seed = global_rows[:2]
    sites = centers(seed)
    base = previous = resolution(c.mesh(BASE), sites)
    c.require(base["elements"] == seed[-1]["element_count"], "base mismatch")
    rows, trace = [], []
    for target in TARGETS:
        event = dict(target_mm=target)
        trace.append(event)
        try:
            grid = local_mesh(sites, target)
            current = resolution(grid, sites)
            event["resolution"] = current
            inspect(base, previous, current)
            previous = current
            before = time.perf_counter()
            result = c.solve_mesh(ccx, target, grid)
            result["target_mm"] = result.pop("size")
            result["solve_io_seconds"] = time.perf_counter()-before
            rows.append(result)
            event.update(decision(rows, sites))
        except Exception as exc:
            print(f"Unresolved: {exc}", file=sys.stderr)
            event.update(action="stop", reason=str(exc) if isinstance(exc, ValueError)
                         else type(exc).__name__)
        if event["action"] != "continue":
            break
    return dict(step_sha256=c.DIGEST, gmsh=c.gmsh.__version__, sites_mm=sites.tolist(),
                base=base, rows=rows, trace=trace, global_work=work(global_rows),
                seed_work=work(seed), incremental_work=work(rows), branch_work=work(seed+rows),
                incremental_seconds=time.perf_counter()-start,
                locally_stable=trace[-1]["action"] == "locally stable")


if __name__ == "__main__":
    report = study(sys.argv[1])
    print(json.dumps(report, indent=2, allow_nan=False))
    sys.exit(0 if report["locally_stable"] else 2)
