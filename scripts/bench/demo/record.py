"""Run the work shown in demo/index.html and keep what the tools returned.

    python scripts/bench/demo/record.py WORK_DIR

Each entry pairs a sentence with the tool calls an AI agent chose for it. The numbers in
recording.json come from the tool responses. Needs the CAD extras and CalculiX.
"""
import json
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "aieng-ui/backend"), str(ROOT / "aieng/src")]

from app import runtime  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

BRACKET = """from build123d import *
LENGTH = 120.0
WIDTH = 80.0
HEIGHT = 80.0
BASE_THICKNESS = 8.0
WALL_THICKNESS = 8.0
HOLE_DIAMETER = 9.0
with BuildPart() as part:
    Box(LENGTH, WIDTH, BASE_THICKNESS, align=(Align.MIN, Align.CENTER, Align.MIN))
    Box(WALL_THICKNESS, WIDTH, HEIGHT, align=(Align.MIN, Align.CENTER, Align.MIN))
    with Locations(*[(x, y, BASE_THICKNESS) for x in (40, 105) for y in (-28, 28)]):
        Hole(HOLE_DIAMETER / 2)
result = part.part
result.label = "bracket"
"""
RIB = """from build123d import *
RIB_THICKNESS = 8.0
with BuildPart() as grown:
    add(previous_result)
    with BuildSketch(Plane.XZ):
        Polygon((WALL_THICKNESS, BASE_THICKNESS), (70, BASE_THICKNESS), (WALL_THICKNESS, 65), align=None)
    extrude(amount=RIB_THICKNESS / 2, both=True)
result = grown.part
result.label = "bracket"
"""
BEAM = """from build123d import *
THICKNESS = 10.0
result = Box(100, 20, THICKNESS, align=(Align.MIN, Align.CENTER, Align.MIN))
result.label = "beam"
"""


class Recorder:
    def __init__(self, work: Path) -> None:
        self.work, self.log = work, []
        create_app(Settings(platform_root=work, workspace_root=ROOT, data_root=work / "data",
                            aieng_root=ROOT / "aieng", sample_step=work / "none.step"))

    def call(self, tool: str, **given):
        start = time.perf_counter()
        out = runtime.invoke_tool(tool, given)
        seconds = round(time.perf_counter() - start, 1)
        if out.get("status") in ("error", "needs_user_input", "failed"):
            raise SystemExit(f"{tool}: {json.dumps(out, indent=1)[:3000]}")
        shown = {k: v for k, v in given.items() if k not in ("project_id", "code")}
        self.log.append({"tool": tool, "input": shown, "seconds": seconds})
        print(f"{seconds:6.1f} s  {tool}  {shown}", flush=True)
        return out

    def keep(self, project: str, name: str, run: str | None = None) -> None:
        """Copy the current preview mesh, and one run's deck and result, for render.py."""
        with zipfile.ZipFile(next((self.work / "data/projects" / project).glob("*.aieng"))) as zf:
            members = {f"{name}.stl": "geometry/preview.stl"}
            if run:
                members |= {f"{name}.inp": f"simulation/runs/{run}/solver_input.inp",
                            f"{name}.frd": f"simulation/runs/{run}/outputs/result.frd"}
            for target, member in members.items():
                (self.work / target).write_bytes(zf.read(member))

    def edit(self, project: str, constant: str, value: float):
        rows = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": project})["parameters"]
        row = next(r for r in rows if r["cad_parameter_name"] == constant)
        return self.call("cad.edit_parameter", project_id=project, featureId=row["featureId"],
                         parameterName=row["parameterName"], newValue=value, confirmScopeRisk=True)


def displacement(out: dict) -> float:
    return out["metrics"]["load_case_001"]["max_displacement"]["value"]


def operations(r: Recorder) -> tuple[str, list[dict]]:
    """One sentence, one operation: five edits to the same bracket."""
    project = r.call("aieng.create_project", name="Bracket")["id"]
    r.log.clear()
    steps = []

    def say(sentence: str, act, done: str) -> None:
        act()
        steps.append({"say": sentence, "done": done, "calls": list(r.log)})
        r.log.clear()
        r.keep(project, f"operation-{len(steps)}")

    say("Make an L-bracket, 120 × 80 × 80 mm, 8 mm thick, with four 9 mm holes.",
        lambda: r.call("cad.execute_build123d", project_id=project, code=BRACKET), "New part")
    say("Make the base 12 mm thick.", lambda: r.edit(project, "BASE_THICKNESS", 12), "Base 8 → 12 mm")
    say("Open the holes up to 11 mm.", lambda: r.edit(project, "HOLE_DIAMETER", 11), "4 holes, Ø 9 → 11 mm")
    say("Add a rib in the corner.",
        lambda: r.call("cad.execute_build123d", project_id=project, code=RIB, mode="append"), "Rib, 8 mm thick")
    say("Bolt it down and pull the top edge back with 800 N.", lambda: r.call(
        "cae.setup_static", project_id=project, material="Al6061-T6", fix="bolt holes",
        load={"at": "outermost top", "force_n": 800, "direction": "-X"}), "4 holes fixed, 800 N applied")
    return project, steps


def workflow(r: Recorder, project: str) -> dict:
    """One sentence, a whole job: check, change, check again, confirm on a finer mesh, report."""
    limit = 0.08
    r.call("cae.author_load_case", project_id=project, name="pull", material="Al6061-T6", fix="bolt holes",
           load={"at": "outermost top", "force_n": 800, "direction": "-X"},
           acceptance={"max_displacement_mm": limit})
    r.call("cae.apply_load_case", project_id=project, name="pull")
    first = r.call("cae.run_simulation_pipeline", project_id=project, mesh_size_mm=4)
    r.keep(project, "first", first["run_id"])
    r.edit(project, "WALL_THICKNESS", 12)
    second = r.call("cae.run_simulation_pipeline", project_id=project)
    finer = r.call("cae.run_simulation_pipeline", project_id=project, mesh_size_mm=3)
    r.keep(project, "second", finer["run_id"])
    report = r.call("report.generate", project_id=project)
    (r.work / "report.html").write_bytes(Path(report["report_path"]).read_bytes())
    calls = list(r.log)
    r.log.clear()
    return {"say": "It may move 0.08 mm at most. Check it, fix it if it fails, and write the report.",
            "limit_mm": limit, "calls": calls,
            "runs": [{"wall_mm": wall, "displacement_mm": displacement(out), "elements": out["mesh"]["element_count"],
                      "mesh_mm": out["mesh"]["target_size_mm"], "verdict": out.get("acceptance_verdict"),
                      "force_balance": out["force_balance"]["status"]}
                     for wall, out in ((8, first), (12, second), (12, finer))]}


def margin(r: Recorder) -> dict:
    """The lightest beam that passes, then the same beam under a slightly different load."""
    project = r.call("aieng.create_project", name="Beam")["id"]
    r.call("cad.execute_build123d", project_id=project, code=BEAM)
    r.call("cae.setup_static", project_id=project, material="Al6061-T6", fix="left",
           load={"at": "right", "force_n": 100, "direction": "-Z"})
    row = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": project})["parameters"][0]
    sweep = r.call("opt.sizing_sweep", project_id=project, featureId=row["featureId"],
                   parameterName=row["parameterName"], values=[7, 8, 9, 10], objective="min_mass",
                   displacement_limit=0.58, mesh_size_mm=5, density=2700, check_margin=True)
    calls = list(r.log)
    r.log.clear()
    return {"calls": calls, "sweep": sweep}


if __name__ == "__main__":
    work = Path(sys.argv[1])
    work.mkdir(parents=True)
    recorder = Recorder(work)
    bracket, edits = operations(recorder)
    recording = {"operations": edits, "workflow": workflow(recorder, bracket), "margin": margin(recorder)}
    (work / "recording.json").write_text(json.dumps(recording, indent=1, ensure_ascii=False), "utf-8")
