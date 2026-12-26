"""Signed set readings must come from the selected run, not the latest setup."""
import hashlib
import json
import zipfile

import pytest

from aieng.cae_run_comparison import compare_runs
from aieng.simulation.frd_result_extractor import write_computed_metrics_package


KEY = "load_set_displacements"


def _row(i, xyz):
    return f" -1{i:10d}" + "".join(f"{v:12.5E}" for v in xyz) + "\n"


def _run(zf, run_id, *, members="1,2", fault="", analysis="static", cycle=False,
         model_id="test", stamp="2026-01-01T10:00:00Z", echo_width=66,
         origin=None, retry_from=None):
    base = f"simulation/runs/{run_id}/"
    inp, result = base + "solver_input.inp", base + "outputs/result.frd"
    title = f"AIENG generated solver input - model_id={model_id} run_id={origin or run_id}"
    if fault == "compact":
        title = f"AIENG run_id={run_id}"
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
"""
    setup = {"LOAD_001": ["load_001"], "LOAD_002": ["load_002"]}
    if analysis == "thermal_structural":
        deck = deck.replace("LOAD_001", "FRAME").replace("LOAD_002", "MOTOR")
        deck += """*NSET,NSET=SUPPORT
1
*NSET,NSET=NALL
1,2,3
*MATERIAL, NAME=steel
*CONDUCTIVITY
45
*EXPANSION, ZERO=20
1.2e-5
*BOUNDARY
SUPPORT, 1, 3, 0
FRAME, 11, 11, 20
MOTOR, 11, 11, 80
*INITIAL CONDITIONS, TYPE=TEMPERATURE
NALL, 20
*STEP, NAME=thermal_structural
*UNCOUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE
*NODE FILE
NT, U
*END STEP
"""
        if cycle:
            deck = deck.replace("MOTOR, 11, 11, 80\n", "").replace(
                "*BOUNDARY", "*DENSITY\n7e-9\n*SPECIFIC HEAT\n5e8\n"
                "*AMPLITUDE, NAME=HOT\n0,20\n1,80\n*BOUNDARY"
            ).replace("STEADY STATE", "DIRECT\n0.5, 1\n*BOUNDARY, AMPLITUDE=HOT\nMOTOR,11,11,1")
            deck = deck.replace("*END STEP", "*EL FILE\nS\n*END STEP")
        setup = {} if fault == "no_ids" else {"MOTOR": ["hot"], "SUPPORT": ["fixed"]}
        if fault == "no_conductivity":
            deck = deck.replace("*CONDUCTIVITY\n45\n", "")
        if fault == "no_expansion":
            deck = deck.replace("*EXPANSION, ZERO=20\n1.2e-5\n", "")
        if fault == "no_initial":
            deck = deck.replace("*INITIAL CONDITIONS, TYPE=TEMPERATURE\nNALL, 20\n", "")
        if fault == "initial_stress":
            deck = deck.replace("TYPE=TEMPERATURE", "TYPE=STRESS")
        if fault == "transient":
            deck = deck.replace(", STEADY STATE", "")
        if fault == "transform":
            deck = deck.replace("*BOUNDARY", "*TRANSFORM,NSET=MOTOR\n*BOUNDARY")
        if fault == "absent_set":
            deck = deck.replace("FRAME, 11", "UNKNOWN, 11")
    else:
        deck += """\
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
    if fault == "with_support":
        deck = deck.replace("*STEP,", "*NSET,NSET=BC_001\n1\n*BOUNDARY\nBC_001,1,3,0\n*STEP,")
    if fault == "nonlinear":
        deck = deck.replace("*STEP,", "*STEP,NLGEOM,")
    if fault == "malformed":
        deck = deck.replace(members + "\n*NSET", "1,BAD,2\n*NSET")
    if fault == "mesh":
        deck = deck.replace("2,2,0,0", "2,7,0,0")
    if fault == "regenerated":
        deck = deck.replace(stamp, "2026-01-01T10:00:01Z")
    zf.writestr(inp, deck)
    provenance = {
        "run_id": run_id, "solver_input": inp, "generated_at_utc": stamp,
        "setup_nsets": setup,
    }
    if retry_from:
        provenance["retry_from_run_id"] = retry_from
    zf.writestr(base + "deck_provenance.json", json.dumps(provenance))
    run = {
        "run_id": run_id, "solver": "CalculiX", "analysis_type": analysis,
        "state": "completed", "solved": fault != "failed", "return_code": 0,
        "started_at": stamp, "input_files": [inp], "output_files": [result],
    }
    if fault == "source":
        run.update(state="failed", solved=False, return_code=1, output_files=[])
        zf.writestr(base + "solver_run.json", json.dumps(run))
        return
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
    if analysis == "thermal_structural":
        temps = _row(1, (20,)) + _row(2, (80,))
        if fault != "partial_temp":
            temps += _row(3, (80,))
        block += (
            "  100CL  102 1.000000000           3                     0    1           1\n"
            " -4  NDTEMP      1    1\n -5  T\n" + temps + " -3\n"
        )
        if fault == "axis":
            block = block.replace("D1", "D2")
        if fault == "step":
            block = block.replace("0    1           1", "0    2           1")
    if cycle:
        stress = ("  100CL  103 1.000000000           3                     0    1           1\n"
                  " -4  STRESS      6    1\n"
                  + "".join(f" -5  {c}\n" for c in "SXX SYY SZZ SXY SYZ SZX".split())
                  + "".join(_row(i, (50, 0, 0, 0, 0, 0)) for i in range(1, 4))
                  + " -3\n")
        first = (block + stress).replace("1.000000000", "0.500000000").replace(
            "8.00000E+01", "5.00000E+01"
        ).replace("-9.90000E+01", "-1.00000E+01")
        second = block + stress.replace("5.00000E+01", "2.00000E+01")
        if fault == "off_grid":
            second = second.replace("1.000000000", "1.100000000")
        if fault == "mispaired":
            second = second.replace("102 1.000000000", "102 0.500000000")
        if fault == "missing_header":
            second = "".join(s for s in second.splitlines(True) if "100CL  102" not in s)
        if fault == "wrong_temperature":
            second = second.replace("8.00000E+01", "7.00000E+01")
        if fault == "no_stress":
            second = second.split("  100CL  103")[0]
        block = first + ("" if fault == "truncated" else second)
    frd = (
        f"    1C\n    1U{title[:echo_width]}\n    1UGenerated at: {stamp}\n"
        f"    2C                         3                                     1\n{coords} -3\n"
        + block * (2 if fault == "multiple" else 1) + " 9999\n"
    ).encode()
    zf.writestr(result, frd)
    if (retry_from and fault != "hashless") or fault in ("solver_input.inp", "outputs/result.frd"):
        run["artifact_sha256"] = {
            "solver_input.inp": hashlib.sha256(deck.encode()).hexdigest(),
            "outputs/result.frd": hashlib.sha256(frd).hexdigest(),
        }
        if fault in run["artifact_sha256"]:
            run["artifact_sha256"][fault] = "0" * 64
    zf.writestr(base + "solver_run.json", json.dumps(run))
    return frd


@pytest.mark.parametrize("fault", ["solver_input.inp", "outputs/result.frd"])
@pytest.mark.parametrize("retry", [True, False])
def test_static_signed_fields_reject_execution_hash_mismatch(tmp_path, retry, fault):
    package, staged = tmp_path / "test.aieng", tmp_path / "out.frd"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm"}}')
        source = "run_001" if retry else None
        if retry:
            _run(zf, source, fault="source")
        staged.write_bytes(_run(zf, "run_002", origin=source, retry_from=source, fault=fault))
    assert KEY not in write_computed_metrics_package(package, staged, run_id="run_002")


@pytest.mark.parametrize("fault", ["", "changed", "completed", "cycle", "hashless", "foreign"])
def test_static_exact_retry_chain(tmp_path, fault):
    package = tmp_path / "retry.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm","force":"N"}}')
        _run(zf, "run_001")
        _run(zf, "run_002", fault="" if fault == "completed" else "source",
             members="1" if fault == "changed" else "1,2",
             retry_from="run_003" if fault == "cycle" else None)
        _run(zf, "run_003", origin="run_002", retry_from="run_002", fault="source")
        _run(zf, "run_004", origin="run_002", retry_from=None if fault == "foreign" else "run_003",
             fault=fault)
    side = compare_runs(package, baseline_run="run_001", current_run="run_004")["current"]
    if fault:
        assert KEY not in side and "static_model" not in side
        assert side["force_balance"]["reason"] == "Unverified static deck or FRD"
    else:
        assert side[KEY]["run_id"] == "run_004"
        assert side[KEY]["sets"]["LOAD_001"]["Uz"]["min"]["value"] == -4


@pytest.mark.parametrize("width, stamp, expected", [
    (66, "2026-01-01T09:59:59Z", True),
    (65, "2026-01-01T09:59:59Z", False),
    (66, "2026-01-01T10:00:00Z", False),  # identical echoed title and stamp
])
def test_static_fixed_width_heading(tmp_path, width, stamp, expected):
    package, staged = tmp_path / "test.aieng", tmp_path / "out.frd"
    model = "123456789abc"  # 67-byte title; 1U drops the distinguishing digit
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm"}}')
        staged.write_bytes(_run(zf, "run_001", model_id=model, echo_width=width, stamp=stamp))
        _run(zf, "run_002", model_id=model)
    metrics = write_computed_metrics_package(package, staged, run_id="run_001")
    assert (KEY in metrics) == expected
    baseline = compare_runs(package)["baseline"]
    assert (KEY in baseline) == expected
    if expected:
        assert baseline[KEY] == metrics[KEY]
        assert baseline[KEY]["sets"]["LOAD_001"]["Uz"]["min"]["value"] == -4


def test_truncated_compact_title_is_not_legacy_evidence(tmp_path):
    package, staged = tmp_path / "test.aieng", tmp_path / "out.frd"
    run_id = "r" * 64
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm"}}')
        staged.write_bytes(_run(zf, run_id, fault="compact"))
    assert KEY not in write_computed_metrics_package(package, staged, run_id=run_id)


@pytest.mark.parametrize("force_unit", ["N", "lbf"])
def test_static_deck_without_rf(tmp_path, force_unit):
    package = tmp_path / "test.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"units": {"length": "mm", "force": force_unit}}))
        _run(zf, "run_001", fault="with_support")
        _run(zf, "run_002")  # missing restraints as well as RF
    comparison = compare_runs(package)
    assert "static_model" not in comparison["current"]
    baseline = comparison["baseline"]
    assert baseline["force_balance"]["status"] == "unknown"
    if force_unit != "N":
        assert "static_model" not in baseline
        return
    model = baseline["static_model"]
    assert model["source"] == "simulation/runs/run_001/solver_input.inp"
    assert model["setup"]["sets"]["BC_001"]["fixed_dofs"] == [1, 2, 3]
    assert model["mesh"]["status"] == model["material"]["status"] == "unknown"
    assert "mesh_mass_g" not in model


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


@pytest.mark.parametrize("fault", [
    "", "no_ids", "transient", "transform", "absent_set", "regenerated", "failed",
    "mesh", "multiple", "missing", "partial_temp", "axis", "step", "nan",
    "no_conductivity", "no_expansion", "no_initial", "initial_stress",
])
def test_temperature_boundary_samples(tmp_path, fault):
    package, staged = tmp_path / "test.aieng", tmp_path / "out.frd"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm"}}')
        staged.write_bytes(_run(zf, "run_001", members="1", fault=fault, analysis="thermal_structural"))
    metrics = write_computed_metrics_package(package, staged, run_id="run_001")
    assert KEY not in metrics and "force_balance" not in metrics
    if fault not in ("", "no_ids"):
        assert "boundary_set_displacements" not in metrics
        return
    result = metrics["boundary_set_displacements"]
    assert result["frame"] == "global" and result["unit"] == "mm" and result["run_id"] == "run_001"
    assert set(result["sets"]) == {"FRAME", "MOTOR"}
    frame, motor = result["sets"]["FRAME"], result["sets"]["MOTOR"]
    assert "targets" not in frame and frame["Ux"]["max"] == {"value": -3, "node": 1}
    if fault == "no_ids":
        assert "targets" not in motor
    else:
        assert motor["targets"] == ["hot"]
    assert motor["node_count"] == 2
    assert motor["Ux"]["max"] == {"value": 2, "node": 2}
    assert motor["Uy"]["min"] == {"value": -1, "node": 2}
    assert motor["Uz"] == {"min": {"value": -99, "node": 3}, "max": {"value": 1, "node": 2}}


@pytest.mark.parametrize("fault", [
    "", "failed", "regenerated", "mesh", "missing", "partial_temp", "duplicate", "axis",
    "mispaired", "missing_header", "wrong_temperature", "truncated", "multiple", "no_stress",
    "different_file", "nan", "transform", "off_grid", "no_expansion", "no_initial",
])
def test_cycle_requires_complete_paired_run_output(tmp_path, fault):
    package, staged = tmp_path / "test.aieng", tmp_path / "out.frd"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", '{"units":{"length":"mm"}}')
        zf.writestr("simulation/solver_settings.json", '{"analysis_type":"static"}')
        data = _run(zf, "run_001", members="1", fault=fault, analysis="thermal_structural", cycle=True)
        staged.write_bytes(data + (b"\n" if fault == "different_file" else b""))
    if fault:
        with pytest.raises(ValueError):
            write_computed_metrics_package(package, staged, run_id="run_001")
        with zipfile.ZipFile(package) as zf:
            assert "results/computed_metrics.json" not in zf.namelist()
        return
    result = write_computed_metrics_package(package, staged, run_id="run_001")
    assert "boundary_set_displacements" not in result
    assert len(result["load_cases"]) == 1
    metrics = result["load_cases"][0]["metrics"]
    assert metrics["max_displacement"]["value"] == 99
    assert metrics["max_temperature"]["value"] == 80
    assert metrics["max_von_mises_stress"]["value"] == 50
    cycle = result["thermal_cycle"]
    assert (cycle["frame"], cycle["unit"], cycle["run_id"]) == ("global", "mm", "run_001")
    assert [s["time_s"] for s in cycle["samples"]] == [0.5, 1]
    for sample, z in zip(cycle["samples"], [-10, -99]):
        assert set(sample["sets"]) == {"FRAME", "MOTOR"}
        motor = sample["sets"]["MOTOR"]
        assert motor["node_count"] == 2 and motor["targets"] == ["hot"]
        assert motor["Uz"]["min"] == {"node": 3, "value": z}
        assert motor["Ux"]["max"] == {"node": 2, "value": 2}
