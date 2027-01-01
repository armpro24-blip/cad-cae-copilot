"""The parts list tells the saw how to cut each bar: profile, length tip to tip, and end angles."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from app import runtime
from app.config import Settings
from app.main import create_app

pytest.importorskip("build123d")

BARS = """
from build123d import *

def cut(body, at, angle, way=1, axis="Y"):
    # Takes away everything beyond X = at, on a plane turned by angle about Y or Z.
    return body - Pos(at, 0, 0) * Rotation(**{axis: angle}) * Pos(way * 500, 0, 0) * Box(1000, 1000, 1000)

def tube(length, wide, high, wall):
    return Box(length, wide, high) - Box(length, wide - 2 * wall, high - 2 * wall)

def bar(name, shape, y, turn=0):
    shape = Pos(0, y, 0) * Rotation(0, 0, turn) * shape
    shape.label = name
    return shape

LONG = 600.0
long = tube(2 * LONG, 60, 40, 4)
framed = cut(cut(long, 200, 45), -200, -45, -1)
slanted = cut(cut(long, 200, 30, 1, "Z"), -200, 30, -1, "Z")
twisted = cut(cut(long, 200, 30, 1, "Z"), -200, 45, -1)
pipe = cut(Rotation(0, 90, 0) * (Cylinder(20, 2 * LONG) - Cylinder(17, 2 * LONG)), 150, 30)
pipe = cut(pipe, -150, 0, -1)
angle = Box(300, 50, 50) - Pos(0, 5, 5) * Box(300, 50, 50)
notched = tube(400, 40, 40, 3) - Pos(200, 0, 20) * Box(60, 60, 30)
drilled = tube(400, 40, 40, 3) - Cylinder(5, 60)
parts = [
    bar("front", framed, 0), bar("back", framed, 200, 90), bar("brace", slanted, 1200, 37), bar("twisted", twisted, 1800),
    bar("pipe", pipe, 2000), bar("angle", angle, 2200), bar("notched", notched, 2400), bar("drilled", drilled, 2600),
    bar("flat", Box(300, 40, 5), 2800), bar("plate", Box(120, 80, 10), 3000),
    bar("flange", Cylinder(50, 12) - Cylinder(20, 12) - PolarLocations(37.5, 4) * Cylinder(4.5, 12), 3200),
]
result = Compound(children=parts)
"""


@pytest.fixture
def workbench(tmp_path: Path):
    create_app(Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "sample.step"))
    yield
    runtime.set_after_write(None)


def _listed(project_id: str, folder: Path) -> dict[str, tuple]:
    wanted = folder / f"cuts {len(list(folder.glob('*.csv')))}.csv"
    listed = runtime.invoke_tool("generate_bom", {"project_id": project_id, "material": "S235", "output_path": str(wanted)})
    assert listed["status"] == "ok", listed
    with wanted.open(encoding="utf-8-sig", newline="") as file:
        return {row["part_name"]: (int(row["quantity"]), row["profile"], row["cut_length_mm"], row["end_angles_off_square"],
                                   row["short_side_mm"]) for row in csv.DictReader(file)}


EXPECTED = {
    # The mitre runs over the 40 mm side, 20 mm longer at each tip than in the middle. One bar lies across the other.
    "front, back": (2, "60 x 40 x 4", "440.0", "45° over 40 / 45° over 40, opposed", "360.0"),
    # Both tips add 30 tan 30° to the 400 mm in the middle. The bar lies at 37 degrees to every axis.
    "brace": (1, "60 x 40 x 4", "434.6", "30° over 60 / 30° over 60, parallel", ""),
    "twisted": (1, "60 x 40 x 4", "437.3", "45° over 40 / 30° over 60, turned 90°, left and right differ", ""),
    "pipe": (1, "Ø40 x 3", "311.5", "30° over 40 / 0°", ""),
    "angle": (1, "50 x 50 profile, 475 mm²", "300.0", "0° / 0°", ""),
    "drilled": (1, "40 x 40 x 3", "400.0", "0° / 0°", ""),
    "flat": (1, "40 x 5", "300.0", "0° / 0°", ""),
    # No saw cut makes these.
    "notched": (1, "", "", "", ""),
    "flange": (1, "", "", "", ""),  # was a tube with a 45.5 mm wall, measured to a bolt hole
    "plate": (1, "", "", "", ""),
}


def test_the_parts_list_tells_the_saw_how_to_cut_each_bar(workbench, tmp_path: Path) -> None:
    """A welder's list gave 60 x 800 x 60 for a mitred tube, and no angle."""
    built = runtime.invoke_tool("aieng.create_project", {"name": "Bars"})["id"]
    made = runtime.invoke_tool("cad.execute_build123d", {"project_id": built, "code": BARS})
    assert made["status"] != "error", made
    assert _listed(built, tmp_path) == EXPECTED

    # A rebuild with one part more in front renumbers the faces.
    more = BARS.replace("parts = [", 'parts = [bar("post", tube(500, 40, 40, 3), -300),')
    made = runtime.invoke_tool("cad.execute_build123d", {"project_id": built, "code": more})
    assert made["status"] != "error", made
    rebuilt = {"post": (1, "40 x 40 x 3", "500.0", "0° / 0°", ""), **EXPECTED}
    assert _listed(built, tmp_path) == rebuilt

    step = tmp_path / "bars.step"
    sent = runtime.invoke_tool("cad.export_step", {"project_id": built, "output_path": str(step)})
    assert step.is_file(), sent
    taken = runtime.invoke_tool("aieng.create_project", {"name": "From STEP"})["id"]
    runtime.invoke_tool("aieng.convert", {"project_id": taken, "sourcePath": str(step)})
    # STEP keeps one name for a part that is used twice.
    assert sorted(_listed(taken, tmp_path).values()) == sorted(rebuilt.values())


TURNED = """
from build123d import *
parts = {
    "pin": Cylinder(9, 50),
    "collar": Pos(60, 0, 0) * (Rot(0, 90, 0) * (Cylinder(15, 10) - Cylinder(8, 10))),
    "stepped": Pos(120, 0, 0) * (Cylinder(10, 20) + Pos(0, 0, 20) * Cylinder(6, 20)),
    "foot": Pos(180, 0, 0) * (Box(30, 30, 5) + Pos(0, 0, 10) * Cylinder(15, 15)),
    "half": Pos(240, 0, 0) * (Cylinder(15, 8) - Pos(20, 0, 0) * Box(40, 40, 20)),
}
for name, part in parts.items():
    part.label = name
result = Compound(children=list(parts.values()))
"""


def test_turned_parts_are_listed_by_diameter_and_length(workbench, tmp_path: Path) -> None:
    """The saw and the lathe want a diameter. A square foot with a round boss of its own width is no turned part."""
    built = runtime.invoke_tool("aieng.create_project", {"name": "Turned"})["id"]
    made = runtime.invoke_tool("cad.execute_build123d", {"project_id": built, "code": TURNED})
    assert made["status"] != "error", made
    wanted = tmp_path / "turned.csv"
    runtime.invoke_tool("generate_bom", {"project_id": built, "output_path": str(wanted)})
    with wanted.open(encoding="utf-8-sig", newline="") as file:
        sizes = {row["part_name"]: row["size_mm"] for row in csv.DictReader(file)}
    assert sizes == {"pin": "Ø18 x 50", "collar": "Ø30 x 10", "stepped": "Ø20 x 40", "foot": "30 x 30 x 20", "half": "15 x 30 x 8"}
