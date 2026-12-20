"""Production evaluator, real mesh binding and FRD parsing, no solver launches."""
import json
from zipfile import ZipFile

import pytest

from app import simulation_runner as sr, stress_peak_check
from app.mesh_convergence_runner import make_default_evaluate_size
from tests.test_stress_observation import MESH, _frd


@pytest.fixture
def observe(tmp_path, monkeypatch):
    pkg = tmp_path / "model.aieng"
    mesh = tmp_path / "mesh.inp"
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(sr, "normalize_cae_bindings", lambda p: None)
    monkeypatch.setattr(sr, "validate_cae_topology_references", lambda p: {"valid": True})
    monkeypatch.setattr(sr, "_mesh_with_gmsh", lambda *a, **kw: mesh)
    monkeypatch.setattr(stress_peak_check, "concave_edge_evidence",
                        lambda *args: ([(10, 0, 0)], {}))

    def run(case="ok"):
        mesh.write_text(MESH + ("" if case == "band" else "*ELEMENT, TYPE=S3, ELSET=Surface1\n2,1,2,3\n"))
        if case == "two":
            with mesh.open("a") as out:
                out.write("*ELEMENT, TYPE=S3, ELSET=Surface2\n3,1,2,4\n")
        faces = ["base", "missing"] if case == "partial" else ["base"]
        features = [{"id": "rib", "geometry_refs": {"faces": faces}}]
        if case == "shared":
            features.append({"id": "plate", "geometry_refs": ["base"]})
        target = {"role": "unknown" if case == "unknown" else "analysis_region", "feature_id": "rib"}
        if case == "no_id":
            del target["feature_id"]
        if case == "conflict":
            target["feature_id"] = "other"
        mappings = [{"cae_entity": "REGION", "face_ids": faces, "maps_to": target}]
        if case == "two":
            features.append({"id": "wall", "geometry_refs": ["side"]})
            mappings.append({"cae_entity": "WALL", "face_ids": ["side"],
                             "maps_to": {"role": "fixed_support", "feature_id": "bc_001"}})
        with ZipFile(pkg, "w") as archive:
            archive.writestr(sr.GEOMETRY_STEP_MEMBERS[0], b"STEP")
            archive.writestr("simulation/setup.yaml",
                             "materials: {steel: {youngs_modulus_mpa: 210000, poisson_ratio: 0.3}}")
            archive.writestr(sr._PARSED_BCS_PATH, json.dumps({"boundary_conditions": [
                {"target": "REGION" if case == "clamp" else "4", "dof_start": 1, "dof_end": 3}]}))
            archive.writestr(sr._PARSED_LOADS_PATH, json.dumps({"loads": [
                {"target": "REGION" if case == "loaded" else "4", "dof": 2, "value": 20}]}))
            archive.writestr(sr._TOPOLOGY_PATH, json.dumps({"entities": [
                {"id": "base", "type": "face", "normal": [0, 0, 1],
                 "bounding_box": [0, 0, 0, 10, 10, 0]},
                {"id": "side", "type": "face", "normal": [0, 1, 0],
                 "bounding_box": [0, 0, 0, 10, 0, 10]}]}))
            archive.writestr(sr._CAE_MAPPING_PATH, json.dumps({"mappings": mappings}))
            if case != "no_graph":
                archive.writestr("graph/feature_graph.json", json.dumps({"features": features}))

        def solve(deck, work, timeout):
            path = deck.with_suffix(".frd")
            data = _frd(case)
            if case != "regional_tie":
                # Node 2 shear = 4 MPa on the base, below node 4's global 10 MPa.
                header, stress = data.split(" -4  STRESS")
                before, node_two = stress.split(f" -1{2:10}")
                data = header + " -4  STRESS" + before + f" -1{2:10}" + node_two.replace(
                    " 1.00000E+00", " 4.00000E+00", 1)
            path.write_text(data)
            return 0, "", path

        monkeypatch.setattr(sr, "_run_calculix", solve)
        row = make_default_evaluate_size(pkg, timeout=1, inspect_stress_peak=True)(1)
        assert row["solver_executed"], row
        return row

    return run


def test_regional_peak_independent_of_global(observe):
    row = observe()
    assert row["stress_peak"]["location_mm"] == [0, 0, 10]
    assert row["region_peaks"] == {"rib": {
        "location_mm": [10, 0, 0], "value_mpa": 6.9282, "protected": False,
        "examined": True, "causes": ["concave_edge"]}}


@pytest.mark.parametrize("case", ["shared", "no_id", "conflict", "no_graph", "partial", "wrong_mesh", "band"])
def test_no_attribution(observe, case):
    row = observe(case)
    assert row["region_peaks"] == {}
    assert row["stress_peak"]["examined"] == (case != "wrong_mesh")


@pytest.mark.parametrize("case", ["unknown", "clamp", "loaded"])
def test_protected(observe, case):
    peak = observe(case)["region_peaks"]["rib"]
    assert peak["protected"] and peak["examined"]
    assert ("restrained_face" in peak["causes"]) == (case == "clamp")


def test_regional_tie(observe):
    row = observe("regional_tie")
    peak = row["region_peaks"]["rib"]
    assert not peak["examined"] and "Tied" in peak["reason"]
    assert row["stress_peak"]["examined"]


def test_separate_regions_sharing_support_nodes(observe):
    peaks = observe("two")["region_peaks"]
    assert peaks.keys() == {"rib", "wall"}
    assert peaks["rib"]["value_mpa"] == 6.9282 and peaks["rib"]["protected"]
    assert peaks["wall"]["value_mpa"] == 17.3205 and peaks["wall"]["protected"]
    assert "concentrated_load" in peaks["wall"]["causes"]
