"""Exact through-bore checks on exported STEP geometry."""
import math
import re

import pytest

pytest.importorskip("OCP.STEPControl")
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from aieng.converters.geometry_targets import validate_geometry_targets
from app.brep_geometry_checks import run_brep_checks


BORE = {"kind": "through_bore", "start_mm": [0, 4, 5], "end_mm": [10, 4, 5], "diameter_mm": 4}
BLOCK = dict(type="solid", id="Block", name="Housing", bounding_box=[0, 0, 0, 10, 10, 10])
PIN = dict(type="solid", id="Pin", bounding_box=[0, 3, 4, 10, 5, 6])


def cylinder(length=12, radius=2, x=-1):
    axis = gp_Ax2(gp_Pnt(x, 4, 5), gp_Dir(1, 0, 0))
    return BRepPrimAPI_MakeCylinder(axis, radius, length).Shape()


def drilled(length=12, width=10):
    box = BRepPrimAPI_MakeBox(10, width, 10).Shape()
    return BRepAlgoAPI_Cut(box, cylinder(length)).Shape()


def check(tmp_path, shapes, targets, entities=()):
    path = tmp_path / "part.step"
    writer = STEPControl_Writer()
    for shape in shapes:
        assert writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
    assert writer.Write(str(path)) == IFSelect_RetDone
    topology = {"entities": list(entities)}
    result = run_brep_checks(path, targets, topology)
    assert "error" not in result, result
    return validate_geometry_targets(topology, {}, targets, brep_results=result["results"])["targets"]


def test_select_only_the_drilled_block(tmp_path):
    shapes = [drilled(), cylinder(10, radius=1, x=0)]
    invalid = ["block", "Housing", "Hou", "0", 0, "", None, "Assembly"]
    targets = [dict(BORE, part=part) for part in ["Block", "Pin", *invalid]]
    entities = [PIN, BLOCK, dict(BLOCK, id="Assembly", assembly=True)]
    block, pin, *unknown = check(tmp_path, shapes, targets, entities)
    assert block["status"] == "pass" and block["expected"]["part"] == "Block"
    assert pin["status"] == "fail" and pin["expected"]["part"] == "Pin"
    assert all(r["status"] == "unknown" for r in unknown), unknown


def test_pin_through_split_rim_and_narrow_exit(tmp_path):
    shape = BRepAlgoAPI_Cut(drilled(length=7), cylinder(radius=1)).Shape()
    # Open part of the shoulder at x=6, splitting that rim into circular arcs.
    notch = BRepPrimAPI_MakeBox(gp_Pnt(6, 0, 2), 5, 4, 6).Shape()
    shape = BRepAlgoAPI_Cut(shape, notch).Shape()
    target = dict(BORE, kind="pin_passage", end_mm=[6, 4, 5], diameter_mm=2)
    reverse = dict(target, start_mm=target["end_mm"], end_mm=target["start_mm"], diameter_mm=3)
    clear, blocked, wrong, air, legacy = check(tmp_path, [shape], [
        target, reverse, dict(target, end_mm=BORE["end_mm"]),
        dict(target, start_mm=[0, 20, 5], end_mm=[6, 20, 5]), dict(target, kind="through_bore", diameter_mm=4)])
    assert clear["status"] == "pass" and clear["measured"]["overlap_mm3"] == 0, clear
    assert blocked["status"] == "fail", blocked
    measured = blocked["measured"]
    assert measured["pin_diameter_mm"] == 3 and measured["bore_diameter_mm"] == 4
    assert measured["overlap_mm3"] > 0
    assert measured["overlap_world_bounds_mm"][::3] == pytest.approx([6, 10], abs=1e-6)
    assert all(r["status"] == "fail" and r["measured"] is None for r in (wrong, air, legacy))


def test_pin_scope_and_bad_targets(tmp_path):
    target = dict(BORE, kind="pin_passage", part="Block")
    shapes = [drilled(), cylinder(10, radius=1, x=0)]
    results = check(tmp_path, shapes, [
        target, dict(target, diameter_mm=4.0000001), dict(BORE, kind="pin_passage"),
        dict(target, part="missing"), dict(target, diameter_mm=True), dict(target, tolerance_mm=0),
        dict(target, diameter_mm=0), dict(target, start_mm=target["end_mm"])], [PIN, BLOCK])
    assert [r["status"] for r in results] == ["pass", "fail"] + ["unknown"] * 6, results


def test_pin_nominal_contact_roundoff(tmp_path):
    target = dict(BORE, kind="pin_passage")
    contact, oversized = check(tmp_path, [drilled()], [
        dict(target, diameter_mm=4 + 20 * math.ulp(4.0)),
        dict(target, diameter_mm=4 + 1e-9),
    ])
    assert contact["status"] == "pass"
    assert oversized["status"] == "fail"


def test_pin_rejects_open_arc(tmp_path):
    target = dict(BORE, kind="pin_passage", diameter_mm=1)
    result, = check(tmp_path, [drilled(width=5)], [target])
    assert result["status"] == "fail" and result["measured"] is None


def test_pin_split_wall(tmp_path):
    shape = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    for sign in (1, -1):
        axis = gp_Ax2(gp_Pnt(-1, 4, 5), gp_Dir(1, 0, 0), gp_Dir(0, 0, sign))
        half = BRepPrimAPI_MakeCylinder(axis, 2, 12, math.pi).Shape()
        shape = BRepAlgoAPI_Cut(shape, half).Shape()
    target = dict(BORE, kind="pin_passage", diameter_mm=3)
    clear, blocked, air, legacy = check(tmp_path, [shape], [
        target, dict(target, diameter_mm=5),
        dict(target, start_mm=[0, 20, 5], end_mm=[10, 20, 5]), BORE])
    assert clear["status"] == "pass" and clear["measured"]["overlap_mm3"] == 0, clear
    assert clear["measured"]["bore_diameter_mm"] == pytest.approx(4)
    assert blocked["status"] == "fail" and blocked["measured"]["overlap_mm3"] == pytest.approx(
        math.pi * (2.5**2 - 2**2) * 10)
    assert all(r["status"] == "fail" and r["measured"] is None for r in (air, legacy))

    slot = BRepPrimAPI_MakeBox(gp_Pnt(-1, 3.5, 5), 12, 1, 6).Shape()
    opened = BRepAlgoAPI_Cut(shape, slot).Shape()
    result, = check(tmp_path, [opened], [target])
    assert result["status"] == "fail" and result["measured"] is None


def test_wrong_diameter_clear_in_selected_block(tmp_path):
    shapes = [drilled(), cylinder(10, radius=1, x=0)]
    target = dict(BORE, part="Block", diameter_mm=5)
    result, = check(tmp_path, shapes, [target], [PIN, BLOCK])
    assert result["status"] == "fail", result
    measured = result["measured"]
    assert measured["diameter_mm"] == pytest.approx(4)
    assert sorted([measured["start_mm"], measured["end_mm"]]) == [BORE["start_mm"], BORE["end_mm"]]
    detail = result["detail"].lower()
    assert "diameter" in detail and any(word in detail for word in ("clear", "unobstructed", "open"))


@pytest.mark.parametrize("diameter", [4, 2])
def test_reversed_short_wall_with_narrow_exit(tmp_path, diameter):
    shape = BRepAlgoAPI_Cut(drilled(length=7), cylinder(radius=1)).Shape()
    # Only the wide wall shares a requested endpoint. The 2 mm disk would pass.
    target = dict(BORE, start_mm=[9, 4, 5], end_mm=BORE["start_mm"], diameter_mm=diameter)
    result, = check(tmp_path, [shape], [target])
    assert result["status"] == "fail", result
    measured = result["measured"]
    assert measured["diameter_mm"] == pytest.approx(4)
    assert sorted([measured["start_mm"], measured["end_mm"]]) == [[0, 4, 5], [6, 4, 5]]
    detail = result["detail"].lower()
    assert any(word in detail for word in ("axial", "extent", "span", "short", "rim", "length"))
    assert re.search(r"\b(obstructed|blocked)\b", detail)
    if diameter == 2:
        assert "diameter" in detail


def test_no_unique_overlapping_wall(tmp_path):
    shape = BRepAlgoAPI_Cut(drilled(length=7), cylinder(radius=1)).Shape()
    targets = [BORE, dict(BORE, start_mm=[10, 4, 5], end_mm=[12, 4, 5]),
               dict(BORE, end_mm=[9, 5, 5]), dict(BORE, start_mm=[1, 4, 5], end_mm=[5, 4, 5])]
    for result in check(tmp_path, [shape], targets):
        assert result["status"] == "fail" and result["measured"] is None, result


def test_selected_blind_recess(tmp_path):
    shapes = [drilled(length=7), cylinder(5, radius=1, x=0)]
    target = dict(BORE, part="Block", end_mm=[6, 4, 5])
    pin = dict(PIN, bounding_box=[0, 3, 4, 5, 5, 6])
    result, = check(tmp_path, shapes, [target], [BLOCK, pin])
    assert result["status"] == "fail", result


@pytest.mark.parametrize("entities", [
    [], [dict(BLOCK, bounding_box=PIN["bounding_box"])],
    [BLOCK, dict(PIN, id="Block")], [BLOCK, dict(BLOCK, id="Other")],
])
def test_missing_stale_or_ambiguous_leaf(tmp_path, entities):
    result, = check(tmp_path, [drilled()], [dict(BORE, part="Block")], entities)
    assert result["status"] == "unknown", result


def test_ambiguous_step_bounds(tmp_path):
    shapes = [drilled(), drilled(length=7)]
    result, = check(tmp_path, shapes, [dict(BORE, part="Block")], [BLOCK])
    assert result["status"] == "unknown", result


def test_full_bore_and_nominal_limits(tmp_path):
    reverse = dict(BORE, id="reverse", start_mm=BORE["end_mm"], end_mm=BORE["start_mm"])
    targets = [BORE, reverse, dict(BORE, diameter_mm=4.0000005, start_mm=[1e-6, 4, 5]),
               dict(BORE, diameter_mm=4.000002), dict(BORE, end_mm=[10, 4.000002, 5]),
               dict(BORE, tolerance_mm=1), dict(BORE, diameter_mm=True), dict(BORE, id=1),
               dict(BORE, start_mm=[0, float("inf"), 5]), dict(BORE, end_mm=BORE["start_mm"])]
    results = check(tmp_path, [drilled()], targets)
    assert [r["status"] for r in results] == ["pass"] * 3 + ["fail"] * 2 + ["unknown"] * 5, results
    assert results[1]["id"] == "reverse"
    measured = results[1]["measured"]
    assert measured["diameter_mm"] == 4
    assert sorted([measured["start_mm"], measured["end_mm"]]) == [BORE["start_mm"], BORE["end_mm"]]
    assert results[1]["expected"]["start_mm"] == BORE["end_mm"]


@pytest.mark.parametrize("case", ["blind", "narrow_exit", "boss", "partial", "cross_cut", "multiple"])
def test_not_a_clear_bore(tmp_path, case):
    target = BORE
    if case in ("blind", "narrow_exit"):
        target = dict(BORE, end_mm=[6, 4, 5])
        shape = drilled(length=7)
        if case == "narrow_exit":
            shape = BRepAlgoAPI_Cut(shape, cylinder(radius=1)).Shape()
    elif case == "boss":
        shape = cylinder(10, x=0)
    elif case == "partial":
        shape = drilled(width=5)
    elif case == "cross_cut":
        cut = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(5, 4, 0), gp_Dir(0, 0, 1)), 1, 12)
        shape = BRepAlgoAPI_Cut(drilled(), cut.Shape()).Shape()
    else:
        shape = drilled()
    shapes = [shape, cylinder(1, x=12)] if case == "multiple" else [shape]
    result, = check(tmp_path, shapes, [target])
    assert result["status"] == ("unknown" if case == "multiple" else "fail"), result


def test_missing_or_mismatched_evidence():
    for measured in (None, {}, dict(BORE, diameter_mm=5)):
        evidence = {"target_000": {"status": "pass", "measured": measured}}
        assert validate_geometry_targets({}, {}, [BORE], brep_results=evidence)["verdict"] == "unknown"


def test_scoped_bore_requires_matching_evidence():
    target = dict(BORE, part="Block")
    measurement = {k: v for k, v in BORE.items() if k != "kind"}
    for spec in (measurement, dict(measurement, part="Pin")):
        evidence = {"target_000": dict(status="pass", measured=spec, expected=spec)}
        result, = validate_geometry_targets({"entities": [BLOCK, PIN]}, {}, [target],
                                            brep_results=evidence)["targets"]
        assert result["status"] == "unknown" and result["expected"]["part"] == "Block"
