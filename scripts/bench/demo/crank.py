"""Run the work shown in the crank film and keep what the tools returned.

    python scripts/bench/demo/crank.py WORK_DIR

Claude chose the calls. The script repeats them without an agent. WORK_DIR must not exist yet.
"""
import json
import sys
import zipfile
from pathlib import Path

from record import Recorder

from build123d import (Axis, BuildPart, BuildSketch, Circle, Hole, Locations, Polygon, export_step,
                       extrude, fillet, import_step)

LENGTH, THICKNESS = 170.0, 14.0
YIELD_MPA, GRAMS_PER_MM3 = 276, 2.7e-3
IMPORT = """from build123d import *
result = import_step({step!r})
result.label = "crank"
"""
SLOT = """from build123d import *
SLOT_LENGTH = 104.0
SLOT_WIDTH = 13.0
with BuildPart() as cut:
    add(previous_result)
    with BuildSketch(Plane.XY):
        with Locations((91, 0)):
            SlotOverall(SLOT_LENGTH, SLOT_WIDTH)
    extrude(amount=20, both=True, mode=Mode.SUBTRACT)
result = cut.part
result.label = "crank"
"""
HOLLOW = """from build123d import *
CAVITY_LENGTH = 108.0
CAVITY_WIDTH = 20.0
CAVITY_HEIGHT = 9.0
CAVITY_RADIUS = 3.0
with BuildPart() as cavity:
    with BuildSketch(Plane.XY.offset((14 - CAVITY_HEIGHT) / 2)):
        with Locations((91, 0)):
            SlotOverall(CAVITY_LENGTH, CAVITY_WIDTH)
    extrude(amount=CAVITY_HEIGHT)
    fillet(cavity.faces().filter_by(Axis.Z).edges(), CAVITY_RADIUS)
result = previous_result - cavity.part
result.label = "crank"
"""


def crank() -> object:
    """The part the engineer receives: 170 mm between the axle and the pedal."""
    with BuildPart() as part:
        with BuildSketch():
            Circle(23)
            with Locations((LENGTH, 0)):
                Circle(16)
            Polygon((0, 17.5), (LENGTH, 12.5), (LENGTH, -12.5), (0, -17.5), align=None)
        extrude(amount=THICKNESS)
        fillet(part.edges().filter_by(Axis.Z), 9)
        fillet([e for side in (0, -1) for e in part.faces().sort_by(Axis.Z)[side].edges()], 2.5)
        with Locations((0, 0, THICKNESS)):
            Hole(12)
        with Locations((LENGTH, 0, THICKNESS)):
            Hole(7)
    return part.part


def main(work: Path) -> None:
    work.mkdir(parents=True)
    step = work / "crank.step"
    export_step(crank(), str(step))
    r = Recorder(work)
    project = r.call("aieng.create_project", name="Crank arm")["id"]
    r.call("cad.execute_build123d", project_id=project, code=IMPORT.format(step=step.as_posix()))
    # The rider pushes on the middle of the pedal, 50 mm outside the arm.
    r.call("cae.setup_static", project_id=project, material="Al6061-T6", fix="largest hole",
           load={"at": "smallest hole", "force_n": 1500, "direction": "-Y", "point_mm": [LENGTH, 0, THICKNESS + 50]})
    before = r.call("cad.list_snapshots", project_id=project)["snapshots"][0]["snapshot_id"]
    facts = {"yield_mpa": YIELD_MPA, "grams": {}, "runs": {}}

    def keep(name: str, *sizes: float) -> None:
        for size in sizes:
            out = r.call("cae.run_simulation_pipeline", project_id=project, mesh_size_mm=size)
            metrics = out["metrics"]["load_case_001"]
            facts["runs"].setdefault(name, []).append({
                "mesh_mm": size, "elements": out["mesh"]["element_count"], "peak": out["stress_peak"],
                "stress_mpa": metrics["max_von_mises_stress"]["value"], "movement_mm": metrics["max_displacement"]["value"]})
        r.keep(project, name, out["run_id"])
        with_step = work / f"{name}.step"
        with zipfile.ZipFile(next((work / "data/projects" / project).glob("*.aieng"))) as package:
            with_step.write_bytes(package.read("geometry/generated.step"))
        facts["grams"][name] = round(import_step(str(with_step)).volume * GRAMS_PER_MM3, 1)
        print(name, facts["grams"][name], "g", facts["runs"].get(name), flush=True)

    keep("original", 3)
    r.call("cad.execute_build123d", project_id=project, code=SLOT, mode="append")
    keep("slot", 3, 2)
    r.call("cad.restore_snapshot", project_id=project, snapshot_id=before, confirm=True)
    r.call("cad.execute_build123d", project_id=project, code=HOLLOW, mode="append")
    keep("hollow", 3, 2)
    facts["calls"] = r.log
    (work / "crank.json").write_text(json.dumps(facts, indent=1, default=str), "utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
