"""Actual generated sheets and their reopened STEP reconstructions."""
import ast
import json
import math
import sys

import pytest

b = pytest.importorskip("build123d")
ezdxf = pytest.importorskip("ezdxf")
from app import drawing_reconstruction as reverse
from app import drawing_sheet


def _draw(tmp_path, shape, projection="first_angle"):
    step = tmp_path / "input.step"
    dxf = step.with_suffix(".dxf")
    b.export_step(shape, step)
    drawing_sheet.draw(step, dxf, step.with_suffix(".pdf"), {"projection": projection})
    return dxf


@pytest.fixture
def plate(tmp_path):
    part = b.Box(110, 67, 9)
    for x, y, r in [(-40, -20, 3), (-40, 16, 3), (37, -8, 5)]:
        part -= b.Pos(x, y, 0) * b.Cylinder(r, 15)
    return _draw(tmp_path, part)


def test_plate_cli_and_reexport_after_edit(tmp_path, plate, monkeypatch, capsys):
    out = tmp_path / "rebuilt"
    monkeypatch.setattr(sys, "argv", ["rebuild", str(plate), str(out)])
    assert reverse.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "matched"
    assert sorted(report["callouts"]) == ["2x Ø6 THRU", "Ø10 THRU"]
    part = b.import_step(out / "model.step")
    assert len(part.solids()) == 1
    assert part.volume == pytest.approx((110 * 67 - 43 * math.pi) * 9)
    assert part.is_inside((95, 13.5, 4))
    for x, y in [(15, 13.5), (15, 49.5), (92, 25.5)]:
        for z in (0.1, 8.9):
            assert not part.is_inside((x, y, z))

    source = (out / "model.py").read_text("utf-8")
    tree = ast.parse(source.replace("HEIGHT = 9.0", "HEIGHT = 14.0"))
    params = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and node.targets[0].id != "result"}
    assert {kw.arg for kw in tree.body[-1].value.args[0].keywords} == params.keys()
    edited = tmp_path / "edited.step"
    b.export_step(reverse._build(params), edited)
    assert b.import_step(edited).volume == pytest.approx(part.volume * 14 / 9)
    with pytest.raises(FileExistsError):
        reverse.reconstruct(plate, out)


@pytest.mark.parametrize("drilled", [False, True])
def test_complete_legacy_hidden_layer(tmp_path, drilled):
    part = b.Box(80, 40, 9)
    if drilled:
        part -= b.Cylinder(4, 20)
    path = _draw(tmp_path, part)
    current = reverse.reconstruct(path, tmp_path / "current")
    doc = ezdxf.readfile(path)
    space = doc.modelspace()
    walls = space.query('LINE[layer=="HIDDEN"]')
    assert len(walls) == (4 if drilled else 0)
    # Legacy back outlines and the bottom circle coincide with the visible ones.
    for entity in space.query('*[layer=="VISIBLE"]'):
        back = entity.copy()
        back.dxf.layer = "HIDDEN"
        space.add_entity(back)
    if drilled:
        # Each edge-on rim covers the diameter twice, once per semicircle.
        ordered = sorted(walls, key=lambda e: e.dxf.start.x)
        for left, right in (ordered[:2], ordered[2:]):
            for y in (left.dxf.start.y, left.dxf.end.y):
                for _ in range(2):
                    space.add_open_spline([(left.dxf.start.x, y), (right.dxf.start.x, y)],
                                          degree=1, dxfattribs={"layer": "HIDDEN"})
    doc.saveas(path)
    assert reverse.reconstruct(path, tmp_path / "legacy") == current

    out = tmp_path / "invalid"
    if drilled:
        dim = space.query("DIMENSION").first
        dim.dxf.defpoint += (1, 0, 0)
        doc.saveas(path)
        with pytest.raises(ValueError, match="DIMENSIONS"):
            reverse.reconstruct(path, out)
        assert not out.exists()
        dim.dxf.defpoint -= (1, 0, 0)
    space.delete_entity(walls.first if drilled else back)
    doc.saveas(path)
    with pytest.raises(ValueError, match="HIDDEN"):
        reverse.reconstruct(path, out)
    assert not out.exists()


def test_split_rims_preserve_coverage(tmp_path, plate):
    doc = ezdxf.readfile(plate)
    space = doc.modelspace()
    for circle in space.query("CIRCLE"):
        d = circle.dxf
        if d.layer not in ("VISIBLE", "HIDDEN"):
            continue
        for start in (-240, -60):
            arc = space.add_arc(d.center, d.radius, start, start + 180, dxfattribs={"layer": d.layer})
        space.delete_entity(circle)
    doc.saveas(plate)
    report = reverse.reconstruct(plate, tmp_path / "whole")
    assert report["volume_mm3"] == pytest.approx((110 * 67 - 43 * math.pi) * 9)

    arc.dxf.end_angle -= 1
    doc.saveas(plate)
    with pytest.raises(ValueError, match="complementary"):
        reverse.reconstruct(plate, tmp_path / "partial")
    arc.dxf.end_angle += 1
    space.delete_entity(space.query('LINE[layer=="HIDDEN"]').first)
    doc.saveas(plate)
    with pytest.raises(ValueError, match="HIDDEN"):
        reverse.reconstruct(plate, tmp_path / "gap")


@pytest.mark.parametrize("sign", [-1, 1])
def test_third_angle_end_step(tmp_path, sign):
    bracket = b.Box(90, 45, 10) + b.Pos(sign * 38, 0, 20) * b.Box(14, 45, 30)
    bracket -= b.Pos(7, -11, 0) * b.Cylinder(4, 20)
    dxf = _draw(tmp_path, bracket, "third_angle")
    out = tmp_path / "rebuilt"
    report = reverse.reconstruct(dxf, out)
    assert report["projection"] == "third_angle"
    part = b.import_step(out / "model.step")
    assert part.volume == pytest.approx(bracket.volume)
    assert part.is_inside((45 + sign * 38, 35, 38))
    assert not part.is_inside((52, 11.5, 3))


def test_blind_bore_rejected(tmp_path):
    blind = b.Box(55, 42, 12) - b.Pos(3, -6, 6) * b.Cylinder(3, 10)
    dxf = _draw(tmp_path, blind)
    out = tmp_path / "rebuilt"
    with pytest.raises(ValueError, match="depth"):
        reverse.reconstruct(dxf, out)
    assert not out.exists()


def test_title_metadata_is_not_a_positional_schema(tmp_path):
    path = _draw(tmp_path, b.Box(80, 48, 14))
    doc = ezdxf.readfile(path)
    space = doc.modelspace()
    for text in space.query("TEXT"):
        if text.dxf.text == "Projection":
            space.add_entity(text.copy())
            space.delete_entity(text)
        elif text.dxf.text == "Date":
            space.delete_entity(text)
    doc.saveas(path)
    assert reverse.reconstruct(path, tmp_path / "part")["projection"] == "first_angle"


def _independent(stepped=False):
    doc = ezdxf.new(units=4)
    doc.layers.add("Outline")
    space = doc.modelspace()
    top = 60 if stepped else -65
    front = [(0, 0), (80, 0), (80, 12), (15, 12), (15, 30), (0, 30)] if stepped else [
        (0, 0), (80, 0), (80, 30), (0, 30)]
    for a, end in zip(front, front[1:] + front[:1]):
        space.add_line(a, end, dxfattribs={"layer": "Outline"})
    space.add_lwpolyline([(0, top), (80, top), (80, top + 40), (0, top + 40)], close=True)
    space.add_lwpolyline([(110, 0), (150, 0), (150, 30), (110, 30)], close=True)
    space.add_linear_dim(base=(0, -6), p1=(0, 0), p2=(80, 0)).render()
    space.add_linear_dim(base=(-6, 0), p1=(0, 0), p2=(0, 30), angle=90).render()
    space.add_linear_dim(base=(110, -6), p1=(110, 0), p2=(150, 0)).render()
    if stepped:
        space.add_line((15, top), (15, top + 40))
        space.add_line((110, 12), (150, 12))
        space.add_linear_dim(base=(0, 36), p1=(0, 30), p2=(15, 30)).render()
        space.add_linear_dim(base=(86, 0), p1=(80, 0), p2=(80, 12), angle=90).render()
    return doc


@pytest.mark.parametrize("projection,volume", [("first_angle", 80*40*30), ("third_angle", (80*12+15*18)*40)])
def test_independent_views(tmp_path, projection, volume):
    path = tmp_path / "views.dxf"
    _independent(projection == "third_angle").saveas(path)
    report = reverse.reconstruct(path, tmp_path / "part", projection=projection)
    assert report["volume_mm3"] == pytest.approx(volume)
    assert report["dimensions_mm"]["side"] == [40]
    assert report["sheet"] is None


@pytest.mark.parametrize("case,reason", [
    ("unspecified", "projection"), ("wrong", "aligned"), ("hole", "depth"),
    ("override", "override"), ("scale", "unscaled"), ("missing", "Missing"),
    ("extra", "linework"), ("offset", "alignment"), ("units", "millimetres"),
    ("measurement", "matching"), ("point", "span"),
])
def test_independent_refusals(tmp_path, case, reason):
    doc = _independent()
    space = doc.modelspace()
    dim = space.query("DIMENSION").first
    projection = "first_angle"
    if case == "unspecified":
        projection = None
    elif case == "wrong":
        projection = "third_angle"
    elif case == "hole":
        space.add_circle((25, -40), 3)
    elif case == "override":
        dim.dxf.text = "91"
    elif case == "scale":
        doc.dimstyles.get(dim.dxf.dimstyle).dxf.dimlfac = 3
    elif case == "missing":
        space.delete_entity(dim)
    elif case == "extra":
        space.add_line((20, -45), (29, -45))
    elif case == "offset":
        space.query("LWPOLYLINE")[-1].translate(0, 2, 0)
    elif case == "units":
        doc.header["$INSUNITS"] = 0
    elif case == "measurement":
        dim.get_geometry_block().query("MTEXT").first.dxf.text = "91"
    elif case == "point":
        space.add_linear_dim(base=(0, -7), p1=(0, 0), p2=(75, 0)).render()
    path = tmp_path / "bad.dxf"
    doc.saveas(path)
    with pytest.raises(ValueError, match=reason):
        reverse.reconstruct(path, tmp_path / "part", projection=projection)
    assert not (tmp_path / "part").exists()


def test_uncertain_or_inconsistent_sheet_never_publishes(tmp_path, plate):
    def tamper(case):
        doc = ezdxf.readfile(plate)
        space = doc.modelspace()
        dim = space.query("DIMENSION").first
        if case == "units":
            doc.header["$INSUNITS"] = 0
        elif case == "projection":
            next(e for e in space.query("TEXT") if e.dxf.text == "First angle").dxf.text = "?"
        elif case == "override":
            dim.dxf.text = "80"
        elif case == "depth":
            for e in space.query('TEXT[layer=="DIMENSIONS"]'):
                space.delete_entity(e)
        elif case == "cached":
            dim.get_geometry_block().query("MTEXT").first.dxf.text = "80"
        elif case == "misaligned":
            space.query('CIRCLE[layer=="VISIBLE"]').first.translate(2, 0, 0)
        elif case == "hidden":
            space.delete_entity(space.query('LINE[layer=="HIDDEN"]').first)
        path = tmp_path / f"{case}.dxf"
        doc.saveas(path)
        return path

    for case, reason in {"units": "millimetres", "projection": "angle", "override": "override",
                         "depth": "depth", "cached": "DIMENSIONS", "misaligned": "mismatch",
                         "hidden": "HIDDEN"}.items():
        out = tmp_path / case
        path = tamper(case)
        with pytest.raises(ValueError, match=reason):
            reverse.reconstruct(path, out)
        assert not out.exists()
