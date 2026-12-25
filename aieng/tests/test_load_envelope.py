import hashlib
import json
import zipfile
from pathlib import Path

import pytest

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


def test_redistribution_and_order():
    result = review_load_envelope(PACKAGE, component="Uz", limit_mm=.145)
    assert result["status"] == "pass"
    assert result["governing"]["run_id"] == "run_001"
    assert result["governing"]["face_ids"] == ["face_014"]
    ids = [row["run_id"] for row in result["runs"]]
    assert ids == ["run_001", "run_002", "run_003", "run_004"]
    for row, loads in zip(result["runs"], [(-20, -70)] * 2 + [(-55, -35)] * 2):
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
    assert len(active["warnings"]) == 3
    assert "NAME=STATIC" in active["warnings"][0]
    assert "minimum increment is changed" in active["warnings"][2]
    assert "9.9999999999999995E-007" in active["warnings"][2]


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
