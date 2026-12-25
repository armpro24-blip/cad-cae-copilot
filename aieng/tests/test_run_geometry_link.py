"""Run-local geometry evidence, independently of revision numbering."""

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from aieng.cae_run_comparison import compare_runs


def _digest(data):
    return hashlib.sha256(data).hexdigest()


INP = "solver_input.inp"
FRD = "outputs/result.frd"
DAT = "outputs/result.dat"
FIRST = "simulation/runs/run_001/"
SECOND = "simulation/runs/run_002/"


def _members(with_dat=True):
    members = {"geometry/source.step": b"old\r\n", "geometry/generated.step": b"new\n",
               "geometry/model.step": b"new\n"}
    for i, prefix in enumerate((FIRST, SECOND), 1):
        run = prefix.split("/")[2]
        artifacts = {
            INP: f"*Heading\r\n{i}\r\n".encode(),
            FRD: (f"    -4  DISP        4    1\n    -1{1:12d}{i:12.5E}"
                  f"{0:12.5E}{0:12.5E}{i:12.5E}\n    -3\n 9999\n").encode(),
        }
        if with_dat:
            artifacts[DAT] = f"result {i}".encode()
        members.update({prefix + key: data for key, data in artifacts.items()})
        members[prefix + "deck_provenance.json"] = {
            "run_id": run, "geometry_revision": 1, "solver_input": prefix + INP,
            "geometry_link": {
                "step_sha256": _digest(b"new\n"), "mesh_sha256": _digest(b"mesh"),
                "solver_input_sha256": _digest(artifacts[INP]),
            },
        }
        members[prefix + "solver_run.json"] = {
            "run_id": run, "analysis_type": "static", "solver": "CalculiX",
            "solved": True, "state": "completed", "input_files": [prefix + INP],
            "output_files": [prefix + k for k in artifacts if k != INP],
            "artifact_sha256": {k: _digest(v) for k, v in artifacts.items()},
        }
    return members


def _compare(tmp_path, members, duplicate=None, **kwargs):
    package = tmp_path / "test.aieng"
    with zipfile.ZipFile(package, "w") as archive:
        for key, value in members.items():
            archive.writestr(key, json.dumps(value) if isinstance(value, dict) else value)
        if duplicate:
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr(duplicate, members[duplicate])
    return compare_runs(package, **kwargs)


@pytest.mark.parametrize("with_dat", [True, False])
def test_historical_and_active_steps(tmp_path, with_dat):
    members = _members(with_dat)
    deck = members[FIRST + "deck_provenance.json"]
    deck["geometry_revision"] = 0
    deck["geometry_link"]["step_sha256"] = _digest(b"old\r\n")
    result = _compare(tmp_path, members)
    assert result["status"] == "ok" and result["comparison"]
    before = result["baseline"]["geometry_link"]
    assert before["status"] == "matched"
    assert before["matching_step_members"] == ["geometry/source.step"]
    assert before["current_step_member"] == "geometry/generated.step"
    assert before["matches_current_step"] is False
    assert before["mesh_sha256"] == _digest(b"mesh")
    after = result["current"]["geometry_link"]
    assert after["status"] == "matched" and after["matches_current_step"] is True
    assert after["matching_step_members"] == ["geometry/generated.step", "geometry/model.step"]
    assert after["artifact_sha256"] == members[SECOND + "solver_run.json"]["artifact_sha256"]


def test_modal_pair_checks_archived_inputs_and_results(tmp_path):
    members = _members()
    members["manifest.json"] = {"units": {"length": "mm", "force": "N"}}
    members["state/revalidation_status.json"] = {"current_geometry_revision": 1, "requires_revalidation": False}
    for i, prefix in enumerate((FIRST, SECOND), 1):
        solver = members[prefix + "solver_run.json"]
        stamp = "2026-01-01T00:00:00Z"
        solver.update(analysis_type="modal", return_code=0, started_at=stamp)
        members[prefix + "deck_provenance.json"]["generated_at_utc"] = stamp
        title = f"Generated run_id={solver['run_id']}"
        members[prefix + INP] = f"""*HEADING
{title}
Generated at: {stamp}
*NODE
1,0,0,0
2,{i},0,0
3,0,1,0
4,0,0,1
*ELEMENT,TYPE=C3D4,ELSET=ALL
1,1,2,3,4
*SOLID SECTION,ELSET=ALL,MATERIAL=M
*NSET,NSET=BC_001
1,2
*NSET,NSET=BC_002
3
*MATERIAL,NAME=M
*ELASTIC
210000,0.3
*DENSITY
{i}e-9
*BOUNDARY
BC_001,1,{i},0
BC_002,3,3,0
*STEP, NAME=modal
*FREQUENCY, STORAGE=YES
3
*END STEP
""".encode()
        frd = (Path(__file__).parent / "fixtures/frd_ccx_2_23/modal.frd").read_bytes()
        members[prefix + FRD] = frd.replace(b"    1UUSER", f"    1U{title}\n    1UGenerated at: {stamp}\n    1UUSER".encode())
        for path in (INP, FRD):
            solver["artifact_sha256"][path] = _digest(members[prefix + path])
        link = members[prefix + "deck_provenance.json"]["geometry_link"]
        link["solver_input_sha256"] = _digest(members[prefix + INP])

    result = _compare(tmp_path, members)
    for i, side in enumerate(("baseline", "current"), 1):
        assert result[side]["geometry_link"]["status"] == "matched"
        assert "force_balance" not in result[side]
        model = result[side]["modal_model"]
        assert model["mesh"]["element_count"] == 1
        assert model["mesh"]["volume_mm3"] == pytest.approx(i / 6)
        assert model["material"]["density_tonne_per_mm3"] == i * 1e-9
        assert "concentrated_force" not in model["setup"]
        assert model["setup"]["sets"] == {
            "BC_001": {"node_count": 2, "min_mm": [0, 0, 0], "max_mm": [i, 0, 0],
                       "fixed_dofs": list(range(1, i + 1))},
            "BC_002": {"node_count": 1, "min_mm": [0, 1, 0], "max_mm": [0, 1, 0], "fixed_dofs": [3]},
        }
    metrics = {row["metric"] for row in result["comparison"]}
    assert "first_natural_frequency_hz" in metrics
    assert not metrics.intersection({"max_displacement", "max_von_mises_stress"})
    for path in ("geometry/generated.step", SECOND + INP, SECOND + FRD, SECOND + DAT):
        changed = _compare(tmp_path, {**members, path: b"changed"})
        assert changed["code"] == "geometry_link_mismatch" and not changed["comparison"], path

    del members[FIRST + "solver_run.json"]["artifact_sha256"]
    del members[FIRST + "deck_provenance.json"]["geometry_link"]
    baseline = _compare(tmp_path, members)["baseline"]
    assert baseline["geometry_link"]["status"] == "unverified"
    assert "modal_model" not in baseline


@pytest.mark.parametrize("path", [FRD, DAT, INP])
def test_same_revision_swapped_artifacts(tmp_path, path):
    members = _members()
    members[FIRST + path], members[SECOND + path] = members[SECOND + path], members[FIRST + path]
    result = _compare(tmp_path, members)
    assert result["status"] == "error" and not result["comparison"]
    assert path in result["warnings"][0]
    for side in ("baseline", "current"):
        assert result[side]["geometry_link"]["status"] == "mismatch"


def test_same_revision_different_step_bytes(tmp_path):
    members = _members()
    members[FIRST + "deck_provenance.json"]["geometry_link"]["step_sha256"] = _digest(b"old\r\n")
    result = _compare(tmp_path, members)
    assert any("STEP bytes differ" in w for w in result["warnings"])
    assert not any("SAME geometry" in w for w in result["warnings"])


@pytest.mark.parametrize("fault", [
    "step", "deck_hash", "solver_hash", "deck_id", "solver_id", "deck_input",
    "solver_input", "output", "duplicate", "missing_dat", "missing_dat_hash",
])
def test_inconsistent_records_refuse_comparison(tmp_path, fault):
    members = _members()
    deck = members[SECOND + "deck_provenance.json"]
    solver = members[SECOND + "solver_run.json"]
    if fault == "step":
        deck["geometry_link"]["step_sha256"] = _digest(b"new\r\n")
    elif fault == "deck_hash":
        deck["geometry_link"]["solver_input_sha256"] = _digest(b"wrong")
    elif fault == "solver_hash":
        solver["artifact_sha256"][INP] = _digest(b"wrong")
    elif fault == "deck_id":
        deck["run_id"] = "run_001"
    elif fault == "solver_id":
        solver["run_id"] = "run_001"
    elif fault == "deck_input":
        deck["solver_input"] = FIRST + INP
    elif fault == "solver_input":
        solver["input_files"] = [FIRST + INP]
    elif fault == "output":
        solver["output_files"][0] = FIRST + FRD
    elif fault == "missing_dat":
        del members[SECOND + DAT]
    elif fault == "missing_dat_hash":
        del solver["artifact_sha256"][DAT]
    result = _compare(tmp_path, members, SECOND + FRD if fault == "duplicate" else None)
    assert result["code"] == "geometry_link_mismatch"
    assert result["current"]["geometry_link"]["status"] == "mismatch"
    assert result["baseline"]["geometry_link"]["status"] == "matched"


@pytest.mark.parametrize("omit", ["deck", "solver", "both"])
def test_missing_optional_evidence_is_not_a_match(tmp_path, omit):
    members = _members()
    if omit != "solver":
        del members[FIRST + "deck_provenance.json"]["geometry_link"]
    if omit != "deck":
        del members[FIRST + "solver_run.json"]["artifact_sha256"]
    result = _compare(tmp_path, members)
    assert result["status"] == "ok"
    assert result["baseline"]["geometry_link"]["status"] == "unverified"


def test_missing_historical_step_preserves_metrics_but_checks_results(tmp_path):
    members = _members()
    members["state/revalidation_status.json"] = {"current_geometry_revision": 1, "requires_revalidation": False}
    deck = members[FIRST + "deck_provenance.json"]
    deck["geometry_revision"] = 0
    deck["geometry_link"]["step_sha256"] = _digest(b"earlier intermediate revision")
    result = _compare(tmp_path, members)
    assert result["status"] == "ok" and result["comparison"]
    assert result["baseline"]["geometry_link"]["status"] == "unverified"
    assert result["current"]["geometry_link"]["status"] == "matched"
    members[FIRST + FRD] = members[SECOND + FRD]
    assert _compare(tmp_path, members)["code"] == "geometry_link_mismatch"


def test_replaced_active_step_cannot_match_via_auxiliary_member(tmp_path):
    members = _members()
    members["state/revalidation_status.json"] = {"current_geometry_revision": 1, "requires_revalidation": False}
    members["geometry/generated.step"] = b"changed without revision bump"
    result = _compare(tmp_path, members)
    assert result["status"] == "error" and not result["comparison"]
    assert result["current"]["geometry_link"]["status"] == "mismatch"


@pytest.mark.parametrize("fault", ["artifact", "same_revision", "missing_hashes", "incomplete", "nonstatic", "wrong_bytes"])
def test_snapshot_cannot_override_missing_or_conflicting_evidence(tmp_path, fault):
    members = _members()
    members["state/revalidation_status.json"] = {"current_geometry_revision": 1, "requires_revalidation": False}
    deck = members[FIRST + "deck_provenance.json"]
    deck["geometry_revision"] = 1 if fault == "same_revision" else 0
    deck["geometry_link"]["step_sha256"] = _digest(b"historical")
    solver = members[FIRST + "solver_run.json"]
    if fault == "artifact":
        members[FIRST + DAT] = b"changed"
    elif fault == "missing_hashes":
        del solver["artifact_sha256"]
    elif fault == "incomplete":
        solver["solved"] = False
    elif fault == "nonstatic":
        solver["analysis_type"] = "frequency"

    def lookup(digest):
        assert fault == "wrong_bytes"
        assert digest == _digest(b"historical")
        return tmp_path / "snap_0001.aieng", "geometry/generated.step", b"wrong"

    result = _compare(tmp_path, members, snapshot_step=lookup)
    assert result == compare_runs(tmp_path / "test.aieng")
    expected = "mismatch" if fault in ("artifact", "same_revision") else "unverified"
    assert result["baseline"]["geometry_link"]["status"] == expected
