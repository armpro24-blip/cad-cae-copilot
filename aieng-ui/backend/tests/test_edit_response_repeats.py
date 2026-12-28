"""A compact edit response states each verdict once; the full one is unchanged."""

from __future__ import annotations

import copy

from app.cad_generation import _drop_edit_repeats

_COUNTS = {"face": {"before_count": 6, "after_count": 7}}


def _response(detail: str = "compact", *, survival: dict | None = None) -> dict:
    change = {"topology_changed": True, "entity_id_changes": copy.deepcopy(_COUNTS)}
    verification = {
        "stale_reference_risk": True,
        "topology_change": copy.deepcopy(change),
        "face_edge_survival": copy.deepcopy(survival or _COUNTS),
        "export_sanity": {"status": "pass"},
    }
    verdicts = {
        "regression_diff": {"verdict": "collateral_change", "collateral_parts": ["rib"]},
        "critique_diff": {"verdict": "clean"},
        "geometry_verification": verification,
    }
    return {
        "response_detail": detail, "topology_change": change, **verdicts,
        "last_edit_diff": {"to_revision_id": "1", "facts": [{"part": "rib"}], **copy.deepcopy(verdicts)},
    }


def test_compact_edit_response_states_each_verdict_once() -> None:
    response = _response()
    original = copy.deepcopy(response)
    out = _drop_edit_repeats(response)

    assert response == original
    assert out["last_edit_diff"] == {"to_revision_id": "1", "facts": [{"part": "rib"}]}
    assert out["geometry_verification"] == {"stale_reference_risk": True, "export_sanity": {"status": "pass"}}
    for key in ("topology_change", "regression_diff", "critique_diff"):
        assert out[key] == original[key]


def test_full_edit_response_is_unchanged() -> None:
    response = _response("full")
    assert _drop_edit_repeats(response) == response


def test_values_shown_nowhere_else_stay() -> None:
    survival = {"face": {**_COUNTS["face"], "referenced_ids_lost": ["face_003"]}}
    response = _response(survival=survival)
    response["last_edit_diff"]["regression_diff"]["verdict"] = "clean"
    del response["topology_change"]  # cad.replace_part and cad.remove_part send no separate count
    out = _drop_edit_repeats(response)

    assert out["geometry_verification"] == response["geometry_verification"]
    assert out["last_edit_diff"]["regression_diff"]["verdict"] == "clean"


def test_responses_without_a_recorded_diff_are_accepted() -> None:
    assert _drop_edit_repeats({"response_detail": "compact", "last_edit_diff": None}) == {
        "response_detail": "compact", "last_edit_diff": None}


def _box_parts(plate_height: float, pins: int) -> dict:
    boxes = {"plate": [0, 0, 0, 90, 10, plate_height]}
    boxes |= {f"pin_{i}": [10 * i, 0, plate_height, 10 * i + 5, 5, plate_height + 20] for i in range(pins)}
    return {"entities": [{"id": n, "type": "solid", "name": n, "bounding_box": b} for n, b in boxes.items()]}


def test_parts_that_changed_alike_are_named_together() -> None:
    from app.cad_generation import _diff_topology

    regression = _diff_topology(_box_parts(8, 6), _box_parts(11, 6), expected_parts={"plate"})
    pins = [f"pin_{i}" for i in range(6)]
    assert regression["collateral_parts"] == pins
    response = {"response_detail": "compact", "regression_diff": regression,
                "last_edit_diff": {"unexpected_parts": list(pins)}}
    out = _drop_edit_repeats(copy.deepcopy(response))["regression_diff"]

    moved, plate = sorted(out["changed"], key=lambda record: record["expected"])
    assert moved["parts"] == pins and moved["center_shift_mm"]["z"] == 3
    assert plate["part"] == "plate" and plate["size_delta_mm"]["z"] == 3
    assert out["collateral_parts"] == pins and out["verdict"] == "collateral_change"
    assert "6 unrelated part(s)" in out["headline"] and "pin_0" not in out["headline"]
    response["response_detail"] = "full"
    assert _drop_edit_repeats(response)["regression_diff"] == regression
