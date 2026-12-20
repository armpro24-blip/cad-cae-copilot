"""In an empty temp directory: conda run -n aieng311 python -B PATH/TO/run.py --solve."""
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common

common.single_thread("CCX_NPROC_EQUATION_SOLVER", "NUMBER_OF_CPUS")
import cadquery as cq
from app import simulation_runner as sim
from app.cnc_access import screen_cnc_access

BORES = {"FIX": (14, -10), "PULL": (82, 10)}
OUTLINE = [(3, -25), (93, -11), (93, 25), (3, 11)]
MAT = dict(youngs_modulus_mpa=69000, poisson_ratio=0.33, density_kg_m3=2700)
SETUP = dict(material_name="Al", materials={"Al": MAT},
             boundary_conditions=[dict(target_feature="FIX", type="fixed")],
             loads=[dict(target_feature="PULL", value_n=900, direction=[1, 0, 0])])
MAPPING = {"mappings": [dict(cae_target_id=k, cae_entity=k) for k in BORES]}


def geometry(name, profile):
    blank = cq.Workplane("XY").polyline(profile).close().extrude(10)
    holes = cq.Workplane("XY").pushPoints(list(BORES.values())).circle(5).extrude(10)
    part = blank.cut(holes)
    path = name + ".step"
    cq.exporters.export(part, path)
    shape = cq.importers.importStep(path).val()
    if not shape.isValid() or len(shape.Solids()) != 1:
        raise ValueError("Invalid STEP solid")
    area = 96 * 52 if name == "baseline" else 90 * 36
    if not math.isclose(shape.Volume(), (area - 50 * math.pi) * 10):
        raise ValueError("Unexpected STEP volume")
    return shape


def deck(mesh, record):
    nodes = sim._parse_inp_nodes(mesh)
    sets = {k: [i for i, (x, y, z) in nodes.items()
                if abs(math.hypot(x - u, y - v) - 5) < 1e-5]
            for k, (u, v) in BORES.items()}
    text, fixed, loaded = sim._build_calculix_deck(mesh.read_text(), SETUP, sets, MAPPING)
    if (fixed, loaded) != (1, 1):
        raise ValueError("Missing wall bindings")
    forces = text.split("*CLOAD\n")[1].split("*")[0].splitlines()
    total = sum(float(line.split(",")[2]) for line in forces)
    if not math.isclose(total, 900, rel_tol=1e-6):
        raise ValueError("Inconsistent resultant")
    record.update(wall_nodes={k: len(ids) for k, ids in sets.items()}, resultant_x_N=total)
    return text


def prepare():
    """Write both STEP files and screen the final design without solving."""
    common.require_empty()
    base = geometry("baseline", [(0, -26), (96, -26), (96, 26), (0, 26)])
    final = geometry("final", OUTLINE)
    with TemporaryDirectory() as tmp:
        stl = Path(tmp) / "link.stl"
        final.exportStl(str(stl), angularTolerance=0.15, parallel=False)
        screen = screen_cnc_access(stl.read_bytes(), dict(
            tool_diameter_mm=6, directions=[[0, 0, 1], [0, 0, -1]]))
    summary = dict(baseline_g=base.Volume()*0.0027, final_g=final.Volume()*0.0027,
                   baseline_mm=None, final_mm=None, solves=0, cnc=screen["status"], verified=False)
    report = dict(summary=summary, iterations=[], screen=screen, setup=SETUP, bore_centers_mm=BORES,
                  outline_mm=OUTLINE, issues=[],
                  design="Full-depth 36 mm vertical breadth for eccentric bending. "
                         "Shear profile toward bores; minimum bore-center to edge 11 mm. "
                         "Two through circles and a convex perimeter; profile last.",
                  method="Gmsh C3D10 / CalculiX static. Radius 5 wall nodes; facet-consistent "
                         "force. Baseline screening only. Stop at adaptive verification or budget.")
    return report


def main():
    common.replay(prepare, deck, order=2, baseline=6, final=6, cap=55000, limit=0.04)


if __name__ == "__main__":
    main()
