import pytest

from app.point_dat import read


INP = b"""** global nodes
*NODE,NSET=PAIR
8,1,2,3
2,0,0,0
*STEP
*STATIC
*NODE PRINT,NSET=PAIR
U
*END STEP
"""
DAT = b""" S T E P   1
 INCREMENT 1
 displacements (vx,vy,vz) for set PAIR and time  0.1000000E+01

 2 0 0 0
 8 -1E-3 2E-3 3E-3
"""


def test_static_pairs_by_node_id_in_native_units():
    result = DAT + b"\n forces (fx,fy,fz) for set ROOT and time 1\n 2 1 2 3\n"
    assert read(result, INP, 1) == {
        8: ((1, 2, 3), (-0.001, 0.002, 0.003)),
        2: ((0, 0, 0), (0, 0, 0)),
    }


@pytest.mark.parametrize("deck", [
    None, INP + b"*STEP\n*STATIC\n*END STEP",
    INP.replace(b"*STATIC", b"*FREQUENCY"),
    INP.replace(b"*STATIC", b"*DYNAMIC"),
    INP.replace(b"*STATIC", b"*UNKNOWN"),
    INP.replace(b"*STEP", b"*TRANSFORM,NSET=PAIR\n*STEP"),
    INP.replace(b"8,1", b"2,1"),
])
def test_requires_single_global_static_deck(deck):
    with pytest.raises(ValueError):
        read(DAT, deck, 1)


@pytest.mark.parametrize("result", [
    DAT + DAT, DAT + b" INCREMENT 2\n", DAT.replace(b"INCREMENT 1", b"INCREMENT 2"),
    DAT.replace(b"PAIR", b"OTHER"), DAT.replace(b"8 -1", b"2 -1"),
    DAT.replace(b"3E-3", b"nan"), DAT.replace(b"3E-3", b""),
])
def test_rejects_ambiguous_or_incomplete_displacements(result):
    with pytest.raises(ValueError):
        read(result, INP, 1)


def test_no_other_case():
    with pytest.raises(ValueError, match="case 1"):
        read(DAT, INP, 2)
