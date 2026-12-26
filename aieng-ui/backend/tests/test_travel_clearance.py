"""Continuous rotation evidence on real STEP solids."""
import pytest

pytest.importorskip("OCP.STEPControl")
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from app.brep_geometry_checks import run_brep_checks


@pytest.fixture
def assembly(tmp_path):
    step = tmp_path / "rotation.step"
    writer = STEPControl_Writer()
    leaves = []
    for key, box in {
        "arm": [12, 2, 0, 14, 4, 2],
        "stop": [2, -8, 0, 4, -6, 2],
        "lid": [-15, -15, 3, 20, 20, 4],
    }.items():
        shape = BRepPrimAPI_MakeBox(gp_Pnt(*box[:3]), gp_Pnt(*box[3:])).Shape()
        assert writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
        leaves.insert(0, {"type": "solid", "id": key, "bounding_box": box})
    assert writer.Write(str(step)) == IFSelect_RetDone
    motion = dict(axis_origin_mm=[3, 3, 0], axis_direction=[0, 0, 7], travel_deg=180,
                  moving_body_ids=["arm"], fixed_body_ids=["stop", "lid"],
                  clearance_body_ids=["stop"], min_clearance_mm=2)
    return step, {"entities": leaves}, motion


def test_signed_rotation_selective_clearance_and_static_cache(assembly):
    step, topo, motion = assembly
    target = dict(id="initial", kind="clearance_within", part_a="arm", part_b="stop",
                  min_clearance_mm=10)

    def run(travel):
        return run_brep_checks(step, [target], topo, project_id="test-travel", assembly_pair_limit=10,
                               motion_criteria=dict(motion, travel_deg=travel))

    positive = run(180)
    # The lid is only 1 mm away but excluded from this requirement.
    assert positive["travel_clearance"]["verdict"] == "pass", positive
    assert positive["travel_clearance"]["evaluations"] > 3
    negative = run(-270)
    assert positive["explicit_results"] == negative["explicit_results"]
    assert negative["explicit_results"]["initial"]["status"] == "pass"
    # Both endpoints and the midpoint are clear; refinement must find the stop.
    witness = negative["travel_clearance"]
    assert witness["verdict"] == "fail", witness
    assert (witness["moving_body_id"], witness["clearance_body_id"]) == ("arm", "stop")
    assert -120 < witness["angle_deg"] < -60
    assert 0 <= witness["distance_mm"] < 2


@pytest.mark.parametrize("case", ["zero", "ambiguous", "threshold", "budget"])
def test_unresolved_travel_never_passes(assembly, case):
    step, topo, motion = assembly
    if case == "zero":
        motion["min_clearance_mm"] = 0
    elif case == "ambiguous":
        lid, stop, arm = topo["entities"]
        stop["bounding_box"] = arm["bounding_box"]
    else:
        motion.update(clearance_body_ids=["lid"], min_clearance_mm=1 if case == "threshold" else 0.999)
    proof = run_brep_checks(step, [], topo, motion_criteria=motion)["travel_clearance"]
    assert proof["verdict"] == "unknown", proof
    if case == "budget":
        assert "budget" in proof["detail"]
        assert 3 < proof["evaluations"] <= 512
