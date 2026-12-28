"""Mesh area is evidence for a binding, not permission to guess."""
import json
import zipfile

import pytest

from app import simulation_runner as sr


NODES = {1: (0, 0, 0), 2: (2, 0, 0), 3: (0, 1, 0), 4: (0, 0, 2)}
MESH = """*NODE
1, 0, 0, 0
2, 2, 0, 0
3, 0, 1, 0
4, 0, 0, 2
*ELEMENT, TYPE=CPS3, ELSET=Base
1, 1, 2, 3
*ELEMENT, TYPE=CPS3, ELSET=Side
2, 1, 2, 4
*ELEMENT, TYPE=C3D4, ELSET=Volume1
3, 1, 2, 3, 4
"""
BASE = {"id": "base", "type": "face", "normal": [0, 0, -1],
        "bounding_box": [0, 0, 0, 2, 1, 0], "area": 0.98}
SIDE = {"id": "side", "type": "face", "normal": [0, -1, 0],
        "bounding_box": [0, 0, 0, 2, 0, 2], "area": 2.0}


def test_area_mismatch_has_neither_nodes_nor_remesh_identity() -> None:
    resolver = sr._FaceNodeResolver(NODES, MESH)
    assert resolver.nodes_for_face(BASE) == ([], "area_mismatch")
    assert resolver.external_names(BASE) == set()
    assert resolver.nodes_for_face(SIDE) == ([1, 2, 4], "mesh_surface")
    assert resolver.external_names(SIDE) == {"Side"}
    assert resolver.nodes_for_face(dict(BASE, area=1.0)) == ([1, 2, 3], "mesh_surface")


def test_another_face_cannot_hide_a_tie() -> None:
    mesh = MESH + "*ELEMENT, TYPE=CPS3, ELSET=Other\n4, 2, 5, 3\n*ELEMENT, TYPE=C3D4\n5, 2, 5, 3, 4\n"
    nodes = {**NODES, 5: (2, 1, 0)}
    topology = {"entities": [dict(BASE, area=1.0), SIDE]}
    mapping = {"mappings": [{"cae_entity": "LOAD", "face_ids": ["base", "side"]}]}
    assert sr._build_nsets(nodes, topology, mapping, mesh) == {"LOAD": []}
    assert sr.compute_set_coverage(nodes, topology, mapping, mesh)["verdict"] == "fail"


@pytest.mark.parametrize("faces", [["base"], ["side", "base"]])
def test_area_failure_blocks_entire_set_even_on_retry(tmp_path, faces) -> None:
    package = tmp_path / "mesh.aieng"
    topology = {"entities": [BASE, SIDE]}
    mapping = {"mappings": [{"cae_entity": "LOAD", "face_ids": faces,
                             "maps_to": {"feature_id": "f1"}}]}
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        archive.writestr("simulation/mesh/mesh.inp", MESH)
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        archive.writestr("simulation/cae_mapping.json", json.dumps(mapping))

    coverage = sr.compute_set_coverage(NODES, topology, mapping, MESH)
    assert coverage["verdict"] == "fail"
    assert coverage["sets"][0]["resolved_node_count"] == 0
    issue, = coverage["sets"][0]["binding_diagnostics"]
    assert issue["face_id"] == "base"
    assert issue["reason"] == "area_mismatch"
    assert issue["candidate_count"] == 1
    assert issue["cad_area_mm2"] == 0.98
    assert issue["mesh_area_mm2"] == 1
    assert issue["relative_error_percent"] == pytest.approx(100 / 49)
    assert issue["tolerance_percent"] == 0.5
    assert "mesh" in issue["message"]

    first = sr.ensure_source_deck_from_mesh(package)
    retry = sr.ensure_source_deck_from_mesh(package)
    assert retry["reason"] == "up_to_date"
    for result in (first, retry):
        assert result["empty_nset_faces"]["LOAD"] == [f"@face:{fid}" for fid in faces]
        assert result["binding_diagnostics"] == {"LOAD": [issue]}


def test_solver_input_distinguishes_area_error_from_other_unbound_sets(tmp_path) -> None:
    from app import runtime
    from app.main import create_app
    from _api_support import _make_patch_settings

    create_app(_make_patch_settings(tmp_path))
    package = tmp_path / "mixed.aieng"
    mapping = {"mappings": [
        {"cae_entity": "BASE", "face_ids": ["base"], "maps_to": {"feature_id": "f1"}},
        {"cae_entity": "OTHER", "face_ids": ["missing"], "maps_to": {"feature_id": "f2"}},
    ]}
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        archive.writestr("simulation/mesh/mesh.inp", MESH)
        archive.writestr("geometry/topology_map.json", json.dumps({"entities": [BASE]}))
        archive.writestr("simulation/cae_mapping.json", json.dumps(mapping))

    result = runtime.invoke_tool("cae.generate_solver_input", {"package_path": str(package)})
    assert not result["ok"] and result["code"] == "unbound_setup_faces"
    assert result["empty_nset_faces"] == {"BASE": ["@face:base"], "OTHER": ["@face:missing"]}
    assert set(result["binding_diagnostics"]) == {"BASE"}
    assert result["binding_diagnostics"]["BASE"][0]["reason"] == "area_mismatch"
    message = result["message"]
    assert "@face:base area mismatch" in message and "+2.04%" in message
    assert "OTHER -> @face:missing" in message
    assert "cae.generate_mesh" in message and "verify" in message
    assert "re-pick" not in message
