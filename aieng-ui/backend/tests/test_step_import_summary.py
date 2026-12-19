"""cae.analyze_step states the imported size and the unit the file declared.

The same assembly exported as AP203 declared inches and imported 25.4 times the
size of its AP214 export (5080 x 2210 x 3810 mm against 200 x 150 x 84 mm).
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.step_import_summary import declared_length_unit, imported_summary

# Unit records as real exporters write them (whitespace and line breaks vary).
_INCH = b"#1592=(CONVERSION_BASED_UNIT('INCH',#1594)\nLENGTH_UNIT()NAMED_UNIT(#1592));"
_MM = b"#9=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"
_M = b"#9=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );"


@pytest.mark.parametrize(("record", "unit"), [(_INCH, "inch"), (_MM, "millimetre"), (_M, "metre"),
                                              (b"no unit record here", None)])
def test_the_declared_length_unit_is_read(record: bytes, unit: str | None) -> None:
    assert declared_length_unit(record) == unit


def _package(path: Path, boxes: list[list[float]]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [
            {"id": f"body_{i}", "type": "solid", "bounding_box": b} for i, b in enumerate(boxes)]}))
    return path


def test_the_size_spans_every_body_and_a_non_mm_unit_is_flagged(tmp_path: Path) -> None:
    package = _package(tmp_path / "p.aieng", [[0, 0, 0, 100, 20, 10], [100, 0, 0, 300, 20, 40]])
    summary = imported_summary(package, _INCH)
    assert summary["size_mm"] == [300.0, 20.0, 40.0] and summary["bodies"] == 2
    assert summary["declared_length_unit"] == "inch" and "converted to mm" in summary["note"]
    assert "note" not in imported_summary(package, _MM)
