"""From an empty temp directory: activate aieng311, then run python -B <path>/run.py --reference

Three separate STEP imports and solves. The two closed boxes sample bending
near perpendicular neutral axes, away from the restraint and loaded end. This is
a load-case regression check on one mesh size, not a convergence study.
"""
import json
import math
import os
from pathlib import Path
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blind_suite"))
import common

WORK = Path.cwd()
SETUP = dict(material="Al6061-T6", fix="-Z", mesh_size_mm=3)
X = dict(at="+Z", force_n=100, direction="+X")
Y = dict(at="+Z", force_n=80, direction="+Y")
LOADS = {"X": X, "Y": Y, "XY": [X, Y]}
BOXES = {
    "east": ([5, -1.5, 8], [6, 1.5, 16]),
    "north": ([-1.5, 5, 8], [1.5, 6, 16]),
}


def prepare():
    common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
    os.environ.update(AIENG_PLATFORM_DATA=str(WORK / "data"), AIENG_BACKEND_URL="",
                      AIENG_RUNTIME_STATE_DIR=str(WORK / "runs"),
                      AIENG_CCX_CMD="conda run -n calculix-env ccx", PYTHONDONTWRITEBYTECODE="1")
    from app.app_factory import create_app
    from app.config import Settings
    from build123d import Align, Box, export_step

    step = WORK / "post.step"
    export_step(Box(12, 12, 48, align=(Align.CENTER, Align.CENTER, Align.MIN)), str(step))
    create_app(Settings(platform_root=WORK / "platform", workspace_root=WORK,
                        data_root=WORK / "data", aieng_root=common.ROOT / "aieng", sample_step=step))
    return dict(step_path=str(step), **SETUP)


def measure(package):
    from app.stress_observation import verified_static_fields
    from aieng.simulation.surface_loads import parse_mesh

    frd = package.with_suffix(".frd")
    with ZipFile(package) as archive:
        saved = json.loads(archive.read("results/computed_metrics.json"))
        case, = saved["load_cases"]
        metrics = case["metrics"]
        peak = metrics["max_von_mises_stress"]["value"]
        prefix = f"simulation/runs/{saved['metrics_source']['run_id']}"
        frd.write_bytes(archive.read(f"{prefix}/outputs/result.frd"))
        deck = archive.read(f"{prefix}/solver_input.inp").decode()
    stress, fields = verified_static_fields(frd, peak, deck)
    coords, elements, _ = parse_mesh(deck)
    disp, = fields["DISP"]
    axes = [disp["components"].index(c) for c in ("D1", "D2", "D3")]
    magnitude = {i: math.hypot(*(row[k] for k in axes)) for i, row in disp["node_data"].items()}
    assert coords.keys() == stress.keys() == magnitude.keys()
    assert round(max(magnitude.values()), 6) == metrics["max_displacement"]["value"]
    regions = {}
    for name, (low, high) in BOXES.items():
        nodes = [i for i, point in coords.items()
                 if all(a <= v <= b for a, v, b in zip(low, point, high, strict=True))]
        regions[name] = dict(nodes=len(nodes), peak_mpa=round(max(stress[i] for i in nodes), 4),
                             displacement_mm=round(max(magnitude[i] for i in nodes), 6))
    return dict(elements=len(elements), peak_mpa=peak,
                displacement_mm=metrics["max_displacement"]["value"], regions=regions)


def main():
    if not __debug__ or any(WORK.iterdir()) or sys.argv[1:] != ["--reference"]:
        raise SystemExit("Use --reference in an empty directory with assertions enabled")
    args = prepare()
    from app import runtime

    rows = {}
    for name, load in LOADS.items():
        result = runtime.invoke_tool("cae.analyze_step", dict(**args, load=load))
        assert result["status"] == "ok", result
        assert result["solver_execution_performed"]
        package, = (WORK / "data/projects" / result["project_id"]).rglob("*.aieng")
        rows[name] = measure(package)
        print(name, rows[name], flush=True)

    save(rows)


def save(rows):
    import gmsh

    for box, expected in (("east", "X"), ("north", "Y")):
        independent = {k: rows[k]["regions"][box]["peak_mpa"] for k in ("X", "Y")}
        assert independent[expected] > min(independent.values())
    assert rows["XY"]["displacement_mm"] > max(rows[k]["displacement_mm"] for k in ("X", "Y"))
    evidence = dict(gmsh=gmsh.__version__, setup=SETUP, loads=LOADS, boxes_mm=BOXES, reference=rows)
    with Path("reference.json").open("x", encoding="utf-8") as out:
        json.dump(evidence, out, indent=2, allow_nan=False)
        out.write("\n")


if __name__ == "__main__":
    main()
