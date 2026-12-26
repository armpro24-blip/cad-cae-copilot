import math

import pytest

from app.cylinder_changes import cylinder_changes


def wall(fid, diameter, low, high, x=0, facing="inward"):
    r = diameter / 2
    return {"id": fid, "surface_type": "cylinder", "cylinder_facing": facing,
            "radius": r, "axis": [0, 0, 1], "sweep_radians": math.tau,
            "bounding_box": [x-r, -r, low, x+r, r, high],
            "area": math.pi * diameter * (high-low)}


def changes(before, after):
    return cylinder_changes("plate", {w["id"]: w for w in before}, {w["id"]: w for w in after})


def test_pattern_depth_not_exposed_pilot_length():
    def pair(depth):
        return [w for x in (20, 0) for w in (
            wall(f"pilot{x}", 6.6, 0, 10-depth, x),
            wall(f"top{x}", 13, 10-depth, 10, x),
        )]

    for start, end in ((6, 7), (7, 6)):
        assert changes(pair(start), pair(end)) == [{
            "kind": "counterbore_depth", "part": "plate", "diameter_mm": 13,
            "before": start, "after": end, "unit": "mm",
            "face_ids": ["top0", "top20"], "count": 2,
        }]


def test_two_ends_with_removed_shoulder_and_undo():
    old = [wall("top", 14, 8, 10), wall("step", 12, 5, 8),
           wall("pilot", 6.6, 3, 5), wall("base", 14, 0, 3)]
    new = [wall("under", 12, 0, 3), wall("pilot", 6.6, 3, 5), wall("mouth", 14, 5, 10)]
    new[-1]["axis"] = [0, 0, -1]
    common = {"part": "plate", "unit": "mm", "count": 1}
    assert changes(old, new) == [
        dict(common, kind="diameter", before=14, after=12, face_ids=["under"]),
        dict(common, kind="counterbore_depth", before=2, after=5, diameter_mm=14,
             removed_shoulder=True, face_ids=["mouth"]),
    ]
    assert changes(new, old) == [
        dict(common, kind="diameter", before=12, after=14, face_ids=["base"]),
        dict(common, kind="counterbore_depth", before=5, after=2, diameter_mm=14,
             added_shoulder=True, face_ids=["top"]),
    ]


def test_bush_concentric_inner_and_outer():
    old = [wall("a", 16, 0, 4, facing="outward"), wall("b", 6, 0, 4)]
    new = [wall("i", 8, 0, 4), wall("o", 18, 0, 4, facing="outward")]
    common = {"part": "plate", "kind": "diameter", "unit": "mm", "count": 1}
    assert changes(old, new) == [
        dict(common, before=6, after=8, face_ids=["i"]),
        dict(common, before=16, after=18, surface="outer", face_ids=["o"]),
    ]
    assert changes(old[:1], new[:1]) == []
    assert changes(old + [wall("duplicate", 7, 0, 4)], new[:1]) == []


@pytest.mark.parametrize("bad", ["no pilot", "partial", "trimmed", "gap", "duplicate", "moved"])
def test_insufficient_evidence(bad):
    old = [wall("a", 13, 4, 10), wall("p", 6.6, 0, 4)]
    new = [wall("b", 13, 3, 10), wall("p", 6.6, 0, 3)]
    if bad == "no pilot":
        new.pop()
    elif bad == "partial":
        new[0]["sweep_radians"] = math.pi
    elif bad == "trimmed":
        new[0]["area"] -= 10
    elif bad == "gap":
        new[1] = wall("p", 6.6, 0, 2)
    elif bad == "duplicate":
        new.append(wall("q", 8, 0, 3))
    else:
        new[0] = wall("b", 13, 3, 10, 5)
    assert changes(old, new) == changes(new, old) == []
