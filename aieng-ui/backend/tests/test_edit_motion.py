import hashlib
from copy import deepcopy
from pathlib import Path

import pytest

from app.last_edit_diff import compute_last_edit_diff


@pytest.fixture(scope="module")
def travel():
    pytest.importorskip("build123d")
    from aieng.geometry.backend import get_backend
    from app.cad_generation import _execute_build123d_code

    root = Path(__file__).resolve().parents[3]
    step = (root / "scripts/bench/agent_ab/everyday_commands/travel/B.step").read_bytes()
    before = get_backend("occ").extract_topology(step)
    code = f"""from build123d import *
base, carriage = imported_step('{hashlib.sha256(step).hexdigest()}').children
moved = Pos(60, 0, 0) * carriage.solids()[0]
moved.label = 'ASSEMBLY'
result = Compound(children=[base, moved])
"""
    after = _execute_build123d_code(code, imported_step=step)[3]
    return before, after


def diff(before, after, tool="cad.execute_build123d"):
    return compute_last_edit_diff(before, after, tool=tool, from_revision_id=0, to_revision_id=1)


def test_imported_translation_and_undo(travel):
    before, after = travel
    start, end = [-30, 0, 6.2], [30, 0, 6.2]
    for change, target, name, a, b in (
        (diff(before, after), after, "ASSEMBLY", start, end),
        (diff(after, before, "cad.undo"), before, "body_002", end, start),
    ):
        ids = sorted(e["id"] for e in target["entities"]
                     if e["type"] == "face" and e["body_id"] == "body_002")
        assert change["facts"] == [{
            "kind": "position", "part": name, "count": 1, "unit": "mm",
            "before": a, "after": b, "face_ids": ids,
        }]
        assert change["changed_face_ids"] == ids
        assert change["removed_face_count"] == 0
        assert change["certainty"] == "partial"


def test_repeated_carriage_is_not_a_unique_match(travel):
    before, after = deepcopy(travel)
    for topology in (before, after):
        copies = []
        for entity in topology["entities"]:
            if entity["id"] == "body_002":
                copies.append({**entity, "id": "copy", "name": "another"})
            elif entity.get("body_id") == "body_002":
                copies.append({**entity, "id": "copy_" + entity["id"], "body_id": "copy"})
        topology["entities"].extend(copies)
    assert not diff(before, after)["facts"]
    # Removing a named copy without any relabeling is still observable.
    remaining = travel[1]
    assert [(f["kind"], f["part"]) for f in diff(after, remaining)["facts"]] == [
        ("part_removed", "another"),
    ]


def test_changed_slot_is_a_replacement_not_a_translation(travel):
    before, after = deepcopy(travel)
    # Move the slot sideways, keeping overall dimensions, volume and area.
    for face in after["entities"]:
        if face.get("body_id") != "body_002" or face["type"] != "face":
            continue
        box = face["bounding_box"]
        for i in (1, 4):
            if abs(box[i]) == 5:
                box[i] += 1
        if face["area"] == 108:
            face["area"] += 12 if box[1] < 0 else -12
    change = diff(before, after)
    assert {(f["kind"], f["part"]) for f in change["facts"]} == {
        ("part_removed", "body_002"), ("part_added", "ASSEMBLY"),
    }
