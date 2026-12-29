"""Mesh area is evidence for a binding, not permission to guess."""
import json
import math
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
    assert "refine_area_mismatches" not in message and "Stop" in message
    assert "re-pick" not in message


def test_a_covered_face_is_named_as_the_reason(tmp_path) -> None:
    """It said "After the geometry change, ..." although nothing had changed."""
    from app import runtime
    from app.main import create_app
    from _api_support import _make_patch_settings

    create_app(_make_patch_settings(tmp_path))
    package = tmp_path / "covered.aieng"
    # A second tetrahedron joined to the base covers all of it.
    mesh = MESH.replace("4, 0, 0, 2\n", "4, 0, 0, 2\n5, 0, 0, -2\n") + "*ELEMENT, TYPE=C3D4, ELSET=Volume2\n4, 1, 3, 2, 5\n"
    loads = {"loads": [{"id": "load_001", "type": "force", "target": "@face:base", "target_selector": "bottom",
                        "value": 800, "direction": [0, 0, -1]}]}
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        archive.writestr("simulation/mesh/mesh.inp", mesh)
        archive.writestr("geometry/topology_map.json", json.dumps(
            {"entities": [dict(BASE, area=1.0, surface_type="plane"), dict(SIDE, surface_type="plane")]}))
        archive.writestr("simulation/cae_imports/parsed_loads.json", json.dumps(loads))

    result = runtime.invoke_tool("cae.generate_solver_input", {"package_path": str(package)})
    assert result["code"] == "unbound_setup_faces", result
    assert "@face:base (inside the material" in result["message"] and "free face" in result["message"]
    assert "geometry change" not in result["message"]
    assert result["source_deck_synthesis"]["unresolved_selectors"] == []


def test_refinement_matches_rounded_identity_only_when_unique():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, 1.23454, 1, 1)
        occ.synchronize()
        face = dict(BASE, bounding_box=[0, 0, 0, 1.2345, 1, 0], area=1.2345)
        sr._refine_face_boundaries(gmsh, [face], 1)

        # A second plane passes even the tight check. Neither may win.
        occ.addBox(0, 0, -1.000003, 1.2345, 1, 1)
        occ.synchronize()
        with pytest.raises(ValueError, match="No unique exterior STEP face"):
            sr._refine_face_boundaries(gmsh, [face], 1)
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("size", [1, 2])
def test_local_area_recovery_on_perforated_plate(tmp_path, size):
    gmsh = pytest.importorskip("gmsh")
    from app import runtime
    from app.main import create_app
    from _api_support import _make_patch_settings

    create_app(_make_patch_settings(tmp_path))
    step = tmp_path / "plate.step"
    gmsh.initialize()
    try:
        occ = gmsh.model.occ
        plate = occ.addBox(-2.5, -2.5, 0, 5, 5, 2)
        hole = occ.addCylinder(0, 0, 0, 0, 0, 2, 2)
        occ.cut([(3, plate)], [(3, hole)])
        occ.synchronize()
        gmsh.write(str(step))
    finally:
        gmsh.finalize()

    package = tmp_path / "plate.aieng"
    base = dict(BASE, bounding_box=[-2.5, -2.5, 0, 2.5, 2.5, 0], area=25 - 4 * math.pi)
    mapping = {"mappings": [{"cae_entity": "BASE", "face_ids": ["base"], "maps_to": {"feature_id": "f1"}}]}
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        archive.write(step, "geometry/normalized.step")
        archive.writestr("geometry/topology_map.json", json.dumps({"entities": [base]}))
        archive.writestr("simulation/cae_mapping.json", json.dumps(mapping))

    path = {"package_path": str(package)}
    args = dict(path, mesh_size_mm=size, element_order=1)
    first = runtime.invoke_tool("cae.generate_mesh", args)
    assert first["ok"] and "area_refinement" not in first
    error = runtime.invoke_tool("cae.generate_solver_input", path)
    assert error["code"] == "unbound_setup_faces" and "refine_area_mismatches" in error["message"]
    token = error["source_deck_synthesis"]["input_hash"]
    assert token in error["message"]
    assert error["source_deck_synthesis"]["area_adjustment"] == {
        "mesh_size_mm": size, "element_order": 1, "refine_area_mismatches": token,
    }
    saved = package.read_bytes()
    for invalid in (False, None, "stale"):
        bad = runtime.invoke_tool("cae.generate_mesh", dict(args, refine_area_mismatches=invalid))
        assert bad["code"] == "bad_input" and package.read_bytes() == saved

    retry = dict(args, refine_area_mismatches=token)
    result = runtime.invoke_tool("cae.generate_mesh", retry)
    assert result["ok"] and result["element_type"] == "C3D4" and result["target_size_mm"] == size
    assert result["area_refinement"] == {"face_ids": ["base"], "target_size_mm": size / 4, "input_hash": token}
    if size == 1:
        assert sr.ensure_source_deck_from_mesh(package)["binding_methods"] == {"BASE": "mesh_surface"}
    else:
        blocked = runtime.invoke_tool("cae.generate_solver_input", path)
        assert blocked["code"] == "unbound_setup_faces"
        assert "Stop" in blocked["message"] and "refine_area_mismatches" not in blocked["message"]
        assert "area_adjustment" not in blocked["source_deck_synthesis"]
    assert runtime.invoke_tool("cae.generate_mesh", retry)["code"] == "bad_input"
