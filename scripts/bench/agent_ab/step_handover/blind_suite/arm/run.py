"""Run from an empty temp directory: conda run -n aieng311 python -B /path/to/run.py --solve"""
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common

common.single_thread("CCX_NPROC_STIFFNESS", "NUMBER_OF_CPUS")
import build123d as cad
from app.cnc_access import screen_cnc_access


def geometry(summary, work):
    stock = cad.Pos(60, 0, 0) * cad.Box(120, 36, 18)
    cut = cad.extrude(cad.Pos(60, 0, -10) * cad.SlotOverall(98, 20), amount=20)
    for name, part in (("baseline", stock), ("final", stock - cut)):
        step = Path(name + ".step")
        cad.export_step(part, step)
        solid = cad.import_step(step)
        assert solid.is_valid and len(solid.solids()) == 1
        assert math.isclose((solid & stock).volume, solid.volume)
        for x in (5, 115):
            end = cad.Pos(x, 0, 0) * cad.Box(10, 36, 18)
            assert math.isclose((end & solid).volume, end.volume)
        summary[name + "_g"] = solid.volume * 0.0027
    assert summary["final_g"] <= 0.8 * summary["baseline_g"]
    stl = work / "arm.stl"
    cad.export_stl(solid, stl, tolerance=0.02, angular_tolerance=0.15)
    return screen_cnc_access(stl.read_bytes(), {
        "tool_diameter_mm": 6,
        "directions": [[0, 0, 1], [0, 0, -1], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0]],
    })


def deck(mesh, row):
    nodes, tets, fixed, forces, areas = common.plane_load(
        mesh, row, "C3D10", axis=0, end=120, tol=1e-6, force=-80, area=648)
    assert math.isclose(areas[0], 648)
    row["end_areas_mm2"] = areas
    lines = ["*NODE", *(f"{i},{x},{y},{z}" for i, (x, y, z) in nodes.items()),
             "*ELEMENT,TYPE=C3D10,ELSET=ARM",
             *(",".join(map(str, [i, *ids])) for i, _, ids in tets),
             "*MATERIAL,NAME=AL", "*ELASTIC", "69000.,0.33", "*DENSITY", "2.7E-9",
             "*SOLID SECTION,ELSET=ARM,MATERIAL=AL", "*BOUNDARY",
             *(f"{i},1,3" for i in fixed), "*STEP", "*STATIC", "*CLOAD",
             *(f"{i},3,{f:.13g}" for i, f in forces.items()),
             "*NODE FILE", "U", "*END STEP"]
    return "\n".join(lines) + "\n"


def prepare():
    """Write both STEP files and screen the final design without solving."""
    common.require_empty()
    summary = dict(baseline_g=None, final_g=None, baseline_mm=None, final_mm=None,
                   solves=0, cnc="unknown", verified=False)
    report = dict(summary=summary, iterations=[], issues=[],
                  design="Centered 98 x 20 mm through slot from +Z, R10 ends, 11 mm solid ends. "
                         "Two 8 mm rails keep full bending depth. No bores specified.",
                  analysis="Gmsh C3D10, CalculiX linear static. Al 69000 MPa, nu 0.33, 2700 kg/m3. "
                           "Fixed x=0; consistent uniform -80 N Z over x=120. "
                           "Single baseline grid; refine final only for peak displacement.")
    try:
        with TemporaryDirectory() as folder:
            report["screen"] = geometry(summary, Path(folder))
        summary["cnc"] = report["screen"]["status"]
        if summary["cnc"] != "clear":
            report["issues"].append(report["screen"]["reason"])
    except Exception as exc:
        report["issues"].append(type(exc).__name__)
        common.save(report)
        raise
    return report


def main():
    common.replay(prepare, deck, order=2, baseline=7, final=7, cap=90000, limit=0.10)


if __name__ == "__main__":
    main()
