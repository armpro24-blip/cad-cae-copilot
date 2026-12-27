"""Integration tests for exact B-Rep geometric checks (#296).

These tests create real STEP files with OCP and run the isolated B-Rep checker.
They are skipped when OCP is not installed so core CI stays fast.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("OCP.STEPControl", reason="OCP not installed; skipping B-Rep integration tests")

from app.brep_geometry_checks import run_brep_checks


def _step_control_as_is():
    """Return STEPControl_AsIs, with version fallback."""
    try:
        from OCP.STEPControl import STEPControl_AsIs
        return STEPControl_AsIs
    except ImportError:
        from OCP.STEPControl import STEPControl_StepModelType
        return STEPControl_StepModelType.STEPControl_AsIs


STEP_CONTROL_AS_IS = _step_control_as_is()


def test_tight_dimensions_on_build_legacy_and_import(tmp_path, monkeypatch):
    import zipfile
    from app import cad_generation as cad
    from aieng.geometry.backend import _extract_topology_ocp

    pytest.importorskip("build123d")
    center = [66.276349, 0, -28.132641]
    size = [4, 6.000048, 8]
    step, _, _, topo, _ = cad._execute_build123d_code(
        "result = Pos(66.276349, 0, -28.132641) * Box(4, 6.000048, 8)\nresult.label = 'post'"
    )
    solid, = cad._query_solids(topo)
    assert solid["bounding_box"] == pytest.approx([64.276349, -3.000024, -32.132641,
                                                   68.276349, 3.000024, -24.132641], abs=1e-9)
    package = tmp_path / "post.aieng"
    monkeypatch.setattr(cad, "_resolve_package_for_assembly", lambda *_: (package, None))
    legacy = {"entities": [dict(solid, bounding_box=[round(v, 4) for v in solid["bounding_box"]])]}
    imported = _extract_topology_ocp(step)
    for model in (topo, legacy, imported):
        body, = cad._query_solids(model)
        name = body.get("name") or body["id"]
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("geometry/topology_map.json", json.dumps(model))
            if model is imported:
                archive.writestr("geometry/normalized.step", step)
                archive.writestr("geometry/source.step", step)
            else:
                archive.writestr("geometry/generated.step", step)
        targets = []
        for kind in ("part_center", "part_size", "overall_size"):
            key, expected = ("center_mm", center) if kind == "part_center" else ("size_mm", size)
            target = dict(kind=kind, tolerance_mm=1e-6)
            if kind != "overall_size":
                target["part"] = name
            targets.extend([{**target, key: expected}, {**target, key: [round(v, 4) for v in expected]}])
        gid, aid = cad._validation_ids(model, {}, step, targets)
        report = cad.validate_targets(None, "post", {"targets": targets, "expected_acceptance_id": aid})
        assert report["geometry_id"] == gid and report["acceptance_id"] == aid
        assert [r["status"] for r in report["targets"]] == ["pass", "fail"] * 3, report
        for result in report["targets"][1::2]:
            expected = center if result["kind"] == "part_center" else size
            assert result["measured"] == pytest.approx(expected, abs=1e-9)
            deviation = float(result["detail"].split("max dev ")[1].removesuffix("mm"))
            assert deviation == pytest.approx(49e-6 if expected is center else 48e-6, abs=1e-9)

    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(legacy))
        archive.writestr("geometry/generated.step", step)
    from unittest.mock import patch
    with patch("app.brep_geometry_checks.run_brep_checks", wraps=run_brep_checks) as runner:
        coarse = dict(kind="part_center", part=solid["name"], tolerance_mm=0.01)
        clear = [dict(coarse, center_mm=center), dict(coarse, center_mm=[66, 0, -28])]
        report = cad.validate_targets(None, "post", {"targets": clear})
        assert [r["status"] for r in report["targets"]] == ["pass", "fail"]
        runner.assert_not_called()
        boundary = [dict(coarse, center_mm=[x, 0, center[2]]) for x in (66.26632, 66.28632)]
        for kind in ("part_size", "overall_size"):
            boundary.extend(dict(coarse, kind=kind, size_mm=[4, y, 8]) for y in (5.99002, 6.01002))
        report = cad.validate_targets(None, "post", {"targets": boundary})
        assert [r["status"] for r in report["targets"]] == ["fail", "pass"] * 3
        runner.assert_called_once()

    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(legacy))
    target = dict(kind="part_size", part=solid["name"], size_mm=[4, 6, 8], tolerance_mm=1e-6)
    report = cad.validate_targets(None, "post", {"targets": [target, dict(target, tolerance_mm=0.1)]})
    assert [r["status"] for r in report["targets"]] == ["unknown", "pass"]


def _make_box_step(tmp_path: Path, x: float, y: float, z: float, *, label: str | None = None) -> Path:
    """Create a STEP file with a single box using OCP."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.STEPControl import STEPControl_Writer
    from OCP.IFSelect import IFSelect_RetDone

    box = BRepPrimAPI_MakeBox(x, y, z).Shape()
    step_path = tmp_path / (f"{label or 'box'}_{int(x)}_{int(y)}_{int(z)}.step")
    writer = STEPControl_Writer()
    writer.Transfer(box, STEP_CONTROL_AS_IS)
    status = writer.Write(str(step_path))
    if status != IFSelect_RetDone:
        pytest.skip(f"OCP STEP writer failed (status={status}); cannot create fixture")
    return step_path


def _make_cylinder_step(tmp_path: Path, radius: float, height: float) -> Path:
    """Create a STEP file with a single cylinder using OCP."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.STEPControl import STEPControl_Writer
    from OCP.IFSelect import IFSelect_RetDone

    cyl = BRepPrimAPI_MakeCylinder(radius, height).Shape()
    step_path = tmp_path / f"cylinder_r{radius}_h{height}.step"
    writer = STEPControl_Writer()
    writer.Transfer(cyl, STEP_CONTROL_AS_IS)
    status = writer.Write(str(step_path))
    if status != IFSelect_RetDone:
        pytest.skip(f"OCP STEP writer failed (status={status}); cannot create fixture")
    return step_path


def _make_compound_step(tmp_path: Path, *shapes) -> Path:
    """Write multiple separate shapes into one STEP file as a compound."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    from OCP.STEPControl import STEPControl_Writer
    from OCP.IFSelect import IFSelect_RetDone

    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    step_path = tmp_path / "compound.step"
    writer = STEPControl_Writer()
    writer.Transfer(compound, STEP_CONTROL_AS_IS)
    status = writer.Write(str(step_path))
    if status != IFSelect_RetDone:
        pytest.skip(f"OCP STEP writer failed (status={status}); cannot create fixture")
    return step_path


def _two_boxes_step(tmp_path: Path, gap: float) -> Path:
    """Two 10x10x10 boxes separated by ``gap`` along X."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    a = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10.0, 10.0, 10.0).Shape()
    b = BRepPrimAPI_MakeBox(gp_Pnt(10.0 + gap, 0, 0), 10.0, 10.0, 10.0).Shape()
    return _make_compound_step(tmp_path, a, b)


def test_runner_returns_unknown_when_step_missing() -> None:
    results = run_brep_checks(
        "/nonexistent/path.step",
        [{"id": "t1", "kind": "no_interference", "part_a": 0, "part_b": 1}],
    )
    assert "error" in results
    assert results["results"]["t1"]["status"] == "unknown"


def test_no_interference_passes_for_separated_boxes(tmp_path: Path) -> None:
    step_path = _two_boxes_step(tmp_path, gap=5.0)
    topo = {
        "entities": [
            {"id": "b1", "type": "solid", "name": "box_a", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "b2", "type": "solid", "name": "box_b", "bounding_box": [15, 0, 0, 25, 10, 10]},
        ]
    }
    report = run_brep_checks(
        step_path,
        [{"id": "t1", "kind": "no_interference", "part_a": "box_a", "part_b": "box_b"}],
        topology_map=topo,
    )
    assert "error" not in report
    assert report["results"]["t1"]["status"] == "pass"
    assert report["results"]["t1"]["measured"] == pytest.approx(0.0, abs=1e-5)


def test_no_interference_fails_for_overlapping_boxes(tmp_path: Path) -> None:
    step_path = _two_boxes_step(tmp_path, gap=-2.0)
    topo = {
        "entities": [
            {"id": "b1", "type": "solid", "name": "box_a", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "b2", "type": "solid", "name": "box_b", "bounding_box": [8, 0, 0, 18, 10, 10]},
        ]
    }
    report = run_brep_checks(
        step_path,
        [{"id": "t1", "kind": "no_interference", "part_a": 0, "part_b": 1}],
        topology_map=topo,
    )
    assert "error" not in report
    assert report["results"]["t1"]["status"] == "fail"
    assert report["results"]["t1"]["measured"] > 0


def test_clearance_within_band(tmp_path: Path) -> None:
    step_path = _two_boxes_step(tmp_path, gap=0.3)
    topo = {
        "entities": [
            {"id": "b1", "type": "solid", "name": "box_a", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "b2", "type": "solid", "name": "box_b", "bounding_box": [10.3, 0, 0, 20.3, 10, 10]},
        ]
    }
    report = run_brep_checks(
        step_path,
        [{"id": "t1", "kind": "clearance_within", "part_a": "box_a", "part_b": "box_b",
          "min_clearance_mm": 0.1, "max_clearance_mm": 0.5}],
        topology_map=topo,
    )
    assert "error" not in report
    assert report["results"]["t1"]["status"] == "pass"
    assert report["results"]["t1"]["measured"] == pytest.approx(0.3, abs=1e-3)


@pytest.mark.parametrize("gap,interference,zero_min,positive_min", [
    (-2, "fail", "fail", "fail"),
    (0, "pass", "pass", "fail"),
    (0.3, "pass", "pass", "pass"),
])
def test_clearance_distinguishes_contact_from_collision(
    tmp_path, gap, interference, zero_min, positive_min,
):
    pair = {"kind": "clearance_within", "part_a": 0, "part_b": 1}
    results = run_brep_checks(_two_boxes_step(tmp_path, gap), [
        dict(pair, id="volume", kind="no_interference"),
        dict(pair, id="zero", min_clearance_mm=0),
        dict(pair, id="upper", max_clearance_mm=0.3),
        dict(pair, id="positive", min_clearance_mm=0.3),
    ])["results"]
    assert results["volume"]["status"] == interference
    assert results["zero"]["status"] == results["upper"]["status"] == zero_min
    assert results["positive"]["status"] == positive_min
    assert results["zero"]["measured"] == max(gap, 0)
    if gap < 0:
        assert "interfere" in results["zero"]["detail"]


def test_clearance_inside_bore_with_overlapping_bounds(tmp_path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder

    shaft = BRepPrimAPI_MakeCylinder(4.75, 12).Shape()
    sleeve = BRepAlgoAPI_Cut(BRepPrimAPI_MakeCylinder(8, 10).Shape(),
                             BRepPrimAPI_MakeCylinder(5, 10).Shape()).Shape()
    result = run_brep_checks(_make_compound_step(tmp_path, shaft, sleeve), [
        {"kind": "clearance_within", "part_a": 0, "part_b": 1,
         "min_clearance_mm": 0.25, "max_clearance_mm": 0.25},
    ])["results"]["target_000"]
    assert result["status"] == "pass" and result["measured"] == 0.25


def test_clearance_needs_a_valid_band(tmp_path):
    pair = {"kind": "clearance_within", "part_a": 0, "part_b": 1}
    results = run_brep_checks(_two_boxes_step(tmp_path, 0.3), [
        pair, dict(pair, min_clearance_mm="nan"), dict(pair, max_clearance_mm=True),
        dict(pair, min_clearance_mm=1, max_clearance_mm=0),
    ])["results"]
    assert len(results) == 4
    for r in results.values():
        assert r["status"] == "unknown" and r["measured"] is None


@pytest.mark.parametrize("condition", ["not op.IsDone()", "not dist_tool.IsDone()"])
def test_unverified_contact_cannot_pass_clearance(tmp_path, monkeypatch, condition):
    from app import brep_geometry_checks as brep

    monkeypatch.setattr(brep, "_BREP_RUNNER_TEMPLATE", brep._BREP_RUNNER_TEMPLATE.replace(
        condition, "True"
    ))
    result = run_brep_checks(_two_boxes_step(tmp_path, 0), [
        {"kind": "clearance_within", "part_a": 0, "part_b": 1, "min_clearance_mm": 0},
    ])["results"]["target_000"]
    assert result["status"] == "unknown" and result["measured"] is None


def test_coaxial_within_detects_offset_cylinders(tmp_path: Path) -> None:
    """Two coaxial cylinders, one offset by 2mm in X."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir

    ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    a = BRepPrimAPI_MakeCylinder(ax, 5.0, 20.0).Shape()
    ax2 = gp_Ax2(gp_Pnt(2.0, 0, 0), gp_Dir(0, 0, 1))
    b = BRepPrimAPI_MakeCylinder(ax2, 5.0, 20.0).Shape()
    step_path = _make_compound_step(tmp_path, a, b)

    topo = {
        "entities": [
            {"id": "c1", "type": "solid", "name": "shaft", "bounding_box": [-5, -5, 0, 5, 5, 20]},
            {"id": "c2", "type": "solid", "name": "bore", "bounding_box": [-3, -5, 0, 7, 5, 20]},
        ]
    }
    report = run_brep_checks(
        step_path,
        [{"id": "t1", "kind": "coaxial_within", "part_a": "shaft", "part_b": "bore", "tolerance_mm": 0.1}],
        topology_map=topo,
    )
    assert "error" not in report
    assert report["results"]["t1"]["status"] == "fail"
    measured = report["results"]["t1"]["measured"]
    assert measured["axis_distance_mm"] >= 1.5


def test_coaxial_finite_axes_and_tolerances(tmp_path: Path) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def cylinder(x, z, dx, dz, radius):
        axis = gp_Ax2(gp_Pnt(x, 0, z), gp_Dir(dx, 0, dz))
        return BRepPrimAPI_MakeCylinder(axis, radius, 20).Shape()

    step = _make_compound_step(
        tmp_path,
        cylinder(0, 0, 0, 1, 5),
        cylinder(0, 0, 0, 1, 4),
        cylinder(0, 60, 0, -1, 3),
        cylinder(2, 0, 0.005, 1, 2),  # intersects the reference axis at z=-400
        cylinder(0, 0, 0.005, 1, 1),
    )
    base = {"kind": "coaxial_within", "part_a": 0, "part_b": 1,
            "tolerance_mm": 0, "angle_tolerance_deg": 0}
    targets = [
        dict(base, id="aligned"),
        dict(base, id="separated", part_b=2),
        dict(base, id="remote", part_b=3, tolerance_mm=0.1, angle_tolerance_deg=1),
        dict(base, id="tilt", part_b=4, tolerance_mm=0.2, angle_tolerance_deg=0.2),
        dict(base, id="allowed", part_b=4, tolerance_mm=0.2, angle_tolerance_deg=0.3),
        dict(base, id="drift", part_b=4, tolerance_mm=0.05, angle_tolerance_deg=0.3),
    ]
    invalid = [
        dict(base, id=f"{key}_{i}", **{key: value})
        for key in ("tolerance_mm", "angle_tolerance_deg")
        for i, value in enumerate((True, -1, float("inf"), float("nan"), None, "bad"))
    ]
    results = run_brep_checks(step, targets + invalid)["results"]
    for tid in ("aligned", "separated", "allowed"):
        assert results[tid]["status"] == "pass", results[tid]
    for tid in ("remote", "tilt", "drift"):
        assert results[tid]["status"] == "fail", results[tid]
    assert results["remote"]["measured"]["axis_distance_mm"] == pytest.approx(2.1, abs=1e-4)
    for target in invalid:
        assert results[target["id"]]["status"] == "unknown", target


def test_coaxial_reports_the_fit_not_the_shaft_head(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def cylinder(z, radius, height, up=1):
        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, z), gp_Dir(0, 0, up)), radius, height).Shape()

    def pin(radius, lift=0):
        return BRepAlgoAPI_Fuse(cylinder(20 + lift, 8, 4), cylinder(20 + lift, radius, 30, up=-1)).Shape()

    block = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(gp_Pnt(-20, -20, 0), 40, 40, 20).Shape(), cylinder(0, 5, 20)).Shape()
    step = _make_compound_step(tmp_path, block, pin(4.9), pin(5.1), pin(4.9, lift=60))
    base = {"kind": "coaxial_within", "tolerance_mm": 0.01}
    results = run_brep_checks(step, [
        dict(base, id="loose", part_a=0, part_b=1),
        dict(base, id="swapped", part_a=1, part_b=0),
        dict(base, id="press", part_a=0, part_b=2),
        dict(base, id="not_inserted", part_a=0, part_b=3),
    ])["results"]
    assert {r["status"] for r in results.values()} == {"pass"}
    assert results["loose"]["measured"]["radius_b_mm"] == 4.9
    assert "best pair only" in results["loose"]["detail"]
    assert sorted(p[2] for p in results["loose"]["measured"]["axis_b_span_mm"]) == [-10, 20]
    clearance = {k: r["measured"].get("radial_clearance_mm") for k, r in results.items()}
    assert clearance == {"loose": 0.1, "swapped": 0.1, "press": -0.1, "not_inserted": None}


def test_radial_fit_selects_one_site_and_checks_inclusive_limits(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    base = BRepPrimAPI_MakeBox(gp_Pnt(-35, -16, 0), 70, 32, 8).Shape()
    lid = BRepPrimAPI_MakeBox(gp_Pnt(-35, -16, 8), 70, 32, 6).Shape()
    for x, offset in [(-20, 0), (20, 0.02)]:
        hole = gp_Ax2(gp_Pnt(x, 0, 0), gp_Dir(0, 0, 1))
        pin = gp_Ax2(gp_Pnt(x + offset, 0, 8), gp_Dir(0, 0, -1))
        base = BRepAlgoAPI_Cut(base, BRepPrimAPI_MakeCylinder(hole, 5, 8).Shape()).Shape()
        lid = BRepAlgoAPI_Fuse(lid, BRepPrimAPI_MakeCylinder(pin, 4.9, 7).Shape()).Shape()
    step = _make_compound_step(tmp_path, base, lid)
    right = dict(kind="radial_fit_within", part_a=0, part_b=1, min_clearance_mm=0.08,
                 fit_point_mm=[20, 0, 4], tolerance_mm=0.02)
    invalid = [
        {k: v for k, v in right.items() if k != missing}
        for missing in ("part_a", "part_b", "min_clearance_mm", "fit_point_mm")
    ] + [
        dict(right, max_clearance_mm=0.01),
        {k: v for k, v in dict(right, max_clearance_mm=0.12).items() if k != "min_clearance_mm"},
        dict(right, max_axis_distance_mm=0.001),
    ] + [
        dict(right, fit_point_mm=p)
        for p in ([20, 0], [20, 0, True], [20, 0, float("nan")], [20, 0, 1],
                  [20, 0, 8], [0, 0, 4], [24.92, 0, 4], [25, 0, 4])
    ] + [
        {**right, key: bad}
        for key in ("min_clearance_mm", "max_clearance_mm", "tolerance_mm")
        for bad in (None, "0.08", False, True, -1, float("inf"), float("nan"))
    ] + [dict(right, part_b=True), dict(right, part_b=0), dict(right, part_b=9)]
    results = run_brep_checks(step, [
        dict(right, id="left", fit_point_mm=[-20, 0, 4], min_clearance_mm=0.1, tolerance_mm=0),
        dict(right, id="equal", fit_point_mm=[-20, 0, 4], min_clearance_mm=0.1, max_clearance_mm=0.1),
        dict(right, id="right", part_b=0, part_a=1),
        dict(right, id="bounded", part_b=0, part_a=1, max_clearance_mm=0.12),
        dict(right, id="loose", max_clearance_mm=0.119999999),
        dict(right, id="bounded_offset", max_clearance_mm=0.12, tolerance_mm=0.019999999),
        dict(right, id="tight", min_clearance_mm=0.080000001),
        dict(right, id="offset", tolerance_mm=0.019999999),
        *[dict(t, id=str(i)) for i, t in enumerate(invalid)],
    ])["results"]
    assert results["left"]["status"] == results["right"]["status"] == "pass"
    assert results["equal"]["status"] == results["bounded"]["status"] == "pass"
    assert results["loose"]["status"] == results["bounded_offset"]["status"] == "fail"
    assert results["bounded"]["measured"] == results["right"]["measured"]
    assert results["bounded"]["expected"] == dict(results["right"]["expected"], max_clearance_mm=0.12)
    assert "max_clearance_mm" not in results["right"]["expected"]
    assert results["left"]["measured"]["max_radial_clearance_mm"] == pytest.approx(0.1)
    assert results["right"]["expected"]["fit_point_mm"] == [20, 0, 4]
    assert results["left"]["measured"]["min_radial_clearance_mm"] == pytest.approx(0.1)
    assert results["right"]["measured"] == {
        "min_radial_clearance_mm": pytest.approx(0.08), "max_radial_clearance_mm": pytest.approx(0.12),
        "axis_distance_mm": pytest.approx(0.02),
        "bore_part": "part_b", "bore_radius_mm": 5, "pin_radius_mm": 4.9, "overlap_length_mm": 7,
    }
    assert results["tight"]["status"] == results["offset"]["status"] == "fail"
    for i, target in enumerate(invalid):
        assert results[str(i)]["status"] == "unknown", target


@pytest.mark.parametrize("x", [0, 100])
def test_radial_fit_point_frames_follow_translated_solids(tmp_path: Path, x: int) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def cylinder(radius, y):
        axis = gp_Ax2(gp_Pnt(x, y, -10), gp_Dir(1, 0, 0))
        return BRepPrimAPI_MakeCylinder(axis, radius, 10).Shape()

    ring = BRepAlgoAPI_Cut(cylinder(10, 20), cylinder(6, 20)).Shape()
    step = _make_compound_step(tmp_path, ring, cylinder(4, 21))
    target = dict(kind="radial_fit_within", part_a=0, part_b=1, min_clearance_mm=1)
    world = dict(target, fit_point_mm=[6, 21, -9])
    pin = dict(target, fit_point_frame="part_b_center", fit_point_mm=[1, 0, 1])
    invalid = [
        dict(target, fit_point_mm=[x + 6, 21, -9], fit_point_frame=frame)
        for frame in (None, False, [], "part_c_center")
    ] + [
        dict(target, fit_point_frame="part_a_center"),
        dict(pin, fit_point_mm=[1, 0, float("inf")]),
        dict(pin, fit_point_mm=[1, 0, 20]),
    ]
    results = run_brep_checks(step, [
        dict(world, id="default"),
        dict(world, id="world", fit_point_frame="world"),
        dict(pin, id="pin"),
        dict(pin, id="reverse", part_a=1, part_b=0, fit_point_frame="part_a_center"),
        dict(pin, id="ring", fit_point_frame="part_a_center"),
        dict(pin, id="tight", min_clearance_mm=1.1),
        *[dict(t, id=str(i)) for i, t in enumerate(invalid)],
    ])["results"]
    assert results["default"]["status"] == results["world"]["status"] == ("unknown" if x else "pass")
    if not x:
        assert results["world"]["expected"] == dict(results["default"]["expected"], fit_point_frame="world")
        assert "fit_point_frame" not in results["default"]["expected"]
        assert results["world"]["measured"] == results["default"]["measured"]
        assert "resolved_fit_point_mm" not in results["world"]["measured"]
    for key, frame, y in (("pin", "part_b_center", 21), ("reverse", "part_a_center", 21),
                          ("ring", "part_a_center", 20), ("tight", "part_b_center", 21)):
        result = results[key]
        assert result["status"] == ("fail" if key == "tight" else "pass")
        assert result["expected"]["fit_point_frame"] == frame
        assert result["expected"]["fit_point_mm"] == [1, 0, 1]
        assert result["measured"]["resolved_fit_point_mm"] == pytest.approx([x + 6, y, -9])
        assert result["measured"]["min_radial_clearance_mm"] == pytest.approx(1)
    for i, bad in enumerate(invalid):
        assert results[str(i)]["status"] == "unknown", bad


def test_radial_fit_rotated_offset_and_interference(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def cylinder(radius, offset=0):
        axis = gp_Ax2(gp_Pnt(10, -5, offset), gp_Dir(3, 4, 0))
        return BRepPrimAPI_MakeCylinder(axis, radius, 10).Shape()

    ring = BRepAlgoAPI_Cut(cylinder(10), cylinder(6)).Shape()
    step = _make_compound_step(tmp_path, ring, cylinder(4, 1.5), cylinder(4, 2),
                               cylinder(4, 2.25), cylinder(6.5))
    target = dict(kind="radial_fit_within", part_a=0, fit_point_mm=[13, -1, 1], min_clearance_mm=0)
    results = run_brep_checks(step, [dict(target, id=str(i), part_b=i) for i in range(1, 5)])["results"]
    for i, gap in enumerate([0.5, 0, -0.25, -0.5], 1):
        result = results[str(i)]
        assert result["status"] == ("pass" if gap >= 0 else "fail")
        assert result["measured"]["min_radial_clearance_mm"] == pytest.approx(gap)
        assert result["measured"]["overlap_length_mm"] == pytest.approx(10)


def test_radial_fit_requires_uninterrupted_shared_span(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def cylinder(r, length, reverse=False):
        axis = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(3, 4, 0))
        if reverse:
            axis = gp_Ax2(gp_Pnt(0.6 * length, 0.8 * length, 0), gp_Dir(-3, -4, 0))
        return BRepPrimAPI_MakeCylinder(axis, r, length).Shape()

    def sleeve(length):
        return BRepAlgoAPI_Cut(cylinder(9, length, True), cylinder(5, length, True)).Shape()

    drill = gp_Ax2(gp_Pnt(6, 8, -12), gp_Dir(0, 0, 1))
    tool = BRepPrimAPI_MakeCylinder(drill, 1, 24).Shape()
    pin = BRepAlgoAPI_Cut(cylinder(4.9, 15), tool).Shape()
    bore = BRepAlgoAPI_Cut(sleeve(15), tool).Shape()
    step = _make_compound_step(tmp_path, pin, sleeve(8), sleeve(10), bore,
                               cylinder(4.9, 8), cylinder(4.9, 10))
    target = dict(kind="radial_fit_within", fit_point_mm=[3, 4, 0],
                  min_clearance_mm=0.08, max_clearance_mm=0.12)
    pairs = {"pin": (0, 1), "pin_cut": (0, 2), "bore": (3, 4), "bore_cut": (3, 5)}
    results = run_brep_checks(step, [
        dict(target, id=name, part_a=a, part_b=b) for name, (a, b) in pairs.items()
    ])["results"]
    for name in ("pin", "bore"):
        assert results[name]["status"] == "pass", results[name]
        measured = results[name]["measured"]
        assert measured["min_radial_clearance_mm"] == pytest.approx(0.1)
        assert measured["overlap_length_mm"] == pytest.approx(8)
        interrupted = results[name + "_cut"]
        assert interrupted["status"] == "unknown" and interrupted["measured"] is None


def test_radial_fit_rejects_unsuitable_or_ambiguous_faces(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    def cylinder(r):
        return BRepPrimAPI_MakeCylinder(r, 10).Shape()

    ring = BRepAlgoAPI_Cut(cylinder(9), cylinder(5)).Shape()
    partial = BRepPrimAPI_MakeCylinder(4, 10, 4.5).Shape()
    drill = gp_Ax2(gp_Pnt(0, -10, 5), gp_Dir(0, 1, 0))
    cutout = BRepAlgoAPI_Cut(cylinder(4), BRepPrimAPI_MakeCylinder(drill, 1, 20).Shape()).Shape()
    tilted = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0.001, 1))
    skew = BRepPrimAPI_MakeCylinder(tilted, 4, 10).Shape()
    tube = BRepAlgoAPI_Cut(cylinder(4), cylinder(2)).Shape()
    step = _make_compound_step(tmp_path, ring, partial, cutout, skew, tube, cylinder(4), cylinder(3))
    target = dict(kind="radial_fit_within", part_a=0, fit_point_mm=[0, 0, 2], min_clearance_mm=0)
    results = run_brep_checks(step, [
        dict(target, id="partial", part_b=1),
        dict(target, id="cutout", part_b=2),
        dict(target, id="skew", part_b=3),
        dict(target, id="ambiguous", part_b=4),
        dict(target, id="relative_ambiguous", part_b=4, fit_point_frame="part_a_center"),
        dict(target, id="two_pins", part_a=5, part_b=6),
    ])["results"]
    assert len(results) == 6
    assert results["relative_ambiguous"]["detail"] == results["ambiguous"]["detail"]
    assert "inside the shaft wall" in results["ambiguous"]["detail"]
    assert all(r["status"] == "unknown" and r["measured"] is None for r in results.values())


def test_tool_schema_offers_every_target_kind() -> None:
    """The exact checks existed, but the published enum left them out."""
    from aieng.converters.geometry_targets import TARGET_KINDS

    from app.runtime_tool_schemas import TOOL_SCHEMAS

    target = TOOL_SCHEMAS["cad.validate_targets"]["properties"]["targets"]["items"]
    assert set(target["properties"]["kind"]["enum"]) == set(TARGET_KINDS)


def test_faces_flush_requires_overlapping_area(tmp_path: Path) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    boxes = [
        BRepPrimAPI_MakeBox(gp_Pnt(x, y, 0), 10, 10, 10).Shape()
        for x, y in [(0, 0), (10, 100), (10, 10), (10, 5), (10.05, -5)]
    ]
    # Coplanar circular ends with overlapping bounding boxes but disjoint disks.
    cylinders = [
        BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, 1)), 5, 10).Shape()
        for x, y, z in [(50, 0, 0), (58, 8, 10)]
    ]
    step_path = _make_compound_step(tmp_path, *boxes, *cylinders)
    pairs = {"remote": (0, 1), "edge": (0, 2), "partial": (0, 3), "gap": (4, 0), "disks": (5, 6)}
    report = run_brep_checks(step_path, [
        {"id": name, "kind": "faces_flush_within", "part_a": a, "part_b": b, "tolerance_mm": 0.05}
        for name, (a, b) in pairs.items()
    ])
    assert "error" not in report
    results = report["results"]
    for name in ("remote", "edge", "disks"):
        assert results[name]["status"] == "unknown"
        assert "overlapping area" in results[name]["detail"]
    for name, distance in (("partial", 0), ("gap", 0.05)):
        assert results[name]["status"] == "pass"
        assert results[name]["measured"]["plane_distance_mm"] == distance


@pytest.mark.parametrize("cover_z,status", [(12.05, "pass"), (12.050001, "fail")])
def test_flush_inclusive_tolerance(tmp_path: Path, cover_z: float, status: str) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    base = BRepPrimAPI_MakeBox(10, 10, 12).Shape()
    cover = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, cover_z), 10, 10, 3).Shape()
    target = dict(kind="faces_flush_within", part_a=0, part_b=1, tolerance_mm=0.05)
    results = run_brep_checks(_make_compound_step(tmp_path, base, cover), [
        dict(target, id="selected", face_a="max_z", face_b="min_z"),
        dict(target, id="best"),
    ])["results"]
    for name in ("selected", "best"):
        expected = 0.05 if status == "pass" else 0.050001
        assert results[name]["measured"]["plane_distance_mm"] == expected
        assert f"{expected}mm" in results[name]["detail"]
    assert [results[name]["status"] for name in ("selected", "best")] == [status, status]


def test_flush_interval(tmp_path: Path) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    step = _make_compound_step(tmp_path, *[
        BRepPrimAPI_MakeBox(gp_Pnt(x, y, 0), 10, 10, 10).Shape()
        for x, y in [(0, 0), (10.05, 0), (9.95, 0), (10.05, 20)]
    ])
    seat = dict(kind="faces_flush_within", part_a=0, part_b=1, face_a="max_x", face_b="min_x",
                min_plane_distance_mm=0.05, tolerance_mm=0.05)
    invalid = [
        {k: v for k, v in seat.items() if k != missing}
        for missing in ("face_a", "face_b", "tolerance_mm")
    ] + [
        dict(seat, face_a="max_z", face_b="max_z"), dict(seat, part_b=3),
        dict(seat, min_plane_distance_mm=0.06),
        *(dict(seat, min_plane_distance_mm=v) for v in (None, False, -1, "0", float("inf"), float("nan"))),
    ]
    results = run_brep_checks(step, [
        dict(seat, id="exact"),
        dict(seat, id="reverse", part_a=1, part_b=0, face_a="min_x@5,5", face_b="max_x@5,5"),
        dict(seat, id="below", min_plane_distance_mm=0.050001, tolerance_mm=1),
        dict(seat, id="above", min_plane_distance_mm=0, tolerance_mm=0.049999),
        dict(seat, id="penetration", part_b=2, min_plane_distance_mm=0),
        *(dict(t, id=str(i)) for i, t in enumerate(invalid)),
    ])["results"]
    for tid in ("exact", "reverse"):
        assert results[tid]["status"] == "pass", results[tid]
    assert results["exact"]["expected"] == {"min_plane_distance_mm": 0.05, "max_plane_distance_mm": 0.05}
    for tid in ("below", "above", "penetration"):
        assert results[tid]["status"] == "fail", results[tid]
    assert results["penetration"]["measured"]["plane_distance_mm"] == -0.05
    for i, target in enumerate(invalid):
        assert results[str(i)]["status"] == "unknown", target


@pytest.mark.parametrize("left,right", [(10, 9), (9, 10)])
def test_flush_tolerances_follow_pad_positions(tmp_path: Path, left: int, right: int) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    base = BRepPrimAPI_MakeBox(gp_Pnt(-40, -10, 0), 80, 20, 5).Shape()
    cover = BRepPrimAPI_MakeBox(gp_Pnt(-40, -10, 10), 80, 20, 3).Shape()
    targets = []
    for x, height, tol in [(-30, left, 0), (30, right, 1)]:
        pad = BRepPrimAPI_MakeBox(gp_Pnt(x - 5, -5, 5), 10, 10, height - 5).Shape()
        base = BRepAlgoAPI_Fuse(base, pad).Shape()
        targets.append(dict(id=str(x), kind="faces_flush_within", part_a=0, part_b=1,
                            face_a=f"max_z@{x},0", face_b=f"min_z@{x},0", tolerance_mm=tol))
    results = run_brep_checks(_make_compound_step(tmp_path, base, cover), targets)["results"]
    for target, height in zip(targets, (left, right)):
        result = results[target["id"]]
        assert result["status"] == ("pass" if height == 10 or target["id"] == "30" else "fail"), result
        assert result["measured"]["plane_distance_mm"] == 10 - height
        for key in ("face_a", "face_b"):
            assert result["expected"][key] == target[key]


def test_positional_flush_requires_unique_interior_pair(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Pnt

    block = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    cover = BRepPrimAPI_MakeBox(gp_Pnt(-5, -5, 10), 20, 20, 2).Shape()
    hole = BRepPrimAPI_MakeCylinder(2, 12).Shape()
    drilled = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(gp_Pnt(-5, -5, 0), 10, 10, 10).Shape(), hole).Shape()
    slot = BRepPrimAPI_MakeBox(gp_Pnt(2, -1, 3), 9, 12, 4).Shape()
    stacked = BRepAlgoAPI_Cut(block, slot).Shape()
    step = _make_compound_step(tmp_path, block, cover, drilled, stacked)
    seat = dict(kind="faces_flush_within", part_a=0, part_b=1, tolerance_mm=0,
                face_a="max_z@4,4", face_b="min_z@4,4")
    invalid = [
        dict(seat, face_a="max_z"), dict(seat, face_b="min_z:0"),
        dict(seat, face_a="max_z:0@4,4"), dict(seat, face_a="max_z@4,5"),
        dict(seat, face_b="max_z@4,4"), dict(seat, part_b=2, face_b="min_x@4,4"),
        dict(seat, part_a=3),
        *(dict(seat, part_a=2, face_a=f"max_z@{p}", face_b=f"min_z@{p}")
          for p in ("0,0", "2,0", "5,0", "6,0", "nan,0", "1e999,0", "4", "4,4,4")),
    ]
    targets = [dict(t, id=str(i)) for i, t in enumerate(invalid)]
    targets.append(dict(seat, id="inside", part_a=2, face_a="max_z@4.0,0", face_b="min_z@4,0"))
    # Only Z can be 8 on the drilled block. Reversing the coordinate order misses it.
    for axis in "xy":
        targets.append(dict(seat, id=axis, part_b=2, tolerance_mm=5,
                            face_a=f"min_{axis}@4,8", face_b=f"max_{axis}@4,8"))
    results = run_brep_checks(step, targets)["results"]
    for tid in ("inside", "x", "y"):
        assert results[tid]["status"] == "pass", results[tid]
    for i, target in enumerate(invalid):
        assert results[str(i)]["status"] == "unknown", target
        assert results[str(i)]["expected"]["face_a"] == target["face_a"]


def test_pair_fields_are_kind_specific(tmp_path: Path) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    step = _make_compound_step(tmp_path, *[
        BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 10, 10, 10).Shape() for x in (0, 10.05)
    ])
    pair = dict(part_a=0, part_b=1)
    flush = dict(pair, kind="faces_flush_within", face_a="max_x", face_b="min_x", tolerance_mm=0.1)
    clearance = dict(pair, kind="clearance_within", min_clearance_mm=0.08)
    invalid = [
        (flush, "min_clearance_mm", 0.08),
        (flush, "max_clearance_mm", 0.04),
        (clearance, "tolerance_mm", 0.1),
        (dict(pair, kind="no_interference"), "min_clearance_mm", 0.08),
        (dict(pair, kind="coaxial_within"), "face_a", "max_x"),
    ]
    results = run_brep_checks(step, [
        dict(flush, id="flush"),
        *(dict(target, id=str(i), **{field: value}) for i, (target, field, value) in enumerate(invalid)),
        dict(clearance, id="clearance"),
    ])["results"]
    assert results["flush"]["status"] == "pass"
    assert results["flush"]["measured"]["plane_distance_mm"] == pytest.approx(0.05)
    assert results["clearance"]["status"] == "fail"
    for i, (target, field, _) in enumerate(invalid):
        result = results[str(i)]
        assert result["status"] == "unknown", (target, field, result)
        assert field in result["detail"]


def test_selected_flush_planes(tmp_path: Path) -> None:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeSphere
    from OCP.gp import gp_Pnt

    boxes = [
        BRepPrimAPI_MakeBox(gp_Pnt(x, y, 0), 10, 10, 10).Shape()
        for x, y in [(0, 0), (9.5, 0), (10, 30), (10, 0)]
    ]
    # A flat at x=10 is not a max_x face when a dome reaches x=12.
    dome = BRepPrimAPI_MakeSphere(gp_Pnt(10, 5, 5), 2).Shape()
    capped = BRepAlgoAPI_Fuse(boxes[0], dome).Shape()
    step = _make_compound_step(tmp_path, *boxes, capped)
    base = dict(kind="faces_flush_within", part_a=0, part_b=3, tolerance_mm=0.1)
    seat = dict(base, face_a="max_x", face_b="min_x")
    targets = [
        dict(seat, id="contact"),
        dict(seat, id="penetration", part_b=1),
        dict(seat, id="boundary", part_b=1, tolerance_mm=0.5),
        dict(seat, id="lateral", part_b=2),
        dict(base, id="aligned", face_a="min_y", face_b="min_y"),
        dict(base, id="separate", part_b=2, face_a="max_y", face_b="max_y"),
        dict(base, id="coplanar", part_b=2, face_a="max_z", face_b="max_z"),
        dict(base, id="legacy"),
    ]
    invalid = [
        dict(base, face_a="max_x"), dict(base, face_b="min_x"),
        dict(seat, face_a=None), dict(seat, face_a="side"), dict(seat, face_b="min_z"),
        dict(seat, part_a=4), dict(seat, part_b="missing"),
        *(dict(seat, face_a=f"max_x:{rank}") for rank in ("", "-1", "1.5", "1", "0:1")),
        *(dict(seat, tolerance_mm=v) for v in (None, True, -1, "bad", float("inf"), float("nan"))),
    ]
    targets.extend(dict(t, id=f"invalid_{i}") for i, t in enumerate(invalid))
    results = run_brep_checks(step, targets)["results"]
    for tid in ("contact", "boundary", "aligned", "coplanar", "legacy"):
        assert results[tid]["status"] == "pass", results[tid]
    for tid, distance in (("penetration", 0.5), ("separate", 30)):
        assert results[tid]["status"] == "fail", results[tid]
        assert results[tid]["measured"] == {"plane_distance_mm": distance, "plane_angle_deg": 0}
    for tid in ["lateral", *(f"invalid_{i}" for i in range(len(invalid)))]:
        assert results[tid]["status"] == "unknown", (tid, results[tid])


@pytest.mark.parametrize("gap", [5, -10])
def test_imported_part_reference_recovery(tmp_path: Path, monkeypatch, gap) -> None:
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package
    from app import cad_generation as cad, project_io

    package = import_step_package(_two_boxes_step(tmp_path, gap), tmp_path / "boxes.aieng")
    extract_topology_package(package, backend="occ")
    monkeypatch.setattr(project_io, "get_project", lambda *_: {"aieng_file": package.name})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: package)
    before = package.read_bytes()
    missing = cad.get_named_part_bbox(None, tmp_path.name, "guess")
    assert missing["status"] == "error"
    assert missing["available_parts"] == ["body_001", "body_002"]
    hint = missing["part_reference_hint"]
    a, b = hint["candidates"]
    assert not hint["truncated"]
    assert a["bounding_box_mm"] == pytest.approx([0, 0, 0, 10, 10, 10], abs=1e-4)
    found = cad.get_named_part_bbox(None, tmp_path.name, b["id"])
    assert found["center"] == [15 + gap, 5, 5]
    target = dict(kind="no_interference", part_a=a["id"], part_b=b["id"])
    report = cad.validate_targets(None, tmp_path.name, {"targets": [
        dict(kind="no_interference"), dict(target, part_b="guess"), target,
    ]})
    assert report["part_reference_hint"] == hint
    omitted, guessed, exact = report["targets"]
    assert omitted["status"] == guessed["status"] == "unknown"
    # Coincident boxes cannot be uniquely matched back to STEP, even by ID.
    assert exact["status"] == ("pass" if gap == 5 else "unknown")
    assert package.read_bytes() == before


@pytest.fixture
def imported_boxes(tmp_path, monkeypatch):
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package
    from app import cad_generation as cad, project_io

    def create(gap=0):
        step = _two_boxes_step(tmp_path, gap)
        package = import_step_package(step, tmp_path / "boxes.aieng")
        extract_topology_package(package, backend="occ")
        monkeypatch.setattr(project_io, "get_project", lambda *_: {"aieng_file": package.name})
        monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: package)
        return package, step, brief

    brief = {"validation_targets": []}
    monkeypatch.setattr(cad, "load_cad_brief", lambda *_: brief)
    return create


@pytest.mark.parametrize("gap,limit,status", [
    (0, 1, "no_interference"), (-2, 1, "collision"), (0, 0, "incomplete"),
])
def test_direct_step_inspection(imported_boxes, gap, limit, status):
    from app import cad_generation as cad

    package, _, _ = imported_boxes(gap)
    before = package.read_bytes()
    result = cad.diagnose(None, "boxes", {"max_brep_interference_pairs": limit})
    assert result["snapshot"]["interference"]["status"] == status
    assert "fidelity_crude" not in result["triggers"]
    assert "whole solids" in result["honesty"]
    assert package.read_bytes() == before
    if status == "collision":
        assert any("assembly positions" in a["fix"] for a in result["repair_actions"])
    if status != "no_interference":
        assert result["verdict"] == "needs_repair"
        assert result["blocking_issues"]
        return

    assert result["verdict"] == "ready", result
    assert not result["repair_actions"]
    assert "checks performed" in result["contract"]
    for detail in ("compact", "full"):
        review = cad.design_review(None, "boxes", {"response_detail": detail})
        assert not review["fidelity"]["findings"]
        assert not review["actions"]
        assert "edit" not in review["recommendation"] + review["message"]
    assert package.read_bytes() == before


def test_direct_step_brief_blockers(imported_boxes):
    from app import cad_generation as cad

    _, _, brief = imported_boxes()
    brief["validation_targets"] = [
        dict(kind=kind, part_a="missing", part_b="body_002")
        for kind in ("coaxial_within", "faces_flush_within")
    ]
    unresolved = cad.diagnose(None, "boxes")
    assert unresolved["verdict"] == "needs_repair"
    assert unresolved["snapshot"]["brief_targets"]["unknown"] == 2
    assert len(unresolved["blocking_issues"]) == 2
    brief["validation_targets"] = [dict(kind="part_count", count=3)]
    failed = cad.diagnose(None, "boxes")
    assert "brief_targets_failing" in failed["triggers"]
    assert failed["verdict"] == "needs_repair"
    assert any("imported revision" in a["fix"] for a in failed["repair_actions"])


def test_direct_step_audit_blocker(imported_boxes, monkeypatch):
    from app import cad_generation as cad

    imported_boxes()
    monkeypatch.setattr(cad, "critique", lambda *_: {"status": "ok", "verdict": "fails_audit"})
    result = cad.diagnose(None, "boxes")
    assert result["verdict"] == "needs_repair"
    assert any("manufacturability" in issue for issue in result["blocking_issues"])


@pytest.mark.parametrize("member", [None, "geometry/reference.png", "geometry/generated.step"])
def test_modeling_fidelity_still_required(imported_boxes, member):
    import zipfile
    from app import cad_generation as cad

    package, step, _ = imported_boxes()
    if member:
        with zipfile.ZipFile(package, "a") as archive:
            archive.write(step, member)
    payload = {} if member else {"request_is_real_target": True}
    protected = cad.diagnose(None, "boxes", payload)
    assert "fidelity_crude" in protected["triggers"]
    assert protected["verdict"] == "needs_repair"
    assert cad.design_review(None, "boxes", payload)["fidelity"]["findings"]


def test_direct_step_assembly_and_generated_precedence(tmp_path: Path, monkeypatch) -> None:
    import zipfile
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package
    from app import cad_generation as cad, project_io

    def cylinder(x, z):
        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 0, z), gp_Dir(0, 0, 1)), 5, 10).Shape()

    step = _make_compound_step(tmp_path, cylinder(0, 0), cylinder(2, 11))
    package = import_step_package(step, tmp_path / "import.aieng")
    extract_topology_package(package, backend="occ")
    monkeypatch.setattr(project_io, "get_project", lambda *_: {"aieng_file": package.name})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: package)
    monkeypatch.setattr(cad, "load_cad_brief", lambda *_: None)
    pair = dict(part_a="body_001", part_b="body_002")
    targets = [
        dict(kind="no_interference", **pair),
        dict(kind="faces_flush_within", tolerance_mm=0.01, **pair),
        dict(kind="coaxial_within", tolerance_mm=0.01, **pair),
    ]
    report = cad.validate_targets(None, tmp_path.name, {"targets": targets})
    clear, flush, coaxial = report["targets"]
    assert clear["status"] == "pass"
    assert flush["status"] == "fail" and flush["measured"]["plane_distance_mm"] == 1
    assert coaxial["status"] == "fail" and coaxial["measured"]["axis_distance_mm"] == 2
    snapshot = cad.diagnose(None, tmp_path.name)["snapshot"]
    assert snapshot["interference"]["status"] == "no_interference"

    # An edited package without its build must not validate the original base.
    indexed = {"targets": [dict(kind="no_interference", part_a=0, part_b=1)]}
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/source.py", "# edited")
    assert cad.validate_targets(None, tmp_path.name, indexed)["verdict"] == "unknown"
    assert cad.diagnose(None, tmp_path.name)["snapshot"]["interference"]["status"] == "incomplete"
    with zipfile.ZipFile(package, "a") as archive:
        archive.write(_make_compound_step(tmp_path, cylinder(0, 0), cylinder(2, 9)), "geometry/generated.step")
    assert cad.validate_targets(None, tmp_path.name, indexed)["verdict"] == "fail"
    assert cad.diagnose(None, tmp_path.name)["snapshot"]["interference"]["status"] == "collision"


def test_ranked_flush_planes_through_validate_targets(tmp_path: Path, monkeypatch) -> None:
    import zipfile
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from app import cad_generation as cad

    # Two top lands at z=10 share one rank; the seat at z=6 is rank one.
    block = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    groove = BRepPrimAPI_MakeBox(gp_Pnt(2, -1, 6), 6, 12, 5).Shape()
    lower = BRepAlgoAPI_Cut(block, groove).Shape()
    upper = BRepPrimAPI_MakeBox(gp_Pnt(3, 0, 5), 4, 10, 8).Shape()
    notch = BRepPrimAPI_MakeBox(gp_Pnt(2, -1, 4), 3, 12, 2).Shape()
    upper = BRepAlgoAPI_Cut(upper, notch).Shape()
    package = tmp_path / "seat.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps({"entities": [{"type": "solid"}] * 2}))
        archive.write(_make_compound_step(tmp_path, lower, upper), "geometry/generated.step")
    monkeypatch.setattr(cad, "_resolve_package_for_assembly", lambda *_: (package, None))
    seat = dict(kind="faces_flush_within", part_a=0, part_b=1, tolerance_mm=0,
                face_a="max_z:1", face_b="min_z:1")
    report = cad.validate_targets(None, "seat", {"targets": [
        seat, dict(seat, face_b="min_z:0"), dict(seat, face_a="max_z"),
    ]})
    aligned, penetration, ambiguous = report["targets"]
    assert aligned["status"] == "pass", aligned
    assert penetration["status"] == "fail"
    assert penetration["measured"]["plane_distance_mm"] == 1
    assert ambiguous["status"] == "unknown"


def test_faces_flush_within_detects_gap(tmp_path: Path) -> None:
    """Two boxes whose adjacent faces are parallel but separated by 0.5mm."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    a = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10.0, 10.0, 10.0).Shape()
    b = BRepPrimAPI_MakeBox(gp_Pnt(0, 10.5, 0), 10.0, 10.0, 10.0).Shape()
    step_path = _make_compound_step(tmp_path, a, b)

    topo = {
        "entities": [
            {"id": "b1", "type": "solid", "name": "a", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "b2", "type": "solid", "name": "b", "bounding_box": [0, 10.5, 0, 10, 20.5, 10]},
        ]
    }
    report = run_brep_checks(
        step_path,
        [{"id": "t1", "kind": "faces_flush_within", "part_a": "a", "part_b": "b", "tolerance_mm": 0.1}],
        topology_map=topo,
    )
    assert "error" not in report
    assert report["results"]["t1"]["status"] == "fail"
    measured = report["results"]["t1"]["measured"]
    assert measured["plane_distance_mm"] >= 0.4


def test_missing_ocp_returns_graceful_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """If the runner subprocess cannot import OCP, we surface an error honestly."""
    step_path = _make_box_step(tmp_path, 10, 10, 10)

    def _fake_run(*args, **kwargs):
        class _FakeProc:
            returncode = 1
            stderr = "OCP import failed"
            stdout = ""
        return _FakeProc()

    monkeypatch.setattr("app.brep_geometry_checks.run_limited", _fake_run)
    report = run_brep_checks(
        step_path,
        [{"id": "t1", "kind": "no_interference", "part_a": 0, "part_b": 1}],
    )
    assert "error" in report
    assert report["results"]["t1"]["status"] == "unknown"


def _diagnose_boxes(tmp_path, monkeypatch, positions, limit=None, *, include_step=True,
                    entities=None, brief=None, review=None, shapes=None):
    import zipfile
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from app import cad_generation as cad

    boxes = shapes or [BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 10, 10, 10).Shape() for x in positions]
    # Assembly wrapper, duplicate names, stale disjoint boxes and missing bounds
    # must not change which STEP solids are physically checked.
    if entities is None:
        entities = [{"type": "solid", "assembly": True}]
        for i in range(len(boxes)):
            leaf = {"type": "solid", "name": "box"}
            if i:
                leaf["bounding_box"] = [100 * i, 0, 0, 100 * i + 10, 10, 10]
            entities.append(leaf)
    package = tmp_path / "boxes.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps({"entities": entities}))
        if include_step:
            archive.write(_make_compound_step(tmp_path, *boxes), "geometry/generated.step")
    monkeypatch.setattr(cad, "design_review", lambda *_: review or {"status": "ok", "summary": {}})
    monkeypatch.setattr(cad, "_resolve_package_for_assembly", lambda *_: (package, None))
    monkeypatch.setattr(cad, "load_cad_brief", lambda *_: brief)
    args = {} if limit is None else {"max_brep_interference_pairs": limit}
    return cad.diagnose(None, tmp_path.name, args)


def test_incremental_step_sweep_matches_cold(tmp_path, monkeypatch):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt, gp_Trsf, gp_Vec
    from OCP.TopLoc import TopLoc_Location
    from app.brep_geometry_checks import _project_cache

    block = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    plug = BRepPrimAPI_MakeBox(gp_Pnt(4, 4, 4), 2, 2, 2).Shape()
    pocket = BRepPrimAPI_MakeBox(gp_Pnt(3, 3, 3), 4, 4, 8).Shape()
    cut = BRepAlgoAPI_Cut(block, pocket).Shape()

    def moved(x):
        transform = gp_Trsf()
        transform.SetTranslation(gp_Vec(x, 0, 0))
        return block.Moved(TopLoc_Location(transform))

    def sweep(first, x, limit=None):
        return _diagnose_boxes(tmp_path, monkeypatch, [], limit, shapes=[first, plug, moved(30), moved(x)])

    def check(first, x, reused, fresh, collisions, limit=None):
        warm = sweep(first, x, limit)
        _project_cache.cache_clear()
        cold = sweep(first, x, limit)
        for result, hits, misses in [(warm, reused, fresh), (cold, 0, reused + fresh)]:
            snapshot = result["snapshot"]
            assert snapshot["interference"]["collision_count"] == collisions
            coverage = snapshot["brep_pair_coverage"]
            assert coverage.pop("reused_pairs") == hits
            assert coverage.pop("fresh_pairs") == misses
        assert warm == cold

    sweep(block, 40)
    check(block, 40, 2, 0, 1)
    check(cut, 40, 1, 1, 0)  # Identical outer bounds, plug now clears.
    check(cut, 39, 1, 1, 1)  # Touch becomes penetration.
    check(cut, 39, 1, 0, 0, limit=1)  # Deeper overlap ranks the plug first.
    check(cut, 50, 1, 0, 0)  # Moved pair drops out of candidate set.
    check(cut, 50, 0, 0, 0, limit=0)


@pytest.mark.parametrize("limit,checked", [(None, 11), (10, 10), (0, 0)])
def test_default_expands_only_without_explicit_cap(tmp_path, monkeypatch, limit, checked):
    result = _diagnose_boxes(tmp_path, monkeypatch, range(0, 120, 10), limit)
    coverage = result["snapshot"]["brep_pair_coverage"]
    assert coverage["exact_pairs"] == checked
    assert coverage["filtered_pairs"] == 55
    assert coverage["unchecked_pairs"] == 11 - checked
    assert result["verdict"] == ("ready" if checked == 11 else "needs_repair")


def test_default_exhaustion_preserves_partial_evidence(tmp_path, monkeypatch):
    # 17 distinct, mutually overlapping solids: 136 candidates.
    result = _diagnose_boxes(tmp_path, monkeypatch, [i / 2 for i in range(17)])
    coverage = result["snapshot"]["brep_pair_coverage"]
    assert coverage["exact_pairs"] == 128
    assert coverage["unchecked_pairs"] == 8
    assert coverage["capped"]
    assert not result["snapshot"]["interference"]["complete"]
    assert result["snapshot"]["interference"]["collision_count"] == 128


def test_default_stops_expansion_near_timeout(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import brep_geometry_checks as brep

    # Send an expired deadline to the runner without changing the subprocess clock.
    monkeypatch.setattr(brep, "time", SimpleNamespace(monotonic=lambda: -1000.0))
    result = _diagnose_boxes(tmp_path, monkeypatch, range(0, 120, 10))
    coverage = result["snapshot"]["brep_pair_coverage"]
    assert coverage["exact_pairs"] == 10
    assert coverage["unchecked_pairs"] == 1
    assert result["snapshot"]["interference"]["status"] == "incomplete"
    assert result["verdict"] == "needs_repair"


def test_default_filters_rotated_gap_not_touch_or_containment(tmp_path):
    from math import pi
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax1, gp_Pnt, gp_Trsf
    from OCP.TopLoc import TopLoc_Location

    rot = gp_Trsf()
    rot.SetRotation(gp_Ax1(), pi / 4)

    def bar(y, inset=0):
        width = 2 - 2 * inset
        shape = BRepPrimAPI_MakeBox(gp_Pnt(inset, y, inset), 18 + width, width, width).Shape()
        return shape.Moved(TopLoc_Location(rot))

    step = _make_compound_step(tmp_path, bar(0), bar(2), bar(6), bar(0.5, 0.5))
    topology = {"entities": [{"type": "solid"}] * 4}
    full = run_brep_checks(step, [], topology, assembly_pair_limit=6)
    auto = run_brep_checks(step, [], topology, assembly_pair_limit="auto")
    assert full["candidates"] == 6
    assert auto["candidates"] == 2
    assert len(auto["targets"]) == 2
    assert {
        tuple(sorted((t["part_a"], t["part_b"]))): auto["results"][t["id"]]["status"]
        for t in auto["targets"]
    } == {(0, 1): "pass", (0, 3): "fail"}


@pytest.fixture
def overlapping_bounds():
    return [
        {"type": "solid", "name": "left", "bounding_box": [0, 0, 0, 10, 10, 10]},
        {"type": "solid", "name": "right", "bounding_box": [2, 0, 0, 12, 10, 10]},
    ]


@pytest.mark.parametrize("offset,limit,verdict,failures", [
    (12, 0, "ready", 0),  # STEP bounds prove separation despite stale topology
    (10, 1, "ready", 0),  # exact touch
    (10, 0, "needs_repair", 0),  # no Boolean budget
    (2, 1, "needs_repair", 1),  # only the exact collision fails
])
def test_automatic_overlap_is_not_a_structural_failure(
    tmp_path, monkeypatch, overlapping_bounds, offset, limit, verdict, failures,
):
    review = {
        "status": "ok", "summary": {"spatial_summary": {"deep_overlaps": 1}},
        "findings": [{"id": "bbox", "rule": "bbox_interference"}],
        "actions": [{"finding_id": "bbox"}],
    }
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, offset], limit, entities=overlapping_bounds, review=review)
    assert result["verdict"] == verdict
    assert result["snapshot"]["structural"]["fail"] == failures
    assert result["snapshot"]["bbox_advisory"]["deep_overlaps"] == 1
    evidence = result["snapshot"]["interference"]
    assert evidence["collision_count"] == failures
    assert "spatial_overlap" not in result["triggers"]
    actions = result["repair_actions"]
    if failures:
        assert evidence["status"] == "collision"
        assert len(actions) == 1
        assert all(word in actions[0]["issue"] for word in ("left", "right", "800"))
    elif verdict == "ready":
        assert evidence["status"] == "no_interference"
        assert not actions
    else:
        assert evidence["status"] == "incomplete"
        assert len(actions) == 1 and "max_brep_interference_pairs=1" in actions[0]["fix"]


def test_ready_marks_review_and_fidelity_suggestions_optional(tmp_path, monkeypatch):
    review = {
        "status": "ok", "summary": {},
        "actions": [{"finding_id": "hole", "suggested_fix": "round it"}],
        "fidelity": {"level": "basic", "findings": [{"rule": "featureless_box", "suggested_fix": "detail"}]},
    }
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10], 1, review=review)
    assert result["verdict"] == "ready"
    assert result["repair_actions"] == [
        {"finding_id": "hole", "suggested_fix": "round it", "optional": True},
        {"source": "fidelity", "issue": "featureless_box", "fix": "detail", "optional": True},
    ]
    assert "optional" not in review["actions"][0]


def test_clean_step_does_not_override_brief_overlap_or_symmetry(tmp_path, monkeypatch, overlapping_bounds):
    result = _diagnose_boxes(
        tmp_path, monkeypatch, [0, 10], 1, entities=overlapping_bounds,
        brief={"validation_targets": [{"kind": "no_deep_overlap"}]},
        review={
            "status": "ok", "summary": {"broken_symmetry": ["arms"]},
            "findings": [{"id": "a", "rule": "contained_part"}, {"id": "b", "rule": "broken_symmetry"}],
            "actions": [{"finding_id": "a"}, {"finding_id": "b"}],
        },
    )
    assert result["verdict"] == "needs_repair"
    assert result["snapshot"]["brief_targets"]["fail"] == 1
    assert result["snapshot"]["structural"]["fail"] == 0
    assert {"brief_targets_failing", "broken_symmetry"} <= set(result["triggers"])
    assert any("arms" in issue for issue in result["blocking_issues"])
    symmetry, brief = result["repair_actions"]
    assert symmetry == {"finding_id": "b"}
    assert brief["source"] == "validate_targets" and "overlap" in brief["issue"]


def test_unresolved_brief_pair_needs_verification_even_after_complete_sweep(tmp_path, monkeypatch):
    result = _diagnose_boxes(
        tmp_path, monkeypatch, [0, 10], 1,
        brief={"validation_targets": [{"kind": "no_interference", "part_a": "missing", "part_b": 1}]},
    )
    assert result["snapshot"]["interference"]["status"] == "no_interference"
    assert result["snapshot"]["brief_targets"]["unknown"] == 1
    assert result["verdict"] == "needs_repair"
    action, = result["repair_actions"]
    assert action["source"] == "validate_targets"
    assert "cad.validate_targets" in action["fix"]


@pytest.mark.parametrize("part,status", [(1, "fail"), ("missing", "unknown")])
def test_brief_clearance_independent_of_disjoint_sweep(tmp_path, monkeypatch, part, status):
    result = _diagnose_boxes(
        tmp_path, monkeypatch, [0, 10.2], 0,
        brief={"validation_targets": [
            {"kind": "no_interference", "part_a": 0, "part_b": 1},
            {"kind": "clearance_within", "part_a": 0, "part_b": part, "min_clearance_mm": 0.5},
        ]},
    )
    snapshot = result["snapshot"]
    assert snapshot["interference"]["status"] == "no_interference"
    assert snapshot["brep_pair_coverage"]["filtered_pairs"] == 1
    assert snapshot["brief_targets"]["pass"] == snapshot["brief_targets"][status] == 1
    assert result["verdict"] == "needs_repair"
    action, = result["repair_actions"]
    assert action["source"] == "validate_targets" and "clearance" in action["issue"]


def test_brief_clearance_without_topology_is_unverified(tmp_path, monkeypatch):
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10], 1, entities=[], brief={"validation_targets": [
        {"kind": "clearance_within", "part_a": 0, "part_b": 1, "min_clearance_mm": 0.5},
    ]})
    assert result["verdict"] == "needs_repair"
    assert "clearance" in result["blocking_issues"][0]


def test_sweep_and_brief_share_one_runner_not_result_ids(tmp_path, monkeypatch):
    from unittest.mock import patch
    from app import brep_geometry_checks as checks

    with patch.object(checks, "run_limited", wraps=checks.run_limited) as run:
        result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10, 20], 1, brief={"validation_targets": [
            {"id": "brep_no_interference_000", "kind": "clearance_within",
             "part_a": 0, "part_b": 1, "min_clearance_mm": 1},
        ]})
    run.assert_called_once()
    snapshot = result["snapshot"]
    assert snapshot["brief_targets"]["fail"] == 1
    assert snapshot["interference"]["status"] == "incomplete"
    assert snapshot["brep_pair_coverage"]["checked_pairs"] == 1
    assert snapshot["brep_pair_coverage"]["unchecked_pairs"] == 1


def test_reused_brief_id_cannot_overwrite_clearance_failure(tmp_path, monkeypatch):
    pair = {"id": "fit", "part_a": 0, "part_b": 1}
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10.2], 0, brief={"validation_targets": [
        dict(pair, kind="clearance_within", min_clearance_mm=0.5),
        dict(pair, kind="no_interference"),
    ]})
    assert result["verdict"] == "needs_repair"


def test_late_collision_beats_touch_and_disjoint_pairs(tmp_path, monkeypatch):
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10, 30, 50, 70, 78], 1)
    assert "brep_interference" in result["triggers"]
    assert result["snapshot"]["interference"]["status"] == "collision"
    assert not result["snapshot"]["interference"]["complete"]
    assert len(result["repair_actions"]) == 2
    assert result["verdict"] == "needs_repair"
    assert result["snapshot"]["brep_pair_coverage"] == {
        "leaf_parts": 6, "total_possible_pairs": 15, "filtered_pairs": 13,
        "checked_pairs": 1, "exact_pairs": 1, "unchecked_pairs": 1,
        "fresh_pairs": 1, "reused_pairs": 0,
        "unknown_pairs": 0, "capped": True,
    }


@pytest.mark.parametrize("gap,limit,exact,unchecked", [(0, 1, 1, 0), (2, 0, 0, 0), (0, 0, 0, 1)])
def test_touch_needs_boolean_but_separation_does_not(tmp_path, monkeypatch, gap, limit, exact, unchecked):
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10 + gap], limit)
    coverage = result["snapshot"]["brep_pair_coverage"]
    assert coverage["exact_pairs"] == exact
    assert coverage["unchecked_pairs"] == unchecked
    assert coverage["filtered_pairs"] == 1 - exact - unchecked
    assert result["verdict"] == ("needs_repair" if unchecked else "ready")


@pytest.mark.parametrize("failure,limit", [("missing_step", 1), ("not_done", 1), ("not_done", None)])
def test_unavailable_intersection_is_not_clean(tmp_path, monkeypatch, failure, limit):
    from app import brep_geometry_checks as brep

    if failure == "not_done":
        monkeypatch.setattr(brep, "_BREP_RUNNER_TEMPLATE", brep._BREP_RUNNER_TEMPLATE.replace(
            "if not op.IsDone()", "if True"
        ))
    result = _diagnose_boxes(tmp_path, monkeypatch, [0, 10], limit, include_step=failure != "missing_step")
    coverage = result["snapshot"]["brep_pair_coverage"]
    assert coverage["exact_pairs"] == 0
    assert coverage["unknown_pairs"] == 1
    assert result["snapshot"]["interference"]["status"] == "incomplete"
    assert not coverage["capped"]
    assert result["verdict"] == "needs_repair"


def test_explicit_checks_ignore_wrapper_and_topology_order(tmp_path):
    step = _two_boxes_step(tmp_path, gap=5)
    leaves = [
        {"type": "solid", "assembly": True},
        {"type": "solid", "name": "right", "bounding_box": [15, 0, 0, 25, 10, 10]},
        {"type": "solid", "name": "duplicate", "bounding_box": [15, 0, 0, 25, 10, 10]},
        {"type": "solid", "name": "left", "bounding_box": [0, 0, 0, 10, 10, 10]},
        {"type": "solid", "name": "stale", "bounding_box": [30, 0, 0, 40, 10, 10]},
    ]
    report = run_brep_checks(step, [
        {"kind": "part_count"},
        {"kind": "no_interference", "part_a": "left", "part_b": 1},
        {"kind": "no_interference", "part_a": "stale", "part_b": 1},
        {"kind": "no_interference", "part_a": "right", "part_b": 0},
    ], {"entities": leaves})
    assert report["results"]["target_001"]["status"] == "pass"
    assert report["results"]["target_002"]["status"] == "unknown"
    assert report["results"]["target_003"]["status"] == "unknown"
