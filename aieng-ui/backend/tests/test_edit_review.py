"""Synthetic solve observations exercise the live sweep and independent replay."""
import json
import zipfile

import pytest

from app import cad_generation, cnc_access, project_io, simulation_runner
from app.edit_review import DISP, STRESS, review_edits
from app.sizing_sweep_runner import run_sizing_sweep

LIMITS = dict(density=2700, stress_limit=24, safety_factor=2, displacement_limit=1)
ACCESS = {"tool_diameter_mm": 1, "directions": [[0, 0, 1]]}


def record(value):
    rows = []
    for size, stress in zip([4, 2, 1], [11, 10.25, 10.0625]):
        rows.append(dict(
            solver_executed=True, status="success", mesh_size_mm=size,
            element_count=64000 // size ** 3, element_order=2, mesh_accuracy={"band": "reliable"},
            metrics={STRESS: stress, DISP: stress / 100},
            stress_peak=dict(examined=True, causes=[], value_mpa=stress, location_mm=[0, 0, 0]),
        ))
    faces = [dict(id=f"face_{i}", type="face", surface_type="plane", area=10,
                  normal=[2*i-1, 0, 0], bounding_box=[i, 0, 0, i, 10, 1]) for i in range(2)]
    return dict(
        value=value, topology=dict(entities=[dict(type="solid", id="part", volume=100 * value), *faces]),
        setup=dict(materials=dict(Al=dict(density_kg_m3=2700, youngs_modulus_mpa=70000, poisson_ratio=.3)),
                   boundary_conditions=[dict(target_feature="mount", type="fixed")],
                   loads=[dict(target_feature="load", value_n=100, direction=[0, 0, -1])]),
        mapping=dict(mappings=[dict(cae_entity=name.upper(), face_ids=[face["id"]], maps_to=dict(feature_id=name))
                               for name, face in zip(["mount", "load"], faces)]),
        cnc_access={"status": "clear"}, solves=rows,
    )


def test_missing_audit_directory_blocks_recommendation(tmp_path):
    from app.edit_review import save_review

    report = {"recommended": {"value": 2}, "safe_to_apply": False}
    save_review(tmp_path / "missing", report)
    assert report["artifact_write_error"] and report["recommended"] is None


def test_replay_recomputes_mass_and_margins():
    lighter = record(3)
    lighter.update(mass_kg=10, saved_percent=50)
    review = review_edits(record(4), [lighter, record(6)], **LIMITS)
    assert review["verified"] and review["rejected_count"] == 1
    assert review["baseline"]["mass_kg"] == pytest.approx(.00108)
    winner = review["recommended"]
    assert winner["saved_percent"] == pytest.approx(25)
    assert winner["margins"][STRESS] == 12 - 10.0625
    assert 0 < winner["bounded_margins"][DISP] < winner["margins"][DISP]
    assert "saved_kg" not in review["proposals"][1]


@pytest.mark.parametrize("mutate", [
    lambda r: r["mapping"].update(stale=True),
    lambda r: r["setup"].update(topology_hash="stale"),
    lambda r: r["setup"]["loads"][0].update(direction=[0, 1, 0]),
    lambda r: r["setup"]["materials"]["Al"].update(density_kg_m3=7800),
    lambda r: r["solves"].pop(),
    lambda r: r["solves"][0]["stress_peak"].update(causes=["concave_edge"]),
    lambda r: r["solves"][2]["stress_peak"].update(location_mm=[0, 3, 0]),
    lambda r: r["solves"][1]["metrics"].update(max_displacement=.6),
    lambda r: r["solves"][2].pop("mesh_accuracy"),
    lambda r: r["solves"][1].update(solver_retry=True),
    lambda r: r["topology"]["entities"][1].update(area=9),
    lambda r: r["topology"]["entities"][0].pop("volume"),
])
def test_bad_evidence_cannot_authorize_savings(mutate):
    variant = record(3)
    mutate(variant)
    result = review_edits(record(4), [variant], **LIMITS)
    assert result["baseline"]["verified"]
    assert not result["verified"] and result["recommended"] is None
    assert result["proposals"][0]["reason"] and "saved_percent" not in result["proposals"][0]


@pytest.mark.parametrize("override", [
    dict(density=None), dict(stress_limit=None), dict(displacement_limit=None),
    dict(cnc_access=None), dict(mesh_size_mm=None), dict(apply_winner=True),
    dict(verify_convergence=True), dict(refine_boundary=True), dict(objective="min_stress"),
])
def test_required_inputs(override):
    options = dict(LIMITS, cnc_access=ACCESS, mesh_size_mm=4)
    options.update(override)
    result = run_sizing_sweep(None, "p", feature_id="web", parameter_name="T",
                              values=[3], verify_edits=True, **options)
    assert result["code"] == "bad_input"


@pytest.mark.parametrize("issue, calls", [
    ("clear", 6), ("load_face", 3), ("blocked", 3), ("limit", 4), ("crash", 4),
    ("stale", 0), ("protected", 0), ("budget", 12), ("stale_region", 0), ("stale_parameter", 0),
])
def test_live_sweep(tmp_path, monkeypatch, issue, calls):
    import hashlib

    pkg = tmp_path / "model.aieng"
    base = record(4)
    base["setup"]["loads"][0]["name"] = "bend"
    graph = {"features": [{"id": "web", "parameters": [{"name": "T", "current_value": 4, "unit": "mm"}]}]}
    members = {"geometry/topology_map.json": base["topology"], "graph/feature_graph.json": graph,
               "simulation/setup.yaml": base["setup"], "simulation/cae_mapping.json": base["mapping"]}
    if issue == "stale":
        base["mapping"]["stale"] = True
    if issue == "protected":
        members["ai/protected_regions.json"] = {"protected_regions": [{"feature_id": "web"}]}
    if issue == "stale_region":
        members["analysis/mesh_convergence_report.json"] = {"region_strength": {"regions": {}}}
    with zipfile.ZipFile(pkg, "w") as z:
        for path, data in members.items():
            z.writestr(path, json.dumps(data))
        z.writestr("geometry/source.py", "T = 5" if issue == "stale_parameter" else "T = 4")
        z.writestr("geometry/preview.stl", b"before")
    original = pkg.read_bytes()
    attempts = []

    def build(settings, source, **kwargs):
        topo = record(float(source.split("=")[1]))["topology"]
        if issue == "load_face":
            topo["entities"][2]["bounding_box"][3] += 1
        return dict(topo=topo, feature_graph=graph, stl_bytes=b"after", step_bytes=b"STEP")

    def access(data, config):
        if data == b"after" and issue == "blocked":
            return {"status": "blocked", "reason": "interference"}
        return {"status": "clear"}

    def solve(path, *, mesh_size_mm, **kwargs):
        attempts.append((path, kwargs))
        result = record(4)["solves"][[4, 2, 1].index(mesh_size_mm)]
        if len(attempts) > 3:
            if issue == "crash":
                raise RuntimeError("no FRD")
            if issue == "limit":
                result["metrics"][DISP] = 2
        return result

    monkeypatch.setattr(project_io, "get_project", lambda *_: {})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: pkg)
    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", build)
    monkeypatch.setattr(cnc_access, "screen_cnc_access", access)
    monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
    result = run_sizing_sweep(None, "p", feature_id="web", parameter_name="T",
                              values=[3, 2, 1, .5] if issue == "budget" else [3],
                              verify_edits=True, mesh_size_mm=4, cnc_access=ACCESS, **LIMITS)
    review = result["edit_review"]
    assert review["baseline_sha256"] == hashlib.sha256(original).hexdigest()
    assert review["unit"] == "mm"
    if issue == "clear":
        assert review["case_name"] == "bend"
    assert pkg.read_bytes() == original and result["safe_to_apply"] is False
    assert review["solve_count"] == len(attempts) == calls, review["proposals"][0]["reason"]
    assert all(path != pkg and not opts["allow_crash_retry"] and opts["inspect_stress_peak"]
               for path, opts in attempts)
    if issue in {"clear", "budget"}:
        assert result["recommended"]["value"] == (3 if issue == "clear" else 1)
        if issue == "budget":
            assert "budget" in review["proposals"][-1]["reason"]
    else:
        assert not review["verified"] and review["proposals"][0]["reason"]


def test_summary_edit_comparison(tmp_path):
    import hashlib
    import os

    from fastapi.testclient import TestClient
    from _api_support import _make_patch_settings
    from app.edit_review import save_review
    from app.main import create_app, default_project, project_dir, save_project

    settings = _make_patch_settings(tmp_path)
    client = TestClient(create_app(settings))
    project = default_project("comparison")
    project["aieng_file"] = "model.aieng"
    pid = save_project(settings, project)["id"]
    directory = project_dir(settings, pid)
    pkg = directory / "model.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("manifest.json", "{}")
    original = pkg.read_bytes()

    def summary():
        response = client.get(f"/api/projects/{pid}/design-study/summary")
        assert response.status_code == 200
        return response.json()["edit_comparison"]

    assert summary() is None
    blocked, failed, unknown = record(3.1), record(2.5), record(1.5)
    blocked.update(cnc_access={"status": "blocked"}, error="cnc_access blocked: interference", solves=[])
    failed["solves"] = [dict(failed["solves"][0], metrics={DISP: 2, STRESS: 11})]
    unknown.update(cnc_access={"status": "unknown"}, solves=[])
    review = review_edits(record(4), [
        record(3), blocked, failed, record(2), unknown, {"value": 1, "error": "solve budget exhausted"},
    ], **LIMITS)
    review.update(baseline_sha256=hashlib.sha256(original).hexdigest(), unit="mm", case_name="bend")
    report = dict(project_id=pid, feature_id="web", parameter_name="T",
                  edit_review=review, recommended=review["recommended"])
    save_review(directory, report)
    comparison = summary()
    assert comparison["status"] == "current"
    assert comparison["review_file"] == report["review_file"]
    assert comparison["unit"] == "mm" and comparison["case_name"] == "bend"
    assert comparison["baseline"]["outcome"] == "baseline"
    assert [r["outcome"] for r in comparison["proposals"]] == [
        "alternative", "rejected", "rejected", "retained", "inconclusive", "inconclusive",
    ]
    assert comparison["proposals"][3]["levels"] == review["proposals"][3]["levels"]
    assert pkg.read_bytes() == original

    with zipfile.ZipFile(pkg, "a") as archive:
        archive.writestr("changed", "yes")
    stale = summary()
    assert stale["status"] == "historical"
    assert all(r["outcome"] != "retained" for r in stale["proposals"])
    pkg.write_bytes(original)

    first = directory / report["review_file"]
    os.utime(first, (1, 1))
    review.pop("baseline_sha256")
    save_review(directory, report)
    latest = directory / report["review_file"]
    legacy = summary()
    assert legacy["status"] == "historical" and legacy["review_file"] == latest.name
    assert legacy["proposals"][3]["outcome"] == "previously_retained"
    assert legacy["proposals"][0]["outcome"] == "alternative"

    baseline_failed = review_edits({"error": "missing setup"}, [{"value": 2}], **LIMITS)
    baseline_failed["baseline_sha256"] = hashlib.sha256(original).hexdigest()
    latest.write_text(json.dumps(dict(report, edit_review=baseline_failed, recommended=None)))
    assert summary()["proposals"][0]["outcome"] == "inconclusive"

    review["baseline_sha256"] = hashlib.sha256(original).hexdigest()
    inconsistent = json.loads(json.dumps(report))
    inconsistent["edit_review"]["proposals"][2]["margins"][DISP] = 100
    for data in (json.dumps(inconsistent), json.dumps(dict(report, recommended=None)), json.dumps(dict(report, project_id="other")),
                 "{", " " * (4 * 1024 * 1024) + json.dumps(report)):
        latest.write_text(data)
        assert summary()["status"] == "incomplete"
    assert pkg.read_bytes() == original
