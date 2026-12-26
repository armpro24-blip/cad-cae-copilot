"""Deck-based restraint and load evidence, independent of CAD target IDs."""
import json

import pytest

from aieng.simulation.static_setup_summary import setup_summary
from aieng.simulation.surface_loads import parse_mesh


DECK = """*NODE
1,-4,0,1
2,-4,2,-1
3,6,0,0
4,6,2,0
*NSET,NSET=BC_001
1,2
*NSET,NSET=LOAD_001,GENERATE
3,4,1
*BOUNDARY
BC_001,1,2,0
*STEP, NAME=static
*STATIC
*CLOAD
LOAD_001,2,-5
*END STEP
"""


def _summary(deck):
    nodes, _, sets = parse_mesh(deck, strict_nsets=True)
    result = setup_summary(deck, nodes, sets)
    json.dumps(result, allow_nan=False)
    return result


def test_set_force_is_per_node():
    result = _summary(DECK)
    assert result["status"] == "available"
    assert result["sets"]["BC_001"] == {
        "node_count": 2, "min_mm": [-4, 0, -1], "max_mm": [-4, 2, 1], "fixed_dofs": [1, 2],
    }
    assert result["concentrated_force"] == {
        "node_count": 2, "min_mm": [6, 0, 0], "max_mm": [6, 2, 0], "total_n": [0, -10, 0],
    }


def test_nonzero_nodes_can_be_a_subset_of_load_set():
    result = _summary(DECK.replace("LOAD_001,2,-5", "3,2,-5\n3,2,5\n4,1,2\n4,3,-4"))
    assert result["sets"]["LOAD_001"] == {
        "node_count": 2, "min_mm": [6, 0, 0], "max_mm": [6, 2, 0],
    }
    assert result["concentrated_force"] == {
        "node_count": 1, "min_mm": [6, 2, 0], "max_mm": [6, 2, 0], "total_n": [2, 0, -4],
    }


@pytest.mark.parametrize(("old", "new"), [
    ("*END STEP", "*DLOAD\n1,P1,2\n*END STEP"),
    ("*CLOAD", "*CLOAD,AMPLITUDE=A"),
    ("*STEP", "*EQUATION\n2\n1,1,1,1,2,1\n*STEP"),
    ("1,2,0", "1,2,1"),
    ("1,2,0", "1,6,0"),
    ("BC_001,1", "1,1"),
    ("*NSET,NSET=BC_001\n1,2\n*NSET,NSET=LOAD_001,GENERATE\n3,4,1\n*BOUNDARY\nBC_001,1,2,0",
     "*NSET,NSET=LOAD_001\n3,4\n*BOUNDARY"),
    ("3,4,1", "3,5,1"),
    ("*BOUNDARY", "*NSET,NSET=LOAD_002\n1\n*BOUNDARY"),
    ("-5", "-5\n2,1,10"),
    ("-5", "nan"),
    ("-5", "0"),
    ("6,2,0", "6,inf,0"),
    ("LOAD_001,2", "unmapped_target,2"),
])
def test_no_partial_evidence(old, new):
    result = _summary(DECK.replace(old, new))
    assert result.keys() == {"status", "reason"}
    assert result["status"] == "unknown"
    assert result["reason"] and "unmapped_target" not in result["reason"]


@pytest.mark.parametrize("rows", [
    "",  # missing
    "3,2,0\n4,2,0",  # partial
    "3,2,0\n4,2,1\n5,2,0",  # mixed
    "3,2,0\n4,2,0.0\n5,2,0",  # not generator formatting
    "3,2,0\n4,1,0\n5,2,0",  # mixed DOF
    "3,2,0\n4,2,0\n4,2,0",  # duplicate
    "LOAD_002,2,0",  # not a face block
])
def test_zero_rows_require_a_complete_generated_face(rows):
    deck = (DECK.replace("*NSET,NSET=BC_001", "5,6,0,1\n6,-4,0,0\n*ELEMENT,TYPE=C3D4\n"
                         "1,1,2,6,3\n2,3,4,5,6\n*NSET,NSET=BC_001")
            .replace("LOAD_001,GENERATE\n3,4,1", "LOAD_001\n1,2,6\n*NSET,NSET=LOAD_002\n3,4,5")
            .replace("LOAD_001,2,-5", "1,2,-5\n2,2,-5\n6,2,-5\n" + rows))
    assert _summary(deck)["status"] == "unknown"
