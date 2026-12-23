"""Signed LOAD-set readings must come from the selected run, not the latest setup."""
import json
import zipfile

import pytest

from aieng.cae_run_comparison import compare_runs
from aieng.simulation.frd_result_extractor import write_computed_metrics_package


KEY = "load_set_displacements"


def _row(i, xyz):
    return f" -1{i:10d}" + "".join(f"{v:12.5E}" for v in xyz) + "\n"


def _run(zf, run_id, *, members="1,2", fault=""):
    base = f"simulation/runs/{run_id}/"
    inp, result = base + "solver_input.inp", base + "outputs/result.frd"
    title = f"AIENG generated solver input - model_id=test run_id={run_id}"
    stamp = "2026-01-01T10:00:00Z"
    deck = f"""*HEADING
{title}
Generated at: {stamp}
*NODE
1,1,0,0
2,2,0,0
3,3,0,0
*NSET,NSET=LOAD_001
{members}
*NSET,NSET=LOAD_002,GENERATE
2,3,1
*STEP, NAME=static
*STATIC
1.0,1.0
*CLOAD
LOAD_001,3,-2
LOAD_002,2,1
*NODE FILE
U
*END STEP
"""
    if fault == "nonlinear":
        deck = deck.replace("*STEP,", "*STEP,NLGEOM,")
    if fault == "malformed":
        deck = deck.replace(members + "\n*NSET", "1,BAD,2\n*NSET")
    if fault == "mesh":
        deck = deck.replace("2,2,0,0", "2,7,0,0")
    if fault == "regenerated":
        deck = deck.replace(stamp, "2026-01-01T10:00:01Z")
    zf.writestr(inp, deck)
    zf.writestr(base + "deck_provenance.json", json.dumps({
        "run_id": run_id, "solver_input": inp, "generated_at_utc": stamp,
        "setup_nsets": {"LOAD_001": ["load_001"], "LOAD_002": ["load_002"]},
    }))
    zf.writestr(base + "solver_run.json", json.dumps({
        "run_id": run_id, "solver": "CalculiX", "analysis_type": "static",
        "state": "completed", "solved": fault != "failed", "return_code": 0,
        "started_at": stamp, "input_files": [inp], "output_files": [result],
    }))
    coords = "".join(_row(i, (i, 0, 0)) for i in range(1, 4))
    data = _row(1, (-3, 0, -4)) + _row(3, (0, 0, -99))
    if fault == "mixed":
        data += " -4  STRESS       3    1\n"
    if fault != "missing":
        data += _row(2, (2, -1, float("nan") if fault == "nan" else 1))
    if fault == "duplicate":
        data += _row(1, (0, 1, 2))
    block = (
        "  100CL  101 1.000000000           3                     0    1           1\n"
        " -4  DISP        3    1\n -5  D1\n -5  D2\n -5  D3\n" + data + " -3\n"
    )
    frd = (
        f"    1C\n    1U{title}\n    1UGenerated at: {stamp}\n"
        f"    2C                         3                                     1\n{coords} -3\n"
        + block * (2 if fault == "multiple" else 1) + " 9999\n"
    ).encode()
    zf.writestr(result, frd)
    return frd


def test_extract_and_compare_own_sets(tmp_path):
    package, staged = tmp_path / "test.aieng", tmp_path / "out.frd"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm"}}')
        staged.write_bytes(_run(zf, "run_001"))
        _run(zf, "run_002", members="3")
        zf.writestr("simulation/solver_settings.json", '{"analysis_type":"buckling"}')
    metrics = write_computed_metrics_package(package, staged, run_id="run_001")
    assert metrics["load_cases"][0]["metrics"]["max_displacement"]["value"] == 99
    result = metrics[KEY]
    assert result["unit"] == "mm" and result["frame"] == "global"
    first = result["sets"]["LOAD_001"]
    assert first["node_count"] == 2
    assert first["Uz"] == {"min": {"node": 1, "value": -4}, "max": {"node": 2, "value": 1}}
    assert first["Ux"]["min"]["value"] == -3 and first["Uy"]["min"]["value"] == -1
    assert result["sets"]["LOAD_002"]["Uz"]["min"]["value"] == -99
    before = package.read_bytes()
    comparison = compare_runs(package)
    assert package.read_bytes() == before
    assert comparison["baseline"][KEY] == result
    assert comparison["current"][KEY]["sets"]["LOAD_001"]["Uz"]["min"]["value"] == -99
    assert KEY not in compare_runs(package, load_case_id="absent")["baseline"]
    assert KEY not in write_computed_metrics_package(package, staged, run_id="run_002")
    assert KEY not in write_computed_metrics_package(package, staged)


@pytest.mark.parametrize("fault", [
    "failed", "regenerated", "mesh", "missing", "duplicate", "nan", "multiple",
    "nonlinear", "malformed", "units", "mixed",
])
def test_unverified_side_has_no_signed_values(tmp_path, fault):
    package = tmp_path / "test.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", "{}" if fault == "units" else '{"units":{"length":"mm"}}')
        _run(zf, "run_001", fault=fault)
        _run(zf, "run_002")
    comparison = compare_runs(package)
    assert comparison["status"] == "ok" and KEY not in comparison["baseline"]
    assert (KEY in comparison["current"]) == (fault != "units")
