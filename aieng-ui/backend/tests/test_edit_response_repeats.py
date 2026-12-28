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
