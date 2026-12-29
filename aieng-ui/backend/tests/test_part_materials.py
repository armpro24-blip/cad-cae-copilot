"""Each part is solved with its own material, or the solve is refused."""

from __future__ import annotations

import json
import zipfile

import pytest

from app import simulation_runner as sr
from app.part_materials import PartMaterialError, block_materials, carry_assignments, compose_setup
from app.standards_bridge import set_part_material

pytest.importorskip("aieng")

ALU = {"name": "Al6061-T6", "elastic": {"youngs_modulus": 69000.0, "poisson_ratio": 0.33}, "density": 2.7e-9}


def _solid(name, z, volume=1 / 6):
    return {"id": f"body_{name}", "type": "solid", "name": name, "volume": volume,
            "bounding_box": [0, 0, z, 1, 1, z + 1]}


TOPOLOGY = {"entities": [_solid("lower", 0), _solid("upper", 1)]}
MESH = """*NODE
1, 0, 0, 0
2, 1, 0, 0
3, 0, 1, 0
4, 0, 0, 1
5, 0, 0, 1
6, 1, 0, 1
7, 0, 1, 1
8, 0, 0, 2
*ELEMENT, type=C3D4, ELSET=Volume1
1, 1, 2, 3, 4
*ELEMENT, type=C3D4, ELSET=Volume2
2, 5, 6, 7, 8
"""


def _graph(**materials):
    return {"features": [{"id": n, "name": n, "type": "named_part", "parameters": {"material": m} if m else {}}
                         for n, m in {"lower": None, "upper": None, **materials}.items()]}


def _package(tmp_path, graph, default=ALU):
    materials, parts = compose_setup(default, graph, TOPOLOGY)
    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps(TOPOLOGY))
        zf.writestr("graph/feature_graph.json", json.dumps(graph))
        zf.writestr("simulation/mesh/mesh.inp", MESH)
        zf.writestr("simulation/cae_imports/parsed_materials.json",
                    json.dumps({"materials": materials, "part_materials": parts}))
    return pkg


def _sections(pkg):
    sr.ensure_source_deck_from_mesh(pkg)
    with zipfile.ZipFile(pkg) as zf:
        lines = zf.read(sr.SOURCE_SOLVER_DECK_PATH).decode().splitlines()
    sets = {a.split("=")[1]: b for a, b in zip(lines, lines[1:]) if a.startswith("*ELSET")}
    return {line.split("MATERIAL=")[-1]: sets.get(line.split(",")[1].split("=")[1], "ALL")
            for line in lines if line.startswith("*SOLID SECTION")}


def test_each_part_gets_its_own_section(tmp_path):
    pkg = _package(tmp_path, _graph(lower="Steel-1045"))
    assert _sections(pkg) == {"Steel-1045": "1", "Al6061-T6": "2"}


def test_one_material_keeps_the_single_section(tmp_path):
    assert list(_sections(_package(tmp_path, _graph())).values()) == ["ALL"]


@pytest.mark.parametrize("overrides", [None, {"youngs_modulus_mpa": 100000, "poisson_ratio": 0.3}])
def test_a_material_set_after_the_setup_is_refused_not_ignored(tmp_path, overrides):
    pkg = _package(tmp_path, _graph())
    assert set_part_material(None, None, str(pkg), "lower", "Steel-1045", overrides)["status"] == "ok"
    with pytest.raises(PartMaterialError, match="lower.*cae.setup_static"):
        sr.ensure_source_deck_from_mesh(pkg)


def test_changed_part_properties_are_refused(tmp_path):
    graph = _graph(lower="Steel-1045")
    graph["features"][0]["parameters"]["material_properties"] = {"youngs_modulus_mpa": 100000}
    pkg = _package(tmp_path, graph)
    assert "Steel-1045_lower" in _sections(pkg)
    set_part_material(None, None, str(pkg), "lower", "Steel-1045", {"youngs_modulus_mpa": 120000})
    with pytest.raises(PartMaterialError, match="earlier properties"):
        sr.ensure_source_deck_from_mesh(pkg)


def test_unknown_part_material_is_refused_by_name():
    with pytest.raises(PartMaterialError, match="lower.*unobtainium"):
        compose_setup(ALU, _graph(lower="unobtainium"), TOPOLOGY)


def test_overlapping_parts_are_refused():
    nodes = [line for line in MESH.splitlines()[1:9]]
    solids = [{"box": [0, 0, 0, 1, 1, 1], "volume": 1 / 6, "material": m} for m in ("A", "B")]
    with pytest.raises(PartMaterialError, match="overlap"):
        block_materials(nodes, [("C3D4", ["1, 1, 2, 3, 4"])], solids)


def test_a_rebuild_keeps_the_part_material():
    rebuilt = _graph()
    carry_assignments(_graph(lower="Steel-1045"), rebuilt)
    assert [f["parameters"].get("material") for f in rebuilt["features"]] == ["Steel-1045", None]


def _imported(tmp_path, *names):
    """An imported STEP: its graph lists recognised shapes, its topology the parts."""
    pkg = tmp_path / "imported.aieng"
    solids = [{**_solid(n, z), "id": f"body_{z}"} for z, n in enumerate(names)]
    face = {"id": "face_001", "type": "face", "body_id": "body_1"}
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [*solids, face]}))
        zf.writestr("graph/feature_graph.json", json.dumps(
            {"features": [{"id": "feat_rib_001", "type": "rib", "name": "Rib candidate"}]}))
    return pkg


@pytest.mark.parametrize("said", ["Foot_Plate", "Foot Plate"])
def test_a_part_of_an_imported_step_takes_a_material(tmp_path, said):
    pkg = _imported(tmp_path, "Arm", "Foot_Plate")
    for material in ("Steel-1045", "Al6061-T6"):
        assert set_part_material(None, None, str(pkg), said, material)["part_name"] == "Foot_Plate"
    with zipfile.ZipFile(pkg) as zf:
        graph, topology = (json.loads(zf.read(n)) for n in ("graph/feature_graph.json", "geometry/topology_map.json"))
    [part] = [f for f in graph["features"] if f["type"] == "named_part"]
    assert part["geometry_refs"] == {"body": "body_1", "faces": ["face_001"]}
    _, assigned = compose_setup({**ALU, "name": "Steel-1045"}, graph, topology)
    assert assigned == {"Foot_Plate": "Al6061-T6"}


def test_an_unknown_part_is_refused_with_the_real_names(tmp_path):
    result = set_part_material(None, None, str(_imported(tmp_path, "Arm", "Foot_Plate")), "Leg", "Al6061-T6")
    assert result["code"] == "part_not_found"
    assert "Foot_Plate" in result["message"] and "Rib candidate" not in result["message"]
