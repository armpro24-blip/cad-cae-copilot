"""A peak stress at a sharp concave edge or a fully fixed face is flagged as singular.

Measured on the canonical bracket: the peak sat 0.75 mm from the rib-to-plate
junction and rose 11.1 -> 17.6 MPa over four mesh sizes while the displacement
agreed to 0.2 %. A plate's hole concentration converges and must not be flagged.
"""
from __future__ import annotations

import pytest

from app.stress_peak_check import (concave_edge_samples, fully_fixed_restraints, judge_stress_peak,
                                  nearest_restraint, restraint_face_boxes)

_EDGE = [(-30.0, y / 10.0, 12.0) for y in range(-25, 26)]  # the rib-end junction line


def test_a_peak_beside_a_concave_edge_is_singular() -> None:
    verdict = judge_stress_peak({"x": -30.0, "y": -1.81, "z": 12.75}, concave_samples=_EDGE,
                                element_size_mm=3.0, restraint_id=None)
    assert verdict["singular"] is True
    assert verdict["causes"] == ["concave_edge"]
    assert verdict["distance_to_concave_edge_mm"] == pytest.approx(0.75, abs=0.01)
    assert "Do not quote" in verdict["note"]


def test_a_peak_more_than_one_element_from_the_edge_is_not_blamed_on_it() -> None:
    verdict = judge_stress_peak({"x": 0.0, "y": -6.0, "z": 0.0}, concave_samples=_EDGE,
                                element_size_mm=3.0, restraint_id=None)
    assert verdict["singular"] is False
    assert verdict["causes"] == []
    assert "cae.mesh_convergence" in verdict["note"]


def test_a_peak_on_a_fully_fixed_face_is_singular() -> None:
    verdict = judge_stress_peak({"x": 40.8, "y": 22.3, "z": 12.0}, concave_samples=[],
                                element_size_mm=3.0, restraint_id="bc_004")
    assert verdict["causes"] == ["restrained_face"]
    assert "bc_004" in verdict["note"]


_CLAMP = {"bc_001": [[0.0, 0.0, 0.0, 0.0, 20.0, 10.0]]}   # the x = 0 end face of a 200 x 20 x 10 beam


def test_a_peak_within_one_element_of_a_fixed_face_is_found() -> None:
    # Measured on the STEP cantilever: the peak sat 2.49 mm from the clamp with a 3 mm mesh.
    assert nearest_restraint((2.49, 3.46, 10.0), _CLAMP, 3.0) == ("bc_001", pytest.approx(2.49))
    assert nearest_restraint((3.01, 3.46, 10.0), _CLAMP, 3.0) is None        # just beyond one element
    two = {**_CLAMP, "bc_002": [[2.0, 0.0, 0.0, 2.0, 20.0, 10.0]]}
    assert nearest_restraint((2.49, 3.46, 10.0), two, 3.0)[0] == "bc_002"    # the nearer one is named


def test_a_peak_near_a_fixed_face_is_singular_and_says_how_near() -> None:
    verdict = judge_stress_peak({"x": 2.49, "y": 3.46, "z": 10.0}, concave_samples=[],
                                element_size_mm=3.0, restraint_id="bc_001", restraint_distance_mm=2.49)
    assert verdict["singular"] is True and verdict["causes"] == ["restrained_face"]
    assert verdict["distance_to_fixed_face_mm"] == pytest.approx(2.49)
    assert verdict["distance_basis"] == "face_bounding_box"
    assert "2.49 mm (to its bounding box) from the fully fixed face of bc_001" in verdict["note"]


def test_a_peak_inside_the_fixed_face_box_reports_zero_not_on() -> None:
    assert nearest_restraint((0.0, 3.46, 5.0), _CLAMP, 3.0) == ("bc_001", 0.0)
    verdict = judge_stress_peak({"x": 0.0, "y": 3.46, "z": 5.0}, concave_samples=[],
                                element_size_mm=3.0, restraint_id="bc_001", restraint_distance_mm=0.0)
    assert verdict["distance_to_fixed_face_mm"] == 0.0
    assert "0.00 mm (to its bounding box) from" in verdict["note"]


def test_a_node_set_match_with_unknown_faces_records_no_distance() -> None:
    verdict = judge_stress_peak({"x": 0.0, "y": 3.46, "z": 5.0}, concave_samples=[],
                                element_size_mm=3.0, restraint_id="bc_001", restraint_distance_mm=None)
    assert verdict["singular"] is True
    assert "distance_to_fixed_face_mm" not in verdict and "distance_basis" not in verdict
    assert "it sits on the fully fixed face of bc_001" in verdict["note"]


def test_a_run_whose_clamps_are_unknown_is_not_called_clean() -> None:
    # A result from an earlier geometry: today's clamp faces are not that run's.
    verdict = judge_stress_peak({"x": 198.0, "y": 3.0, "z": 10.0}, concave_samples=[],
                                element_size_mm=3.0, restraint_id=None, restraints_examined=False)
    assert verdict["singular"] is False
    assert "fixed faces of the run that produced it could not be examined" in verdict["note"]
    assert "No sharp concave edge" not in verdict["note"]


@pytest.mark.parametrize(("dofs", "bindings", "fixed"), [
    ({"bc_001": [1, 3]}, {"bc_001": ["f1"]}, {"bc_001"}),                      # one clamp
    ({"bc_001": [1, 1]}, {"bc_001": ["f1"]}, set()),                           # a roller
    ({"x": [1, 1], "y": [2, 2], "z": [3, 3]}, {"x": ["f1"], "y": ["f1"], "z": ["f1"]},
     {"x", "y", "z"}),                                                         # split DOFs, same faces
    ({"x": [1, 1], "y": [2, 2], "z": [3, 3]}, {"x": ["f1"], "y": ["f2"], "z": ["f1"]},
     set()),                                                                   # split over different faces
    ({"bc_001": [1, 3]}, None, {"bc_001"}),                                    # no bindings recorded
])
def test_a_clamp_is_every_translation_fixed_on_one_face_set(dofs, bindings, fixed) -> None:
    assert fully_fixed_restraints(dofs, bindings) == fixed


def test_split_dofs_on_one_applied_node_set_are_a_clamp_without_face_bindings() -> None:
    dofs = {"x": [1, 1], "y": [2, 2], "z": [3, 3]}
    assert fully_fixed_restraints(dofs, None, {"CLAMP": ["x", "y", "z"]}) == {"x", "y", "z"}
    assert fully_fixed_restraints(dofs, None, {"A": ["x", "y"], "B": ["z"]}) == set()


def test_a_clamp_with_one_face_unmeasured_is_not_examined_but_its_node_set_still_counts() -> None:
    # bc_001 holds f1 and f2; only f1 has geometry.
    boxes, incomplete = restraint_face_boxes({"bc_001"}, {"bc_001": ["f1", "f2"]},
                                             {"f1": [0.0, 0.0, 0.0, 0.0, 20.0, 10.0]})
    assert boxes == {"bc_001": [[0.0, 0.0, 0.0, 0.0, 20.0, 10.0]]} and incomplete == ["bc_001"]
    # A peak beside the unmeasured face (not on the node set): unknown, not clean.
    away = judge_stress_peak({"x": 100.0, "y": 3.0, "z": 5.0}, concave_samples=[],
                             element_size_mm=3.0, restraint_id=None, restraints_examined=False)
    assert away["singular"] is False and "fixed faces of the run" in away["note"]
    # A peak on the clamp's own node set is still attributed to it.
    on = judge_stress_peak({"x": 0.0, "y": 3.0, "z": 5.0}, concave_samples=[], element_size_mm=3.0,
                           restraint_id="bc_001", restraint_distance_mm=None, restraints_examined=False)
    assert on["singular"] is True and on["causes"] == ["restrained_face"]


def test_unexamined_edges_are_unknown_not_clean() -> None:
    verdict = judge_stress_peak({"x": 0.0, "y": 0.0, "z": 0.0}, concave_samples=None,
                                element_size_mm=3.0, restraint_id=None)
    assert verdict["singular"] is False
    assert "unknown" in verdict["note"]


build123d = pytest.importorskip("build123d", reason="edge classification needs the CAD kernel")


def _step(tmp_path, shape) -> str:
    path = tmp_path / "model.step"
    build123d.export_step(shape, str(path))
    return str(path)


def test_a_rib_on_a_plate_has_its_junction_as_concave_edges(tmp_path) -> None:
    """Two separate solids: the re-entrant corner exists only once they are fused."""
    from build123d import Align, Box, Compound, Location

    plate = Box(120, 80, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))
    rib = Box(60, 5, 25, align=(Align.CENTER, Align.CENTER, Align.MIN)).moved(Location((0, 0, 8)))
    samples = concave_edge_samples(_step(tmp_path, Compound(children=[plate, rib])), 1.0)
    assert samples
    assert all(abs(z - 8.0) < 1e-6 and abs(x) <= 30.0 + 1e-6 and abs(y) <= 2.5 + 1e-6
               for x, y, z in samples)


def test_a_plate_with_a_hole_has_no_concave_edge(tmp_path) -> None:
    from build123d import Box, BuildPart, Hole

    with BuildPart() as bp:
        Box(200, 50, 5)
        Hole(radius=6)
    assert concave_edge_samples(_step(tmp_path, bp.part), 1.0) == []
