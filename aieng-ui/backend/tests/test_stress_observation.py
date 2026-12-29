"""Exercise the actual deck generator and FRD extractor without launching a solver."""
import json
import zipfile

import pytest

from app import simulation_runner as runner, stress_peak_check


MESH = """*NODE
1,0,0,0
2,10,0,0
3,0,10,0
4,0,0,10
*ELEMENT, TYPE=C3D4
1,1,2,3,4
"""

RESULTANTS = {
    "bearing": {"direction": [-1, -1, -1], "total_force_n": 20},
    "torque": {"direction": [0, 0, 1], "torque_n_m": 1},
    "remote_force": {"direction": [0, 0, -1], "total_force_n": 20, "point_mm": [30, 0, 0]},
    "gravity": {"direction": [0, 0, -1], "acceleration_mm_s2": 9810, "target": "EALL"},
}


def _frd(case):
    def row(node, *values):
        return f" -1{node:10}" + "".join(f"{v:12.5E}" for v in values)

    lines = ["    2C                             4                                     1",
             row(1, 0, 0, 0), row(2, 10, 0, 0), row(3, 0, 10, 0),
             row(4, 0, 0, 11 if case == "wrong_mesh" else 10), " -3"]
    stress = ["  100CL  101 1.000000000           4                     0    1           1",
              " -4  STRESS      6    1"]
    stress.extend(f" -5  {c}" for c in "SXX SYY SZZ SXY SYZ SZX".split())
    for i in range(1, 5):
        peak = i == 4 or (case == "tie" and i == 2)
        stress.append(row(i, 0, 0, 0, 10 if peak else 1, 0, 0))
    stress.append(" -3")
    return "\n".join(lines + stress * (2 if case == "multiple" else 1))


@pytest.mark.parametrize(("case", "causes"), [
    ("default", None), ("face", []), ("point", ["concentrated_load"]),
    ("clamp", ["restrained_face"]), ("corner", ["concave_edge"]),
    ("unsupported", None), ("pressure", []), ("bearing", []), ("torque", []), ("remote_force", []), ("gravity", []),
    ("line", None), ("wrong_mesh", None), ("multiple", None), ("tie", None), ("no_step_reader", None),
])
def test_solve_observation(tmp_path, monkeypatch, case, causes):
    package = tmp_path / "test.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("simulation/setup.yaml", "materials: {steel: {youngs_modulus_mpa: 210000, poisson_ratio: 0.3, density_kg_m3: 7850}}")
        archive.writestr(runner.GEOMETRY_STEP_MEMBERS[0], b"STEP")
        archive.writestr(runner._PARSED_BCS_PATH, json.dumps({"boundary_conditions": [
            {"target": "FIX", "dof_start": 1, "dof_end": 2},
            {"target": "FIX", "dof_start": 3, "dof_end": 3},
        ]}))
        load = {"target": "FORCE", "dof": 2, "value": 20}
        if case == "unsupported":
            load["type"] = "moment"
        elif case == "pressure":
            load = {"type": "pressure", "target": "FORCE", "pressure_mpa": 20}
        elif case in RESULTANTS:
            load = {"type": case, "id": "l", "target": "FORCE", **RESULTANTS[case]}
        archive.writestr(runner._PARSED_LOADS_PATH, json.dumps({"loads": [load]}))

    def solve(deck, work, timeout):
        path = deck.with_suffix(".frd")
        path.write_text(_frd(case))
        return 0, "", path, None

    def samples(path, spacing, location, size):
        assert path.read_bytes() == b"STEP"
        if case == "no_step_reader":
            raise ImportError
        return ([(0, 0, 9)] if case == "corner" else []), {}

    mesh = tmp_path / "mesh.inp"
    mesh.write_text(MESH)
    force = {"point": [4], "line": [1, 4]}.get(case, [2, 3, 4])
    nsets = {"FIX": [1, 2, 4 if case == "clamp" else 3], "FORCE": force}
    monkeypatch.setattr(runner, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(runner, "normalize_cae_bindings", lambda p: None)
    monkeypatch.setattr(runner, "validate_cae_topology_references", lambda p: {"valid": True})
    monkeypatch.setattr(runner, "_mesh_with_gmsh", lambda *a, **kw: mesh)
    monkeypatch.setattr(runner, "_build_nsets", lambda *a, **kw: nsets)
    monkeypatch.setattr(runner, "_run_calculix_with_crash_retry", solve)
    monkeypatch.setattr(stress_peak_check, "concave_edge_evidence", samples)

    options = {} if case == "default" else {"inspect_stress_peak": True}
    result = runner.solve_package_static(package, **options)
    if case == "unsupported":
        assert result["status"] == "solve_error" and "'moment'" in result["error"]
        return
    assert result["status"] == "success", result.get("error")
    assert result["metrics"]["max_von_mises_stress"] == 17.3205
    if case == "default":
        assert "stress_peak" not in result
        return
    peak = result["stress_peak"]
    assert peak["value_mpa"] == result["metrics"]["max_von_mises_stress"]
    if causes is None:
        assert not peak["examined"] and peak["reason"]
    else:
        assert peak["examined"], peak
        assert peak["location_mm"] == [0.0, 0.0, 10.0]
        assert peak["causes"] == causes
