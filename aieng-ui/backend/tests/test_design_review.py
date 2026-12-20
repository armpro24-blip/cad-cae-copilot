import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app import main
from tests._api_support import _make_patch_settings
from tests.test_field_endpoint_reads_ccx_frd import _disp_then_stress_frd


REVIEW = "results/design_review.json"
METRICS = "results/computed_metrics.json"
FRD = "simulation/runs/run_002/outputs/result.frd"
COARSE = FRD.replace("run_002", "run_001")
GEOMETRY = "geometry/source.step"
DECK = "simulation/runs/run_002/solver_input.inp"


@pytest.fixture
def project(tmp_path, monkeypatch):
    settings = _make_patch_settings(tmp_path)
    monkeypatch.setattr(main, "runtime_probe", lambda *_: {})
    client = TestClient(main.create_app(settings))
    project = main.default_project("review")
    project["aieng_file"] = "review.aieng"
    project = main.save_project(settings, project)
    path = main.project_dir(settings, project["id"]) / "review.aieng"
    return client, f"/api/projects/{project['id']}", path


def _write(path, fault=None):
    # Keep only the first step, with its single 1 mm displacement and no stress.
    frd = _disp_then_stress_frd().split("  100CL  102")[0] + " 9999\n"
    source = {"run_id": "run_002", "source_files": [FRD]}
    if fault == "source":
        source["source_files"] = [COARSE]
    if fault == "run":
        source["run_id"] = "run_001"
    members = {
        GEOMETRY: "STEP", DECK: "*STATIC", FRD: frd,
        COARSE: frd.replace("1.00000E+00", "2.00000E+00"),
        METRICS: json.dumps({"metrics_source": source, "load_cases": [
            {"id": "load_case_001", "metrics": {"max_displacement": {"value": 1, "unit": "mm"}}}
        ]}),
    }
    if fault == "unsafe":
        members["../outside"] = "untrusted"
    hashes = {p: hashlib.sha256(s.encode()).hexdigest() for p, s in members.items()}
    review = dict(schema_version="1.0", title="Trial", decision="Revise", details=["Fine mesh"],
                  limitations=[], run_id="run_002", field="displacement", peak_mm=1)
    if fault == "missing":
        del members[FRD]
    elif fault == "stale":
        members["state/revalidation_status.json"] = '{"requires_revalidation":true}'
    elif fault == "peak":
        review["peak_mm"] = 2
    elif fault == "missing_hash":
        del hashes[DECK]
    elif fault == "metrics_hash":
        del hashes[METRICS]
    elif fault == "new_geometry":
        members["geometry/generated.step"] = "modified"
    elif fault == "schema":
        review["details"] = "not a list"
    elif fault in members:
        members[fault] += "changed"
    if fault == "indexed_missing":
        members["manifest.json"] = json.dumps({"resources": {"results": {"review": REVIEW}}})
    elif fault != "legacy":
        members[REVIEW] = json.dumps({**review, "evidence_sha256": hashes})
    with zipfile.ZipFile(path, "w") as zf:
        for name, value in members.items():
            zf.writestr(name, value)
    return review


def test_review_serves_verified_displacement_without_stress(project):
    client, url, path = project
    expected = _write(path)
    summary = client.get(url).json()
    assert summary["design_review"] == {"status": "ready", **expected}
    field, = summary["cae"]["solver_fields"]
    assert field["field_name"] == "disp_magnitude" and field["max_value"] == 1
    data = client.get(field["descriptor_url"]).json()
    assert data["source"] == "frd" and data["values"] == [1]
    assert data["vectors"] == [[1, 0, 0]] and data["unit"] == "mm"
    assert client.get(url + "/fields/stress").status_code == 404
    compact = url + "/cae-result-fields"
    entry, = client.get(compact).json()["available_fields"]
    assert entry["field_name"] == "disp_magnitude" and entry["source_artifact"] == FRD
    assert entry["max_value"] == 1
    for name in ("displacement", "disp_magnitude"):
        detail = client.get(f"{compact}/{name}").json()
        assert detail["source"]["frd_path"] == FRD
        assert detail["stats"] == {"min_value": 1, "max_value": 1, "node_count": 1, "values_finite": True}
    for name in ("ux", "stress"):
        assert client.get(f"{compact}/{name}").status_code == 404


@pytest.mark.parametrize("fault", [
    "missing", "stale", "peak", "missing_hash", "unsafe", "source", "run", "schema",
    "metrics_hash", "new_geometry", "indexed_missing", GEOMETRY, FRD, DECK, COARSE,
])
def test_gap_withholds_saved_peak_and_field(project, fault):
    client, url, path = project
    _write(path, fault)
    summary = client.get(url).json()
    gap = summary["design_review"]
    assert set(gap) == {"status", "reason"} and gap["status"] == "incomplete" and gap["reason"]
    assert not summary["cae"]["solver_fields"] and not summary["cae"]["results_available"]
    assert "result_summary" not in summary["cae"]
    response = client.get(url + "/fields/disp_magnitude")
    assert response.status_code == 422 and response.json()["detail"]["message"] == gap["reason"]
    compact = url + "/cae-result-fields"
    listing = client.get(compact).json()
    assert not listing["available_fields"] and listing["frd_source"] is None
    assert gap["reason"] in listing["warnings"]
    assert client.get(compact + "/displacement").status_code == 422


def test_legacy_package_has_no_review(project):
    client, url, path = project
    _write(path, "legacy")
    assert "design_review" not in client.get(url).json()
    assert client.get(url + "/fields/disp_magnitude").json()["values"] == [1]


def test_saved_carrier_when_available(project):
    asset = Path(__file__).resolve().parents[3] / "docs/assets/gripper/carrier.aieng"
    if not asset.exists():
        pytest.skip("Optional example not installed")
    client, url, path = project
    path.write_bytes(asset.read_bytes())
    review = client.get(url).json()["design_review"]
    assert review["status"] == "ready" and review["run_id"] == "run_002"
    field = client.get(url + "/fields/disp_magnitude").json()
    assert field["source"] == "frd" and field["max_value"] == pytest.approx(review["peak_mm"], abs=5e-7)
