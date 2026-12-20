"""Generate and screen the drilled blank and crossed carrier in a new directory."""
import hashlib
import json
import math
from pathlib import Path
import sys

import cadquery as cq

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "aieng-ui/backend/app"))
from cnc_access import screen_cnc_access

bores = [(0, 0, 12, 22)] + [(x, y, 5, 11) for x in (-70, 70) for y in (-42, 42)]


def cylinder(x, y, r):
    return cq.Workplane("XY").center(x, y).circle(r).extrude(12)


def arm(sign):
    angle = sign * math.degrees(math.atan2(42, 70))
    return cq.Workplane("XY").slot2D(2 * math.hypot(70, 42) + 38, 38, angle).extrude(12)


def generate(out):
    out.mkdir()
    blank = cq.Workplane("XY").box(180, 124, 12, centered=(True, True, False))
    for x, y, r, _ in bores:
        blank = blank.cut(cylinder(x, y, r))
    cross = arm(1).union(arm(-1)).edges("|Z").fillet(6)
    result = dict(bores_xy_r_keep_mm=bores, density_kg_m3=2700)
    for name, part in [("before", blank), ("after", cross.intersect(blank))]:
        path = out / (name + ".step")
        part.val().exportStep(str(path))
        body = cq.importers.importStep(str(path)).val()
        assert body.isValid() and len(body.Solids()) == len(body.Shells()) == 1
        assert body.cut(blank.val()).Volume() < 1e-5
        for x, y, r, keep in bores:
            ring = cylinder(x, y, keep).cut(cylinder(x, y, r))
            assert ring.val().cut(body).Volume() < 1e-5
        result[name] = dict(volume_mm3=body.Volume(), mass_g=body.Volume()*0.0027,
                            sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    result["removed_fraction"] = 1 - result["after"]["mass_g"]/result["before"]["mass_g"]
    stl = out / "after.stl"
    body.exportStl(str(stl), tolerance=0.01, angularTolerance=0.18, relative=False)
    result["screen"] = screen_cnc_access(stl.read_bytes(), dict(
        tool_diameter_mm=6, directions=[[0, 0, 1], [0, 0, -1]]))
    report = json.dumps(result, indent=2)
    print(report)
    (out / "geometry.json").write_text(report)
    assert result["screen"]["status"] == "clear"


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
