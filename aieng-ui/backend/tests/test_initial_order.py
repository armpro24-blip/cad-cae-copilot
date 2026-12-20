import json
import zipfile

import pytest

from app import simulation_runner
from app.initial_order import choose_initial_order


@pytest.fixture(autouse=True)
def forbid_execution(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Order selection must not mesh or solve")

    for name in ("_mesh_with_gmsh", "generate_mesh_for_package", "solve_package_static", "_run_calculix"):
        monkeypatch.setattr(simulation_runner, name, forbidden)


@pytest.fixture
def records():
    # Relevant topology records of an 80 x 20 x 12 prism.
    return {
        "geometry/topology_map.json": {"entities": [
            {"id": "part", "type": "solid", "volume": 19200, "area": 5600,
             "bounding_box": [0, -10, -6, 80, 10, 6]},
            {"id": "face_001", "type": "face", "body_id": "part", "center": [0, 0, 0], "area": 240},
            {"id": "face_002", "type": "face", "body_id": "part", "center": [80, 0, 0], "area": 240},
        ]},
        "simulation/cae_imports/parsed_boundary_conditions.json": {"boundary_conditions": [
            {"type": "fixed", "target": "@face:face_001", "dof_start": 1, "dof_end": 3, "value": 0}
        ]},
        "simulation/cae_imports/parsed_loads.json": {"loads": [
            {"type": "force", "target": "@face:face_002", "value_n": 400, "direction": [0, 0, -1]}
        ]},
    }


def choose(tmp_path, records, *, sizes=(4, 3, 2), cap=90000, solves=6):
    pkg = tmp_path / "study.aieng"
    with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in records.items():
            archive.writestr(path, data if isinstance(data, str) else json.dumps(data))
    before = pkg.read_bytes()
    result = choose_initial_order(pkg, list(sizes), max_elements=cap, max_solves=solves)
    assert before == pkg.read_bytes()
    json.dumps(result, allow_nan=False)
    assert result["reason"] and result["limitations"]
    return result


def test_load_direction_and_resolution(tmp_path, records):
    bending = choose(tmp_path, records)
    assert bending["element_order"] == 2 and bending["load"]["moment_arm_mm"] == 80
    records["simulation/cae_imports/parsed_loads.json"]["loads"][0]["direction"] = [-1, 0, 0]
    axial = choose(tmp_path, records)
    assert axial["element_order"] == 1 and "axial" in axial["reason"]
    assert axial["geometry"] == bending["geometry"]
    coarse = choose(tmp_path, records, sizes=(6, 4, 2))
    assert coarse["element_order"] == 2 and coarse["geometry"]["coarse_layers"] == 2


@pytest.fixture
def mapped_setup(records):
    records["simulation/setup.yaml"] = {
        "boundary_conditions": [{"type": "fixed", "target_feature": "base"}],
        "loads": [{"type": "force", "target_feature": "end", "direction": [1, 0, 0], "value_n": 400}],
    }
    records["simulation/cae_mapping.json"] = {"mappings": [
        {"cae_entity": "BASE", "face_ids": ["face_001"], "maps_to": {"feature_id": "base"}},
        {"cae_entity": "END", "face_ids": ["face_002"], "maps_to": {"feature_id": "end"}},
    ]}
    _, base, end = records["geometry/topology_map.json"]["entities"]
    for face, x, sign in ((base, 0, -1), (end, 80, 1)):
        del face["center"]
        face.update(surface_type="plane", normal=[sign, 0, 0], bounding_box=[
            x - 1e-7, -10.0000001, -6.0000001, x + 1e-7, 10.0000001, 6.0000001,
        ])
    return records


def test_setup_precedence_and_occ_rectangles(tmp_path, mapped_setup):
    result = choose(tmp_path, mapped_setup)
    assert result["element_order"] == 1 and "axial" in result["reason"]
    assert result["load"]["span_mm"] == 80
    mapped_setup["simulation/setup.yaml"] = {}
    assert choose(tmp_path, mapped_setup)["element_order"] == 2
    mapped_setup["simulation/setup.yaml"] = "loads: ["
    assert choose(tmp_path, mapped_setup)["element_order"] == 1


def test_setup_only_and_ambiguous_binding(tmp_path, mapped_setup):
    del mapped_setup["simulation/cae_imports/parsed_loads.json"]
    del mapped_setup["simulation/cae_imports/parsed_boundary_conditions.json"]
    mapped_setup["simulation/setup.yaml"]["loads"][0]["direction"] = [0, 1, 0]
    rows = mapped_setup["simulation/cae_mapping.json"]["mappings"]
    rows[1]["maps_to"] = {"cae_target_id": "end"}
    assert choose(tmp_path, mapped_setup)["element_order"] == 2
    rows.append(dict(rows[1], cae_entity="SECOND"))
    assert choose(tmp_path, mapped_setup)["element_order"] == 1


@pytest.mark.parametrize("change", [
    {"area": 200}, {"normal": [0, 1, 0]}, {"surface_type": "cylinder"},
    {"bounding_box": [79, -10, -6, 80, 10, 6]},
])
def test_no_midpoint_for_uncertain_face(tmp_path, mapped_setup, change):
    mapped_setup["simulation/setup.yaml"]["loads"][0]["direction"] = [0, 1, 0]
    mapped_setup["geometry/topology_map.json"]["entities"][2].update(change)
    result = choose(tmp_path, mapped_setup)
    assert result["element_order"] == 1 and "unsupported" in result["reason"]


def test_mapped_section_change_and_offset(tmp_path, records):
    records["simulation/cae_imports/parsed_boundary_conditions.json"]["boundary_conditions"][0]["target"] = "BASE"
    records["simulation/cae_imports/parsed_loads.json"]["loads"][0].update(target="END", direction=[1, 0, 0])
    records["simulation/cae_mapping.json"] = {"mappings": [
        {"cae_entity": "BASE", "face_ids": ["face_001"]},
        {"cae_entity": "END", "face_ids": ["face_002"]},
    ]}
    solid, _, end = records["geometry/topology_map.json"]["entities"]
    solid["volume"] = 14400
    end["area"] = 120
    tapered = choose(tmp_path, records)
    assert tapered["element_order"] == 2 and "section" in tapered["reason"]
    end["center"][1] = 5
    eccentric = choose(tmp_path, records)
    assert eccentric["element_order"] == 2 and eccentric["load"]["moment_arm_mm"] == 5
    assert "eccentric" in eccentric["reason"]
    records["simulation/cae_mapping.json"]["mappings"][1]["face_ids"].append("face_001")
    assert choose(tmp_path, records)["element_order"] == 1


def test_cost_and_restart_budget(tmp_path, records):
    # 19200 / (0.16 * 2^3) = 15000 tets, 37500 linear-tet equivalents by local nodes.
    assert choose(tmp_path, records, cap=37500)["element_order"] == 2
    expensive = choose(tmp_path, records, cap=37499)
    assert expensive["element_order"] == 1 and "cost" in expensive["reason"]
    assert choose(tmp_path, records, cap=37499, solves=5)["element_order"] == 2
    over = choose(tmp_path, records, cap=14999)
    assert over["element_order"] == 1 and "cap" in over["reason"]


@pytest.mark.parametrize("change", [
    {"direction": [0, 0, 0]}, {"direction": [0, float("nan"), 1]}, {"target": "missing"},
    {"type": "pressure"}, {"value_n": True},
])
def test_bad_force_keeps_linear(tmp_path, records, change):
    records["simulation/cae_imports/parsed_loads.json"]["loads"][0].update(change)
    result = choose(tmp_path, records)
    assert result["element_order"] == 1 and "unsupported" in result["reason"]


def test_unsupported_or_missing_metadata(tmp_path, records):
    records["simulation/setup.yaml"] = {"loads": [{"type": "pressure"}]}
    assert choose(tmp_path, records)["element_order"] == 1
    del records["simulation/setup.yaml"]
    records["geometry/topology_map.json"]["entities"][0]["volume"] = float("inf")
    assert choose(tmp_path, records)["element_order"] == 1
    del records["geometry/topology_map.json"]
    assert choose(tmp_path, records)["element_order"] == 1


@pytest.mark.parametrize("sizes", [(3, 2), (float("inf"), 3, 2), (4, 3, 1e-300)])
def test_unusable_grid_estimate(tmp_path, records, sizes):
    result = choose(tmp_path, records, sizes=sizes)
    assert result["element_order"] == 1 and "budget" in result["reason"]
