"""Production convergence path with synthetic per-grid solver evidence."""
import json
import zipfile

import pytest

from app import project_io, simulation_runner
from app.mesh_convergence_runner import run_mesh_convergence

STRESS = "max_von_mises_stress"
DISP = "max_displacement"


@pytest.fixture
def study(tmp_path, monkeypatch):
    pkg = tmp_path / "model.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("manifest.json", "{}")
    monkeypatch.setattr(project_io, "get_project", lambda *_: {})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *_: pkg)

    def run(values=(11, 10.25, 10.0625), causes=(), edit=None, metrics=None, expected_disp=True):
        sizes = [2 ** i for i in reversed(range(len(values)))]
        calls = []

        def solve(path, *, mesh_size_mm, **options):
            calls.append(mesh_size_mm)
            assert options.get("inspect_stress_peak", False) is (metrics != [DISP])
            value = values[sizes.index(mesh_size_mm)]
            row = {
                "solver_executed": True, "status": "success",
                "element_count": int(64000 / mesh_size_mm ** 3), "element_order": 2,
                "mesh_accuracy": {"band": "reliable"},
                "metrics": {STRESS: value, DISP: 1},
                "stress_peak": {"examined": True, "value_mpa": value,
                                "location_mm": [0, 0, 0], "causes": list(causes)},
            }
            if edit:
                edit(mesh_size_mm, row)
            return row

        monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
        report = run_mesh_convergence(None, "p", mesh_sizes=sizes, metrics=metrics)
        assert calls == sizes
        assert report["convergence"][DISP]["converged"] is expected_disp
        return report

    return run


@pytest.mark.parametrize("strength, assumed, expected", [
    (16, False, "thicken"), (30, False, "thin"), (30, True, None), (20.2, False, None),
])
def test_region_report_drives_recommendations(study, tmp_path, strength, assumed, expected):
    from aieng.cae_recommendation import generate_cad_modification_recommendations as recommend

    pkg = tmp_path / "model.aieng"
    members = {
        "simulation/setup.yaml": {"material_name": "A", "materials": {"A": {"yield_strength_mpa": strength}}},
        "task/design_targets.yaml": {"targets": [
            {"target_id": "floor", "target_type": "minimum_safety_factor", "threshold": 2},
            {"target_id": "mass", "target_type": "mass_reduction_percent", "threshold": 5},
        ]},
        "graph/feature_graph.json": {"features": [{"id": "rib", "geometry_refs": {"faces": ["face_1"]}}]},
        "simulation/cae_mapping.json": {"mappings": [
            {"maps_to": {"feature_id": "rib", "role": "analysis_region"}, "face_ids": ["face_1"]},
        ]},
        "simulation/cae_imports/parsed_features.json": {"features": [
            {"id": "rib", "kind": "rib", "parameters": {"thickness_mm": 4}, "mass_contribution_kg": 1}
        ]},
    }
    with zipfile.ZipFile(pkg, "a") as archive:
        for path, data in members.items():
            archive.writestr(path, json.dumps(data))

    def observe(size, row):
        row["region_peaks"] = {"rib": dict(row["stress_peak"], protected=False)}
        if assumed:
            row["assumed_properties"] = ["youngs_modulus"]

    result = study(edit=observe)
    region = result["region_strength"]["regions"]["rib"]
    assert region["action"] == {"thicken": "reinforce", "thin": "reduce_candidate", None: "hold"}[expected]
    proposals = recommend(pkg)["proposals"]
    assert [p["action_type"] for p in proposals] == ([expected] if expected else [])


def test_displacement_cannot_erase_stress_veto(study, tmp_path):
    from aieng.cae_recommendation import generate_cad_modification_recommendations as recommend
    from app.package_inspection import _generate_cad_recommendations_fallback

    pkg = tmp_path / "model.aieng"
    members = {
        "task/design_targets.yaml": {"targets": [
            {"target_id": "floor", "target_type": "minimum_safety_factor", "threshold": 1.5}
        ]},
        "simulation/cae_imports/parsed_features.json": {"features": [
            {"id": "rib", "kind": "rib", "parameters": {"thickness_mm": 4}, "mass_contribution_kg": 1}
        ]},
        "results/stress_by_feature.json": {"features": [{"feature_ref": "rib", "safety_factor": 1.1}]},
        "results/computed_metrics.json": {"load_cases": [
            {"metrics": {"minimum_safety_factor": {"value": 1.0, "passed": False}}}
        ]},
    }
    with zipfile.ZipFile(pkg, "a") as archive:
        for path, data in members.items():
            archive.writestr(path, json.dumps(data))
    assert recommend(pkg)["proposals"]
    assert "artifact_path" in study((10, 15, 25), ["concave_edge"])
    assert not recommend(pkg)["proposals"]
    for _ in range(2):
        report = study(metrics=[DISP])
        assert report["prior_stress_study"]["stress_diagnosis"]["classification"] == "suspected_singularity"
        assert not recommend(pkg)["proposals"]
        assert not _generate_cad_recommendations_fallback(pkg)["ok"]
    resolved = study()
    assert resolved["stress_diagnosis"]["classification"] == "resolved_hotspot"
    # A resolved global maximum cannot substitute for missing regional measurements.
    assert not resolved["region_strength"]["regions"]
    assert not recommend(pkg)["proposals"]
    assert "region_strength" in study(metrics=[DISP])["prior_stress_study"]
    assert not recommend(pkg)["proposals"]


def test_resolved_peak_is_only_a_candidate(study):
    report = study(edit=lambda h, r: r["stress_peak"].update(location_mm=[0, 0, h / 4]))
    diagnosis = report["stress_diagnosis"]
    assert diagnosis["classification"] == "resolved_hotspot"
    assert diagnosis["withhold_reinforcement"] is False
    assert "allowable" in diagnosis["guidance"]
    assert report["overall_verdict"] == "converged"


@pytest.mark.parametrize("causes, expected", [
    (["concave_edge"], "suspected_singularity"),
    (["restrained_face"], "inconclusive"),
    ([], "inconclusive"),
])
def test_divergence_requires_persistent_corner(study, causes, expected):
    report = study((10, 15, 25), causes)
    assert report["stress_diagnosis"]["classification"] == expected
    assert report["stress_diagnosis"]["withhold_reinforcement"]
    assert report["overall_verdict"] == "not_converged"


@pytest.mark.parametrize("edit", [
    lambda r: r.pop("stress_peak"),
    lambda r: r["stress_peak"].update(examined=False),
    lambda r: r["stress_peak"].update(value_mpa=99),
    lambda r: r["stress_peak"].update(location_mm=[0, 4, 0]),
    lambda r: r["stress_peak"].update(causes=["concentrated_load"]),
    lambda r: r.update(element_order=1),
    lambda r: r.update(mesh_accuracy={"band": "unreliable"}),
    lambda r: r.update(status="failed"),
])
def test_scalar_convergence_does_not_override_uncertain_evidence(study, edit):
    report = study(edit=lambda h, r: edit(r) if h == 2 else None)
    assert report["stress_diagnosis"]["classification"] == "inconclusive"
    assert report["stress_diagnosis"]["withhold_reinforcement"]
    assert report["convergence"][STRESS]["gci_fine_percent"] > 0
    assert report["convergence"][STRESS]["converged"] is None
    assert report["verdicts"][STRESS] == report["overall_verdict"] == "indeterminate"


@pytest.mark.parametrize("values", [(10, 10), (10, 10, 10), (100, 12, 10), (10, 11, 10.5)])
def test_two_grid_flat_non_asymptotic_and_oscillatory_are_uncertain(study, values):
    assert study(values)["stress_diagnosis"]["classification"] == "inconclusive"


def test_moving_edge_and_stable_underresolved_peak_need_different_checks(study):
    moving = study((10, 15, 25), ["concave_edge"],
                   edit=lambda h, r: r["stress_peak"].update(location_mm=[0, 0, h]))
    stable = study((14, 12, 11))  # Linear error in h: ratio 11/12, fine GCI 11.36%.
    for report, check in [(moving, "corner radii"), (stable, "local mesh")]:
        diagnosis = report["stress_diagnosis"]
        assert diagnosis["classification"] == "inconclusive"
        assert diagnosis["withhold_reinforcement"]
        assert check in diagnosis["guidance"]


def test_realized_spacing_required(study):
    report = study(edit=lambda h, r: r.update(element_count=10000 - int(h)))
    assert report["stress_diagnosis"]["classification"] == "inconclusive"


def test_failed_fine_solve_cannot_be_skipped(study):
    report = study((11, 10.25, 10.0625, 10), edit=lambda h, r: r.update(solver_executed=h != 1),
                   expected_disp=None)
    assert report["stress_diagnosis"]["classification"] == "inconclusive"
    assert report["overall_verdict"] == "indeterminate"


def test_displacement_only_skips_inspection(study):
    assert "stress_diagnosis" not in study(metrics=[DISP])
