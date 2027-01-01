"""Static STEP pair coverage and failure handling."""

import pytest

from app.step_fit import check_step_fit


@pytest.fixture
def boxes(tmp_path):
    pytest.importorskip("OCP.STEPControl")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    for x in (0, 1, 3):
        box = BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 2, 2, 2).Shape()
        assert writer.Transfer(box, STEPControl_AsIs) == IFSelect_RetDone
    path = tmp_path / "boxes.step"
    assert writer.Write(str(path)) == IFSelect_RetDone
    return path


def test_overlap_touch_and_separation(boxes):
    assert check_step_fit(boxes, 3) == {
        "pairs": 3, "clear": 2, "overlaps": [{"pair": "1 / 2", "volume_mm3": 4.0}],
        "unknown": 0, "notes": [],
    }


def test_wrong_count_and_invalid_input(boxes):
    for count in (2, 3):
        if count == 3:
            boxes.write_text("not STEP")
        result = check_step_fit(boxes, count)
        assert result["unknown"] == result["pairs"] == count * (count - 1) // 2
        assert not result["clear"] and not result["overlaps"]
        assert result["notes"] and str(boxes) not in str(result["notes"])


def test_unresolved_and_over_budget(boxes, monkeypatch):
    report = {
        "candidates": 2,
        "targets": [{"id": "a", "part_a": 1, "part_b": 0}],
        "results": {"a": {"status": "unknown", "detail": str(boxes)}},
    }
    monkeypatch.setattr("app.step_fit.run_brep_checks", lambda *args, **kwargs: report)
    result = check_step_fit(boxes, 3)
    assert result["pairs"] == 3 and result["unknown"] == 2 and result["clear"] == 1
    assert not result["overlaps"]
    notes = " ".join(result["notes"])
    assert "1 / 2" in notes and "budget" in notes and str(boxes) not in notes


def test_indexed_fit_illustration(boxes):
    pytest.importorskip("build123d")
    pytest.importorskip("matplotlib")
    from app.file_compare import _revision_pictures

    overlaps = [{"pair": "1 / 2", "volume_mm3": 4.0}]
    section = _revision_pictures(boxes, 3, overlaps)
    assert section.count("data:image/png;base64,") == 2
    assert "New: solids 1 / 2" in section
    assert not _revision_pictures(boxes, 4, overlaps)
