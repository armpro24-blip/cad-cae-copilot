"""Three global solves on a mapped round notch. Run in an empty temporary directory."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

import run
from app.mesh_convergence_runner import run_mesh_convergence


def main():
    output = Path("strength.json")
    if not __debug__ or output.exists():
        raise SystemExit("Use an empty directory with assertions enabled")
    with TemporaryDirectory() as tmp:
        settings = SimpleNamespace(projects_root=Path(tmp))
        pid, _, package = run.prepare(settings, "round", 6, 1320, strength=True)
        report = run_mesh_convergence(settings, pid, mesh_sizes=[2.9, 1.55, 1.0], auto_local=False)
        with ZipFile(package) as archive:
            saved = json.loads(archive.read(report["artifact_path"]))
        assert saved["region_strength"] == report["region_strength"]
        assert report["solved_count"] == 3
        rows = []
        for grid in report["solves"]:
            root = grid["region_peaks"]["notch"]
            assert root["examined"] and not root["protected"]
            assert root["value_mpa"] == grid["metrics"][run.METRIC]
            rows.append({key: grid[key] for key in ("size", "element_count", "metrics", "region_peaks")})
        evidence = {key: report[key] for key in (
            "stress_diagnosis", "overall_verdict", "verdicts", "region_strength")}
        evidence.update(solves=rows, assumed_yield_mpa=75, required_safety_factor=1.5)
        with output.open("x", encoding="utf-8") as out:
            json.dump(evidence, out, indent=2, allow_nan=False)
            out.write("\n")


if __name__ == "__main__":
    main()
