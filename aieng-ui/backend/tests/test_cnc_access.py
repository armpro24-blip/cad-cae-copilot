"""Public interface tests for straight cutter access."""

import json
import math
from pathlib import Path

import pytest
import trimesh

from app.cnc_access import screen_cnc_access, validate_cnc_access


AXIAL = [[0, 0, 2], [0, 0, -1]]
CONFIG = {"tool_diameter_mm": 2, "directions": AXIAL}


@pytest.mark.parametrize("config", [
    None, {}, {**CONFIG, "extra": 1},
    *[{**CONFIG, "tool_diameter_mm": d} for d in [True, "2", 0, -1, float("inf")]],
    *[{**CONFIG, "directions": d} for d in [
        [], AXIAL * 8 + [[1, 0, 0]], [[0, 0]], [[0, 0, 0]], [[True, 1, 0]],
        [[1, 2, float("nan")]], [[0, 1, "1"]],
    ]],
])
def test_bad_configuration(config):
    with pytest.raises(ValueError):
        validate_cnc_access(config)
    assert screen_cnc_access(b"", config)["status"] == "unknown"


def test_invalid_or_excessive_stl():
    plate = trimesh.creation.box()
    plate.update_faces([0, 1, 2, 3])
    for data in (b"bad", plate.export(file_type="stl"),
                 trimesh.creation.icosphere(subdivisions=4).export(file_type="stl"),
                 bytes(2_000_001)):
        assert screen_cnc_access(data, CONFIG)["status"] == "unknown"


def test_visible_bore_needs_side_contact_and_sufficient_clearance():
    assert validate_cnc_access({**CONFIG, "directions": AXIAL * 8}) is None
    bore = trimesh.creation.annulus(r_min=3, r_max=8, height=10).export(file_type="stl")
    clear = screen_cnc_access(bore, CONFIG)
    assert clear["status"] == "clear"
    assert clear["evidence"]["directions"][0] == [0, 0, 1]
    blocked = screen_cnc_access(bore, {**CONFIG, "tool_diameter_mm": 8})
    assert blocked["status"] == "blocked"
    witness = blocked["evidence"]["witness"]
    assert witness["direction_results"] == ["cutter_interference"] * 2
    json.dumps(blocked, allow_nan=False)


def test_blind_bore_floor_with_exact_fit_and_oversize_tool():
    bore = trimesh.creation.revolve(
        [[0, 0], [6, 0], [6, 5], [2, 5], [2, 2], [0, 2]], sections=96,
    ).export(file_type="stl")
    for diameter, expected in [(4, "clear"), (4.2, "blocked")]:
        result = screen_cnc_access(bore, dict(CONFIG, tool_diameter_mm=diameter))
        assert result["status"] == expected, result


@pytest.mark.parametrize("name, corner", [
    ("first", None), ("second", (4.5, 4)), ("third", (5, 6)),
])
def test_bridge_slot_floors_and_reentrant_legs(name, corner):
    fixtures = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover/bridge"
    config = json.loads((fixtures / "trace.json").read_text())["config"]
    result = screen_cnc_access((fixtures / f"{name}.stl").read_bytes(), config)
    evidence = result["evidence"]
    if corner is None:
        assert result["status"] == "clear", result
        assert evidence["samples_checked"] == evidence["samples"]
    else:
        assert result["status"] == "blocked", result
        # Either leg, either side; a bar-floor rejection is not the expected block.
        x, y, z = evidence["witness"]["point_mm"]
        assert math.dist((min(x, 120 - x), min(y, 24 - y), z), (*corner, 6)) < 0.5


def test_overhang_needs_an_open_direction():
    lower = trimesh.creation.box(extents=[20, 20, 2])
    upper = lower.copy().apply_translation([0, 0, 8])
    data = trimesh.util.concatenate([lower, upper]).export(file_type="stl")
    blocked = screen_cnc_access(data, CONFIG)
    assert blocked["status"] == "blocked"
    assert "occluded" in blocked["evidence"]["witness"]["direction_results"]
    horizontal = {**CONFIG, "directions": AXIAL + [[1, 0, 0], [-1, 0, 0]]}
    assert screen_cnc_access(data, horizontal)["status"] == "clear"


@pytest.mark.parametrize("name, expected", [("stock", "clear"), ("cnc", "clear"), ("dual", "blocked")])
def test_step_pedestal(tmp_path, name, expected):
    cad = pytest.importorskip("build123d")
    fixtures = Path(__file__).resolve().parents[3] / "scripts/bench/agent_ab/step_handover/pedestal"
    stl = tmp_path / f"{name}.stl"
    cad.export_stl(cad.import_step(str(fixtures / f"{name}.step")), str(stl))
    directions = AXIAL + [[x, y, 0] for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y]
    result = screen_cnc_access(stl.read_bytes(), {"tool_diameter_mm": 10, "directions": directions})
    assert result["status"] == expected, result
    if expected == "clear":
        assert result["evidence"]["samples_checked"] == result["evidence"]["samples"]
