"""Run with aieng311: python verify.py. Prints JSON; exits nonzero on disagreement."""
import hashlib
import json
import math
import sys
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

import build123d as cad
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

ROOT = Path(__file__).resolve().parents[6]
PLATE = Path(__file__).resolve().parents[1] / "after.step"
sys.path.insert(0, str(ROOT / "aieng-ui/backend"))
from app.cad_generation import diagnose, execute_build123d_code
from app.config import Settings
from app.project_io import default_project, get_project, project_dir, save_project


def build_code(collar_id):
    # Smooth envelopes in mm; omit threads, seals and cups. The flange seats
    # below the carrier; the retaining collar seats on its top face.
    return f"""
from build123d import *
plate = import_step({str(PLATE)!r})
plate.label = 'carrier'
parts = [plate]
for name, x, y, radius, bore, flange in [
    ('hub', 0, 0, 11.8, 7, 20),
    ('SW', -70, -42, 4.8, 2, 9), ('NW', -70, 42, 4.8, 2, 9),
    ('SE', 70, -42, 4.8, 2, 9), ('NE', 70, 42, 4.8, 2, 9),
]:
    stem = Pos(0,0,10)*Cylinder(radius,20) + Pos(0,0,-2)*Cylinder(flange,4)
    stem = (stem - Pos(0,0,8)*Cylinder(bore,26)).moved(Location((x,y,0)))
    stem.label = name + '_stem'
    inner = {collar_id}/2 if name == 'NE' else radius + 0.1
    collar = (Cylinder(flange-1,6) - Cylinder(inner,8)).moved(Location((x,y,15)))
    collar.label = name + '_collar'
    parts.extend([stem, collar])
result = Compound(children=parts)
"""


def intersections(step, names):
    parts = cad.import_step(step).children
    if (len(set(names)) != 11 or [p.label for p in parts] != names
            or any(len(p.solids()) != 1 for p in parts)):
        raise ValueError([p.label for p in parts])
    clashes = {}
    for a, b in combinations(parts, 2):
        common = BRepAlgoAPI_Common(a.wrapped, b.wrapped)
        if not common.IsDone():
            raise RuntimeError((a.label, b.label))
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(common.Shape(), props)
        volume = props.Mass()
        if not math.isfinite(volume) or volume < 0:
            raise ValueError((a.label, b.label, volume))
        if volume > 1e-6:
            clashes[f"{a.label}/{b.label}"] = round(volume, 6)
    return clashes


def run(tmp, settings, pid, collar_id):
    built = execute_build123d_code(settings, pid, {"code": build_code(collar_id), "thumbnail": False})
    if built["status"] != "ok":
        raise RuntimeError(built)
    step = tmp/"assembly.step"
    with ZipFile(project_dir(settings, pid) / get_project(settings, pid)["aieng_file"]) as package:
        step.write_bytes(package.read("geometry/generated.step"))
        topo = json.loads(package.read("geometry/topology_map.json"))
    names = [e["name"] for e in topo["entities"] if e["type"] == "solid" and not e.get("assembly")]
    clashes = intersections(step, names)
    results = {}
    for limit in (None, 10, 55):
        start = perf_counter()
        report = diagnose(settings, pid, {} if limit is None else {"max_brep_interference_pairs": limit})
        if report["status"] != "ok":
            raise RuntimeError(report)
        snapshot = report["snapshot"]
        results[str(limit or "default")] = dict(
            seconds=round(perf_counter()-start, 3), verdict=report["verdict"],
            detected="brep_interference" in report["triggers"], blockers=report["blocking_issues"],
            coverage=snapshot["brep_pair_coverage"], error=snapshot.get("brep_honesty"),
            structural=snapshot["structural"], interference=snapshot["interference"])
    automatic = built["assembly_diagnosis"]
    if (automatic["interference"] != results["default"]["interference"]
            or automatic["verdict"] != results["default"]["verdict"]):
        raise RuntimeError("Build feedback disagrees with independent diagnosis")
    return dict(collar_id_mm=collar_id, parts=names, ocp_common_mm3=clashes,
                automatic=automatic, diagnoses=results)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        tmp = Path(folder)
        settings = Settings(platform_root=tmp/"platform", workspace_root=tmp/"workspace",
                            data_root=tmp/"data", aieng_root=ROOT/"aieng", sample_step=PLATE)
        pid = save_project(settings, default_project("Gripper"))["id"]
        # Shrink one bore without changing the solid bounds.
        cases = [run(tmp, settings, pid, diameter) for diameter in (9.8, 9.0)]
    print(json.dumps(dict(plate_sha256=hashlib.sha256(PLATE.read_bytes()).hexdigest(), cases=cases), indent=2))
    expected = {"NE_stem/NE_collar": round(math.pi*(4.8**2-4.5**2)*6, 6)}
    revised = cases[1]["automatic"]["brep_pair_coverage"]
    if not (0 < revised["fresh_pairs"] < revised["exact_pairs"]
            and revised["fresh_pairs"] + revised["reused_pairs"] == revised["exact_pairs"]):
        sys.exit(f"Expected partial reuse after changing one bore: {revised}")
    for case, truth in zip(cases, [{}, expected]):
        if case["ocp_common_mm3"] != truth:
            sys.exit("OCP results differ from the annular overlap calculation")
        for limit, d in case["diagnoses"].items():
            evidence = d["interference"]
            complete = limit != "10"
            expected_status = "collision" if truth else ("no_interference" if complete else "incomplete")
            if evidence["status"] != expected_status or evidence["complete"] != complete:
                sys.exit(f"Contradictory assembly evidence: {evidence}")
            if not truth and d["structural"]["fail"]:
                sys.exit(f"Unexpected failure with the larger collar bore: {d}")
            if truth and not any("NE_stem" in b and "NE_collar" in b for b in d["blockers"]):
                sys.exit(f"Missing component labels: {d['blockers']}")
            if not truth and (d["verdict"] == "ready") != complete:
                sys.exit(f"Incorrect clearance verdict: {d}")
            if (d["detected"] != bool(truth) or d["structural"]["unknown"]
                    or (truth and d["verdict"] != "needs_repair")
                    or (complete and (d["error"] or d["coverage"]["capped"]))):
                sys.exit(f"Assembly verification mismatch at {case['collar_id_mm']} mm, limit {limit}")
