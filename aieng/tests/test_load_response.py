"""Signed work on a generated quadratic face, through the archive query."""
import json
from zipfile import ZipFile

import pytest

from aieng.simulation.displacement_peak import archived_displacement_peak


def _query(tmp_path, sign=1, fault=""):
    path = tmp_path / "test.aieng"
    prefix = "simulation/runs/selected/"
    inp, frd = prefix + "solver_input.inp", prefix + "outputs/result.frd"
    stamp = "2026-01-01T10:00:00Z"
    title = "AIENG run_id=selected"
    points = [(0, 0, 0), (2, 0, 0), (0, 2, 0), (0, 0, 2), (.8, 0, 0),
              (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (0, 1, 1)]
    # Off-centre node 5 gives J/J0 = 1 + .4*(L2-L1). Integrating the
    # quadratic shape functions gives signed forces, including zero on 3.
    forces = {1: -3, 2: 3, 5: 50, 6: 54, 7: 46}
    deck = f"*HEADING\n{title}\nGenerated at: {stamp}\n*NODE\n"
    deck += "".join(f"{n},{x},{y},{z}\n" for n, (x, y, z) in enumerate(points, 1))
    deck += """*ELEMENT,TYPE=C3D10,ELSET=BODY
1,1,2,3,4,5,6,7,8,9,10
*MATERIAL,NAME=AL
*ELASTIC
69000.,0.33
*SOLID SECTION,ELSET=BODY,MATERIAL=AL
*NSET,NSET=BC_001
4,8,9,10
*NSET,NSET=LOAD_001
1,2,3,5,6,7
*BOUNDARY
BC_001,1,3,0
*STEP
*STATIC
1,1
*CLOAD
"""
    deck += "".join(f"{n},3,{sign*f}\n" for n, f in forces.items())
    deck += "*NODE FILE\nU,RF\n*END STEP\n"
    if fault == "mixed":
        deck = deck.replace("1,3,-3", "1,2,-3")
    if fault == "support":
        deck = deck.replace("BC_001,1,3,0", "BC_001,1,3,1")
    if fault == "extra_set":
        deck = deck.replace("*BOUNDARY", "*NSET,NSET=LOAD_002\n5\n*BOUNDARY")
    if fault == "mesh":
        deck = deck.replace("2,2,0,0", "2,3,0,0")
    if fault == "incomplete":
        deck = deck.replace("1,3,-3\n", "")

    def row(n, x, y, z):
        return f" -1{n:10d}{x:12.5E}{y:12.5E}{z:12.5E}\n"

    result = f"    1C\n    1U{title}\n    1UGenerated at: {stamp}\n    2C 10 1\n"
    result += "".join(row(n, *xyz) for n, xyz in enumerate(points, 1))
    result += " -3\n    3C 1 1\n -1 1 6 0 1\n -2 1 2 3 4 5 6 7 8 9 10\n -3\n"
    disp = {1: 4, 2: 1, 3: 10, 5: 1, 6: 2, 7: 3}
    if fault == "moving":
        disp[4] = 1
    scale = {"zero": 0, "negative": -1}.get(fault, 1)
    rf = {**forces, 4: -50, 8: 100, 9: -100, 10: -100}
    if fault == "unbalanced":
        rf[4] = 0
    for field, values in [("DISP", disp), ("FORC", rf)]:
        result += "  100CL  101 1.000000000          10                     0    1           1\n"
        result += f" -4  {field}        3    1\n" + "".join(f" -5  {field[0]}{i}\n" for i in (1, 2, 3))
        factor = sign * (scale if field == "DISP" else 1)
        result += "".join(row(n, 0, 0, factor * values.get(n, 0)) for n in range(10, 0, -1)) + " -3\n"
    units = {"length": "mm", "force": "N", "stress": "MPa"}
    if fault == "units":
        del units["force"]
    if fault == "stress":
        units["stress"] = "Pa"
    faces = ["face_001", "face_003"] if fault == "faces" else ["face_001"]
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"units": units}))
        archive.writestr(inp, deck)
        archive.writestr(frd, result + " 9999\n")
        archive.writestr(prefix + "solver_run.json", json.dumps({
            "run_id": "selected", "solver": "CalculiX", "state": "completed", "analysis_type": "static",
            "solved": True, "return_code": int(fault == "exit"), "started_at": stamp, "input_files": [inp], "output_files": [frd],
        }))
        archive.writestr(prefix + "deck_provenance.json", json.dumps({
            "run_id": "selected", "solver_input": inp, "generated_at_utc": stamp,
            "setup_nsets": {"LOAD_001": ["load_001"], "BC_001": ["bc_001"]},
            "setup_bindings": {"load_001": faces, "bc_001": ["face_002"]},
        }))
    before = path.read_bytes()
    peak = archived_displacement_peak(path, "selected")
    assert before == path.read_bytes()
    assert peak["max_magnitude"] == (0 if fault == "zero" else 10)
    return peak


@pytest.mark.parametrize("sign", [1, -1])
def test_signed_work(tmp_path, sign):
    peak = _query(tmp_path, sign)
    assert peak["load_set_displacements"]["sets"]["LOAD_001"]["node_count"] == 6
    result = peak["load_response"]
    assert result["nset"] == "LOAD_001" and result["global_axis"] == "Z"
    assert result["signed_force_n"] == 150 * sign
    # -3*4 + 3*1 + 50*1 + 54*2 + 46*3 = 287; neither mean nor peak.
    assert result["nodal_work_n_mm"] == 287
    assert result["force_weighted_displacement_mm"] == pytest.approx(287 / 150)
    assert result["effective_stiffness_n_per_mm"] == pytest.approx(150**2 / 287)


@pytest.mark.parametrize("fault", [
    "mixed", "support", "extra_set", "mesh", "moving", "zero", "negative", "units",
    "stress", "faces", "incomplete", "unbalanced", "exit",
])
def test_unverified_response_preserves_peak(tmp_path, fault):
    assert "load_response" not in _query(tmp_path, fault=fault)
