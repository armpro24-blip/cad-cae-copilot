"""Small details left out of a STEP part before it is meshed."""
from __future__ import annotations

import json
import zipfile

import pytest

b3d = pytest.importorskip("build123d")

from app import step_simplify  # noqa: E402
from test_analyze_step import _ccx_available, runtime  # noqa: E402,F401

UP = (b3d.Align.CENTER, b3d.Align.CENTER, b3d.Align.MIN)


def _step(shape, path) -> bytes:
    b3d.export_step(shape, str(path))
    return path.read_bytes()


def _plate():
    """Two bolt holes, a small through hole, a blind hole, a slot, a stud, and a cavity behind a small opening."""
    with b3d.BuildPart() as part:
        b3d.Box(120, 60, 20, align=UP)
        with b3d.Locations((-50, 0, 0), (50, 0, 0)):
            b3d.Cylinder(3.5, 20, align=UP, mode=b3d.Mode.SUBTRACT)
        with b3d.Locations((0, 20, 0)):
            b3d.Cylinder(1.5, 20, align=UP, mode=b3d.Mode.SUBTRACT)
        with b3d.Locations((20, 20, 15)):
            b3d.Cylinder(1.5, 5, align=UP, mode=b3d.Mode.SUBTRACT)
        with b3d.Locations((0, -20, 17)):
            b3d.Box(40, 2, 3, align=UP, mode=b3d.Mode.SUBTRACT)
        with b3d.Locations((-20, 20, 20)):
            b3d.Cylinder(1, 2, align=UP)
        with b3d.Locations((25, 0, 5)):
            b3d.Box(16, 16, 10, align=UP, mode=b3d.Mode.SUBTRACT)
        with b3d.Locations((25, 0, 15)):
            b3d.Cylinder(1, 5, align=UP, mode=b3d.Mode.SUBTRACT)
    return part.part


def _rows(report):
    return sorted((r["kind"], r.get("diameter_mm"), len(r["at_mm"])) for r in report["removed"])


def test_only_small_details_go_and_the_rest_stays_exact(tmp_path) -> None:
    data, report = step_simplify.simplify(_step(_plate(), tmp_path / "a.step"), 4)
    assert _rows(report) == [("hole", 3.0, 1), ("hole", 3.0, 1), ("raised", None, 1)]
    (tmp_path / "b.step").write_bytes(data)
    left = b3d.import_step(str(tmp_path / "b.step"))
    pi = 3.141592653589793
    # The slot, the bolt holes and the cavity with its opening are still there.
    assert left.volume == pytest.approx(_plate().volume + pi * 1.5**2 * 25 - pi * 1**2 * 2, rel=1e-6)
    assert report["volume_change_percent"] == pytest.approx(100 * (left.volume / _plate().volume - 1), abs=0.001)


def test_a_part_without_small_details_is_returned_as_it_is(tmp_path) -> None:
    step = _step(_plate(), tmp_path / "a.step")
    assert step_simplify.simplify(step, 1)[0] is step


def test_a_hole_with_its_bolt_stays(tmp_path) -> None:
    with b3d.BuildPart() as plate:
        b3d.Box(60, 30, 10, align=UP)
        with b3d.Locations((-20, 0, 0), (20, 0, 0)):
            b3d.Cylinder(2, 10, align=UP, mode=b3d.Mode.SUBTRACT)
    bolt = b3d.Cylinder(1.9, 30).moved(b3d.Location((-20, 0, 5)))
    _, report = step_simplify.simplify(_step(b3d.Compound(children=[plate.part, bolt]), tmp_path / "a.step"), 5)
    assert [r["at_mm"] for r in report["removed"]] == [[[20, 0, 5]]]


def test_faces_in_use_stay_and_are_found_again(tmp_path) -> None:
    from app.cae_setup_intent import resolve_face_intent
    from aieng.geometry.backend import get_backend

    def pick(data, words):
        shape = get_backend("occ").extract_topology(data)
        ids = resolve_face_intent(shape, words)["face_ids"]
        return ids, [e["bounding_box"] for e in shape["entities"] if e["id"] in ids]

    step = _step(_plate(), tmp_path / "a.step")
    (right,), box = pick(step, "right")
    data, setup, report = step_simplify.simplify_for_setup(
        step, 8, "1.5 mm radius holes", [{"at": f"@face:{right}", "force_n": 9}, {"at": "outermost top", "force_n": 10}])
    # The bolt holes are not used here. The small holes hold the part and the top of the stud is loaded.
    assert _rows(report) == [("hole", 7.0, 2)] and report["kept_because_used"] == 3
    assert setup["load"][1]["at"] == "outermost top" and len(pick(data, setup["fix"])[0]) == 2
    assert pick(data, setup["load"][0]["at"])[1] == box
    with pytest.raises(step_simplify.UnclearPlace) as unclear:
        step_simplify.simplify_for_setup(step, 8, "bolt holes", {"at": "outermost top"})
    assert unclear.value.hit["candidates"]


@pytest.mark.parametrize("extra", [{"remove_below_mm": 0}, {"remove_below_mm": True}, {"remove_below_mm": 2, "project_id": "p"}])
def test_the_option_is_refused_before_a_project_exists(runtime, tmp_path, extra) -> None:  # noqa: F811
    _step(b3d.Box(10, 10, 10), tmp_path / "a.step")
    out = runtime.invoke_tool("cae.analyze_step", {"step_path": str(tmp_path / "a.step"), "material": "Al6061-T6", "fix": "left",
                                                   "load": {"at": "right", "force_n": 1}, **extra})
    assert out["code"] == "bad_input" and not runtime.invoke_tool("aieng.list_projects", {}).get("projects")


def test_a_hole_that_governs_is_named_after_the_solve(runtime, tmp_path) -> None:  # noqa: F811
    """A strip in tension: 10 MPa without the hole and about 30 MPa at its edge (Kirsch)."""
    if not _ccx_available():
        pytest.skip("CalculiX is not installed")
    pytest.importorskip("gmsh")
    with b3d.BuildPart() as strip:
        b3d.Box(120, 40, 6)
        b3d.Cylinder(2, 6, mode=b3d.Mode.SUBTRACT)
    _step(strip.part, tmp_path / "strip.step")
    out = runtime.invoke_tool("cae.analyze_step", {
        "step_path": str(tmp_path / "strip.step"), "material": "Al6061-T6", "fix": "left", "mesh_size_mm": 5,
        "load": {"at": "right", "force_n": 2400, "direction": "+X"}, "remove_below_mm": 5})
    assert out["status"] == "ok", out
    place, = out["simplified"]["stress_check"]["need_a_look"]
    assert place["at_mm"] == [0, 0, 0] and place["stress_mpa"] == pytest.approx(10, rel=0.03)
    assert place["possible_mpa"] == pytest.approx(30.6, rel=0.03)
    report = open(runtime.invoke_tool("report.generate", {"project_id": out["project_id"]})["report_path"], encoding="utf-8").read()
    made = runtime.invoke_tool("cad.export_step", {"project_id": out["project_id"], "output_path": "simple.step"})
    assert made["user_files"] == [str(tmp_path / "simple.step")]  # beside the part, not in the temporary folder
    assert "Details left out before meshing" in report and "hole Ø 4 mm" in report
