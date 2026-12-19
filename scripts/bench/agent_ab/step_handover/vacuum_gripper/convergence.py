"""Adaptive displacement check using the recorded 7 mm gripper solution."""
import json
from pathlib import Path
import sys

from app import adaptive_convergence, simulation_runner as sr
import fidelity


def study(package):
    source = json.loads((fidelity.HERE / "fidelity.json").read_text())
    solved = source["solve"]
    size = solved["target_mm"]
    coarse, = [r for r in source["meshes"] if r["target_mm"] == size]
    previous = coarse["tets"]
    initial = dict(solver_executed=True, status="success", mesh_size_mm=size,
                   element_count=previous, metrics={"max_displacement":solved["peak_mm"]})
    attempts = []

    def refine(target):
        nonlocal previous
        result = sr.solve_package_static(package, mesh_size_mm=target,
                                         repair_marginal_tets=True,
                                         refinement_counts=(previous, 90000))
        if result["solver_executed"]:
            previous = result["element_count"]
        attempt = {"requested_mm":target, "status":result["status"],
                   "elements":result.get("element_count"),
                   "metrics":result.get("metrics"), "error":result.get("error")}
        print(attempt, flush=True)
        attempts.append(attempt)
        return result

    report = adaptive_convergence.assess(initial, refine, max_elements=90000, limits={"max_displacement":solved["limit_mm"]})
    report["attempts"] = attempts
    report["baseline"] = "fidelity.json"
    with Path("convergence.json").open("x") as f:
        json.dump(report, f, indent=2, allow_nan=False)
    print(report["reason"], report["metrics"])
    return report


if __name__=="__main__":
    if not __debug__ or sys.argv[1:] != ["--solve"]:
        raise SystemExit("Use python convergence.py --solve from an empty directory with assertions enabled")
    fidelity.verify_package(study=study)
