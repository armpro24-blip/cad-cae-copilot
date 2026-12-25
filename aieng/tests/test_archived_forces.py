"""Exercise optional force evidence through the read-only run query."""
from zipfile import ZipFile

import pytest

from aieng.simulation.displacement_peak import archived_displacement_peak


DECK = """*NODE
1,0,0,0
2,1,0,0
3,0,1,0
4,0,0,1
*ELEMENT,TYPE=C3D4,ELSET=BODY
1,1,2,3,4
*MATERIAL,NAME=AL
*ELASTIC
69000.,0.33
*SOLID SECTION,ELSET=BODY,MATERIAL=AL
*NSET,NSET=BASE
1,2,3
*BOUNDARY
BASE,1,3
*STEP
*STATIC
*CLOAD
4,1,-1
4,2,2
4,3,-3
*NODE FILE
U
*NODE PRINT,NSET=BASE,TOTALS=ONLY
RF
*END STEP
"""
DAT = """S T E P   1
INCREMENT 1
total force (fx,fy,fz) for set BASE and time  0.1000000E+01
 1.000000E+00 -2.000000E+00  4.000000E+00
"""
FRD = """    2C                         4     1
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 1.00000E+00 0.00000E+00 0.00000E+00
 -1         3 0.00000E+00 1.00000E+00 0.00000E+00
 -1         4 0.00000E+00 0.00000E+00 1.00000E+00
 -3
    3C                         1     1
 -1         1    3    0    1
 -2         1         2         3         4
 -3
  100CL  101 1.000000000           4                     0    1           1
 -4  DISP        3    1
 -5  D1
 -5  D2
 -5  D3
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 0.00000E+00 0.00000E+00 0.00000E+00
 -1         3 0.00000E+00 0.00000E+00 0.00000E+00
 -1         4 3.00000E+00 4.00000E+00 0.00000E+00
 -3
 9999
"""


def query(tmp_path, *, deck=DECK, dat=DAT, frd=FRD, unit="N"):
    path = tmp_path / "test.aieng"
    prefix = "simulation/runs/selected/"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", '{"units":{"length":"mm","force":"%s"}}' % unit)
        archive.writestr(prefix + "solver_input.inp", deck)
        archive.writestr(prefix + "outputs/result.frd", frd)
        archive.writestr("simulation/runs/other/outputs/result.dat", DAT)
        if dat is not None:
            archive.writestr(prefix + "outputs/result.dat", dat)
    original = path.read_bytes()
    peak = archived_displacement_peak(path, "selected")
    assert path.read_bytes() == original
    assert peak["max_magnitude"] == 5 and peak["peak_nodes"][0]["node_id"] == 4
    assert peak["geometry_link"]["status"] == "unverified"
    assert "load_set_displacements" not in peak
    return peak["static_forces"]


def test_peak_refuses_wrong_frd_hash(tmp_path):
    import hashlib
    import json

    query(tmp_path, dat=None)
    path = tmp_path / "test.aieng"
    with ZipFile(path, "a") as archive:
        archive.writestr("simulation/runs/selected/solver_run.json", json.dumps({
            "artifact_sha256": {
                "solver_input.inp": hashlib.sha256(DECK.encode()).hexdigest(),
                "outputs/result.frd": "0" * 64,
            },
        }))
    with pytest.raises(ValueError, match="geometry link mismatch: Solver outputs/result.frd hash"):
        archived_displacement_peak(path, "selected")


def test_measured_not_inferred_reaction(tmp_path):
    evidence = query(tmp_path)
    assert evidence["loaded"]["applied_n"] == [-1, 2, -3]
    assert evidence["support"]["max_mm"] == [1, 1, 0]
    assert evidence["reaction_n"] == [1, -2, 4]
    assert evidence["residual_xyz_n"] == [0, 0, 1]
    assert evidence["residual_n"] == 1


@pytest.mark.parametrize("dat", [
    None, DAT + DAT, DAT.replace("BASE", "OTHER"), DAT.replace("E+01", "E+00"),
    DAT.replace("P   1", "P   2"), DAT[:-2], DAT.replace("4.000000E+00", "NaN"),
])
def test_no_matching_reaction_preserves_deck_evidence(tmp_path, dat):
    evidence = query(tmp_path, dat=dat)
    assert evidence["loaded"]["applied_n"] == [-1, 2, -3]
    assert evidence["reaction_status"] == "unavailable"
    assert "reaction_n" not in evidence and "residual_n" not in evidence


@pytest.mark.parametrize("changes", [
    {"deck": DECK.replace("*CLOAD", "*CLOAD,OP=NEW")},
    {"deck": DECK.replace("4,2,2", "1,2,2")},
    {"deck": DECK.replace("4,2,2", "4,1,2")},
    {"deck": DECK.replace("BASE,1,3", "BASE,1,2")},
    {"deck": DECK.replace("4,0,0,1", "4,0,0,2")},
    {"deck": DECK.replace("1,1,2,3,4", "1,1,3,2,4")},
    {"frd": FRD.replace("1.000000000", "0.500000000")},
    {"unit": "lbf"},
])
def test_force_errors_do_not_hide_peak(tmp_path, changes):
    assert query(tmp_path, **changes)["status"] == "unavailable"


def test_multiple_steps_still_rejected(tmp_path):
    with pytest.raises(ValueError, match="static"):
        query(tmp_path, deck=DECK + "*STEP\n*STATIC\n*END STEP")
