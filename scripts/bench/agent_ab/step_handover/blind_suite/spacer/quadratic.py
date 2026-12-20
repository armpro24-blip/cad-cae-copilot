"""From an empty directory: conda run -n aieng311 python -B <path>/quadratic.py --solve."""
import hashlib
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

STEP = Path(__file__).resolve().with_name("final.step")
sys.path.insert(0, str(STEP.parent.parent))
import common

common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
from build123d import export_stl, import_step
from app import simulation_runner as sim
from app.adaptive_convergence import assess, refinement_skip
from app.cnc_access import screen_cnc_access
from aieng.converters.sizing_sweep import extract_static_metrics

# Fixed before solving, targeting roughly 1.5x effective spacing ratios.
SIZES = (8, 5, 3.3, 2.1)
CAP = 90000
LIMIT = 0.005


def deck(mesh, row):
    nodes, tets, fixed, forces, areas = common.plane_load(
        mesh, row, "C3D10", axis=2, end=60, tol=1e-7, force=-3500, area=1920)
    assert math.isclose(areas[0], 1920)
    assert all(len(ids) == 10 for _, _, ids in tets)
    loads = {i: f"{f:.13g}" for i, f in forces.items()}
    resultant = math.fsum(map(float, loads.values()))
    assert math.isclose(resultant, -3500)
    row.update(fixed_area_mm2=areas[0], loaded_area_mm2=areas[1], force_z_N=resultant,
               fixed_nodes=len(fixed), loaded_nodes=len(loads), element_type="C3D10")
    return "\n".join([
        "*NODE", *(f"{i},{x},{y},{z}" for i, (x, y, z) in nodes.items()),
        "*ELEMENT,TYPE=C3D10,ELSET=BODY",
        *(",".join(map(str, [i, *ids])) for i, _, ids in tets),
        "*MATERIAL,NAME=AL", "*ELASTIC", "69000.,0.33",
        "*SOLID SECTION,ELSET=BODY,MATERIAL=AL", "*BOUNDARY",
        *(f"{i},1,3" for i in fixed), "*STEP", "*STATIC", "*CLOAD",
        *(f"{i},3,{f}" for i, f in loads.items()), "*NODE FILE", "U", "*END STEP", "",
    ])


def main():
    if sys.argv[1:] != ["--solve"] or not __debug__ or any(Path.cwd().iterdir()):
        raise SystemExit("Use --solve in an empty directory with assertions enabled")
    summary = dict(solves=0, verified=False)
    report = dict(summary=summary, iterations=[], schedule_mm=SIZES, max_elements=CAP,
                  limit_mm=LIMIT, step_sha256=hashlib.sha256(STEP.read_bytes()).hexdigest(),
                  model="Independent final.step only. Linear static Al E=69000 MPa, nu=0.33. "
                        "Fix z=0 XYZ; uniform -3500 N Z on z=60 by consistent face loads.",
                  limitations="Maximum nodal displacement norm only, rounded to 1e-6 mm. "
                              "No stress verification or repeat stock solve.")
    previous = None
    sizes = iter(SIZES)

    def evaluate(_adaptive_request=None):
        nonlocal previous
        size = next(sizes)
        row = dict(mesh_size_mm=size, solver_executed=False, status="mesh_failed")
        report["iterations"].append(row)
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            mesh = sim._mesh_with_gmsh(STEP, work, size, element_order=2, quality_out=row)
            count = row["element_count"]
            if skip := refinement_skip(count, previous, CAP):
                row.update(skip)
                return row
            assert count > 0 and not row["inverted_element_count"] and row["min_scaled_jacobian"] > 0
            inp = work / "job.inp"
            inp.write_text(deck(mesh, row), encoding="ascii")
            assert summary["solves"] < 4
            summary["solves"] += 1
            row.update(solver_executed=True, status="solver_failed")
            code, log, frd = sim._run_calculix(inp, work)
            row.update(exit_code=code, solver_warnings=log.upper().count("*WARNING"))
            if code or not frd or sim._solver_log_error_line(log):
                raise RuntimeError(f"CalculiX failure {code}: {log[-500:]}")
            data = sim._extract_metrics(frd)
            peak = extract_static_metrics(data)[common.PEAK]
            assert peak is not None and math.isfinite(peak) and peak > 0
            row.update(status="success", metrics={common.PEAK: peak}, warnings=data.get("warnings", []))
            previous = count
            summary["final_mm"] = peak
            return row

    try:
        solid = import_step(STEP)
        assert solid.is_valid and len(solid.solids()) == 1
        summary["final_g"] = solid.volume * 0.0027
        with TemporaryDirectory() as tmp:
            stl = Path(tmp) / "screen.stl"
            export_stl(solid, stl)
            report["cnc_screen"] = screen_cnc_access(stl.read_bytes(), {
                "tool_diameter_mm": 6,
                "directions": [[0, 1, 0], [0, -1, 0], [1, 0, 0], [-1, 0, 0],
                               [0, 0, 1], [0, 0, -1]],
            })
        assert report["cnc_screen"]["status"] == "clear"
        check = assess(evaluate(), evaluate, limits={common.PEAK: LIMIT},
                       max_elements=CAP, max_extra_solves=3)
        report["convergence"] = check
        summary["verified"] = check["verified"]
        if check["reason"] == "solve_failed":
            raise RuntimeError("Failed evaluation or fixed mesh schedule exhausted")
    except Exception as exc:
        report["error"] = type(exc).__name__
        raise
    finally:
        with Path("quadratic.json").open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, allow_nan=False)
            out.write("\n")
        print(summary)


if __name__ == "__main__":
    main()
