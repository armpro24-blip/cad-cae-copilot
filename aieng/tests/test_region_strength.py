"""Synthetic, matched solid-mesh triples; no solver or CAD execution."""
import json
import zipfile

import pytest

from aieng.cae_recommendation import generate_cad_modification_recommendations as recommend
from aieng.converters.mesh_convergence import analyze_mesh_convergence
from aieng.region_strength import assess_regions, strength_inputs_digest

STRESS = "max_von_mises_stress"
DISP = "max_displacement"


@pytest.fixture
def case():
    rows = []
    for size in (4, 2, 1):
        error = size ** 2 / 16
        peak = dict(examined=True, causes=[], location_mm=[0, 0, 0], value_mpa=120 + error)
        rows.append(dict(size=size, element_count=64000 // size ** 3, element_order=2,
                         solver_executed=True, solve_status="success", mesh_accuracy={"band": "reliable"},
                         metrics={STRESS: peak["value_mpa"], DISP: 1}, stress_peak=peak,
                         region_peaks={"hot": dict(peak, protected=False),
                                       "cold": dict(peak, value_mpa=40 + error, protected=False)}))
    convergence = {metric: analyze_mesh_convergence(
        [dict(row, value=row["metrics"][metric]) for row in rows], metric_name=metric)
        for metric in (STRESS, DISP)}
    study = dict(solves=rows, convergence=convergence, overall_verdict="converged", geometry_revision=0,
                 stress_diagnosis=dict(classification="resolved_hotspot", reason="stable", withhold_reinforcement=False))
    setup = dict(material_name="A", materials={"A": {"yield_strength_mpa": 200}, "B": {"yield_strength": 999}})
    targets = {"targets": [dict(metric="minimum_safety_factor", value=2),
                           dict(metric="mass_reduction_percent", value=5)]}
    mapping = {"mappings": [dict(maps_to=dict(feature_id=fid, role="analysis_region")) for fid in ("hot", "cold")]}
    return study, setup, targets, mapping


def test_bounds_and_global_failure(case):
    result = assess_regions(*case)
    hot = result["regions"]["hot"]
    assert hot["action"] == "reinforce"
    assert hot["upper_mpa"] > hot["stress_mpa"] > hot["lower_mpa"] > result["allowable_stress_mpa"] == 100
    assert result["regions"]["cold"]["action"] == "hold"
    case[1]["materials"]["A"] = {"yield_strength": 300, "allowable_stress_mpa": 140}
    result = assess_regions(*case)
    assert result["allowable_stress_mpa"] == 140
    assert result["regions"]["hot"]["action"] == "hold"
    assert result["regions"]["cold"]["action"] == "reduce_candidate"
    case[2]["targets"].append(dict(metric=STRESS, value=120.1, unit="MPa"))
    result = assess_regions(*case)
    assert result["allowable_stress_mpa"] == 120.1
    assert all(r["action"] == "hold" for r in result["regions"].values())


@pytest.mark.parametrize("damage", [
    lambda s, a, t, m: a.update(material_name="unknown"),
    lambda s, a, t, m: a.pop("material_name"),
    lambda s, a, t, m: a["materials"]["A"].update(yield_strength=10),
    lambda s, a, t, m: t["targets"].clear(),
    lambda s, a, t, m: t["targets"][0].update(value=True),
    lambda s, a, t, m: t["targets"].append(dict(metric=STRESS, value=1, unit="Pa")),
    lambda s, a, t, m: t["targets"].append(dict(protected_features=[{"feature_id": "hot"}])),
    lambda s, a, t, m: m["mappings"][0]["maps_to"].update(role="fixed_support"),
    lambda s, a, t, m: m["mappings"][0]["maps_to"].update(feature_id="different"),
    lambda s, a, t, m: s["stress_diagnosis"].update(withhold_reinforcement=True),
    lambda s, a, t, m: s["convergence"][STRESS].update(converged=False),
    lambda s, a, t, m: s["solves"][0].update(element_count=7999),
    lambda s, a, t, m: s["solves"][1]["mesh_accuracy"].update(band="poor"),
    lambda s, a, t, m: s["solves"][0]["stress_peak"].update(causes=["concave_edge"]),
    lambda s, a, t, m: s["solves"][0]["region_peaks"].pop("hot"),
    lambda s, a, t, m: s["solves"][0]["region_peaks"]["hot"].update(protected=True),
    lambda s, a, t, m: s["solves"][0]["region_peaks"]["hot"].update(causes=["restrained_face"]),
    lambda s, a, t, m: s["solves"][0]["region_peaks"]["hot"].update(location_mm=[2, 0, 0]),
    lambda s, a, t, m: s["solves"][1]["region_peaks"]["hot"].update(value_mpa=119),
    lambda s, a, t, m: s["solves"][0]["region_peaks"]["hot"].update(value_mpa=float("nan")),
])
def test_fail_closed(case, damage):
    damage(*case)
    hot = assess_regions(*case)["regions"]["hot"]
    assert hot["action"] == "hold" and hot["reasons"]


@pytest.mark.parametrize("failure", ["overall", "missing", "limit"])
def test_displacement_gate(case, failure):
    study, setup, targets, _ = case
    setup["materials"]["A"]["yield_strength_mpa"] = 300
    if failure == "overall":
        study["overall_verdict"] = "indeterminate"
    elif failure == "missing":
        study["convergence"].pop(DISP)
    else:
        targets["targets"].append(dict(metric=DISP, value=0.5, unit="mm"))
    assert assess_regions(*case)["regions"]["cold"]["action"] == "hold"


@pytest.mark.parametrize("change", ["none", "thin", "setup", "targets", "mapping", "graph", "revision",
                                    "prior", "missing_digest", "raw", "failed_metric"])
def test_package_recomputes_instead_of_trusting_actions_or_old_sf(tmp_path, case, change):
    study, setup, targets, mapping = case
    if change in ("thin", "failed_metric"):
        # 140 MPa clears global stress, but not a 1.2x margin on the hot rib.
        setup["materials"]["A"]["yield_strength_mpa"] = 280
    graph = {"features": [{"id": "hot"}, {"id": "cold"}]}
    study["strength_inputs_digest"] = strength_inputs_digest(setup, targets, mapping, graph)
    study["region_strength"] = {"regions": {"cold": {"action": "reinforce"}}}
    if change == "prior":
        study = {"prior_stress_study": study}
    elif change == "missing_digest":
        study.pop("strength_inputs_digest")
    elif change == "raw":
        study["solves"][1].pop("region_peaks")
    elif change == "revision":
        study["geometry_revision"] = 1
    elif change in ("setup", "targets", "mapping", "graph"):
        dict(setup=setup, targets=targets, mapping=mapping, graph=graph)[change]["changed"] = True
    members = {
        "analysis/mesh_convergence_report.json": study, "graph/feature_graph.json": graph,
        "simulation/setup.yaml": setup, "simulation/cae_mapping.json": mapping, "task/design_targets.yaml": targets,
        "results/stress_by_feature.json": {"features": [{"feature_ref": "hot", "safety_factor": 100}]},
        "simulation/cae_imports/parsed_features.json": {"features": [
            dict(id=fid, kind="rib", mass_contribution_kg=1, parameters={"thickness_mm": 4})
            for fid in ("hot", "cold")]},
    }
    if change == "failed_metric":
        members["results/computed_metrics.json"] = {"load_cases": [
            {"metrics": {}}, {"metrics": {"minimum_safety_factor": {"value": 1.0, "passed": False}}}
        ]}
    path = tmp_path / "package.aieng"
    with zipfile.ZipFile(path, "w") as archive:
        for key, value in members.items():
            archive.writestr(key, json.dumps(value))
    result = recommend(path)
    expected = {"none": [("hot", "thicken")], "thin": [("cold", "thin")]}
    assert [(p["feature_ref"], p["action_type"]) for p in result["proposals"]] == expected.get(change, [])
