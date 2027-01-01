"""Flat patterns, checked against the length of the neutral fibre worked out by hand."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

b = pytest.importorskip("build123d")
ezdxf = pytest.importorskip("ezdxf")

from app import drawing_sheet  # noqa: E402
from app.analysis_convert import convert_file  # noqa: E402

T, RADIUS, WIDTH = 2.0, 3.0, 40.0


def _angle(up: bool = True) -> object:
    """A 50 mm and a 30 mm flat side joined by a 90 degree bend, with a hole in each side."""
    side = 1 if up else -1
    with b.BuildPart() as part:
        with b.BuildSketch(b.Plane.XZ):
            with b.BuildLine():
                outer = RADIUS + T
                b.Polyline((0, 0), (50, 0))
                b.CenterArc((50, side * outer), outer, -90 * side, 90 * side)
                b.Polyline((50 + outer, side * outer), (50 + outer, side * (outer + 30)), (50 + RADIUS, side * (outer + 30)),
                           (50 + RADIUS, side * outer))
                b.CenterArc((50, side * outer), RADIUS, 0, -90 * side)
                b.Polyline((50, side * T), (0, side * T), (0, 0))
            b.make_face()
        b.extrude(amount=WIDTH / 2, both=True)
    return part.part - b.Pos(20, 0, 0) * b.Cylinder(4, 20) - b.Pos(50, 5, side * 25) * b.Rot(0, 90, 0) * b.Cylinder(3, 20)


def _flat(tmp_path: Path, shape, **more) -> dict:
    source = tmp_path / "part.step"
    b.export_step(shape, str(source))
    return convert_file({"source_path": str(source), "target": "flat", **more})


def _drawing(said: dict):
    return ezdxf.readfile(Path(said["path"]) / said["files"][0]).modelspace()


@pytest.mark.parametrize("k", [None, 0, 0.38, 1])
def test_a_bent_angle_becomes_a_rectangle_of_the_neutral_length(tmp_path, k):
    options = {} if k is None else {"k_factor": k}
    said = _flat(tmp_path, _angle(), **options)
    assert said["status"] == "completed", said
    strip = math.pi / 2 * (RADIUS + (0.5 if k is None else k) * T)
    length = 50 + strip + 30
    assert sorted(said["sheet"]["size_mm"]) == pytest.approx([WIDTH, length], abs=0.02)
    drawing = drawing_sheet.draw(tmp_path / "part.step", tmp_path / "drawing.dxf", tmp_path / "drawing.pdf", options)
    flat = drawing["flat_pattern"]
    assert flat["k_factor"] == (0.5 if k is None else k)
    assert flat["size_mm"] == said["sheet"]["size_mm"]
    assert said["sheet"]["thickness_mm"] == T and said["sheet"]["cut_length_mm"] == pytest.approx(
        2 * (WIDTH + length) + 2 * math.pi * (4 + 3), abs=0.15)
    # The outline and two holes. The metal is the two flat sides and a quarter of a ring, less the holes.
    assert said["sheet"]["pierces"] == 3
    metal = WIDTH * (80 * T + math.pi / 4 * ((RADIUS + T) ** 2 - RADIUS**2)) - math.pi * (4**2 + 3**2) * T
    assert said["sheet"]["volume_mm3"] == pytest.approx(metal, rel=1e-4)
    assert said["sheet"]["weight_kg"]["steel"] == pytest.approx(metal * 7.85e-6, abs=1e-4)
    assert [(bend["angle_deg"], bend["inner_radius_mm"], bend["length_mm"]) for bend in said["bends"]] == [(90, RADIUS, WIDTH)]
    assert said["bends"][0]["flange_outside_mm"] == pytest.approx(30 + RADIUS + T)  # a door was asked for 20 mm and had 21.5
    assert any("K factor" in line for line in said["warnings"]) is (k is None)
    # The holes keep their diameter and lie where their distances along the sheet say.
    holes = sorted(_drawing(said).query("CIRCLE"), key=lambda circle: circle.dxf.radius)
    assert [round(hole.dxf.radius, 6) for hole in holes] == [3, 4]
    apart = holes[0].dxf.center.distance(holes[1].dxf.center)
    assert apart == pytest.approx(math.hypot(30 + strip + 20, 5), abs=0.01)


def test_rounded_corners_bulge_outwards(tmp_path):
    plate = b.extrude(b.RectangleRounded(60, 40, 8), 3)
    arcs = _drawing(_flat(tmp_path, plate)).query("ARC")
    assert len(arcs) == 4
    middle = sum((arc.dxf.center for arc in arcs), start=ezdxf.math.Vec3()) / 4
    for arc in arcs:
        half = math.radians(arc.dxf.start_angle + (arc.dxf.end_angle - arc.dxf.start_angle) % 360 / 2)
        assert (arc.dxf.end_angle - arc.dxf.start_angle) % 360 == pytest.approx(90)
        tip = arc.dxf.center + ezdxf.math.Vec3(math.cos(half), math.sin(half))
        assert tip.distance(middle) > arc.dxf.center.distance(middle)


@pytest.mark.parametrize("up", [True, False])
def test_the_bend_direction_is_seen_from_the_drawn_side(tmp_path, up):
    """The second hole sits left of the way to the bend, so its side in the drawing tells which face was drawn."""
    said = _flat(tmp_path, _angle(up), k_factor=0.5)
    drawn = _drawing(said)
    direction = said["bends"][0]["direction"]
    line = drawn.query(f'LINE[layer=="BEND_{direction.upper()}"]')
    assert len(line) == 1 and line[0].dxf.start.distance(line[0].dxf.end) == pytest.approx(WIDTH, abs=0.01)
    second, first = (hole.dxf.center for hole in sorted(drawn.query("CIRCLE"), key=lambda circle: circle.dxf.radius))
    along = line[0].dxf.end - line[0].dxf.start
    across = along.orthogonal().normalize()
    across = across if across.dot(second - first) > 0 else -across
    seen_from_above = across.cross(second - first).z > 0
    assert direction == ("up" if seen_from_above == up else "down")


@pytest.mark.parametrize("from_above", [True, False])
def test_a_countersunk_hole_is_cut_at_its_small_diameter(tmp_path, from_above):
    """The wide end would be cut from one of the two sides, and the hole would be too large for its screw."""
    sink = b.Pos(0, 0, 0.5) * b.Cone(2, 4, 2) + b.Cylinder(2, 10)
    plate = b.Box(60, 40, 3) - b.Pos(20, 10, 0) * (sink if from_above else b.mirror(sink, about=b.Plane.XY)) - b.Pos(-20, 0, 0) * b.Cylinder(5, 10)
    said = _flat(tmp_path, plate)
    assert sorted(round(hole.dxf.radius, 6) for hole in _drawing(said).query("CIRCLE")) == [2, 5]
    assert any(line.startswith("1 holes are countersunk") for line in said["warnings"])


def test_a_disc_keeps_its_size_around_a_hole(tmp_path):
    said = _flat(tmp_path, b.Cylinder(30, 3) - b.Cylinder(5, 10))
    assert sorted(round(ring.dxf.radius, 6) for ring in _drawing(said).query("CIRCLE")) == [5, 30]
    assert said["warnings"] == []


@pytest.mark.parametrize("split", [False, True])
def test_washer_size_includes_the_full_diameter(tmp_path, split):
    if split:
        outer = b.Wire([b.CenterArc((0, 0), 75, angle, 180) for angle in (90, 270)])
        washer = b.extrude(b.Face(outer, [b.Wire.make_circle(20)]), T, clean=False)
    else:
        washer = b.Cylinder(75, T) - b.Cylinder(20, 10)
    said = _flat(tmp_path, washer)
    assert said["sheet"]["size_mm"] == [150, 150]
    assert said["sheet"]["cut_length_mm"] == 596.9
    assert len(_drawing(said).query("ARC")) == (2 if split else 0)


def test_slot_size_includes_both_arc_extrema(tmp_path):
    said = _flat(tmp_path, b.extrude(b.SlotOverall(270, 150), T))
    assert said["sheet"]["size_mm"] == [270, 150]
    assert said["sheet"]["cut_length_mm"] == 711.2


def test_what_is_not_one_sheet_is_refused_without_a_file(tmp_path):
    block = b.Box(60, 40, 20) - b.Pos(0, 0, 8) * b.Box(40, 20, 10)
    sharp = b.Box(50, 40, 2) + b.Pos(24, 0, 14) * b.Box(2, 40, 30)
    tube = b.extrude(b.RectangleRounded(60, 40, 5) - b.RectangleRounded(56, 36, 3), 80)
    two = b.Compound(children=[b.Box(20, 20, 2), b.Pos(40, 0, 0) * b.Box(20, 20, 2)])
    for shape, said in ((block, "one thickness"), (sharp, "no radius"), (tube, "closes on itself"), (two, "2 solids")):
        answer = _flat(tmp_path, shape)
        assert (answer["status"], answer["code"]) == ("error", "not_a_sheet"), answer
        assert said in answer["message"]
    assert [path.name for path in tmp_path.iterdir()] == ["part.step"]


def test_flanges_that_need_the_same_metal_are_refused(tmp_path):
    """Both flanges stand on the inner corner of an L. Laid flat, they fill the same notch."""
    base = b.Box(80, 80, 2) - b.Pos(20, 20, 0) * b.Box(40, 40, 2)
    ring = b.Pos(0, 23, 4) * b.Rot(90, 0, 0) * (b.Cylinder(5, 34) - b.Cylinder(3, 34)) & b.Pos(2.5, 23, 1.5) * b.Box(5, 34, 5)
    flange = ring + b.Pos(4, 23, 17) * b.Box(2, 34, 26)
    one = _flat(tmp_path, base + flange)
    assert one["status"] == "completed", one
    both = _flat(tmp_path, base + flange + b.mirror(flange, about=b.Plane((0, 0, 0), z_dir=(1, -1, 0))))
    assert both["code"] == "not_a_sheet" and "overlaps itself" in both["message"], both


@pytest.mark.parametrize("k", [-0.1, 1.5, "0.4", True, False, float("nan")])
def test_an_impossible_k_factor_is_refused(tmp_path, k):
    assert _flat(tmp_path, b.Box(20, 20, 2), k_factor=k)["code"] == "bad_input"
    with pytest.raises(ValueError, match="k_factor must be a number from 0 to 1"):
        drawing_sheet.draw(tmp_path / "part.step", tmp_path / "drawing.dxf", tmp_path / "drawing.pdf", {"k_factor": k})
