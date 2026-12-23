"""A constant-strain tetrahedron: vertical load carried entirely by node 1."""
from pathlib import Path

import pytest

from app import simulation_runner as sr
from app.load_margin import probe_margin

DECK = """*HEADING
reference
*NODE
1,0.,0.,0.
2,1.,0.,0.
3,0.,1.,0.
4,0.,0.,1.
*ELEMENT,TYPE=C3D4,ELSET=E
1,1,2,3,4
*MATERIAL,NAME=M
*ELASTIC
70000.,0.3
*SOLID SECTION,ELSET=E,MATERIAL=M
*BOUNDARY
1,1,3,0
2,1,3,0
3,1,3,0
*STEP
*STATIC
1.,1.
*CLOAD
4,3,100.
*NODE FILE
U, RF
*EL FILE
S
*END STEP
"""


@pytest.mark.parametrize("first, expected", [
    ([0, 0, -70], "unbalanced"), ([0, 0], "unknown"), ([0, 0, float("nan")], "unknown"),
])
def test_bad_reactions_cannot_win(first, expected):
    from aieng.simulation.force_balance import force_balance
    from aieng.converters.sizing_sweep import rank_sizing_sweep

    field = {"field_name": "FORC", "components": ["F1", "F2", "F3"], "step": {"value": 1},
             "node_data": {1: first, 2: [0]*3, 3: [0]*3, 4: [0, 0, 100]}}
    balance = force_balance(DECK, [field])
    assert balance["status"] == expected
    row = {"value": 1, "solver_executed": True, "force_balance": balance,
           "metrics": {"max_displacement": 0.1}}
    report = rank_sizing_sweep([row], objective="min_displacement", displacement_limit=1)
    assert not report["recommended"] and not report["safe_to_apply"]


def test_missing_support_cannot_look_balanced():
    from aieng.simulation.force_balance import force_balance

    field = {"field_name": "FORC", "components": ["F1", "F2", "F3"], "step": {"value": 1},
             "node_data": {1: [0, 0, -100], 2: [0, 0, 0], 4: [0, 0, 100]}}
    assert force_balance(DECK, [field])["status"] == "unknown"
    field["node_data"][3] = [0, 0, 0]
    assert force_balance(DECK, [field])["status"] == "balanced"
    assert force_balance(DECK, [])["status"] == "unknown"


def test_independent_reactions_and_margin(tmp_path: Path):
    if not sr._find_ccx():
        pytest.skip("requires CalculiX")
    job = tmp_path / "test.inp"
    job.write_text(DECK)
    rc, log, frd = sr._run_calculix(job, tmp_path)
    assert rc == 0 and frd, log
    result = sr._extract_metrics(frd)
    balance = result["force_balance"]
    assert balance["status"] == "balanced"
    # eps_x = eps_y = 0, sigma_x/sigma_z = nu/(1-nu).
    lateral = 100 * 0.3 / 0.7
    for support, expected in {"1": [-lateral, -lateral, -100],
                              "2": [lateral, 0, 0], "3": [0, lateral, 0]}.items():
        assert balance["supports_n"][support] == pytest.approx(expected, rel=5e-6)
    nominal = result["load_cases"][0]["metrics"]["max_von_mises_stress"]["value"]
    assert nominal == pytest.approx(600 * (1 - 0.3 / 0.7), rel=1e-5)
    for limit, status in [(360, "no_margin"), (450, "passes_tested_load")]:
        check = probe_margin({"static_deck": DECK, "force_balance": balance},
                             {"allowable_stress": limit, "displacement_limit": None}, 60)
        assert check["status"] == status, check
        assert check["extra_solves"] == 1
        assert check["rotation_axis"] == [0, 1, 0]
        assert check["tested_direction"] == pytest.approx([0.08715574, 0, 0.9961947])
        assert check["force_balance"]["applied_n"] == pytest.approx([9.5871317, 0, 109.581417])
    assert job.read_text() == DECK
