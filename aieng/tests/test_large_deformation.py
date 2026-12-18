"""A linear result whose displacement is too large for linear analysis must say so.

Measured on a 150 x 50 x 1 mm sheet (#579): 18.8 mm of tip deflection, 19 times
the thickness, came back as an ordinary executed-solver result.
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from aieng.cae_result_summary import large_deformation_qualification, read_large_deformation
from aieng.converters.credibility import classify_credibility


def _package(dims: tuple[float, float, float], displacement: float, *, analysis: str = "static",
             volume: float | None = None, area: float | None = None) -> zipfile.ZipFile:
    solid = {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, *dims]}
    if volume is not None:
        solid["volume"], solid["area"] = volume, area
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [solid]}))
        zf.writestr("simulation/solver_settings.json", json.dumps({"analysis_type": analysis}))
        zf.writestr("results/computed_metrics.json", json.dumps({"load_cases": [
            {"id": "load_case_001", "metrics": {"max_displacement": {"value": displacement, "unit": "mm"}}}]}))
    buf.seek(0)
    return zipfile.ZipFile(buf)


def test_a_sheet_deflecting_many_thicknesses_is_flagged_on_both_rules() -> None:
    info = read_large_deformation(_package((150, 50, 1), 18.8))
    assert info["large"] is True and info["thin_walled"] is True
    assert len(info["reasons"]) == 2                       # 12.5 % of span and 18.8x the wall
    assert "13% of the part's largest dimension" in info["reasons"][0]
    assert "18.8 times its wall" in info["reasons"][1]


def test_an_ordinary_cantilever_is_not_flagged() -> None:
    """200 x 20 x 10 mm beam at 2.3 mm: 1.2 % of the span, and not thin-walled."""
    info = read_large_deformation(_package((200, 20, 10), 2.32))
    assert info["large"] is False and info["reasons"] == []
    assert large_deformation_qualification(info) is None


def test_a_thin_plate_past_half_its_thickness_is_flagged_by_the_membrane_rule_alone() -> None:
    """A 400 x 400 x 2 mm plate at 1.5 mm: 0.4 % of the span, but 0.75x the wall."""
    info = read_large_deformation(_package((400, 400, 2), 1.5))
    assert info["large"] is True and len(info["reasons"]) == 1 and "wall" in info["reasons"][0]
    # Just below half the wall it is not.
    assert read_large_deformation(_package((400, 400, 2), 0.9))["large"] is False


def test_a_hollow_body_is_judged_by_its_wall_not_its_envelope() -> None:
    """100 x 70 x 50 envelope, 3 mm walls: 2V/A gives the wall, the bbox would give 50 mm."""
    volume, area = 100 * 70 * 50 - 94 * 64 * 47, 32_000.0
    info = read_large_deformation(_package((100, 70, 50), 2.5, volume=volume, area=area))
    assert info["wall_thickness_mm"] == pytest.approx(2 * volume / area, rel=1e-6)
    assert info["large"] is True                         # 2.5 mm on a ~3 mm wall
    assert read_large_deformation(_package((100, 70, 50), 2.5))["large"] is False   # envelope alone


@pytest.mark.parametrize("analysis", ["modal", "buckling", "thermal"])
def test_no_judgement_where_there_is_no_physical_displacement(analysis: str) -> None:
    assert read_large_deformation(_package((150, 50, 1), 18.8, analysis=analysis)) is None


def test_the_credibility_stamp_qualifies_without_moving_the_tier() -> None:
    info = read_large_deformation(_package((150, 50, 1), 18.8))
    stamp = classify_credibility("solver", solver_executed=True, large_deformation=info)
    assert stamp["tier"] == "executed_solver_result"
    assert any("geometrically nonlinear" in q for q in stamp["qualifications"])
    assert stamp["signals"]["large_deformation"] is True
    calm = classify_credibility("solver", solver_executed=True,
                                large_deformation=read_large_deformation(_package((200, 20, 10), 2.32)))
    assert "qualifications" not in calm
