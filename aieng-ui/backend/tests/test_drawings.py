"""Workshop drawing and PDF report, through the tools and routes their callers use."""
from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import html_pdf, runtime
from app.config import Settings
from app.main import create_app

pytest.importorskip("build123d")
ezdxf = pytest.importorskip("ezdxf")

BRACKET = """
from build123d import *
WIDTH = 120.0
HOLE_D = 9.0
with BuildPart() as p:
    Box(WIDTH, 80, 10, align=(Align.MIN,) * 3)
    with Locations((0, 0, 10)):
        Box(10, 80, 60, align=(Align.MIN,) * 3)
    with Locations((35, 15, 10), (35, 65, 10), (105, 15, 10), (105, 65, 10)):
        CounterBoreHole(HOLE_D / 2, 7.5, 4)
    with Locations((70, 40, 10)):
        Hole(6, depth=6)
    fillet(p.edges().filter_by(Axis.Z).group_by(Axis.X)[-1], 8)
result = p.part
result.label = "bracket"
"""


@pytest.fixture
def workbench(tmp_path: Path):
    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "sample.step")
    yield TestClient(create_app(settings))
    runtime.set_after_write(None)


def _project(code: str | None = BRACKET, name: str = "支架 A") -> str:
    project_id = runtime.invoke_tool("aieng.create_project", {"name": name})["id"]
    if code:
        built = runtime.invoke_tool("cad.execute_build123d", {"project_id": project_id, "code": code})
        assert built["status"] != "error", built
    return project_id


def _sheet(path: str) -> tuple[list[float], list[str]]:
    """What a CAD program reads from the DXF: true dimension values and texts."""
    space = ezdxf.readfile(path).modelspace()
    return (sorted(round(d.get_measurement(), 2) for d in space.query("DIMENSION")),
            [t.dxf.text for t in space.query("TEXT")])


def test_drawing_states_the_part_and_follows_an_edit(workbench) -> None:
    project_id = _project()
    made = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "drawing_number": "B-001", "general_tolerance": "ISO 2768-mK"})["drawing"]

    sizes, texts = _sheet(made["dxf_path"])
    # Overall 120 x 80 x 70, both 10 mm walls, hole centres from the datum corner.
    assert sizes == [10, 10, 15, 35, 40, 65, 70, 70, 80, 105, 120]
    assert "4x %%c9 THRU, CBORE %%c15 x 4 DEEP" in texts
    assert "%%c12 x 6 DEEP" in texts
    assert "2x R8" in texts
    assert {"支架 A", "B-001", "ISO 2768-mK", made["scale"]} <= set(texts)
    assert made["not_dimensioned"] == []
    # An A3 page at exactly its size, so 100 % printing is to scale.
    box = re.search(rb"/MediaBox \[ 0 0 ([\d.]+) ([\d.]+) \]", Path(made["pdf_path"]).read_bytes())
    assert [float(v) / 72 * 25.4 for v in box.groups()] == pytest.approx([420, 297], abs=0.1)

    parameters = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": project_id})["parameters"]
    width = next(p for p in parameters if p["cad_parameter_name"] == "WIDTH")
    edited = runtime.invoke_tool("cad.edit_parameter", {
        "project_id": project_id, "featureId": width["featureId"], "parameterName": width["parameterName"],
        "newValue": 150, "confirmScopeRisk": True})
    assert edited["drawing"]["status"] == "updated", edited.get("message")
    sizes, texts = _sheet(made["dxf_path"])
    assert 150 in sizes and 120 not in sizes
    assert "B-001" in texts

    # Reading does not count as a change.
    assert "drawing" not in runtime.invoke_tool("cad.get_source", {"project_id": project_id})


def test_a_thread_is_named_on_the_sheet_and_only_where_it_fits(workbench) -> None:
    project_id = _project(BRACKET.replace("HOLE_D = 9.0", "HOLE_D = 6.8"))

    def draw(diameter, thread):
        return runtime.invoke_tool("cad.generate_drawing", {
            "project_id": project_id, "threads": [{"hole_diameter_mm": diameter, "thread": thread}]})

    _, texts = _sheet(draw(6.8, "M8")["drawing"]["dxf_path"])
    assert {"4x M8, DRILL %%c6.8 THRU,", "CBORE %%c15 x 4 DEEP"} <= set(texts)
    assert "%%c12 x 6 DEEP" in texts  # the plain hole stays plain
    # No such hole; a clearance hole for M6, not a tap hole; a hole far too small for the thread.
    for diameter, thread in ((8.5, "M10"), (6.8, "M6"), (6.8, "M12")):
        refused = draw(diameter, thread)
        assert refused["code"] == "drawing_failed" and "6.8" in refused["message"]


SHAFT = """
from build123d import *
SEAT_D = 25.0
result = Cylinder(SEAT_D / 2, 100) + Cylinder(15, 40) - Pos(0, 0, 45) * Cylinder(5, 10) - Pos(0, 0, -45) * Cylinder(4, 10)
result.label = "shaft"
"""


def test_a_fit_goes_on_the_shaft_or_the_hole_it_is_written_for(workbench) -> None:
    project_id = _project(SHAFT, "Shaft")

    def draw(*fits):
        return runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "fits": list(fits)})

    seat = {"diameter_mm": 25, "tolerance": "k5"}
    _, texts = _sheet(draw(seat, {"diameter_mm": 10, "tolerance": "H7"})["drawing"]["dxf_path"])
    assert {"2x %%c25 k5", "%%c10 H7 x 10 DEEP", "%%c30", "%%c8 x 10 DEEP, FROM FAR SIDE"} <= set(texts)
    _, texts = _sheet(draw({"diameter_mm": 30, "tolerance": "\u00b10.02"})["drawing"]["dxf_path"])
    assert "%%c30 \u00b10.02" in texts and "2x %%c25" in texts
    # Roughness is refused here: agents wrote a flat face's Ra on the diameter of its rim.
    refused = draw({"diameter_mm": 30, "tolerance": "\u00b10.02", "ra_um": 3.2})
    assert refused["code"] == "drawing_failed" and "notes" in refused["message"]
    # No such diameter; a hole class on the shaft; a shaft class on the hole.
    for diameter, tolerance in ((26, "k5"), (25, "H7"), (10, "k5")):
        refused = draw({"diameter_mm": diameter, "tolerance": tolerance})
        assert refused["code"] == "drawing_failed", refused
        assert "25, 30" in refused["message"] and "8, 10" in refused["message"]

    # After an edit takes the diameter away, the old drawing is marked instead of losing its fit.
    draw(seat)
    edited = runtime.invoke_tool("cad.edit_parameter", {
        "project_id": project_id, "featureId": "shaft", "parameterName": "SEAT_D", "newValue": 26})
    assert edited["drawing"]["status"] == "out_of_date" and "k5" in edited["drawing"]["message"], edited["drawing"]


def test_chamfers_and_shoulder_fillets_of_a_shaft_are_dimensioned() -> None:
    from build123d import Axis, Cone, Cylinder, GeomType, Pos, chamfer, fillet

    from app.drawing_sheet import FRONT, FROM_LEFT, TOP, View, _fill_views

    def callouts(part):
        views = [View("front", *FRONT), View("top", *TOP), View("side", *FROM_LEFT)]
        for view in views:
            view.origin = (0, 0, 0)
        bounds = part.bounding_box()
        missing = _fill_views(part, views, (tuple(bounds.min), tuple(bounds.max)))
        return {v.name: {c.text for c in v.callouts} for v in views}, missing

    shaft = Cylinder(10, 120) + Cylinder(14, 90)
    rims = [e for e in shaft.edges().filter_by(GeomType.CIRCLE) if abs(e.radius - 10) < 1e-6]
    ends = [e for e in rims if abs(abs(e.arc_center.Z) - 60) < 1e-6]
    shaft = chamfer(ends, 1)
    shoulders = [e for e in shaft.edges().filter_by(GeomType.CIRCLE)
                 if abs(e.radius - 10) < 1e-6 and abs(abs(e.arc_center.Z) - 45) < 1e-6]
    shaft = fillet(shoulders, 1.5)
    # Whichever way the shaft lies, the callouts stand where its length is seen.
    for part, view in ((shaft, "front"), (shaft.rotate(Axis.Y, 90), "front"), (shaft.rotate(Axis.X, 90), "side")):
        texts, missing = callouts(part)
        assert {"2x 1 x 45%%d", "2x R1.5"} <= texts[view], texts
        assert not missing

    # The length runs along the shaft and the angle is measured from it.
    uneven = Cylinder(10, 20) + Pos(0, 0, 11) * Cone(10, 9, 2)
    assert "2 x 26.57%%d" in callouts(uneven)[0]["front"]
    # A long taper is no chamfer, and a fillet inside a bore is not visible from outside.
    texts, missing = callouts(Cylinder(10, 20) + Pos(0, 0, 25) * Cone(10, 5, 30))
    assert not missing and "CONE %%c20 TO %%c10 x 30" in set().union(*texts.values())
    pot = Cylinder(20, 20) - Pos(0, 0, 5) * Cylinder(10, 10)
    floor = min((e for e in pot.edges().filter_by(GeomType.CIRCLE) if abs(e.radius - 10) < 1e-6), key=lambda e: e.arc_center.Z)
    texts, missing = callouts(fillet([floor], 2))
    assert not any(t.startswith("R") for group in texts.values() for t in group)
    assert any("toroidal" in line for line in missing)


def test_a_bolt_circle_and_notes_are_on_the_sheet(workbench) -> None:
    flange = """
from build123d import *
result = Cylinder(80, 20) - Cylinder(30, 20) - PolarLocations(62.5, COUNT, START) * Cylinder(9, 20)
result.label = "flange"
"""

    def draw(code, **options):
        made = runtime.invoke_tool("cad.generate_drawing", {"project_id": _project(code, "Flange"), **options})
        return _sheet(made["drawing"]["dxf_path"])

    sizes, texts = draw(flange.replace("COUNT", "4").replace("START", "0"), notes=["Raised face Ra 3.2", "\u53bb\u6bdb\u523a"])
    assert "4x %%c18 THRU ON %%c125 BOLT CIRCLE" in texts
    assert {"Raised face Ra 3.2", "\u53bb\u6bdb\u523a"} <= set(texts)
    assert sizes == [20.0]  # the circle locates the holes, so no positions from the rim
    _, texts = draw(flange.replace("COUNT", "6").replace("START", "10"))
    assert {"6x %%c18 THRU ON %%c125 BOLT CIRCLE,", "FIRST AT 10%%d"} <= set(texts)


def test_holes_that_are_no_bolt_circle_keep_their_positions() -> None:
    from build123d import Box, Cylinder, Pos

    from app.drawing_sheet import FRONT, FROM_LEFT, TOP, View, _fill_views

    def top(part):
        views = [View("front", *FRONT), View("top", *TOP), View("side", *FROM_LEFT)]
        for view in views:
            view.origin = (0, 0, 0)
        bounds = part.bounding_box()
        _fill_views(part, views, (tuple(bounds.min), tuple(bounds.max)))
        return views[1]

    square = Box(80, 80, 10) - Cylinder(10, 10)
    disc = Cylinder(40, 10) - Cylinder(10, 10)
    for x, y in ((25, 25), (25, -25), (-25, 25), (-25, -25)):
        square -= Pos(x, y, 0) * Cylinder(3, 10)
    for x, y in ((25, 0), (-25, 0), (0, 25)):  # one of four is left out
        disc -= Pos(x, y, 0) * Cylinder(3, 10)
    for part in (square, disc):
        view = top(part)
        assert not any("CIRCLE" in c.text for c in view.callouts)
        assert {15.0, 65.0} <= {size.long for size in view.x_dims}


def test_holes_that_meet_in_a_cavity_go_through_one_wall_each() -> None:
    from build123d import Box, Cylinder, Pos

    from app.drawing_sheet import FRONT, FROM_LEFT, TOP, View, _fill_views

    plate = Box(30, 20, 12)
    for x in (-7, 7):
        plate -= Pos(x, 0, -4) * Cylinder(2, 6)
        plate -= Pos(x, 0, 0) * Box(5, 5, 2)
        plate -= Pos(x, 0, 4) * Cylinder(4, 6)
    views = [View("front", *FRONT), View("top", *TOP), View("side", *FROM_LEFT)]
    for view in views:
        view.origin = (0, 0, 0)
    assert not _fill_views(plate, views, ((-15, -10, -6), (15, 10, 6)))
    assert {c.text for v in views for c in v.callouts} == {"2x %%c8 THRU ONE WALL", "2x %%c4 THRU ONE WALL, FROM FAR SIDE"}


def test_bores_of_hubs_and_housings_are_called_out() -> None:
    """A hub drawing gave its keyed bore as R15 and refused H7; a bore chamfered at both ends had no size at all."""
    from build123d import Axis, Box, Cylinder, GeomType, Pos, Rotation, chamfer

    from app.drawing_sheet import FRONT, FROM_LEFT, TOP, View, _fill_views

    def sheet(part, *fits):
        views = [View("front", *FRONT), View("top", *TOP), View("side", *FROM_LEFT)]
        for view in views:
            view.origin = (0, 0, 0)
        bounds = part.bounding_box()
        missing = _fill_views(part, views, (tuple(bounds.min), tuple(bounds.max)),
                              fits=[{"diameter_mm": d, "tolerance": t} for d, t in fits])
        assert not missing
        return {c.text for v in views for c in v.callouts}, {d.long for v in views for d in v.x_dims + v.y_dims}

    hub = Cylinder(27.5, 40) - Cylinder(15, 40)
    hub = chamfer([e for e in hub.edges().filter_by(GeomType.CIRCLE) if abs(e.radius - 15) < 1e-6], 1)
    assert "%%c30 THRU, 1 x 45%%d BOTH ENDS" in sheet(hub)[0]
    keyed = hub - Pos(0, 16.3, 0) * Box(8, 4, 40)
    for part in (keyed, keyed.rotate(Axis.Z, 45).rotate(Axis.Y, 90)):  # a keyway may lie at any angle
        texts, sizes = sheet(part, (30, "H7"), (8, "JS9"))
        assert "%%c30 H7 THRU, 1 x 45%%d BOTH ENDS, KEYWAY 8 JS9, 33.3 OVER BORE" in texts
        assert sizes == {40}
    # A set screw over the key neither hides the bore nor counts as an irregular hole.
    texts, _ = sheet(keyed - Pos(0, 20, 0) * Rotation(90, 0, 0) * Cylinder(2.1, 20), (30, "H7"))
    assert "%%c4.2 THRU ONE WALL, FROM FAR SIDE" in texts and any(t.startswith("%%c30 H7 THRU") for t in texts)

    housing = Box(100, 100, 60) - Cylinder(20, 60) - Pos(0, 0, 22.5) * Cylinder(26, 15) - Pos(0, 0, -25) * Cylinder(31, 10)
    assert sheet(housing, (52, "H7"))[0] == {"FROM THIS SIDE: %%c52 H7 x 15, %%c40 x 35, %%c62 x 10"}
    blind = Cylinder(40, 50) - Pos(0, 0, -20) * Cylinder(20, 10) - Pos(0, 0, -10) * Cylinder(15, 10) - Cylinder(10, 10)
    assert "FROM FAR SIDE: %%c40 x 10, %%c30 x 10, %%c20 x 10" in sheet(blind)[0]


def test_trimmed_bore_is_not_a_through_hole_or_a_shorter_blind_hole() -> None:
    from build123d import Box, Cone, Cylinder, Pos

    from app.drawing_sheet import _holes, _rounds

    plate = Box(30, 20, 12)
    blind = plate - Pos(0, 0, 2) * Cylinder(2, 10)
    stepped = blind - Pos(0, 0, 4) * Cylinder(4, 6)
    interrupted = stepped - Pos(0, 0, 0.5) * Cone(2, 4, 1)
    # A side pocket trims the transition, but the drill still stops above the web.
    for part in (blind - Pos(6, 0, 2) * Box(10, 4, 1),
                 interrupted - Pos(6, 0, 0.5) * Box(10, 10, 2)):
        holes, unclear = _holes(part, _rounds(part)[0])
        assert not holes
        assert unclear == 1
    for part, expected in ((blind, "%%c4 x 9 DEEP"), (blind - Pos(0, 0, -3) * Box(8, 8, 2), "%%c4 THRU ONE WALL"), (stepped, "%%c4 x 9 DEEP, CBORE %%c8 x 5 DEEP")):
        holes, unclear = _holes(part, _rounds(part)[0])
        assert not unclear
        assert [text for _, text, _ in holes] == [expected]


def test_separate_coaxial_holes_keep_their_callouts() -> None:
    from build123d import Box, Cylinder, Pos

    from app.drawing_sheet import _holes, _rounds

    plate = Box(30, 20, 12) - Pos(0, 0, -4) * Cylinder(2, 6) - Pos(0, 0, 4) * Cylinder(4, 6)
    for part, expected in (
        (plate, {"%%c4 x 5 DEEP", "%%c8 x 5 DEEP"}),
        (plate - Pos(3, 0, 0) * Box(30, 22, 2), {"%%c4 THRU", "%%c8 THRU"}),
    ):
        holes, unclear = _holes(part, _rounds(part)[0])
        assert not unclear
        assert {text for _, text, _ in holes} == expected


def test_what_cannot_be_dimensioned_is_said_on_the_sheet(workbench) -> None:
    project_id = _project("""
from build123d import *
with BuildPart() as p:
    Box(60, 40, 20)
    chamfer(p.edges().filter_by(Axis.Y).group_by(Axis.Z)[-1][0], 10 / 3)  # its ends are no round numbers
    with Locations((0, 0, 10)):
        Sphere(6)
result = p.part
""", "plate")
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "projection": "third_angle"})
    listed = made["drawing"]["not_dimensioned"]
    assert [line.split(" ", 1)[0] for line in listed] == ["1", "1"]
    assert "slanted" in listed[0] and "spherical" in listed[1]
    texts = _sheet(made["drawing"]["dxf_path"])[1]
    assert set(listed) <= set(texts) and "Third angle" in texts


def test_a_failed_update_leaves_the_edit_and_says_the_drawing_is_old(workbench, monkeypatch, tmp_path) -> None:
    from app import drawings

    project_id = _project("from build123d import *\nresult = Box(10, 20, 30)")
    runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})
    monkeypatch.setattr(drawings, "_TIMEOUT_S", 0.01)
    changed = runtime.invoke_tool("cad.execute_build123d", {
        "project_id": project_id, "code": "from build123d import *\nresult = Box(10, 20, 40)"})
    assert changed["status"] != "error"
    assert changed["drawing"]["status"] == "out_of_date"

    # The next request must not hand out the old sheet.
    assert workbench.get(f"/api/projects/{project_id}/drawing.dxf").status_code == 422
    monkeypatch.setattr(drawings, "_TIMEOUT_S", 180)
    response = workbench.get(f"/api/projects/{project_id}/drawing.dxf")
    assert response.status_code == 200
    copy = tmp_path / "copy.dxf"
    copy.write_bytes(response.content)
    assert _sheet(str(copy))[0] == [10, 20, 40]


def test_no_geometry_is_refused(workbench) -> None:
    project_id = _project(None)
    assert runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["code"] == "drawing_failed"
    assert workbench.get(f"/api/projects/{project_id}/drawing.pdf").status_code == 422
    assert workbench.get(f"/api/projects/{project_id}/drawing.exe").status_code == 404


def test_a_few_lines_do_not_get_a_page_of_their_own(workbench, tmp_path) -> None:
    """A one-page calculation ended with its conclusion alone on page two."""
    if not html_pdf.find_browser():
        pytest.skip("needs a browser")
    page = "<html><head><style>@page {{ size: A4; margin: 13mm; }} p {{ margin: 0; height: 24px; }}</style></head><body>{}</body></html>"
    pages = [html_pdf.pages(html_pdf.html_to_pdf(page.format("<p>line</p>" * n))) for n in (20, 44, 60)]
    assert pages == [1, 1, 2]


def test_report_pdf(workbench, monkeypatch, tmp_path) -> None:
    project_id = _project("from build123d import *\nresult = Box(10, 20, 30)")
    if html_pdf.find_browser():
        report = runtime.invoke_tool("report.generate", {"project_id": project_id, "format": "pdf"})
        assert report["format"] == "pdf", report["warnings"]
        wanted = tmp_path / "customer" / "strength.pdf"
        sent = runtime.invoke_tool("report.generate", {"project_id": project_id, "output_path": str(wanted)})
        assert sent["user_files"] == [str(wanted)] and wanted.read_bytes().startswith(b"%PDF")
        assert Path(report["pdf_path"]).read_bytes().startswith(b"%PDF")

    monkeypatch.setattr(html_pdf, "find_browser", lambda: None)
    report = runtime.invoke_tool("report.generate", {"project_id": project_id, "format": "pdf"})
    assert report["format"] == "html" and Path(report["report_path"]).exists()
    assert "Chrome" in report["warnings"][0]
    assert workbench.get(f"/api/projects/{project_id}/report.pdf").status_code == 503


def test_a_hand_calculation_stands_in_the_report(workbench) -> None:
    project_id = _project("from build123d import *\nresult = Box(10, 20, 30)")
    sent = runtime.invoke_tool("report.generate", {"project_id": project_id, "include_html": True, "calculation":
        "# Fillet weld\n```\nA = 2 * 4 * 60 = 480 mm2\ntau = 9000 / 480 = 18.8 MPa < 208\n```\n| a | 4 mm |\n|---|---|\n| <b>x | y |\n\n208 &gt; 18.8"})
    page = sent["html"]
    assert "<h1>Fillet weld</h1>" in page and "No simulation was run" not in page and 'alt="Part"' in page
    assert "A = 2 * 4 * 60 = 480 mm2<br>tau = 9000 / 480 = 18.8 MPa &lt; 208" in page
    assert "No program checked them" in page and "&lt;b&gt;x" in page and "208 &gt; 18.8" in page and "```" not in page
    assert runtime.invoke_tool("report.generate", {"project_id": project_id, "calculation": 5})["ok"] is False


def test_hidden_edges_stop_where_something_visible_lies() -> None:
    from build123d import Edge
    from app.drawing_sheet import _uncovered

    visible = [Edge.make_line((0, 0), (10, 0)), Edge.make_circle(5)]
    hidden = [Edge.make_line((20, 0), (-5, 0)), Edge.make_line((12, 0), (15, 0)), Edge.make_line((0, 1), (10, 1)),
              Edge.make_circle(5), Edge.make_circle(6)]
    left = _uncovered(visible, hidden)
    spans = sorted(tuple(sorted((round((e @ 0).X, 3), round((e @ 1).X, 3)))) + (round((e @ 0).Y, 3),) for e in left[:-1])
    assert spans == [(-5, 0, 0), (0, 10, 1), (10, 20, 0)]
    assert left[-1].radius == pytest.approx(6)


FRAME = """
from build123d import *
def tube(x, y, z):
    return Box(x, y, z) - Box(x - 6 if x == 40 else x, y - 6 if y == 40 else y, z - 6 if z == 40 else z)
legs = [Pos(x, 0, 100) * tube(40, 40, 200) for x in (-130, 130)]
for i, leg in enumerate(legs, 1):
    leg.label = f"leg_{i}"
rail = Pos(0, 0, 180) * tube(220, 40, 40)
rail.label = "rail"
pin = Pos(0, 0, 180) * Box(20, 20, 20)
pin.label = "pin"
result = Compound(children=[*legs, rail, pin])
result.label = "frame"
"""


def test_an_assembly_sheet_lists_its_parts_with_item_numbers(workbench, tmp_path) -> None:
    """A welder asked for a parts list and got a sheet without one, full of inner tube walls."""
    project_id = _project(FRAME, "Frame")
    wanted = tmp_path / "welder" / "frame A.pdf"
    made = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "parts_list": True, "material": "S235", "output_path": str(wanted)})
    assert made["user_files"] == [str(wanted), str(wanted.with_suffix(".dxf"))]
    drawing = made["drawing"]
    assert [(p["item"], p["name"], p["quantity"]) for p in drawing["parts_list"]] == [
        (1, "leg", 2), (2, "rail", 1), (3, "pin", 1)]
    sizes, texts = _sheet(str(wanted.with_suffix(".dxf")))
    assert {"leg", "40 x 40 x 3, L=200", "rail", "40 x 40 x 3, L=220", "S235"} <= set(texts)
    # Where parts start and end, not the 3 mm walls. The pin inside the rail is not seen, and the sheet's maker is told.
    assert {300.0, 260.0, 40.0, 200.0, 160.0} <= set(sizes) and not {3.0, 37.0, 197.0} & set(sizes)
    assert [w for w in drawing["warnings"] if w.endswith(": 3.")]
    numbered = [t for t in ezdxf.readfile(wanted.with_suffix(".dxf")).modelspace().query("TEXT[layer=='DIMENSIONS']")]
    assert sorted(t.dxf.text for t in numbered) == ["1", "2"]

    refused = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "output_path": "frame.pdf"})
    assert refused["code"] == "invalid_output_path"


DRILLED = """
from build123d import *
plate = Box(120, 80, 12)
for x, y in ((-50, -30), (50, -30), (-50, 30), (50, 30)):
    plate -= Pos(x, y, 0) * Cylinder(4.5, 12)
plate -= Pos(20, 10, 3) * Cylinder(5, 6)
plate -= Pos(-20, -10, -4) * Cylinder(4, 4)
plate -= Cylinder(8, 12) + Pos(0, 0, -4) * Cylinder(12, 4)
plate -= Pos(-50, 5, 0) * Rotation(0, 90, 0) * Cylinder(2.5, 20)
result = plate
"""


def test_a_hole_table_counts_from_the_corner_the_workshop_uses(workbench, tmp_path) -> None:
    """Zero at one corner, signs as that view shows them, and holes that open on the other side are named."""
    project_id = _project(DRILLED, "Drilled plate")

    def listed(corner):
        made = runtime.invoke_tool("cad.generate_drawing", {
            "project_id": project_id, "hole_table": corner, "output_path": str(tmp_path / f"{corner}.pdf")})
        return made, {h["hole"]: (h["view"], h["x_mm"], h["y_mm"], h["size"]) for h in made["drawing"]["hole_table"]}

    made, holes = listed("lower_left")
    assert holes == {
        "A1": ("top", 10, 10, "Ø9 THRU"), "A2": ("top", 10, 70, "Ø9 THRU"),
        "A3": ("top", 110, 10, "Ø9 THRU"), "A4": ("top", 110, 70, "Ø9 THRU"),
        "B1": ("top", 60, 40, "Ø16 THRU, CBORE Ø24 x 4 DEEP, FROM FAR SIDE"), "C1": ("top", 80, 50, "Ø10 x 6 DEEP"),
        "D1": ("top", 40, 30, "Ø8 x 4 DEEP, FROM FAR SIDE"),
        # Seen from the left the far edge of the plate is on the left.
        "E1": ("side", 35, 6, "Ø5 x 20 DEEP"),
    }
    assert [Path(p).suffix for p in made["user_files"]] == [".pdf", ".dxf", ".csv"]
    with open(made["user_files"][2], encoding="utf-8-sig", newline="") as table:
        rows = list(csv.DictReader(table))
    assert (rows[3]["hole"], rows[3]["x_mm"], rows[3]["y_mm"]) == ("A4", "110.0", "70.0")
    sizes, texts = _sheet(made["user_files"][1])
    assert sizes == [12, 80, 120] and {"A4", "110", "Ø9 THRU".replace("Ø", "%%c")} <= set(texts)

    assert listed("upper_right")[1]["C1"] == ("top", -40, -30, "Ø10 x 6 DEEP")


JIG = """
from build123d import *
plate = Box(130, 90, 16)
for x in (-50, 50):
    plate -= Pos(x, 20, 0) * Cylinder(7.5, 16)
plate.label = "jig_plate"
bush = Cylinder(7.5, 16) - Cylinder(4.5, 16)
bushes = [Pos(x, 20, 0) * bush for x in (-50, 50)]
for i, b in enumerate(bushes):
    b.label = f"bush_{i + 1}"
brace = Box(200, 30, 10) - Pos(-80, 0, 0) * Cylinder(4, 10) - Pos(60, 0, 0) * extrude(SlotOverall(50, 12), 5, both=True)
brace = Pos(0, 200, 60) * Rotation(0, 0, 37) * Rotation(20, 0, 0) * brace
brace.label = "brace"
result = Compound(children=[plate, *bushes, brace])
"""


def test_one_part_of_an_assembly_gets_its_own_drawing(workbench, tmp_path) -> None:
    """A drill jig left as one assembly sheet, and its plate could not be made from that."""
    project_id = _project(JIG, "Jig")

    def drawn(**asked):
        return runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, **asked})

    wanted = tmp_path / "plate.pdf"
    plate = drawn(part="Jig_Plate", hole_table="lower_left", output_path=str(wanted))
    assert [(h["x_mm"], h["y_mm"], h["size"]) for h in plate["drawing"]["hole_table"]] == [
        (15, 65, "Ø15 THRU"), (115, 65, "Ø15 THRU")]
    sizes, texts = _sheet(str(wanted.with_suffix(".dxf")))
    assert sizes == [16, 90, 130] and {"Jig_Plate", "Quantity: 1"} <= set(texts)

    # The parts list calls both bushes one part, and either name finds it.
    _, texts = _sheet(drawn(part="bush_2")["drawing"]["dxf_path"])
    assert {"Quantity: 2", "%%c9 THRU", "%%c15"} <= set(texts)

    # A brace that lies askew is drawn square, its slot with width, tolerance and length.
    brace = drawn(part="brace", fits=[{"diameter_mm": 12, "tolerance": "H9"}])["drawing"]
    sizes, texts = _sheet(brace["dxf_path"])
    assert {10, 30, 200} <= set(sizes) and brace["overall_size_mm"] in ([200, 30, 10], [30, 200, 10]), sizes
    assert {"SLOT 12 H9 x 50", "%%c8 THRU"} <= set(texts) and not brace["not_dimensioned"]

    missing = drawn(part="lid")
    assert missing["code"] == "drawing_failed" and "jig_plate, bush, brace" in missing["message"]
    assert drawn(part="brace", parts_list=True)["code"] == "drawing_failed"

    # The drawings of parts do not follow an edit, and the edit says so.
    assert "drawing" not in runtime.invoke_tool("cad.execute_build123d", {"project_id": project_id, "code": JIG})  # the same parts
    edited = runtime.invoke_tool("cad.execute_build123d", {"project_id": project_id, "code": JIG.replace("90, 16", "95, 16")})
    assert edited["drawing"]["status"] == "check_part_drawings" and "part-Jig_Plate" in edited["drawing"]["message"]


def test_the_distance_between_two_holes_stands_where_the_holes_are_seen(workbench) -> None:
    """A connecting rod got 12 and 152 from its edge, and its 140 ±0.05 only as a note."""
    project_id = _project("""
from build123d import *
result = Box(164, 24, 10) - [Pos(x, 0, 0) * Cylinder(6, 10) for x in (-70, 70)]
""", "Rod")
    asked = {"project_id": project_id, "notes": ["Centre distance 140 ±0.05"]}
    first = runtime.invoke_tool("cad.generate_drawing", asked)["drawing"]
    assert "diameter_mm 140, tolerance ±0.05" in first["warnings"][0]
    drawn = runtime.invoke_tool("cad.generate_drawing", {**asked, "fits": [{"diameter_mm": 140, "tolerance": "±0.05"}]})["drawing"]
    assert drawn["toleranced_lengths"][0]["view"] == "top" and not drawn["warnings"]
    assert sorted(drawn["dimensions_mm"]["top"]) == [12.0, 12.0, 140.0]  # 152 would close the chain
    # Without a tolerance it is an ordinary dimension.
    plain = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "fits": [{"diameter_mm": 140}]})["drawing"]
    assert sorted(plain["dimensions_mm"]["top"]) == [12.0, 12.0, 140.0] and "toleranced_lengths" not in plain


def test_the_diameters_of_a_shaft_stand_on_its_long_view(workbench) -> None:
    """Nine leaders met in the small end view, and keyways next to a step fell apart into two radii."""
    project_id = _project("""
from build123d import *
def step(x, long, r):
    return Pos(x + long / 2, 0, 0) * Rotation(0, 90, 0) * Cylinder(r, long)
result = step(0, 58, 19) + step(58, 18, 20) + step(76, 2, 19.8) + step(78, 10, 26) + step(88, 50, 22.5) + step(138, 34, 20)
result -= Pos(29, 0, 14) * extrude(SlotOverall(50, 10), 12)
result -= Pos(4, 0, 19) * Box(8, 40, 1)
""", "Shaft")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "fits": [{"diameter_mm": 40, "tolerance": "k5"}]})["drawing"]
    from ezdxf import readfile

    sheet = readfile(drawn["dxf_path"]).modelspace()
    at = {t.dxf.text: t.dxf.insert.x for t in sheet.query("TEXT")}
    assert at["%%c52"] > max(at[t] for t in ("%%c38", "2x %%c40 k5", "%%c39.6", "%%c45"))
    assert "SLOT 10 x 50" in at and not [t for t in at if t.startswith("2x R")]


def test_a_keyway_is_one_callout_with_its_width_class(workbench) -> None:
    """A shaft drawing gave a keyway as 2x R6 and left width and N9 to a note."""
    project_id = _project("""
from build123d import *
shaft = Rotation(0, 90, 0) * Cylinder(20, 120) - Pos(0, 0, 15) * extrude(SlotOverall(45, 12), 7)
result = shaft
""", "Shaft")
    made = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "fits": [{"diameter_mm": 40, "tolerance": "k6"}, {"diameter_mm": 12, "tolerance": "N9"}]})
    sizes, texts = _sheet(made["drawing"]["dxf_path"])
    assert {"SLOT 12 N9 x 45", "%%c40 k6"} <= set(texts) and not [t for t in texts if "R6" in t]
    # Keyway floor from the far side of the shaft, and the centre of the keyway's first end.
    assert {35, 43.5, 120} <= set(sizes) and 76.5 not in sizes


def _cells(path: Path) -> list[list]:
    """The sheet as Excel shows it before anything is measured: a formula as its text."""
    import zipfile
    from xml.etree import ElementTree

    name = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as zf:
        for member in zf.namelist():
            ElementTree.fromstring(zf.read(member))
        sheet = ElementTree.fromstring(zf.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.iter(f"{name}row"):
        cells = []
        for cell in row:
            if (formula := cell.find(f"{name}f")) is not None:
                cells.append("=" + formula.text)
            elif (value := cell.find(f"{name}v")) is not None:
                cells.append(float(value.text))
            else:
                cells.append("".join(cell.itertext()))
        rows.append(cells)
    return rows


PLATE = """
from build123d import *
plate = Pos(60, 40, 6) * Box(120, 80, 12)
plate -= Pos(40, 40, 6) * Cylinder(15, 12)
for x in (80, 100):
    plate -= Pos(x, 20, 6) * Cylinder(3.4, 12)
plate -= Pos(90, 60, 9) * Cylinder(5, 6)
plate = chamfer(plate.edges().filter_by(GeomType.CIRCLE).sort_by(SortBy.RADIUS)[-2:], 1)
plate.label = "plate"
result = plate
"""


def test_an_inspection_sheet_has_the_numbers_of_the_drawing_and_their_limits(workbench, tmp_path) -> None:
    """A first article needs a numbered drawing and a sheet to fill in, and neither could be made."""
    project_id = _project(PLATE, "Plate")
    wanted = tmp_path / "plate.pdf"
    asked = {"project_id": project_id, "inspection": True, "general_tolerance": "ISO 2768-mK", "output_path": str(wanted),
             "threads": [{"hole_diameter_mm": 6.8, "thread": "M8"}], "fits": [{"diameter_mm": 30, "tolerance": "H7"}]}
    made = runtime.invoke_tool("cad.generate_drawing", asked)
    assert str(tmp_path / "plate-inspection.xlsx") in made["user_files"], made
    rows = _cells(tmp_path / "plate-inspection.xlsx")
    head = next(i for i, row in enumerate(rows) if row and row[0] == "No.")
    sizes = [row for row in rows[head + 1:] if len(row) == len(rows[head]) and row[0]]
    assert len(sizes) == made["drawing"]["inspection"]["rows"] and "without_limits" not in made["drawing"]["inspection"]

    # Every number on the sheet is in a circle on the drawing, and the other way round.
    _, texts = _sheet(str(wanted.with_suffix(".dxf")))
    assert {re.sub("[a-z]$", "", row[0]) for row in sizes} == {t for t in texts if t.isdigit()}

    limits = {(row[2], row[3]): row[6:8] for row in sizes}
    assert "Fits in mm: 30 H7 = +0.021 / +0.000" in texts
    assert limits["Overall size along X", 120] == [119.7, 120.3]  # ISO 2768-1 m, over 30 up to 120
    assert limits["Overall size along Z", 12] == [11.8, 12.2]
    assert limits["Diameter", 30] == [30, 30.021]  # H7
    assert limits["Chamfer length", 1] == [0.8, 1.2] and limits["Chamfer angle", 45] == [44, 46]
    assert limits["Depth", 6] == [5.9, 6.1]
    threads = [row for row in sizes if row[2].startswith("Thread")]
    assert [(row[2], row[3], row[10]) for row in threads] == [("Thread, 1 of 2", "M8", "Gauge"), ("Thread, 2 of 2", "M8", "Gauge")]
    first = rows.index(sizes[0]) + 1
    assert sizes[0][9].startswith("=IF(") and f"I{first}:I{first}" in sizes[0][9]

    # Five pieces of a delivery have a column each, and each its own verdict.
    made = runtime.invoke_tool("cad.generate_drawing", {**asked, "inspection": 5})
    assert made["drawing"]["inspection"]["pieces"] == 5
    five = _cells(tmp_path / "plate-inspection.xlsx")
    assert five[head][8:14] == ["Piece 1", "Piece 2", "Piece 3", "Piece 4", "Piece 5", "Result"]
    whole = next(row for row in five if len(row) > 2 and row[2] == "Whole piece")
    assert all(cell.startswith("=IF(SUMPRODUCT(") for cell in whole[8:13])

    # With a hole table the names of the holes are the numbers, and each hole has its place to check.
    made = runtime.invoke_tool("cad.generate_drawing", {**asked, "hole_table": "lower_left", "threads": [], "output_path": str(wanted)})
    table = {row[0]: row[2:4] for row in _cells(Path(made["user_files"][-1])) if len(row) > 5}
    assert table["A1-X"] == ["Hole position along X", 40] and {"B1-X", "B1-Y", "B2-X"} <= set(table), table

    # Without a tolerance the limits are left to the engineer, and the answer says so.
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "inspection": True})
    assert made["drawing"]["inspection"]["without_limits"] and "general_tolerance" in made["drawing"]["warnings"][-1]
    assert runtime.invoke_tool("cad.generate_drawing", {**asked, "parts_list": True})["code"] == "drawing_failed"


def test_a_split_bore_takes_a_fit(workbench) -> None:
    """Half of a pipe clamp was drawn with R24.15, and the fit of its bore was refused."""
    project_id = _project("""
from build123d import *
result = Pos(0, 0, 16) * Box(90, 80, 32) - Pos(0, 0, 32) * Rotation(90, 0, 0) * Cylinder(24.15, 80)
""", "Clamp")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["drawing"]
    assert drawn["callouts"] == ["R24.15"]
    drawn = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "fits": [{"diameter_mm": 48.3, "tolerance": "H11"}]})["drawing"]
    assert drawn["callouts"] == ["Ø48.3 H11"]


def test_one_part_of_an_assembly_is_exported_alone(workbench, tmp_path) -> None:
    """An agent built two more projects to get one STEP file for each part."""
    from build123d import import_step

    project_id = _project(JIG.replace('"jig_plate"', '"Trägerplatte 板"'), "Jig")
    wanted = tmp_path / "plate.step"
    made = runtime.invoke_tool("cad.export_step", {"project_id": project_id, "part": "Trägerplatte 板", "output_path": str(wanted)})
    assert made["user_files"] == [str(wanted)], made
    alone = import_step(wanted)
    assert len(alone.solids()) == 1 and sorted(round(s) for s in alone.bounding_box().size) == [16, 90, 130]
    # build123d reads a space in a name as "_".
    assert wanted.read_bytes().isascii() and alone.label == "Trägerplatte_板"
    missing = runtime.invoke_tool("cad.export_step", {"project_id": project_id, "part": "lid", "output_path": str(tmp_path / "lid.step")})
    assert missing["code"] == "unknown_part" and "Trägerplatte 板" in missing["message"] and not (tmp_path / "lid.step").exists()


def test_one_of_several_equal_parts_is_exported_from_its_own_place(workbench, tmp_path) -> None:
    """Every copy came out at the place of the first, 28 mm off for two bolts of a real bracket."""
    from build123d import import_step

    project_id = _project("""
from build123d import *
plate = Box(100, 40, 10); plate.label = "plate"
pins = [Pos(x, 0, 10) * Cylinder(4, 10) for x in (-30, 0, 40)]
for i, pin in enumerate(pins, 1):
    pin.label = f"pin_{i}"
result = Compound(children=[plate, *pins])
""", "Pins")
    for part, x in (("pin_2", 0), ("pin_3", 40), ("body_003", 0), ("body_004", 40)):
        wanted = tmp_path / f"{part}.step"
        made = runtime.invoke_tool("cad.export_step", {"project_id": project_id, "part": part, "output_path": str(wanted)})
        assert made.get("user_files") == [str(wanted)], made
        assert import_step(wanted).bounding_box().center().X == pytest.approx(x, abs=1e-3), part


def test_assembly_instructions_show_each_step(workbench, tmp_path) -> None:
    """A worker was to get a manual with a picture per step, and the agent had no way to make one."""
    project_id = _project("""
from build123d import *
base = Box(100, 60, 10) - GridLocations(70, 30, 2, 2) * Cylinder(4.5, 10)
base.label = "base"
cover = Pos(0, 0, 10) * (Box(100, 60, 10) - GridLocations(70, 30, 2, 2) * Cylinder(4.5, 10))
cover.label = "cover"
parts = [base, cover]
for i, at in enumerate(GridLocations(70, 30, 2, 2), 1):
    bolt = at * (Cylinder(4, 30) + Pos(0, 0, 19) * Cylinder(6.5, 8))
    bolt.label = f"bolt_{i}"
    nut = at * Pos(0, 0, -9) * (Cylinder(6.5, 6) - Cylinder(4, 6))
    nut.label = f"nut_{i}"
    parts += [bolt, nut]
result = Compound(children=parts)
""", "Box")
    wanted = tmp_path / "manual.pdf"
    steps = [{"parts": ["base"], "text": "Lay the base on the bench."}, {"parts": ["cover"], "text": "把盖板放上去。"},
             {"parts": ["bolt"], "text": "Put in the bolts."}, {"parts": ["nut_1", "nut_2"], "text": "Tighten to 25 N·m."}]
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "assembly_steps": steps, "output_path": str(wanted)})
    assert made["status"] == "completed" and made["user_files"] == [str(wanted)], made
    assert wanted.read_bytes().startswith(b"%PDF")
    shown = made["instructions"]["steps"]
    assert [(s["from"], s["parts"]) for s in shown[1:]] == [(["+Z"], ["1x cover"]), (["+Z"], ["4x bolt"]), (["-Z"], ["2x nut"])]
    warnings = " ".join(made["instructions"]["warnings"])
    assert "no step" in warnings and "nut" in warnings and "no free" not in warnings

    # The bolts are in the way of the cover once their heads are on.
    wrong = [steps[0], {"parts": ["bolt", "nut"], "text": "Bolts first."}, {"parts": ["cover"], "text": "Then the cover."}]
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "assembly_steps": wrong})
    assert ["Step 3: cover" in w for w in made["instructions"]["warnings"]] == [True], made["instructions"]
    # A side that the agent gives is checked too.
    above = [*steps[:3], {**steps[3], "from": "+Z"}]
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "assembly_steps": above})
    assert any("cannot come from +Z" in w and "from -Z" in w for w in made["instructions"]["warnings"]), made["instructions"]
    # Parts that the model shows apart make pictures that show nothing fitted.
    project_id = _project("""
from build123d import *
one = Pos(-50, 0, 0) * Box(20, 20, 20); one.label = "one"
two = Pos(50, 0, 0) * Box(20, 20, 30); two.label = "two"
result = Compound(children=[one, two])
""", "Box")
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "assembly_steps": [
        {"parts": ["one"], "text": "Put it down."}, {"parts": ["two"], "text": "Glue it on."}]})
    assert any("nothing here touches" in w for w in made["instructions"]["warnings"]), made["instructions"]
    steps[0]["parts"] = ["one"]
    for bad, says in (([{"parts": ["lid"], "text": ""}], "one"), ([steps[0], steps[0]], "already fitted")):
        made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "assembly_steps": bad})
        assert made["code"] == "drawing_failed" and says in made["message"]


def test_an_exploded_view_takes_the_parts_off_in_order(workbench, tmp_path) -> None:
    """A maintenance manual needed one picture of all parts with their numbers; the agent only had step pictures."""
    from build123d import Box, Cylinder, GridLocations, Pos

    from app import assembly_guide

    holes = GridLocations(70, 30, 2, 2)
    drilled = [at * Cylinder(4.5, 10) for at in holes]
    parts = [Box(100, 60, 30) - [Pos(0, 0, 10) * d for d in drilled], Pos(0, 0, 16) * (Box(100, 60, 2) - Box(50, 20, 2) - drilled),
             Pos(0, 0, 22) * (Box(100, 60, 10) - drilled)]
    parts += [at * Pos(0, 0, 18) * (Cylinder(4, 22) + Pos(0, 0, 13) * Cylinder(6.5, 4)) for at in holes]
    parts.append(Pos(60, 0, 0) * Box(20, 20, 10))
    bodies = [assembly_guide.Body(part, i) for i, part in enumerate(parts)]
    shifts, ways, stuck = assembly_guide._explode(bodies, 5)
    assert not stuck and ways == ["", "+Z", "+Z", *["+Z"] * 4, "+X"]
    assert shifts[0] == (0, 0, 0) and shifts[7] == pytest.approx((5, 0, 0))
    # Each stops clear of the one below it: base, seal, cover, screws.
    ends = [(b.low[2] + s[2], b.high[2] + s[2]) for b, s in zip(bodies, shifts)]
    assert ends[1][0] == pytest.approx(20) and ends[2][0] == pytest.approx(ends[1][1] + 5) and ends[3][0] == pytest.approx(ends[2][1] + 5)

    project_id = _project("""
from build123d import *
base = Box(100, 60, 10) - Cylinder(5, 10); base.label = "base"
pin = Pos(0, 0, 10) * Cylinder(5, 30); pin.label = "pin"
result = Compound(children=[base, pin])
""", "Box")
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "exploded": True, "output_path": str(tmp_path / "view.pdf")})
    assert made["status"] == "completed" and made["user_files"] == [str(tmp_path / "view.pdf")], made
    assert [(p["item"], p["name"], p["quantity"]) for p in made["exploded"]["parts"]] == [(1, "base", 1), (2, "pin", 1)]
    assert made["exploded"]["warnings"] == []
    alone = _project("from build123d import *\nresult = Box(10, 10, 10)\nresult.label = 'one'\n", "Box")
    assert "two parts" in runtime.invoke_tool("cad.generate_drawing", {"project_id": alone, "exploded": True})["message"]


def test_a_round_lid_names_its_bolt_circle_and_groove_beside_the_hole_table(workbench) -> None:
    """The table gave eight odd coordinates and read the O-ring groove as a flat hole."""
    import ezdxf

    made = runtime.invoke_tool("cad.generate_drawing", {"hole_table": "lower_left", "project_id": _project("""
from build123d import *
lid = Cylinder(165, 20) - PolarLocations(152.5, 8) * Cylinder(4.5, 20) - Cylinder(20, 20)
lid -= Pos(0, 0, -8.65) * (Cylinder(140, 2.7) - Cylinder(135, 2.7))
result = lid
result.label = "lid"
""", "Cylinder")})["drawing"]
    assert {h["hole"][0]: h["size"] for h in made["hole_table"]} == {
        "A": "Ø9 THRU", "B": "Ø40 THRU", "C": "GROOVE Ø280 x 2.7 DEEP, FROM FAR SIDE"}
    space = ezdxf.readfile(made["dxf_path"]).modelspace()
    assert "A1 to A8: evenly spaced on a %%c305 bolt circle round X 165, Y 165." in [t.dxf.text for t in space.query("TEXT")]
    assert 152.5 in [round(c.dxf.radius, 3) for c in space.query('CIRCLE[layer=="CENTRE"]')]


def test_the_treads_of_steps_are_dimensioned_where_not_all_places_fit(workbench) -> None:
    sheet = runtime.invoke_tool("cad.generate_drawing", {"parts_list": True, "material": "Q235B 方管40x40x3 / 花纹钢板4mm", "project_id": _project("""
from build123d import *
parts = []
def add(label, size, at):
    parts.append(Pos(*at) * Box(*size, align=(Align.MIN, Align.MIN, Align.MIN))); parts[-1].label = label
for i, (y, top) in enumerate(((0, 200), (250, 400), (500, 600)), 1):
    add(f"tread_{i}", (700, 250, 4), (0, y, top - 4))
    for j, x in enumerate((0, 660)):
        add(f"rail_{i}_{j}", (40, 250, 30 + i), (x, y, top - 34 - i))
        add(f"post_{i}_{j}", (40, 40, top - 34 - i), (x, y, 0))
        add(f"brace_{i}_{j}", (40, 210, 20), (x, y + 40, 40 * i + 11 * j))
result = Compound(children=parts)
""", "Compound")})["drawing"]
    assert {200, 400, 600} <= set(sheet["dimensions_mm"]["front"]), sheet
    assert "other places of parts along Z in the front view" in sheet["not_dimensioned"]


def test_a_belt_pulley_places_its_grooves(workbench) -> None:
    """The sheet of a pulley gave the flanks as six cones and no groove had a place."""
    import ezdxf

    sheet = runtime.invoke_tool("cad.generate_drawing", {"revision": "B", "project_id": _project("""
from build123d import *
rim = Cylinder(60, 44, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Cylinder(10, 200)
rim += Pos(0, 0, 44) * (Cylinder(25, 10, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Cylinder(10, 200))
for z in (10, 22, 34):
    rim -= revolve(Plane.XZ * make_face(Polyline((48, z - 1), (48, z + 1), (60, z + 5), (60, z - 5), close=True)), Axis.Z)
result = rim
result.label = "pulley"
""", "Cylinder")})["drawing"]
    texts = [t.dxf.text for t in ezdxf.readfile(sheet["dxf_path"]).modelspace().query("TEXT")]
    assert "3x V GROOVE 36.9%%d, 12 APART" in texts and not any("CONE" in t for t in texts), texts
    assert any(t.startswith("V groove 36.9%%d: 10 wide at %%c120, 2 at %%c96. First middle 10 from the lower end") for t in texts), texts
    assert "Revision" in texts and "B" in texts and "Model revision" not in texts


def test_the_rollers_of_a_conveyor_get_their_pitch(workbench) -> None:
    sheet = runtime.invoke_tool("cad.generate_drawing", {"parts_list": True, "project_id": _project("""
from build123d import *
parts = [Pos(0, y, 0) * Box(800, 10, 60) for y in (-155, 155)]
for side, part in zip("LR", parts): part.label = "rail_" + side
for i in range(8):
    roller = Pos(-350 + 100 * i, 0, 10) * Rot(90, 0, 0) * Cylinder(25, 300); roller.label = f"roller_{i + 1}"; parts.append(roller)
result = Compound(children=parts)
""", "Compound")})["drawing"]
    assert {50, 700, 800} <= set(sheet["dimensions_mm"]["front"]), sheet


def test_equal_steps_of_a_stair_share_one_size(workbench) -> None:
    """A stair of 17 treads gave the height of every second one, for three of them."""
    sheet = runtime.invoke_tool("cad.generate_drawing", {"parts_list": True, "project_id": _project("""
from build123d import *
RISE, parts = 500 / 3, []
def add(label, size, at):
    parts.append(Pos(*at) * Box(*size, align=(Align.MIN, Align.MIN, Align.MIN))); parts[-1].label = label
for i in range(1, 11):
    add(f"tread_{i}", (900, 270, 5), (0, 270 * i, RISE * i - 5))
    add(f"bracket_{i}", (40, 200, 30 + i * i), (0, 270 * i, RISE * i - 35 - i * i))
    add(f"bar_{i}", (12, 12, 800 + 7 * i * i), (0, 270 * i, RISE * i))
add("floor", (900, 200, 10), (0, 0, 0))
result = Compound(children=parts)
""", "Compound")})["drawing"]
    assert {166.667, 1500.0} <= set(sheet["dimensions_mm"]["front"]), sheet
    assert not {333.333, 500.0} & set(sheet["dimensions_mm"]["front"])


def test_a_stack_of_turned_parts_keeps_its_diameters_in_the_parts_list(workbench) -> None:
    """Thirteen leaders ran to the one centre of a screw jack."""
    import ezdxf

    sheet = runtime.invoke_tool("cad.generate_drawing", {"parts_list": True, "project_id": _project("""
from build123d import *
foot = Pos(0, 0, 5) * Cylinder(60, 10)
tube = Pos(0, 0, 60) * (Cylinder(28, 100) - Cylinder(20, 100))
screw = Pos(0, 0, 70) * Cylinder(12, 120)
head = Pos(0, 0, 140) * Cylinder(22, 20)
foot.label, tube.label, screw.label, head.label = "foot", "tube", "screw", "head"
result = Compound(children=[foot, tube, screw, head])
""", "Compound")})["drawing"]
    texts = [t.dxf.text for t in ezdxf.readfile(sheet["dxf_path"]).modelspace().query("TEXT")]
    assert [t for t in texts if t.startswith("%%c") and " x " not in t] == ["%%c120"], texts
    assert {"Ø120 x 10", "Ø24 x 120", "Ø44 x 20"} <= {t.replace("%%c", "Ø").replace(", L=", " x ") for t in texts}, texts
    assert any("which their own drawings give" in n for n in sheet["not_dimensioned"])


def test_a_section_shows_the_inside(workbench) -> None:
    """Oil passages and stepped bores were only to be seen as dashed lines."""
    import ezdxf

    project_id = _project("""
from build123d import *
block = Box(100, 60, 40)
block -= Pos(-25, 0, 10) * Cylinder(8, 20) + Pos(-25, 0, -10) * Cylinder(5, 20)
block -= Pos(30, 0, 15) * Cylinder(3, 10)
result = block
""", "Block")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "section": "side"})["drawing"]
    sheet = drawn
    assert sheet["section"] == {"parallel_to": "side", "at_mm": -25.0, "axis": "X"}, drawn
    space = ezdxf.readfile(drawn["dxf_path"]).modelspace()
    [*hatches] = space.query("HATCH")
    # 60 x 40 less the Ø16 x 20 and Ø10 x 20 bore, at the scale of the sheet.
    areas = []
    for hatch in hatches:
        for path in hatch.paths.external_paths():
            points = [v[:2] for v in path.vertices]
            areas.append(abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1]))) / 2)
    assert sum(areas) == pytest.approx(60 * 40 - 16 * 20 - 10 * 20, rel=1e-3)
    texts = [t.dxf.text for t in space.query("TEXT")]
    assert "A-A" in texts and texts.count("A") == 2

    at = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "section": "side 30"})["drawing"]["section"]
    assert at["at_mm"] == 30.0
    for bad, says in (("back", "front"), ("side 80", "does not meet"), ("side -80", "does not cut")):
        made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "section": bad})
        assert made["code"] == "drawing_failed" and says in made["message"], made


def test_a_part_of_several_solids_is_drawn_and_numbered(workbench) -> None:
    """A workbench of slotted profiles got no instructions, and no item number for its legs."""
    project_id = _project("""
from build123d import *
parts = []
for i in range(2):
    leg = Pos(-80 + 160 * i, 0, 0) * (Box(40, 40, 200) - Box(50, 6, 210))
    leg.label = f"leg_{i + 1}"
    parts.append(leg)
top = Pos(0, 0, 105) * Box(200, 60, 10)
top.label = "top"
result = Compound(children=[*parts, top])
""", "Bench")
    steps = [{"parts": ["leg_1", "leg_2"], "text": "Stand the legs up."}, {"parts": ["top"], "text": "Put the top on."}]
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "assembly_steps": steps})
    assert made["status"] == "completed" and made["instructions"]["steps"][0]["parts"] == ["2x leg"], made
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "parts_list": True})["drawing"]
    assert not any("No item number" in w for w in drawn["warnings"]), drawn["warnings"]
    alone = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "part": "leg"})
    assert alone["drawing"]["overall_size_mm"] == [40.0, 40.0, 200.0], alone


def test_a_gusset_is_dimensioned_where_its_slope_ends(workbench) -> None:
    """A motor bracket went out with two gussets whose legs nobody could read off."""
    project_id = _project("""
from build123d import *
wall = Box(20, 200, 300, align=(Align.MIN, Align.CENTER, Align.MAX))
shelf = Box(270, 200, 20, align=(Align.MIN, Align.CENTER, Align.MAX))
rib = Pos(20, 5, -20) * extrude(Plane.XZ * make_face(Polyline((0, 0), (200, 0), (0, -120), close=True)), 10)
result = wall + shelf + rib
""", "Bracket")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["drawing"]
    assert {220.0, 160.0} <= set(drawn["dimensions_mm"]["front"]) and drawn["not_dimensioned"] == [], drawn


def test_an_assembly_gives_the_places_of_its_holes(workbench) -> None:
    """The 1500 mm between the lower eyes of a lifting beam were neither drawn nor reported."""
    project_id = _project("""
from build123d import *
beam = Box(1700, 80, 120); beam.label = "beam"
parts = [beam]
for name, x, z, wide in (("low_1", -750, -90, 60), ("low_2", 750, -90, 64), ("top", 0, 90, 100)):
    eye = Pos(x, 0, z) * (Box(wide, 12, 60) - Rot(90, 0, 0) * Cylinder(8, 20))
    eye.label = name
    parts.append(eye)
for i, x in enumerate((-400, -200, 200, 400)):
    pad = Pos(x, 0, 62) * Box(50 + i, 60, 4); pad.label = f"pad{'abcd'[i]}"; parts.append(pad)
result = Compound(children=parts)
""", "Beam")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "parts_list": True})["drawing"]
    assert {100.0, 850.0, 1600.0, 1700.0} <= set(drawn["dimensions_mm"]["front"]), drawn["dimensions_mm"]


def test_a_ladder_gives_the_step_of_its_rungs_and_the_heights_of_its_brackets(workbench) -> None:
    """Ten rungs are more than one side of a view takes; their spacing was only reported as missing."""
    project_id = _project("""
from build123d import *
parts = []
for side, x in (("left", -240), ("right", 240)):
    bar = Pos(x, 0, 2050) * Box(10, 60, 4100)
    for i in range(10):
        bar -= Pos(x, 0, 300 * (i + 1)) * Rot(0, 90, 0) * Cylinder(12.5, 20)
    bar.label = f"stringer_{side}"; parts.append(bar)
    for i, z in enumerate((450, 1650, 2850, 3850)):
        arm = Pos(x * 1.05, 100, z) * Box(10, 200, 50); arm.label = f"bracket_{side}_{i}"; parts.append(arm)
for i in range(10):
    rung = Pos(0, 0, 300 * (i + 1)) * Rot(0, 90, 0) * Cylinder(12.5, 480); rung.label = f"rung_{i}"; parts.append(rung)
result = Compound(children=parts)
""", "Ladder")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "parts_list": True})["drawing"]
    assert {450.0, 1650.0, 2850.0, 3850.0, 4100.0} <= set(drawn["dimensions_mm"]["front"]), drawn["dimensions_mm"]
    assert {300.0, 2700.0} <= set(drawn["dimensions_mm"]["side"]), drawn["dimensions_mm"]
    _, texts = _sheet(drawn["dxf_path"])
    assert "Sizes along Z in the front view go to the middle of the parts." in texts
    import ezdxf

    assert drawn["sheet"] == "A2", "the ladder is 11 mm wide on A3"
    assert runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "parts_list": True, "sheet": "A3"})["drawing"]["sheet"] == "A3"
    assert "9x 300 (= <>)" in {d.dxf.text for d in ezdxf.readfile(drawn["dxf_path"]).modelspace().query("DIMENSION")}


def test_a_threaded_port_with_a_narrower_passage(workbench) -> None:
    """A valve block: the thread is in the wide part of the hole, and the right thread was refused."""
    project_id = _project("""
from build123d import *
result = Box(80, 60, 50) - Pos(0, 0, 17) * Cylinder(7.5, 16) - Pos(0, 0, 5) * Cylinder(4, 20)
""", "Block")
    asked = {"project_id": project_id, "threads": [{"hole_diameter_mm": 15, "thread": "G3/8"}]}
    _, texts = _sheet(runtime.invoke_tool("cad.generate_drawing", asked)["drawing"]["dxf_path"])
    assert "%%c8 x 30 DEEP, G3/8, DRILL %%c15 x 16 DEEP" in texts


def test_a_perforated_guard_is_drawn_in_time(workbench) -> None:
    """A bent guard with 312 vent holes ran into the limit of 180 s; time grew with the square of the holes."""
    from time import monotonic

    project_id = _project("""
from build123d import *
result = Box(400, 200, 1.5) + Pos(-199.25, 0, 25) * Box(1.5, 200, 50)
result -= GridLocations(14, 14, 26, 12) * Cylinder(3, 10)
""", "Guard")
    begun = monotonic()
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["drawing"]
    assert "312x Ø6 THRU" in drawn["callouts"] and monotonic() - begun < 60, drawn["callouts"]


def test_a_shaft_is_drawn_lying(workbench) -> None:
    project_id = _project("""
from build123d import *
result = Cylinder(20, 300) + Pos(0, 0, 20) * Cylinder(25, 200)
""", "Shaft")
    asked = {"project_id": project_id, "fits": [{"diameter_mm": 200, "tolerance": "+0.1/0", "axis": "Z"}]}
    drawn = runtime.invoke_tool("cad.generate_drawing", asked)["drawing"]
    assert drawn["overall_size_mm"] == [300.0, 50.0, 50.0] and "lies_along" in drawn, drawn
    assert drawn["toleranced_lengths"][0]["view"] == "front"


def test_the_depth_of_a_keyway_is_given_from_its_own_seat(workbench) -> None:
    """It was given from the thickest step, where no micrometer reaches it."""
    project_id = _project("""
from build123d import *
result = Cylinder(16, 120) + Pos(0, 0, -80) * Cylinder(10, 40) + Pos(0, 0, 80) * Cylinder(12, 40)
result -= Pos(6.5 + 5, 0, -80) * Box(10, 6, 24)
result -= [Pos(s * 15, 0, 90) * Box(10, 40, 10) for s in (1, -1)]
""", "Shaft")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["drawing"]
    lengths = [size for sizes in drawn["dimensions_mm"].values() for size in sizes]
    assert 16.5 in lengths and 22.5 not in lengths, drawn["dimensions_mm"]
    assert 20.0 in lengths and not {6.0, 26.0} & set(lengths), drawn["dimensions_mm"]  # across the two flats


def test_cones_and_evenly_spaced_gaps_are_dimensioned(workbench) -> None:
    """The drafted walls of a casting had no diameter; every gap of a sprocket got its own two distances."""
    casting = _project("""
from build123d import *
result = Cone(50, 48, 30, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Cone(20, 21, 30, align=(Align.CENTER, Align.CENTER, Align.MIN))
""", "Casting")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": casting})["drawing"]
    assert set(drawn["callouts"]) == {"CONE Ø100 TO Ø96 x 30", "FROM THIS SIDE: CONE Ø42 TO Ø40 x 30 THRU"}
    assert not drawn["not_dimensioned"]
    knob = _project("""
from build123d import *
result = Cylinder(40, 12) - Cylinder(6, 12) - PolarLocations(40, 7) * Cylinder(8, 12)
""", "Knob")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": knob})["drawing"]
    assert "7x R8 ON Ø80" in drawn["callouts"], drawn["callouts"]
    assert len(drawn["dimensions_mm"]["top"]) <= 2, drawn["dimensions_mm"]


def test_a_material_that_names_its_parts_is_theirs_alone(workbench) -> None:
    project_id = _project("""
from build123d import *
frame = Box(100, 60, 10); frame.label = "frame"
flange = Pos(0, 0, 10) * Box(40, 40, 10); flange.label = "flange"
cups = [Pos(x, 0, -15) * Cylinder(8, 20) for x in (-30, 30)]
for i, cup in enumerate(cups, 1):
    cup.label = f"cup_{i}"
result = Compound(children=[frame, flange, *cups])
""", "Gripper")
    drawn = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "parts_list": True, "material": "6061 (frame, flange)"})["drawing"]
    _, texts = _sheet(drawn["dxf_path"])
    assert sum("6061" in t for t in texts) == 3, texts  # the two parts and the title block
    listed = runtime.invoke_tool("generate_bom", {
        "project_id": project_id, "material": "Al6061-T6",
        "extra_items": [{"part_name": "cup_1", "quantity": 2, "designation": "Suction cup 50", "material": "NBR"}]})["items"]
    rows = {item["part_name"]: item for item in listed}
    assert set(rows) == {"frame", "flange", "cup"} and rows["flange"]["unit_weight_kg"] > 0
    assert rows["cup"]["material"] == "NBR" and rows["cup"]["quantity"] == 2 and "unit_weight_kg" not in rows["cup"]


def test_a_sheet_in_inches(workbench) -> None:
    """For a customer in the US: decimal inches with three places and no zero before the point."""
    project_id = _project("""
from build123d import *
result = Box(101.6, 50.8, 12.7) - [Pos(x, 0, 0) * Cylinder(6.35, 20) for x in (-38.1, 38.1)]
""", "Plate")
    drawn = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "units": "inch", "projection": "third_angle",
        "fits": [{"diameter_mm": 12.7, "tolerance": "+.002/0"}]})["drawing"]
    assert drawn["callouts"] == ["2x Ø.500 +.002/0 THRU"] and drawn["overall_size_mm"] == [101.6, 50.8, 12.7]
    _, texts = _sheet(drawn["dxf_path"])
    assert any("inch" in t for t in texts), texts
    shown = {text.dxf.text for dim in ezdxf.readfile(drawn["dxf_path"]).modelspace().query("DIMENSION")
             for text in dim.get_geometry_block().query("TEXT MTEXT")}
    assert {"4.000", "2.000", "3.500", "1.000", ".500"} <= {t.strip() for t in shown}, shown


def test_a_long_callout_takes_two_lines(workbench) -> None:
    """One line of 200 mm halved the scale of the whole sheet."""
    project_id = _project("""
from build123d import *
result = Cylinder(55, 10) + Pos(0, 0, 12) * Cylinder(30, 14) - Cylinder(22, 60)
with BuildPart() as screws:
    with PolarLocations(42, 4, 45):
        Cylinder(4.5, 40)
        with Locations((0, 0, 2.75)):
            Cone(4.5, 9, 4.5)
result -= screws.part
""", "Cover")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["drawing"]
    assert drawn["scale"] == "1:1", drawn
    text = next((c for c in drawn["callouts"] if c.startswith("4x")), None); assert text, drawn["callouts"]
    _, texts = _sheet(drawn["dxf_path"])
    first = next(t for t in texts if t.startswith("4x"))
    assert len(first) < len(text) and any("ON %%c84 BOLT CIRCLE" in t and t != first for t in texts), texts


def test_item_numbers_do_not_cover_each_other() -> None:
    from app.assembly_guide import _apart

    wanted = [(0, 0), (3, 1), (0, 2), (200, 1)]
    placed = _apart(wanted)
    assert placed[3] == (200, 1) and [x for x, _ in placed] == [x for x, _ in wanted]
    assert all(abs(a[1] - b[1]) > 21 for i, a in enumerate(placed[:3]) for b in placed[:i])


def test_a_long_material_goes_into_the_notes(workbench) -> None:
    """A drill jig's material ran to a line, and was drawn too small to read in the title and in every row."""
    import ezdxf

    project_id = _project("""
from build123d import *
plate = Box(80, 60, 10); plate.label = "plate"
parts = [plate]
for i in range(4):
    pin = Pos(-30 + 20 * i, 0, 13) * Cylinder(3, 16); pin.label = f"dowel_6x16_{i + 1}"
    parts.append(pin)
result = Compound(children=parts)
""", "Jig")
    long = "S355J2+N acc. to EN 10025-2, stress relieved, blackened, certificate 3.1 to EN 10204"
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "parts_list": True, "material": long, "general_tolerance": "ISO 2768-mK"})["drawing"]
    assert [(p["name"], p["quantity"]) for p in drawn["parts_list"]] == [("plate", 1), ("dowel_6x16", 4)], drawn["parts_list"]
    texts = [t.dxf.text for t in ezdxf.readfile(drawn["dxf_path"]).modelspace().query("TEXT")]
    assert "See notes" in texts and long not in texts and "ISO 2768-mK" in texts
    assert sum(t.startswith("Material: S355J2+N") for t in texts) == 1


def test_names_in_chinese_instructions_stay_whole() -> None:
    from app.assembly_guide import _wrap

    text = "将方形板 body_007(37×37×4 mm)放在垫片 body_009 上，四边对齐，压平到位。"
    lines = _wrap(text, 43)
    assert len(lines) > 1 and not any(line[0] in "，。" for line in lines)
    assert "".join(lines).replace(" ", "") == text.replace(" ", "")
    assert all(any(name in line for line in lines) for name in ("body_007(37×37×4", "body_009"))
    assert _wrap("Lay the base on the bench.", 12) == ["Lay the base", "on the", "bench."]


def test_crossing_passages_of_a_valve_block_are_sized(workbench) -> None:
    """The ports of a hydraulic block had no size on its drawing, and their thread was refused."""
    project_id = _project("""
from build123d import *
block = Box(100, 60, 40)
for x in (-25, 25):
    block -= Pos(x, -23, 0) * Rotation(90, 0, 0) * Cylinder(5.9, 14) + Pos(x, -10, 0) * Rotation(90, 0, 0) * Cylinder(4, 40)
    block -= Pos(x, 10, 13) * Cylinder(5.9, 14) + Pos(x, 10, 10) * Cylinder(4, 20)
result = block
""", "Valve block")
    drawn = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "inspection": True, "general_tolerance": "ISO 2768-m",
                                                        "threads": [{"hole_diameter_mm": 11.8, "thread": "G1/4"}]})["drawing"]
    assert sorted(drawn["callouts"]) == ["2x G1/4, DRILL Ø11.8 x 14 DEEP, Ø8 x 20 DEEP INTO CROSS HOLE",
                                         "2x G1/4, DRILL Ø11.8 x 14 DEEP, Ø8 x 40 DEEP INTO CROSS HOLE"]
    assert not drawn["not_dimensioned"] and "without_limits" not in drawn["inspection"]


def _sheet_of(project_id: str, **options) -> dict:
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, **options})
    assert made["status"] == "completed", made
    return made["drawing"]


def test_a_length_takes_a_tolerance_and_the_chain_stays_open(workbench, tmp_path) -> None:
    """A circlip shaft: two grooves 1.3 wide and a collar of the same 1.3 behind the second."""
    project_id = _project("""
from build123d import *
def ring(x):
    return Pos(x, 0, 0) * Rot(0, 90, 0) * (Cylinder(12, 1.3, align=(Align.CENTER, Align.CENTER, Align.MIN))
                                          - Cylinder(9.5, 1.3, align=(Align.CENTER, Align.CENTER, Align.MIN)))
result = Rot(0, 90, 0) * Cylinder(10, 101.3, align=(Align.CENTER, Align.CENTER, Align.MIN)) - ring(40) - ring(98.7)
result.label = "shaft"
""")
    fits = [{"diameter_mm": 1.3, "tolerance": "+0.14/0"}, {"diameter_mm": 57.4, "tolerance": "±0.04"}]
    sheet = _sheet_of(project_id, fits=fits, inspection=True, general_tolerance="ISO 2768-m")
    assert [t["length"] for t in sheet["toleranced_lengths"]] == ["2x 1.3 +0.14/0", "57.4 ±0.04"]
    # 41.3, 98.7 and 100 follow from these; giving them too would contradict the tolerances.
    assert sheet["dimensions_mm"]["front"] == [1.3, 40, 57.4, 101.3]
    rows = [row for row in _cells(Path(sheet["xlsx_path"])) if len(row) > 7 and row[3] in (1.3, 57.4)]
    assert [(row[3], row[6], row[7]) for row in rows] == [(1.3, 1.3, 1.44), (1.3, 1.3, 1.44), (57.4, 57.36, 57.44)]

    for wrong, said in ((57.3, "has no place"), (1.3, "more than once")):
        refused = runtime.invoke_tool("cad.generate_drawing", {
            "project_id": project_id, "fits": [{"diameter_mm": wrong, "tolerance": "±0.1"}]})
        assert refused["status"] == "error" and said in refused["message"], refused


def test_bores_behind_a_rim_and_holes_in_a_housing_are_sized(workbench) -> None:
    """A belt pulley with a web between two recesses, and a box with holes in its walls."""
    pulley = _sheet_of(_project("""
from build123d import *
body = Cylinder(60, 40) - Pos(0, 0, 15) * (Cylinder(50, 10) - Cylinder(20, 10)) - Pos(0, 0, -15) * (Cylinder(50, 10) - Cylinder(20, 10))
body -= Cylinder(10, 40)
for at in PolarLocations(35, 6):
    body -= at * Cylinder(8, 40)
groove = Polyline((60.01, -6), (60.01, 6), (50.5, 2), (50.5, -2), (60.01, -6))
body -= revolve(make_face(Plane.XZ * groove), Axis.Z)
result = body
result.label = "pulley"
"""))
    said = " | ".join(pulley["callouts"])
    assert "Ø20 THRU" in said and "6x Ø16 THRU ON Ø70 BOLT CIRCLE" in said
    assert "Ø100 x 10 DEEP" in said and "Ø100 x 10 DEEP, FROM FAR SIDE" in said
    assert not re.search(r"x \d+(\.\d+)?°", said)  # the flank of a belt groove is no chamfer

    box = _sheet_of(_project("""
from build123d import *
body = Box(100, 80, 60) - Box(90, 70, 50)
body -= Pos(0, 0, 30) * Cylinder(5, 20) + Pos(30, 0, 0) * Cylinder(4, 80)
result = body
result.label = "box"
"""))
    assert {"Ø10 THRU ONE WALL", "Ø8 THRU BOTH WALLS"} <= set(box["callouts"])


def test_a_machine_gets_an_outline_drawing(workbench) -> None:
    """More bores than a sheet can hold, nearly all inside: only the flange that is seen has sizes."""
    sheet = _sheet_of(_project("""
from build123d import *
cover = Pos(0, 0, 25) * Box(120, 100, 10) - GridLocations(100, 80, 2, 2).locations[0] * Pos(0, 0, 25) * Cylinder(4, 10)
cover.label = "cover"
inside = [Pos(x * 10 - 45, y * 10 - 25, 0) * (Cylinder(2 + (x + y) / 10, 30) - Cylinder(1 + (x + y) / 20, 30)) for x in range(10) for y in range(5)]
for i, pin in enumerate(inside):
    pin.label = f"pin_{i}"
result = Compound(children=[cover, *inside])
"""))
    assert sheet["callouts"] == ["Ø8 THRU"] and sheet["overall_size_mm"] == [120, 100, 45]
    assert "not seen from outside" in sheet["not_dimensioned"][0]


def test_a_corrected_document_takes_the_place_of_the_old_one(workbench, tmp_path) -> None:
    project_id, wanted = _project(), tmp_path / "desk" / "sheet.pdf"
    ask = {"project_id": project_id, "output_path": str(wanted)}
    wanted.parent.mkdir()
    runtime.invoke_tool("cad.generate_drawing", {**ask, "title": "Brackt"})
    old = wanted.read_bytes()
    again = runtime.invoke_tool("cad.generate_drawing", {**ask, "title": "Bracket"})
    assert again["replaced_our_earlier_version"][0] == str(wanted) and wanted.read_bytes() != old
    assert sorted(p.name for p in wanted.parent.iterdir()) == ["sheet.dxf", "sheet.pdf"]

    wanted.write_bytes(b"signed by the user")
    third = runtime.invoke_tool("cad.generate_drawing", {**ask, "title": "Bracket 3"})
    assert wanted.read_bytes() == b"signed by the user" and str(wanted.with_name("sheet-2.pdf")) in third["user_files"]


def test_rows_of_equal_holes_share_a_line_of_the_hole_table(workbench) -> None:
    """A switch-cabinet plate with 46 holes: 46 lines ran off the top of the sheet and the plate was drawn at 1:10."""
    project_id = _project("""
from build123d import *
result = Box(400, 600, 3, align=Align.MIN)
for x in (20, 380):
    for y in (20, 580):
        result -= Pos(x, y, 1.5) * Cylinder(4.5, 3)
for i in range(12):
    result -= Pos(35 + 30 * i, 100, 1.5) * Cylinder(2.7, 3)
for i in range(15):
    for y in (270, 430):
        result -= Pos(25 + 25 * i, y, 1.5) * Cylinder(2.75, 3)
result.label = "plate"
""")
    heads = ["Type", "Length", "Holes"]
    made = runtime.invoke_tool("cad.generate_drawing", {
        "project_id": project_id, "hole_table": "lower_left", "size_table": [heads, ["S", "600", "46"], ["L", "900", "76"]]})
    drawing = made["drawing"]
    assert (drawing["sheet"], drawing["scale"]) == ("A3", "1:4")
    places = {h["hole"]: (h["x_mm"], h["y_mm"]) for h in drawing["hole_table"]}  # the CSV still lists every hole
    assert len(places) == 46 and places["A4"] == (380, 580) and places["C15"] == (375, 270) and places["C16"] == (25, 430)
    _, texts = _sheet(drawing["dxf_path"])
    for line in (["B1-B12", "35 to 365", "100", "12x %%c5.4 THRU, PITCH 30"], ["C16-C30", "25 to 375", "430", "15x %%c5.5 THRU, PITCH 25"],
                 heads, ["L", "900", "76"]):
        assert set(line) <= set(texts)
    assert "B2" not in texts and {"B1", "B12"} <= set(texts)
    assert not [t for t in texts if t.startswith("[")]


FORK = """
from build123d import *
fork = Cylinder(18, 80, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Pos(0, 0, 65) * Box(20, 72, 30)
fork -= Pos(0, 0, 65) * Rot(0, 90, 0) * Cylinder(6, 72)
result = fork
"""


def test_the_pin_hole_of_a_round_fork_takes_its_fit(workbench) -> None:
    """Its ends lie on the round of the bar; the sheet called it irregular and refused H7."""
    drawing = _sheet_of(_project(FORK),
                        fits=[{"diameter_mm": 12, "tolerance": "H7"}])
    assert "Ø12 H7 THRU BOTH WALLS" in drawing["callouts"] and drawing["not_dimensioned"] == []


def test_a_thread_that_breaks_out_of_the_part_is_named(workbench) -> None:
    """M4 from the side into a ring: impossible at 3 mm thickness, sound at 8 mm."""
    ring = "from build123d import *\nresult = Cylinder(16, {}) - Cylinder(10, 9) - Pos(13, 0, 0) * Rot(0, 90, 0) * Cylinder(1.65, 8)"
    asked = {"threads": [{"hole_diameter_mm": 3.3, "thread": "M4"}]}
    thin, thick = (_sheet_of(_project(ring.format(t)), **asked)["warnings"] for t in (3, 8))
    assert len(thin) == 1 and thin[0].startswith("M4 breaks out of the part") and thick == []


def test_a_sheet_full_of_text_with_a_tiny_part_is_refused(workbench) -> None:
    project_id = _project("""
from build123d import *
result = Box(90, 60, 8)
for i, place in enumerate(GridLocations(14, 14, 6, 4)):
    result -= place * Cylinder(1 + i / 12, 8)
result.label = "plate"
""")
    small = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "sheet": "A4", "hole_table": "lower_left"})
    assert small["status"] == "error" and "larger sheet" in small["message"]
    assert _sheet_of(project_id, hole_table="lower_left")["sheet"] == "A3"
    assert _sheet_of(project_id, sheet="A3", hole_table="lower_left")["scale"] in ("2:1", "1:1", "1:2")


def test_welds_are_measured_where_the_parts_touch(workbench) -> None:
    """Lengths by hand: a 40 mm post on a plate has 4 x 40 mm; a plate edge flush with another is a butt weld."""
    project_id = _project("""
from build123d import *
plate = Pos(0, 0, 5) * Box(200, 200, 10); plate.label = "plate"
posts = []
for i, x in enumerate((-60, 60)):
    post = Pos(x, 0, 60) * (Box(40, 40, 100) - Box(34, 34, 100)); post.label = f"post_{i + 1}"; posts.append(post)
strip = Pos(0, 125, 5) * Box(200, 50, 10); strip.label = "strip"
pad = Pos(0, 0, -5) * Box(50, 50, 10); pad.label = "pad"
result = Compound(children=[plate, *posts, strip, pad])
""")
    sheet = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "welds": [
        {"throat_mm": 4, "parts": ["post_1"]}, {"throat_mm": 3}, {"throat_mm": 0, "parts": ["pad"]}]})["drawing"]
    assert [(w["kind"], w.get("throat_mm"), w["places"], w["length_mm"]) for w in sheet["welds"]] == [
        ("fillet", 4, 2, 160), ("butt", None, 1, 420)]
    assert sheet["weld_length_mm"] == {"fillet": 320, "butt": 420}
    _, texts = _sheet(sheet["dxf_path"])
    assert "2x a4 ◺ 160" in texts and "‖ 420" in texts
    refused = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "welds": [{"throat_mm": 3, "parts": ["beam"]}]})
    assert refused["status"] == "error" and "No part is called beam" in refused["message"]


def test_a_bent_sheet_shows_its_flat_pattern(workbench) -> None:
    """An angle 2 mm thick, legs 50 and 40 outside, inner radius 2: 46 + 36 + pi/2 * (2 + K * 2)."""
    project_id = _project("""
from build123d import *
outline = make_face(Polyline((0, 0), (50, 0), (50, 2), (2, 2), (2, 40), (0, 40), close=True))
part = extrude(outline, 80)
part = fillet(part.edges().filter_by(Axis.Z).filter_by(lambda e: (e.center() - Vector(2, 2, 40)).length < 0.1), 2)
part = fillet(part.edges().filter_by(Axis.Z).filter_by(lambda e: (e.center() - Vector(0, 0, 40)).length < 0.1), 4)
result = part - Pos(30, 0, 40) * Rot(90, 0, 0) * Cylinder(5, 20)
result.label = "angle"
""")
    sheet = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "k_factor": 0.4})["drawing"]
    flat = sheet["flat_pattern"]
    assert sorted(flat["size_mm"]) == pytest.approx([80, 46 + 36 + 1.5708 * 2.8], abs=0.02)
    sizes, texts = _sheet(sheet["dxf_path"])
    assert 86.4 in sizes  # measured in the DXF although the pattern has its own scale
    assert any(text.startswith("FLAT PATTERN") for text in texts) and any("90°" in text or "90%%d" in text for text in texts)
    assert 2 not in sizes and 48 not in sizes and not any(text.startswith("R") for text in sheet["callouts"])


def test_a_machine_shows_the_holes_of_its_far_side(workbench) -> None:
    sheet = _sheet_of(_project("""
from build123d import *
base = Pos(0, 0, -25) * Box(120, 100, 10) - Pos(0, 0, -28) * Cylinder(15, 4)
for spot in PolarLocations(40, 6).locations:
    base -= spot * Pos(0, 0, -28) * Cylinder(3, 4)
base.label = "base"
inside = [Pos(x * 10 - 45, y * 10 - 25, 0) * (Cylinder(2 + (x + y) / 10, 30) - Cylinder(1 + (x + y) / 20, 30)) for x in range(10) for y in range(5)]
cover = Pos(0, 0, 20) * Box(120, 100, 10); cover.label = "cover"
for i, pin in enumerate(inside):
    pin.label = f"pin_{i}"
result = Compound(children=[base, cover, *inside])
"""))
    assert sheet["extra_view"] == "view from below"
    assert sorted(sheet["callouts"]) == ["6x Ø6 x 4 DEEP ON Ø80 BOLT CIRCLE", "Ø30 x 4 DEEP"]


def test_a_gear_gets_diameters_and_its_number_of_teeth(workbench) -> None:
    project_id = _project("""
from build123d import *
result = spur_gear(2, 24, 15, bore=20, key_width=6, key_depth=2.8); result.label = "gear"
""")
    sheet = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id})["drawing"]
    _, texts = _sheet(sheet["dxf_path"])
    assert {"%%c52 OVER 24 TEETH", "%%c43"} <= set(texts) and not any(t.startswith("R") for t in texts)
    assert len(sheet["not_dimensioned"]) == 1 and "24 teeth" in sheet["not_dimensioned"][0]


def test_an_outside_thread_is_named_on_the_round_it_is_cut_on(workbench) -> None:
    project_id = _project("""
from build123d import *
stud = Cylinder(10, 30) + Pos(0, 0, 35) * Cylinder(13, 40) + Pos(0, 0, 65) * Cylinder(10.4775, 20) - Pos(0, 0, 65) * Cylinder(8, 20)
result = stud
result.label = "stud"
""")
    made = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "inspection": True, "threads": [
        {"hole_diameter_mm": 20, "thread": "M20x1.5"}, {"hole_diameter_mm": 20.955, "thread": "R1/2"}]})
    callouts = made["drawing"]["callouts"]
    assert any("M20x1.5, OUTSIDE Ø20" in text for text in callouts) and any("R1/2, OUTSIDE Ø20.95" in text for text in callouts)
    assert not any("DRILL" in text for text in callouts)
    # The bore of the stub is no drill for a 1/2 inch pipe thread.
    refused = runtime.invoke_tool("cad.generate_drawing", {"project_id": project_id, "threads": [{"hole_diameter_mm": 16, "thread": "R1/2"}]})
    assert refused["status"] == "error" and "outside thread" in refused["message"]


def test_the_reply_for_a_plate_names_the_file_for_the_cutter(workbench) -> None:
    plate = _project("""
from build123d import *
result = Box(200, 100, 6) - Pos(50, 0, 0) * Cylinder(9, 6)
result.label = "plate"
""")
    sheet = runtime.invoke_tool("cad.generate_drawing", {"project_id": plate})["drawing"]
    assert sheet["flat_plate"]["thickness_mm"] == 6 and "target flat" in sheet["for_cutting"]
    shaft = _project("from build123d import *\nresult = Cylinder(10, 80) + Pos(0, 0, 60) * Cylinder(7, 40)\nresult.label = 'shaft'")
    assert "for_cutting" not in runtime.invoke_tool("cad.generate_drawing", {"project_id": shaft})["drawing"]


def test_the_centre_of_gravity_counts_the_material_of_each_part(workbench) -> None:
    """Two equal cubes side by side: steel 7850 and aluminium 2700 balance at (7850 * 10 + 2700 * 30) / 10550."""
    project_id = _project("""
from build123d import *
left, right = Pos(10, 10, 10) * Box(20, 20, 20), Pos(30, 10, 10) * Box(20, 20, 20)
left.label, right.label = "left_block", "right_block"
result = Compound(children=[left, right])
""")
    assert runtime.invoke_tool("set_part_material", {"project_id": project_id, "part_name": "left_block", "material_name": "Steel-S235"})["status"] == "ok"
    asked = {"project_id": project_id, "centre_of_gravity": True}
    refused = runtime.invoke_tool("cad.generate_drawing", asked)
    assert refused["status"] == "error" and "right_block" in refused["message"] and "left_block" not in refused["message"]
    sheet = _sheet_of(project_id, centre_of_gravity=True, material="Al6061-T6")
    at = sheet["centre_of_gravity"]
    assert at["model_xyz_mm"] == pytest.approx([(7850 * 10 + 2700 * 30) / 10550, 10, 10], abs=0.05)
    assert at["weight_kg"] == pytest.approx(8000 * (7850 + 2700) * 1e-9, rel=0.01)
    assert any(text.startswith("Centre of gravity") for text in _sheet(sheet["dxf_path"])[1])


def test_a_screw_hole_beside_a_wall_is_reported(workbench) -> None:
    """An M8 head needs 6.5 mm round the axis; the wall stands 4, then 9 mm away."""
    def warnings(gap: float, **options) -> list[str]:
        return _sheet_of(_project(f"""
from build123d import *
result = Box(80, 60, 6) + Pos(0, 0, 20) * Box(4, 60, 40) - Pos({gap} + 2, 0, 0) * Cylinder(4.5, 6)
result.label = "angle"
"""), **options)["warnings"]

    assert any("M8 screw head" in text for text in warnings(4))
    assert not warnings(9)


def test_wrench_flats_on_the_thickest_step_are_given_across(workbench) -> None:
    sheet = _sheet_of(_project("""
from build123d import *
rod = Cylinder(10, 200) + Cylinder(12, 120)
result = rod & (Box(30, 21, 200) + Pos(0, 0, 70) * Box(30, 30, 80) + Pos(0, 0, -70) * Box(30, 30, 80))
result.label = "rod"
"""))
    across = [size for view in sheet["dimensions_mm"].values() for size in view if size < 24]
    assert 21 in across and 1.5 not in across and 22.5 not in across
