import json
import zipfile
from pathlib import Path

import pytest

from aieng.assembly.clearance import screen_loaded_clearance
from aieng.converters.assembly_interface_resolution import validate_connection_geometry
from aieng.nafems_verification import _find_ccx, _run_ccx
from aieng.simulation.frd_result_extractor import extract_computed_metrics


def _deck(gap: float, pull: int) -> tuple[str, dict[str, list[int]]]:
    # Same 2 mm structured grid as bolted_contact, with breaks at both slot faces.
    lines = ["*NODE"]
    nodes = {}
    sets = {"CLAMP": [], "WALL": [], "NECK": []}
    loads = []
    for i in range(41):
        if i <= 22:
            x = i * (45 - gap) / 22
        elif i <= 27:
            x = 45 - gap + (i - 22) * (10 + 2 * gap) / 5
        else:
            x = 55 + gap + (i - 27) * (25 - gap) / 13
        for y in range(-12, 13, 2):
            if 22 < i < 27 and abs(y) < 6:
                continue
            for z in (-2, 0, 2):
                n = len(nodes) + 1
                nodes[i, y, z] = n
                lines.append(f"{n},{x:.9f},{y},{z}")
                if i == 0:
                    sets["CLAMP"].append(n)
                if i == 22 and abs(y) <= 6:
                    sets["WALL"].append(n)
                if i == 40:
                    # Uniform axial traction; halve tributary area at each edge.
                    weight = (0.5 if abs(y) == 12 else 1) * (0.5 if z else 1)
                    loads.append(f"{n},1,{pull * weight / 24:.10f}")

    corners = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for z in (-2, 2):
        for dx, dy in corners:
            n = len(nodes) + len(sets["NECK"]) + 1
            sets["NECK"].append(n)
            lines.append(f"{n},{45 + 10 * dx},{10 * dy - 5},{z}")
    lines.append("*ELEMENT,TYPE=C3D8,ELSET=ALLSOLIDS")
    count = 0
    for i in range(40):
        for y in range(-12, 12, 2):
            if 22 <= i < 27 and -6 <= y < 6:
                continue
            for z in (-2, 0):
                count += 1
                ids = [nodes[i + dx, y + 2 * dy, z + dz]
                       for dz in (0, 2) for dx, dy in corners]
                lines.append(",".join(map(str, [count, *ids])))
    lines.append(",".join(map(str, [count + 1, *sets["NECK"]])))
    lines += ["*MATERIAL,NAME=POLYMER", "*ELASTIC", "2000.,0.35",
              "*SOLID SECTION,ELSET=ALLSOLIDS,MATERIAL=POLYMER"]
    for name, ids in sets.items():
        lines += [f"*NSET,NSET={name}", *map(str, ids)]
    lines += ["*BOUNDARY", "CLAMP,1,3", "NECK,1,3", "*STEP", "*STATIC", "*CLOAD", *loads]
    return "\n".join([*lines, "*NODE FILE", "U", "*END STEP", ""]), sets


def _solve(tmp_path, deck):
    cmd = _find_ccx()
    if not cmd:
        pytest.skip("requires ccx on PATH or AIENG_CCX_CMD")
    (tmp_path / "model.inp").write_text(deck, encoding="ascii")
    result = _run_ccx(cmd, tmp_path, "model")
    assert result["returncode"] == 0 and "Job finished" in result["stdout"]
    prefix = "simulation/runs/run_001/"
    inp = prefix + "solver_input.inp"
    out = prefix + "outputs/result.frd"
    frd = tmp_path / "model.frd"
    metrics = extract_computed_metrics(frd, run_id="run_001", source_files=[out])
    package = tmp_path / "model.aieng"
    with zipfile.ZipFile(package, "w") as z:
        z.writestr(inp, deck)
        z.write(frd, out)
        z.writestr(prefix + "solver_log.txt", result["stdout"] + result["stderr"])
        z.writestr(prefix + "deck_provenance.json", json.dumps(dict(
            run_id="run_001", geometry_revision=0, solver_input=inp)))
        z.writestr(prefix + "solver_run.json", json.dumps(dict(
            run_id="run_001", state="completed", solved=True, return_code=0,
            solver="CalculiX", analysis_type="static", errors=[], converged=None,
            input_files=[inp], output_files=[out])))
        z.writestr("results/computed_metrics.json", json.dumps(metrics))
    return package


def _screen(package, **changes):
    inputs = dict(run_id="run_001", load_case_id="load_case_001",
                  surface_a=[5, 6, 7, 8], surface_b=[9, 10, 11, 12], normal=(0, 0, 1),
                  gap_mm=0.15, gap_tolerance_mm=0.01, load_fraction=0.05, model_fraction=0.25)
    return screen_loaded_clearance(package, **{**inputs, **changes})


@pytest.mark.parametrize("gap, pull, status", [
    (0.08, 200, "separated_within_bounds"),
    (0.08, 600, "predicted_closure"),
    (0.13, 600, "uncertain"),
    (0.25, 600, "separated_within_bounds"),
])
def test_free_solve_vs_bolted_contact(tmp_path, gap, pull, status):
    archive = Path(__file__).resolve().parents[2] / "scripts/bench/agent_ab/step_handover/bolted_contact/results.json"
    cases = json.loads(archive.read_text(encoding="utf-8"))["cases"]
    case = next(c for c in cases if (c["gap_mm"], c["load_N"]) == (gap, pull))
    deck, sets = _deck(gap, pull)
    result = _screen(_solve(tmp_path, deck), gap_mm=gap, normal=(1, 0, 0),
                     surface_a=sets["WALL"], surface_b=[sets["NECK"][i] for i in (0, 3, 4, 7)])
    assert result["free_closing_mm"] == pytest.approx(case["free_wall_mm"], abs=1e-6)
    screen = result["loaded_clearance"]
    evidence = screen["evidence"]
    band = [evidence["relative_closing_min_mm"], evidence["relative_closing_max_mm"]]
    assert band == pytest.approx(case["wall_band_mm"], abs=1e-6)
    assert screen["status"] == status
    assert case["audit_ok"]
    if status == "separated_within_bounds":
        assert screen["route"] == "assume_open"
        assert case["contact_1mm"]["bolt_N"] == 0
    else:
        assert screen["route"] == "nonlinear_contact"
        if status == "predicted_closure":
            assert case["contact_1mm"]["bolt_N"] > 0


def _blocks():
    # Two 1x1x10 mm bars, loaded towards one another along Z.
    lines = ["*NODE"]
    for z in (0, 10, 10.15, 20.15):
        for x, y in ((0, 0), (1, 0), (1, 1), (0, 1)):
            lines.append(f"{len(lines)},{x},{y},{z}")
    lines += ["*ELEMENT,TYPE=C3D8,ELSET=BARS", "1,1,2,3,4,5,6,7,8",
              "2,9,10,11,12,13,14,15,16", "*MATERIAL,NAME=M", "*ELASTIC", "1000.,0.",
              "*SOLID SECTION,ELSET=BARS,MATERIAL=M", "*BOUNDARY"]
    lines += [f"{i},1,3" for i in (1, 2, 3, 4, 13, 14, 15, 16)]
    lines += ["*STEP", "*STATIC", "*CLOAD"]
    lines += [f"{i},3,2." for i in range(5, 9)] + [f"{i},3,-3." for i in range(9, 13)]
    return "\n".join([*lines, "*NODE FILE", "U", "*END STEP", ""])


@pytest.fixture(scope="module")
def bars(tmp_path_factory):
    return _solve(tmp_path_factory.mktemp("bars"), _blocks())


def test_two_moving_faces(bars):
    package = bars
    result = _screen(package)
    # PL/EA for 8 N and 12 N, respectively. Neither alone closes 0.15 mm.
    assert result["free_closing_mm"] == pytest.approx(0.08 + 0.12)
    screen = result["loaded_clearance"]
    assert screen["status"] == "uncertain"
    assert _screen(package, model_fraction=0.05)["loaded_clearance"]["status"] == "predicted_closure"
    conn = dict(mate_predicate="clearance", parameters={"loaded_clearance": screen["evidence"]})
    geometry = validate_connection_geometry({"connections": [conn]}, {})
    assert geometry["connections"][0]["metrics"]["loaded_clearance"] == screen
    with pytest.raises(ValueError, match="normal"):
        _screen(package, normal=(0, 0, -1))
    with pytest.raises(ValueError, match="node"):
        _screen(package, surface_b=[123])
    with pytest.raises(ValueError, match="load case"):
        _screen(package, load_case_id="another")


@pytest.mark.parametrize("defect, message", [
    ("failed", "successful"), ("stale", "Stale"), ("nonlinear", "linear elastic"),
    ("missing_field", "displacement step"), ("missing_row", "mismatched mesh"),
    ("invalid_component", "Incomplete displacement"), ("peak", "inconsistent peak"),
])
def test_bad_evidence_never_routes(bars, tmp_path, defect, message):
    with zipfile.ZipFile(bars) as z:
        files = {path: z.read(path) for path in z.namelist()}
    prefix = "simulation/runs/run_001/"
    out = prefix + "outputs/result.frd"
    if defect == "failed":
        record = prefix + "solver_run.json"
        files[record] = json.dumps({**json.loads(files[record]), "solved": False})
    elif defect == "stale":
        files["state/revalidation_status.json"] = '{"current_geometry_revision":1}'
    elif defect == "nonlinear":
        inp = prefix + "solver_input.inp"
        files[inp] = files[inp].replace(b"*STEP", b"*STEP,NLGEOM")
    elif defect == "peak":
        metrics = json.loads(files["results/computed_metrics.json"])
        metrics["load_cases"][0]["metrics"]["max_displacement"]["value"] = 1
        files["results/computed_metrics.json"] = json.dumps(metrics)
    elif defect == "missing_field":
        files[out] = files[out].replace(b"DISP", b"NONE")
    else:
        lines = files[out].splitlines()
        start = next(i for i, line in enumerate(lines) if b"DISP" in line)
        row = next(i for i in range(start, len(lines)) if lines[i].startswith(b" -1"))
        if defect == "missing_row":
            lines.pop(row)
        else:
            lines[row] = lines[row][:-12] + b"         NaN"
        files[out] = b"\n".join(lines)
    package = tmp_path / "bad.aieng"
    with zipfile.ZipFile(package, "w") as z:
        for path, data in files.items():
            z.writestr(path, data)
    with pytest.raises(ValueError, match=message):
        _screen(package)


@pytest.mark.parametrize("changes", [
    {"normal": (0, 0, 0)}, {"normal": (0, 1)}, {"gap_mm": -1},
    {"gap_tolerance_mm": float("nan")}, {"load_fraction": True}, {"model_fraction": -0.01},
    {"surface_a": []}, {"surface_b": [5]}, {"surface_b": [True]},
])
def test_invalid_inputs(changes):
    with pytest.raises(ValueError):
        _screen(None, **changes)
