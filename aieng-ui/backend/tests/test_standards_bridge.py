"""Tests for the standards bridge BOM and standard-part utilities."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from _api_support import _make_patch_settings


def _make_bom_package(pkg_path: Path, features: list[dict]) -> None:
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    feature_graph = {
        "format_version": "0.1.0",
        "features": features,
    }
    with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "bom-test"}))
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))


def test_generate_bom_aggregates_standard_parts(tmp_path: Path) -> None:
    """BOM deduplicates standard parts by (name, type, material) and sums quantity."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom.aieng"
    _make_bom_package(pkg_path, [
        {
            "id": "feat_bolt_1",
            "type": "standard_part",
            "name": "mounting_bolt_M6",
            "canonical_type": "screw",
            "designation": "M6-1",
            "source_library": "bd_warehouse",
            "parameters": {},
        },
        {
            "id": "feat_bolt_2",
            "type": "standard_part",
            "name": "mounting_bolt_M6",
            "canonical_type": "screw",
            "designation": "M6-1",
            "source_library": "bd_warehouse",
            "parameters": {},
        },
        {
            "id": "feat_washer_1",
            "type": "standard_part",
            "name": "washer_M6",
            "canonical_type": "washer",
            "designation": "M6",
            "source_library": "bd_warehouse",
            "parameters": {},
        },
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "ok"
    assert result["total_parts"] == 3
    assert result["unique_parts"] == 2

    bolt = next(
        item for item in result["items"]
        if item["part_type"] == "standard_part" and item["canonical_type"] == "screw"
    )
    assert bolt["quantity"] == 2
    assert bolt["designation"] == "M6-1"
    assert bolt["source_library"] == "bd_warehouse"

    washer = next(
        item for item in result["items"] if item["canonical_type"] == "washer"
    )
    assert washer["quantity"] == 1
    assert washer["designation"] == "M6"


def test_generate_bom_markdown_includes_quantities(tmp_path: Path) -> None:
    """Markdown BOM output includes each item with its aggregated quantity."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-md.aieng"
    _make_bom_package(pkg_path, [
        {
            "id": "feat_bolt_1",
            "type": "standard_part",
            "name": "mounting_bolt_M6",
            "canonical_type": "screw",
            "designation": "M6-1",
            "source_library": "bd_warehouse",
            "parameters": {},
        },
        {
            "id": "feat_bolt_2",
            "type": "standard_part",
            "name": "mounting_bolt_M6",
            "canonical_type": "screw",
            "designation": "M6-1",
            "source_library": "bd_warehouse",
            "parameters": {},
        },
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path), fmt="markdown")
    assert result["status"] == "ok"
    assert "markdown" in result
    assert "mounting_bolt_M6" in result["markdown"]
    assert "| 2 |" in result["markdown"]


def test_generate_bom_csv_export_matches_schema(tmp_path: Path) -> None:
    """CSV export carries a stable header schema + one row per BOM line (#280)."""
    import csv
    import io
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-csv.aieng"
    _make_bom_package(pkg_path, [
        {"id": "b1", "type": "standard_part", "name": "mounting_bolt_M6",
         "canonical_type": "screw", "designation": "M6-1", "source_library": "bd_warehouse", "parameters": {}},
        {"id": "b2", "type": "standard_part", "name": "mounting_bolt_M6",
         "canonical_type": "screw", "designation": "M6-1", "source_library": "bd_warehouse", "parameters": {}},
        {"id": "p1", "type": "named_part", "name": "base_plate", "parameters": {"material": "Al6061-T6"}},
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path), fmt="csv")
    assert result["status"] == "ok"
    assert "csv" in result

    rows = list(csv.DictReader(io.StringIO(result["csv"])))
    assert [
        "line_no", "part_name", "part_type", "material", "quantity",
        "standard_part", "canonical_type", "designation", "source_library",
        "size_mm", "volume_mm3", "unit_weight_kg",
        "profile", "cut_length_mm", "end_angles_off_square", "short_side_mm",
    ] == list(rows[0].keys())
    bolt = next(r for r in rows if r["part_name"] == "mounting_bolt_M6")
    assert bolt["quantity"] == "2"
    assert bolt["standard_part"] == "true"
    assert bolt["designation"] == "M6-1"
    plate = next(r for r in rows if r["part_name"] == "base_plate")
    assert plate["material"] == "Al6061-T6"
    assert plate["standard_part"] == "false"
    # line numbers are 1-based and contiguous
    assert [r["line_no"] for r in rows] == [str(i + 1) for i in range(len(rows))]


def test_generate_bom_json_export_is_erp_line_items(tmp_path: Path) -> None:
    """JSON export is a serialized ERP-style line-item document (#280)."""
    import json as _json
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-json.aieng"
    _make_bom_package(pkg_path, [
        {"id": "b1", "type": "standard_part", "name": "washer_M6",
         "canonical_type": "washer", "designation": "M6", "source_library": "bd_warehouse", "parameters": {}},
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path), fmt="json")
    assert result["status"] == "ok"
    assert "json" in result
    doc = _json.loads(result["json"])
    assert doc["total_parts"] == 1
    assert doc["unique_parts"] == 1
    line = doc["bill_of_materials"][0]
    assert line["line_no"] == 1
    assert line["part_name"] == "washer_M6"
    assert line["quantity"] == 1
    assert line["standard_part"] is True
    assert line["canonical_type"] == "washer"


def test_generate_bom_xlsx_export_is_openxml_workbook(tmp_path: Path) -> None:
    """XLSX export is a minimal OpenXML workbook over the same BOM line schema (#280)."""
    import base64
    import io
    import zipfile
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-xlsx.aieng"
    _make_bom_package(pkg_path, [
        {"id": "b1", "type": "standard_part", "name": "washer_M6",
         "canonical_type": "washer", "designation": "M6", "source_library": "bd_warehouse", "parameters": {}},
        {"id": "p1", "type": "named_part", "name": "base_plate", "parameters": {"material": "Steel-1045"}},
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path), fmt="xlsx")
    assert result["status"] == "ok"
    assert result["xlsx_content_type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    workbook = base64.b64decode(result["xlsx_base64"], validate=True)

    with zipfile.ZipFile(io.BytesIO(workbook)) as zf:
        names = set(zf.namelist())
        assert "[Content_Types].xml" in names
        assert "xl/workbook.xml" in names
        assert "xl/worksheets/sheet1.xml" in names
        sheet = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "Designation" in sheet and "M6" in sheet
    assert "bd_warehouse" not in sheet and "Cut length" not in sheet  # nothing a buyer needs, and nothing at all
    assert "washer_M6" in sheet
    assert "base_plate" in sheet
    assert "Parts in all" in sheet


def test_to_bom_frontend_payload_maps_to_camelcase_shape() -> None:
    """The frontend BOMData shape (camelCase) is mapped from the snake_case BOM result."""
    from app.standards_bridge import to_bom_frontend_payload

    result = {
        "status": "ok",
        "total_parts": 3,
        "unique_parts": 2,
        "items": [
            {"part_name": "mounting_bolt_M6", "part_type": "standard_part", "material": "", "quantity": 2,
             "standard_part": True, "canonical_type": "screw", "designation": "M6-1", "source_library": "bd_warehouse"},
            {"part_name": "base_plate", "part_type": "named_part", "material": "Al6061-T6", "quantity": 1},
        ],
    }
    payload = to_bom_frontend_payload(result, "proj-123", "2026-06-18T00:00:00+00:00")

    assert payload["projectId"] == "proj-123"
    assert payload["totalCount"] == 3
    assert payload["standardPartCount"] == 2
    assert payload["customPartCount"] == 1
    assert payload["generatedAt"] == "2026-06-18T00:00:00+00:00"

    bolt = next(i for i in payload["items"] if i["name"] == "mounting_bolt_M6")
    assert bolt["isStandardPart"] is True
    assert bolt["quantity"] == 2
    assert bolt["standardPartType"] == "screw"
    assert bolt["standardPartPreset"] == "M6-1"

    plate = next(i for i in payload["items"] if i["name"] == "base_plate")
    assert plate["isStandardPart"] is False
    assert plate["material"] == "Al6061-T6"
    assert plate["standardPartType"] is None
    # ids are unique so they are safe React keys
    assert len({i["id"] for i in payload["items"]}) == len(payload["items"])


def test_generate_bom_returns_error_when_package_missing(tmp_path: Path) -> None:
    """generate_bom returns a structured error when the package cannot be found."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    result = generate_bom(settings, project_id=None, package_path=str(tmp_path / "missing.aieng"))
    assert result["status"] == "error"
    assert result["code"] == "missing_package"


def test_generate_bom_warns_on_feature_missing_type(tmp_path: Path) -> None:
    """A feature with a name but no type is surfaced as a skipped_missing_type warning."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-typeless.aieng"
    _make_bom_package(pkg_path, [
        {
            "id": "feat_untyped",
            "name": " Mystery bracket ",
            "parameters": {"material": "aluminium"},
        },
        {
            "id": "feat_bolt",
            "type": "standard_part",
            "name": "mounting_bolt_M6",
            "canonical_type": "screw",
            "parameters": {},
        },
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "ok"
    assert result["warnings"] == [
        {
            "kind": "skipped_missing_type",
            "identifier": " Mystery bracket ",
            "message": "Feature ' Mystery bracket ' skipped because it has no type.",
        }
    ]
    assert result["unique_parts"] == 1
    assert result["items"][0]["part_name"] == "mounting_bolt_M6"
    assert result["limitations"] == "Best-effort semantic recognition; not a supplier BOM or validation claim."


def test_generate_bom_empty_feature_graph_returns_empty_bom(tmp_path: Path) -> None:
    """A package with an empty feature graph produces an empty but valid BOM."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-empty-fg.aieng"
    _make_bom_package(pkg_path, [])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "ok"
    assert result["items"] == []
    assert result["total_parts"] == 0
    assert result["unique_parts"] == 0
    assert result["warnings"] == []


def test_generate_bom_corrupted_package_returns_read_error(tmp_path: Path) -> None:
    """A corrupted/non-zip file produces a package_read_error."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-corrupt.aieng"
    pkg_path.write_text("this is not a zip file", encoding="utf-8")

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "error"
    assert result["code"] == "package_read_error"


def test_generate_bom_warns_on_dedup_merge_and_keeps_different_materials_separate(tmp_path: Path) -> None:
    """Same-name/same-material parts are merged with a warning; same-name/different-material parts stay separate."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-dedup.aieng"
    _make_bom_package(pkg_path, [
        {
            "id": "feat_bracket_alu_1",
            "type": "named_part",
            "name": "bracket",
            "parameters": {"material": "aluminium"},
        },
        {
            "id": "feat_bracket_alu_2",
            "type": "named_part",
            "name": "bracket",
            "parameters": {"material": "aluminium"},
        },
        {
            "id": "feat_bracket_steel",
            "type": "named_part",
            "name": "bracket",
            "parameters": {"material": "steel"},
        },
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "ok"
    assert result["total_parts"] == 3
    assert result["unique_parts"] == 2

    aluminium_brackets = [i for i in result["items"] if i["material"] == "aluminium"]
    steel_brackets = [i for i in result["items"] if i["material"] == "steel"]
    assert len(aluminium_brackets) == 1
    assert aluminium_brackets[0]["quantity"] == 2
    assert len(steel_brackets) == 1
    assert steel_brackets[0]["quantity"] == 1

    merge_warnings = [w for w in result["warnings"] if w["kind"] == "dedup_merge"]
    assert len(merge_warnings) == 1
    assert merge_warnings[0]["part_name"] == "bracket"
    assert merge_warnings[0]["key"] == {
        "name": "bracket",
        "type": "named_part",
        "material": "aluminium",
    }
    assert merge_warnings[0]["merged_quantity"] == 2


def test_generate_bom_dedup_with_none_or_empty_material(tmp_path: Path) -> None:
    """Parts with None/empty material are deduped separately from parts with a material."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-empty-material.aieng"
    _make_bom_package(pkg_path, [
        {
            "id": "feat_bolt_none",
            "type": "standard_part",
            "name": "bolt_M6",
            "canonical_type": "screw",
            "parameters": {"material": None},
        },
        {
            "id": "feat_bolt_empty",
            "type": "standard_part",
            "name": "bolt_M6",
            "canonical_type": "screw",
            "parameters": {"material": ""},
        },
        {
            "id": "feat_bolt_steel",
            "type": "standard_part",
            "name": "bolt_M6",
            "canonical_type": "screw",
            "parameters": {"material": "steel"},
        },
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "ok"
    assert result["total_parts"] == 3
    assert result["unique_parts"] == 2
    materials = {item["material"]: item["quantity"] for item in result["items"]}
    assert materials.get("") == 2
    assert materials.get("steel") == 1

    merge_warnings = [w for w in result["warnings"] if w["kind"] == "dedup_merge"]
    assert len(merge_warnings) == 1
    assert merge_warnings[0]["key"]["material"] == ""
    assert merge_warnings[0]["merged_quantity"] == 2


def test_generate_bom_empty_warnings_when_nothing_skipped_or_merged(tmp_path: Path) -> None:
    """When no features are skipped and no dedup occurs, warnings is an empty list."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bom-clean.aieng"
    _make_bom_package(pkg_path, [
        {
            "id": "feat_bolt",
            "type": "standard_part",
            "name": "mounting_bolt_M6",
            "canonical_type": "screw",
            "parameters": {},
        },
        {
            "id": "feat_washer",
            "type": "standard_part",
            "name": "washer_M6",
            "canonical_type": "washer",
            "parameters": {},
        },
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path))
    assert result["status"] == "ok"
    assert result["warnings"] == []


def test_features_of_named_parts_are_not_listed_as_parts(tmp_path: Path) -> None:
    """A bracket's BOM read "base_plate, rib_main, Hole pattern ..., Base face"."""
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "bracket.aieng"
    _make_bom_package(pkg_path, [
        {"id": "p1", "type": "named_part", "name": "base_plate", "parameters": {}},
        {"id": "p2", "type": "named_part", "name": "rib_main", "parameters": {}},
        {"id": "h1", "type": "mounting_hole_pattern", "name": "Hole pattern r=5.0mm (4 holes)"},
        {"id": "b1", "type": "base_plate", "name": "Base face"},
    ])
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("simulation/cae_imports/parsed_materials.json",
                    json.dumps({"materials": [{"name": "Al6061-T6"}]}))

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path), fmt="markdown")

    assert [i["part_name"] for i in result["items"]] == ["base_plate", "rib_main"]
    # Not the part's declared material: CSV/JSON/XLSX and the UI read `material`
    # without provenance, so the analysis material travels separately.
    assert {i["material"] for i in result["items"]} == {""}
    assert {i["analysis_material"] for i in result["items"]} == {"Al6061-T6"}
    assert "- (CAE setup: Al6061-T6)" in result["markdown"]


def test_an_imported_shape_without_named_parts_still_lists_its_features(tmp_path: Path) -> None:
    from app.standards_bridge import generate_bom

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "imported.aieng"
    _make_bom_package(pkg_path, [
        {"id": "h1", "type": "mounting_hole_pattern", "name": "Hole pattern r=5.0mm (4 holes)"},
    ])

    result = generate_bom(settings, project_id=None, package_path=str(pkg_path), fmt="markdown")

    assert [i["part_name"] for i in result["items"]] == ["Hole pattern r=5.0mm (4 holes)"]
    assert "analysis_material" not in result["items"][0]


def test_the_bodies_of_an_imported_assembly_are_its_parts(tmp_path: Path) -> None:
    """A gear motor's list read "152 x Cylindrical hole candidate" and none of its 12 parts."""
    import csv
    import io
    from app.standards_bridge import generate_bom

    def body(number: int, volume: float, area: float, side: float, **more: str) -> dict:
        return {"id": f"body_{number:03d}", "type": "solid", "volume": volume, "area": area,
                "bounding_box": [0, 0, 0, side, 10, 5], **more}

    settings = _make_patch_settings(tmp_path)
    pkg_path = tmp_path / "motor.aieng"
    _make_bom_package(pkg_path, [
        {"id": f"h{i}", "type": "mounting_hole", "name": "Cylindrical hole candidate"} for i in range(9)])
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [
            body(1, 100000.0, 900.0, 20, name="housing"), body(2, 67.627, 80.0, 5.68), body(3, 67.6271, 80.0, 5.68),
            body(4, 67.627, 95.0, 9), {"id": "face_001", "type": "face"}]}))

    def listed(**asked: str) -> dict:
        return generate_bom(settings, project_id=None, package_path=str(pkg_path), **asked)

    result = listed(fmt="csv", material="S235")
    rows = list(csv.DictReader(io.StringIO(result["csv"])))
    assert [(row["part_name"], row["quantity"]) for row in rows] == [("housing", "1"), ("body_002", "2"), ("body_004", "1")]
    assert (rows[0]["size_mm"], rows[0]["volume_mm3"], rows[0]["unit_weight_kg"]) == ("20 x 10 x 5", "100000.0", "0.785")
    assert result["total_parts"] == 4 and [w["kind"] for w in result["warnings"]] == ["equal_bodies"]
    assert not any("unit_weight_kg" in item for item in listed()["items"])
    assert listed(material="Unobtainium")["code"] == "material_not_found"

    # Naming one part's material turns it into a named part. The others stay listed.
    _make_bom_package(tmp_path / "one.aieng", [
        {"id": "f1", "type": "named_part", "name": "housing", "parameters": {"material": "Al6061-T6"}}])
    with zipfile.ZipFile(tmp_path / "one.aieng", "a") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [
            body(1, 100000.0, 900.0, 20, name="housing"), body(2, 50000.0, 80.0, 5, name="lid")]}))
    mixed = generate_bom(settings, project_id=None, package_path=str(tmp_path / "one.aieng"), material="S235")
    assert [(i["part_name"], i["material"], i["unit_weight_kg"]) for i in mixed["items"]] == [
        ("housing", "Al6061-T6", 0.27), ("lid", "S235", 0.3925)]
    assert mixed["total_weight_kg"] == 0.6625 and "total_weight_kg" not in listed()


def test_equal_numbered_parts_are_one_line_of_the_cut_list(tmp_path: Path) -> None:
    """A table frame's cut list had four lines for its four legs, and one for the frame itself."""
    from app.standards_bridge import generate_bom

    def body(number: int, name: str, size: tuple, volume: float, **more: object) -> dict:
        return {"id": f"body_{number:03d}", "type": "solid", "name": name, "volume": volume, "area": volume / 2,
                "bounding_box": [0, 0, 0, *size], **more}

    bodies = [
        body(1, "frame", (1200, 600, 750), 1e6, assembly=True),
        body(2, "leg_1", (40, 40, 750), 333000.0), body(3, "leg_2", (40, 40, 750), 333000.0),
        body(4, "rail_1", (1120, 40, 40), 497280.0), body(5, "rail_2", (40, 1120, 40), 497280.0),
        body(6, "rail_3", (520, 40, 40), 230880.0), body(7, "plate", (90, 90, 5), 40500.0),
    ]
    pkg_path = tmp_path / "frame.aieng"
    _make_bom_package(pkg_path, [
        {"id": f"f{b['id']}", "type": "named_part", "name": b["name"], "parameters": {}} for b in bodies])
    with zipfile.ZipFile(pkg_path, "a") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": bodies}))
    result = generate_bom(_make_patch_settings(tmp_path), project_id=None, package_path=str(pkg_path), material="S235")
    assert [(i["part_name"], i["quantity"]) for i in result["items"]] == [
        ("leg", 2), ("rail_1, rail_2", 2), ("rail_3", 1), ("plate", 1)]
    assert result["items"][0]["bodies"] == ["leg_1", "leg_2"] and result["total_parts"] == 6
    assert result["total_weight_kg"] == round(7850e-9 * (2 * 333000 + 2 * 497280 + 230880 + 40500), 4)
    assert [w["kind"] for w in result["warnings"]] == ["equal_parts"]


def test_equal_bolts_are_one_line_of_the_parts_list() -> None:
    """Sixteen bolts of a hydraulic cylinder took sixteen rows of its drawing."""
    from app.standards_bridge import _merge_numbered

    def bolt(name: str, designation: str = "M12x45", length: float = 57.0) -> dict:
        return {"part_name": name, "part_type": "standard_part", "canonical_type": "bolt", "designation": designation,
                "material": "", "quantity": 1, "size_mm": [18.0, 18.0, length], "volume_mm3": 143.0 * length}

    rows = _merge_numbered([bolt(f"bolt_{end}_{i}") for i in range(1, 9) for end in ("top", "bottom")])
    assert [(row["part_name"], row["quantity"], len(row["bodies"])) for row in rows] == [("bolt_top, bolt_bottom", 16, 16)]
    rows = _merge_numbered([bolt("screw_M8x50_1", "M8x50"), bolt("screw_M8x50_2", "M8x50"), bolt("bolt_M8", "M8x25", 33.0)])
    assert [(row["part_name"], row["quantity"]) for row in rows] == [("screw_M8x50", 2), ("bolt_M8", 1)]
    # Equal bodies with another designation are other goods.
    assert len(_merge_numbered([bolt("bolt_1", "M12x45"), bolt("bolt_2", "M12x45-10.9")])) == 2


def test_bars_under_several_names_are_listed_by_short_names() -> None:
    """A frame's drawing printed four rail names in letters too small to read."""
    from app.standards_bridge import _merge_numbered

    def bar(name: str, length: float = 400.0) -> dict:
        return {"part_name": name, "part_type": "named_part", "material": "", "quantity": 1,
                "size_mm": [40.0, 40.0, length], "volume_mm3": 444.0 * length, "saw": {"profile": "40 x 40 x 3", "length_mm": length}}

    rails = [bar("top_rail_1"), bar("top_rail_2"), bar("low_rail_1"), bar("low_rail_2"), bar("low_rail_3", 600.0)]
    assert [(r["part_name"], r["quantity"]) for r in _merge_numbered(rails)] == [("top_rail, low_rail_1, low_rail_2", 4), ("low_rail_3", 1)]
    assert _merge_numbered(rails[:4])[0]["part_name"] == "top_rail, low_rail"
