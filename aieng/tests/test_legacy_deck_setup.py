import io
import json
import zipfile

import pytest

from aieng.simulation.deck_generator import PARSED_BCS_PATH, PARSED_LOADS_PATH, deck_setup_changed


MEMBER = "simulation/runs/run_003/solver_input.inp"
DECK = """*HEADING
AIENG generated solver input - model_id=fork run_id=run_003
*NODE
1,0,0,0
2,1,0,0
3,1,1,0
4,2,0,0
*NSET,NSET=BC_001
1
*NSET,NSET=LOAD_001
2,3
*NSET,NSET=LOAD_002
4
*BOUNDARY
BC_001,1,3,0
*STEP
*STATIC
*CLOAD
2,3,-20.123456
3,3,-34.876543
LOAD_002,3,-35
*END STEP
"""


def _changed(values=(55, 35), direction=(0, 0, -1), last=3, deck=DECK, **metadata):
    provenance = {
        "solver_input": MEMBER, "run_id": "run_003",
        "setup_nsets": {"BC_001": ["bc_001"], "LOAD_001": ["load_001"], "LOAD_002": ["load_002"]},
        **metadata,
    }
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        archive.writestr(MEMBER, deck)
        archive.writestr(PARSED_LOADS_PATH, json.dumps({"loads": [
            {"target": f"LOAD_{i:03}", "direction": direction, "value_n": v}
            for i, v in enumerate(values, 1)
        ]}))
        archive.writestr(PARSED_BCS_PATH, json.dumps({"boundary_conditions": [
            {"target": "BC_001", "dof_start": 1, "dof_end": last},
        ]}))
        return deck_setup_changed(archive, provenance, MEMBER)


def test_legacy_static_cards_match_to_generator_precision():
    assert not _changed()
    assert _changed(values=(20, 70))
    assert _changed(direction=(0, 1, 0))
    assert _changed(direction=(0, 0, 1))
    assert _changed(last=2)
    assert not _changed()


@pytest.mark.parametrize("deck", [
    DECK.replace("*CLOAD", "*CLOAD,AMPLITUDE=A"),
    DECK.replace("4\n*BOUNDARY", "3,4\n*BOUNDARY"),
    DECK.replace("-35", "nan"),
])
def test_unknown_load_evidence_is_not_stale(deck):
    assert not _changed(values=(20, 70), deck=deck)


def test_do_not_attribute_unrelated_input():
    assert not _changed(last=2, solver_input="another.inp")
    assert not _changed(last=2, geometry_link={"solver_input_sha256": "0" * 64})
    assert not _changed(last=2, run_id="run_004")


def test_missing_force_or_direction_is_not_a_known_change():
    assert not _changed(values=(None, 35))
    assert not _changed(direction=[])
