"""Package-level CalculiX card and refusal checks; no solver required."""
import json
import zipfile

import pytest

from aieng.simulation.deck_generator import (
    DeckGenerationError,
    SOLVER_INPUT_PATH_TEMPLATE,
    generate_solver_input_package,
)


MESH = """*NODE
1, 0, 0, 0
2, 1, 0, 0
3, 0, 1, 0
4, 0, 0, 1
*ELEMENT, TYPE=C3D4, ELSET=ALL
1, 1, 2, 3, 4
*NSET, NSET=NALL
1, 2, 3, 4
*NSET, NSET=FIX
1, 2, 3
*NSET, NSET=A
1
*NSET, NSET=B
2
*NSET, NSET=C
3
*SOLID SECTION, ELSET=ALL, MATERIAL=Steel
"""


@pytest.fixture
def case():
    settings = {
        "analysis_type": "thermal_structural",
        "reference_temperature": 20,
        "thermal_cycle": {"time_step_s": 0.1, "temperatures_c": {
            "A": [[0, 20], [0.3, 90], [10, 20]],
            "B": [[0, 20], [10, -5]],
        }},
    }
    material = {
        "name": "Steel", "youngs_modulus_mpa": 210000, "poisson_ratio": 0.3,
        "density_kg_m3": 7850, "specific_heat_j_kg_k": 500,
        "thermal_expansion_per_k": 1.2e-5, "thermal_conductivity_w_mk": 50,
    }
    bcs = [{"target": "FIX", "dof_start": 1, "dof_end": 3, "value": 0}]
    bcs.extend({"target": key, "dof_start": 11, "dof_end": 11, "value": 20} for key in "ABC")
    return settings, material, bcs


def _package(tmp_path, case, source="setup"):
    settings, material, bcs = case
    package = tmp_path / "cycle.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("simulation/cae_imports/source_solver_deck.inp", MESH)
        archive.writestr("simulation/solver_settings.json", json.dumps(settings))
        archive.writestr("simulation/cae_imports/parsed_boundary_conditions.json",
                         json.dumps({"boundary_conditions": bcs}))
        if source == "setup":
            archive.writestr("simulation/setup.yaml", json.dumps({"materials": {"Steel": material}}))
        else:
            archive.writestr("simulation/cae_imports/parsed_materials.json",
                             json.dumps({"materials": [material]}))
    return package


@pytest.mark.parametrize("source", ["setup", "parsed"])
def test_direct_step_and_absolute_amplitudes(tmp_path, case, source):
    package = _package(tmp_path, case, source)
    generate_solver_input_package(package, run_id="cycle")
    with zipfile.ZipFile(package) as archive:
        deck = archive.read(SOLVER_INPUT_PATH_TEMPLATE.format(run_id="cycle")).decode()
    model, step = deck.split("*STEP,")
    assert "STEADY STATE" not in deck
    assert "*DENSITY\n7.85e-09\n" in model
    assert "*SPECIFIC HEAT\n5e+08\n" in model
    assert "*CONDUCTIVITY\n50\n" in model
    assert "*EXPANSION, ZERO=20\n1.2e-05\n" in model
    assert "*INITIAL CONDITIONS, TYPE=TEMPERATURE\nNALL, 20\n" in model
    assert "*BOUNDARY\nFIX, 1, 3, 0\nC, 11, 11, 20\n" in model
    assert "A, 11" not in model and "B, 11" not in model
    assert "*AMPLITUDE, NAME=CYCLE_1\n0, 20\n0.3, 90\n10, 20\n" in model
    assert "*AMPLITUDE, NAME=CYCLE_2\n0, 20\n10, -5\n" in model
    assert "*UNCOUPLED TEMPERATURE-DISPLACEMENT, DIRECT\n0.1, 10\n" in step
    assert "*BOUNDARY, AMPLITUDE=CYCLE_1\nA, 11, 11, 1\n" in step
    assert "*BOUNDARY, AMPLITUDE=CYCLE_2\nB, 11, 11, 1\n" in step
    assert "*NODE FILE\nNT, U\n*EL FILE\nS\n*END STEP" in step


@pytest.mark.parametrize("path,value", [
    ((0, "analysis_type"), "static"),
    ((0, "reference_temperature"), None),
    ((0, "reference_temperature"), float("nan")),
    ((0, "thermal_cycle"), None),
    ((0, "thermal_cycle", "time_step_s"), 0),
    ((0, "thermal_cycle", "time_step_s"), True),
    ((0, "thermal_cycle", "temperatures_c"), {}),
    ((0, "thermal_cycle", "temperatures_c", "FIX"), [[0, 20], [10, 30]]),
    ((0, "thermal_cycle", "temperatures_c", "A", 0), [0.1, 20]),
    ((0, "thermal_cycle", "temperatures_c", "A", 0), [0, 30]),
    ((0, "thermal_cycle", "temperatures_c", "A", 1), [0, 10]),
    ((0, "thermal_cycle", "temperatures_c", "A", 1), [0.11, 10]),
    ((0, "thermal_cycle", "temperatures_c", "A", 1), [0.1, float("inf")]),
    ((0, "thermal_cycle", "temperatures_c", "B", 1), [9, 20]),
    ((0, "thermal_cycle", "temperatures_c"), {"A": [[0, 20], [10.1, 40]]}),
    ((1, "specific_heat_j_kg_k"), None),
    ((1, "specific_heat_j_kg_k"), -1),
    ((1, "density_kg_m3"), None),
    ((1, "density_kg_m3"), True),
    ((1, "thermal_conductivity_w_mk"), 0),
    ((1, "thermal_expansion_per_k"), "bad"),
    ((2, 1, "value"), 21),
    ((2, 3, "value"), 21),
    ((2, 3, "target"), "FIX"),
])
def test_invalid_input_leaves_package_untouched(tmp_path, case, path, value):
    parent = case
    for key in path[:-1]:
        parent = parent[key]
    if value is None and path[-1] != "thermal_cycle":
        parent.pop(path[-1])
    else:
        parent[path[-1]] = value
    package = _package(tmp_path, case)
    before = package.read_bytes()
    with pytest.raises(DeckGenerationError):
        generate_solver_input_package(package, run_id="cycle")
    assert package.read_bytes() == before
