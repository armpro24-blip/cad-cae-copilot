"""Shared mechanics for the three frozen blind-suite replays."""
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(ROOT / "aieng/src"), str(ROOT / "aieng-ui/backend")]
PEAK = "max_displacement"


def single_thread(*extra):
    """Apply the trial's thread limits before importing CAD and simulation libraries."""
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "CCX_NPROC_RESULTS", *extra):
        os.environ[key] = "1"


def require_empty():
    """Never replace trial outputs or run with verification checks disabled."""
    if not __debug__ or any(os.path.lexists(p) for p in ("baseline.step", "final.step", "result.json")):
        raise SystemExit("Use an empty working directory with assertions enabled")


def plane_load(mesh, row, kind, axis, end, tol, force, area):
    """Measure both end faces and distribute a uniform Z load on the far face."""
    from aieng.simulation import surface_loads as sl

    nodes, tets, _ = sl.parse_mesh(mesh.read_text())
    assert len(tets) == row["element_count"] and all(t == kind for _, t, _ in tets)
    surface = sl.free_facets(tets)
    fixed = [i for i, p in nodes.items() if abs(p[axis]) < tol]
    tip = [i for i, p in nodes.items() if abs(p[axis] - end) < tol]
    loaded = sl.facets_within(surface, tip)
    areas = [sl.surface_area(f, nodes) for f in (sl.facets_within(surface, fixed), loaded)]
    assert fixed and math.isclose(areas[1], area)
    forces = {i: force * w for i, w in sl.consistent_weights(loaded, nodes).items()}
    assert math.isclose(sum(forces.values()), force)
    row["force_z_N"] = sum(forces.values())
    return nodes, tets, fixed, forces, areas


def replay(prepare, deck, *, order, baseline, final, cap, limit):
    """Screen the baseline once, then refine only the final displacement."""
    from app import simulation_runner as sim
    from app.adaptive_convergence import assess, refinement_skip
    from aieng.converters.sizing_sweep import extract_static_metrics

    if sys.argv[1:] != ["--solve"]:
        raise SystemExit("Expected --solve in an empty working directory")
    report = prepare()
    summary = report["summary"]
    issues = report.setdefault("issues", [])
    previous = {}

    def solve(name, size):
        row = dict(part=name, mesh_size_mm=size, solver_executed=False, status="mesh_failed")
        report["iterations"].append(row)
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            quality = {}
            mesh = sim._mesh_with_gmsh(Path(name + ".step").resolve(), work, size,
                                       element_order=order, quality_out=quality)
            row.update(quality)
            count = quality["element_count"]
            skip = refinement_skip(count, previous.get(name), cap)
            if skip:
                row.update(skip)
                return row
            if count <= 0 or quality["inverted_element_count"] or quality["min_scaled_jacobian"] <= 0:
                raise ValueError("Invalid tetrahedral mesh")
            assert summary["solves"] < 5
            inp = work / "job.inp"
            inp.write_text(deck(mesh, row), encoding="ascii")
            row.update(solver_executed=True, status="solver_failed")
            summary["solves"] += 1
            code, log, frd = sim._run_calculix(inp, work)
            row.update(exit_code=code, solver_warnings=log.upper().count("*WARNING"))
            if code or not frd or sim._solver_log_error_line(log):
                raise RuntimeError(f"CalculiX failure {code}: {log[-500:]}")
            data = sim._extract_metrics(frd)
            peak = extract_static_metrics(data)[PEAK]
            if peak is None or not math.isfinite(peak) or peak <= 0:
                raise ValueError("Missing or invalid displacement")
            row.update(status="success", metrics={PEAK: peak}, warnings=data.get("warnings", []))
            previous[name] = count
            summary[name + "_mm"] = peak
        return row

    try:
        if summary["cnc"] != "clear":
            issues.append("Cutter access unconfirmed")
            return
        if solve("baseline", baseline)["status"] != "success":
            issues.append("Baseline unavailable")
            return
        check = assess(solve("final", final), lambda h: solve("final", h),
                       limits={PEAK: limit}, max_elements=cap, max_extra_solves=3)
        report["convergence"] = check
        summary["verified"] = check["verified"]
        if not check["verified"]:
            issues.append(check["reason"])
    except Exception as exc:
        issues.append(type(exc).__name__)
        raise
    finally:
        save(report)


def save(report):
    """Record the replay, including failed attempts."""
    Path("result.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n",
                                   encoding="utf-8")
    print(report["summary"])
