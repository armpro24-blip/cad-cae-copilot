import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from aieng.cae_run_comparison import compare_runs
from aieng.simulation.displacement_peak import archived_displacement_peak
from aieng.simulation.load_envelope import review_load_envelope

PACKAGE = (Path(__file__).resolve().parents[2] /
           "scripts/bench/agent_ab/transfer_fork/redistributed.aieng")


@pytest.mark.parametrize("change", [
    {"component": "z"}, {"limit_mm": True}, {"limit_mm": float("nan")},
    {"limit_mm": float("inf")}, {"limit_mm": 0}, {"run_ids": []},
    {"run_ids": ["run_001", "run_001"]}, {"run_ids": ["../run_001"]},
])
def test_bad_request(change):
    with pytest.raises(ValueError):
        review_load_envelope(PACKAGE, **{"component": "Uz", "limit_mm": .145, **change})


def _check_model(package, row):
    run_id = row["run_id"]
    peak = archived_displacement_peak(package, run_id)
    for key in ("static_model", "geometry_link", "recorded_target_element_size_mm", "geometry_revision"):
        assert row[key] == peak[key]
    with zipfile.ZipFile(package) as archive:
        provenance = json.loads(archive.read(f"simulation/runs/{run_id}/deck_provenance.json"))
    for key in ("setup_bindings", "setup_nsets"):
        assert row[key] == provenance[key]
    assert row["static_model"]["setup"]["sets"].keys() == row["setup_nsets"].keys()


def test_redistribution_and_order():
    result = review_load_envelope(PACKAGE, component="Uz", limit_mm=.145)
    assert result["status"] == "pass"
    assert result["governing"]["run_id"] == "run_001"
    assert result["governing"]["face_ids"] == ["face_014"]
    ids = [row["run_id"] for row in result["runs"]]
    assert ids == ["run_001", "run_002", "run_003", "run_004"]
    for row, loads in zip(result["runs"], [(-20, -70)] * 2 + [(-55, -35)] * 2):
        _check_model(PACKAGE, row)
        assert [f["force_n"][2] for f in row["faces"]] == pytest.approx(loads)
        assert all(f["sampled_max"] <= f["bernstein_upper_bound"] <= .145 for f in row["faces"])
    result = review_load_envelope(PACKAGE, component="Uz", limit_mm=.120, run_ids=ids[::-1])
    assert result["status"] == "fail"
    assert [row["status"] for row in result["runs"]] == ["fail", "fail", "pass", "pass"]
    assert result["governing"]["sampled_max"] > .120
    assert result == review_load_envelope(PACKAGE, component="Uz", limit_mm=.120)


def test_uncertain_bound_and_missing_run():
    result = review_load_envelope(PACKAGE, component="Uz", limit_mm=.10759, run_ids=["run_003"])
    assert result["status"] == "insufficient_evidence"
    assert result["excluded_run_ids"] == ["run_001", "run_002", "run_004"]
    face = result["governing"]
    assert face["sampled_max"] < .10759 < face["bernstein_upper_bound"]
    result = review_load_envelope(PACKAGE, component="Uz", limit_mm=.145, run_ids=["run_999"])
    assert result["status"] == "insufficient_evidence"
    assert result["governing"] is None
    assert "Missing" in result["runs"][0]["reason"]


def test_mixed_geometry_remains_incomplete():
    result = review_load_envelope(PACKAGE.with_name("ribbed.aieng"), component="Uz",
                                  limit_mm=1, run_ids=["run_002", "run_005"])
    old, active = result["runs"]
    assert result["status"] == old["status"] == "insufficient_evidence"
    assert old["run_id"] == "run_002" and not old["faces"]
    assert "Older geometry revision 0: verified link to geometry/source.step" in old["reason"]
    assert "not active revision 1 (geometry/generated.step)" in old["reason"]
    assert "run_002" not in result["excluded_run_ids"]
    assert active["status"] == "pass" and result["governing"]["run_id"] == "run_005"
    assert "static_model" not in old and "geometry_link" not in old
    _check_model(PACKAGE.with_name("ribbed.aieng"), active)
    assert len(active["warnings"]) == 3
    assert "NAME=STATIC" in active["warnings"][0]
    assert "minimum increment is changed" in active["warnings"][2]
    assert "9.9999999999999995E-007" in active["warnings"][2]


def test_archived_bounds_are_not_nodal_peaks_or_current_design_verdicts():
    result = compare_runs(PACKAGE.with_name("ribbed.aieng"),
                          baseline_run="run_003", current_run="run_005")
    assert result["baseline"]["geometry_relation"] == "older"
    assert result["current"]["geometry_relation"] == "same_revision"
    for role in ("baseline", "current"):
        side = result[role]
        evidence = side["load_set_displacement_bounds"]
        assert evidence["unit"] == "mm" and evidence["frame"] == "global"
        assert evidence["reduction"] == "max_abs"
        assert evidence["sets"].keys() == side["force_balance"]["uniform_face_loads_n"].keys()
        for name, face in evidence["sets"].items():
            assert face["facets"] > 0
            for axis in ("Ux", "Uy", "Uz"):
                samples = side["load_set_displacements"]["sets"][name][axis]
                assert face["bernstein_upper_bound"][axis] >= max(
                    abs(samples[k]["value"]) for k in ("min", "max")
                )
    old = result["baseline"]
    single = archived_displacement_peak(PACKAGE.with_name("ribbed.aieng"), "run_003")
    assert single["load_set_displacement_bounds"] == old["load_set_displacement_bounds"]
    # This run is still active in the unedited package. Its independent
    # envelope review brackets the threshold between samples and controls.
    reference = review_load_envelope(PACKAGE, run_ids=["run_003"], component="Uz", limit_mm=.10759)
    for face in reference["runs"][0]["faces"]:
        entry = old["load_set_displacement_bounds"]["sets"][face["nset"]]
        assert entry["bernstein_upper_bound"]["Uz"] == face["bernstein_upper_bound"]
    assert reference["governing"]["sampled_max"] < .10759 < reference["governing"]["bernstein_upper_bound"]


@pytest.mark.parametrize("damage", ["connectivity", "field_count", "unverified", "unbalanced"])
def test_archived_bounds_require_complete_matched_evidence(tmp_path, damage):
    path = tmp_path / "comparison.aieng"
    prefix = "simulation/runs/run_003/"
    with zipfile.ZipFile(PACKAGE) as src, zipfile.ZipFile(path, "w") as out:
        frd = src.read(prefix + "outputs/result.frd")
        solver = json.loads(src.read(prefix + "solver_run.json"))
        if damage == "connectivity":
            i = frd.index(b" -2", frd.index(b"    3C")) + 3
            frd = frd[:i] + frd[i + 10:i + 20] + frd[i:i + 10] + frd[i + 20:]
        elif damage == "field_count":
            i = frd.rindex(b"  100C", 0, frd.index(b" -4  DISP")) + 24
            frd = frd[:i] + b"           1" + frd[i + 12:]
        elif damage == "unbalanced":
            i = frd.index(b" -1         1", frd.index(b" -4  FORC")) + 13
            frd = frd[:i] + b" 1.00000E+03" + frd[i + 12:]
        if damage == "unverified":
            del solver["artifact_sha256"]
        else:
            solver["artifact_sha256"]["outputs/result.frd"] = hashlib.sha256(frd).hexdigest()
        changes = {prefix + "outputs/result.frd": frd, prefix + "solver_run.json": json.dumps(solver)}
        for name in src.namelist():
            out.writestr(name, changes[name] if name in changes else src.read(name))
    result = compare_runs(path, baseline_run="run_003", current_run="run_004")
    old = result["baseline"]
    assert old["force_balance"]["status"] == ("unbalanced" if damage == "unbalanced" else "balanced")
    assert old["load_set_displacements"]["sets"]
    assert "load_set_displacement_bounds" not in old
    assert "load_set_displacement_bounds" in result["current"]


def test_unverified_geometry(tmp_path):
    path = tmp_path / "unverified.aieng"
    with zipfile.ZipFile(PACKAGE.with_name("ribbed.aieng")) as src, zipfile.ZipFile(path, "w") as out:
        for name in src.namelist():
            data = src.read(name)
            if name == "simulation/runs/run_001/deck_provenance.json":
                deck = json.loads(data)
                del deck["geometry_revision"]
                data = json.dumps(deck)
            elif name == "simulation/runs/run_002/outputs/result.frd":
                data += b"!"
            elif name == "simulation/runs/run_005/deck_provenance.json":
                data = json.dumps({**json.loads(data), "geometry_revision": 0})
            out.writestr(name, data)
    ids = ["run_001", "run_002", "run_005"]
    result = review_load_envelope(path, component="Uz", limit_mm=1, run_ids=ids)
    assert result["status"] == "insufficient_evidence" and result["governing"] is None
    assert [row["run_id"] for row in result["runs"]] == ids
    for row, expected in zip(result["runs"], ["Missing", "result.frd hash", "Cannot verify"]):
        assert expected in row["reason"] and "verified link" not in row["reason"]
        assert row["status"] == "insufficient_evidence" and not row["faces"]


def test_damaged_runs(tmp_path):
    path = tmp_path / "damaged.aieng"
    prefix = "simulation/runs/"
    with zipfile.ZipFile(PACKAGE) as src, zipfile.ZipFile(path, "w") as out:
        for name in reversed(src.namelist()):
            if name == prefix + "run_001/outputs/result.frd":
                continue
            data = src.read(name)
            if name == prefix + "run_002/deck_provenance.json":
                data = json.dumps({**json.loads(data), "geometry_revision": 9})
            if name == prefix + "run_003/outputs/result.frd":
                data += b"!"
            if name == prefix + "run_004/solver_input.inp":
                data += b"!"
            out.writestr(name, data)
    result = review_load_envelope(path, component="Uz", limit_mm=.145)
    assert result["status"] == "insufficient_evidence"
    assert result["governing"] is None
    reasons = [row["reason"] for row in result["runs"]]
    assert len(reasons) == 4
    for reason, expected in zip(reasons, ["Missing", "stale", "result.frd hash", "solver_input.inp hash"]):
        assert expected in reason


@pytest.mark.parametrize("names, diagnostic", [
    ([], "Missing archive member"),
    (["RESULT.FRD"], "Ambiguous archive member"),
    (["result.frd", "RESULT.FRD"], "Ambiguous archive member"),
    (["result.frd", "result.frd"], "Duplicate archive member"),
])
@pytest.mark.filterwarnings("ignore:Duplicate name:UserWarning")
def test_result_member_diagnostic(tmp_path, names, diagnostic):
    path = tmp_path / "members.aieng"
    prefix = "simulation/runs/run_001/outputs/"
    member = prefix + "result.frd"
    with zipfile.ZipFile(PACKAGE) as src, zipfile.ZipFile(path, "w") as out:
        for name in src.namelist():
            if name != member:
                out.writestr(name, src.read(name))
        for name in names:
            out.writestr(prefix + name, src.read(member))
    result = review_load_envelope(path, component="Uz", limit_mm=.145, run_ids=["run_001"])
    row, = result["runs"]
    assert result["status"] == row["status"] == "insufficient_evidence"
    assert not row["faces"] and result["governing"] is None
    assert row["reason"] == f"{diagnostic}: {member}"


def test_duplicate_displacement_even_with_matching_hash(tmp_path):
    path = tmp_path / "duplicate.aieng"
    prefix = "simulation/runs/run_002/"
    with zipfile.ZipFile(PACKAGE) as src, zipfile.ZipFile(path, "w") as out:
        frd = src.read(prefix + "outputs/result.frd")
        start = frd.index(b" -1", frd.index(b" -4  DISP"))
        frd = frd[:start] + frd[start:frd.index(b"\n", start) + 1] + frd[start:]
        solver = json.loads(src.read(prefix + "solver_run.json"))
        solver["artifact_sha256"]["outputs/result.frd"] = hashlib.sha256(frd).hexdigest()
        for name in src.namelist():
            if name == prefix + "outputs/result.frd":
                out.writestr(name, frd)
            elif name == prefix + "solver_run.json":
                out.writestr(name, json.dumps(solver))
            else:
                out.writestr(name, src.read(name))
    result = review_load_envelope(path, component="Uz", limit_mm=.145, run_ids=["run_002"])
    assert result["status"] == "insufficient_evidence"
    assert "duplicate" in result["runs"][0]["reason"]


def test_explicit_zero_face(tmp_path):
    from aieng.simulation.deck_generator import _LoadSurfaces, _distributed_lines
    from aieng.simulation.static_setup_summary import setup_summary

    # Synthetic endpoint on a current, identical mesh: 2*(55,35) - (20,70).
    path = tmp_path / "endpoint.aieng"
    prefix = "simulation/runs/run_003/"
    with zipfile.ZipFile(PACKAGE) as src, zipfile.ZipFile(path, "w") as out:
        deck = src.read(prefix + "solver_input.inp").decode()
        surfaces = _LoadSurfaces(deck)
        rows = _distributed_lines(
            [{"target": "LOAD_001", "value": -90}, {"target": "LOAD_002", "value": 0}],
            surfaces, [], dof_of=lambda _: 3, kind="Load",
        )
        deck = (deck[:deck.index("*CLOAD")] + "*CLOAD\n" + "\n".join(rows)
                + "\n" + deck[deck.index("*NODE FILE"):])
        fields = src.read(prefix + "outputs/result.frd").decode().splitlines()
        other = src.read("simulation/runs/run_002/outputs/result.frd").decode().splitlines()
        for field in ("DISP", "FORC"):
            a, b = [next(i for i, line in enumerate(lines) if line.startswith(" -4  " + field))
                    for lines in (fields, other)]
            for i, line in enumerate(fields[a:]):
                if line.startswith(" -3"):
                    break
                if line.startswith(" -1"):
                    ref = other[b + i]
                    assert line[:13] == ref[:13]
                    fields[a + i] = line[:13] + "".join(
                        f"{2 * float(line[j:j+12]) - float(ref[j:j+12]):12.5E}" for j in (13, 25, 37)
                    )
        data = {"solver_input.inp": deck.encode(), "outputs/result.frd": ("\n".join(fields) + "\n").encode()}
        solver = json.loads(src.read(prefix + "solver_run.json"))
        for key, raw in data.items():
            solver["artifact_sha256"][key] = hashlib.sha256(raw).hexdigest()
        provenance = json.loads(src.read(prefix + "deck_provenance.json"))
        provenance["geometry_link"]["solver_input_sha256"] = solver["artifact_sha256"]["solver_input.inp"]
        data["solver_run.json"] = json.dumps(solver)
        data["deck_provenance.json"] = json.dumps(provenance)
        for name in src.namelist():
            out.writestr(name, data.get(name.removeprefix(prefix), src.read(name)))

    setup = setup_summary(deck, surfaces.nodes, surfaces.nsets)
    assert setup["concentrated_force"]["total_n"] == pytest.approx([0, 0, -90])
    report = review_load_envelope(path, component="Uz", limit_mm=1, run_ids=["run_003"])
    row, = report["runs"]
    assert row["status"] == "pass", row["reason"]
    assert row["static_model"]["setup"] == setup
    assert row["equilibrium"]["status"] == "balanced"
    assert [face["force_n"][2] for face in row["faces"]] == pytest.approx([-90, 0])
    assert all(0 < f["sampled_max"] <= f["bernstein_upper_bound"] <= 1 for f in row["faces"])
    prediction = review_load_envelope(path, component="Uz", limit_mm=1, run_ids=["run_002", "run_003"],
                                      redistribute_force_n=[0, 0, -90])
    assert prediction["status"] == "insufficient_evidence"
    assert "axis and direction" in prediction["reason"]
