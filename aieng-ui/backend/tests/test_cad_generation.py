"""Tests for text-to-CAD generation (build123d backend)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.app_factory import create_app
from app.config import Settings

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _make_settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "workspace"
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )


def _make_project(settings: Settings, name: str) -> str:
    from app.main import default_project, save_project
    project = save_project(settings, default_project(name))
    return project["id"]


def _load_topology_map(settings: Settings, project_id: str) -> dict:
    # execute_build123d_code returns a compact topology_summary and writes the
    # full topology_map to the package; read it from there.
    from app.main import project_dir
    from app.project_io import get_project
    project = get_project(settings, project_id)
    pkg_path = project_dir(settings, project_id) / project["aieng_file"]
    with zipfile.ZipFile(pkg_path, "r") as zf:
        return json.loads(zf.read("geometry/topology_map.json"))


# -- sample topology -----------------------------------------------------------

_SAMPLE_TOPOLOGY: dict = {
    "format_version": "0.1",
    "entities": [
        {
            "id": "body_001",
            "type": "solid",
            "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 10.0],
        },
        {
            "id": "face_001",
            "type": "face",
            "surface_type": "plane",
            "area": 5000.0,
            "normal": [0.0, 0.0, -1.0],
            "center": [50.0, 25.0, 0.0],
            "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 0.0],
        },
        {
            "id": "face_002",
            "type": "face",
            "surface_type": "plane",
            "area": 5000.0,
            "normal": [0.0, 0.0, 1.0],
            "center": [50.0, 25.0, 10.0],
            "bounding_box": [0.0, 0.0, 10.0, 100.0, 50.0, 10.0],
        },
        {
            "id": "face_003",
            "type": "face",
            "surface_type": "cylinder",
            "area": 251.3,
            "radius": 4.0,
            "center": [10.0, 10.0, 5.0],
            "bounding_box": [6.0, 6.0, 0.0, 14.0, 14.0, 10.0],
        },
        {
            "id": "face_004",
            "type": "face",
            "surface_type": "cylinder",
            "area": 251.3,
            "radius": 4.0,
            "center": [90.0, 10.0, 5.0],
            "bounding_box": [86.0, 6.0, 0.0, 94.0, 14.0, 10.0],
        },
        {
            "id": "face_005",
            "type": "face",
            "surface_type": "cylinder",
            "area": 251.3,
            "radius": 4.0,
            "center": [10.0, 40.0, 5.0],
            "bounding_box": [6.0, 36.0, 0.0, 14.0, 44.0, 10.0],
        },
        {
            "id": "face_006",
            "type": "face",
            "surface_type": "cylinder",
            "area": 251.3,
            "radius": 4.0,
            "center": [90.0, 40.0, 5.0],
            "bounding_box": [86.0, 36.0, 0.0, 94.0, 44.0, 10.0],
        },
    ],
}

_SAMPLE_CODE = """\
with BuildPart() as bp:
    Box(100, 50, 10)
    with Locations((10, 10, 0), (90, 10, 0), (10, 40, 0), (90, 40, 0)):
        Hole(radius=4, depth=10)
result = bp.part
"""


# -- _coerce_code --------------------------------------------------------------

def test_coerce_code_strips_python_fence() -> None:
    from app.cad_generation import _coerce_code

    raw = "```python\nresult = Box(10, 10, 10)\n```"
    assert _coerce_code(raw) == "result = Box(10, 10, 10)"


def test_coerce_code_strips_plain_fence() -> None:
    from app.cad_generation import _coerce_code

    raw = "```\nresult = Box(10, 10, 10)\n```"
    assert _coerce_code(raw) == "result = Box(10, 10, 10)"


def test_coerce_code_plain_text_unchanged() -> None:
    from app.cad_generation import _coerce_code

    raw = "result = Box(10, 10, 10)"
    assert _coerce_code(raw) == raw


# -- _topology_to_feature_graph ------------------------------------------------

def test_feature_graph_detects_bolt_pattern() -> None:
    from app.cad_generation import _topology_to_feature_graph

    fg = _topology_to_feature_graph(_SAMPLE_TOPOLOGY)
    patterns = [f for f in fg["features"] if f["type"] == "mounting_hole_pattern"]
    assert len(patterns) == 1
    assert patterns[0]["parameters"]["count"] == 4
    assert set(patterns[0]["geometry_refs"]["faces"]) == {
        "face_003", "face_004", "face_005", "face_006"
    }


def test_feature_graph_detects_base_plate() -> None:
    from app.cad_generation import _topology_to_feature_graph

    fg = _topology_to_feature_graph(_SAMPLE_TOPOLOGY)
    plates = [f for f in fg["features"] if f["type"] == "base_plate"]
    assert len(plates) == 1
    assert plates[0]["geometry_refs"]["faces"] == ["face_001"]


def test_feature_graph_empty_topology() -> None:
    from app.cad_generation import _topology_to_feature_graph

    fg = _topology_to_feature_graph({})
    assert fg["features"] == []


def test_feature_graph_surfaces_named_parts() -> None:
    """Named solids (from build123d .label) become named_part features the agent
    can reference, with id derived from the body id for stability."""
    from app.cad_generation import _topology_to_feature_graph

    topo = {
        "entities": [
            {"id": "body_001", "type": "solid", "name": "fuselage", "bounding_box": [0, 0, 0, 40, 40, 10]},
            {"id": "body_002", "type": "solid", "name": "motor_pod_FL", "bounding_box": [50, 0, 0, 56, 0, 30]},
            {"id": "face_001", "type": "face", "surface_type": "plane", "body_id": "body_001"},
            {"id": "face_002", "type": "face", "surface_type": "cylinder", "radius": 3.0, "body_id": "body_002"},
        ]
    }
    fg = _topology_to_feature_graph(topo)
    named = [f for f in fg["features"] if f["type"] == "named_part"]
    assert [f["name"] for f in named] == ["fuselage", "motor_pod_FL"]
    fuselage = next(f for f in named if f["name"] == "fuselage")
    assert fuselage["id"] == "feat_body_001"
    assert fuselage["geometry_refs"]["body"] == "body_001"
    assert fuselage["geometry_refs"]["faces"] == ["face_001"]


def test_feature_graph_recognizes_external_fillets_not_hole_pattern() -> None:
    """A box with equal-radius quarter-round edge fillets must surface as `fillet`
    features, not be swept into a mounting_hole/bore pattern by the cylinder
    grouping heuristic (#297 Phase 2)."""
    from app.cad_generation import _topology_to_feature_graph

    topo = {
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 100, 60, 40], "volume": 230000.0},
            {"id": "face_side_x", "type": "face", "surface_type": "plane", "area": 4000.0, "normal": [1.0, 0.0, 0.0], "bounding_box": [100, 0, 0, 100, 60, 40], "adjacent_entity_ids": ["face_fil_1", "face_fil_2", "face_fil_3", "face_fil_4"]},
            {"id": "face_side_y", "type": "face", "surface_type": "plane", "area": 6000.0, "normal": [0.0, 1.0, 0.0], "bounding_box": [0, 60, 0, 100, 60, 40], "adjacent_entity_ids": ["face_fil_1", "face_fil_2", "face_fil_3", "face_fil_4"]},
            # Four identical vertical-edge fillets (quarter cylinders, cross ~ 6x6).
            {"id": "face_fil_1", "type": "face", "surface_type": "cylinder", "radius": 6.0, "axis": [0, 0, 1], "area": 377.0, "bounding_box": [0, 0, 0, 6, 6, 40], "adjacent_entity_ids": ["face_side_x", "face_side_y"]},
            {"id": "face_fil_2", "type": "face", "surface_type": "cylinder", "radius": 6.0, "axis": [0, 0, 1], "area": 377.0, "bounding_box": [94, 0, 0, 100, 6, 40], "adjacent_entity_ids": ["face_side_x", "face_side_y"]},
            {"id": "face_fil_3", "type": "face", "surface_type": "cylinder", "radius": 6.0, "axis": [0, 0, 1], "area": 377.0, "bounding_box": [0, 54, 0, 6, 60, 40], "adjacent_entity_ids": ["face_side_x", "face_side_y"]},
            {"id": "face_fil_4", "type": "face", "surface_type": "cylinder", "radius": 6.0, "axis": [0, 0, 1], "area": 377.0, "bounding_box": [94, 54, 0, 100, 60, 40], "adjacent_entity_ids": ["face_side_x", "face_side_y"]},
        ]
    }
    fg = _topology_to_feature_graph(topo)
    fillets = [f for f in fg["features"] if f["type"] == "fillet"]
    assert len(fillets) == 4
    fillet_faces = {ref for f in fillets for ref in f["geometry_refs"]["faces"]}
    assert fillet_faces == {"face_fil_1", "face_fil_2", "face_fil_3", "face_fil_4"}
    # The fillet cylinders must NOT be grouped as holes/bores.
    for f in fg["features"]:
        if f["type"] in {"mounting_hole_pattern", "mounting_hole", "bore"}:
            assert not (set(f["geometry_refs"].get("faces", [])) & fillet_faces)


def test_feature_graph_excludes_adjacency_free_fillets_from_hole_pattern() -> None:
    """Real OCC topology carries NO adjacent_entity_ids and no real_step_parsing flag,
    so the core recognizer's adjacency-gated fillet detector finds nothing. The runtime
    must STILL exclude quarter-round fillet cylinders (cross-section ~1 radius) from the
    bolt-pattern grouping via the adjacency-free signal  otherwise edge fillets become a
    phantom hole pattern. Dogfood regression: #321's fix relied on adjacency the real
    build does not produce.
    """
    from app.cad_generation import _topology_to_feature_graph

    topo = {
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 120, 60, 12], "volume": 86000.0},
            {"id": "face_base", "type": "face", "surface_type": "plane", "area": 7200.0,
             "normal": [0, 0, -1], "bounding_box": [0, 0, 0, 120, 60, 0]},
            # 4 quarter-round edge fillets r=4: cross-section ~ [4, 4] (~1 radius). No adjacency.
            {"id": "face_fil_1", "type": "face", "surface_type": "cylinder", "radius": 4.0, "axis": [0, 0, 1], "bounding_box": [0, 0, 0, 4, 4, 12]},
            {"id": "face_fil_2", "type": "face", "surface_type": "cylinder", "radius": 4.0, "axis": [0, 0, 1], "bounding_box": [116, 0, 0, 120, 4, 12]},
            {"id": "face_fil_3", "type": "face", "surface_type": "cylinder", "radius": 4.0, "axis": [0, 0, 1], "bounding_box": [0, 56, 0, 4, 60, 12]},
            {"id": "face_fil_4", "type": "face", "surface_type": "cylinder", "radius": 4.0, "axis": [0, 0, 1], "bounding_box": [116, 56, 0, 120, 60, 12]},
            # 2 genuine through-holes r=4.5: cross-section ~ [9, 9] (~2 radii = diameter).
            {"id": "face_hole_1", "type": "face", "surface_type": "cylinder", "radius": 4.5, "axis": [0, 0, 1], "bounding_box": [20, 20, 0, 29, 29, 12]},
            {"id": "face_hole_2", "type": "face", "surface_type": "cylinder", "radius": 4.5, "axis": [0, 0, 1], "bounding_box": [91, 20, 0, 100, 29, 12]},
        ]
    }
    fg = _topology_to_feature_graph(topo)
    fillet_face_ids = {"face_fil_1", "face_fil_2", "face_fil_3", "face_fil_4"}

    # No hole/bore feature may reference a quarter-round fillet face.
    for feat in fg["features"]:
        if feat["type"] in {"mounting_hole", "mounting_hole_pattern", "bore"}:
            assert not (set(feat.get("geometry_refs", {}).get("faces", [])) & fillet_face_ids), feat

    # The genuine 2-radius holes are still recognized as holes.
    hole_faces: set[str] = set()
    for feat in fg["features"]:
        if feat["type"] in {"mounting_hole", "mounting_hole_pattern"}:
            hole_faces |= set(feat.get("geometry_refs", {}).get("faces", []))
    assert {"face_hole_1", "face_hole_2"} <= hole_faces


def test_feature_graph_keeps_bore_not_equal_radius_integral_boss() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import _execute_build123d_code, _topology_to_feature_graph

    code = """
plate = Box(60, 30, 4)
boss = Pos(-20, 0, 3) * Cylinder(3, 6)
bore = Pos(20, 0, 0) * Cylinder(3, 10)
result = Rot(3, 2, 0) * ((plate + boss) - bore)
"""
    _, _, _, topo, _ = _execute_build123d_code(code, timeout=60)
    graph = _topology_to_feature_graph(topo, model_kind="mechanical")
    holes = [f for f in graph["features"] if f["type"] in {"mounting_hole", "mounting_hole_pattern", "bore"}]
    assert len(holes) == 1
    cylinders = [e for e in topo["entities"] if e.get("surface_type") == "cylinder"]
    boss, bore = sorted(cylinders, key=lambda e: e["center"][0])
    assert holes[0]["geometry_refs"]["faces"] == [bore["id"]]
    assert holes[0]["type"] == "mounting_hole" and holes[0]["parameters"]["count"] == 1
    assert boss["cylinder_facing"] == "outward"
    assert bore["cylinder_facing"] == "inward"


def test_boss_outer_cylinders_are_not_classified_as_mounting_holes() -> None:
    """A boss/pin/shaft is a CONVEX cylinder whose body IS that cylinder (the body's
    cross-section perpendicular to the axis ~ the diameter). Its outer face must not be
    grouped as a mounting hole  only a concave cylinder cut into a larger body is a
    hole. Dogfood: an enclosure's 4 D9 bosses became a phantom 4-hole pattern."""
    from app.cad_generation import _topology_to_feature_graph

    topo = {
        "entities": [
            {"id": "body_plate", "type": "solid", "bounding_box": [0, 0, 0, 100, 100, 10], "volume": 100000.0},
            {"id": "face_base", "type": "face", "surface_type": "plane", "area": 10000.0,
             "normal": [0, 0, -1], "bounding_box": [0, 0, 0, 100, 100, 0], "body_id": "body_plate"},
            # 2 real through-holes in the plate: r=4 (D8); body cross (100x100) >> diameter
            {"id": "face_hole_1", "type": "face", "surface_type": "cylinder", "radius": 4.0, "axis": [0, 0, 1], "bounding_box": [20, 20, 0, 28, 28, 10], "body_id": "body_plate"},
            {"id": "face_hole_2", "type": "face", "surface_type": "cylinder", "radius": 4.0, "axis": [0, 0, 1], "bounding_box": [72, 20, 0, 80, 28, 10], "body_id": "body_plate"},
            # 2 bosses: each its own D9 body  outer cylinder r=4.5, body cross ~ 9 (= 2r)
            {"id": "body_boss_1", "type": "solid", "bounding_box": [30, 60, 10, 39, 69, 40], "volume": 1900.0},
            {"id": "face_boss_1", "type": "face", "surface_type": "cylinder", "radius": 4.5, "axis": [0, 0, 1], "bounding_box": [30, 60, 10, 39, 69, 40], "body_id": "body_boss_1"},
            {"id": "body_boss_2", "type": "solid", "bounding_box": [60, 60, 10, 69, 69, 40], "volume": 1900.0},
            {"id": "face_boss_2", "type": "face", "surface_type": "cylinder", "radius": 4.5, "axis": [0, 0, 1], "bounding_box": [60, 60, 10, 69, 69, 40], "body_id": "body_boss_2"},
        ]
    }
    fg = _topology_to_feature_graph(topo, model_kind="mechanical")
    boss_faces = {"face_boss_1", "face_boss_2"}

    # A boss outer cylinder must never be grouped as a hole/bore.
    for feat in fg["features"]:
        if feat["type"] in {"mounting_hole", "mounting_hole_pattern", "bore"}:
            assert not (set(feat.get("geometry_refs", {}).get("faces", [])) & boss_faces), feat

    # The genuine plate holes are still recognized.
    hole_faces: set[str] = set()
    for feat in fg["features"]:
        if feat["type"] in {"mounting_hole", "mounting_hole_pattern"}:
            hole_faces |= set(feat.get("geometry_refs", {}).get("faces", []))
    assert {"face_hole_1", "face_hole_2"} <= hole_faces


def test_tapped_hole_surfaces_thread_and_critique_skips_standard_drill_advice() -> None:
    """A blind tap-drill hole (D6.8 = M8) must surface as a `thread` feature at runtime
    so cad.critique recognizes it as tapped and does NOT advise rounding it to a standard
    drill  which would destroy the thread. Dogfood finding (runtime under-surfaced #297
    thread recognition, defeating the #323 thread-aware critique)."""
    from app.cad_generation import _topology_to_feature_graph
    from aieng.converters.critique_engine import critique_geometry

    topo = {
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 80, 80, 20], "volume": 120000.0},
            {"id": "face_base", "type": "face", "surface_type": "plane", "area": 6400.0,
             "normal": [0, 0, -1], "bounding_box": [0, 0, 0, 80, 80, 0]},
            # 2 blind tap-drill holes D6.8 (M8), cross-section ~ [6.8, 6.8] (= diameter)
            {"id": "face_tap_1", "type": "face", "surface_type": "cylinder", "radius": 3.4, "axis": [0, 0, 1], "bounding_box": [16.6, 36.6, 6.0, 23.4, 43.4, 20.0]},
            {"id": "face_tap_2", "type": "face", "surface_type": "cylinder", "radius": 3.4, "axis": [0, 0, 1], "bounding_box": [56.6, 36.6, 6.0, 63.4, 43.4, 20.0]},
        ]
    }
    fg = _topology_to_feature_graph(topo, model_kind="mechanical")

    threads = [f for f in fg["features"] if f["type"] == "thread"]
    assert threads, "tapped D6.8 holes should surface as thread features"
    thread_faces = {ref for f in threads for ref in f["geometry_refs"]["faces"]}
    assert {"face_tap_1", "face_tap_2"} & thread_faces

    crit = critique_geometry(topo, fg, mode="engineering", process="cnc")
    std_hole = [f for f in crit["findings"] if f["rule"] == "standard_hole_size"]
    assert not any("6.8" in f["observation"] for f in std_hole), std_hole


def test_label_heuristic_does_not_classify_machined_feature_as_standard_part() -> None:
    """A machined feature whose name references a standard part ('bearing_boss',
    'bearing_seat') HOLDS a standard part  it is not itself off-the-shelf, and its
    designation must not be scraped from unrelated source text. Dogfood: bearing_boss
    became a phantom 'bearing M8' in the BOM (M8 leaked from a tap-drill comment)."""
    from app.cad_generation import _standard_part_metadata_for_body

    src = "BORE = 35\nCAP_TAP_DRILL = 6.8  # M8 tap drill\n"
    assert _standard_part_metadata_for_body({"name": "bearing_boss"}, src) is None
    assert _standard_part_metadata_for_body({"name": "bearing_seat_R"}, src) is None
    assert _standard_part_metadata_for_body({"name": "gear_housing"}, src) is None

    # A genuinely-labeled standard part is still recognized; designation from the NAME.
    bolt = _standard_part_metadata_for_body({"name": "mounting_bolt_M6"}, src)
    assert bolt and bolt["canonical_type"] == "bolt"
    assert bolt.get("designation") == "M6"

    # Designation is not scraped from source for a name that has none.
    plain = _standard_part_metadata_for_body({"name": "shoulder_bolt"}, src)
    assert plain and plain["canonical_type"] == "bolt"
    assert plain.get("designation") in (None, "")


def test_feature_graph_surfaces_standard_parts_with_provenance() -> None:
    from app.cad_generation import _named_parts_from_feature_graph, _topology_to_feature_graph

    topo = {
        "entities": [
            {
                "id": "body_001",
                "type": "solid",
                "name": "mounting_bolt_M6",
                "bounding_box": [-3, -3, 0, 3, 3, 12],
                "standard_part": True,
                "source_library": "bd_warehouse",
                "source_module": "bd_warehouse.fastener",
                "source_class": "SocketHeadCapScrew",
                "canonical_type": "screw",
                "designation": "M6-1",
                "object_label": "mounting_bolt_M6",
                "detection_method": "bd_warehouse_type",
                "confidence": "high",
            },
            {
                "id": "face_001",
                "type": "face",
                "surface_type": "cylinder",
                "radius": 3.0,
                "body_id": "body_001",
            },
        ]
    }

    fg = _topology_to_feature_graph(topo)

    standard = [f for f in fg["features"] if f["type"] == "standard_part"]
    assert len(standard) == 1
    screw = standard[0]
    assert screw["name"] == "mounting_bolt_M6"
    assert screw["standard_part"] is True
    assert screw["source_library"] == "bd_warehouse"
    assert screw["canonical_type"] == "screw"
    assert screw["designation"] == "M6-1"
    assert screw["recognition"] == {"method": "bd_warehouse_type", "confidence": "high"}
    assert screw["geometry_refs"] == {"body": "body_001", "faces": ["face_001"]}
    assert _named_parts_from_feature_graph(fg) == ["mounting_bolt_M6"]
    assert fg["metadata"]["standard_parts"]["count"] == 1
    assert fg["metadata"]["standard_parts"]["by_canonical_type"] == {"screw": 1}


def test_feature_graph_unnamed_solid_has_no_named_part() -> None:
    from app.cad_generation import _topology_to_feature_graph

    topo = {"entities": [{"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 10, 10, 10]}]}
    fg = _topology_to_feature_graph(topo)
    assert [f for f in fg["features"] if f["type"] == "named_part"] == []


def test_feature_graph_detects_hollow_body_candidate() -> None:
    from app.cad_generation import _slim_feature_graph_for_response, _topology_to_feature_graph

    topo = {
        "entities": [
            {
                "id": "body_001",
                "type": "solid",
                "name": "housing_shell",
                "bounding_box": [0, 0, 0, 100, 80, 60],
                "volume": 42000.0,
            },
            *[
                {
                    "id": f"face_{idx:03d}",
                    "type": "face",
                    "surface_type": "plane",
                    "body_id": "body_001",
                    "area": 100.0,
                }
                for idx in range(1, 9)
            ],
        ]
    }

    fg = _topology_to_feature_graph(topo, source_code="body = housing(100, 80, 60, wall=4)", model_kind="mechanical")
    hollow = [f for f in fg["features"] if f["type"] == "hollow_body"]

    assert len(hollow) == 1
    assert hollow[0]["intent"]["role"] == "shell"
    assert hollow[0]["parameters"]["bbox_fill_ratio"] < 0.1
    assert hollow[0]["recognition"]["method"] == "bbox_volume_fill_ratio"
    assert hollow[0]["recognition"]["confidence"] == "high"
    slim = _slim_feature_graph_for_response(fg)
    slim_hollow = next(f for f in slim["features"] if f["type"] == "hollow_body")
    assert slim_hollow["geometry_refs"]["body"] == "body_001"
    assert slim_hollow["geometry_refs"]["face_count"] == 8


def test_feature_graph_does_not_mark_solid_block_as_hollow_body() -> None:
    from app.cad_generation import _topology_to_feature_graph

    topo = {
        "entities": [
            {
                "id": "body_001",
                "type": "solid",
                "name": "solid_block",
                "bounding_box": [0, 0, 0, 10, 10, 10],
                "volume": 1000.0,
            },
            *[
                {"id": f"face_{idx:03d}", "type": "face", "surface_type": "plane", "body_id": "body_001"}
                for idx in range(1, 7)
            ],
        ]
    }

    fg = _topology_to_feature_graph(topo, model_kind="mechanical")

    assert [f for f in fg["features"] if f["type"] == "hollow_body"] == []


def test_feature_graph_two_hole_groups() -> None:
    from app.cad_generation import _topology_to_feature_graph

    topo = {
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 100, 100, 20]},
            {"id": "f1", "type": "face", "surface_type": "cylinder", "radius": 4.0, "area": 251.3, "center": [10, 10, 10]},
            {"id": "f2", "type": "face", "surface_type": "cylinder", "radius": 4.0, "area": 251.3, "center": [90, 10, 10]},
            {"id": "f3", "type": "face", "surface_type": "cylinder", "radius": 8.0, "area": 502.6, "center": [50, 50, 10]},
            {"id": "f4", "type": "face", "surface_type": "cylinder", "radius": 8.0, "area": 502.6, "center": [50, 80, 10]},
        ]
    }
    fg = _topology_to_feature_graph(topo)
    types = [f["type"] for f in fg["features"]]
    # Both groups have 2 cylinders -> both become "mounting_hole"
    assert types.count("mounting_hole") == 2


# -- Build123dBackend.can_generate ---------------------------------------------

def test_build123d_backend_can_generate_true() -> None:
    from app.cad_generation import Build123dBackend

    backend = Build123dBackend(MagicMock())
    fake_module = MagicMock()
    with patch.dict("sys.modules", {"build123d": fake_module}):
        assert backend.can_generate() is True


def test_build123d_backend_cannot_generate_without_build123d() -> None:
    from app.cad_generation import Build123dBackend

    backend = Build123dBackend(MagicMock())
    with patch.dict("sys.modules", {"build123d": None}):
        assert backend.can_generate() is False


def test_build123d_backend_checks_without_loading_the_library() -> None:
    from app.cad_generation import Build123dBackend

    found = importlib.util.find_spec("build123d") is not None
    with patch.dict("sys.modules"):
        sys.modules.pop("build123d", None)
        assert Build123dBackend(MagicMock()).can_generate() is found
        assert "build123d" not in sys.modules


# -- _execute_build123d_code ---------------------------------------------------

def test_execute_build123d_code_success(tmp_path: Path) -> None:
    from app.cad_generation import _execute_build123d_code

    fake_step = b"ISO-10303-21;"
    fake_stl = b"solid result\nendsolid result"
    fake_glb = b"glTF\x02\x00\x00\x00"
    fake_topo = json.dumps(_SAMPLE_TOPOLOGY)

    def _fake_run(cmd, **kwargs):
        result_mock = MagicMock()
        result_mock.returncode = 0
        result_mock.stderr = ""
        out_step = Path(cmd[2])
        out_topo = Path(cmd[3])
        out_stl = Path(cmd[4])
        out_glb = Path(cmd[5])
        out_step.write_bytes(fake_step)
        out_topo.write_text(fake_topo, encoding="utf-8")
        out_stl.write_bytes(fake_stl)
        out_glb.write_bytes(fake_glb)
        return result_mock

    with patch("app.cad_generation.run_limited", side_effect=_fake_run):
        step_bytes, stl_bytes, glb_bytes, topo, _mesh_meta = _execute_build123d_code("result = Box(10, 10, 10)")

    assert step_bytes == fake_step
    assert stl_bytes == fake_stl
    assert glb_bytes == fake_glb
    assert topo["format_version"] == "0.1"


@pytest.mark.parametrize(("comparison", "warn"), [
    ("probe = Box(20, 20, 20) - result", True),
    ("probe = result & Box(20, 20, 20)\nresult = Box(5, 5, 5)", False),
    ("probe = result & Box(1, 1, 1)\nassert not result.is_valid\nbuilder.UpdateVertex(vertex, 0.002)", False),
])
def test_boolean_validity_change(comparison: str, warn: bool) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import _add_build_notes, _execute_build123d_code

    # Offset a vertex without widening its tolerance. A Boolean with an
    # enclosing box raises the tolerance, but one with an inner box doesn't.
    code = """
from OCP.BRep import BRep_Builder, BRep_Tool
result = Box(10, 10, 10)
vertex = result.vertices()[0].wrapped
point = BRep_Tool.Pnt_s(vertex)
point.SetX(point.X() + 0.001)
builder = BRep_Builder()
builder.UpdateVertex(vertex, point, 1e-7)
assert not result.is_valid
""" + comparison + "\nassert result.is_valid"
    *_, meta = _execute_build123d_code(code)
    assert "invalid_solid" not in meta
    response = {}
    _add_build_notes(response, meta)
    assert ("before a Boolean operation" in " ".join(response.get("warnings", []))) is warn


def test_execute_build123d_code_failure() -> None:
    from app.cad_generation import _execute_build123d_code

    fail_mock = MagicMock()
    fail_mock.returncode = 1
    fail_mock.stderr = "NameError: name 'result' is not defined"

    with patch("app.cad_generation.run_limited", return_value=fail_mock):
        with pytest.raises(RuntimeError, match="build123d execution failed"):
            _execute_build123d_code("Box(10, 10, 10)  # missing result =")


# -- CAD execution resource limits + timeout failure mode (#182) ----------------

def test_resource_limits_from_env_defaults(monkeypatch) -> None:
    from app.cad_generation import (
        _CAD_DEFAULT_MAX_FILE_MB,
        _CAD_DEFAULT_MAX_MEMORY_MB,
        _resource_limits_from_env,
    )

    for var in ("AIENG_CAD_MAX_MEMORY_MB", "AIENG_CAD_MAX_CPU_SECONDS", "AIENG_CAD_MAX_FILE_MB"):
        monkeypatch.delenv(var, raising=False)

    limits = _resource_limits_from_env(timeout=60)
    assert limits.max_memory_mb == _CAD_DEFAULT_MAX_MEMORY_MB
    assert limits.max_file_mb == _CAD_DEFAULT_MAX_FILE_MB
    # CPU default sits above the wall-clock timeout so wall-clock fires first,
    # with the CPU cap as a hard backstop for pure-CPU spins.
    assert limits.max_cpu_seconds > 60


def test_resource_limits_from_env_overrides(monkeypatch) -> None:
    from app.cad_generation import _resource_limits_from_env

    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "1024")
    monkeypatch.setenv("AIENG_CAD_MAX_CPU_SECONDS", "5")
    monkeypatch.setenv("AIENG_CAD_MAX_FILE_MB", "64")
    limits = _resource_limits_from_env(timeout=60)
    assert limits.max_memory_mb == 1024
    assert limits.max_cpu_seconds == 5
    assert limits.max_file_mb == 64


def test_resource_limits_from_env_disable(monkeypatch) -> None:
    from app.cad_generation import _resource_limits_from_env

    # 0 / negative / garbage disables that particular cap (treated as unlimited).
    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "0")
    monkeypatch.setenv("AIENG_CAD_MAX_CPU_SECONDS", "-1")
    monkeypatch.setenv("AIENG_CAD_MAX_FILE_MB", "not-a-number")
    limits = _resource_limits_from_env(timeout=60)
    assert limits.max_memory_mb == 0
    assert limits.max_cpu_seconds == 0
    # Garbage falls back to the default rather than disabling.
    assert limits.max_file_mb > 0


def test_resource_limit_preamble_contains_setrlimit() -> None:
    from app.cad_generation import CadResourceLimits, _build_resource_limit_preamble

    preamble = _build_resource_limit_preamble(
        CadResourceLimits(max_memory_mb=2048, max_cpu_seconds=90, max_file_mb=256)
    )
    assert "RLIMIT_AS" in preamble
    assert "RLIMIT_CPU" in preamble
    assert "RLIMIT_FSIZE" in preamble
    # Must degrade gracefully where the resource module is unavailable (Windows).
    assert "import resource" in preamble
    # The configured caps are baked into the child preamble.
    assert "2048" in preamble and "90" in preamble and "256" in preamble


def test_resource_limit_preamble_injected_into_runner(monkeypatch) -> None:
    """The runner script handed to the subprocess must carry the rlimit preamble."""
    from app.cad_generation import _execute_build123d_code

    captured: dict = {}

    def _fake_run(cmd, **kwargs):
        # cmd[1] is the runner script path written to the temp dir.
        captured["runner"] = Path(cmd[1]).read_text(encoding="utf-8")
        result_mock = MagicMock()
        result_mock.returncode = 0
        result_mock.stderr = ""
        Path(cmd[2]).write_bytes(b"ISO-10303-21;")
        Path(cmd[3]).write_text(json.dumps(_SAMPLE_TOPOLOGY), encoding="utf-8")
        Path(cmd[4]).write_bytes(b"solid result\nendsolid result")
        Path(cmd[5]).write_bytes(b"glTF")
        return result_mock

    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "777")
    with patch("app.cad_generation.run_limited", side_effect=_fake_run):
        _execute_build123d_code("result = Box(10, 10, 10)", timeout=60)

    runner = captured["runner"]
    assert "setrlimit" in runner
    assert "777" in runner  # configured memory cap baked into the child
    # Preamble must precede the build123d import so limits apply before heavy allocs.
    assert runner.index("setrlimit") < runner.index("import build123d")


def test_execute_build123d_code_timeout() -> None:
    """A subprocess timeout surfaces as a clean RuntimeError, not a raw TimeoutExpired."""
    from app.cad_generation import _execute_build123d_code

    def _raise_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 60))

    with patch("app.cad_generation.run_limited", side_effect=_raise_timeout):
        with pytest.raises(RuntimeError, match="timed out"):
            _execute_build123d_code("result = Box(10, 10, 10)", timeout=3)


@pytest.mark.skipif(
    importlib.util.find_spec("resource") is None,
    reason="POSIX resource limits unavailable (e.g. Windows); wall-clock timeout is the guard there",
)
def test_cpu_resource_limit_enforced(monkeypatch) -> None:
    """On POSIX, a CPU-time cap kills a pure-CPU runaway before the wall clock."""
    from app.cad_generation import _execute_build123d_code

    # Cap CPU at 2s; keep the wall-clock timeout high so we prove the *CPU* cap
    # (not the wall clock) terminates the runaway.
    monkeypatch.setenv("AIENG_CAD_MAX_CPU_SECONDS", "2")
    runaway = "x = 0\nwhile True:\n    x += 1\nresult = Box(1, 1, 1)"
    with pytest.raises(RuntimeError):
        _execute_build123d_code(runaway, timeout=120)


def test_execute_build123d_code_with_bd_warehouse_fastener() -> None:
    """#3: bd_warehouse standard-parts modules are pre-bound in the runner
    namespace, so agent code can produce spec-compliant ISO/DIN/ANSI parts
    (a real M6 socket-head cap screw) instead of approximating with primitives.
    Runs the real subprocess; skipped when build123d/bd_warehouse are absent."""
    pytest.importorskip("build123d")
    pytest.importorskip("bd_warehouse")
    from app.cad_generation import _execute_build123d_code, _topology_to_feature_graph

    code = (
        "screw = fastener.SocketHeadCapScrew('M6-1', length=12, simple=True)\n"
        "screw.label = 'mounting_bolt_M6'\n"
        "result = screw\n"
    )
    step_bytes, stl_bytes, _glb_bytes, topo, _mesh_meta = _execute_build123d_code(code)
    assert step_bytes[:13] == b"ISO-10303-21;"
    assert stl_bytes
    assert isinstance(topo, dict) and topo.get("entities")
    screw_body = next(
        entity for entity in topo["entities"]
        if entity.get("type") == "solid" and entity.get("name") == "mounting_bolt_M6"
    )
    assert screw_body["standard_part"] is True
    assert screw_body["source_library"] == "bd_warehouse"
    assert screw_body["source_module"] == "bd_warehouse.fastener"
    assert screw_body["source_class"] == "SocketHeadCapScrew"
    assert screw_body["canonical_type"] == "screw"
    assert screw_body["designation"] == "M6-1"

    fg = _topology_to_feature_graph(topo, source_code=code)
    standard = next(f for f in fg["features"] if f["type"] == "standard_part")
    assert standard["name"] == "mounting_bolt_M6"
    assert standard["source_library"] == "bd_warehouse"
    assert standard["canonical_type"] == "screw"


def test_execute_build123d_bd_warehouse_clearance_hole_bolt_pattern() -> None:
    """#35/#147: a bd_warehouse-driven 4x M6 ClearanceHole bolt pattern builds cleanly
    and the four screws carry standard_part ISO semantics and correct BOM count.

    Regression for the documented-but-broken `ClearanceHole(fastener="M6", ...)`
    pattern: ClearanceHole takes a Fastener OBJECT (not a size string) and a
    `fit` of Close/Normal/Loose. This is the corrected pattern now in SKILL.md."""
    pytest.importorskip("build123d")
    pytest.importorskip("bd_warehouse")
    from app.cad_generation import _execute_build123d_code, _topology_to_feature_graph

    positions = [(30, 20, 8), (-30, 20, 8), (30, -20, 8), (-30, -20, 8)]
    code = (
        "with BuildPart() as bp:\n"
        "    Box(80, 60, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "    screw = fastener.SocketHeadCapScrew(size='M6-1', length=16, simple=True)\n"
        f"    with Locations{tuple(positions)}:\n"
        "        fastener.ClearanceHole(fastener=screw, fit='Normal')\n"
        "    plate = bp.part\n"
        "plate.label = 'base_plate'\n"
        "screws = []\n"
        f"for pos in {positions}:\n"
        "    s = Pos(*pos) * fastener.SocketHeadCapScrew(size='M6-1', length=16, simple=True)\n"
        "    s.label = 'mounting_bolt_M6'\n"
        "    screws.append(s)\n"
        "result = Compound(children=[plate] + screws)\n"
    )
    step_bytes, stl_bytes, _glb_bytes, topo, _mesh_meta = _execute_build123d_code(code)
    # the build succeeds (this is the core #35 regression  no AttributeError)
    assert step_bytes[:13] == b"ISO-10303-21;"
    assert stl_bytes
    assert isinstance(topo, dict) and topo.get("entities")

    # four screws are recognised as standard_part features
    fg = _topology_to_feature_graph(topo, source_code=code)
    standards = [
        f for f in fg["features"]
        if f["type"] == "standard_part" and f.get("canonical_type") == "screw"
    ]
    assert len(standards) == 4, "bd_warehouse bolt pattern should yield four standard_part screws"
    for standard in standards:
        assert standard["source_library"] == "bd_warehouse"
        assert standard["designation"] == "M6-1"

    # BOM metadata reflects the count
    assert "metadata" in fg
    assert "standard_parts" in fg["metadata"]
    sp_summary = fg["metadata"]["standard_parts"]
    assert sp_summary["count"] == 4
    assert sp_summary["by_canonical_type"].get("screw") == 4


def test_execute_build123d_freeform_faces_get_rich_surface_metadata() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import _execute_build123d_code

    code = """
body = lofted_stack([(0, 20, 10), (15, 26, 14), (30, 12, 8)], label="shell")
result = body
"""
    _step, _stl, _glb, topo, _mesh_meta = _execute_build123d_code(code, timeout=60)
    freeform_faces = [
        entity for entity in topo.get("entities", [])
        if entity.get("type") == "face" and entity.get("freeform") is True
    ]
    assert freeform_faces
    assert any(face.get("surface_type") in {"bspline", "bezier", "freeform"} for face in freeform_faces)
    assert any("uv_bounds" in face or "proxy_normal" in face for face in freeform_faces)


# -- thumbnail rendering -------------------------------------------------------

def test_render_mesh_thumbnail_returns_png_base64() -> None:
    """A valid ASCII STL renders to a base64-encoded PNG (headless, no GL)."""
    import base64

    from app.cad_generation import render_mesh_thumbnail

    # Minimal single-triangle ASCII STL.
    stl = (
        b"solid t\n"
        b"facet normal 0 0 1\n outer loop\n"
        b"  vertex 0 0 0\n  vertex 10 0 0\n  vertex 0 10 0\n"
        b" endloop\nendfacet\n"
        b"endsolid t\n"
    )
    out = render_mesh_thumbnail(stl)
    assert out is not None
    raw = base64.b64decode(out)
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"


def test_render_mesh_thumbnail_draws_near_faces_over_far_ones_in_every_view() -> None:
    """The full renderer, not its basic fallback: colours, depth order, four tiles."""
    import base64
    import io

    import numpy as np

    pytest.importorskip("matplotlib")  # brings Pillow
    from PIL import Image

    from app import cad_generation

    # Two parallel squares facing +Z: red at z=0 and, above it, green at z=10.
    facets = [
        ((0, 0, z), (10, corner, z), (10 - corner, 10, z)) for z in (0, 10) for corner in (0, 10)
    ]
    stl = "solid t\n" + "".join(
        "facet normal 0 0 1\nouter loop\n"
        + "".join("vertex %g %g %g\n" % point for point in facet) + "endloop\nendfacet\n"
        for facet in facets
    ) + "endsolid t\n"
    colors = np.array([[1, 0, 0], [1, 0, 0], [0, 1, 0], [0, 1, 0]], dtype=float)
    with patch.object(cad_generation, "_render_mesh_thumbnail_basic", side_effect=AssertionError("fell back")):
        png = cad_generation.render_mesh_thumbnail(stl.encode(), face_colors=colors)
    image = np.asarray(Image.open(io.BytesIO(base64.b64decode(png))).convert("RGB")).astype(int)
    half = image.shape[0] // 2
    # _REVIEW_VIEWS order: front, side / top, iso.
    top = image[half:, :half]
    iso = image[half:, half:]
    green = lambda tile: int(((tile[..., 1] > 120) & (tile[..., 0] < 60)).sum())
    red = lambda tile: int(((tile[..., 0] > 120) & (tile[..., 1] < 60)).sum())
    assert green(top) > 2000 and red(top) < 0.2 * green(top)  # perspective may leave a red rim
    assert green(iso) > 2000 and red(iso) > 200


def test_binary_and_ascii_stl_read_alike_and_a_cut_file_is_refused() -> None:
    import struct

    import numpy as np

    from app.cad_generation import _load_stl_triangles

    # A right triangle facing +Y, and one with no area, which has no normal.
    facets = [[(0, 0, 0), (0, 0, 2.5), (4, 0, 0)], [(1, 1, 1)] * 3]
    ascii_stl = "solid t\n" + "".join(
        "facet normal 0 0 0\nouter loop\n"
        + "".join("vertex %g %g %g\n" % point for point in facet) + "endloop\nendfacet\n"
        for facet in facets
    ) + "endsolid t\n"
    # Some exporters start the binary header with "solid" too.
    binary = b"solid".ljust(80, b" ") + struct.pack("<I", 2) + b"".join(
        struct.pack("<12fH", 0, 0, 0, *(value for point in facet for value in point), 0) for facet in facets
    )

    for stl in (ascii_stl.encode(), binary):
        triangles, normals = _load_stl_triangles(stl)
        np.testing.assert_array_equal(triangles, facets)
        np.testing.assert_array_equal(normals, [[0, 1, 0], [0, 0, 0]])
    assert _load_stl_triangles(binary[:-1]) == (None, None)


def test_render_mesh_thumbnail_empty_bytes_returns_none() -> None:
    from app.cad_generation import render_mesh_thumbnail

    assert render_mesh_thumbnail(b"") is None


# -- named parts + append mode (real build123d) --------------------------------

def test_execute_build123d_captures_part_labels(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "named")
    code = (
        "from build123d import *\n"
        "body = Box(40, 40, 10); body.label = 'fuselage'\n"
        "fl = Cylinder(3, 30); fl.label = 'motor_pod_FL'\n"
        "result = Compound(children=[body, fl])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    named = [f for f in out["feature_graph"]["features"] if f["type"] == "named_part"]
    assert sorted(f["name"] for f in named) == ["fuselage", "motor_pod_FL"]


def test_execute_build123d_preserves_labels_with_positional_compound_list(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "named-positional-compound")
    code = (
        "from build123d import *\n"
        "body = Box(40, 40, 10); body.label = 'base_plate'\n"
        "dome = Sphere(8); dome.label = 'dome_head'\n"
        "result = Compound([body, dome])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    assert out["named_parts"] == ["base_plate", "dome_head"]
    named = [f for f in out["feature_graph"]["features"] if f["type"] == "named_part"]
    assert sorted(f["name"] for f in named) == ["base_plate", "dome_head"]


def test_execute_build123d_preserves_parent_assembly_and_child_labels(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "named-parent-compound")
    code = (
        "from build123d import *\n"
        "body = Box(40, 30, 10); body.label = 'drone_body'\n"
        "arm_l = Box(50, 5, 5).moved(Location((-45, 0, 0))); arm_l.label = 'arm_L'\n"
        "arm_r = Box(50, 5, 5).moved(Location((45, 0, 0))); arm_r.label = 'arm_R'\n"
        "result = Compound(children=[body, arm_l, arm_r])\n"
        "result.label = 'drone_assembly'\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    assert out["named_parts"] == ["drone_assembly", "drone_body", "arm_L", "arm_R"]

    topo = _load_topology_map(settings, pid)
    solids = [e for e in topo["entities"] if e.get("type") == "solid"]
    assert [s.get("name") for s in solids] == ["drone_assembly", "drone_body", "arm_L", "arm_R"]
    assert solids[0].get("assembly") is True
    assert not any(e.get("type") == "face" and e.get("body_id") == solids[0]["id"] for e in topo["entities"])
    named = [f for f in out["feature_graph"]["features"] if f["type"] == "named_part"]
    assert [f["name"] for f in named] == ["drone_assembly", "drone_body", "arm_L", "arm_R"]


def test_execute_build123d_single_labeled_body_regression(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "single-label")
    code = (
        "from build123d import *\n"
        "result = Box(10, 10, 10)\n"
        "result.label = 'single_body'\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    assert out["named_parts"] == ["single_body"]
    topo = _load_topology_map(settings, pid)
    solids = [e for e in topo["entities"] if e.get("type") == "solid"]
    assert [s.get("name") for s in solids] == ["single_body"]
    assert solids[0].get("assembly") is not True


def test_execute_build123d_append_preserves_prior_parts(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "append")
    base = (
        "from build123d import *\n"
        "body = Box(40, 40, 10); body.label = 'fuselage'\n"
        "result = Compound(children=[body])\n"
    )
    assert execute_build123d_code(settings, pid, {"code": base, "thumbnail": False})["status"] == "ok"

    add = (
        "from build123d import *\n"
        "arm = Cylinder(3, 30); arm.label = 'motor_pod_FL'\n"
        "result = Compound(children=[previous_result, arm])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": add, "mode": "append", "thumbnail": False})
    assert out["status"] == "ok"
    named = {f["name"] for f in out["feature_graph"]["features"] if f["type"] == "named_part"}
    assert named == {"fuselage", "motor_pod_FL"}
    # response summary fields: append consumed the base and added only the new part
    assert out["mode"] == "append"
    assert out["used_base"] is True
    assert out["named_parts"] == ["fuselage", "motor_pod_FL"]
    assert out["parts_added"] == ["motor_pod_FL"]
    # #216 follow-up: an append carries a manufacturability critique_diff vs the
    # prior model (the two parts are close, so no new violation is introduced).
    assert "critique_diff" in out
    assert out["critique_diff"]["verdict"] in ("clean", "improved", "warn", "fail", "skipped")
    assert out["critique_diff"]["delta"]["high"] <= 0


def test_execute_build123d_boolean_preserves_part_labels_and_colors(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "boolean-labels")
    code = (
        "from build123d import *\n"
        "a = Box(10, 10, 10); a.label = 'part_a'; a.color = Color(1, 0, 0)\n"
        "b = Box(10, 10, 10).moved(Location((20, 0, 0))); b.label = 'part_b'; b.color = Color(0, 1, 0)\n"
        "result = a + b\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    assert sorted(out["named_parts"]) == ["part_a", "part_b"]
    assert out["mesh_meta"] is not None
    body_colors = {b["name"]: b["color"] for b in out["mesh_meta"]["bodies"] if b["name"]}
    assert body_colors.get("part_a") == [1.0, 0.0, 0.0]
    assert body_colors.get("part_b") == [0.0, 1.0, 0.0]


def test_extract_source_label_map_parses_semicolon_assignments() -> None:
    from app.cad_generation import _extract_source_label_map

    code = (
        "from build123d import *\n"
        "body = Box(10, 10, 10); body.label = 'housing'; body.color = Color(0.2, 0.4, 0.6)\n"
        "pin = Cylinder(1, 5); pin.color = [0.7, 0.8, 0.9]\n"
    )

    hints = _extract_source_label_map(code)
    assert hints["body"]["label"] == "housing"
    assert hints["body"]["color"] == [0.2, 0.4, 0.6]
    assert hints["pin"]["color"] == [0.7, 0.8, 0.9]


def test_execute_build123d_recovers_label_after_variable_boolean_overwrite(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "overwrite-label")
    code = (
        "from build123d import *\n"
        "body = Box(20, 20, 20); body.label = 'housing'; body.color = Color(0.2, 0.4, 0.6)\n"
        "cutter = Cylinder(3, 30)\n"
        "body = body - cutter\n"
        "result = body\n"
    )

    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})

    assert out["status"] == "ok"
    assert out["named_parts"] == ["housing"]
    body = next((b for b in out["mesh_meta"]["bodies"] if b["name"] == "housing"), None)
    assert body is not None
    assert body["color"] == pytest.approx([0.2, 0.4, 0.6])


def test_execute_build123d_subtraction_preserves_part_label_and_color(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "subtraction-labels")
    code = (
        "from build123d import *\n"
        "block = Box(20, 20, 20); block.label = 'block'; block.color = Color(1, 0, 0)\n"
        "cutter = Box(5, 5, 30); cutter.label = 'cutter'; cutter.color = Color(0, 1, 0)\n"
        "result = block - cutter\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    assert out["named_parts"] == ["block"]
    body = next((b for b in out["mesh_meta"]["bodies"] if b["name"] == "block"), None)
    assert body is not None
    assert body["color"] == [1.0, 0.0, 0.0]


def test_execute_build123d_append_three_times_preserves_parts(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "append-three")
    base = (
        "from build123d import *\n"
        "body = Box(40, 40, 10); body.label = 'fuselage'; body.color = Color(1, 0, 0)\n"
        "result = Compound(children=[body])\n"
    )
    assert execute_build123d_code(settings, pid, {"code": base, "thumbnail": False})["status"] == "ok"

    additions = [
        ("motor_pod_FL", "Color(0, 1, 0)", "(-25, 0, 0)"),
        ("motor_pod_FR", "Color(0, 0, 1)", "(25, 0, 0)"),
    ]
    for label, color, pos in additions:
        add = (
            f"from build123d import *\n"
            f"arm = Cylinder(3, 30).moved(Location({pos})); arm.label = '{label}'; arm.color = {color}\n"
            f"result = Compound(children=[previous_result, arm])\n"
        )
        out = execute_build123d_code(settings, pid, {"code": add, "mode": "append", "thumbnail": False})
        assert out["status"] == "ok"

    assert sorted(out["named_parts"]) == ["fuselage", "motor_pod_FL", "motor_pod_FR"]
    assert out["mesh_meta"] is not None
    body_colors = {b["name"]: b["color"] for b in out["mesh_meta"]["bodies"] if b.get("name")}
    assert body_colors.get("fuselage") == [1.0, 0.0, 0.0]
    assert body_colors.get("motor_pod_FL") == [0.0, 1.0, 0.0]
    assert body_colors.get("motor_pod_FR") == [0.0, 0.0, 1.0]


def test_execute_build123d_replace_summary_fields(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "replace-summary")
    code = (
        "from build123d import *\n"
        "b = Box(40, 40, 10); b.label = 'fuselage'\n"
        "result = Compound(children=[b])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["mode"] == "replace"
    assert out["used_base"] is False
    # in a fresh replace, everything is newly added
    assert out["named_parts"] == ["fuselage"]
    assert out["parts_added"] == ["fuselage"]
    # replace has no "before" model to diff against -> no critique_diff
    assert "critique_diff" not in out


def test_execute_build123d_append_without_base_errors(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "no-base")
    out = execute_build123d_code(
        settings, pid,
        {"code": "from build123d import *\nresult = Box(1, 1, 1)", "mode": "append", "thumbnail": False},
    )
    assert out["status"] == "error"
    assert out["code"] == "append_without_base"


def test_read_cad_source_no_geometry_yet(tmp_path: Path) -> None:
    from app.cad_generation import read_cad_source

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "empty")
    out = read_cad_source(settings, pid)
    assert out["status"] == "ok"
    assert out["has_base"] is False
    assert out["source"] is None
    assert out["named_parts"] == []
    assert out["mode"] == "build123d"


def test_read_cad_source_after_build(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, read_cad_source

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "with-geo")
    code = (
        "from build123d import *\n"
        "b = Box(40, 40, 10); b.label = 'fuselage'\n"
        "result = Compound(children=[b])\n"
    )
    execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    out = read_cad_source(settings, pid)
    assert out["status"] == "ok"
    assert out["has_base"] is True
    assert "Box(40, 40, 10)" in out["source"]
    assert out["named_parts"] == ["fuselage"]


_FAKE_STEP = b"ISO-10303-21;"
_FAKE_STL = b"solid result\nendsolid result"
_FAKE_GLB = b"glTF\x02\x00\x00\x00"  # minimal GLB magic


def _fake_execute_ok(code, timeout=60):
    return _FAKE_STEP, _FAKE_STL, _FAKE_GLB, _SAMPLE_TOPOLOGY, None


def _attach_package(settings: Settings, project_id: str, members: dict[str, bytes]) -> Path:
    """Give a project a .aieng package: a library-built manifest plus these members."""
    from app.cad_generation import _new_package_manifest
    from app.main import project_dir, save_project
    from app.project_io import get_project

    project = get_project(settings, project_id)
    pkg_path = project_dir(settings, project_id) / "test.aieng"
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", _new_package_manifest(pkg_path))
        for name, data in members.items():
            zf.writestr(name, data)
    project["aieng_file"] = "test.aieng"
    save_project(settings, project)
    return pkg_path


@pytest.mark.parametrize("case", ["legacy", "custom", "redirect", "mismatched_hash", "tracked"])
def test_step_report_invalidation(tmp_path: Path, case: str) -> None:
    from app import aieng_bridge
    from app.cad_generation import _write_cad_artifacts
    from aieng.validate import validate_package

    root = _make_settings(tmp_path).aieng_root
    step = tmp_path / "vendor.step"
    step.write_bytes(_FAKE_STEP)
    pkg = tmp_path / "vendor.aieng"
    aieng_bridge.import_step_to_aieng(step, pkg, aieng_root=root)
    aieng_bridge.enrich_imported_package(pkg, aieng_root=root, topology_backend="mock")
    with zipfile.ZipFile(pkg) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    report = "validation/completeness_report.json"
    tracking = "state/generated_handoff_sha256.json"
    if case == "mismatched_hash":
        members[tracking] = b"{}"
    elif case != "tracked":
        del members[tracking]
        members["ai/summary.md"] += b"\nUser notes\n"
    if case == "custom":
        members[report] = members[report].replace(b"Geometry artifacts", b"Reviewed artifacts")
    elif case == "redirect":
        manifest = json.loads(members["manifest.json"])
        manifest["resources"]["validation"]["completeness_report"] = "validation/custom.json"
        members["manifest.json"] = json.dumps(manifest).encode()
        members["validation/custom.json"] = b"{}"
    members["simulation/cae_imports/source_solver_deck.inp"] = b"*STATIC\n"
    with zipfile.ZipFile(pkg, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)

    _, warnings = _write_cad_artifacts(
        pkg, _FAKE_STEP, _FAKE_STL, json.loads(members["geometry/topology_map.json"]),
        json.loads(members["graph/feature_graph.json"]), "", aieng_root=root,
    )
    with zipfile.ZipFile(pkg) as archive:
        validation = json.loads(archive.read("manifest.json"))["resources"]["validation"]
        if case == "tracked":
            assert not warnings
            assert "geometry/normalized.step" not in json.loads(archive.read(report))["source_artifacts"]
        else:
            assert any("outdated" in warning for warning in warnings)
            assert archive.read("ai/summary.md") == members["ai/summary.md"]
            if case == "legacy":
                assert report not in archive.namelist()
                assert "completeness_report" not in validation
                assert archive.read("validation/status.yaml") == members["validation/status.yaml"]
                assert validate_package(pkg).ok
            else:
                assert archive.read(report) == members[report]
                if case == "redirect":
                    assert validation["completeness_report"] == "validation/custom.json"


@pytest.mark.parametrize("custom", [False, True])
def test_imported_step_package_after_append_and_parameter_edit(tmp_path: Path, custom: bool) -> None:
    from app import snapshots
    bd = pytest.importorskip("build123d")
    from app.aieng_bridge import enrich_imported_package, import_step_to_aieng
    from app.cad_generation import edit_build123d_parameter, execute_build123d_code
    from app.cae_recipe import _generated_inputs
    from aieng.validate import validate_package

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "Imported")
    pkg = _attach_package(settings, pid, {})
    step = tmp_path / "vendor.step"
    bd.export_step(bd.Box(100, 40, 10), str(step))
    import_step_to_aieng(step, pkg, aieng_root=settings.aieng_root)
    enrich_imported_package(pkg, aieng_root=settings.aieng_root)
    with zipfile.ZipFile(pkg) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert "validation/completeness_report.json" in archive.namelist()
        notes = {}
        if custom:
            for name in ("README_FOR_AI.md", "ai/summary.md"):
                notes[name] = archive.read(name) + b"\nUser notes\n"
            notes["validation/status.yaml"] = archive.read("validation/status.yaml") + b"reviewer_override: hold\n"
    for name, content in notes.items():
        _replace_package_member(pkg, name, content)
    manifest["resources"]["task"]["notes"] = ["task/notes.txt", "graph/aag.json"]
    _replace_package_member(pkg, "task/notes.txt", b"Keep me")
    _replace_package_member(pkg, "manifest.json", json.dumps(manifest).encode())
    assert validate_package(pkg).ok

    def check_handoff(result, current_step):
        with zipfile.ZipFile(pkg) as archive:
            if custom:
                assert any("handoff" in w and "outdated" in w for w in result["warnings"])
                for name, content in notes.items():
                    assert archive.read(name) == content
            else:
                for name in ("README_FOR_AI.md", "ai/summary.md"):
                    assert f"Current STEP by workbench priority: `{current_step}`" in archive.read(name).decode()

    def check(length: int) -> None:
        report = validate_package(pkg)
        assert report.ok, report.render()
        with zipfile.ZipFile(pkg) as archive:
            current = json.loads(archive.read("manifest.json"))
            assert current["source_mode"] == "step"
            assert current["resources"]["geometry"]["source"] == "geometry/source.step"
            assert current["resources"]["task"]["notes"] == ["task/notes.txt"]
            assert archive.read("task/notes.txt") == b"Keep me"
            assert archive.read("geometry/source.step") == step.read_bytes()
            assert not set(archive.namelist()) & {"geometry/normalized.step", "graph/aag.json"}
            for path in ("validation/completeness_report.json", "validation/status.yaml"):
                assert (path in archive.namelist()) == (not custom or path in notes)
            features = json.loads(archive.read("graph/feature_graph.json"))["features"]
            assert next(f for f in features if f["type"] == "pocket")["geometry_refs"] == {}
            generated = tmp_path / "current.step"
            generated.write_bytes(archive.read("geometry/generated.step"))
            assert _generated_inputs(archive)[0] == generated.read_bytes()
        assert bd.import_step(generated).volume == pytest.approx(40000 - length * 10 * 4)

    built = execute_build123d_code(settings, pid, {
        "mode": "append", "thumbnail": False,
        "code": (
            "BODY_LENGTH = 20\n"
            "pocket_cut = Pos(0, 0, 3) * Box(BODY_LENGTH, 10, 4)\n"
            "result = previous_result - pocket_cut\n"
            "result.label = 'base_plate'\n"
        ),
    })
    assert built["status"] == "ok", built
    check_handoff(built, "geometry/generated.step")
    check(20)
    undone = snapshots.undo(settings, pid, {"expected_revision_id": "1"})
    assert undone["status"] == "ok", undone
    check_handoff(undone, "geometry/normalized.step")
    redone = snapshots.undo(settings, pid, {"expected_revision_id": undone["revision_id"], "redo": True})
    assert redone["status"] == "ok", redone
    check_handoff(redone, "geometry/generated.step")
    part = next(f for f in built["feature_graph"]["features"] if f["name"] == "base_plate")
    edited = edit_build123d_parameter(
        settings, pid, part["id"], "length_mm", 30, thumbnail=False, confirm_scope_risk=True,
    )
    assert edited["status"] == "ok", edited
    check_handoff(edited, "geometry/generated.step")
    check(30)

    # An undeclared normalized copy is ambiguous even if its bytes match.
    _replace_package_member(pkg, "geometry/normalized.step", step.read_bytes())
    with zipfile.ZipFile(pkg) as archive:
        with pytest.raises(ValueError, match="Ambiguous generated"):
            _generated_inputs(archive)
        legacy = json.loads(archive.read("manifest.json"))
    legacy["resources"]["geometry"]["normalized"] = "geometry/normalized.step"
    _replace_package_member(pkg, "manifest.json", json.dumps(legacy).encode())
    with zipfile.ZipFile(pkg) as archive:
        assert _generated_inputs(archive)[0] == archive.read("geometry/generated.step")
    _replace_package_member(pkg, "geometry/normalized.step", (tmp_path / "current.step").read_bytes())
    with zipfile.ZipFile(pkg) as archive, pytest.raises(ValueError, match="Ambiguous generated"):
        _generated_inputs(archive)


# -- cad-preview endpoint ------------------------------------------------------

def test_cad_preview_endpoint_prefers_glb(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings), raise_server_exceptions=True)
    project_id = _make_project(settings, "preview-test")
    _attach_package(settings, project_id, {"geometry/preview.stl": _FAKE_STL, "geometry/preview.glb": _FAKE_GLB})

    resp = client.get(f"/api/projects/{project_id}/cad-preview")
    assert resp.status_code == 200
    assert resp.content == _FAKE_GLB
    assert resp.headers["content-type"] == "model/gltf-binary"


def test_cad_preview_endpoint_falls_back_to_stl(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings), raise_server_exceptions=True)
    project_id = _make_project(settings, "preview-stl")
    _attach_package(settings, project_id, {"geometry/preview.stl": _FAKE_STL})

    resp = client.get(f"/api/projects/{project_id}/cad-preview")
    assert resp.status_code == 200
    assert resp.content == _FAKE_STL
    assert resp.headers["content-type"] == "model/stl"


def test_cad_preview_renders_import_without_publishing_or_using_stale_viewer(tmp_path: Path) -> None:
    bd = pytest.importorskip("build123d")
    trimesh = pytest.importorskip("trimesh")
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id = _make_project(settings, "restored-import")
    step = tmp_path / "box.step"
    bd.export_step(bd.Box(10, 20, 30), str(step))
    members = {"geometry/source.step": step.read_bytes(), "geometry/normalized.step": step.read_bytes()}
    package = _attach_package(settings, project_id, members)
    stale = package.parent / "viewer" / "model.stl"
    stale.write_bytes(_FAKE_STL)
    before = package.read_bytes()
    response = client.get(f"/api/projects/{project_id}/cad-preview")
    assert response.status_code == 200 and response.headers["content-type"] == "model/gltf-binary"
    mesh = tmp_path / "preview.glb"
    mesh.write_bytes(response.content)
    scene = trimesh.load_scene(mesh)
    # Y-up metres and one piece per face: the frame and split of an agent-built model.
    assert scene.extents == pytest.approx((0.010, 0.030, 0.020))
    assert len(scene.geometry) == 6
    assert stale.read_bytes() == _FAKE_STL and package.read_bytes() == before


@pytest.mark.parametrize("member", ["geometry/source.py", "geometry/generated.step"])
def test_cad_preview_never_renders_generated_models_base(tmp_path: Path, member: str) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id = _make_project(settings, "edited-import")
    _attach_package(settings, project_id, {
        "geometry/source.step": _FAKE_STEP, "geometry/normalized.step": _FAKE_STEP, member: b"not a preview",
    })
    with patch("app.services.platform_logic._step_to_stl_via_build123d") as render:
        assert client.get(f"/api/projects/{project_id}/cad-preview").status_code == 404
        render.assert_not_called()


def test_cad_preview_endpoint_404_without_package(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings), raise_server_exceptions=False)
    project_id = _make_project(settings, "no-pkg-preview")

    resp = client.get(f"/api/projects/{project_id}/cad-preview")
    assert resp.status_code == 404


# -- refine_cad_generation input checks (reached through MCP cad.refine) -------

def test_refine_cad_generation_requires_feedback(tmp_path: Path) -> None:
    from fastapi import HTTPException

    from app.cad_generation import refine_cad_generation

    settings = _make_settings(tmp_path)
    project_id = _make_project(settings, "refine-no-feedback")
    with pytest.raises(HTTPException) as exc:
        refine_cad_generation(settings, project_id, {})
    assert exc.value.status_code == 400
    assert "feedback" in exc.value.detail


def test_refine_cad_generation_needs_existing_source(tmp_path: Path) -> None:
    from fastapi import HTTPException

    from app.cad_generation import refine_cad_generation

    settings = _make_settings(tmp_path)
    project_id = _make_project(settings, "refine-no-source")
    _attach_package(settings, project_id, {})       # a package, but no geometry/source.py
    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        pytest.raises(HTTPException) as exc,
    ):
        refine_cad_generation(settings, project_id, {"feedback": "make it taller"})
    # 404 is also what an unresolvable package returns; the detail tells them apart.
    assert exc.value.status_code == 404
    assert "No CAD source code found" in exc.value.detail


def test_get_named_part_bbox_found_and_not_found(tmp_path: Path) -> None:
    from app import runtime as _rt
    from app.main import default_project, project_dir, save_project

    settings = _make_settings(tmp_path)
    create_app(settings)
    project = save_project(settings, default_project("bbox"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "bbox.aieng"
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr(
            "geometry/topology_map.json",
            json.dumps(
                {
                    "entities": [
                        {
                            "id": "body_001",
                            "type": "solid",
                            "name": "thigh_L",
                            "bounding_box": [-50, -18, -130, -10, 18, -40],
                        },
                        {
                            "id": "body_002",
                            "type": "solid",
                            "name": "torso",
                            "bounding_box": [-30, -20, -40, 30, 20, 40],
                        },
                    ]
                }
            ),
        )
    project["aieng_file"] = "bbox.aieng"
    save_project(settings, project)

    found = _rt.invoke_tool("cad.get_named_part_bbox", {"project_id": project_id, "part_name": "thigh_L"})
    assert found["status"] == "ok"
    assert found["bounding_box"] == [-50, -18, -130, -10, 18, -40]
    assert found["center"] == [-30.0, 0.0, -85.0]
    assert found["available_parts"] == ["thigh_L", "torso"]

    missing = _rt.invoke_tool("cad.get_named_part_bbox", {"project_id": project_id, "part_name": "thigh_R"})
    assert missing["status"] == "error"
    assert missing["message"] == "part 'thigh_R' not found"
    assert missing["available_parts"] == ["thigh_L", "torso"]
    assert missing["part_reference_hint"]["candidates"][0] == {
        "id": "body_001", "name": "thigh_L", "bounding_box_mm": found["bounding_box"],
    }
    by_id = _rt.invoke_tool("cad.get_named_part_bbox", {"project_id": project_id, "part_name": "body_001"})
    assert by_id == dict(found, part_name="body_001")


def test_bbox_bounded_candidates_and_full_exact_lookup(tmp_path: Path, monkeypatch) -> None:
    from app import cad_generation as cad, project_io

    package = tmp_path / "parts.aieng"
    monkeypatch.setattr(project_io, "get_project", lambda *_: {"aieng_file": package.name})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: package)
    box = [0, 0, 0, 1, 2, 3]
    solids = [dict(type="solid", id=f"s{i}", bounding_box=box) for i in range(30)]
    solids[0]["name"] = solids[-1]["name"] = "repeat"
    solids[-2]["name"] = "s1"
    solids[-3]["id"] = "s2"
    solids[3].update(name={"raw": "hidden"}, bounding_box=[False, 0, 0, 1, 2, 3])
    solids[4].update(name="hidden" * 100, bounding_box=[0, 0, 0, 1, 2, float("inf")])
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps({
            "entities": [None, dict(type="face", id="s29"), *solids],
        }))

    def lookup(ref):
        return cad.get_named_part_bbox(None, "parts", ref)

    for ref in ("repeat", "s1", "s2"):
        result = lookup(ref)
        assert result["status"] == "error" and "ambiguous" in result["message"]
    assert lookup("s29")["bounding_box"] == box
    result = lookup("S29")
    assert result["status"] == "error"
    hint = result["part_reference_hint"]
    assert hint["truncated"] and "geometry/topology_map.json" in hint["guidance"]
    assert len(result["available_parts"]) == len(hint["candidates"]) == 12
    assert "hidden" not in json.dumps(result, allow_nan=False)
    for i in (3, 4):
        assert hint["candidates"][i] == {"id": f"s{i}"}
        assert lookup(f"s{i}")["code"] == "bbox_missing"


def test_cad_refine_tool_uses_server_env_key_and_mocked_refinement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import runtime as _rt
    from app.main import default_project, project_dir, save_project
    from app.project_io import get_project, resolve_project_path

    settings = _make_settings(tmp_path)
    create_app(settings)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-from-env")

    project = save_project(settings, default_project("refine-tool"))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / "tool_refine.aieng"
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr("geometry/source.py", _SAMPLE_CODE)
        zf.writestr(
            "graph/feature_graph.json",
            json.dumps({"features": [{"type": "named_part", "name": "torso"}]}),
        )
    project["aieng_file"] = "tool_refine.aieng"
    save_project(settings, project)

    refined_code = (
        "from build123d import *\n"
        "torso = Box(10, 10, 10); torso.label = 'torso'\n"
        "leg = Box(10, 10, 20); leg.label = 'thigh_L'\n"
        "result = Compound(children=[torso, leg])\n"
    )
    topo = {
        "entities": [
            {"id": "body_001", "type": "solid", "name": "torso", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "body_002", "type": "solid", "name": "thigh_L", "bounding_box": [0, 0, -20, 10, 10, 0]},
            {"id": "face_001", "type": "face", "body_id": "body_001", "surface_type": "plane", "bounding_box": [0, 0, 0, 10, 10, 0]},
        ]
    }

    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation.call_claude_for_build123d_refinement", return_value=refined_code) as refine_mock,
        patch("app.cad_generation._execute_build123d_code", return_value=(_FAKE_STEP, _FAKE_STL, _FAKE_GLB, topo, None)),
    ):
        out = _rt.invoke_tool(
            "cad.refine",
            {"project_id": project_id, "feedback": "move thigh_L down by 20mm", "write_files": True, "timeout": 60},
        )

    assert out["status"] == "ok"
    assert out["mode"] == "refine"
    assert out["last_edit_diff"]["to_revision_id"] == "1"
    assert out["named_parts"] == ["torso", "thigh_L"]
    assert out["parts_added"] == ["thigh_L"]
    # #285: topology_summary.bounding_box is the union over ALL solids (whole model),
    # not just the first  here torso (z 0..10)  thigh_L (z -20..0) -> z -20..10.
    assert out["topology_summary"]["bounding_box"] == [0, 0, -20, 10, 10, 10]
    refine_mock.assert_called_once()
    assert refine_mock.call_args.kwargs["api_key"] is None

    project = get_project(settings, project_id)
    resolved = resolve_project_path(settings, project_id, project.get("aieng_file"))
    assert resolved is not None and resolved.exists()


def test_cad_refine_tool_requires_server_env_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import runtime as _rt

    settings = _make_settings(tmp_path)
    create_app(settings)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    out = _rt.invoke_tool("cad.refine", {"project_id": "proj_123", "feedback": "make the torso narrower"})
    assert out["status"] == "error"
    assert out["message"] == "ANTHROPIC_API_KEY not configured; cad.refine requires LLM access"


# -- execute_build123d_code (agent-supplied code, no LLM) ----------------------

def _fake_stream_ok(code, timeout=60):
    """Mimic _execute_build123d_code_streaming: a heartbeat then a result."""
    yield {"kind": "heartbeat", "elapsed_s": 0}
    yield {
        "kind": "result",
        "step_bytes": _FAKE_STEP,
        "stl_bytes": _FAKE_STL,
        "glb_bytes": _FAKE_GLB,
        "topo": _SAMPLE_TOPOLOGY,
        "mesh_meta": None,
    }


def _fake_stream_error(code, timeout=60):
    yield {"kind": "heartbeat", "elapsed_s": 0}
    yield {"kind": "error", "error": "NameError: name 'Bx' is not defined"}


def test_execute_build123d_code_writes_artifacts(tmp_path: Path) -> None:
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad")

    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_ok),
    ):
        result = cad_generation.execute_build123d_code(
            settings,
            project_id,
            {"code": "from build123d import *\nresult = Box(100, 50, 10)"},
        )

    assert result["status"] == "ok"
    assert result["backend"] == "build123d"
    assert result["topology_summary"]["face_count"] == 6
    assert "geometry/source.py" in result["written_artifacts"]
    assert "geometry/preview.glb" in result["written_artifacts"]
    assert result["preview_format"] == "glb"


def test_execute_build123d_code_persists_source(tmp_path: Path) -> None:
    """The exact agent-supplied code must land in geometry/source.py."""
    from app import cad_generation
    from app.main import get_project
    from app.project_io import resolve_project_path

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad-src")
    code = "from build123d import *\nresult = Box(120, 60, 8)"

    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_ok),
    ):
        cad_generation.execute_build123d_code(settings, project_id, {"code": code})

    project = get_project(settings, project_id)
    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    with zipfile.ZipFile(pkg_path, "r") as zf:
        source = zf.read("geometry/source.py").decode("utf-8")
    assert "Box(120, 60, 8)" in source


def test_execute_build123d_code_dry_run_no_write(tmp_path: Path) -> None:
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad-dry")

    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_ok),
    ):
        result = cad_generation.execute_build123d_code(
            settings, project_id, {"code": "from build123d import *\nresult = Box(1,1,1)", "write_files": False},
        )

    assert result["status"] == "ok"
    assert result["written_artifacts"] == []


@pytest.mark.parametrize(("thumbnail_flag", "expect_thumbnail"), [(None, True), (False, False)])
def test_execute_build123d_code_compact_response_keeps_the_view_and_drops_the_graph(
    tmp_path: Path, thumbnail_flag: bool | None, expect_thumbnail: bool,
) -> None:
    """Compact keeps the 4-view image (~300 image tokens) and drops the feature graph.

    Compact used to omit the image and keep the graph — the inverse of their
    value to the agent. Agents iterate in compact mode, so trials never saw the
    geometry. Only an explicit `thumbnail: false` skips the render.
    """
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, f"agent-cad-compact-{thumbnail_flag}")
    payload = {
        "code": "from build123d import *\nresult = Box(10, 10, 10)",
        "response_detail": "compact",
    }
    if thumbnail_flag is not None:
        payload["thumbnail"] = thumbnail_flag

    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_ok),
        patch("app.cad_generation.render_mesh_thumbnail", return_value="aW1n") as render_thumb,
    ):
        result = cad_generation.execute_build123d_code(settings, project_id, payload)

    assert result["status"] == "ok"
    assert result["response_detail"] == "compact"
    assert result["cache_hit"] is False
    assert isinstance(result["geometry_report"], str)
    assert result["geometry_report"].startswith("geometry:")
    assert "feature_graph" not in result
    assert "editable_parameters" in result
    assert ("thumbnail_png_base64" in result) is expect_thumbnail
    assert render_thumb.called is expect_thumbnail


def test_execute_build123d_code_exact_cache_hit_skips_executor(tmp_path: Path) -> None:
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad-cache")
    calls = 0

    def _fake_stream_counted(code: str, timeout: int = 60):
        nonlocal calls
        calls += 1
        yield from _fake_stream_ok(code, timeout=timeout)

    payload = {
        "code": "from build123d import *\nresult = Box(20, 10, 5)",
        "thumbnail": False,
    }
    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_counted),
    ):
        first = cad_generation.execute_build123d_code(settings, project_id, payload)
        second = cad_generation.execute_build123d_code(settings, project_id, payload)

    assert first["status"] == "ok"
    assert first["cache_hit"] is False
    assert second["status"] == "ok"
    assert second["cache_hit"] is True
    assert calls == 1
    assert second["topology_summary"] == first["topology_summary"]
    assert second["written_artifacts"] == first["written_artifacts"]
    assert second["last_edit_diff"]["from_geometry_id"] == first["last_edit_diff"]["to_geometry_id"]
    assert second["last_edit_diff"]["to_revision_id"] == "1"


def test_recompile_shape_ir_cache_hit_restores_execution_manifest(tmp_path: Path) -> None:
    from aieng.cache.geometry_cache import CachedGeometry
    from app import cad_generation

    package = tmp_path / "cached-recompile.aieng"
    shape_ir = {
        "representation": "brep_build123d",
        "parts": [{"id": "block", "type": "box", "parameters": {"length": 10}}],
    }
    cached = CachedGeometry(
        shape_ir_hash="cache-key",
        topology_map={"entities": []},
        feature_graph={"features": []},
        metadata={
            "representation": "brep_build123d",
            "runtime": "build123d",
            "geometry_kind": "brep",
            "source": "from build123d import *\nresult = Box(10, 10, 10)",
            "source_path": "geometry/source.py",
            "step_bytes": b"cached-step",
            "stl_bytes": b"cached-stl",
        },
    )
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("geometry/shape_ir.json", json.dumps(shape_ir))

    with patch("aieng.cache.geometry_cache.GeometryCache.get", return_value=cached):
        result = cad_generation.recompile_shape_ir_package(package)

    assert result["cache_hit"] is True
    with zipfile.ZipFile(package) as zf:
        manifest = json.loads(zf.read("provenance/conversion_manifest.json"))
    execution = manifest["geometry_execution"]
    assert execution["executed"] is True
    assert execution["geometry_kind"] == "brep"
    assert "geometry/generated.step" in execution["artifacts"]


def test_recompile_shape_ir_does_not_treat_source_only_cache_as_geometry(
    tmp_path: Path,
) -> None:
    from aieng.cache.geometry_cache import CachedGeometry
    from app import cad_generation

    package = tmp_path / "source-only-cache.aieng"
    shape_ir = {
        "representation": "brep_build123d",
        "parts": [{"id": "block", "type": "box", "parameters": {"length": 10}}],
    }
    source_only = CachedGeometry(
        shape_ir_hash="cache-key",
        metadata={
            "representation": "brep_build123d",
            "runtime": "build123d",
            "source": "from build123d import *\nresult = Box(10, 10, 10)",
            "source_path": "geometry/source.py",
        },
    )
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("geometry/shape_ir.json", json.dumps(shape_ir))

    with (
        patch("aieng.cache.geometry_cache.GeometryCache.get", return_value=source_only),
        patch("aieng.cache.geometry_cache.GeometryCache.set"),
        patch("app.cad_generation._execute_build123d_code", side_effect=_fake_execute_ok) as execute,
    ):
        result = cad_generation.recompile_shape_ir_package(package)

    assert result["executed"] is True
    execute.assert_called_once()
    with zipfile.ZipFile(package) as zf:
        manifest = json.loads(zf.read("provenance/conversion_manifest.json"))
    assert manifest["geometry_execution"]["executed"] is True


def test_execute_build123d_code_missing_code(tmp_path: Path) -> None:
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad-nocode")

    result = cad_generation.execute_build123d_code(settings, project_id, {})
    assert result["status"] == "error"
    assert result["code"] == "missing_code"


def test_execute_build123d_code_execution_error(tmp_path: Path) -> None:
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad-err")

    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_error),
    ):
        result = cad_generation.execute_build123d_code(
            settings, project_id, {"code": "result = Bx(1,1,1)"},
        )

    assert result["status"] == "error"
    assert result["code"] == "execution_failed"
    assert "NameError" in result["message"]
    assert "ShapeList" not in result["message"]


@pytest.mark.parametrize(("write_files", "diagnostic", "expect_hint"), [
    (False, "build123d execution timed out after 37s", True),
    (True, "build123d execution timed out after 37s", False),
    (False, "RuntimeError: build123d execution timed out after 37s", False),
])
def test_execute_build123d_preview_timeout_guidance(
    tmp_path: Path, write_files: bool, diagnostic: str, expect_hint: bool,
) -> None:
    from app import runtime

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid = _make_project(settings, "Imported")
    pkg = _attach_package(settings, pid, {"geometry/source.step": _FAKE_STEP})
    before = {p: p.read_bytes() for p in pkg.parent.rglob("*") if p.is_file()}
    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming",
              return_value=[{"kind": "error", "error": diagnostic}]) as run,
        patch("app.cad_generation.validate_subpart") as validate,
    ):
        out = runtime.invoke_tool("cad.execute_build123d", {
            "project_id": pid, "mode": "append", "code": "result = previous_result - Cylinder(1, 6)",
            "timeout": 37, "write_files": write_files,
        })

    run.assert_called_once()
    assert run.call_args.kwargs["timeout"] == 37
    validate.assert_not_called()
    assert out["status"] == "error" and out["code"] == "execution_failed"
    assert out["receipt"]["mutated"] is False
    assert before == {p: p.read_bytes() for p in pkg.parent.rglob("*") if p.is_file()}
    if expect_hint:
        assert out["message"].startswith(diagnostic)
        for phrase in ("cad.validate_subpart", "print", "previous_result", "saved edits",
                       "project_id", "imported_step", "original STEP"):
            assert phrase in out["message"]
    else:
        assert out["message"] == diagnostic


def test_execute_build123d_code_build123d_unavailable(tmp_path: Path) -> None:
    from app import cad_generation

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id = _make_project(settings, "agent-cad-unavail")

    with patch("app.cad_generation.Build123dBackend.can_generate", return_value=False):
        result = cad_generation.execute_build123d_code(
            settings, project_id, {"code": "from build123d import *\nresult = Box(1,1,1)"},
        )

    assert result["status"] == "error"
    assert result["code"] == "build123d_unavailable"


def test_cad_execute_build123d_tool_registered_for_plan_approved_execution() -> None:
    from app import runtime
    from app.app_factory import create_app as _ca

    _ca()
    tools = {t["name"]: t for t in runtime.list_tools_for_mcp()}
    assert "cad.plan_build123d_skill" in tools
    assert tools["cad.plan_build123d_skill"]["requires_approval"] is False
    skill_schema = tools["cad.plan_build123d_skill"]["input_schema"]
    assert set(skill_schema["required"]) == {"project_id", "message"}
    assert tools["cad.confirm_modeling_plan"]["requires_approval"] is True
    confirm_schema = tools["cad.confirm_modeling_plan"]["input_schema"]
    assert set(confirm_schema["required"]) == {"project_id", "summary", "steps"}
    assert "cad.execute_build123d" in tools
    assert tools["cad.execute_build123d"]["requires_approval"] is False
    assert tools["cad.execute_build123d"]["read_only"] is False
    assert tools["cad.execute_build123d"]["destructive"] is False
    schema = tools["cad.execute_build123d"]["input_schema"]
    assert "code" in schema["properties"]
    assert schema["properties"]["response_detail"]["enum"] == ["full", "compact"]
    assert set(schema["required"]) == {"project_id", "code"}
    for tool_name in ("cad.edit_parameter", "cad.remove_part", "cad.replace_part"):
        assert tools[tool_name]["input_schema"]["properties"]["response_detail"]["enum"] == ["full", "compact"]


def test_execute_build123d_project_not_found_recommends_create_project(tmp_path: Path) -> None:
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    out = execute_build123d_code(
        settings,
        "missing-project",
        {
            "code": "from build123d import *\nresult = Box(1, 1, 1)\n",
            "name": "Pump bracket",
        },
    )

    assert out["status"] == "error"
    assert out["code"] == "project_not_found"
    recs = out["recommended_next_calls"]
    assert recs[0]["tool"] == "aieng.create_project"
    assert recs[0]["input"] == {"name": "Pump bracket"}


# -- geometry report -----------------------------------------------------------

def test_geometry_report_flags_asymmetry_and_floating() -> None:
    from app.cad_generation import _compute_geometry_report

    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "torso", "bounding_box": [-30, -15, 100, 30, 15, 300]},
        {"type": "solid", "id": "b2", "name": "arm_L", "bounding_box": [-50, -10, 150, -30, 10, 290]},
        {"type": "solid", "id": "b3", "name": "arm_R", "bounding_box": [30, -10, 150, 50, 10, 250]},
        {"type": "solid", "id": "b4", "name": "foot_FL", "bounding_box": [-200, -10, -20, -180, 10, 0]},
    ]}
    report = _compute_geometry_report(topo)
    assert report["available"] is True
    assert report["part_count"] == 4
    # asymmetric arm pair (different Z extents) flagged
    arm = next(s for s in report["symmetry"] if s.get("pair") == ["arm_L", "arm_R"])
    assert arm["ok"] is False
    assert arm["mirror_axis"] == "x"
    # foot_FL has no partner and is far from everything
    assert "foot_FL" in report.get("floating_parts", [])
    # always-present contact summary spans every part and the buckets add up
    gs = report["gaps_summary"]
    assert gs["total"] == 4
    assert gs["floating"] >= 1
    assert gs["touching"] + gs["near"] + gs["floating"] == gs["total"]


# -- geometry regression diff --------------------------------------------------

def test_geometry_report_flags_deep_overlap_and_containment() -> None:
    from app.cad_generation import _compute_geometry_report, _geometry_report_summary

    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "base", "bounding_box": [0, 0, 0, 100, 80, 20]},
        {"type": "solid", "id": "b2", "name": "motor", "bounding_box": [40, 30, 5, 70, 60, 25]},
        {"type": "solid", "id": "b3", "name": "buried_insert", "bounding_box": [10, 10, 5, 20, 20, 15]},
    ]}

    report = _compute_geometry_report(topo)

    spatial = report["spatial_summary"]
    assert spatial["deep_overlaps"] >= 1
    assert spatial["containments"] >= 1
    summary = _geometry_report_summary(report)
    assert "bbox_overlaps=2 (boxes only" in summary


def test_geometry_report_marks_hollow_containment_as_review_not_failure() -> None:
    from app.cad_generation import _compute_geometry_report

    topo = {"entities": [
        {
            "type": "solid",
            "id": "b1",
            "name": "housing",
            "bounding_box": [0, 0, 0, 100, 80, 60],
            "volume": 40000.0,
        },
        {
            "type": "solid",
            "id": "b2",
            "name": "bearing",
            "bounding_box": [40, 30, 20, 60, 50, 40],
            "volume": 6000.0,
        },
    ]}

    report = _compute_geometry_report(topo)

    assert report["spatial_summary"]["contained_in_hollow"] == 1
    assert report["spatial_summary"]["containments"] == 0
    assert report["spatial_relationships"][0]["status"] == "contained_in_hollow"


def test_geometry_report_truncation_keeps_preferred_recent_parts() -> None:
    from app.cad_generation import _compute_geometry_report

    topo = {
        "entities": [
            {
                "type": "solid",
                "id": f"b{i}",
                "name": f"part_{i:02d}",
                "bounding_box": [float(i), 0.0, 0.0, float(i + 10), 10.0, 10.0],
            }
            for i in range(17)
        ]
    }

    report = _compute_geometry_report(
        topo,
        max_parts=14,
        preferred_parts=["part_15", "part_16"],
    )

    part_names = {row["name"] for row in report["parts"]}
    assert {"part_15", "part_16"} <= part_names
    gap_names = {row["part"] for row in report["gaps"]}
    assert {"part_15", "part_16"} <= gap_names
    assert report["parts_truncated"] == 3
    assert report["gaps_truncated"] == 3
    spatial_parts = {
        part
        for row in report.get("spatial_relationships", [])
        for part in row.get("parts", [])
    }
    assert {"part_15", "part_16"} <= spatial_parts
    assert report["gaps_summary"]["total"] == 17


def _topo_from(parts: list[tuple[str, list[float]]]) -> dict:
    return {"entities": [
        {"type": "solid", "id": f"b{i}", "name": n, "bounding_box": bb}
        for i, (n, bb) in enumerate(parts)
    ]}


def test_diff_topology_clean_edit() -> None:
    from app.cad_generation import _diff_topology

    before = _topo_from([("torso", [-30, -15, 100, 30, 15, 300]), ("arm_L", [-50, -10, 150, -30, 10, 290])])
    after = _topo_from([("torso", [-30, -15, 100, 30, 15, 300]), ("arm_L", [-50, -10, 150, -30, 10, 330])])
    diff = _diff_topology(before, after, expected_parts={"arm_L"})
    assert diff["verdict"] == "clean"
    assert diff["collateral_parts"] == []
    assert diff["changed"][0]["part"] == "arm_L"
    assert diff["changed"][0]["expected"] is True


def test_diff_topology_flags_collateral_change() -> None:
    from app.cad_generation import _diff_topology

    before = _topo_from([("torso", [-30, -15, 100, 30, 15, 300]), ("arm_L", [-50, -10, 150, -30, 10, 290])])
    # both torso AND arm_L changed, but only arm_L was the target
    after = _topo_from([("torso", [-30, -15, 100, 30, 15, 360]), ("arm_L", [-50, -10, 150, -30, 10, 330])])
    diff = _diff_topology(before, after, expected_parts={"arm_L"})
    assert diff["verdict"] == "collateral_change"
    assert diff["collateral_parts"] == ["torso"]


def test_diff_topology_identical_is_noop() -> None:
    from app.cad_generation import _diff_topology

    before = _topo_from([("torso", [-30, -15, 100, 30, 15, 300])])
    diff = _diff_topology(before, before, expected_parts={"torso"})
    assert diff["verdict"] == "identical"


def test_diff_topology_global_param_no_collateral_judgment() -> None:
    from app.cad_generation import _diff_topology

    before = _topo_from([("torso", [-30, -15, 100, 30, 15, 300]), ("arm_L", [-50, -10, 150, -30, 10, 290])])
    after = _topo_from([("torso", [-32, -17, 100, 32, 17, 300]), ("arm_L", [-52, -12, 150, -28, 12, 290])])
    diff = _diff_topology(before, after, expected_parts=None)
    assert diff["verdict"] == "clean"
    assert diff["collateral_parts"] == []
    assert len(diff["changed"]) == 2


def _solid(name: str, bbox: list[float], volume: float, area: float) -> dict:
    return {"type": "solid", "id": name, "name": name,
            "bounding_box": bbox, "volume": volume, "area": area}


def test_diff_topology_detects_internal_feature_change() -> None:
    """An edit that changes volume/area but NOT the bounding box (e.g. widening
    a bore) must be reported as a change, not 'identical'."""
    from app.cad_generation import _diff_topology

    box = [0, 0, 0, 70, 6, 70]  # identical bbox before/after
    before = {"entities": [_solid("motor_face", box, 28000.0, 12000.0)]}
    after = {"entities": [_solid("motor_face", box, 26500.0, 12600.0)]}  # bore widened
    diff = _diff_topology(before, after, expected_parts={"motor_face"})
    assert diff["verdict"] == "clean"
    assert diff["changed"][0]["part"] == "motor_face"
    assert diff["changed"][0]["internal_feature_change"] is True
    assert diff["changed"][0]["volume_delta_pct"] > 0.5
    assert diff["internal_feature_parts"] == ["motor_face"]


def test_diff_topology_relocated_hole_pattern() -> None:
    from app.cad_generation import _diff_topology

    def flange(radius: float) -> dict:
        solid = _solid("flange", [-40, -40, -5, 40, 40, 5], 45427.4298, 13358.052)
        faces = [
            {"type": "face", "body_id": "flange", "surface_type": "cylinder",
             "bounding_box": [x - 3, -3, -5, x + 3, 3, 5]}
            for x in (-radius, radius)
        ]
        return {"entities": [solid, *faces]}

    diff = _diff_topology(flange(27), flange(29), expected_parts={"flange"})
    assert diff["verdict"] == "clean"
    assert diff["internal_feature_parts"] == ["flange"]
    assert diff["changed"][0]["internal_feature_change"] is True
    assert diff["changed"][0]["volume_delta_pct"] == diff["changed"][0]["area_delta_pct"] == 0


def test_diff_topology_planar_pocket_positions() -> None:
    from app.cad_generation import _diff_topology

    def plate(body_id: str, pockets: list[tuple[float, float]]) -> dict:
        solid = _solid("plate", [0, 0, 0, 40, 40, 5], 7900, 4120)
        solid["id"] = body_id
        faces = [
            {"type": "face", "id": f"{body_id}_{i}", "body_id": body_id,
             "surface_type": "plane", "bounding_box": [x, y, 3, x + 5, y + 5, 3]}
            for i, (x, y) in enumerate(pockets)
        ]
        return {"entities": [*faces, solid, _solid("base", [0, 0, -5, 40, 40, 0], 8000, 4000)]}

    before = plate("a", [(5, 5), (25, 25)])
    # Same per-axis coordinates but different pairs.
    moved = plate("b", [(5, 25), (25, 5)])
    diff = _diff_topology(before, moved, expected_parts={"base"})
    assert diff["verdict"] == "collateral_change"
    assert diff["collateral_parts"] == ["plate"]
    assert diff["unchanged_count"] == 1

    noisy = plate("b", [(25.01, 25), (4.99, 5)])
    assert _diff_topology(before, noisy)["verdict"] == "identical"
    assert _diff_topology(before, plate("b", []))["verdict"] == "identical"


def test_diff_topology_volume_jitter_below_threshold_is_identical() -> None:
    """Sub-threshold volume/area jitter with an unchanged bbox stays 'identical'
    so floating-point noise doesn't read as a real edit."""
    from app.cad_generation import _diff_topology

    box = [0, 0, 0, 10, 10, 10]
    before = {"entities": [_solid("p", box, 1000.0, 600.0)]}
    after = {"entities": [_solid("p", box, 1001.0, 600.2)]}  # ~0.1% < 0.5% eps
    diff = _diff_topology(before, after, expected_parts={"p"})
    assert diff["verdict"] == "identical"
    assert diff["internal_feature_parts"] == []


def test_union_solid_bbox_spans_all_solids() -> None:
    from app.cad_generation import _union_solid_bbox

    topo = {"entities": [
        {"type": "solid", "bounding_box": [0, 0, 0, 10, 10, 10]},
        {"type": "solid", "bounding_box": [0, 0, -20, 10, 10, 0]},
        {"type": "face", "bounding_box": [0, 0, 0, 5, 5, 5]},  # faces ignored
    ]}
    assert _union_solid_bbox(topo) == [0, 0, -20, 10, 10, 10]
    assert _union_solid_bbox({"entities": []}) is None


def test_param_binding_signed_positions_preserve_dimension_and_explicit_limits() -> None:
    from app.cad_generation import _enrich_feature_graph_with_source_params

    source = """ANCHOR_X = 18
ANCHOR_Y = -9
ANCHOR_Z = 0
SPAN_X = 20
STOP_Y = 2
SIZE_Z = 4
part = Pos(ANCHOR_X, ANCHOR_Y, ANCHOR_Z) * Box(SPAN_X, 10, 5)
part.label = "part"
other = Location((SPAN_X, STOP_Y, SIZE_Z))
require(condition=abs(ANCHOR_X) < 50 and ANCHOR_Y < 0 and SPAN_X > 0)
require(Box(10, 10, SIZE_Z).volume > 0)
"""
    graph = {"features": [{"name": "part", "type": "named_part", "parameters": {
        "anchor_z_mm": {"cad_parameter_name": "ANCHOR_Z", "min_value": -2, "max_value": 4}
    }}]}
    enriched = _enrich_feature_graph_with_source_params(source, graph)
    limits = {p["cad_parameter_name"]: (p["min_value"], p["max_value"])
              for f in enriched["features"] for p in f["parameters"].values()}
    for name in ("ANCHOR_X", "ANCHOR_Y", "STOP_Y"):
        assert limits[name][0] < -18 < 0 < 18 < limits[name][1]
    assert limits["ANCHOR_Z"] == (-2, 4)
    assert limits["SPAN_X"] == (1, 1000)
    assert limits["SIZE_Z"] == (0.2, 1000)


@pytest.mark.parametrize(("name", "arguments", "key"), [
    ("ARM_ANGLE", "Axis.Z, ARM_ANGLE", "angle_deg"),
    ("ARM_AZIMUTH_DEG", "Axis.Z, ARM_AZIMUTH_DEG - 90.0", "arm_azimuth_deg"),
    ("TILT", "axis=Axis.Y, angle=TILT + 15", "angle_deg"),
])
def test_param_binding_signed_rotations(name, arguments, key) -> None:
    from app.cad_generation import _enrich_feature_graph_with_source_params

    source = f"{name} = 60\npart = Box(5, 6, 7).rotate({arguments})\npart.label = 'arm'"
    graph = {"features": [{"name": "arm", "type": "named_part"}]}
    params = _enrich_feature_graph_with_source_params(source, graph)["features"][0]["parameters"]
    assert params[key]["cad_parameter_name"] == name
    assert params[key]["unit"] == "deg"
    assert params[key]["min_value"] < -60 < 0 < 60 < params[key]["max_value"]


def test_param_binding_rotations_preserve_restrictions() -> None:
    from app.cad_generation import _enrich_feature_graph_with_source_params

    source = """ARM_ANGLE = 60
ARM_WIDTH = 20
ARM_AZIMUTH_DEG = 60
part = Box(ARM_ANGLE, ARM_WIDTH, 5).rotate(Axis.X, ARM_WIDTH).rotate(Axis.Z, ARM_AZIMUTH_DEG)
part.label = "arm"
"""
    graph = {"features": [{"name": "arm", "type": "named_part", "parameters": {
        "arm_azimuth_deg_mm": {"cad_parameter_name": "ARM_AZIMUTH_DEG", "min_value": 5, "max_value": 70}
    }}]}
    params = _enrich_feature_graph_with_source_params(source, graph)["features"][0]["parameters"]
    assert params["angle_deg"]["min_value"] == 3
    assert params["width_mm"]["min_value"] == 1
    assert len(params) == 3
    assert params["arm_azimuth_deg_mm"]["min_value"] == 5
    assert params["arm_azimuth_deg_mm"]["max_value"] == 70

    restricted = {"name": "angle_deg", "cad_parameter_name": "ARM_ANGLE", "min_value": 10}
    graph = {"features": [{"name": "arm", "type": "named_part", "parameters": [restricted.copy()]}]}
    source = "ARM_ANGLE = 60\npart = Box(5, 6, 7).rotate(Axis.X, ARM_ANGLE)\npart.label = 'arm'"
    assert _enrich_feature_graph_with_source_params(source, graph)["features"][0]["parameters"] == [restricted]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "1e999"])
def test_param_binding_rejects_nonfinite_edits(value) -> None:
    from app.cad_generation import _cad_parameter_rhs_source

    with pytest.raises(ValueError, match="finite"):
        _cad_parameter_rhs_source(value)


def test_param_binding_uses_source_usage_not_name_token() -> None:
    # #288: both gearbox gears used to carry BOTH gear-diameter constants because
    # "gear" name-tokens matched both. Source-usage binding fixes that.
    from app.cad_generation import _enrich_feature_graph_with_source_params

    source = (
        "GEAR_IN_PITCH_DIA = 30.0\n"
        "GEAR_OUT_PITCH_DIA = 50.0\n"
        "GEAR_WIDTH = 8.0\n"
        "gi = Cylinder(GEAR_IN_PITCH_DIA / 2, GEAR_WIDTH)\n"
        "gi.label = 'gear_input'\n"
        "go = Cylinder(GEAR_OUT_PITCH_DIA / 2, GEAR_WIDTH)\n"
        "go.label = 'gear_output'\n"
    )
    fg = {"features": [
        {"id": "f1", "type": "named_part", "name": "gear_input", "geometry_refs": {"body": "b1"}},
        {"id": "f2", "type": "named_part", "name": "gear_output", "geometry_refs": {"body": "b2"}},
    ]}
    out = _enrich_feature_graph_with_source_params(source, fg)
    feats = {f["name"]: f for f in out["features"]}

    def _consts(feat):
        return {p["cad_parameter_name"] for p in (feat.get("parameters") or {}).values()}

    gi, go = _consts(feats["gear_input"]), _consts(feats["gear_output"])
    assert "GEAR_IN_PITCH_DIA" in gi and "GEAR_OUT_PITCH_DIA" not in gi   # no cross-pollution
    assert "GEAR_OUT_PITCH_DIA" in go and "GEAR_IN_PITCH_DIA" not in go
    assert "GEAR_WIDTH" not in gi and "GEAR_WIDTH" not in go              # shared -> not per-gear
    gp = next((f for f in out["features"] if f.get("type") == "global_params"), None)
    assert gp is not None and any(p["cad_parameter_name"] == "GEAR_WIDTH" for p in gp["parameters"].values())


@pytest.mark.parametrize(("names", "shared"), [(["pipe"], False), (["pipe", "cover"], True)])
def test_a_wall_thickness_is_shared_only_when_there_is_another_part(names, shared) -> None:
    """With one part the edit cannot reach another, so it must not ask for a scope confirmation."""
    from app.cad_generation import _enrich_feature_graph_with_source_params

    source = "OD = 60.0\nWALL = 5.0\npipe = Cylinder(OD / 2, 100) - Cylinder(OD / 2 - WALL, 100)\npipe.label = 'pipe'\n"
    features = [{"id": f"f_{name}", "type": "named_part", "name": name, "geometry_refs": {}} for name in names]
    out = _enrich_feature_graph_with_source_params(source, {"features": features})

    owner = next(f for f in out["features"]
                 if any(p.get("cad_parameter_name") == "WALL" for p in (f.get("parameters") or {}).values()))
    assert owner["type"] == ("global_params" if shared else "named_part")


# -- cad.validate_subpart (read-only isolated fragment validation) -------------

def test_validate_subpart_timeout_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import cad_generation

    def timeout(code, **kwargs):
        raise RuntimeError(f"build123d execution timed out after {kwargs['timeout']}s")

    monkeypatch.setattr(cad_generation, "_execute_build123d_code", timeout)
    result = cad_generation.validate_subpart(None, {"code": "result = Box(1, 2, 3)", "timeout": 12})
    assert result["code"] == "build_failed" and result["valid"] is False
    assert "12s" in result["checks"][0]["detail"]
    assert "unverified" in result["message"]
    assert "matching split faces" in result["message"]


def test_validate_subpart_previews_packaged_import(tmp_path: Path) -> None:
    import hashlib
    import math

    bd = pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "Imported")
    step = tmp_path / "vendor.step"
    bd.export_step(bd.Box(10, 10, 4), str(step))
    digest = hashlib.sha256(step.read_bytes()).hexdigest()
    pkg = _attach_package(settings, pid, {
        "geometry/source.step": step.read_bytes(),
        "geometry/source.py": b"raise AssertionError('must not run')",
    })
    before = {p: p.read_bytes() for p in pkg.parent.rglob("*") if p.is_file()}
    code = f'result = imported_step("{digest}") - Cylinder(1, 6)'
    out = validate_subpart(settings, {"project_id": pid, "code": code})
    assert out["valid"], out
    assert out["total_volume_mm3"] == pytest.approx(400 - 4 * math.pi)
    assert not any(c["name"] == "step_portability" for c in out["checks"])
    cutter = tmp_path / "cutter.step"
    bd.export_step(bd.Cylinder(1, 6), str(cutter))
    mixed = code.replace("Cylinder(1, 6)", f"import_step({str(cutter)!r})")
    preview = validate_subpart(settings, {"project_id": pid, "code": mixed})
    assert preview["valid"], preview
    assert preview["total_volume_mm3"] == out["total_volume_mm3"]
    warning = next(c for c in preview["checks"] if c["name"] == "step_portability")
    assert warning["status"] == "warn"
    assert cutter.name not in warning["detail"]
    for phrase in ("local path", "not packaged", "combined STEP", "separate solids", "imported_step"):
        assert phrase in warning["detail"]
    wrong = validate_subpart(settings, {"project_id": pid, "code": code.replace(digest, "0" * 64)})
    assert wrong["status"] == "invalid"
    detail = wrong["checks"][0]["detail"]
    assert "missing or changed" in detail
    assert "one current packaged STEP" in detail and "does not search import history" in detail
    assert before == {p: p.read_bytes() for p in pkg.parent.rglob("*") if p.is_file()}


def test_validate_subpart_previews_saved_step(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    import math
    from app import cad_generation as cad

    bd = pytest.importorskip("build123d")
    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "Second edit")
    step = tmp_path / "part.step"
    box = bd.Box(20, 10, 4)
    bd.export_step(box - bd.Cylinder(1, 6), str(step))
    original = step.read_bytes()
    source_hash = hashlib.sha256(original).hexdigest()
    members = {"geometry/source.step": original, "geometry/source.py": b"raise AssertionError()"}
    _attach_package(settings, pid, members)

    def preview(code):
        return cad.validate_subpart(settings, {"project_id": pid, "thumbnail": True, "code": code})

    wrong = f'result = generated_step("{source_hash}")'
    missing = preview(wrong)
    assert missing["status"] == "invalid", missing
    assert "generated.step" in missing["checks"][0]["detail"]

    bd.export_step(box - bd.Cylinder(2, 6), str(step))
    saved = step.read_bytes()
    digest = hashlib.sha256(saved).hexdigest()
    pkg = _attach_package(settings, pid, {**members, "geometry/generated.step": saved})
    before = pkg.read_bytes()
    stale = preview(wrong)
    assert stale["status"] == "invalid", stale
    assert "generated.step" in stale["checks"][0]["detail"]
    omitted = preview("result = generated_step()")
    assert omitted["status"] == "invalid" and "sha256" in omitted["checks"][0]["detail"]
    captions = []

    def capture(image, lines, *locator):
        captions.extend(lines)
        return image

    monkeypatch.setattr(cad, "_caption_preview", capture)
    for helper, sha, radius, label in [
        ("imported_step", source_hash, 1, "Original"),
        ("generated_step", digest, 2, "Saved"),
    ]:
        captions.clear()
        out = preview(f'part = {helper}("{sha}")\nprint(round(part.volume, 3))\nresult = part - Cylinder(3, 6)')
        assert out["valid"] and out["thumbnail_png_base64"], out
        assert float(out["stdout"]) == pytest.approx(800 - 4 * math.pi * radius**2, abs=0.001)
        assert captions[0] == f"{label} STEP to preview: bore diameter {2 * radius} to 6 mm"

    captions.clear()
    mixed = preview(f'original = imported_step("{source_hash}")\nresult = generated_step("{digest}")')
    assert mixed["valid"] and mixed["thumbnail_png_base64"] and not captions
    assert pkg.read_bytes() == before

    from app.runtime_registry import aieng
    monkeypatch.setattr(aieng, "_MAX_RECEIVE_BYTES", len(before) - 1)
    assert preview(f'result = generated_step("{digest}")')["code"] == "package_unavailable"


def test_validate_subpart_captions_one_measured_bore_only(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    import base64
    import io

    bd = pytest.importorskip("build123d")
    Image = pytest.importorskip("PIL.Image")
    from app import cad_generation as cad

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "Two bores")
    step = tmp_path / "source.step"
    holes = [bd.Pos(x, 2, 0) * bd.Cylinder(2, 10) for x in (-8, 8)]
    bd.export_step(bd.Box(30, 14, 6) - holes, str(step))
    data = step.read_bytes()
    _attach_package(settings, pid, {"geometry/source.step": data})
    code = f'result = imported_step("{hashlib.sha256(data).hexdigest()}")'
    code += '\nprint("diameter 99")\nresult -= Pos(-8, 2, 0) * Cylinder(2.5, 10)'
    captions = []
    render = cad._caption_preview
    inputs = []

    def capture(image, lines, *locator):
        captions.extend(lines)
        inputs.append((image, locator))
        return render(image, lines, *locator)

    monkeypatch.setattr(cad, "_caption_preview", capture)

    def preview(fragment):
        out = cad.validate_subpart(settings, {"project_id": pid, "thumbnail": True, "code": fragment})
        assert out["valid"]
        return Image.open(io.BytesIO(base64.b64decode(out["thumbnail_png_base64"])))

    first = preview(code)
    assert captions == [
        "Original STEP to preview: bore diameter 4 to 5 mm",
        "Z axis at X=-8, Y=2; Z=-3 to 3 mm",
        "One measured wall only; not a fit check or full diff.",
    ]
    from PIL import ImageDraw

    image, locator = inputs[0]
    mesh = Image.open(io.BytesIO(base64.b64decode(image))).convert("RGB")
    long_axis = "Z axis at X=-123456.1234, Y=234567.2345; Z=-345678.3456 to -345672.3456 mm"
    rows = []
    draw_text = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        font = kwargs["font"]
        rows.append((text, font.size, draw.textbbox(xy, text, font=font)))
        return draw_text(draw, xy, text, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(ImageDraw.ImageDraw, "text", record)
        wrapped = render(image, [captions[0], long_axis, captions[2]], *locator)
    long = Image.open(io.BytesIO(base64.b64decode(wrapped)))
    assert long.height > first.height > mesh.height
    assert " ".join(row[0] for row in rows) == (
        f"Bore diameter 4 to 5 mm Original STEP to preview {long_axis} {captions[2]}"
    )
    assert rows[0][1] > max(row[1] for row in rows[1:])
    previous = 0
    for _, _, (left, top, right, bottom) in rows:
        assert 0 < left < right < mesh.width
        assert previous < top < bottom < long.height - mesh.height
        previous = bottom

    def views(img):
        return img.crop((0, img.height - mesh.height, img.width, img.height))

    assert views(first).size == views(long).size == mesh.size
    assert views(first).tobytes() == views(long).tobytes()
    captions.clear()
    both = preview(code + "\nresult -= Pos(8, 2, 0) * Cylinder(2.5, 10)")
    assert not captions
    assert first.height > both.height

    if importlib.util.find_spec("matplotlib"):
        import numpy as np

        def marker(image):
            rgb = np.asarray(image.convert("RGB"))
            return (rgb[..., 0] > 150) & (rgb[..., 1] < 80)

        # Both top and iso bracket the left bore, not its right-hand neighbor.
        first = views(first)
        marks = marker(first)
        assert first.crop((0, 0, 480, 240)).tobytes() == mesh.crop((0, 0, 480, 240)).tobytes()
        y, x = np.where(marks[:, :240])
        assert 55 < x.min() < 85 < x.max() < 110
        assert 320 < y.min() < 348 < y.max() < 375
        assert first.getpixel((85, 348)) == (255, 255, 255)
        y, x = np.where(marks[:, 240:])
        assert 70 < x.min() < 98 < x.max() < 130
        assert 300 < y.min() < 340 < y.max() < 375
        assert not marker(both).any()


def test_validate_subpart_ignores_unrelated_step_calls() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    out = validate_subpart(None, {"code": """
# import_step('ignored.step')
class Other:
    def import_step(self):
        return Box(1, 1, 1)
result = Other().import_step()
"""})
    assert out["valid"], out
    assert not any(c["name"] == "step_portability" for c in out["checks"])


def test_validate_subpart_only_resolves_project_for_import(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    settings = _make_settings(tmp_path)
    invalid = "../other"
    out = validate_subpart(settings, {"project_id": invalid, "code": 'print("imported_step()")'})
    assert out["mode"] == "inspect"
    rejected = validate_subpart(settings, {"project_id": invalid, "code": 'result = imported_step("x")'})
    assert rejected["code"] == "package_unavailable"


def test_validate_subpart_accepts_valid_solid() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    out = validate_subpart(None, {"code": "from build123d import *\nresult = Box(10, 10, 10)\n"})
    assert out["status"] == "ok"
    assert out["valid"] is True
    assert out["executed"] is True
    assert out["solid_count"] == 1
    assert out["total_volume_mm3"] == pytest.approx(1000.0, rel=0.02)
    assert out["bounding_box"] is not None
    # no project artifact is implied by a read-only validation
    assert any(c["name"] == "non_empty_solid" and c["status"] == "pass" for c in out["checks"])
    check = next(c for c in out["checks"] if c["name"] == "brep_validity")
    assert check["status"] == "pass"
    assert "BRepCheck_Analyzer" in check["detail"] and "preview" in check["detail"]


def test_validate_subpart_boolean_comparison_does_not_repair_result() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    # Move a vertex beyond its tolerance. A destructive cut against a nearly
    # coincident box widens that tolerance and hides the defect from BRepCheck.
    code = """
from build123d import *
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.gp import gp_Vec
result = Box(2, 2, 2)
vertex = max(result.vertices(), key=lambda v: v.X).wrapped
delta = 1.5e-7
point = BRep_Tool.Pnt_s(vertex).Translated(gp_Vec(0, delta, 0))
BRep_Builder().UpdateVertex(vertex, point, 1e-7)
assert not result.is_valid
reference = Pos(1, delta, 0) * Box(2, 2, 2)
print(round((reference - result).volume, 3))
"""
    out = validate_subpart(None, {"code": code})
    assert out["stdout"].strip() == "4.0"
    assert next(c for c in out["checks"] if c["name"] == "brep_validity")["status"] == "fail"
    assert out["valid"] is False


def test_validate_subpart_checks_whole_preview_not_just_solids() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    code = """
from build123d import *
crossed = Face(Wire.make_polygon([(0, 0), (2, 2), (0, 2), (2, 0)]))
result = Compound(children=[Box(1, 1, 1), crossed])
"""
    out = validate_subpart(None, {"code": code})
    assert out["total_volume_mm3"] == 1 and out["face_count"] == 7
    assert next(c for c in out["checks"] if c["name"] == "brep_validity")["status"] == "fail"
    assert out["valid"] is False
    assert "commit" not in out["next"].lower()


@pytest.mark.parametrize("named", [False, True])
def test_validate_subpart_counts_physical_solids(tmp_path, named) -> None:
    cad = pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    source = tmp_path / "boxes.step"
    if named:
        code = """
a, b, c = [Pos(x, 0, 0) * Box(w, 2, 2) for x, w in [(0, 2), (5, 4), (12, 6)]]
a.label, b.label, c.label = "left", "middle", "right"
pair = Compound(children=[a, b], label="pair")
result = Compound(children=[pair, c], label="assembly")
result.move(Pos(0, 3, 0))
"""
    else:
        boxes = [cad.Pos(x, 3, 0) * cad.Box(w, 2, 2) for x, w in [(0, 2), (5, 4), (12, 6)]]
        cad.export_step(cad.Compound(children=boxes), str(source))
        code = f"result = Compound(children=list(import_step({str(source)!r}).solids()))"

    out = validate_subpart(None, {"code": "from build123d import *\n" + code})
    assert out["valid"] is True, out
    assert out["solid_count"] == len(out["parts"]) == 3
    assert out["face_count"] == 18
    assert out["total_volume_mm3"] == 48
    assert out["total_area_mm2"] == 120
    assert out["bounding_box"] == [-1, 2, -1, 15, 4, 1]
    parts = sorted(out["parts"], key=lambda part: part["bounding_box"])
    assert [p["bounding_box"] for p in parts] == [
        [-1, 2, -1, 1, 4, 1], [3, 2, -1, 7, 4, 1], [9, 2, -1, 15, 4, 1],
    ]
    assert [p["volume_mm3"] for p in parts] == [8, 16, 24]
    assert [p["area_mm2"] for p in parts] == [24, 40, 56]
    if named:
        assert [p["name"] for p in parts] == ["left", "middle", "right"]
        assert sorted(out["named_parts"]) == ["left", "middle", "right"]
    assert any(c["name"] == "body_count" and c["status"] == "warn" for c in out["checks"])


def test_validate_subpart_rounds_after_summing() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    code = """
from build123d import *
result = Compound(children=[Pos(x, 0, 0) * Box(1.00002, 1, 1) for x in (0, 3, 6)])
"""
    out = validate_subpart(None, {"code": code})
    assert [p["volume_mm3"] for p in out["parts"]] == [1.0] * 3
    assert [p["area_mm2"] for p in out["parts"]] == [6.0001] * 3
    assert out["total_volume_mm3"] == 3.0001
    assert out["total_area_mm2"] == 18.0002


def test_validate_subpart_excludes_non_solids() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    out = validate_subpart(None, {"code": "from build123d import *\nresult = Rectangle(2, 3)"})
    assert out["executed"] and not out["valid"]
    assert out["solid_count"] == 0 and out["parts"] == []
    assert out["bounding_box"] is None
    assert any(c["name"] == "body_count" and c["status"] == "fail" for c in out["checks"])


def test_validate_subpart_reports_build_error_without_raising() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    # references an undefined name -> the subprocess raises -> reported, not thrown
    out = validate_subpart(None, {"code": "from build123d import *\nresult = totally_undefined_symbol\n"})
    assert out["status"] == "invalid"
    assert out["valid"] is False
    assert out["executed"] is False
    assert any(c["name"] == "builds" and c["status"] == "fail" for c in out["checks"])


def test_shapelist_volume_guidance(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, validate_subpart

    setup = (
        "from build123d import Box\n"
        "a = Box(6, 2, 2).solid()\n"
        "b = Box(2, 4, 4).solid()\n"
    )
    code = setup + "print('split')\nprint((a - b).volume)"
    out = validate_subpart(None, {"code": code})
    assert out["status"] == "invalid" and out["code"] == "build_failed"
    assert out["valid"] is False and out["executed"] is False
    assert out["stdout"] == "split\n"
    error = "AttributeError: 'ShapeList' object has no attribute 'volume'"
    assert error in out["checks"][0]["detail"]

    recipe = out["message"].split("\n", 1)[1]
    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "split-cut")
    failed = execute_build123d_code(settings, pid, {"code": code + "\nresult = a"})
    assert failed["status"] == "error" and failed["code"] == "execution_failed"
    assert "Traceback" in failed["message"] and error in failed["message"]
    assert recipe in failed["message"]

    check = validate_subpart(None, {"code": setup + recipe + "\nprint(solid_volume(a - a))"})
    assert check["mode"] == "inspect"
    assert list(map(float, check["stdout"].split())) == pytest.approx([16, 24, 0])


def test_validate_subpart_surfaces_design_rule_violation() -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import validate_subpart

    code = "from build123d import *\nrequire(False, 'wall too thin')\nresult = Box(1, 1, 1)\n"
    out = validate_subpart(None, {"code": code})
    assert out["status"] == "invalid"
    assert out["code"] == "design_rule_violation"
    assert out["valid"] is False


@pytest.fixture
def fragment_runner_without_cad(monkeypatch):
    """Keep the real child/output/cleanup paths; substitute geometry only."""
    from app import cad_generation as cad

    # PIRA: fixture topology stands in for CAD exports, not real geometry evidence.
    validation_prefix = cad._VALIDATION_PREFIX
    monkeypatch.setattr(cad, "_RUNNER_TEMPLATE", '''\
import json, sys
from pathlib import Path
__AIENG_GENERATED_CODE__
if not isinstance(result, dict):
    raise TypeError("result is not a shape")
Path(sys.argv[2]).write_text(json.dumps(result), encoding="utf-8")
Path(sys.argv[1]).write_bytes(b"fixture STEP")
''')
    monkeypatch.setattr(cad, "_VALIDATION_RUNNER_TEMPLATE", validation_prefix + cad._RUNNER_TEMPLATE)
    run = cad.run_limited
    directories = []

    def traced_run(cmd, **kwargs):
        directories.append(Path(cmd[1]).parent)
        return run(cmd, **kwargs)

    monkeypatch.setattr(cad, "run_limited", traced_run)
    return directories


@pytest.mark.parametrize("code,stdout,mode", [
    ("print('faces')", "faces\n", "inspect"),
    ("# result = old\nprint('faces')", "faces\n", "inspect"),
    ("print('result = old')", "result = old\n", "inspect"),
    ("result: object\nprint('annotation only')", "annotation only\n", "inspect"),
    ("if False:\n    result = {}\nprint('not assigned')", "not assigned\n", "inspect"),
    ("def f():\n    result = {}\nprint('local only')", "local only\n", "inspect"),
    ("result = {}\ndel result\nprint('deleted')", "deleted\n", "inspect"),
    ("result: object = {'entities': []}\nprint('empty')", "empty\n", "shape"),
    ("other = result = {'entities': []}", None, "shape"),
    ("result, = [{'entities': []}]", None, "shape"),
    ("globals()['result'] = {'entities': []}", None, "shape"),
])
def test_validate_subpart_uses_actual_result_namespace(
    tmp_path, fragment_runner_without_cad, code, stdout, mode,
) -> None:
    from app.cad_generation import validate_subpart

    project = tmp_path / "project"
    project.mkdir()
    protected = {"model.aieng": b"package fixture", "metadata.json": b"{}"}
    for name, content in protected.items():
        (project / name).write_bytes(content)
    out = validate_subpart(None, {"project_id": str(project), "code": code})

    assert out["status"] == "ok"
    assert out["executed"] is True
    assert out.get("stdout") == stdout
    if mode == "inspect":
        assert out["mode"] == "inspect"
        assert "valid" not in out and "checks" not in out and "parts" not in out
    else:
        assert "mode" not in out
        assert out["valid"] is False  # An actual empty result is not inspection.
        assert out["solid_count"] == 0
    assert {p.name: p.read_bytes() for p in project.iterdir()} == protected
    assert fragment_runner_without_cad
    assert all(not directory.exists() for directory in fragment_runner_without_cad)


@pytest.mark.parametrize("code", [
    "print([].volume)",
    "print('before error', flush=True)\nundefined_name",
    "print('before error', flush=True)\nresult = undefined_name",
    "print('before error', flush=True)\nresult: object = None",
    "result = (",  # A syntax error must never become successful inspection.
])
def test_validate_subpart_inspection_does_not_hide_errors(fragment_runner_without_cad, code) -> None:
    from app.cad_generation import validate_subpart

    out = validate_subpart(None, {"code": code})
    assert out["status"] == "invalid"
    assert out["code"] == "build_failed"
    assert out["message"] == "The fragment did not build. Fix the error before committing it."
    assert out["valid"] is False and out["executed"] is False
    assert "mode" not in out
    if "before error" in code:
        assert out["stdout"] == "before error\n"
    assert all(not directory.exists() for directory in fragment_runner_without_cad)


def test_validate_subpart_preserves_solid_checks_and_executor_tuple(fragment_runner_without_cad) -> None:
    from app.cad_generation import _execute_build123d_code, validate_subpart

    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "fixture", "volume": 24, "area": 52,
         "bounding_box": [0, 0, 0, 2, 3, 4]},
        {"type": "face", "id": "f1"},
    ]}
    code = f"print('built')\nresult: object = {topo!r}"
    before = _execute_build123d_code(code)
    printed = []
    assert _execute_build123d_code(code, stdout_sink=printed) == before
    assert before == (b"fixture STEP", b"", b"", topo, None)
    assert printed == ["built\n"]
    out = validate_subpart(None, {"code": code})
    assert out["valid"] is True and out["executed"] is True
    assert out["solid_count"] == out["face_count"] == 1
    assert out["total_volume_mm3"] == 24 and out["total_area_mm2"] == 52
    assert out["bounding_box"] == [0, 0, 0, 2, 3, 4]
    assert out["named_parts"] == ["fixture"] and out["stdout"] == "built\n"
    assert {c["name"]: c["status"] for c in out["checks"]} == {
        "builds": "pass", "non_empty_solid": "pass", "body_count": "pass", "brep_validity": "unknown",
    }
    assert all(not directory.exists() for directory in fragment_runner_without_cad)


@pytest.mark.parametrize("outcome", ["inspect", "solid", "error", "design_rule", "memory", "timeout"])
@pytest.mark.parametrize("length", [12_000, 12_001])
def test_validate_subpart_bounds_stdout_on_all_outcomes(monkeypatch, outcome, length) -> None:
    from app import cad_generation as cad
    from app.process_limits import MemoryCapExceeded

    stdout = "\N{GREEK SMALL LETTER LAMDA}" * length
    directories = []

    def fake_run(cmd, **kwargs):
        directories.append(Path(cmd[1]).parent)
        if outcome == "memory":
            raise MemoryCapExceeded("cap observed; cause unknown", stdout=stdout.encode("utf-8"))
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=stdout.encode("utf-8"))
        if outcome == "error":
            return subprocess.CompletedProcess(cmd, 1, stdout, "fixture failure")
        if outcome == "design_rule":
            return subprocess.CompletedProcess(cmd, 1, stdout, "__AIENG_DESIGN_RULE_VIOLATION__ too thin")
        topo = {"_aieng_inspect": True} if outcome == "inspect" else {
            "entities": [{"type": "solid", "volume": 1}],
        }
        Path(cmd[3]).write_text(json.dumps(topo), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr(cad, "run_limited", fake_run)
    out = cad.validate_subpart(None, {"code": "print('fixture')"})
    assert out["stdout"] == stdout[:12_000]
    if length > 12_000:
        assert out["stdout_truncated"] is True and out["stdout_chars"] == length
    else:
        assert "stdout_truncated" not in out and "stdout_chars" not in out
    if outcome in {"inspect", "solid"}:
        assert out["status"] == "ok"
    else:
        assert out["status"] == "invalid" and out["valid"] is False
        assert "mode" not in out
        expected = "design_rule_violation" if outcome == "design_rule" else "build_failed"
        assert out["code"] == expected
        if outcome == "memory":
            assert "cap observed; cause unknown" in out["checks"][0]["detail"]
        elif outcome == "timeout":
            assert "timed out" in out["checks"][0]["detail"]
    assert all(not directory.exists() for directory in directories)


@pytest.mark.parametrize("size", [10, 50_000])
def test_validate_subpart_real_timeout_retains_bounded_stdout(fragment_runner_without_cad, size) -> None:
    from app.cad_generation import validate_subpart

    out = validate_subpart(None, {
        "code": f"print('x' * {size})\nimport time\ntime.sleep(10)",
        "timeout": 1,
    })
    assert out["status"] == "invalid" and out["code"] == "build_failed"
    assert "mode" not in out and "timed out" in out["checks"][0]["detail"]
    assert out["stdout"] == ("x" * size + "\n")[:12_000]
    if size > 12_000:
        assert out["stdout_truncated"] is True and out["stdout_chars"] == size + 1
    assert all(not directory.exists() for directory in fragment_runner_without_cad)


def test_validate_subpart_requires_code() -> None:
    from app.cad_generation import validate_subpart

    out = validate_subpart(None, {})
    assert out["status"] == "error"
    assert out["code"] == "missing_code"


# -- assembly authoring (cad.define_part / cad.define_mate) end-to-end ---------

def test_assembly_authoring_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import (
        define_assembly_mate,
        define_assembly_part,
        execute_build123d_code,
    )

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "assembly-authoring")
    code = (
        "from build123d import *\n"
        "a = Box(40, 40, 5); a.label = 'base_plate'\n"
        "b = Cylinder(5, 30).moved(Location((0, 0, 5))); b.label = 'pillar'\n"
        "result = Compound(children=[a, b])\n"
    )
    built = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert built["status"] == "ok"

    p1 = define_assembly_part(settings, pid, {"geometry_ref": "base_plate", "role": "design_part"})
    assert p1["status"] == "ok"
    assert p1["geometry_ref_known"] is True  # links to the real named part
    p2 = define_assembly_part(settings, pid, {"geometry_ref": "pillar", "role": "design_part"})
    assert p2["geometry_ref_known"] is True

    mate = define_assembly_mate(
        settings, pid,
        {"connection_type": "bolted_proxy", "part_a": "base_plate", "part_b": "pillar"},
    )
    assert mate["status"] == "ok"
    assert mate["is_proxy"] is True
    assert mate["connection"]["limitations"]  # proxy never recorded without honest limitations
    assert mate["assembly_summary"]["part_count"] == 2
    assert mate["assembly_summary"]["connection_count"] == 1

    # a mate to an undefined part is refused, not silently created
    bad = define_assembly_mate(
        settings, pid,
        {"connection_type": "rigid_tie", "part_a": "base_plate", "part_b": "ghost"},
    )
    assert bad["status"] == "error"
    assert bad["code"] == "unknown_parts"


def test_assembly_authoring_without_package_errors(tmp_path: Path) -> None:
    from app.cad_generation import define_assembly_part

    settings = _make_settings(tmp_path)
    out = define_assembly_part(settings, "does-not-exist", {"part_id": "x"})
    assert out["status"] == "error"
    assert out["code"] in ("project_not_found", "package_not_found")


def test_assembly_interface_binds_real_face(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import (
        define_assembly_interface,
        define_assembly_part,
        execute_build123d_code,
    )

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "assembly-interface")
    code = (
        "from build123d import *\n"
        "a = Box(40, 40, 5); a.label = 'base_plate'\n"
        "result = Compound(children=[a])\n"
    )
    assert execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["status"] == "ok"

    # pull a real B-Rep face id from the built model's topology
    topo = _load_topology_map(settings, pid)
    face_ids = [e["id"] for e in topo["entities"] if e.get("type") == "face"]
    assert face_ids, "expected the built box to have faces"

    define_assembly_part(settings, pid, {"geometry_ref": "base_plate", "role": "design_part"})
    out = define_assembly_interface(settings, pid, {
        "part_id": "base_plate",
        "semantic_role": "mounting_face",
        "face_ids": face_ids[:1],
    })
    assert out["status"] == "ok"
    assert out["face_ids_known"] is True  # a real built face id resolves
    assert out["resolution_status"] in {"resolved", "partially_resolved", "unresolved"}


def test_design_review_surfaces_modeling_fidelity_for_crude_build(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import design_review, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "fidelity-crude")
    # a bare box: 6 faces, no fillets, no shaped bodies -> crude
    code = "from build123d import *\nb = Box(80, 60, 10); b.label = 'block'\nresult = Compound(children=[b])\n"
    assert execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["status"] == "ok"

    rev = design_review(settings, pid, {})
    assert rev["status"] == "ok"
    assert rev["summary"]["modeling_fidelity"]["level"] in {"crude", "basic"}
    assert rev["fidelity"]["findings"]
    assert "fidelity" in rev["recommendation"].lower()
    # Fidelity is separate: the bare block did not trigger an engineering audit.
    assert rev["critique_verdict"] == rev["verdict"] == "skipped"
    assert "audit skipped" in rev["recommendation"]


def test_build_response_flags_literal_dimensions_as_not_editable(tmp_path: Path) -> None:
    """A model built from literals has no editable parameter, which dead-ends
    cad.edit_parameter AND opt.sizing_sweep. The build response must say so with
    an actionable hint instead of letting the agent discover it a user request
    later."""
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "params-literal")
    code = (
        "from build123d import *\n"
        "beam = Box(100.0, 20.0, 10.0); beam.label = 'beam'\n"
        "result = beam\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out

    editable = out["editable_parameters"]
    assert editable["total"] == 0
    assert editable["by_scope"] == {"local": 0, "global": 0, "unscoped": 0}
    hint = editable["hint"]
    assert "UPPER_SNAKE_CASE" in hint
    assert "cad.edit_parameter" in hint and "opt.sizing_sweep" in hint


def test_build_response_reports_named_constants_as_editable(tmp_path: Path) -> None:
    """The same geometry written with UPPER_SNAKE_CASE constants reports its
    parameters as editable — no hint needed — so the agent knows the fast-edit
    and sizing-sweep paths are open. Mirrors the canonical #368 value-demo
    fixture."""
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "params-named")
    code = (
        "from build123d import *\n"
        "BEAM_LENGTH = 100.0\n"
        "BEAM_WIDTH = 20.0\n"
        "BEAM_THICKNESS = 10.0\n"
        "beam = Box(BEAM_LENGTH, BEAM_WIDTH, BEAM_THICKNESS); beam.label = 'beam'\n"
        "result = beam\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out

    editable = out["editable_parameters"]
    assert editable["total"] >= 1
    assert "hint" not in editable

    # Same index the cad.list_editable_parameters tool serves, so the reported
    # count is actually targetable by cad.edit_parameter / opt.sizing_sweep.
    from app.agent_autopilot.parameter_binding import build_parameter_index

    constants = {
        entry["cad_parameter_name"]
        for entry in build_parameter_index(out["feature_graph"])
    }
    assert {"BEAM_LENGTH", "BEAM_WIDTH", "BEAM_THICKNESS"} & constants


def test_housing_helper_builds_and_reads_designed(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import design_review, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "housing-helper")
    # the scaffold: one call replaces a crude Box-Box with a filleted shell
    code = (
        "from build123d import *\n"
        "h = housing(120, 80, 60, wall=5, label='gearbox_housing')\n"
        "result = Compound(children=[h])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    assert "gearbox_housing" in out["named_parts"]

    rev = design_review(settings, pid, {})
    # the helper's filleted edges are credited even though the user source never
    # literally calls fillet()  so it is NOT flagged for crude sharp edges
    assert rev["fidelity"]["signals"]["has_edge_breaking"] is True
    assert rev["summary"]["modeling_fidelity"]["level"] in {"designed", "basic"}
    assert not any(f["rule"] == "no_edge_breaking" for f in rev["fidelity"]["findings"])


def test_nested_paren_fillet_is_credited_as_edge_breaking() -> None:
    # the common build123d form fillet(bp.edges().filter_by(Axis.Z), radius=N) has a
    # nested paren the radius regex misses  credit edge-breaking by presence so a
    # filleted model is not mislabelled 'crude'.
    from app.cad_generation import _detect_advanced_features

    feats: list[dict] = []
    src = (
        "with BuildPart() as bp:\n"
        "    Box(10, 10, 10)\n"
        "    fillet(bp.edges().filter_by(Axis.Z), radius=2)\n"
    )
    _detect_advanced_features(feats, src)
    assert any(f["type"] == "fillet" for f in feats)


def test_source_intent_feature_candidates_are_tagged_honestly() -> None:
    from app.cad_generation import _detect_advanced_features

    feats: list[dict] = []
    src = """
rib_wall = rib(length=40, height=18, thickness=4)
seat_boss = boss(outer_diameter=24, height=14)
slot_profile = SlotOverall(32, 8)
pocket_cut = Box(20, 12, 4, mode=Mode.SUBTRACT)  # pocket relief
threaded_hole = thread.IsoThread(major_diameter=6, pitch=1)
"""

    _detect_advanced_features(feats, src)

    by_type = {f["type"]: f for f in feats}
    for feature_type in ("rib", "boss", "slot", "pocket", "thread"):
        assert feature_type in by_type
        assert by_type[feature_type]["recognition"]["method"] == "source_pattern"
        assert by_type[feature_type]["geometry_refs"] == {}
        assert by_type[feature_type]["recognition"]["confidence"] == "medium"
        assert "Source-intent signal only" in by_type[feature_type]["recognition"]["limitations"]

    assert by_type["rib"]["intent"]["role"] == "stiffener"
    assert by_type["pocket"]["intent"]["role"] == "material_removal"
    assert "Mode.SUBTRACT" in by_type["pocket"]["recognition"]["matched_patterns"]
    assert by_type["thread"]["intent"]["role"] == "threaded_interface"


def test_cylinder_face_carries_axis_for_mate_predicates(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import _execute_build123d_code

    # the concentric/tangent mate predicates need cylinder faces to carry an axis
    _s, _st, _g, topo, _mesh_meta = _execute_build123d_code("from build123d import *\nresult = Cylinder(6, 40)\n")
    cyls = [e for e in topo.get("entities", []) if e.get("type") == "face" and e.get("surface_type") == "cylinder"]
    assert cyls, "expected at least one cylindrical face"
    assert any(isinstance(c.get("axis"), list) and len(c["axis"]) == 3 for c in cyls)
    assert any(isinstance(c.get("radius"), (int, float)) for c in cyls)


def test_topology_extracts_edges_resolvable_in_brep_graph(tmp_path: Path) -> None:
    # #287: topology now carries B-Rep edges (deduped, with adjacent faces) so
    # @edge: pointers resolve and explicit face-adjacency relations exist.
    b3d = pytest.importorskip("build123d")
    from app.brep_graph import build_brep_graph_from_topology
    from app.cad_generation import _execute_build123d_code

    _s, _st, _g, topo, _mesh_meta = _execute_build123d_code("from build123d import *\nresult = Box(10.1234, 9, 8)\n")
    raw_edges = [e for e in topo["entities"] if e.get("type") == "edge"]
    assert len(raw_edges) == 12, "a box has 12 edges"  # deduped, not 24 (per-face)
    assert all(len(e.get("adjacent_faces", [])) == 2 for e in raw_edges)  # each shared by 2 faces
    # Keep the first incidence's direction and full output precision, not the
    # sorted endpoints and coarser rounding of the deduplication signature.
    first_edges = dict.fromkeys(edge for face in b3d.Box(10.1234, 9, 8).faces() for edge in face.edges())
    for row, edge in zip(raw_edges, first_edges, strict=True):
        assert row["start"] == [round(v, 4) for v in edge @ 0]
        assert row["end"] == [round(v, 4) for v in edge @ 1]
        assert row["length"] == round(edge.length, 4)

    out = build_brep_graph_from_topology(topo, feature_graph={})
    edges = out["brep_graph"]["entities"]["edges"]
    assert len(edges) == 12
    assert all(e["pointer"].startswith("@edge:") for e in edges)
    rels = out["brep_graph"]["relations"]
    assert any(r["type"] == "face_has_edge" for r in rels)
    assert any(r["type"] == "face_adjacent_face" and r.get("confidence") == "explicit" for r in rels)


def test_validate_targets_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, validate_targets

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "validate-targets")
    code = (
        "from build123d import *\n"
        "a = Box(80, 60, 10); a.label = 'base'\n"
        "b = Cylinder(5, 30).moved(Location((0, 0, 10))); b.label = 'pin'\n"
        "result = Compound(children=[a, b])\n"
    )
    assert execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["status"] == "ok"

    out = validate_targets(settings, pid, {"targets": [
        {"kind": "named_part_present", "part": "base"},
        {"kind": "named_part_present", "part": "ghost"},
        {"kind": "part_count", "count": 2},
        {"kind": "part_size", "part": "base", "size_mm": [80, 60, 10], "tolerance_mm": 1},
    ]})
    assert out["status"] == "ok"
    statuses = [t["status"] for t in out["targets"]]
    assert statuses == ["pass", "fail", "pass", "pass"]
    assert out["verdict"] == "fail"  # the deliberate 'ghost' target fails

    # input + error paths
    assert validate_targets(settings, pid, {})["code"] == "missing_targets"


def test_brief_reuse_copies_only_ordered_checks_and_keeps_destination_standalone(tmp_path):
    from aieng.converters.cad_brief import normalize_cad_brief
    from app import cad_generation as cad
    from app.main import project_dir

    settings = _make_settings(tmp_path)
    src, dst = (_make_project(settings, name) for name in ("source", "variant"))
    prefix = [{"id": "fit", "kind": "no_floating_parts"}, {"kind": "part_count", "count": 1}]
    raw = {"request": "original", "assumptions": ["old"], "validation_targets": prefix}
    assert cad.author_brief(settings, src, raw)["status"] == "ok"
    key = cad.get_brief(settings, src)["targets_id"]
    assert len(key) == 64 and all(c in "0123456789abcdef" for c in key)
    source = project_dir(settings, src) / "cad_brief.json"
    source.write_text(json.dumps({**normalize_cad_brief(raw), "request": "edited", "acceptance_id": "old",
                                  "approved": True, "code": "old", "targets_id": "forged"}))
    before = source.read_bytes()
    assert cad.get_brief(settings, src)["targets_id"] == key
    extra = {"kind": "no_deep_overlap"}
    new = {"request": "variant", "parts": [{"name": "pin"}], "validation_targets": [prefix[0], extra]}
    payload = {**new, "reuse_targets_from": {"project_id": src, "targets_id": key}}
    result = cad.author_brief(settings, dst, payload)
    expected = prefix + [{"kind": "named_part_present", "part": "pin"}, extra]
    assert result["status"] == "ok" and result["validation_targets"] == expected
    assert source.read_bytes() == before
    path = project_dir(settings, dst) / "cad_brief.json"
    assert json.loads(path.read_text()) == {**normalize_cad_brief(new), "validation_targets": expected}
    assert cad.author_brief(settings, src, {})["status"] == "ok"
    assert cad.get_brief(settings, dst)["validation_targets"] == expected


def test_brief_reuse_rejects_bad_references_context_and_id_collisions(tmp_path):
    from app import cad_generation as cad
    from app.main import project_dir

    settings = _make_settings(tmp_path)
    src, dst = (_make_project(settings, name) for name in ("source", "variant"))
    path = project_dir(settings, dst) / "cad_brief.json"
    targets = [{"id": "check", "kind": "no_floating_parts"}, {"kind": "part_count", "count": 1}]
    assert cad.author_brief(settings, src, {"validation_targets": targets})["status"] == "ok"
    ref = {"project_id": src, "targets_id": cad.get_brief(settings, src)["targets_id"]}
    for bad in (None, [], {}, src, {"project_id": src}, {"targets_id": ref["targets_id"]},
                dict(ref, extra=1), dict(ref, project_id=1), dict(ref, project_id="../" + src),
                dict(ref, project_id="0"*12), dict(ref, project_id=dst), dict(ref, targets_id="A"*64),
                dict(ref, targets_id=None), dict(ref, targets_id="0"*64)):
        assert cad.author_brief(settings, dst, {"reuse_targets_from": bad})["status"] == "error", bad
        assert not path.exists()
    for bad in ({"units": "cm"}, {"units": "bad"}, {"coordinate_convention": "y_up"},
                {"validation_targets": [{}]}, {"validation_targets": [dict(targets[1], id="check")]},
                {"validation_targets": [dict(targets[0], id="target_001")]}):
        assert cad.author_brief(settings, dst, {"reuse_targets_from": ref, **bad})["status"] == "error", bad
        assert not path.exists()
    for change in ({"units": "cm"}, {"coordinate_convention": "y_up"}, {"validation_targets": targets[::-1]}):
        assert cad.author_brief(settings, src, {"validation_targets": targets, **change})["status"] == "ok"
        assert cad.get_brief(settings, src)["targets_id"] != ref["targets_id"]
        assert cad.author_brief(settings, dst, {"reuse_targets_from": ref, **change})["status"] == "error"
        assert not path.exists()


def test_brief_reuse_requires_valid_source_and_never_overwrites(tmp_path):
    from app import cad_generation as cad
    from app.main import project_dir

    settings = _make_settings(tmp_path)
    src, dst = (_make_project(settings, name) for name in ("source", "variant"))
    source = project_dir(settings, src) / "cad_brief.json"
    path = project_dir(settings, dst) / "cad_brief.json"
    ref = {"project_id": src, "targets_id": "0"*64}
    payload = {"reuse_targets_from": ref}
    assert cad.author_brief(settings, dst, payload)["status"] == "error"
    source.write_text("{")
    assert cad.author_brief(settings, dst, payload)["status"] == "error"
    targets = [{"id": "a", "kind": "no_floating_parts"}, {"id": "a", "kind": "no_deep_overlap"}]
    for invalid in ([], targets):
        assert cad.author_brief(settings, src, {"validation_targets": invalid})["status"] == "ok"
        ref["targets_id"] = cad.get_brief(settings, src)["targets_id"]
        assert cad.author_brief(settings, dst, payload)["status"] == "error"
    assert not path.exists()
    assert cad.author_brief(settings, src, {"validation_targets": targets[:1]})["status"] == "ok"
    ref["targets_id"] = cad.get_brief(settings, src)["targets_id"]
    path.write_bytes(b"broken")
    assert cad.author_brief(settings, dst, payload)["status"] == "error"
    assert path.read_bytes() == b"broken"
    assert cad.author_brief(settings, dst, {})["status"] == "ok"


def test_brief_reuse_rejects_linked_source(tmp_path):
    from app import cad_generation as cad
    from app.main import project_dir

    settings = _make_settings(tmp_path)
    src, dst = (_make_project(settings, name) for name in ("source", "variant"))
    source = project_dir(settings, src) / "cad_brief.json"
    assert cad.author_brief(settings, src, {"parts": [{"name": "pin"}]})["status"] == "ok"
    ref = {"project_id": src, "targets_id": cad.get_brief(settings, src)["targets_id"]}
    (tmp_path / "elsewhere.json").hardlink_to(source)
    assert cad.get_brief(settings, src)["status"] != "ok"
    assert cad.author_brief(settings, dst, {"reuse_targets_from": ref})["status"] == "error"
    assert not (project_dir(settings, dst) / "cad_brief.json").exists()


def test_brief_rejects_invalid_targets_before_replacing_sidecar(tmp_path):
    from app import cad_generation as cad
    from app.main import project_dir

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "keep-brief")
    fits = [{"kind": "radial_fit_within", "fit_point_mm": [x, 0, 0],
             "part_a": "shaft", "part_b": "sleeve"} for x in (-5, 5)]
    check = {"kind": "no_interference", "part_a": "shaft", "part_b": "sleeve"}
    original = [check, *fits]
    assert cad.author_brief(settings, pid, {"validation_targets": original})["status"] == "ok"
    path = project_dir(settings, pid) / "cad_brief.json"
    before = path.read_bytes()
    typo = [check, *(dict(t, kind="radial_fitt_within") for t in fits)]
    for bad in (typo, [check, None], [check, {}], [check, {"kind": []}], {}, None, "bad", 1):
        result = cad.author_brief(settings, pid, {"validation_targets": bad})
        assert result["status"] == "error", bad
        assert "validation_targets" in result["message"]
        if isinstance(bad, list):
            assert "validation_targets[1]" in result["message"]
        if bad is typo:
            assert "radial_fitt_within" in result["message"]
            assert "radial_fit_within" in result["message"]
        assert path.read_bytes() == before
        assert cad.get_brief(settings, pid)["validation_targets"] == original


def test_invalid_saved_brief_blocks_implicit_checks_only(tmp_path, monkeypatch):
    from aieng.converters.cad_brief import normalize_cad_brief
    from app import cad_generation as cad
    from app.main import project_dir

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "legacy-brief")
    path = project_dir(settings, pid) / "cad_brief.json"
    package = tmp_path / "sample.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(_SAMPLE_TOPOLOGY))
    monkeypatch.setattr(cad, "_resolve_package_for_assembly", lambda *_: (package, None))
    monkeypatch.setattr(cad, "design_review", lambda *_: {"status": "ok", "summary": {}})
    assert cad.validate_targets(settings, pid, {})["code"] == "missing_targets"
    assert cad.diagnose(settings, pid)["verdict"] == "ready"
    good = {"kind": "part_count", "count": 1}
    typo = {"kind": "radial_fitt_within"}
    legacy = normalize_cad_brief({"validation_targets": [good, typo]})
    for content in (
        json.dumps(legacy), "{", "null", "[]", "{}",
        *(json.dumps({"validation_targets": value}) for value in (None, {}, [good, typo], [good, 1])),
    ):
        path.write_text(content, encoding="utf-8")
        for result in (cad.get_brief(settings, pid), cad.validate_targets(settings, pid, {}), cad.diagnose(settings, pid)):
            assert result["status"] == "error", (content, result)
            assert "validation_targets" not in result
            assert "cad.author_brief" in result["message"]
        assert cad.validate_targets(settings, pid, {"targets": [good]})["verdict"] == "pass"
        assert path.read_text(encoding="utf-8") == content

    assert cad.author_brief(settings, pid, {"parts": [{}], "validation_targets": [good]})["status"] == "ok"
    assert cad.validate_targets(settings, pid, {})["verdict"] == "pass"
    assert cad.diagnose(settings, pid)["verdict"] == "ready"


def test_cad_brief_feeds_validate_targets_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import author_brief, execute_build123d_code, get_brief, validate_targets

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "brief-loop")

    # 1) author the brief BEFORE any geometry exists
    ab = author_brief(settings, pid, {
        "request": "base plate + pin", "model_type": "assembly",
        "parts": [{"name": "base", "size_mm": [80, 60, 10]}, {"name": "pin"}],
    })
    assert ab["status"] == "ok"
    assert any(t["kind"] == "named_part_present" and t.get("part") == "base" for t in ab["validation_targets"])
    assert get_brief(settings, pid)["status"] == "ok"

    # 2) build a model matching the brief
    code = (
        "from build123d import *\n"
        "a = Box(80, 60, 10); a.label = 'base'\n"
        "b = Cylinder(5, 30).moved(Location((0, 0, 10))); b.label = 'pin'\n"
        "result = Compound(children=[a, b])\n"
    )
    assert execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["status"] == "ok"

    # 3) validate with NO explicit targets -> auto-loads the brief's targets
    out = validate_targets(settings, pid, {})
    assert out["status"] == "ok"
    assert out["targets_source"] == "cad_brief"
    assert out["verdict"] == "pass"
    assert all(t["status"] == "pass" for t in out["targets"])


def test_positioning_helpers_place_parts_relative(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import _execute_build123d_code

    code = (
        "from build123d import *\n"
        "plate = Box(80, 60, 10); plate.label = 'plate'\n"
        "pin = stack_on(Cylinder(5, 20), plate, label='pin')\n"          # bottom on plate top, XY-centered
        "ref = Box(20, 20, 40).moved(Location((10, 20, 0)))\n"
        "shaft = coaxial(Cylinder(3, 60), ref, axis='Z', label='shaft')\n"  # X,Y -> ref center (10,20)
        "result = Compound(children=[plate, pin, shaft])\n"
    )
    _s, _st, _g, topo, _mesh_meta = _execute_build123d_code(code)
    bb = {e["name"]: e["bounding_box"] for e in topo["entities"] if e.get("type") == "solid"}

    def cx(b):
        return (b[0] + b[3]) / 2

    def cy(b):
        return (b[1] + b[4]) / 2

    # stack_on: pin's bottom sits at the plate's top, centered in XY
    assert abs(bb["pin"][2] - bb["plate"][5]) < 0.05
    assert abs(cx(bb["pin"]) - cx(bb["plate"])) < 0.05 and abs(cy(bb["pin"]) - cy(bb["plate"])) < 0.05
    # coaxial(Z): shaft's cross-axis center matches the ref's center (10, 20)
    assert abs(cx(bb["shaft"]) - 10) < 0.05 and abs(cy(bb["shaft"]) - 20) < 0.05


def test_diagnose_ready_vs_needs_repair(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import diagnose, execute_build123d_code

    settings = _make_settings(tmp_path)

    # clean single filleted part -> no blocking issues -> ready
    pid = _make_project(settings, "diag-ready")
    ok_code = (
        "from build123d import *\n"
        "with BuildPart() as bp:\n"
        "    Box(40, 40, 10)\n"
        "    fillet(bp.edges().filter_by(Axis.Z), radius=3)\n"
        "p = bp.part; p.label = 'plate'\n"
        "result = Compound(children=[p])\n"
    )
    assert execute_build123d_code(settings, pid, {"code": ok_code, "thumbnail": False})["status"] == "ok"
    ready = diagnose(settings, pid, {})
    assert ready["status"] == "ok"
    assert ready["verdict"] == "ready"
    assert ready["blocking_issues"] == []

    # a floating part -> high risk + blocking -> needs_repair
    pid2 = _make_project(settings, "diag-float")
    bad_code = (
        "from build123d import *\n"
        "a = Box(10, 10, 10); a.label = 'a'\n"
        "b = Box(10, 10, 10).moved(Location((500, 0, 0))); b.label = 'b'\n"  # 500mm away -> floating
        "result = Compound(children=[a, b])\n"
    )
    assert execute_build123d_code(settings, pid2, {"code": bad_code, "thumbnail": False})["status"] == "ok"
    bad = diagnose(settings, pid2, {})
    assert bad["verdict"] == "needs_repair"
    assert bad["high_risk"] is True
    assert "floating_parts" in bad["triggers"]
    assert bad["blocking_issues"]
    assert bad["repair_actions"] is not None


def test_large_bores_are_bores_not_mounting_holes(tmp_path: Path) -> None:
    # #289: small cylinders are bolt holes (mounting_candidate); large ones are bores.
    pytest.importorskip("build123d")
    from app.brep_graph import build_brep_graph_from_topology
    from app.cad_generation import _execute_build123d_code, _topology_to_feature_graph

    code = (
        "from build123d import *\n"
        "with BuildPart() as bp:\n"
        "    Box(100, 80, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "    with Locations((40, 30, 0), (-40, 30, 0), (40, -30, 0), (-40, -30, 0)):\n"
        "        Cylinder(2.5, 30, mode=Mode.SUBTRACT)\n"   # 4 bolt holes (r=2.5)
        "    with Locations((20, 0, 0), (-20, 0, 0)):\n"
        "        Cylinder(11, 30, mode=Mode.SUBTRACT)\n"     # 2 bearing bores (r=11)
        "result = bp.part\n"
    )
    _s, _st, _g, topo, _mesh_meta = _execute_build123d_code(code)
    fg = _topology_to_feature_graph(topo, source_code=code, model_kind="mechanical")
    types = [f["type"] for f in fg["features"]]
    assert "mounting_hole_pattern" in types          # the 4 small holes
    assert "bore" in types                            # the 2 large bores (was mounting_hole)
    bore = next(f for f in fg["features"] if f["type"] == "bore")
    assert bore["intent"]["role"] == "feature_reference"
    assert not any(f["type"] in ("mounting_hole", "mounting_hole_pattern")
                   and f["parameters"].get("hole_diameter_mm", 0) > 16 for f in fg["features"])

    g = build_brep_graph_from_topology(topo, feature_graph=fg)
    cyl = [f for f in g["brep_graph"]["entities"]["faces"] if f.get("surface_type") == "cylinder"]
    big = [f for f in cyl if (f.get("radius_mm") or 0) > 8]
    small = [f for f in cyl if 0 < (f.get("radius_mm") or 0) <= 8]
    assert big and all("bore" in f["roles"] and "mounting_candidate" not in f["roles"] for f in big)
    assert small and all("mounting_candidate" in f["roles"] for f in small)


def test_engineering_detail_helpers_build_and_compose(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import design_review, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "detailed-housing")
    # housing + bearing-seat boss + stiffening rib + mounting foot  the detail a
    # raw Box-Box gearbox was missing
    code = (
        "from build123d import *\n"
        "body = housing(120, 80, 60, wall=5, label='housing')\n"
        "seat = boss(26, 8, hole_dia=12).moved(Location((40, 0, 30))); seat.label = 'bearing_seat'\n"
        "stiff = rib(20, 30, 5).moved(Location((-55, 0, 5))); stiff.label = 'rib_main'\n"
        "foot = mounting_tab(24, 20, 6, 5).moved(Location((70, 0, 0))); foot.label = 'foot_R'\n"
        "result = Compound(children=[body, seat, stiff, foot])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    for part in ("housing", "bearing_seat", "rib_main", "foot_R"):
        assert part in out["named_parts"], out["named_parts"]

    rev = design_review(settings, pid, {})
    assert rev["fidelity"]["signals"]["has_edge_breaking"] is True
    assert rev["summary"]["modeling_fidelity"]["level"] in {"designed", "basic"}


# -- critique (engineering-diagnostics) regression diff ------------------------
# Two solids far apart trip the deterministic `floating_component` high finding;
# moving them apart introduces it, moving them together resolves it. This lets us
# unit-test _diff_critique purely (no build123d) on topology dicts alone.

_CLOSE_TWO_PART = _topo_from(
    [("torso", [-15, -15, -15, 15, 15, 15]), ("arm", [25, -15, -15, 55, 15, 15])]
)  # center gap ~40, no floating finding
_FAR_TWO_PART = _topo_from(
    [("torso", [-15, -15, -15, 15, 15, 15]), ("arm", [185, -15, -15, 215, 15, 15])]
)  # center gap ~200, both parts read as floating


def test_diff_critique_fail_on_new_high_violation() -> None:
    from app.cad_generation import _diff_critique

    diff = _diff_critique(_CLOSE_TWO_PART, {}, _FAR_TWO_PART, {})
    assert diff["verdict"] == "fail"
    assert diff["before_counts"]["high"] == 0
    assert diff["after_counts"]["high"] > 0
    assert diff["delta"]["high"] > 0
    rules = {f["rule"] for f in diff["introduced"]}
    assert "floating_component" in rules


def test_diff_critique_improved_when_violation_resolved() -> None:
    from app.cad_generation import _diff_critique

    diff = _diff_critique(_FAR_TWO_PART, {}, _CLOSE_TWO_PART, {})
    assert diff["verdict"] == "improved"
    assert diff["delta"]["high"] < 0
    assert diff["introduced"] == []
    assert diff["resolved_count"] > 0


def test_diff_critique_clean_when_unchanged() -> None:
    from app.cad_generation import _diff_critique

    diff = _diff_critique(_CLOSE_TWO_PART, {}, _CLOSE_TWO_PART, {})
    assert diff["verdict"] == "clean"
    assert diff["delta"] == {"high": 0, "medium": 0, "low": 0}
    assert diff["introduced"] == []


@pytest.mark.parametrize("missing_before", [True, False])
@pytest.mark.parametrize("cause", ["no_solids", "exception"])
def test_diff_critique_skips_one_unavailable_side(monkeypatch, missing_before, cause) -> None:
    from app import cad_generation as cg

    unavailable = {"entities": []}
    if cause == "exception":
        unavailable = _CLOSE_TWO_PART
        critique = cg.critique_geometry

        def fail_one(topo, *args, **kwargs):
            if topo is unavailable:
                raise ValueError("unavailable")
            return critique(topo, *args, **kwargs)

        monkeypatch.setattr(cg, "critique_geometry", fail_one)

    before, after = (unavailable, _FAR_TWO_PART) if missing_before else (_FAR_TWO_PART, unavailable)
    diff = cg._diff_critique(before, {}, after, {})
    assert diff["verdict"] == "skipped"
    assert diff["before_counts" if missing_before else "after_counts"] == {}
    assert diff["after_counts" if missing_before else "before_counts"]["high"] > 0
    assert not diff["delta"] and not diff["introduced"]
    assert diff["introduced_count"] == diff["resolved_count"] == 0


def test_diff_critique_skipped_without_solids() -> None:
    from app.cad_generation import _diff_critique

    empty = {"entities": []}
    diff = _diff_critique(empty, {}, empty, {})
    assert diff["verdict"] == "skipped"


def test_write_last_edit_diff_persists_to_package(tmp_path: Path) -> None:
    import zipfile
    from app.cad_generation import _LAST_EDIT_DIFF_MEMBER, _write_last_edit_diff

    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("metadata.json", "{}")

    _write_last_edit_diff(
        pkg,
        tool="cad.edit_parameter",
        regression_diff={"verdict": "clean"},
        critique_diff={"verdict": "warn"},
        geometry_verification={"topology_preserved": True, "stale_reference_risk": False},
    )
    with zipfile.ZipFile(pkg, "r") as zf:
        assert _LAST_EDIT_DIFF_MEMBER in zf.namelist()
        payload = json.loads(zf.read(_LAST_EDIT_DIFF_MEMBER).decode("utf-8"))
    assert payload["tool"] == "cad.edit_parameter"
    assert payload["regression_diff"]["verdict"] == "clean"
    assert payload["critique_diff"]["verdict"] == "warn"
    assert payload["geometry_verification"]["topology_preserved"] is True

    # A later edit replaces (not appends) the record.
    _write_last_edit_diff(pkg, tool="cad.remove_part", regression_diff={"verdict": "topology_changed"})
    with zipfile.ZipFile(pkg, "r") as zf:
        payload2 = json.loads(zf.read(_LAST_EDIT_DIFF_MEMBER).decode("utf-8"))
    assert payload2["tool"] == "cad.remove_part"
    assert payload2["critique_diff"] is None
    assert payload2["geometry_verification"] is None


def test_write_last_edit_diff_noop_when_both_none(tmp_path: Path) -> None:
    import zipfile
    from app.cad_generation import _LAST_EDIT_DIFF_MEMBER, _write_last_edit_diff

    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("metadata.json", "{}")
    _write_last_edit_diff(pkg, tool="cad.edit_parameter")  # both diffs None -> no write
    with zipfile.ZipFile(pkg, "r") as zf:
        assert _LAST_EDIT_DIFF_MEMBER not in zf.namelist()


# -- design-rule assertions (require)  marker parser --------------------------

def test_extract_design_rule_violation_finds_marker() -> None:
    from app.cad_generation import _extract_design_rule_violation

    stderr = (
        "Traceback (most recent call last):\n"
        "  ...\n"
        "__AIENG_DESIGN_RULE_VIOLATION__ wall too thin: 2.0mm < 3mm\n"
    )
    assert _extract_design_rule_violation(stderr) == "wall too thin: 2.0mm < 3mm"


def test_extract_design_rule_violation_absent_returns_none() -> None:
    from app.cad_generation import _extract_design_rule_violation

    assert _extract_design_rule_violation(None) is None
    assert _extract_design_rule_violation("ordinary build error\n") is None


# -- parametric edit end-to-end (real build123d) -------------------------------

def test_edit_build123d_parameter_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import edit_build123d_parameter, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "param-edit")
    # Named constants -> the feature graph exposes an editable parameter.
    code = (
        "from build123d import *\n"
        "BODY_LENGTH = 120\n"
        "BODY_WIDTH = 80\n"
        "BODY_HEIGHT = 8\n"
        "body = Box(BODY_LENGTH, BODY_WIDTH, BODY_HEIGHT); body.label = 'base_plate'\n"
        "result = Compound(children=[body])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    # find the base_plate feature + its length parameter
    feat = next(
        f for f in out["feature_graph"]["features"]
        if f.get("name") == "base_plate" and (f.get("parameters") or {})
    )
    assert "length_mm" in feat["parameters"]
    assert feat["parameters"]["length_mm"]["cad_parameter_name"] == "BODY_LENGTH"

    edited = edit_build123d_parameter(
        settings, pid,
        feature_id=feat["id"], parameter_name="length_mm", new_value=200,
    )
    assert edited["status"] == "ok"
    assert edited["previous_value"] == 120
    assert edited["new_value"] == 200
    # the box got longer in X
    bbox = edited["topology_summary"]["bounding_box"]
    assert abs((bbox[3] - bbox[0]) - 200) < 1.0
    # regression diff: base_plate changed as expected, nothing collateral
    diff = edited["regression_diff"]
    assert diff["verdict"] in ("clean", "topology_changed")
    assert diff["collateral_parts"] == []
    # critique diff: a benign length change introduces no new manufacturability
    # violations, so the engineering-diagnostics verdict is not a regression.
    cdiff = edited["critique_diff"]
    assert cdiff["verdict"] in ("clean", "improved", "skipped")
    assert cdiff["delta"]["high"] <= 0
    assert cdiff["introduced"] == []
    # #226: the real edit path persists the diff to package state so the viewer
    # (GET /edit-diff) can re-surface it  not just the tool response.
    import zipfile as _zf
    from app.cad_generation import _LAST_EDIT_DIFF_MEMBER
    from app.project_io import get_project, resolve_project_path
    pkg = resolve_project_path(settings, pid, get_project(settings, pid).get("aieng_file"))
    with _zf.ZipFile(pkg, "r") as z:
        assert _LAST_EDIT_DIFF_MEMBER in z.namelist()
        persisted = json.loads(z.read(_LAST_EDIT_DIFF_MEMBER).decode("utf-8"))
    assert persisted["tool"] == "cad.edit_parameter"
    assert persisted == edited["last_edit_diff"]
    assert persisted["format"] == "aieng.last_edit_diff.v1"
    assert (persisted["from_revision_id"], persisted["to_revision_id"]) == ("0", "1")
    assert persisted["changed_face_ids"]
    with TestClient(create_app(settings)) as client:
        response = client.get(f"/api/projects/{pid}/edit-diff")
        assert response.json() == {
            "available": True, **persisted,
            "geometry_id": persisted["to_geometry_id"], "revision_id": "1",
            "can_undo": True, "can_redo": False,
        }
    assert persisted["regression_diff"]["verdict"] == diff["verdict"]

    # A cached return to the exact original shape must not revive its revision.
    restored = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert restored["cache_hit"]
    back = restored["last_edit_diff"]
    assert back["to_geometry_id"] == persisted["from_geometry_id"]
    assert back["from_geometry_id"] == persisted["to_geometry_id"]
    assert (back["from_revision_id"], back["to_revision_id"]) == ("1", "2")
    with zipfile.ZipFile(pkg) as package:
        status = json.loads(package.read("state/revalidation_status.json"))
        assert json.loads(package.read(_LAST_EDIT_DIFF_MEMBER)) == back
    assert status["current_geometry_revision"] == 2
    assert status["requires_revalidation"] is True


def test_last_edit_diff_measures_bore_pattern(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code
    from app.project_io import compute_topology_hash, get_project, resolve_project_path

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "bore-pattern")

    def build(radius, offset, position=(0, 0, 0)):
        code = f"""from build123d import *
plate = Box(80, 40, 8)
for x in (-20, 20):
    plate = plate - Pos(x, {offset}, 0) * Cylinder({radius}, 12)
plate = Pos{position} * plate
plate.label = 'plate'
result = Compound(children=[plate])
"""
        result = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
        assert result["status"] == "ok"
        return result["last_edit_diff"], _load_topology_map(settings, pid)

    first, before = build(3, 0)
    assert first["to_revision_id"] == "0"
    diff, after = build(4, 0)
    assert (diff["from_revision_id"], diff["to_revision_id"]) == ("0", "1")
    pkg = resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
    with zipfile.ZipFile(pkg) as package:
        status = json.loads(package.read("state/revalidation_status.json"))
    assert status["current_geometry_revision"] == 1
    assert status["requires_revalidation"] is False
    assert status["last_validated_geometry_revision"] is None
    ids = sorted(f["id"] for f in after["entities"] if f.get("cylinder_facing") == "inward")
    assert len(ids) == 2
    assert diff["from_geometry_id"] == compute_topology_hash(before)
    assert diff["to_geometry_id"] == compute_topology_hash(after)
    assert diff["facts"] == [{
        "kind": "diameter", "part": "plate", "count": 2, "before": 6,
        "after": 8, "unit": "mm", "face_ids": ids,
    }]
    assert set(ids) <= set(diff["changed_face_ids"])
    assert diff["removed_face_count"] == 0
    assert diff["certainty"] == "partial"

    # Filling and recutting a bore can reverse its axis; it is still the same bore.
    from app.last_edit_diff import compute_last_edit_diff

    reversed_axes = {**after, "entities": [
        {**e, "axis": [-v for v in e["axis"]]} if e["id"] in ids else e for e in after["entities"]
    ]}
    recut = compute_last_edit_diff(
        before, reversed_axes, tool="cad.execute_build123d", from_revision_id=0, to_revision_id=1,
    )
    assert recut["facts"] == diff["facts"]

    moved, topology = build(4, 5)
    assert not moved["facts"]
    assert moved["certainty"] == "partial"
    assert set(moved["changed_face_ids"]) == {
        f["id"] for f in topology["entities"] if f.get("cylinder_facing") == "inward"
    }

    translated, shifted = build(4, 5, (7, -3, 12))
    faces = sorted(f["id"] for f in shifted["entities"] if f["type"] == "face")
    assert translated["facts"] == [{
        "kind": "position", "part": "plate", "count": 1, "unit": "mm",
        "before": [0, 0, 0], "after": [7, -3, 12], "face_ids": faces,
    }]
    assert translated["changed_face_ids"] == faces
    assert translated["certainty"] == "partial"

    # Same solid size, volume, area and center shift, but the holes also moved.
    mixed = compute_last_edit_diff(
        after, shifted, tool="cad.execute_build123d", from_revision_id=0, to_revision_id=123,
    )
    assert not mixed["facts"]
    assert (mixed["from_revision_id"], mixed["to_revision_id"]) == ("0", "123")

    def without_walls(topo):
        return {"entities": [e for e in topo["entities"] if e.get("surface_type") != "cylinder"]}

    incomplete = compute_last_edit_diff(
        without_walls(after), without_walls(shifted), tool="cad.execute_build123d",
        from_revision_id=0, to_revision_id=1,
    )
    assert not incomplete["facts"]


@pytest.mark.parametrize("before", [None, {"entities": [{"type": "solid", "id": "import"}]}])
def test_last_edit_diff_unknown_without_comparable_topology(before) -> None:
    from app.last_edit_diff import compute_last_edit_diff

    solid, plane = _SAMPLE_TOPOLOGY["entities"][:2]
    after = {"entities": [solid, {**plane, "body_id": solid["id"]}]}
    diff = compute_last_edit_diff(
        before, after, tool="cad.execute_build123d",
        from_revision_id=3, to_revision_id=4, regression_diff={"collateral_parts": ["frame"]},
    )
    assert diff["certainty"] == "unknown"
    assert diff["unexpected_parts"] == ["frame"]
    assert not diff["facts"] and not diff["changed_face_ids"]


def test_replace_cad_parameter_assignment_preserves_expression_comments() -> None:
    from app.cad_generation import _replace_cad_parameter_assignment

    source = (
        "WALL = 3 * 2  # editable wall\n"
        "// WALL = 5\n"
        "body = Box(WALL, 10, 10)\n"
    )

    modified, found = _replace_cad_parameter_assignment(source, "WALL", "5 * 2")

    assert found is True
    assert "WALL = 5 * 2  # editable wall" in modified
    assert "// WALL = 5" in modified


def test_edit_build123d_parameter_expression_rhs_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import edit_build123d_parameter, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "param-edit-expression")
    code = (
        "from build123d import *\n"
        "INNER_LENGTH = 60\n"
        "BODY_LENGTH = INNER_LENGTH * 2  # expression stays editable\n"
        "BODY_WIDTH = 80\n"
        "BODY_HEIGHT = 8\n"
        "body = Box(BODY_LENGTH, BODY_WIDTH, BODY_HEIGHT); body.label = 'base_plate'\n"
        "result = Compound(children=[body])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    target_feature = None
    target_parameter_name = None
    target_parameter = None
    for feature in out["feature_graph"]["features"]:
        for name, param in (feature.get("parameters") or {}).items():
            if isinstance(param, dict) and param.get("cad_parameter_name") == "BODY_LENGTH":
                target_feature = feature
                target_parameter_name = name
                target_parameter = param
                break
        if target_feature:
            break
    assert target_feature is not None
    assert target_parameter_name is not None
    assert target_parameter["current_value"] == 120

    edited = edit_build123d_parameter(
        settings, pid,
        feature_id=target_feature["id"],
        parameter_name=target_parameter_name,
        new_value="INNER_LENGTH * 3 + 20",
        thumbnail=False,
    )

    assert edited["status"] == "ok", edited
    assert edited["previous_value"] == 120
    assert edited["new_value"] == "INNER_LENGTH * 3 + 20"
    bbox = edited["topology_summary"]["bounding_box"]
    assert abs((bbox[3] - bbox[0]) - 200) < 1.0
    assert edited["topology_changed"] is False

    from app.project_io import get_project, resolve_project_path
    pkg = resolve_project_path(settings, pid, get_project(settings, pid).get("aieng_file"))
    with zipfile.ZipFile(pkg, "r") as z:
        source_after = z.read("geometry/source.py").decode("utf-8")
    assert "BODY_LENGTH = INNER_LENGTH * 3 + 20  # expression stays editable" in source_after

    rejected = edit_build123d_parameter(
        settings, pid,
        feature_id=target_feature["id"], parameter_name=target_parameter_name,
        new_value="__import__('os').system('echo unsafe')",
        thumbnail=False,
    )
    assert rejected["status"] == "error"
    assert rejected["code"] == "invalid_parameter_expression"
    with zipfile.ZipFile(pkg, "r") as z:
        source_after_rejected = z.read("geometry/source.py").decode("utf-8")
    assert source_after_rejected == source_after


def test_edit_build123d_integer_count_reports_topology_change(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import edit_build123d_parameter, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "param-edit-hole-count")
    code = (
        "from build123d import *\n"
        "import math\n"
        "PLATE_LENGTH = 90\n"
        "PLATE_WIDTH = 70\n"
        "PLATE_THICKNESS = 8\n"
        "HOLE_COUNT = 4\n"
        "HOLE_RADIUS = 3\n"
        "PATTERN_RADIUS = 25\n"
        "with BuildPart() as bp:\n"
        "    Box(PLATE_LENGTH, PLATE_WIDTH, PLATE_THICKNESS)\n"
        "    for i in range(HOLE_COUNT):\n"
        "        angle = 2 * math.pi * i / HOLE_COUNT\n"
        "        with Locations((PATTERN_RADIUS * math.cos(angle), PATTERN_RADIUS * math.sin(angle), 0)):\n"
        "            Cylinder(HOLE_RADIUS, PLATE_THICKNESS + 2, mode=Mode.SUBTRACT)\n"
        "body = bp.part\n"
        "body.label = 'bolt_plate'\n"
        "result = Compound(children=[body])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    feat = next(
        f for f in out["feature_graph"]["features"]
        if f.get("name") == "bolt_plate" and (f.get("parameters") or {})
    )
    assert any(
        p.get("cad_parameter_name") == "HOLE_COUNT"
        for p in feat["parameters"].values()
        if isinstance(p, dict)
    )

    edited = edit_build123d_parameter(
        settings, pid,
        feature_id=feat["id"], parameter_name="HOLE_COUNT", new_value=6,
        thumbnail=False,
    )

    assert edited["status"] == "ok", edited
    assert edited["topology_changed"] is True
    assert edited["topology_change"]["stale_reference_risk"] is True
    face_change = edited["topology_change"]["entity_id_changes"]["face"]
    assert face_change["before_count"] != face_change["after_count"]


@pytest.mark.parametrize(("parameter", "value", "assignment"), [
    ("width_mm", 10, "GEAR_WIDTH = 10"),
    ("PITCH", 60, "PITCH = 60"),
])
def test_edit_build123d_shared_parameter_requires_explicit_scope_confirmation(
    tmp_path: Path, parameter: str, value: int, assignment: str,
) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import edit_build123d_parameter, execute_build123d_code
    from app.project_io import get_project, resolve_project_path

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "param-edit-shared")
    code = (
        "from build123d import *\n"
        "GEAR_IN_DIA = 30\n"
        "GEAR_OUT_DIA = 50\n"
        "GEAR_WIDTH = 8\n"
        "PITCH = 50\n"
        "OFFSET = 5\n"
        "SPARE = 1\n"
        "origin = Pos(0, OFFSET, 0)\n"
        "gi = origin * Pos(-PITCH / 2, 0, 0) * Cylinder(GEAR_IN_DIA / 2, GEAR_WIDTH); gi.label = 'gear_input'\n"
        "go = origin * Pos(PITCH / 2, 0, 0) * Cylinder(GEAR_OUT_DIA / 2, GEAR_WIDTH); go.label = 'gear_output'\n"
        "result = Compound(children=[gi, go])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    global_feat = next(f for f in out["feature_graph"]["features"] if f.get("type") == "global_params")
    model_feat = next(f for f in out["feature_graph"]["features"] if f.get("type") == "model_params")
    assert model_feat["geometry_refs"] == {}
    assert global_feat["geometry_refs"] == {}
    assert {p["cad_parameter_name"] for p in model_feat["parameters"].values()} == {"SPARE"}
    # OFFSET moves both gears through `origin`.
    assert {p["cad_parameter_name"] for p in global_feat["parameters"].values()} == {"GEAR_WIDTH", "PITCH", "OFFSET"}

    pkg = resolve_project_path(settings, pid, get_project(settings, pid).get("aieng_file"))
    with zipfile.ZipFile(pkg, "r") as z:
        source_before = z.read("geometry/source.py").decode("utf-8")

    rejected = edit_build123d_parameter(
        settings, pid,
        feature_id=global_feat["id"], parameter_name=parameter, new_value=value,
        thumbnail=False,
    )
    assert rejected["status"] == "error"
    assert rejected["code"] == "scope_risk_confirmation_required"
    assert rejected["scope_risk"]["scope"] == "global"
    with zipfile.ZipFile(pkg, "r") as z:
        assert z.read("geometry/source.py").decode("utf-8") == source_before

    edited = edit_build123d_parameter(
        settings, pid,
        feature_id=global_feat["id"], parameter_name=parameter, new_value=value,
        thumbnail=False,
        confirm_scope_risk=True,
    )
    assert edited["status"] == "ok", edited
    assert edited["scope_risk"]["scope"] == "global"
    assert edited["confirm_scope_risk"] is True
    with zipfile.ZipFile(pkg, "r") as z:
        source_after = z.read("geometry/source.py").decode("utf-8")
    assert assignment in source_after


def test_edit_build123d_parameter_invalid_value_preserves_geometry(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import edit_build123d_parameter, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "param-edit-bad")
    code = (
        "from build123d import *\n"
        "BODY_LENGTH = 120\n"
        "body = Box(BODY_LENGTH, 80, 8); body.label = 'base_plate'\n"
        "result = Compound(children=[body])\n"
    )
    execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    feat = next(
        f for f in execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["feature_graph"]["features"]
        if f.get("name") == "base_plate" and (f.get("parameters") or {})
    )
    # 0-length box is geometrically invalid -> build fails, prior geometry preserved
    edited = edit_build123d_parameter(
        settings, pid,
        feature_id=feat["id"], parameter_name="length_mm", new_value=0,
    )
    assert edited["status"] == "error"
    assert edited["code"] in ("execution_failed", "invalid_contract")


# -- F1: organic models skip mechanical heuristics -----------------------------

def test_feature_graph_organic_skips_mechanical_heuristics() -> None:
    from app.cad_generation import _topology_to_feature_graph

    # Two cylinders of equal radius would normally trip the bolt-pattern heuristic.
    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "arm_L", "bounding_box": [-50, -10, 0, -30, 10, 200]},
        {"type": "solid", "id": "b2", "name": "arm_R", "bounding_box": [30, -10, 0, 50, 10, 200]},
        {"type": "face", "id": "f1", "body_id": "b1", "surface_type": "cylinder", "radius": 20.0},
        {"type": "face", "id": "f2", "body_id": "b2", "surface_type": "cylinder", "radius": 20.0},
        {"type": "face", "id": "f3", "body_id": "b1", "surface_type": "plane",
         "normal": [0, 0, -1], "center": [-40, 0, 0], "area": 1200, "bounding_box": [-50, -10, 0, -30, 10, 0]},
    ]}
    src = "from build123d import *\narm_L = capsule(20, 160)\nresult = Compound(children=[arm_L])\n"
    fg = _topology_to_feature_graph(topo, source_code=src, model_kind="auto")
    types = {f["type"] for f in fg["features"]}
    assert fg["model_kind"] == "organic"
    assert "mounting_hole" not in types and "mounting_hole_pattern" not in types
    assert "base_plate" not in types


def test_feature_graph_mechanical_keeps_heuristics() -> None:
    from app.cad_generation import _topology_to_feature_graph

    topo = {"entities": [
        {"type": "solid", "id": "b1", "name": "base_plate", "bounding_box": [0, 0, 0, 100, 60, 8]},
        {"type": "face", "id": "f1", "body_id": "b1", "surface_type": "cylinder", "radius": 5.0},
        {"type": "face", "id": "f2", "body_id": "b1", "surface_type": "cylinder", "radius": 5.0},
    ]}
    fg = _topology_to_feature_graph(topo, model_kind="auto")
    assert fg["model_kind"] == "mechanical"
    assert any(f["type"] in ("mounting_hole", "mounting_hole_pattern") for f in fg["features"])


# -- F2: remove / replace a named part (real build123d) ------------------------

def _ironman_stub_code() -> str:
    return (
        "from build123d import *\n"
        "torso = lofted_stack([(0,300,200),(400,360,220)], label='torso', color=(0.7,0.1,0.1))\n"
        "head = Sphere(80).moved(Location((0,0,520))); head.label='head'; head.color=Color(0.85,0.66,0.12)\n"
        "arm_L = capsule(40, 200, label='arm_L').moved(Location((-220,0,300)))\n"
        "result = Compound(children=[torso, head, arm_L])\n"
    )


def test_remove_part_drops_named_part(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, remove_build123d_part
    from app.project_io import (
        _read_revalidation_status, _record_solver_validation_in_package, get_project, resolve_project_path,
    )

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "ironman-remove")
    execute_build123d_code(settings, pid, {"code": _ironman_stub_code(), "thumbnail": False})
    pkg = resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
    _record_solver_validation_in_package(pkg, run_id="baseline")

    out = remove_build123d_part(settings, pid, label="head")
    assert out["status"] == "ok"
    assert "head" not in out["named_parts"]
    assert sorted(out["named_parts"]) == ["arm_L", "torso"]
    assert "head" in out["regression_diff"]["removed"]
    diff = out["last_edit_diff"]
    assert (diff["from_revision_id"], diff["to_revision_id"]) == ("0", "1")
    assert diff["removed_face_count"] > 0
    assert [(f["kind"], f["part"]) for f in diff["facts"]] == [("part_removed", "head")]
    status = _read_revalidation_status(pkg)
    assert status["last_validated_geometry_revision"] == 0
    assert status["requires_revalidation"] is True
    assert status["triggering_tool"] == diff["tool"] == "cad.remove_part"


def test_remove_part_unknown_label_errors(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, remove_build123d_part

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "ironman-remove-bad")
    execute_build123d_code(settings, pid, {"code": _ironman_stub_code(), "thumbnail": False})

    out = remove_build123d_part(settings, pid, label="cape")
    assert out["status"] == "error"
    assert out["code"] == "part_not_found"
    assert "head" in out["available_parts"]


def test_replace_part_swaps_named_part(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, replace_build123d_part

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "ironman-replace")
    execute_build123d_code(settings, pid, {"code": _ironman_stub_code(), "thumbnail": False})

    # swap the spherical head for a taller lofted helmet, same label
    new_head = (
        "from build123d import *\n"
        "result = lofted_stack([(440,150,170),(560,90,110)], label='head', color=(0.85,0.66,0.12))\n"
    )
    out = replace_build123d_part(settings, pid, label="head", code=new_head)
    assert out["status"] == "ok"
    assert sorted(out["named_parts"]) == ["arm_L", "head", "torso"]
    # head changed, torso/arm should not be collateral
    assert out["regression_diff"]["collateral_parts"] == []


def test_replace_part_world_moves_and_replays(tmp_path: Path) -> None:
    bd = pytest.importorskip("build123d")
    from app import runtime, snapshots
    from app.cad_generation import execute_build123d_code
    from app.project_io import get_project, project_dir

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid = _make_project(settings, "translate")
    code = """from build123d import *
arm = Pos(10, 4, 1) * Rot(0, 0, 90) * Box(2, 4, 6)
arm.label = "arm's tip"
base = Box(1, 1, 1)
base.label = "base"
result = Compound(children=[arm, base])
"""
    assert execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["status"] == "ok"
    pkg = project_dir(settings, pid) / get_project(settings, pid)["aieng_file"]
    with zipfile.ZipFile(pkg) as zf:
        original = zf.read("geometry/source.py")
    tool = next(t for t in runtime.list_tools_for_mcp() if t["name"] == "cad.replace_part")
    assert "translation_mm" in tool["description"]
    assert "rotation" in tool["description"]
    assert set(tool["input_schema"]["properties"]["rotation"]["required"]) == {"pivot_mm", "axis", "angle_deg"}
    assert "code" not in tool["input_schema"]["required"]
    args = {"project_id": pid, "label": "arm's tip", "thumbnail": False, "response_detail": "compact"}
    # +120 degrees around (1,1,1) cycles offsets (x,y,z) -> (z,x,y) relative to the pivot.
    moves = [
        ({"translation_mm": [2, -3, 0.5]}, (12, 1, 1.5), (4, 2, 6)),
        ({"translation_mm": [-1, 2, 1]}, (11, 3, 2.5), (4, 2, 6)),
        ({"rotation": {"pivot_mm": [1, 2, 3], "axis": [1, 1, 1], "angle_deg": 120}}, (0.5, 12, 4), (6, 4, 2)),
        ({"translation_mm": [1, 0, 0]}, (1.5, 12, 4), (6, 4, 2)),
        ({"rotation": {"pivot_mm": [1, 2, 3], "axis": [0, 0, 2], "angle_deg": -90}}, (11, 1.5, 4), (4, 6, 2)),
    ]
    for i, (move, center, size) in enumerate(moves):
        out = runtime.invoke_tool("cad.replace_part", {**args, **move})
        assert out["status"] == "ok", out
        assert sorted(out["named_parts"]) == ["arm's tip", "base"]
        # Initial pre-edit snapshot plus one post-edit snapshot per move.
        assert snapshots.list_snapshots(settings, pid)["count"] == i + 2
        step = tmp_path / f"move{i}.step"
        with zipfile.ZipFile(pkg) as zf:
            assert zf.read("geometry/source.py").startswith(original)
            step.write_bytes(zf.read("geometry/generated.step"))
        base, arm = sorted(bd.import_step(step).solids(), key=lambda s: s.volume)
        assert tuple(base.center()) == pytest.approx((0, 0, 0))
        assert tuple(arm.center()) == pytest.approx(center)
        assert tuple(arm.bounding_box().size) == pytest.approx(size)


def test_replace_part_rejects_invalid_moves_without_writes(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app import runtime, snapshots
    from app.cad_generation import execute_build123d_code
    from app.project_io import get_project, project_dir

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid = _make_project(settings, "reject-translate")
    code = """from build123d import *
a, b, c = Box(1, 1, 1), Pos(3, 0, 0) * Box(1, 1, 1), Pos(6, 0, 0) * Box(1, 1, 1)
a.label = b.label = "duplicate"
c.label = "tip"
result = Pos(1, 2, 3) * Compound(children=[a, b, c])
"""
    assert execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})["status"] == "ok"
    pkg = project_dir(settings, pid) / get_project(settings, pid)["aieng_file"]
    original = pkg.read_bytes()
    move = {"translation_mm": [1, 2, 3]}
    rotation = {"pivot_mm": [1, 2, 3], "axis": [0, 0, 1], "angle_deg": 30}
    turn = {"rotation": rotation}
    for extra, error in [
        ({}, "missing_code"),
        ({**turn, **move}, "invalid_rotation"),
        ({**turn, "code": "result = Box(1,1,1)"}, "invalid_rotation"),
        ({**turn, "frame": "local"}, "invalid_rotation"),
        ({**turn, "label": "missing"}, "part_not_found"),
        ({**turn, "label": "duplicate"}, "invalid_rotation"),
        (turn, "execution_failed"),  # transformed parent
        *[({"rotation": v}, "invalid_rotation") for v in (
            None, [], {"axis": [0, 0, 1], "angle_deg": 30}, {**rotation, "frame": "local"},
            {**rotation, "pivot_mm": [1, 2]}, {**rotation, "pivot_mm": [0, float("nan"), 1]},
            {**rotation, "axis": [0, 0, 0]}, {**rotation, "axis": [0, float("inf"), 1]},
            {**rotation, "angle_deg": True}, {**rotation, "angle_deg": float("-inf")},
        )],
        ({**move, "code": "result = Box(1,1,1)"}, "invalid_translation"),
        ({**move, "frame": "local"}, "invalid_translation"),
        ({**move, "label": "missing"}, "part_not_found"),
        ({**move, "label": "duplicate"}, "invalid_translation"),
        (move, "execution_failed"),  # transformed parent
        *[({"translation_mm": v}, "invalid_translation") for v in (
            [1, 2], [1, 2, 3, 4], "123", [True, 2, 3], [1, "2", 3], [1, 2, float("inf")],
        )],
    ]:
        out = runtime.invoke_tool("cad.replace_part", {"project_id": pid, "label": "tip", **extra})
        assert out["status"] == "error" and out["code"] == error, (extra, out)
    assert pkg.read_bytes() == original
    assert snapshots.list_snapshots(settings, pid)["count"] == 0


def test_replace_part_contract_requires_result(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code, replace_build123d_part

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "ironman-replace-bad")
    execute_build123d_code(settings, pid, {"code": _ironman_stub_code(), "thumbnail": False})

    out = replace_build123d_part(settings, pid, label="head", code="x = Sphere(50)")
    assert out["status"] == "error"
    assert out["code"] == "contract_violation"


# -- free-form faces carry a proxy normal (CAE face-binding fix) ---------------

def test_freeform_faces_get_proxy_normal(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import _execute_build123d_code

    # capsule = sphere caps + cylinder -> all free-form / curved faces
    _step, _stl, _glb, topo, _mesh_meta = _execute_build123d_code(
        "arm = capsule(20, 80, label='arm')\nresult = Compound(children=[arm])\n"
    )
    freeform_faces = [
        e for e in topo["entities"]
        if e.get("type") == "face" and e.get("freeform") is True
    ]
    assert freeform_faces, "capsule should produce curved/free-form faces"
    # every free-form face now carries a proxy normal + freeform flag so CAE can bind it
    for f in freeform_faces:
        assert f.get("freeform") is True
        assert f.get("normal") and len(f["normal"]) == 3


# -- agent builds populate the UI viewer asset (web_asset) ---------------------

def test_execute_build123d_publishes_web_asset(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code
    from app.main import get_project, project_dir

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "viewer-asset")
    code = "from build123d import *\nresult = Box(40, 40, 10)\n"
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    # the build must point web_asset at viewer/model.* so the UI viewer loads it
    project = get_project(settings, pid)
    assert project.get("web_asset"), "web_asset must be set so the UI viewer can load the model"
    assert project.get("web_asset_format") in ("glb", "stl")
    viewer_file = project_dir(settings, pid) / project["web_asset"]
    assert viewer_file.exists() and viewer_file.stat().st_size > 0


# -- project discoverability: auto-naming + named_parts + part search ----------

def test_derive_project_name_prefixed_assembly() -> None:
    from app.cad_generation import _derive_project_name
    # parts sharing prefixes (an assembly) -> "Optimus + Bee"
    assert _derive_project_name(["optimus_torso", "optimus_head", "bee_torso", "bee_head"]) == "Optimus + Bee"


def test_derive_project_name_flat_falls_back_to_count() -> None:
    from app.cad_generation import _derive_project_name
    # flat labels with no shared scheme -> count-based fallback (agent should pass `name`)
    flat = ["torso", "windshield", "grille", "waist", "neck", "head"]
    assert _derive_project_name(flat) == "6-part model"
    assert _derive_project_name([]) is None


def test_is_placeholder_project_name() -> None:
    from app.cad_generation import _is_placeholder_project_name
    assert _is_placeholder_project_name("STEP workbench project")
    assert _is_placeholder_project_name("  untitled project ")
    assert _is_placeholder_project_name("")
    assert not _is_placeholder_project_name("Optimus + Bumblebee")
    assert not _is_placeholder_project_name("Iron Man Mark III")


def test_named_parts_from_package_reads_feature_graph(tmp_path: Path) -> None:
    from app.cad_generation import _named_parts_from_package
    pkg = tmp_path / "m.aieng"
    fg = {"features": [
        {"type": "named_part", "name": "base_plate"},
        {"type": "named_part", "name": "rib_main"},
        {"type": "loft", "name": "Loft"},  # non-part feature ignored
    ]}
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("graph/feature_graph.json", json.dumps(fg))
    assert _named_parts_from_package(pkg) == ["base_plate", "rib_main"]


def test_named_parts_from_package_falls_back_to_topology(tmp_path: Path) -> None:
    from app.cad_generation import _named_parts_from_package
    pkg = tmp_path / "m.aieng"
    topo = {"entities": [
        {"type": "solid", "name": "body_a"},
        {"type": "solid", "name": "body_b"},
        {"type": "face"},
    ]}
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps(topo))
    assert _named_parts_from_package(pkg) == ["body_a", "body_b"]


def test_find_projects_by_part_tool(tmp_path: Path) -> None:
    from app.runtime_tool_schemas import get_schema
    schema = get_schema("aieng.find_projects_by_part")
    assert schema and "query" in schema["properties"]


# -- Shape IR: post-execution provenance reconciliation -----------------------

def test_reconcile_shape_ir_provenance_refreshes_registry_and_manifest(tmp_path: Path) -> None:
    """After Shape IR source executes, object_registry is rebuilt against the
    real executed ids and the conversion manifest is stamped  no dangling
    projected slug references remain."""
    from app.cad_generation import reconcile_shape_ir_provenance

    pkg = tmp_path / "m.aieng"
    projected_registry = {"objects": [{"id": "body_helmet_shell", "kind": "topology_entity"}], "relationships": []}
    manifest = {
        "format_version": "0.1",
        "converter": {"converter_id": "shape_ir_reference"},
        "coverage_categories": [{"category": "geometry", "status": "inferred"}],
    }
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("objects/object_registry.json", json.dumps(projected_registry))
        zf.writestr("provenance/conversion_manifest.json", json.dumps(manifest))
        zf.writestr("geometry/source.py", "x = 1\n")
        zf.writestr("geometry/generated.step", "ISO-10303-21;\nEND-ISO-10303-21;\n")

    topo = {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid", "name": "helmet"},
            {"id": "face_001", "type": "face", "body_id": "body_001"},
        ],
    }
    fg = {"features": [{
        "id": "feat_body_001", "type": "named_part", "name": "helmet",
        "geometry_refs": {"entities": ["body_001"], "faces": ["face_001"]},
    }]}

    reconcile_shape_ir_provenance(pkg, topo, fg, executed_at="2026-01-01T00:00:00Z")

    with zipfile.ZipFile(pkg) as zf:
        reg = json.loads(zf.read("objects/object_registry.json"))
        man = json.loads(zf.read("provenance/conversion_manifest.json"))

    ids = {o["id"] for o in reg["objects"]}
    assert "body_001" in ids and "feat_body_001" in ids
    assert "body_helmet_shell" not in ids  # projected slug id is gone
    assert all(o["status"] == "compiled_and_executed" for o in reg["objects"])
    assert man["geometry_execution"]["executed"] is True
    assert man["geometry_execution"]["real_geometry"] is True
    assert man["geometry_execution"]["executed_at_utc"] == "2026-01-01T00:00:00Z"


# -- implicit SDF runner (Shape IR representation: implicit_sdf) ---------------

def test_mesh_feature_graph_reads_representation_from_topology() -> None:
    from app.cad_generation import _mesh_feature_graph
    topo = {
        "metadata": {"representation": "manifold_mesh", "extractor": "ManifoldRunner"},
        "entities": [
            {"id": "body_001", "type": "solid", "name": "manifold_body", "face_ids": ["face_001"]},
            {"id": "face_001", "type": "face", "body_id": "body_001"},
        ],
    }
    fg = _mesh_feature_graph(topo)
    assert len(fg["features"]) == 1
    feat = fg["features"][0]
    assert feat["type"] == "named_part" and feat["id"] == "feat_body_001"
    assert "body_001" in feat["geometry_refs"]["entities"]
    assert "face_001" in feat["geometry_refs"]["faces"]
    # representation/recognizer flow through from the topology the runner wrote
    assert fg["metadata"]["representation"] == "manifold_mesh"
    assert fg["metadata"]["recognizer"] == "ManifoldRunner"


def test_execute_sdf_code_meshes_a_field() -> None:
    """End-to-end SDF run: meshes a field to STL + GLB and projects mesh topology.
    Skips where the SDF runtime isn't installed (runs in aieng311/CI)."""
    pytest.importorskip("sdf")
    pytest.importorskip("trimesh")
    from app.cad_generation import _execute_sdf_code
    src = "from sdf import *\nf = sphere(10) | sphere(8).translate((0, 0, 12))\n"
    stl, glb, topo = _execute_sdf_code(src, timeout=120, samples=2 ** 15)
    assert len(stl) > 0 and len(glb) > 0
    assert topo["metadata"]["extractor"] == "SDFRunner"
    assert topo["metadata"]["representation"] == "implicit_sdf"
    faces = [e for e in topo["entities"] if e.get("type") == "face"]
    assert faces and faces[0]["surface_type"] == "freeform"


def test_execute_manifold_code_meshes_a_solid() -> None:
    """End-to-end Manifold run: CSG -> mesh STL + GLB + region topology.
    Skips where manifold3d isn't installed (runs in aieng311/CI)."""
    pytest.importorskip("manifold3d")
    pytest.importorskip("trimesh")
    from app.cad_generation import _execute_manifold_code
    src = (
        "from manifold3d import Manifold\n"
        "result = Manifold.sphere(10.0) - Manifold.cube((6.0, 6.0, 6.0), True).translate((0, 0, 6))\n"
    )
    stl, glb, topo = _execute_manifold_code(src, timeout=120)
    assert len(stl) > 0 and len(glb) > 0
    assert topo["metadata"]["extractor"] == "ManifoldRunner"
    assert topo["metadata"]["representation"] == "manifold_mesh"
    faces = [e for e in topo["entities"] if e.get("type") == "face"]
    assert faces and faces[0]["surface_type"] == "mesh_region"


def test_execute_nurbs_source_builds_brep_face() -> None:
    """nurbs_brep compiles to build123d+OCP source that builds a real B-Rep NURBS
    face (surface_type 'bspline') and exports STEP. Runs in aieng311 (build123d+OCP)."""
    pytest.importorskip("build123d")
    from aieng.converters.shape_ir_nurbs import compile_shape_ir_to_nurbs_source
    from app.cad_generation import _execute_build123d_code

    payload = {"representation": "nurbs_brep", "parts": [
        {"id": "patch", "type": "nurbs_surface", "control_net": [
            [[0, 0, 0], [10, 0, 5], [20, 0, 0]],
            [[0, 10, 5], [10, 10, -4], [20, 10, 5]],
            [[0, 20, 0], [10, 20, 5], [20, 20, 0]],
        ]},
    ]}
    src = compile_shape_ir_to_nurbs_source(payload)
    step, _stl, _glb, topo, _mesh_meta = _execute_build123d_code(src, timeout=120)
    assert len(step) > 0
    faces = [e for e in topo.get("entities", []) if e.get("type") == "face"]
    assert faces, "NURBS surface must yield at least one B-Rep face"
    assert any(f.get("surface_type") == "bspline" for f in faces)


# -- cad.search_reference_image (Wikimedia Commons) ---------------------------

def _fake_urlopen_json(payload: dict) -> MagicMock:
    """Build a urlopen() return value usable as a context manager yielding JSON."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    cm = MagicMock()
    cm.__enter__.return_value = resp
    cm.__exit__.return_value = False
    return cm


def test_search_wikimedia_images_filters_svg_and_ranks_by_index() -> None:
    from app import cad_generation as cg

    api_payload = {
        "query": {
            "pages": {
                "20": {  # higher index -> ranked second
                    "title": "File:Plane B.jpg",
                    "index": 2,
                    "imageinfo": [{
                        "mime": "image/jpeg",
                        "thumburl": "https://upload.wikimedia.org/b_thumb.jpg",
                        "url": "https://upload.wikimedia.org/b_full.jpg",
                        "thumbwidth": 1024, "thumbheight": 600,
                        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Plane_B.jpg",
                    }],
                },
                "10": {  # lower index -> ranked first
                    "title": "File:Plane A.png",
                    "index": 1,
                    "imageinfo": [{
                        "mime": "image/png",
                        "thumburl": "https://upload.wikimedia.org/a_thumb.png",
                        "url": "https://upload.wikimedia.org/a_full.png",
                        "thumbwidth": 1024, "thumbheight": 700,
                        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Plane_A.png",
                    }],
                },
                "30": {  # SVG must be filtered out
                    "title": "File:Plane C.svg",
                    "index": 3,
                    "imageinfo": [{
                        "mime": "image/svg+xml",
                        "url": "https://upload.wikimedia.org/c.svg",
                        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Plane_C.svg",
                    }],
                },
            }
        }
    }
    with patch("urllib.request.urlopen", return_value=_fake_urlopen_json(api_payload)):
        candidates = cg._search_wikimedia_images("airplane")

    assert [c["title"] for c in candidates] == ["File:Plane A.png", "File:Plane B.jpg"]
    assert candidates[0]["url"] == "https://upload.wikimedia.org/a_thumb.png"  # thumb preferred
    assert candidates[0]["page_url"].endswith("File:Plane_A.png")


def test_search_reference_image_attaches_best_match() -> None:
    from app import cad_generation as cg

    candidates = [
        {"title": "File:A.jpg", "url": "https://x/a.jpg", "width": 1024, "height": 700,
         "mime": "image/jpeg", "page_url": "https://commons.wikimedia.org/wiki/File:A.jpg"},
    ]
    attach_result = {"status": "ok", "width": 800, "height": 547, "byte_size_kb": 42.0}
    with (
        patch.object(cg, "_search_wikimedia_images", return_value=candidates),
        patch.object(cg, "set_reference_image", return_value=attach_result) as mock_set,
    ):
        out = cg.search_reference_image(None, "proj1", {"query": "Boeing 747 side view"})

    assert out["status"] == "ok"
    assert out["attached"] is True
    assert out["matched_url"] == "https://x/a.jpg"
    assert out["page_url"].endswith("File:A.jpg")
    assert out["byte_size_kb"] == 42.0
    assert out["candidates_considered"] == 1
    # Delegates the fetch/store to set_reference_image with the resolved URL.
    assert mock_set.call_args.args[2]["image_url"] == "https://x/a.jpg"


def test_search_reference_image_falls_back_to_next_candidate() -> None:
    from app import cad_generation as cg

    candidates = [
        {"title": "File:Dead.jpg", "url": "https://x/dead.jpg", "page_url": "p1"},
        {"title": "File:Good.jpg", "url": "https://x/good.jpg", "page_url": "p2"},
    ]
    results = [
        {"status": "error", "code": "fetch_failed", "message": "404"},
        {"status": "ok", "width": 800, "height": 600, "byte_size_kb": 30.0},
    ]
    with (
        patch.object(cg, "_search_wikimedia_images", return_value=candidates),
        patch.object(cg, "set_reference_image", side_effect=results),
    ):
        out = cg.search_reference_image(None, "proj1", {"query": "thing"})

    assert out["status"] == "ok"
    assert out["matched_url"] == "https://x/good.jpg"


def test_search_reference_image_no_results() -> None:
    from app import cad_generation as cg

    with patch.object(cg, "_search_wikimedia_images", return_value=[]):
        out = cg.search_reference_image(None, "proj1", {"query": "asdfqwerty nonexistent"})
    assert out["status"] == "no_results"
    assert "proceed without a reference" in out["message"].lower()


def test_search_reference_image_search_failure_is_graceful() -> None:
    from app import cad_generation as cg

    with patch.object(cg, "_search_wikimedia_images", side_effect=OSError("network down")):
        out = cg.search_reference_image(None, "proj1", {"query": "thing"})
    assert out["status"] == "error"
    assert out["code"] == "search_failed"


def test_search_reference_image_validates_input() -> None:
    from app import cad_generation as cg

    assert cg.search_reference_image(None, "p", {"query": "   "})["code"] == "missing_query"
    bad_source = cg.search_reference_image(None, "p", {"query": "x", "source": "bing"})
    assert bad_source["code"] == "unsupported_source"


# -- cad.design_review (critique + structure + fix targets) -------------------

def test_design_review_symmetry_findings_from_report() -> None:
    from app import cad_generation as cg

    report = {
        "symmetry": [
            {"pair": ["arm_L", "arm_R"], "ok": False, "mirror_axis": "x", "align_residual_mm": 12.0},
            {"pair": ["leg_L", "leg_R"], "ok": True, "mirror_axis": "x"},  # ignored
            {"part": "ear_L", "expected_partner": "ear_R", "status": "missing_partner"},
        ]
    }
    findings = cg._symmetry_findings(report)
    rules = [f["rule"] for f in findings]
    assert rules == ["broken_symmetry"]  # Only the measured mismatch.
    assert all(f["severity"] == "medium" and f["category"] == "structure" for f in findings)
    assert "arm_L / arm_R" in findings[0]["feature"]


def test_design_review_spatial_findings_from_report() -> None:
    from app import cad_generation as cg

    report = {
        "spatial_relationships": [
            {
                "parts": ["shaft", "housing"],
                "status": "deep_overlap",
                "overlap_ratio_of_smaller": 0.8,
            },
            {
                "parts": ["bearing", "housing"],
                "status": "contained_in_hollow",
                "relationship": "housing contains bearing",
            },
            {
                "parts": ["insert", "block"],
                "status": "contained",
                "relationship": "block contains insert",
            },
        ]
    }

    findings = cg._spatial_findings(report)

    rules = [f["rule"] for f in findings]
    assert rules == ["bbox_interference", "contained_part"]
    assert findings[0]["severity"] == "high"
    assert findings[1]["severity"] == "medium"


def _param_entry(cad_name: str, tokens: set[str], **kw) -> dict:
    base = {
        "feature_id": kw.get("feature_id", "f1"), "feature_name": "global_params",
        "feature_type": "global_params", "scope": "global",
        "parameter_name": kw.get("parameter_name", "thickness_mm"),
        "cad_parameter_name": cad_name, "current_value": kw.get("current_value", 2.0),
        "min_value": 1.0, "max_value": 20.0, "search_tokens": sorted(tokens),
    }
    return base


def test_bind_finding_to_parameter_unique_match() -> None:
    from app import cad_generation as cg

    index = [_param_entry("WALL_THICKNESS", {"wall", "thickness"})]
    finding = {"feature": "wall_front", "rule": "min_wall_thickness"}
    target = cg._bind_finding_to_parameter(finding, index)
    assert target["known"] is True
    assert target["cad_parameter_name"] == "WALL_THICKNESS"
    assert target["min_value"] == 1.0 and target["max_value"] == 20.0


def test_bind_finding_to_parameter_ambiguous_lists_candidates() -> None:
    from app import cad_generation as cg

    index = [
        _param_entry("WALL_THICKNESS", {"wall", "thickness"}, feature_id="a", parameter_name="p1"),
        _param_entry("WALL_THICKNESS_2", {"wall", "thickness"}, feature_id="b", parameter_name="p2"),
    ]
    finding = {"feature": "wall", "rule": "min_wall_thickness"}
    target = cg._bind_finding_to_parameter(finding, index)
    assert target["known"] is False
    assert len(target["candidates"]) == 2


def test_bind_finding_to_parameter_no_index_or_no_overlap_is_none() -> None:
    from app import cad_generation as cg

    assert cg._bind_finding_to_parameter({"feature": "wall", "rule": "x"}, None) is None
    index = [_param_entry("BOLT_CIRCLE_DIA", {"bolt", "circle", "dia"})]
    assert cg._bind_finding_to_parameter({"feature": "rib_main", "rule": "min_wall_thickness"}, index) is None


@pytest.mark.parametrize(("offset", "severity", "verdict"), [
    (20, "medium", "skipped"),
    (2, "high", "fails_audit"),
])
def test_design_review_keeps_structural_findings_without_audit(
    tmp_path: Path, offset: int, severity: str, verdict: str,
) -> None:
    from app.cad_generation import design_review
    from app.main import project_dir, save_project
    from app.project_io import get_project

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "review-coverage")
    project = get_project(settings, pid)
    topo = _topo_from([
        ("arm_L", [0, 0, 0, 10, 10, 10]),
        ("arm_R", [offset, 0, 0, offset + 10, 10, 11]),
    ])
    pkg = project_dir(settings, pid) / "coverage.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps(topo))
    project["aieng_file"] = pkg.name
    save_project(settings, project)

    review = design_review(settings, pid, {})
    assert review["critique_verdict"] == "skipped"
    assert review["verdict"] == verdict
    assert review["summary"]["by_severity"][severity] > 0


def test_design_review_merges_critique_and_respects_detail(tmp_path: Path) -> None:
    from app import cad_generation as cg

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "review-merge")  # no geometry -> no package
    fake_crit = {
        "status": "ok", "verdict": "passes_with_notes",
        "findings": [{"id": "find_001", "severity": "low", "category": "manufacturing_rule",
                      "rule": "standard_hole_size", "feature": "h1", "feature_id": "b1",
                      "observation": "non-standard hole", "suggested_fix": "round it"}],
    }
    with patch.object(cg, "critique", return_value=fake_crit):
        full = cg.design_review(settings, pid, {})
        compact = cg.design_review(settings, pid, {"response_detail": "compact"})

    assert full["verdict"] == "passes_with_notes"
    assert full["critique_verdict"] == "passes_with_notes"
    assert full["summary"]["findings_count"] == 1
    assert full["summary"]["actionable_count"] == 0  # no feature graph -> no bound target
    assert "findings" in full and "findings" not in compact  # compact omits the full list
    assert "actions" in compact and "recommendation" in compact


def test_design_review_surfaces_advisory_standard_fastener_plan(tmp_path: Path) -> None:
    from app import cad_generation as cg
    from app.main import project_dir, save_project
    from app.project_io import get_project

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "review-fastener-plan")
    project = get_project(settings, pid)
    pkg_path = project_dir(settings, pid) / "fastener_plan.aieng"
    feature_graph = {
        "features": [
            {"id": "base", "type": "named_part", "name": "base_plate"},
            {
                "id": "hole_m6",
                "type": "mounting_hole",
                "name": "M6 clearance",
                "hole_metadata": {
                    "diameter_mm": 6.6,
                    "depth_mm": 8.0,
                    "hole_depth_kind": "through",
                    "through": True,
                },
            },
        ]
    }
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))
    project["aieng_file"] = "fastener_plan.aieng"
    save_project(settings, project)

    fake_crit = {
        "status": "ok",
        "verdict": "passes",
        "findings": [],
        "fidelity": {"level": "designed", "score": 90, "findings": []},
    }
    with patch.object(cg, "critique", return_value=fake_crit):
        full = cg.design_review(settings, pid, {})
        compact = cg.design_review(settings, pid, {"response_detail": "compact"})

    plan = full["standard_fastener_plan"]
    assert plan["advisory_only"] is True
    assert plan["mutates_geometry"] is False
    assert plan["matched_count"] == 1
    assert plan["plans"][0]["feature_id"] == "hole_m6"
    assert plan["plans"][0]["fastener_spec"]["designation"] == "M6"
    assert full["summary"]["standard_fastener_matches"] == 1
    assert "approval-gated cad.insert_fasteners" in full["recommendation"]
    assert compact["standard_fastener_plan"]["matched_count"] == 1
    assert "plans" not in compact["standard_fastener_plan"]


@pytest.mark.parametrize("case", ["correct", "mismatch", "same_diameter", "stale", "unbound", "shared"])
def test_design_review_drill_target(tmp_path: Path, case: str) -> None:
    from app import cad_generation as cg
    from app.main import project_dir, save_project
    from app.project_io import get_project

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "drill")
    project = get_project(settings, pid)
    topo = _topo_from([("bushing", [0, 0, 0, 30, 30, 12]), ("base_plate", [0, 0, -12, 50, 50, 0])])
    body = topo["entities"][0]["id"]
    topo["entities"].append({"type": "face", "id": "f1", "body_id": body,
                             "surface_type": "cylinder", "radius": 7.2, "cylinder_facing": "inward"})
    graph = {"features": [
        {"type": "named_part", "id": "base", "name": "base_plate", "geometry_refs": {"body": "b1"}},
        {"type": "named_part", "id": "part", "name": "bushing",
         "geometry_refs": {"body": body, "faces": ["f1"]}},
        {"type": "mounting_hole", "id": "h1", "name": "Hole r=7.2mm",
         "geometry_refs": {"faces": ["f1"]}, "parameters": {"hole_diameter_mm": 14.4}},
    ]}
    source = (
        "HOLE_DIAMETER = 24.4\n"
        "BORE_DIAMETER = 14.4\n"
        "base = Box(50,50,12) - Cylinder(HOLE_DIAMETER/2,12)\n"
        "base.label = 'base_plate'\n"
        "part = Cylinder(15,12) - Cylinder(BORE_DIAMETER/2,12)\n"
        "part.label = 'bushing'\n"
    )
    if case == "same_diameter":
        source = source.replace("24.4", "14.4")
    if case == "mismatch":
        source = source.replace("BORE_DIAMETER = 14.4", "").replace("BORE_DIAMETER/2", "7.2")
    cg._enrich_feature_graph_with_source_params(source, graph)
    if case == "stale":
        source = source.replace("14.4", "16.4")
    if case == "unbound":
        source = source.replace("BORE_DIAMETER/2", "7.2")
    if case == "shared":
        source += "part = part - Cylinder(BORE_DIAMETER/2,12)\n"
    pkg = project_dir(settings, pid) / "drill.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps(topo))
        zf.writestr("graph/feature_graph.json", json.dumps(graph))
        zf.writestr("geometry/source.py", source)
    project["aieng_file"] = pkg.name
    save_project(settings, project)

    review = cg.design_review(settings, pid, {})
    hole = next(f for f in review["findings"] if f["rule"] == "standard_hole_size")
    assert "14.40mm" in hole["observation"]
    actions = [a for a in review["actions"] if a["finding_id"] == hole["id"]]
    if case == "correct":
        assert actions[0]["parameter_target"]["cad_parameter_name"] == "BORE_DIAMETER"
        assert hole["parameter_target"]["current_value"] == 14.4
    else:
        assert "parameter_target" not in hole
        assert not actions


def test_design_review_propagates_critique_error(tmp_path: Path) -> None:
    from app import cad_generation as cg

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "review-err")
    with patch.object(cg, "critique", return_value={"status": "error", "code": "no_package"}):
        out = cg.design_review(settings, pid, {})
    assert out["status"] == "error" and out["code"] == "no_package"


def test_design_review_end_to_end_binds_target_and_flags_symmetry(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import design_review, execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "review-e2e")
    # Thin wall (2mm < 3mm CNC min) with an editable WALL_THICKNESS constant,
    # plus an asymmetric arm pair (different Z extents).
    code = (
        "from build123d import *\n"
        "WALL_THICKNESS = 2\n"
        "wall = Box(40, 40, WALL_THICKNESS); wall.label = 'wall_front'\n"
        "arm_l = Box(5, 5, 40).moved(Location((-30, 0, 0))); arm_l.label = 'arm_L'\n"
        "arm_r = Box(5, 5, 20).moved(Location((30, 0, 0))); arm_r.label = 'arm_R'\n"
        "result = Compound(children=[wall, arm_l, arm_r])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"

    review = design_review(settings, pid, {})
    assert review["status"] == "ok"
    # thin wall is a high-severity manufacturing finding -> fails the audit
    assert review["verdict"] == "fails_audit"
    # symmetry check (which plain critique lacks) flags the mismatched arm pair
    assert any("arm_L" in s for s in review["summary"]["broken_symmetry"])
    # the thin-wall finding is bound to the concrete editable constant
    wall_actions = [
        a for a in review["actions"]
        if a.get("parameter_target", {}).get("cad_parameter_name") == "WALL_THICKNESS"
    ]
    assert wall_actions, "thin-wall finding should bind to WALL_THICKNESS"
    assert wall_actions[0]["parameter_target"]["known"] is True


# -- domain primitives (naca_airfoil / fuselage_profile / wheel / ribbed_plate) -

@pytest.mark.parametrize("snippet", [
    "result = naca_airfoil(120, 14, span=200, label='wing')",
    "result = fuselage_profile(400, 60, label='fuselage')",
    "result = wheel(30, 8, 20, label='wheel')",
    "result = ribbed_plate(120, 80, 6, rib_count=3, label='panel')",
])
def test_domain_primitive_builds_valid_solid(tmp_path: Path, snippet: str) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "primitive")
    code = "from build123d import *\n" + snippet + "\n"
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    # a real solid with faces was produced (the helper geometry is valid)
    assert out["topology_summary"]["bounding_box"] is not None
    assert out["topology_summary"]["face_count"] > 0


@pytest.mark.parametrize("snippet,part_label", [
    ("result = tube(12, 8, 40, label='bushing')", "bushing"),
    ("result = tube(10, 6, 30, axis='X', label='sleeve')", "sleeve"),
    ("result = hex_prism(13, 8, label='nut_blank')", "nut_blank"),
    ("result = chamfered_box(60, 40, 20, 4, label='housing')", "housing"),
    ("result = chamfered_box(60, 40, 20, 3, edges='vertical', label='housing')", "housing"),
    ("result = l_bracket(80, 40, 60, 6, label='bracket')", "bracket"),
    ("result = l_bracket(80, 40, 60, 6, fillet_radius=4, label='bracket')", "bracket"),
])
def test_mechanical_helper_builds_named_part(tmp_path: Path, snippet: str, part_label: str) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "mech-helper")
    code = "from build123d import *\n" + snippet + "\n"
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    assert out["topology_summary"]["bounding_box"] is not None
    assert out["topology_summary"]["face_count"] > 0
    assert part_label in out["named_parts"], out["named_parts"]


def test_tapered_cylinder_template_accepts_axis_argument() -> None:
    from app.cad_generation import _RUNNER_TEMPLATE

    assert 'def tapered_cylinder(bottom_radius, top_radius, height, axis="Z", label=None, color=None):' in _RUNNER_TEMPLATE
    assert 'if a == "X":' in _RUNNER_TEMPLATE
    assert "part = part.rotate(Axis.Y, 90)" in _RUNNER_TEMPLATE
    assert 'elif a == "Y":' in _RUNNER_TEMPLATE
    assert "part = part.rotate(Axis.X, 90)" in _RUNNER_TEMPLATE


def test_tapered_cylinder_axis_x_orients_height_along_x(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "tapered-axis")
    out = execute_build123d_code(
        settings,
        pid,
        {
            "code": "from build123d import *\nresult = tapered_cylinder(5, 8, 40, axis='X', label='nozzle')\n",
            "thumbnail": False,
        },
    )

    assert out["status"] == "ok", out
    bbox = out["topology_summary"]["bounding_box"]
    size = [round(float(bbox[i + 3]) - float(bbox[i]), 1) for i in range(3)]
    assert size[0] == pytest.approx(40.0, abs=0.2)
    assert size[1] == pytest.approx(16.0, abs=0.2)
    assert size[2] == pytest.approx(16.0, abs=0.2)


def test_tube_is_hollow(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "tube-hollow")
    # A hollow tube has an inner + outer cylindrical wall -> more faces than a solid rod.
    solid = execute_build123d_code(
        settings, _make_project(settings, "rod"),
        {"code": "from build123d import *\nresult = Cylinder(12, 40); result.label='rod'\n", "thumbnail": False},
    )
    hollow = execute_build123d_code(
        settings, pid,
        {"code": "from build123d import *\nresult = tube(12, 8, 40, label='bushing')\n", "thumbnail": False},
    )
    assert hollow["status"] == "ok" and solid["status"] == "ok"
    assert hollow["topology_summary"]["face_count"] > solid["topology_summary"]["face_count"]


def test_invalid_tube_radii_is_a_clean_error(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "tube-bad")
    out = execute_build123d_code(
        settings, pid,
        {"code": "from build123d import *\nresult = tube(8, 12, 40, label='bad')\n", "thumbnail": False},
    )
    # inner >= outer raises ValueError inside the runner -> surfaced as an error, not a crash.
    assert out["status"] == "error"


def test_fuselage_primitive_marks_model_organic(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "organic-primitive")
    code = "from build123d import *\nresult = fuselage_profile(400, 60, label='fuselage')\n"
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok", out
    # organic helper hint -> mechanical heuristics are skipped
    assert out["feature_graph"]["model_kind"] == "organic"


# -- category starter templates produce code that actually builds -------------

@pytest.mark.parametrize("message,expect_parts", [
    ("model an airplane, fuselage length 500mm", {"fuselage", "wing", "tail_fin"}),
    ("design a car body 420x180x140mm", {"body", "wheel_1", "wheel_4"}),
    ("make a 200mm pulley wheel", {"wheel"}),
])
def test_category_template_code_builds(tmp_path: Path, message: str, expect_parts: set) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code
    from app.cad_skill_planner import plan_build123d_skill

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "starter")
    plan = plan_build123d_skill({"project_id": pid, "message": message})
    assert plan["status"] == "ready", plan
    exec_input = plan["proposed_input"]
    out = execute_build123d_code(settings, pid, {"code": exec_input["code"], "thumbnail": False})
    assert out["status"] == "ok", out
    assert expect_parts.issubset(set(out["named_parts"])), (expect_parts, out["named_parts"])
    # organic family -> mechanical heuristics skipped
    assert out["feature_graph"]["model_kind"] == "organic"


def test_execute_response_always_includes_geometry_report_summary(tmp_path: Path) -> None:
    """geometry_report_summary is a stable one-liner in BOTH detail modes."""
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "summary-contract")
    code = "from build123d import *\nbody = Box(40, 40, 10); body.label='base'\nresult = Compound(children=[body])\n"

    full = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False, "response_detail": "full"})
    compact = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False, "response_detail": "compact"})
    for out in (full, compact):
        assert out["status"] == "ok", out
        assert isinstance(out["geometry_report_summary"], str)
        assert out["geometry_report_summary"].startswith("geometry:")
    # full mode keeps the rich dict under geometry_report; compact collapses it to the summary
    assert isinstance(full["geometry_report"], dict)
    assert isinstance(compact["geometry_report"], str)


# -- cache hardening tests (#25) ----------------------------------------------


def test_concurrent_cache_writes_produce_one_valid_entry(tmp_path: Path) -> None:
    """Two threads writing the same cache key must produce exactly one valid entry."""
    from concurrent.futures import ThreadPoolExecutor
    from app import cad_generation

    settings = _make_settings(tmp_path)
    code = "from build123d import *\nresult = Box(1, 1, 1)"
    cache_key, _ = cad_generation._build123d_cache_key(
        code=code, mode="replace", model_kind="auto",
    )
    calls = 0

    def _counting_executor(c, timeout=60):
        nonlocal calls
        calls += 1
        return _FAKE_STEP, _FAKE_STL, _FAKE_GLB, dict(_SAMPLE_TOPOLOGY), None

    def _write_once():
        return cad_generation._execute_build123d_cached(
            settings, code, mode="replace", model_kind="auto",
        )

    # Patch ONCE, outside the worker threads. unittest.mock.patch is not
    # thread-safe: entering/exiting it concurrently in two threads can restore
    # the FIRST thread's mock instead of the real function, permanently
    # replacing _execute_build123d_code for the rest of the pytest process.
    # That leak made every later non-streaming build in the suite return
    # _SAMPLE_TOPOLOGY — the cross-test contamination behind the intermittent
    # test_stale_proposal_is_rejected_without_mutating_package failure
    # (full-suite Windows runs only, where thread startup is slow enough for
    # the enter/exit windows to interleave).
    with patch("app.cad_generation._execute_build123d_code", side_effect=_counting_executor):
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_write_once)
            f2 = pool.submit(_write_once)
            r1 = f1.result(timeout=30)
            r2 = f2.result(timeout=30)

    assert "step_bytes" in r1
    assert "step_bytes" in r2
    # The underlying executor should have been invoked exactly once.
    assert calls == 1
    # Both threads must receive the same cached result (cache coherence).
    assert r1["step_bytes"] == r2["step_bytes"]
    assert r1["topo"] == r2["topo"]
    # The cache entry must be complete and readable.
    cached = cad_generation._read_build123d_cache(settings, cache_key)
    assert cached is not None
    assert cached["step_bytes"] == _FAKE_STEP


def test_corrupt_cache_entry_removed_on_read(tmp_path: Path) -> None:
    """A cache entry missing required files is treated as a miss and removed."""
    from app import cad_generation

    settings = _make_settings(tmp_path)
    code = "from build123d import *\nresult = Box(2, 2, 2)"
    cache_key, _ = cad_generation._build123d_cache_key(
        code=code, mode="replace", model_kind="auto",
    )
    root = cad_generation._build123d_cache_root(settings)
    entry = root / cache_key
    entry.mkdir(parents=True, exist_ok=True)
    # Write only metadata and .complete  missing generated.step, topology_map, etc.
    (entry / "metadata.json").write_text(
        json.dumps({"cache_key": cache_key, "cache_format_version": "1"}), encoding="utf-8",
    )
    (entry / ".complete").write_text("ok", encoding="utf-8")

    assert entry.exists()
    cached = cad_generation._read_build123d_cache(settings, cache_key)
    assert cached is None
    assert not entry.exists()


def test_cache_integrity_wrong_key_removed(tmp_path: Path) -> None:
    """A cache entry whose metadata cache_key does not match the directory name is removed."""
    from app import cad_generation

    settings = _make_settings(tmp_path)
    code = "from build123d import *\nresult = Box(3, 3, 3)"
    cache_key, _ = cad_generation._build123d_cache_key(
        code=code, mode="replace", model_kind="auto",
    )
    root = cad_generation._build123d_cache_root(settings)
    entry = root / cache_key
    entry.mkdir(parents=True, exist_ok=True)
    for name in cad_generation._CACHE_REQUIRED_FILES:
        (entry / name).write_text("{}", encoding="utf-8")
    (entry / ".complete").write_text("ok", encoding="utf-8")
    # Tamper with metadata cache_key
    (entry / "metadata.json").write_text(
        json.dumps({"cache_key": "wrong-key", "cache_format_version": "1"}), encoding="utf-8",
    )

    assert entry.exists()
    cached = cad_generation._read_build123d_cache(settings, cache_key)
    assert cached is None
    assert not entry.exists()


def test_cache_env_limits_override_defaults(tmp_path: Path) -> None:
    """AIENG_CACHE_MAX_ENTRIES and AIENG_CACHE_MAX_BYTES are read from env at import time."""
    import subprocess
    import sys

    script = '''
import os, sys
sys.path.insert(0, r"''' + str(_WORKSPACE_ROOT / "aieng-ui" / "backend") + '''")
os.environ["AIENG_CACHE_MAX_ENTRIES"] = "8"
os.environ["AIENG_CACHE_MAX_BYTES"] = "1048576"
from app.cad_generation import _BUILD123D_CACHE_MAX_ENTRIES, _BUILD123D_CACHE_MAX_BYTES
print(_BUILD123D_CACHE_MAX_ENTRIES, _BUILD123D_CACHE_MAX_BYTES)
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    entries, bytes_val = result.stdout.strip().split()
    assert int(entries) == 8
    assert int(bytes_val) == 1048576


def test_prune_build123d_cache_uses_complete_marker_mtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cache pruning should evict the entry with the oldest completion marker."""
    from app import cad_generation

    root = tmp_path / "cache"
    root.mkdir()
    old_entry = root / "old"
    new_entry = root / "new"
    old_entry.mkdir()
    new_entry.mkdir()
    (old_entry / "payload.bin").write_bytes(b"old")
    (new_entry / "payload.bin").write_bytes(b"new")
    (old_entry / ".complete").write_text("ok", encoding="utf-8")
    (new_entry / ".complete").write_text("ok", encoding="utf-8")
    os.utime(old_entry / ".complete", (1000, 1000))
    os.utime(new_entry / ".complete", (2000, 2000))

    monkeypatch.setattr(cad_generation, "_BUILD123D_CACHE_MAX_ENTRIES", 1)
    monkeypatch.setattr(cad_generation, "_BUILD123D_CACHE_MAX_BYTES", 1024 * 1024)

    cad_generation._prune_build123d_cache(root)

    assert not old_entry.exists()
    assert new_entry.exists()


def test_mutation_path_uses_shared_cache(tmp_path: Path) -> None:
    """_execute_build123d_cached is used by edit/remove/replace and hits on repeats."""
    from app import cad_generation

    settings = _make_settings(tmp_path)
    code = "from build123d import *\nresult = Box(1,1,1)"
    calls = 0

    def _counting_executor(c, timeout=60):
        nonlocal calls
        calls += 1
        return _FAKE_STEP, _FAKE_STL, _FAKE_GLB, dict(_SAMPLE_TOPOLOGY), None

    with patch("app.cad_generation._execute_build123d_code", side_effect=_counting_executor):
        r1 = cad_generation._execute_build123d_cached(settings, code)
        r2 = cad_generation._execute_build123d_cached(settings, code)

    assert r1["cache_hit"] is False
    assert r2["cache_hit"] is True
    assert calls == 1


def test_remove_part_cache_hit_on_repeated_identical_remove(tmp_path: Path) -> None:
    """Repeated identical remove_build123d_part hits the internal cache."""
    from app import cad_generation

    settings = _make_settings(tmp_path)
    code = "from build123d import *\nbody = Box(10,10,10); body.label='body'\nresult = Compound(children=[body])"
    modified = code + cad_generation._REMOVE_PART_SNIPPET.format(label="body")
    calls = 0

    def _counting_executor(c, timeout=60):
        nonlocal calls
        calls += 1
        return _FAKE_STEP, _FAKE_STL, _FAKE_GLB, dict(_SAMPLE_TOPOLOGY), None

    with patch("app.cad_generation._execute_build123d_code", side_effect=_counting_executor):
        r1 = cad_generation._execute_build123d_cached(settings, modified)
        r2 = cad_generation._execute_build123d_cached(settings, modified)

    assert r1["cache_hit"] is False
    assert r2["cache_hit"] is True
    assert calls == 1


# -- append-step-cache spike (#91) ---------------------------------------------

def test_step_roundtrip_preserves_labels() -> None:
    """Sanity check for the STEP roundtrip probe; skips when build123d absent."""
    pytest.importorskip("build123d")
    from app.cad_generation import _step_roundtrip_preserves_labels

    result = _step_roundtrip_preserves_labels()
    assert isinstance(result, bool)


def test_build_face_colors_from_mesh_meta_fallback() -> None:
    """Fallback mesh_meta tints the whole mesh with the first available body color."""
    import numpy as np
    from app.cad_generation import _build_face_colors_from_mesh_meta

    mesh_meta = {
        "fallback": True,
        "total_triangles": 10,
        "bodies": [
            {"body_id": "body_001", "name": "block", "color": [1.0, 0.0, 0.0], "triangle_count": 0},
            {"body_id": "body_002", "name": "pin", "color": None, "triangle_count": 0},
        ],
    }
    colors = _build_face_colors_from_mesh_meta(mesh_meta)
    assert colors is not None
    assert colors.shape == (10, 3)
    np.testing.assert_allclose(colors, np.tile([1.0, 0.0, 0.0], (10, 1)))

    # No available color -> no fallback array.
    mesh_meta_no_color = {
        "fallback": True,
        "total_triangles": 10,
        "bodies": [{"body_id": "body_001", "name": "block", "color": None, "triangle_count": 0}],
    }
    assert _build_face_colors_from_mesh_meta(mesh_meta_no_color) is None


def test_execute_build123d_append_step_cache_mocked(tmp_path: Path) -> None:
    """When append_step_cache=True and labels survive, execution uses STEP prefix."""
    from unittest.mock import patch

    from app.cad_generation import execute_build123d_code, read_cad_source

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "append-cache")

    # Build a base package so append has something to read.
    base = "result = Box(40, 40, 10)\n"
    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_fake_stream_ok),
    ):
        execute_build123d_code(settings, pid, {"code": base, "thumbnail": False})

    captured_code: str | None = None

    def _capture_stream(code: str, timeout: int = 60):
        nonlocal captured_code
        captured_code = code
        yield from _fake_stream_ok(code, timeout)

    add = "result = previous_result + Cylinder(3, 30)\n"
    with (
        patch("app.cad_generation.Build123dBackend.can_generate", return_value=True),
        patch("app.cad_generation._step_roundtrip_preserves_labels", return_value=True),
        patch("app.cad_generation._execute_build123d_code_streaming", side_effect=_capture_stream),
    ):
        out = execute_build123d_code(
            settings,
            pid,
            {"code": add, "mode": "append", "thumbnail": False, "append_step_cache": True},
        )

    assert out["status"] == "ok"
    assert captured_code is not None
    # The execution code must import the prior STEP rather than replay the full script.
    assert "_aieng_build123d.import_step" in captured_code
    # The full prior source should NOT be re-executed.
    assert "Box(40, 40, 10)" not in captured_code
    # geometry/source.py still stores the full accumulated script for reproducibility.
    source = read_cad_source(settings, pid)
    assert source["has_base"] is True
    assert "Box(40, 40, 10)" in source["source"]


def test_execute_build123d_append_step_cache_regression(tmp_path: Path) -> None:
    """append_step_cache produces identical topology/feature graph to full re-exec."""
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)

    base = (
        "from build123d import *\n"
        "body = Box(40, 40, 10); body.label = 'fuselage'\n"
        "result = Compound(children=[body])\n"
    )
    add = (
        "from build123d import *\n"
        "arm = Cylinder(3, 30); arm.label = 'motor_pod_FL'\n"
        "result = Compound(children=[previous_result, arm])\n"
    )

    # Path A: default append (full re-execution)
    pid_a = _make_project(settings, "append-default")
    execute_build123d_code(settings, pid_a, {"code": base, "thumbnail": False})
    out_a = execute_build123d_code(settings, pid_a, {"code": add, "mode": "append", "thumbnail": False})

    # Path B: append with prefix reuse
    pid_b = _make_project(settings, "append-cache")
    execute_build123d_code(settings, pid_b, {"code": base, "thumbnail": False})
    out_b = execute_build123d_code(
        settings,
        pid_b,
        {"code": add, "mode": "append", "thumbnail": False, "append_step_cache": True},
    )

    assert out_a["status"] == "ok"
    assert out_b["status"] == "ok"
    assert out_a["named_parts"] == out_b["named_parts"]
    assert out_a["parts_added"] == out_b["parts_added"]
    assert out_a["topology_summary"]["face_count"] == out_b["topology_summary"]["face_count"]
    # Feature graphs should be structurally equivalent.
    assert len(out_a["feature_graph"]["features"]) == len(out_b["feature_graph"]["features"])

def _write_baseline_package(path: Path, shape_ir: dict, topology_map: dict) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("geometry/shape_ir.json", json.dumps(shape_ir).encode())
        zf.writestr("geometry/topology_map.json", json.dumps(topology_map).encode())


def _replace_package_member(pkg_path: Path, member_name: str, data: bytes) -> None:
    """Replace an existing package member or append it if absent."""
    tmp = pkg_path.with_suffix(".replace.tmp.aieng")
    replaced = False
    with zipfile.ZipFile(pkg_path, "r") as src, zipfile.ZipFile(tmp, "w") as dst:
        for item in src.infolist():
            if item.filename == member_name:
                dst.writestr(item, data)
                replaced = True
            else:
                dst.writestr(item, src.read(item.filename))
        if not replaced:
            dst.writestr(member_name, data)
    tmp.replace(pkg_path)


def _write_conversion_manifest(pkg_path: Path) -> None:
    manifest = {
        "format": "aieng.geometry_execution_manifest",
        "geometry_execution": {
            "executed": True,
            "geometry_kind": "brep",
            "representation_kind": "brep",
        },
    }
    _replace_package_member(pkg_path, "provenance/conversion_manifest.json",
                            json.dumps(manifest).encode())


def test_make_candidate_recompiler_flags_collateral_change(tmp_path: Path) -> None:
    """A candidate whose regression_diff verdict is collateral_change is rejected."""
    from app import cad_generation

    baseline = tmp_path / "base.aieng"
    shape_ir = {"representation": "brep_build123d", "parts": [{"id": "base", "type": "box"}]}
    before_topo = {
        "entities": [
            {"id": "base", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 10.0]},
            {"id": "rib", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 10.0, 50.0, 10.0]},
        ]
    }
    after_topo = {
        "entities": [
            {"id": "base", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 10.0]},
            {"id": "rib", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 20.0, 50.0, 10.0]},
        ]
    }
    _write_baseline_package(baseline, shape_ir, before_topo)

    def fake_recompile(pkg_path: Path, **kwargs: Any) -> dict[str, Any]:
        _replace_package_member(pkg_path, "geometry/topology_map.json",
                                json.dumps(after_topo).encode())
        _write_conversion_manifest(pkg_path)
        return {"executed": True, "geometry_kind": "brep"}

    with patch("app.cad_generation.recompile_shape_ir_package", side_effect=fake_recompile):
        recompiler = cad_generation.make_candidate_recompiler(baseline)
        result = recompiler(shape_ir, {"candidate_id": "c1", "selected_part_id": "base"})

    assert result["compile_status"] == "compile_failed"
    diff = result["regression_diff"]
    assert diff["verdict"] == "collateral_change"
    assert diff["collateral_parts"] == ["rib"]
    assert any("collateral_change" in e for e in result["errors"])


def test_make_candidate_recompiler_clean_diff_passes(tmp_path: Path) -> None:
    """A candidate whose regression_diff verdict is clean keeps compile_succeeded."""
    from app import cad_generation

    baseline = tmp_path / "base.aieng"
    shape_ir = {"representation": "brep_build123d", "parts": [{"id": "base", "type": "box"}]}
    before_topo = {
        "entities": [
            {"id": "base", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 100.0, 50.0, 10.0]},
            {"id": "rib", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 10.0, 50.0, 10.0]},
        ]
    }
    after_topo = {
        "entities": [
            {"id": "base", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 120.0, 50.0, 10.0]},
            {"id": "rib", "type": "solid", "bounding_box": [0.0, 0.0, 0.0, 10.0, 50.0, 10.0]},
        ]
    }
    _write_baseline_package(baseline, shape_ir, before_topo)

    def fake_recompile(pkg_path: Path, **kwargs: Any) -> dict[str, Any]:
        _replace_package_member(pkg_path, "geometry/topology_map.json",
                                json.dumps(after_topo).encode())
        _write_conversion_manifest(pkg_path)
        return {"executed": True, "geometry_kind": "brep"}

    with patch("app.cad_generation.recompile_shape_ir_package", side_effect=fake_recompile):
        recompiler = cad_generation.make_candidate_recompiler(baseline)
        result = recompiler(shape_ir, {"candidate_id": "c1", "selected_part_id": "base"})

    assert result["compile_status"] == "compile_succeeded"
    diff = result["regression_diff"]
    assert diff["verdict"] == "clean"
    assert diff["collateral_parts"] == []


def test_mark_cae_mapping_stale_records_topology_hash(tmp_path: Path) -> None:
    from app.cad_generation import _mark_cae_mapping_stale
    from app.project_io import compute_topology_hash

    pkg = tmp_path / "stale_test.aieng"
    topology = {
        "format_version": "0.1",
        "entities": [
            {"id": "body_001", "type": "solid", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "face_001", "type": "face", "surface_type": "plane", "bounding_box": [0, 0, 0, 10, 10, 0]},
        ],
    }
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/topology_map.json", json.dumps(topology))
        zf.writestr("simulation/cae_mapping.json", json.dumps({"mappings": []}))

    _mark_cae_mapping_stale(pkg)

    with zipfile.ZipFile(pkg, "r") as zf:
        mapping = json.loads(zf.read("simulation/cae_mapping.json"))

    assert mapping.get("stale") is True
    assert "stale_at" in mapping
    assert mapping.get("topology_hash_at_stale") == compute_topology_hash(topology)


# -- design-rule assertions as build failures (#217)  end-to-end --------------

def test_require_failure_is_structured_design_rule_violation(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "require-fail")
    code = (
        "from build123d import *\n"
        "WALL = 2.0\n"
        "require(WALL >= 3.0, f'wall too thin: {WALL}mm < 3mm')\n"
        "result = Box(10, 10, WALL)\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "error"
    assert out["code"] == "design_rule_violation"
    assert "wall too thin" in out["message"]
    assert out["design_rule"]["message"] == "wall too thin: 2.0mm < 3mm"


def test_require_pass_is_a_noop(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "require-pass")
    code = (
        "from build123d import *\n"
        "WALL = 5.0\n"
        "require(WALL >= 3.0, 'wall too thin')\n"
        "body = Box(10, 10, WALL); body.label = 'plate'\n"
        "result = Compound(children=[body])\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "ok"
    assert "plate" in _named_parts_in(out)


def test_bare_assert_is_first_class_design_rule(tmp_path: Path) -> None:
    pytest.importorskip("build123d")
    from app.cad_generation import execute_build123d_code

    settings = _make_settings(tmp_path)
    pid = _make_project(settings, "assert-fail")
    code = (
        "from build123d import *\n"
        "HOLE_SPACING = 4.0\n"
        "assert HOLE_SPACING >= 10.0, 'hole spacing below 2x radius'\n"
        "result = Box(10, 10, 5)\n"
    )
    out = execute_build123d_code(settings, pid, {"code": code, "thumbnail": False})
    assert out["status"] == "error"
    assert out["code"] == "design_rule_violation"
    assert "hole spacing" in out["message"]


def _named_parts_in(out: dict) -> list:
    fg = out.get("feature_graph") or {}
    names = []
    for feat in fg.get("features", []):
        nm = feat.get("name")
        if nm:
            names.append(nm)
    return names


def test_mesh_analysis_chain_runs_on_geometry_cache_hit(tmp_path: Path, monkeypatch) -> None:
    """A cache-hit recompile of a MESH package must still build the region graph.

    Regression: the cache-hit branch restored the binary artifacts and returned
    early, skipping the whole mesh-analysis chain. A mesh result therefore kept
    its downstream-referenceable region graph (and every fit/readiness artifact
    built on it) only when its geometry hash had NOT been seen before — so a
    topology-optimization writeback silently produced an unusable package the
    second time the same geometry appeared.
    """
    from app import cad_generation as cg

    calls: list[Path] = []

    def _fake_chain(package_path: Path) -> dict[str, Any]:
        calls.append(package_path)
        return {"mesh_region_count": 3}

    class _Cached:
        topology_map = {"entities": []}
        feature_graph = {"features": []}
        metadata = {
            "representation": "manifold_mesh",
            "runtime": "manifold",
            "geometry_kind": "mesh",
            "source_path": "geometry/manifold_source.py",
        }

    class _Cache:
        def get(self, _h):
            return _Cached()

    class _Metrics:
        def record_hit(self):
            pass

        def record_miss(self):
            pass

    monkeypatch.setattr(cg, "_run_mesh_analysis_chain", _fake_chain)
    monkeypatch.setattr(cg, "_cached_geometry_has_real_artifacts", lambda _c: True)
    monkeypatch.setattr(cg, "_write_cached_artifacts_to_package", lambda *_a, **_k: None)
    monkeypatch.setattr(cg, "reconcile_shape_ir_provenance", lambda *_a, **_k: None)
    # These are imported locally inside recompile_shape_ir_package, so patch them
    # at their source module rather than on cad_generation.
    monkeypatch.setattr(
        "aieng.converters.shape_ir_verification.write_shape_ir_verification",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "aieng.converters.shape_ir_object_registry.write_shape_ir_object_registry",
        lambda *_a, **_k: None,
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "aieng.cache.geometry_cache",
        type("_M", (), {
            "GeometryCache": _Cache,
            "compute_shape_ir_hash": staticmethod(lambda _p: "h"),
        }),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "aieng.cache.metrics",
        type("_M", (), {"get_default_metrics": staticmethod(lambda: _Metrics())}),
    )

    pkg = tmp_path / "cached.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/shape_ir.json", json.dumps({"nodes": [], "representation": "manifold_mesh"}))

    out = cg.recompile_shape_ir_package(pkg, use_cache=True)

    assert out["cache_hit"] is True and out["geometry_kind"] == "mesh"
    assert calls == [pkg], "mesh analysis chain must run on the cache-hit path too"
    assert out["mesh_region_count"] == 3


def test_mesh_analysis_chain_failure_is_recorded_not_swallowed(tmp_path: Path, monkeypatch) -> None:
    """A failing mesh-analysis chain must report a reason instead of vanishing."""
    from app import cad_generation as cg

    def _boom(_package_path):
        raise RuntimeError("segmentation exploded")

    monkeypatch.setattr(
        "aieng.converters.mesh_region_segmentation.write_mesh_region_graph", _boom
    )

    out = cg._run_mesh_analysis_chain(tmp_path / "nope.aieng")

    assert "mesh_analysis_error" in out
    assert "segmentation exploded" in out["mesh_analysis_error"]


def test_a_cut_beside_the_material_is_named():
    """A pulley came without its six lightening holes, and nothing said so."""
    pytest.importorskip("build123d")
    from app.cad_generation import _add_build_notes, _execute_build123d_code

    def warned(code: str) -> str:
        result: dict = {}
        _add_build_notes(result, _execute_build123d_code("from build123d import *\n" + code, timeout=60)[4])
        return " ".join(result.get("warnings") or [])

    said = warned("""
with BuildPart() as made:
    with Locations((0, 0, 10)):
        Cylinder(20, 10)
    with Locations((0, 0, -20)):
        Cylinder(40, 10)
    with PolarLocations(30, 3):
        Cylinder(3, 10, mode=Mode.SUBTRACT)
result = made.part
""")
    assert "3 cuts took nothing away" in said and "X 27 to 33, Y -3 to 3, Z -5 to 5" in said
    # One list of holes for two plates: each hole misses one of them.
    assert warned("""
holes = [Pos(x, 0, 0) * Cylinder(3, 40) for x in (0, 80)]
left, right = Box(60, 20, 10), Pos(80, 0, 0) * Box(60, 20, 10)
for hole in holes:
    left, right = left - hole, right - hole
left.label, right.label = "left", "right"
result = Compound(children=[left, right])
""") == ""
