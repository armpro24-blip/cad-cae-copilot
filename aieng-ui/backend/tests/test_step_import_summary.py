"""cae.analyze_step states the imported size and the unit the file declared.

The same assembly exported as AP203 declared inches and imported 25.4 times the
size of its AP214 export (5080 x 2210 x 3810 mm against 200 x 150 x 84 mm).
"""
from __future__ import annotations

import json
import zipfile
from io import BytesIO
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


@pytest.mark.parametrize("roots", ["inch/mm", "mm/inch", "inch", "mm/mm"])
def test_summary_uses_root_units_not_conversion_bases(tmp_path: Path, roots: str) -> None:
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    units = roots.split("/")
    for i in range(len(units)):
        writer.Transfer(BRepPrimAPI_MakeBox(i + 1, 2, 3).Shape(), STEPControl_AsIs)
    stream = BytesIO()
    writer.WriteStream(stream)
    step = stream.getvalue()
    mm = b"LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.)"
    assert step.count(mm) == len(units)
    if "inch" in units:
        before, _, after = step.partition(mm) if units[0] == "inch" else step.rpartition(mm)
        inch = b"CONVERSION_BASED_UNIT('INCH',#9001) LENGTH_UNIT() NAMED_UNIT(#9002)"
        step = (before + inch + after).replace(b"DATA;", (
            b"DATA;\n#9001=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#9003);\n"
            b"#9002=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
            b"#9003=(" + mm + b");\n"))

    package = _package(tmp_path / "p.aieng", [[0, 0, 0, 1, 2, 3]] * len(units))
    summary = imported_summary(package, step)
    assert summary["size_mm"] == [1, 2, 3] and summary["bodies"] == len(units)
    if len(set(units)) > 1:
        assert summary["declared_length_unit"] is None
        assert summary["declared_length_units"] == ["inch", "millimetre"]
        assert "mixed" in summary["note"] and "Check" in summary["note"]
    else:
        assert summary["declared_length_unit"] == ("inch" if roots == "inch" else "millimetre")
        assert "declared_length_units" not in summary


def test_unresolved_definitions_do_not_imply_mixed_units(tmp_path: Path) -> None:
    package = _package(tmp_path / "p.aieng", [[0, 0, 0, 1, 2, 3]])
    assert imported_summary(package, _INCH + _MM) == {
        "declared_length_unit": None, "size_mm": [1, 2, 3], "bodies": 1,
    }


def test_curved_solid_size_from_saved_topology(tmp_path: Path) -> None:
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package

    writer = STEPControl_Writer()
    writer.Transfer(BRepPrimAPI_MakeTorus(10.0, 2.0).Shape(), STEPControl_AsIs)
    step = tmp_path / "torus.step"
    writer.Write(str(step))
    package = tmp_path / "torus.aieng"
    import_step_package(step, package)
    extract_topology_package(package, backend="occ")

    assert imported_summary(package, step.read_bytes())["size_mm"] == [24, 24, 4]


def test_a_large_package_summary_stays_readable() -> None:
    from app.part_table import readable_summary

    solids = [{"id": f"body_{i:03d}", "type": "solid", "volume": 10.0 + i, "area": 5.0} for i in range(3)]
    small = {"topology": {"entities": solids}, "feature_graph": {"features": []}, "ai_summary": "x" * 9000}
    assert readable_summary(small) is small

    faces = [{"id": f"face_{i:04d}", "type": "face", "bounding_box": [0.123456789] * 6} for i in range(4000)]
    holes = [{"id": f"h{i}", "type": "mounting_hole", "name": "hole"} for i in range(150)]
    large = {**small, "topology": {"entities": solids + faces},
             "feature_graph": {"features": [{"id": "p", "type": "named_part", "name": "lid"}, *holes]}}
    seen = readable_summary(large)
    assert len(json.dumps(seen)) < 6000
    assert seen["topology"]["entities"] == solids and seen["topology"]["entity_counts"] == {"solid": 3, "face": 4000}
    assert [f["name"] for f in seen["feature_graph"]["features"]] == ["lid"]
    assert seen["feature_graph"]["feature_counts"]["mounting_hole"] == 150
    assert len(large["topology"]["entities"]) == 4003
