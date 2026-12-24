"""Offline readback of the actual analyze_cases artifact; no solver subprocess."""
import hashlib
import json
import zipfile

import pytest

from app import runtime
from app.step_load_cases import analyze_cases, read_case_screen
from test_analyze_step import _case_input, _static_frd


@pytest.fixture
def screen(tmp_path, monkeypatch):
    package = tmp_path / "part.aieng"
    inp = _case_input(tmp_path)
    inp["load_cases"].append({"name": "alias", "load": inp["load_cases"][0]["load"]})
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr("geometry/source.step", "source")
        zf.writestr("geometry/normalized.step", "normalized")
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [
            {"type": "face", "id": "face_001", "surface_type": "plane", "area": 3,
             "normal": [1, 0, 0], "bounding_box": [10, -1, -1, 10, 1, 1]},
            {"type": "face", "id": "face_002", "surface_type": "plane", "area": 1,
             "normal": [-1, 0, 0], "bounding_box": [0, -1, -1, 0, 1, 1]},
        ]}))

    def invoke(tool, payload):
        if tool == "cae.setup_static":
            return {"status": "ok"}
        assert tool == "cae.run_simulation_pipeline"
        run = payload["run_id"]
        prefix = f"simulation/runs/{run}/"
        deck, frd = prefix + "solver_input.inp", prefix + "outputs/result.frd"
        axial = run == "run_001"
        stress, disp = ([110, 75], [0, 0.4]) if axial else ([30, 50], [0.2, 0.9])
        with zipfile.ZipFile(package, "a") as zf:
            forces = "2,1,10\n" if axial else "2,1,10\n2,2,10\n"
            zf.writestr(deck, "*NODE\n1,0,0,0\n2,10,0,0\n*NSET,NSET=BC_001\n1\n*NSET,NSET=LOAD_001\n2\n"
                        "*BOUNDARY\nBC_001,1,3,0\n*STEP\n*STATIC\n*CLOAD\n" + forces + "*END STEP\n")
            zf.writestr(frd, _static_frd(stress, disp))
            zf.writestr(prefix + "deck_provenance.json", json.dumps({
                "setup_bindings": {"load_001": ["face_001"]}, "setup_nsets": {"LOAD_001": ["load_001"]},
                "solver_input": deck, "run_id": run, "geometry_revision": 0}))
            zf.writestr(prefix + "solver_run.json", json.dumps({
                "run_id": run, "state": "completed", "solved": True,
                "input_files": [deck], "output_files": [frd]}))
        return {"status": "ok", "ok": True, **payload, "solver_execution_performed": True,
                "stress_peak": {"singular": axial, "notes": "private"},
                "large_deformation": {"large": not axial},
                "metrics": {"load_case_001": {"max_displacement": {"value": max(disp), "unit": "mm"},
                                              "max_von_mises_stress": {"value": max(stress), "unit": "MPa"}}}}

    monkeypatch.setattr(runtime, "invoke_tool", invoke)
    path = analyze_cases(inp, package, {}, {"project_id": "p1"})["evidence_path"]
    with zipfile.ZipFile(package) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    return package, path, members, json.loads(members[path])


def _read(screen):
    package, path, members, record = screen
    if path in members:
        members[path] = json.dumps(record)
    with zipfile.ZipFile(package, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return read_case_screen(package)


def test_current_screen_recomputed_and_order_independent(screen):
    package, path, _, record = screen
    before = package.read_bytes()
    result = read_case_screen(package)
    assert package.read_bytes() == before
    assert result["status"] == "ok" and result["verdict"] == "exceeds_limit" and not result["issues"]
    assert result["evidence_path"] == path and result["expected_cases"] == ["axial", "combined"]
    assert result["evaluated_cases"] == ["alias", "axial", "combined"]
    assert result["whole_part"]["stress_margin_mpa"] == -10
    root, tip = result["regions"]
    assert root["governing_case"] == "alias"  # alphabetical tie with axial
    assert tip["stress_case"] == "alias" and tip["displacement_case"] == tip["governing_case"] == "combined"
    assert tip["governing_metric"] == "displacement" and tip["displacement_margin_mm"] == pytest.approx(0.1)
    cases = result["cases"]
    assert cases["alias"]["run_id"] == cases["axial"]["run_id"] == "run_001"
    assert cases["axial"]["stress_peak_singular"] and not cases["axial"]["large_deformation"]
    assert cases["combined"]["large_deformation"] and not cases["combined"]["stress_peak_singular"]
    assert [load["direction"] for load in cases["combined"]["simultaneous_loads"]] == ["+X", "+Y"]
    record["cases"] = dict(reversed(record["cases"].items()))
    record["cases"]["combined"]["simultaneous_loads"][0]["notes"] = "private"
    record["whole_part"] = {"governing_case": "combined"}
    record["regions"][1]["stress_mpa"] = 0
    record["verdict"] = "pass"
    assert _read(screen) == result
    assert "private" not in json.dumps(result)
    record.update(allowable_mpa=110, displacement_limit_mm=0.9)
    within = _read(screen)
    assert within["verdict"] == "unverified" and within["whole_part"]["governing_metric"] == "stress"
    assert not within["thinning_allowed"] and within["convergence"] == "unverified_single_mesh"


@pytest.mark.parametrize("bad", [
    "pending", "revision", "revalidation", "source", "meshed", "missing_record", "missing_case",
    "failed", "missing_frd", "changed_deck", "bad_link", "wrong_output", "missing_metric", "regional",
    "empty_box", "no_limits", "no_regions", "nonfinite", "malformed", "bad_alias", "duplicate_run",
    "bad_name", "bad_load",
])
def test_incomplete(screen, bad):
    _, path, members, record = screen
    row = record["cases"]["combined"]
    prefix = "simulation/runs/run_002/"
    state = "state/revalidation_status.json"
    if bad == "pending":
        record["status"] = "pending"
    elif bad == "revision":
        members[state] = '{"current_geometry_revision":1}'
    elif bad == "revalidation":
        members[state] = '{"requires_revalidation":true}'
    elif bad == "source":
        members["geometry/source.step"] = "other"
    elif bad == "meshed":
        members["geometry/normalized.step"] = "other"
    elif bad == "missing_record":
        del members[path]
    elif bad == "missing_case":
        del record["cases"]["combined"]
    elif bad == "failed":
        row["status"] = "error"
    elif bad == "missing_frd":
        del members[prefix + "outputs/result.frd"]
    elif bad == "changed_deck":
        members[prefix + "solver_input.inp"] += b"\n"
    elif bad == "bad_link":
        row["evidence_sha256"] = record["cases"]["axial"]["evidence_sha256"]
    elif bad == "wrong_output":
        name = prefix + "solver_run.json"
        members[name] = json.dumps({**json.loads(members[name]), "output_files": ["elsewhere"]}).encode()
        row["evidence_sha256"][name] = hashlib.sha256(members[name]).hexdigest()
    elif bad == "missing_metric":
        del row["whole_part"]["stress_mpa"]
    elif bad == "regional":
        row["regions"]["tip"]["displacement_mm"] = 0.1
    elif bad == "empty_box":
        record["regions"][1]["max_mm"][0] = 9.5
        for case in record["cases"].values():
            del case["regions"]["tip"]
    elif bad == "no_limits":
        del record["allowable_mpa"]
    elif bad == "no_regions":
        record["regions"] = []
    elif bad == "nonfinite":
        record["displacement_limit_mm"] = float("inf")
    elif bad == "malformed":
        record["cases"]["combined"] = []
    elif bad == "bad_name":
        record["expected_cases"].append("\ud800")
    elif bad == "bad_load":
        row["simultaneous_loads"][0]["direction"] = {"notes": "private"}
    elif bad == "bad_alias":
        record["cases"]["alias"]["simultaneous_loads"][0]["force_n"] = 20
    elif bad == "duplicate_run":
        record["cases"]["alias"].pop("reused_from")
        record["cases"]["alias"]["solver_execution_performed"] = True
    result = _read(screen)
    assert result["status"] == result["verdict"] == "incomplete" and result["issues"]
    assert not result["thinning_allowed"]
    json.dumps(result, allow_nan=False)
    if bad in ("failed", "missing_case", "regional"):
        assert result["evaluated_cases"] == ["alias", "axial"]
        assert result["whole_part"]["missing_evidence"] == ["combined"]
    if bad == "failed":
        assert result["cases"]["combined"] == {"simultaneous_loads": row["simultaneous_loads"]}


@pytest.mark.parametrize("replacement", [b"2,2,11", b"", b"2,2,nan"])
def test_rehashed_deck_must_support_recorded_loads(screen, replacement):
    _, _, members, record = screen
    deck = "simulation/runs/run_002/solver_input.inp"
    members[deck] = members[deck].replace(b"2,2,10", replacement)
    record["cases"]["combined"]["evidence_sha256"][deck] = hashlib.sha256(members[deck]).hexdigest()
    result = _read(screen)
    assert result["status"] == "incomplete"
    assert result["evaluated_cases"] == ["alias", "axial"]
    assert result["whole_part"]["missing_evidence"] == ["combined"]


def test_split_and_simultaneous_forces_must_match_each_node(screen):
    _, _, members, record = screen
    row = record["cases"]["combined"]
    x, y = row["simultaneous_loads"]
    x["at"] = ["right", "@face:face_002"]
    y["at"] = "+X"
    prefix = "simulation/runs/run_002/"
    deck, prov = prefix + "solver_input.inp", prefix + "deck_provenance.json"
    bindings = json.loads(members[prov])
    bindings["setup_bindings"]["load_002"] = ["face_002"]
    bindings["setup_nsets"]["LOAD_002"] = ["load_002"]
    members[prov] = json.dumps(bindings).encode()
    members[deck] = members[deck].replace(b"*BOUNDARY", b"*NSET,NSET=LOAD_002\n1\n*BOUNDARY").replace(
        b"2,1,10", b"LOAD_001,1,7.5\nLOAD_002,1,2.5")
    for path in (deck, prov):
        row["evidence_sha256"][path] = hashlib.sha256(members[path]).hexdigest()
    assert _read(screen)["status"] == "ok"
    members[deck] = members[deck].replace(b"7.5", b"2.5").replace(b"LOAD_002,1,2.5", b"LOAD_002,1,7.5")
    row["evidence_sha256"][deck] = hashlib.sha256(members[deck]).hexdigest()
    assert _read(screen)["evaluated_cases"] == ["alias", "axial"]


def test_large_opposing_forces_cannot_hide_a_mismatch(screen):
    loads = screen[3]["cases"]["combined"]["simultaneous_loads"]
    loads.extend(dict(loads[0], force_n=n) for n in (1e10, -1e10 + 50))
    assert _read(screen)["status"] == "incomplete"


def test_non_unit_direction_and_signed_simultaneous_force(screen):
    x, y = screen[3]["cases"]["combined"]["simultaneous_loads"]
    x.update(direction=[3, 0, 0])
    y.update(force_n=-10, direction="-Y")
    assert _read(screen)["status"] == "ok"


def test_no_fallback_to_unindexed_record(screen):
    screen[2]["manifest.json"] = "{}"
    assert _read(screen) is None
