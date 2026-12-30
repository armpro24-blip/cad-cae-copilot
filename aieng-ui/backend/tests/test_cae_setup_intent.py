"""Engineering words → face ids, with honest refusal instead of guessing.

The pre-processing step is where an engineer's intent ("fix the bottom, 500 N
down on the rib") had no expression: it had to be hand-translated into face ids,
NSET names, DOF ranges and direction vectors. These tests pin the vocabulary and,
more importantly, the refusals — a wrong face silently becomes a wrong answer.
"""
from __future__ import annotations

import math
import re

import pytest

from app.cae_setup_intent import describe_face, normalize_direction, resolve_face_intent


def _face(fid, surface="plane", normal=None, area=100.0, body="body_001", **extra):
    face = {"id": fid, "type": "face", "surface_type": surface, "area": area, "body_id": body}
    if normal is not None:
        face["normal"] = list(normal)
    face.update(extra)
    return face


# A plate (body_001) carrying a rib (body_002), like the dogfood bracket.
_BRACKET = {
    "entities": [
        {"id": "body_001", "type": "solid", "name": "base_plate"},
        {"id": "body_002", "type": "solid", "name": "rib_main"},
        _face("face_001", normal=(0, 0, -1), area=9600.0, center=[0, 0, 0]),      # plate bottom
        _face("face_002", normal=(0, 0, 1), area=9500.0, center=[0, 0, 8]),       # plate top
        _face("face_003", normal=(1, 0, 0), area=430.0, center=[60, 0, 4]),       # plate +X
        _face("face_004", normal=(-1, 0, 0), area=430.0, center=[-60, 0, 4]),     # plate -X
        _face("face_010", surface="cylinder", area=94.0, radius=2.5,
              roles=["mounting_candidate"]),
        _face("face_011", surface="cylinder", area=94.0, radius=2.5,
              roles=["mounting_candidate"]),
        _face("face_020", normal=(0, 0, 1), area=180.0, body="body_002", center=[0, 0, 33]),  # rib top
        _face("face_021", normal=(0, 0, -1), area=150.0, body="body_002", center=[0, 0, 8]),  # rib bottom
    ]
}


def test_bottom_resolves_to_the_downward_face_with_a_reason() -> None:
    hit = resolve_face_intent(_BRACKET, "bottom")
    assert hit["status"] == "ok"
    assert hit["face_ids"] == ["face_001"]
    assert "bottom" in hit["reason"] and "9600" in hit["reason"]


def test_chinese_words_work() -> None:
    assert resolve_face_intent(_BRACKET, "底面")["face_ids"] == ["face_001"]
    # Unscoped "顶面" is ambiguous here (plate top z = 8, rib top z = 33).
    assert resolve_face_intent(_BRACKET, "base_plate 顶面")["face_ids"] == ["face_002"]


def test_part_scope_disambiguates_top() -> None:
    """Both plate and rib have a +Z face; naming the part picks the right one."""
    assert resolve_face_intent(_BRACKET, "rib_main top")["face_ids"] == ["face_020"]
    assert resolve_face_intent(_BRACKET, "base_plate top")["face_ids"] == ["face_002"]


@pytest.mark.parametrize("phrase", ["bolt holes", "all bolt holes"])
def test_bolt_holes_return_the_whole_pattern(phrase) -> None:
    hit = resolve_face_intent(_BRACKET, phrase)
    assert hit["status"] == "ok"
    assert sorted(hit["face_ids"]) == ["face_010", "face_011"]
    assert "r=2.50" in hit["reason"]


def _cylinder(fid, radius, facing="inward", sweep=math.tau):
    return _face(fid, surface="cylinder", radius=radius, cylinder_facing=facing,
                 sweep_radians=sweep, roles=["mounting_candidate"])


def test_holes_exclude_rounds_boss_and_spindle_even_with_misleading_roles() -> None:
    part = {"entities": [
        _cylinder("face_001", 3, "outward", math.pi / 2),
        _cylinder("face_002", 3, "inward", math.pi / 2),
        _cylinder("face_003", 3, "outward"),
        _cylinder("face_004", 11),
        _cylinder("face_005", 3), _cylinder("face_006", 3),
    ]}
    for phrase in ("bolt holes", "3 mm radius holes"):
        assert resolve_face_intent(part, phrase)["face_ids"] == ["face_005", "face_006"]
    assert resolve_face_intent(part, "11 mm radius holes")["face_ids"] == ["face_004"]
    assert resolve_face_intent(part, "@face:face_001")["face_ids"] == ["face_001"]
    for phrase in ("holes", "3.5 mm radius holes", "6 mm holes", "3 or 11 mm radius holes"):
        assert resolve_face_intent(part, phrase)["face_ids"] == []


def test_competing_bolt_sizes_require_clarification_even_when_counts_differ() -> None:
    part = {"entities": [_cylinder("face_001", 2.75), _cylinder("face_002", 2.75),
                         _cylinder("face_003", 5)]}
    hit = resolve_face_intent(part, "bolt holes")
    assert hit["status"] == "ambiguous" and hit["candidates"] and not hit["face_ids"]
    assert resolve_face_intent(part, "5 mm radius holes")["face_ids"] == ["face_003"]


def _hole(fid, x, y, radius, body="body_001"):
    face = _cylinder(fid, radius)
    face.update(bounding_box=[x - radius, y - radius, 0, x + radius, y + radius, 6],
                axis={"direction": [0, 0, 1]}, body_id=body)
    return face


def _plate(*holes):
    top = _face("face_100", normal=[0, 0, 1], bbox=[-50, -30, 6, 50, 30, 6])
    return {"entities": [{**top, "body_id": "body_001"}, *holes]}


_FOUR = _plate(_hole("fl", -40, -20, 3), _hole("fr", 40, -20, 3), _hole("bl", -40, 20, 3), _hole("br", 40, 20, 3))


@pytest.mark.parametrize("phrase, picked", [
    ("largest hole", ["big"]), ("最大的孔", ["big"]), ("smallest holes", ["small"]),
    ("6 mm diameter holes", ["mid_1", "mid_2"]), ("Ø6 holes", ["mid_1", "mid_2"]),
    ("all 6 mm diameter hole walls", ["mid_1", "mid_2"]), ("直径6毫米孔壁", ["mid_1", "mid_2"]),
    ("每一处直径6毫米孔壁", ["mid_1", "mid_2"]),
    ("直径6mm的孔", ["mid_1", "mid_2"]), ("半径 3 mm 的孔", ["mid_1", "mid_2"]),
    # A bare size does not say which it is, and two sizes contradict each other.
    ("6 mm holes", []), ("largest and smallest holes", []), ("largest 3 mm radius holes", []),
])
def test_a_hole_is_chosen_by_its_size(phrase, picked) -> None:
    part = _plate(_hole("big", 0, 0, 10), _hole("small", 20, 20, 1.25), _hole("mid_1", -40, 0, 3),
                  _hole("mid_2", 40, 0, 3))
    assert resolve_face_intent(part, phrase)["face_ids"] == picked


@pytest.mark.parametrize("phrase", [
    "the 6 mm diameter hole", "6 mm diameter hole wall", "one of the 6 mm diameter hole walls",
    "单个直径6毫米孔壁", "只选一处直径6毫米的孔壁", "一个直径6毫米的孔", "直径6毫米孔壁之一",
])
def test_singular_hole_requires_one_matching_wall(phrase) -> None:
    part = _plate(_hole("a", -40, 0, 3), _hole("b", 40, 0, 3), _hole("c", 0, 0, 5))
    hit = resolve_face_intent(part, phrase)
    assert hit["status"] == "ambiguous" and not hit["face_ids"]
    assert {candidate.split()[0] for candidate in hit["candidates"]} == {"@face:a", "@face:b"}
    unique = _plate(_hole("a", -40, 0, 3), _hole("c", 0, 0, 5))
    assert resolve_face_intent(unique, phrase)["face_ids"] == ["a"]


@pytest.mark.parametrize("phrase, picked", [
    ("left holes", ["fl", "bl"]), ("the holes on the right", ["fr", "br"]), ("左侧的孔", ["fl", "bl"]),
    ("left front hole", ["fl"]), ("top holes", ["fl", "fr", "bl", "br"]),
    ("left and right holes", []), ("center hole", []), ("one hole", []),
])
def test_a_place_never_silently_binds_every_hole(phrase, picked) -> None:
    """"left hole" bound all holes of the pattern: the word "left" was dropped."""
    hit = resolve_face_intent(_FOUR, phrase)
    assert hit["face_ids"] == picked and (picked or hit["candidates"])


@pytest.mark.parametrize("phrase, says", [
    ("sleeve_middle top", "no part is named 'sleeve_middle'"), ("sleeve top", "sleeve_left or sleeve_right"),
    ("base_plate top left", "more than one direction"), ("bolt top", "several parts are named 'bolt'"),
])
def test_a_part_or_direction_that_is_unclear_is_refused(phrase, says) -> None:
    """The unknown words were dropped, and a face of another part was bound."""
    names = ["base_plate", "sleeve_left", "sleeve_right", "bolt", "bolt"]
    part = {"entities": [{"id": f"body_{i}", "type": "solid", "name": name} for i, name in enumerate(names)]}
    for i in range(len(names)):
        for j, normal in enumerate(([0, 0, 1], [-1, 0, 0])):
            part["entities"].append({**_face(f"face_{i}{j}", normal=normal, bbox=[i, 0, 0, i + 1, 1, 1]),
                                     "body_id": f"body_{i}"})
    hit = resolve_face_intent(part, phrase)
    assert not hit["face_ids"] and says in hit["reason"] and hit["candidates"]
    assert resolve_face_intent(part, "sleeve_left top")["face_ids"] == ["face_10"]
    assert resolve_face_intent(part, "sleeve_left左侧")["face_ids"] == ["face_11"]


@pytest.mark.parametrize("phrase, picked", [
    ("the whole top surface", ["face_100"]), ("whole top", ["face_100"]), ("upper surface", ["face_100"]),
    ("the upper flat face", ["face_100"]), ("plate顶面", ["face_100"]),
    ("lower face", []), ("the stop face", []), ("the upright", []), ("upper bearing seat", []),
    ("whole pattern of bolt holes", ["fl", "fr", "bl", "br"]), ("through-holes", ["fl", "fr", "bl", "br"]),
])
def test_a_place_word_inside_another_word_names_no_place(phrase, picked) -> None:
    """"The whole top surface" bound the walls of every hole, and "stop" meant the top."""
    hit = resolve_face_intent(_FOUR, phrase)
    assert hit["face_ids"] == picked


@pytest.mark.parametrize("phrase", [
    "not the top", "everything except the top", "the face opposite the top", "edge of the top face",
    "centre of the top face", "half of the top", "face with the holes", "the face the holes go through",
    "除了顶面", "顶面以外", "顶面的一半", "靠近孔的面", "顶面中心",
])
def test_a_face_described_by_another_one_is_refused(phrase) -> None:
    """"Everything except the top" bound the top, and "face with the holes" the hole walls."""
    hit = resolve_face_intent(_FOUR, phrase)
    assert not hit["face_ids"] and "name the face itself" in hit["reason"] and hit["candidates"]


@pytest.mark.parametrize("phrase, picked", [
    ("top edge", ["face_100"]), ("walls of the holes", ["fl", "fr", "bl", "br"]),
    ("left side bolt holes", ["fl", "bl"]), ("中心孔", ["one"]),
])
def test_a_face_named_directly_is_still_bound(phrase, picked) -> None:
    part = _plate(_hole("one", 0, 0, 3)) if picked == ["one"] else _FOUR
    assert resolve_face_intent(part, phrase)["face_ids"] == picked


def test_holes_out_of_line_on_one_side_are_refused() -> None:
    part = _plate(_hole("a", -40, 0, 3), _hole("b", -30, 10, 3), _hole("c", 40, 0, 3))
    assert resolve_face_intent(part, "left holes")["status"] == "ambiguous"
    assert resolve_face_intent(part, "right hole")["face_ids"] == ["c"]


@pytest.mark.parametrize("phrase, picked", [
    ("leftmost hole", ["a"]), ("最左边的孔", ["a"]), ("outermost right holes", ["d", "e"]),
    ("rightmost hole", []), ("leftmost 3 mm radius hole", ["a"]), ("frontmost hole", ["d"]),
    ("left holes", []), ("largest left hole", []),
])
def test_the_farthest_holes_of_a_row_are_chosen_by_most(phrase, picked) -> None:
    """"left holes" of four in a row are two at different places; "leftmost hole" is one."""
    part = _plate(_hole("a", -40, 0, 3), _hole("b", -15, 0, 3), _hole("c", 15, 0, 3),
                  _hole("d", 40, -10, 3), _hole("e", 40, 0, 3))
    hit = resolve_face_intent(part, phrase)
    assert hit["face_ids"] == picked and (picked or hit["candidates"])


@pytest.mark.parametrize("named", [True, False])
def test_every_hole_phrase_a_refusal_suggests_picks_one_group(named) -> None:
    part = _plate(_hole("a", -40, 0, 5), _hole("b", 40, 0, 5, "body_002"), _hole("c", 0, 0, 3))
    if named:
        part["entities"] += [{"id": f"body_00{i}", "type": "solid", "name": name}
                             for i, name in ((1, "plate"), (2, "sleeve"))]
    reason = resolve_face_intent(part, "holes")["reason"]
    phrases = re.findall(r'"([^"]+)"', reason)
    assert "1 wall(s) of r=3 mm" in reason and len(phrases) == (4 if named else 2)
    for phrase in phrases:
        assert resolve_face_intent(part, phrase)["status"] == "ok", phrase


def test_legacy_round_and_unclassified_cylinder_are_not_holes() -> None:
    part = {"entities": [
        _face("face_001", surface="cylinder", radius=4, axis=[0, 0, 1],
              bounding_box=[0, 0, 0, 4, 4, 12], roles=["mounting_candidate"]),
        _face("face_002", surface="cylinder", radius=4),
    ]}
    assert resolve_face_intent(part, "bolt holes")["status"] == "not_found"


def test_explicit_pointer_is_taken_verbatim() -> None:
    hit = resolve_face_intent(_BRACKET, "@face:face_021")
    assert hit["status"] == "ok" and hit["face_ids"] == ["face_021"]


def test_unknown_face_id_is_refused_not_substituted() -> None:
    hit = resolve_face_intent(_BRACKET, "@face:face_999")
    assert hit["status"] == "not_found"
    assert hit["face_ids"] == []


def test_equally_sized_opposite_faces_are_ambiguous_not_guessed() -> None:
    """The two ±X faces have identical area — refuse and show the candidates."""
    symmetric = {"entities": [
        {"id": "body_001", "type": "solid", "name": "block"},
        _face("f1", normal=(1, 0, 0), area=500.0),
        _face("f2", normal=(1, 0, 0), area=500.0),
    ]}
    hit = resolve_face_intent(symmetric, "+X")
    assert hit["status"] == "ambiguous"
    assert hit["face_ids"] == []
    assert len(hit["candidates"]) == 2


def test_unparseable_wording_lists_what_is_understood() -> None:
    hit = resolve_face_intent(_BRACKET, "the shiny bit near the middle")
    assert hit["status"] == "not_found"
    assert "Understood" in hit["reason"]
    assert hit["candidates"], "should show real faces to choose from"


def test_sloped_gusset_top_resolves_and_says_it_is_inclined() -> None:
    """The top of a triangular rib is its hypotenuse, not an axis-aligned face.

    Measured on the real bracket: the rib's upward face has normal
    [0.53, 0, 0.848] — just under the strict alignment bar. Refusing it would
    reject the face every engineer calls "the top", so it resolves at medium
    confidence with the tilt stated.
    """
    gusset = {"entities": [
        {"id": "body_002", "type": "solid", "name": "rib_main"},
        _face("f_slope", normal=(0.53, 0.0, 0.848), area=235.8, body="body_002"),
        _face("f_bottom", normal=(0, 0, -1), area=200.0, body="body_002"),
        _face("f_sideA", normal=(0, 1, 0), area=500.0, body="body_002"),
        _face("f_sideB", normal=(0, -1, 0), area=500.0, body="body_002"),
    ]}
    hit = resolve_face_intent(gusset, "rib_main top")
    assert hit["status"] == "ok"
    assert hit["face_ids"] == ["f_slope"]
    assert hit["confidence"] == "medium"
    assert "inclined" in hit["reason"] and "°" in hit["reason"]


def test_curved_face_cannot_be_selected_by_direction() -> None:
    curved = {"entities": [
        {"id": "body_001", "type": "solid", "name": "shaft"},
        _face("f1", surface="cylinder", area=300.0, radius=5.0),
    ]}
    hit = resolve_face_intent(curved, "top")
    assert hit["status"] in ("not_found", "ambiguous")
    assert hit["face_ids"] == []


def test_multiple_intents_merge() -> None:
    hit = resolve_face_intent(_BRACKET, ["bottom", "@face:face_020"])
    assert hit["status"] == "ok"
    assert hit["face_ids"] == ["face_001", "face_020"]


def test_direction_words_and_vectors() -> None:
    assert normalize_direction([0, 0, -1]) == [0.0, 0.0, -1.0]
    assert normalize_direction("-Z") == [0.0, 0.0, -1.0]
    assert normalize_direction("down") == [0.0, 0.0, -1.0]
    assert normalize_direction("向下") == [0.0, 0.0, -1.0]
    assert normalize_direction("+X") == [1.0, 0.0, 0.0]
    assert normalize_direction("sideways-ish") is None


def test_describe_face_is_readable_by_a_human() -> None:
    line = describe_face(_BRACKET["entities"][2], {"body_001": "base_plate"})
    assert "@face:face_001" in line and "plane" in line
    assert "9600.0 mm²" in line and "on base_plate" in line


# The rib FUSED into the plate — one solid, so a part name cannot tell them
# apart. Measured on an agent's first build: "top" took the plate face and the
# rib's 500 N landed on it.
_FUSED_BRACKET = {
    "entities": [
        {"id": "body_001", "type": "solid", "name": "base_plate"},
        _face("face_003", normal=(0, 0, 1), area=8985.8, center=[0.0, 0.0, 8.0]),     # plate top
        _face("face_005", normal=(0, 0, -1), area=9285.8, center=[0.0, 0.0, 0.0]),    # plate bottom
        _face("face_016", normal=(0, 0, 1), area=300.0, center=[0.0, 0.0, 33.0]),     # rib top
        _face("face_017", normal=(0, 0, -1), area=900.0, center=[0.0, 0.0, 5.0]),     # pocket roof
    ]
}


def test_top_of_a_stepped_part_is_refused_with_both_readings() -> None:
    hit = resolve_face_intent(_FUSED_BRACKET, "top")
    assert hit["status"] == "ambiguous"
    assert hit["face_ids"] == []
    assert [c.split()[:2] for c in hit["candidates"]] == [
        ["largest:", "@face:face_003"], ["outermost:", "@face:face_016"]]
    assert '"largest top"' in hit["reason"] and '"outermost top"' in hit["reason"]


def test_a_qualifier_picks_one_reading_of_top() -> None:
    """The refusal names two words; each must resolve to the face it labels."""
    assert resolve_face_intent(_FUSED_BRACKET, "outermost top")["face_ids"] == ["face_016"]
    assert resolve_face_intent(_FUSED_BRACKET, "topmost")["face_ids"] == ["face_016"]
    assert resolve_face_intent(_FUSED_BRACKET, "largest top")["face_ids"] == ["face_003"]
    assert resolve_face_intent(_FUSED_BRACKET, "最上 顶面")["face_ids"] == ["face_016"]


def test_bottom_resolves_when_the_largest_face_is_also_the_outermost() -> None:
    """A downward face further in (a pocket's roof) does not make "bottom" ambiguous."""
    hit = resolve_face_intent(_FUSED_BRACKET, "bottom")
    assert hit["status"] == "ok"
    assert hit["face_ids"] == ["face_005"]


def test_a_part_scope_still_resolves_on_separate_bodies_with_positions() -> None:
    separate = {"entities": [
        {"id": "body_001", "type": "solid", "name": "base_plate"},
        {"id": "body_002", "type": "solid", "name": "rib_main"},
        _face("face_002", normal=(0, 0, 1), area=9500.0, center=[0.0, 0.0, 8.0]),
        _face("face_020", normal=(0, 0, 1), area=300.0, center=[0.0, 0.0, 33.0], body="body_002"),
    ]}
    assert resolve_face_intent(separate, "base_plate top")["face_ids"] == ["face_002"]
    assert resolve_face_intent(separate, "rib_main top")["face_ids"] == ["face_020"]
    assert resolve_face_intent(separate, "top")["status"] == "ambiguous"


def _bbox_face(fid, normal, area, z):
    """A face as a STEP import records it: a bounding box, no center."""
    return _face(fid, normal=normal, area=area, bounding_box=[-16, -16, z, 16, 16, z])


# The H-CCX prosthetic pylon (round 6), as imported from STEP: a tube whose
# bore floor (491 mm², z = 30) is the largest upward face, far below the top
# of the proximal pyramid (256 mm², z = 366).
_PYLON = {"entities": [
    {"id": "body_001", "type": "solid"},
    _bbox_face("face_003", (0, 0, -1), 608.2, 0.0),      # distal end
    _bbox_face("face_010", (0, 0, -1), 196.0, 8.0),      # socket roof
    _bbox_face("face_021", (0, 0, 1), 256.0, 366.0),     # pyramid top
    _bbox_face("face_023", (0, 0, 1), 490.9, 30.0),      # bore floor
]}


def test_top_reads_positions_from_a_step_bounding_box() -> None:
    hit = resolve_face_intent(_PYLON, "top")
    assert hit["status"] == "ambiguous"
    assert [c.split()[:2] for c in hit["candidates"]] == [
        ["largest:", "@face:face_023"], ["outermost:", "@face:face_021"]]
    # A one-body STEP import has no parts to scope to; the refusal must not suggest it.
    assert "scope it to a part" not in hit["reason"]
    assert resolve_face_intent(_PYLON, "outermost top")["face_ids"] == ["face_021"]
    assert resolve_face_intent(_PYLON, "bottom")["face_ids"] == ["face_003"]


def test_faces_with_no_recorded_position_are_refused_not_ranked_by_area() -> None:
    no_position = {"entities": [
        {"id": "body_001", "type": "solid"},
        _face("face_001", normal=(0, 0, 1), area=500.0),
        _face("face_002", normal=(0, 0, 1), area=200.0),
    ]}
    hit = resolve_face_intent(no_position, "top")
    assert hit["status"] == "ambiguous" and hit["face_ids"] == []
    assert "does not record where they sit" in hit["reason"]


@pytest.mark.parametrize("phrase,normal", [
    ("all outermost left faces", (-1, 0, 0)),
    ("both outermost left faces", (-1, 0, 0)),
    ("最左侧所有平面", (-1, 0, 0)),
    ("所有最右侧平面", (1, 0, 0)),
    ("both frontmost planar faces", (0, -1, 0)),
    ("最后侧全部平面", (0, 1, 0)),
    ("all outermost -Z faces", (0, 0, -1)),
    ("最上面的两个平面", (0, 0, 1)),
])
def test_outer_group_uses_level_not_area(phrase, normal):
    tip = [10 * c for c in normal]
    topology = {"entities": [
        _face("recess", normal=normal, center=[0, 0, 0], area=500),
        _face("small", normal=normal, center=tip, area=10),
        _face("large", normal=normal, bounding_box=tip + tip),
        _face("slope", normal=[1, 1, 1], center=tip),
        _face("round", surface="cylinder"),
    ]}
    hit = resolve_face_intent(topology, phrase)
    assert hit["status"] == "ok" and hit["confidence"] == "high"
    assert sorted(hit["face_ids"]) == ["large", "small"]


def test_outer_group_scopes_before_reading_direction_and_preserves_singular():
    topology = {"entities": [
        {"type": "solid", "id": "body_001", "name": "right_pad"},
        _bbox_face("big", (0, 0, 1), 100, 4),
        _bbox_face("small", (0, 0, 1), 10, 4),
        _face("other", body="body_002", normal=[0, 0, 1], center=[0, 0, 9]),
    ]}
    hit = resolve_face_intent(topology, "both outermost top faces on right_pad")
    assert sorted(hit["face_ids"]) == ["big", "small"]
    assert resolve_face_intent({"entities": topology["entities"][1:3]}, "topmost")["face_ids"] == ["big"]


@pytest.mark.parametrize("phrase", [
    "both outermost top faces", "all top faces", "all largest faces",
    "all outermost top largest flat faces", "all outermost top and bottom faces",
    "最上最下所有平面", "all outermost top curved faces",
    "all outermost top faces @face:face_003",
])
def test_unsupported_or_conflicting_groups_do_not_pick_one_face(phrase):
    hit = resolve_face_intent(_FUSED_BRACKET, phrase)
    assert hit["status"] != "ok" and not hit["face_ids"]


@pytest.mark.parametrize("candidate", [
    _face("unknown", center=[0, 0, 5]),
    _face("unknown", normal=(0, 0, 1)),
    _face("unknown", normal=(0, 0, 1), center=[0, 0, math.nan]),
    _face("unknown", normal=(0, 0, 1), center={}),
])
def test_group_requires_evidence_to_exclude_other_planes(candidate):
    topology = {"entities": [*_PYLON["entities"], candidate]}
    assert not resolve_face_intent(topology, "all topmost faces")["face_ids"]


def test_group_never_falls_back_to_inclined_or_truncates_to_two():
    slope = {"entities": [_bbox_face("slope", (0.6, 0, 0.8), 100, 4)]}
    assert not resolve_face_intent(slope, "all topmost faces")["face_ids"]
    pads = {"entities": [_bbox_face(str(i), (0, 0, 1), i, 4) for i in (1, 2, 9)]}
    assert not resolve_face_intent(pads, "both topmost faces")["face_ids"]
    assert sorted(resolve_face_intent(pads, "all topmost faces")["face_ids"]) == ["1", "2", "9"]


@pytest.mark.parametrize("phrase, floor_area", [
    ("bottom", 50), ("outermost bottom", 50), ("bottom", 500), ("底面", 50), ("bracket bottom", 50),
])
def test_equal_feet_are_offered_together_in_words_that_work(phrase, floor_area):
    topology = {"entities": [
        {"id": "body_001", "type": "solid", "name": "bracket"},
        {"id": "body_002", "type": "solid", "name": "lid"},
        _bbox_face("foot_a", (0, 0, -1), 100, 0),
        _bbox_face("foot_b", (0, 0, -1), 100, 0),
        _bbox_face("floor", (0, 0, -1), floor_area, 20),
    ]}
    refusal = resolve_face_intent(topology, phrase)
    assert refusal["status"] == "ambiguous" and "for all 2 together" in refusal["reason"]
    offered, = [words for words in re.findall('"([^"]+)"', refusal["reason"]) if words.startswith("all ")]
    assert resolve_face_intent(topology, offered)["face_ids"] == ["foot_a", "foot_b"]


def test_equal_faces_at_different_heights_are_not_offered_together():
    steps = {"entities": [_bbox_face("low", (0, 0, 1), 100, 5), _bbox_face("high", (0, 0, 1), 100, 9)]}
    refusal = resolve_face_intent(steps, "top")
    assert "together" not in refusal["reason"] and 'say "outermost top"' in refusal["reason"]


def test_words_that_would_be_refused_again_are_not_offered():
    """Two equal slopes are highest, so neither the outermost face nor the flat ones can be meant."""
    slopes = {"entities": [
        _bbox_face("slope_a", (0.14, 0, 0.99), 1, 36), _bbox_face("slope_b", (-0.14, 0, 0.99), 1, 36),
        _bbox_face("floor_a", (0, 0, 1), 100, 5), _bbox_face("floor_b", (0, 0, 1), 50, 5),
    ]}
    reason = resolve_face_intent(slopes, "top")["reason"]
    assert '"largest top"' in reason and '"outermost top"' not in reason and "all outermost" not in reason
    assert resolve_face_intent(slopes, "largest top")["face_ids"] == ["floor_a"]


@pytest.mark.parametrize(("phrase", "face"), [
    ("base plate bottom", "face_001"), ("Base-Plate top", "face_002"), ("top of the rib main", "face_020"),
    ("underside", "face_001"), ("underside of base_plate", "face_001"),
])
def test_part_names_may_be_written_with_spaces(phrase, face) -> None:
    assert resolve_face_intent(_BRACKET, phrase)["face_ids"] == [face]


def test_words_for_a_place_do_not_become_a_part_name() -> None:
    """A part labelled ``bolt_hole`` or ``top_face`` must not capture the plain words."""
    entities = [{**e, "name": {"base_plate": "bolt_hole", "rib_main": "top_face"}.get(e.get("name"), e.get("name"))}
                for e in _BRACKET["entities"]]
    named = {"entities": entities}
    assert sorted(resolve_face_intent(named, "bolt holes")["face_ids"]) == ["face_010", "face_011"]
    assert resolve_face_intent(named, "top face")["status"] == "ambiguous"
    assert resolve_face_intent(named, "top_face top")["face_ids"] == ["face_020"]


def _round(fid, radius, body, facing="outward", sweep=math.tau, axis=(0, 0, 1), point=(0, 0, 0)):
    return {**_cylinder(fid, radius, facing, sweep), "body_id": body, "axis": list(axis), "axis_point": list(point),
            "area": 100.0}


def _bearing():
    """A sleeve with a rounded edge around a shaft that a STEP file split into two halves."""
    names = [{"id": "b1", "type": "solid", "name": "sleeve"}, {"id": "b2", "type": "solid", "name": "shaft"}]
    return {"entities": [
        *names, {**_face("floor", normal=[0, 0, 1], bbox=[-9, -9, 2, 9, 9, 2]), "body_id": "b1"},
        _round("bore", 10, "b1", facing="inward"), _round("outside", 16, "b1"),
        _round("edge", 2, "b1", sweep=math.pi / 2, point=(20, 20, 0)),
        _round("half_1", 9, "b2", sweep=math.pi), _round("half_2", 9, "b2", sweep=math.pi, axis=(0, 0, -1), point=(0, 0, 40)),
    ]}


@pytest.mark.parametrize(("phrase", "picked"), [
    ("sleeve bore", ["bore"]), ("the bore of the sleeve", ["bore"]), ("bore", ["bore"]), ("20 mm diameter bore", ["bore"]),
    ("sleeve outer cylinder", ["outside"]), ("outer cylindrical surface of the sleeve", ["outside"]),
    ("shaft cylinder", ["half_1", "half_2"]), ("shaft 的外圆", ["half_1", "half_2"]), ("shaft 圆柱面", ["half_1", "half_2"]),
    ("sleeve cylinder", []),             # the bore or the outside
    ("outer cylinder", []),              # one on each part
    ("sleeve bore floor", []), ("bottom of the bore", []), ("bore edge", []), ("sleeve 孔底", []),
    ("shaft cylinder end", []), ("sleeve 32 mm outer cylinder", []),
])
def test_bore_and_outer_cylinder(phrase, picked) -> None:
    hit = resolve_face_intent(_bearing(), phrase)
    assert hit["face_ids"] == picked, hit
    assert (hit["status"] == "ok") is bool(picked)


def _angle_bracket() -> dict:
    """A bent sheet: the wide web faces right at x = 2, the free edge at x = 80."""
    web = _face("web", normal=[1, 0, 0], area=1600.0, bounding_box=[2, 0, 0, 2, 40, 40])
    edge = _face("edge", normal=[1, 0, 0], area=80.0, bounding_box=[80, 0, 0, 80, 40, 2])
    back = _face("back", normal=[-1, 0, 0], area=1700.0, bounding_box=[0, 0, 0, 0, 40, 42])
    return {"entities": [web, edge, back, _hole("s1", 20, 10, 3.5), _hole("s2", 30, 10, 3.5)]}


@pytest.mark.parametrize("phrase,picked", [
    ("right end", "edge"), ("the +X end", "edge"), ("右端", "edge"), ("largest right", "web"), ("right", None),
])
def test_the_end_on_a_side_is_the_outermost_face(phrase, picked) -> None:
    hit = resolve_face_intent(_angle_bracket(), phrase)
    assert hit["face_ids"] == ([picked] if picked else [])


@pytest.mark.parametrize("phrase", ["pocket bottom", "bottom of the pocket", "recess bottom", "inner bottom",
                                    "inside bottom", "keyway bottom", "groove bottom", "口袋底面", "内底面"])
def test_the_bottom_of_a_recess_is_not_the_bottom_of_the_part(phrase) -> None:
    """Each of these used to select the underside of the part and say ok."""
    part = {"entities": [
        _face("face_001", normal=[0, 0, -1], area=4000, center=[0, 0, 0]),
        _face("face_002", normal=[0, 0, 1], area=2500, center=[0, 0, 20]),
        _face("face_003", normal=[0, 0, 1], area=1500, center=[0, 0, 6]),
    ]}
    result = resolve_face_intent(part, phrase)

    assert result["status"] != "ok" and result["face_ids"] == []
    assert [c for c in result["candidates"] if "@face:" in c][0].startswith("@face:face_003"), "the pocket floor"
    assert resolve_face_intent(part, "bottom")["face_ids"] == ["face_001"]


@pytest.mark.parametrize("phrase", ["left slot", "slots", "左侧槽"])
def test_a_slot_never_becomes_the_face_on_its_side(phrase) -> None:
    hit = resolve_face_intent(_angle_bracket(), phrase)
    assert hit["face_ids"] == [] and '"3.5 mm radius holes"' in hit["reason"]


def test_a_single_hole_among_sizes_is_refused_with_words_that_work() -> None:
    part = _plate(_hole("a", -40, 0, 3.5), _hole("b", 40, 0, 3.5), _hole("pin", 0, 0, 8))
    hit = resolve_face_intent(part, "pin hole")
    assert hit["status"] == "ambiguous" and '"8 mm radius holes"' in hit["reason"] and "pin hole" in hit["reason"]
    assert resolve_face_intent(part, "8 mm radius holes")["face_ids"] == ["pin"]


def _stepped_shaft(*extra):
    def seat(fid, radius, start, end):
        return {**_round(fid, radius, "b1"), "bounding_box": [-radius, -radius, start, radius, radius, end]}

    return {"entities": [seat("body", 15, 0, 80), seat("seat", 12, 80, 140), *extra]}


@pytest.mark.parametrize(("phrase", "picked"), [
    ("24 mm diameter cylinder", ["seat"]), ("15 mm radius outer cylinder", ["body"]), ("直径 24 mm 圆柱面", ["seat"]),
    ("smallest cylinder", ["seat"]), ("the largest outer cylinder", ["body"]),
    ("outer cylinder", []), ("25 mm diameter cylinder", []), ("largest 24 mm diameter cylinder", []),
    ("24 mm diameter cylinder end", []),
])
def test_the_seats_of_a_stepped_shaft_are_named_by_size(phrase, picked) -> None:
    hit = resolve_face_intent(_stepped_shaft(), phrase)
    assert hit["face_ids"] == picked, hit
    if phrase in ("outer cylinder", "25 mm diameter cylinder"):
        assert '"30 mm diameter cylinder"' in hit["reason"]


def test_a_cylinder_size_that_fits_two_places_is_refused() -> None:
    far_seat = {**_round("far", 12, "b1"), "bounding_box": [-12, -12, -60, 12, 12, 0]}
    assert resolve_face_intent(_stepped_shaft(far_seat), "24 mm diameter cylinder")["status"] == "ambiguous"
    # A small hole and the small seat are both a "smallest cylinder"; "outer" tells them apart.
    drilled = _stepped_shaft(_round("drilled", 3, "b1", facing="inward"))
    assert resolve_face_intent(drilled, "smallest cylinder")["status"] == "ambiguous"
    assert resolve_face_intent(drilled, "smallest outer cylinder")["face_ids"] == ["seat"]
    assert resolve_face_intent(drilled, "inner cylinder")["face_ids"] == ["drilled"]


def test_cylinders_on_different_axes_are_not_one_surface() -> None:
    pins = {"entities": [_round("a", 5, "b1"), _round("b", 5, "b1", point=(40, 0, 0))]}
    assert resolve_face_intent(pins, "outer cylinder")["status"] == "ambiguous"


def test_a_part_named_after_a_hole_still_has_a_top() -> None:
    part = _bearing()
    part["entities"][0]["name"] = "hole_plate"
    assert resolve_face_intent(part, "hole_plate top")["face_ids"] == ["floor"]
