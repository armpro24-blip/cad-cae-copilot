"""From an empty directory: conda run -n aieng311 python -B <path>/run.py --solve."""
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common

common.single_thread()
from build123d import Box, Pos, export_step, export_stl, import_step
from app import simulation_runner as sim
from app.cnc_access import screen_cnc_access


def geometry(summary):
    stock = Pos(0, 0, 30) * Box(48, 40, 60)
    final = stock
    for side in (-1, 1):
        final = final - Pos(0, side * 18, 30) * Box(50, 7, 48)
    for name, part in (("baseline", stock), ("final", final)):
        path = Path(name + ".step")
        export_step(part, path)
        solid = import_step(path)
        assert solid.is_valid and len(solid.solids()) == 1
        assert math.isclose(solid.volume, part.volume)
        summary[name + "_g"] = solid.volume * 0.0027
    assert summary["final_g"] <= 0.8 * summary["baseline_g"]
    with TemporaryDirectory() as tmp:
        stl = Path(tmp) / "screen.stl"
        export_stl(solid, stl)
        return screen_cnc_access(stl.read_bytes(), {
            "tool_diameter_mm": 6,
            "directions": [[0, 1, 0], [0, -1, 0], [1, 0, 0], [-1, 0, 0],
                           [0, 0, 1], [0, 0, -1]],
        })


def deck(mesh, row):
    _, _, fixed, forces, _ = common.plane_load(
        mesh, row, "C3D4", axis=2, end=60, tol=1e-7, force=-3500, area=1920)
    row.update(fixed_nodes=len(fixed), loaded_nodes=len(forces))
    nodes, ((kind, elements),) = sim._filter_mesh_to_solid(mesh.read_text())
    assert kind == "C3D4" and len(elements) == row["element_count"]
    return "\n".join([
        "*NODE", *nodes, "*ELEMENT, TYPE=C3D4, ELSET=BODY", *elements,
        "*MATERIAL, NAME=AL", "*ELASTIC", "69000.,0.33",
        "*SOLID SECTION, ELSET=BODY, MATERIAL=AL",
        "*NSET,NSET=BASE", *map(str, fixed), "*BOUNDARY", "BASE,1,3",
        "*STEP", "*STATIC", "*CLOAD",
        *(f"{i},3,{f:.12g}" for i, f in forces.items()),
        "*NODE FILE", "U", "*END STEP", "",
    ])


def prepare():
    """Write both STEP files and screen the final design without solving."""
    common.require_empty()
    summary = dict(solves=0, verified=False, baseline_mm=None, final_mm=None)
    cnc = geometry(summary)
    summary["cnc"] = cnc["status"]
    report = {
        "summary": summary, "cnc_screen": cnc, "iterations": [],
        "design": "48 x 40 x 60 mm stock; no bores specified. Two opposed full-width "
                  "open slots from +/-Y, 5.5 mm deep at z=6..54. Flat D6 end mill, "
                  "overrun in X, flip once. Symmetric compression path, short overhangs.",
        "model": "Static linear elastic Al 69000 MPa, nu 0.33, mass density 2700 kg/m3. "
                 "Fix z=0 XYZ; -3500 N uniform on z=60 by consistent triangle area loads. "
                 "Project Gmsh/CalculiX C3D4 and nodal FRD displacement norm (mm).",
        "limitations": "Single baseline mesh. Linear tets can underpredict motion; "
                       "adaptive check only on final displacement, not local stresses. "
                       "Displacement-only output; project rounds to 0.000001 mm.",
    }
    return report


def main():
    common.replay(prepare, deck, order=1, baseline=6, final=11, cap=90000, limit=0.005)


if __name__ == "__main__":
    main()
