"""Default edit regression scope for a runtime mate, not just matching motion."""
import json

import pytest

from app.cad_generation import _diff_topology, edit_build123d_parameter, execute_build123d_code
from tests.test_cad_helper_contracts import _package_member, _project, _settings


_ASSEMBLY = """from build123d import *
PLATE_THICKNESS = 6
plate = Box(60, 40, PLATE_THICKNESS) - Cylinder(3, 30)
plate.label = 'plate'
washer = Cylinder(7, 2) - Cylinder(3.2, 4)
washer.label = 'washer'
washer = mate_concentric_flush(washer, plate, moving_radius=3.2, fixed_radius=3)
nut = Cylinder(6, 3) - Cylinder(3.2, 5)
nut.label = 'nut'
nut = mate_concentric_flush(nut, washer, moving_radius=3.2, fixed_radius=3.2)
parts = [plate, washer, nut]
"""

_CONTROLS = """
z = plate.bounding_box().max.Z
# An unrelated sibling with exactly the same translation.
other = Pos(50, 0, z) * Box(4, 4, 4)
other.label = 'other'
# True mate with a changing internal hole, despite a constant outer size.
ring = Cylinder(12, 2) - Cylinder(8, 4) - Pos(z, 9, 0) * Cylinder(0.5, 4)
ring.label = 'ring'
ring = mate_concentric_flush(ring, plate, moving_radius=8, fixed_radius=3)
# Post-mate movement invalidates the helper's placement.
cap = Cylinder(15, 2) - Cylinder(13, 4)
cap.label = 'cap'
cap = mate_concentric_flush(cap, plate, moving_radius=13, fixed_radius=3)
cap.move(Pos(z, 0, 0))
parts.extend([other, ring, cap])
"""


@pytest.mark.parametrize("extra, collateral", [("", []), (_CONTROLS, ["cap", "other", "ring"])],
                         ids=["chain", "with_collateral"])
def test_parameter_edit_recognizes_only_verified_follow(tmp_path, monkeypatch, extra, collateral):
    monkeypatch.chdir(tmp_path)
    settings = _settings(tmp_path)
    pid = _project(settings, "follow")
    code = _ASSEMBLY + extra + "result = Compound(children=parts)"
    result = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert result["status"] == "ok", result
    graph = json.loads(_package_member(settings, pid, "graph/feature_graph.json"))
    before = json.loads(_package_member(settings, pid, "geometry/topology_map.json"))
    feature_id, name = next(
        (f["id"], key) for f in graph["features"] if f.get("name") == "plate"
        for key, p in f["parameters"].items()
        if isinstance(p, dict) and p.get("cad_parameter_name") == "PLATE_THICKNESS"
    )
    edited = edit_build123d_parameter(settings, pid, feature_id, name, 10, thumbnail=False)
    assert edited["status"] == "ok", edited
    diff = edited["regression_diff"]
    assert diff["collateral_parts"] == collateral
    assert diff["verdict"] == ("collateral_change" if collateral else "clean")
    changed = {record["part"]: record for record in diff["changed"]}
    assert changed["plate"]["expected"]
    assert changed["washer"]["expected"]
    assert changed["nut"]["expected"]
    assert changed["washer"]["center_shift_mm"] == {"x": 0, "y": 0, "z": 2}

    if not extra:
        after = json.loads(_package_member(settings, pid, "geometry/topology_map.json"))
        assert _diff_topology(before, after, {"plate"})["collateral_parts"] == ["nut", "washer"]
        washer = next(e for e in before["entities"] if e.get("name") == "washer")
        face = next(e for e in before["entities"]
                    if e.get("body_id") == washer["id"] and e["type"] == "face")
        original = face["bounding_box"][0]
        face["bounding_box"][0] += 1
        stale = _diff_topology(before, after, {"plate"}, parameter_edit=True)
        assert stale["collateral_parts"] == ["nut", "washer"]
        face["bounding_box"][0] = original
        del washer["mate_concentric_flush"]
        legacy = _diff_topology(before, after, {"plate"}, parameter_edit=True)
        assert legacy["collateral_parts"] == ["nut", "washer"]
