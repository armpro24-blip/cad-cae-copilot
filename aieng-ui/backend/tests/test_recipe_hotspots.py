"""Competing peak controls and opt-in edited STEP experiment."""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from app import recipe_hotspots as hs, recipe_mesh


RULES = {**recipe_mesh.local_rules(2), **hs.competition_rules()}


def test_fixed_sites_survive_rank_switch_and_distinguish_distributed_overload():
    local = dict(rules=RULES)
    levels = []
    for level, peak in enumerate([99, 120, 160]):
        local["level"] = level
        # Two sites. A small-volume peak rises while the other region stays overloaded.
        points = np.zeros((32, 3))
        points[16:, 0] = 12
        points[:, 1] = np.tile(np.linspace(0, 1, 16), 2)
        stress = np.array([peak] + [10]*15 + [105]*16)
        weights = np.array([.01] + [1.]*31)
        row = {}
        hs.observe(local, row, points, stress, weights)
        assert row["competitors_covered"]
        levels.append(row)
    assert [r["hotspots"][1]["rank"] for r in levels] == [2, 1, 1]
    assert levels[-1]["hotspots"][1]["mean_mpa"] == pytest.approx(151.6 / 15.01)
    results = hs.summarize(levels, RULES, 100)
    assert [r["diagnosis"] for r in results] == ["sustained_overlimit", "suspected_singularity"]
    assert [r["stable"] for r in results] == [True, False]
    drift = hs.localization(levels, local["_site_fields"], RULES)
    assert [winner["site"] for winner in drift["winners"]] == [1, 2, 2]
    assert [winner["runner_up_gap_mpa"] for winner in drift["winners"]] == [6, 15, 55]
    assert all(row["pattern"] == "within_drift" for row in drift["comparisons"])


def test_exact_tie_has_no_unique_winner():
    local = dict(rules=RULES, level=0)
    row = {}
    hs.observe(local, row, np.array([[0, 0, 0], [8, 0, 0]]), np.ones(2), np.ones(2))
    report = hs.localization([row], local["_site_fields"], RULES)
    assert report["winners"] == [dict(site=None, runner_up_gap_mpa=0)]


def test_moving_normal_line_load_shifts_localization():
    # Flamant half-plane solution at depth h. Only radial stress is nonzero
    # in plane stress: |sigma_rr| = 2 P h / (pi ((x-load_x)^2 + h^2)).
    x = np.linspace(-1, 3, 81)
    h = .5
    points = np.column_stack((x, np.full_like(x, h), np.zeros_like(x)))
    local, levels = dict(rules=RULES), []
    for level in range(3):
        local["level"] = level
        levels.append({})
        stress = 2 * 100 * h / (np.pi * ((x - level)**2 + h**2))
        hs.observe(local, levels[-1], points, stress, np.ones_like(x))
        assert levels[-1]["competitors_covered"]
    drift = hs.localization(levels, local["_site_fields"], RULES)
    assert all(row["pattern"] == "localization_shift" for row in drift["comparisons"])
    assert drift["comparisons"][0]["earlier_ratios"][-1] == pytest.approx(.5)
    assert drift["comparisons"][1]["distance_mm"] == 2
    profile, = hs.fixed_profiles(local["_site_fields"], RULES)
    sample, = profile["samples"]
    assert sample["point_mm"] == [0, h, 0]
    assert sample["pattern"] == "unstable"
    assert sample["min_peak_fraction"] == pytest.approx(1/17)
    assert not hs.summarize(levels, RULES, 150)[0]["stable"]


def test_fixed_profile_interpolates_affine_stress_instead_of_chasing_maximum():
    fields = [[(np.zeros((1, 3)), np.array([100.]))]]
    for scale in (.4, .2):
        points = scale * np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [-1, -1, -1]])
        fields.append([(points, 100 + points @ [12, 4, 3])])
    profile, = hs.fixed_profiles(fields, RULES)
    sample, = profile["samples"]
    assert sample["stress_mpa"] == pytest.approx([100]*3)
    assert sample["pattern"] == "stable"


def test_fixed_profile_detects_growth_even_when_peak_ratios_are_constant():
    fields = [[(np.zeros((1, 3)), np.array([s]))] for s in (100, 110, 125)]
    profile, = hs.fixed_profiles(fields, RULES)
    sample, = profile["samples"]
    assert sample["min_peak_fraction"] == 1
    assert sample["relative_span"] == pytest.approx(.2)
    assert sample["pattern"] == "unstable"
    assert profile["persistent_near_peak_count"] == 0


@pytest.mark.parametrize("base_z,tip_z", [(.05, .1), (0, 0), (-.05, 1)])
def test_fixed_profile_does_not_extrapolate_or_span_sparse_gaps(base_z, tip_z):
    seed = (np.zeros((1, 3)), np.array([100.]))
    points = np.array([[.1, 0, base_z], [0, .1, base_z], [-.1, -.1, base_z], [.01, 0, tip_z]])
    profile, = hs.fixed_profiles([[seed], [seed], [(points, np.full(4, 100.))]], RULES)
    sample, = profile["samples"]
    assert sample["stress_mpa"] == [100, 100, None]
    assert sample["pattern"] == "insufficient_support"
    assert profile["unsupported_count"] == 1


@pytest.mark.parametrize("middle,pattern", [
    (95, "near_tied_path"), (94, "unresolved"), (None, "unresolved"),
])
def test_plateau_needs_intervening_support_and_never_clears_drift(middle, pattern):
    local, levels = dict(rules=RULES), []
    for level in range(3):
        local["level"] = level
        levels.append({})
        points = np.repeat([[0., 0, 0], [2., 0, 0]], 10, axis=0)
        stress = np.repeat([100, 99] if level == 0 else [99, 100], 10)
        if middle is not None:
            points = np.vstack([points, [1., 0, 0]])
            stress = np.append(stress, middle)
        hs.observe(local, levels[-1], points, stress, np.ones(len(points)))
    drift = hs.localization(levels, local["_site_fields"], RULES)
    assert drift["comparisons"][0]["pattern"] == pattern
    fixed, = hs.fixed_profiles(local["_site_fields"], RULES)
    assert len(fixed["samples"]) == (3 if middle == 95 else 2)
    assert all(s["pattern"] == "stable" for s in fixed["samples"])
    assert not hs.summarize(levels, RULES, 150)[0]["stable"]


@pytest.mark.parametrize("change", [
    dict(ips=15), dict(volume_mm3=2.), dict(mean_mpa=20.), dict(peak_mm=[1, 0, 0]),
    dict(peak_mpa=99.),
])
def test_unresolved_when_sampling_or_trend_is_inadequate(change):
    rows = [dict(peak_mpa=p, mean_mpa=10., site=1, ips=16, volume_mm3=1., peak_mm=[0, 0, 0])
            for p in (90, 110, 150)]
    rows[-1].update(change)
    result, = hs.summarize([dict(hotspots=[r]) for r in rows], RULES, 100)
    assert result["diagnosis"] == "inconclusive" and not result["stable"]


def test_edge_competitor_gets_fixed_guard_without_hiding_drift_or_escape():
    local = dict(rules=RULES)
    points = np.array([[x, 0., 0.] for x in (0, 2.9, 3.3, 10)])
    levels = []
    for level, stress in enumerate(([100, 90, 89, 80], [95, 98, 100, 80], [95, 98, 100, 102])):
        local["level"] = level
        row = {}
        hs.observe(local, row, points, np.array(stress), np.ones(4))
        levels.append(row)
        assert row["hotspots"][0]["center_mm"] == [0, 0, 0]
        if level == 0:
            centers = list(local["centers_mm"])
        assert local["centers_mm"] == centers
    assert [row["competitors_covered"] for row in levels] == [True, True, False]
    assert levels[-1]["uncovered_competitors"]["peak_mm"] == [10, 0, 0]
    trend, = hs.summarize(levels[:2], RULES, 150)
    assert trend["max_drift_mm"] == 3.3 and not trend["stable"]


def test_guard_cannot_bridge_two_seed_sites():
    points = np.array([[x, 0., 0.] for x in (0, 6.5, 2.9)])
    local = dict(rules=RULES, level=0)
    row = {}
    hs.observe(local, row, points, np.array([100, 99, 90]), np.ones(3))
    assert local["regions_mm"] == [[[0, 0, 0]], [[6.5, 0, 0]]]
    assert [site["ips"] for site in row["hotspots"]] == [2, 1]


def test_missed_extent_within_seed_separation():
    local = dict(level=0, rules=RULES)
    points = np.array([[x, 0., 0.] for x in (0, 3, 4, -5, 6)])
    row = {}
    hs.observe(local, row, points, np.array([100, 99, 89, 89, 89]), np.ones(5))
    local["level"] = 1
    hs.observe(local, row, points, np.array([100, 99, 90, 95, 89]), np.ones(5))
    assert not row["competitors_covered"]
    assert row["uncovered_competitors"] == dict(
        ips=2, total_competitor_ips=4, peak_mm=[-5, 0, 0], peak_mpa=95,
        min_mm=[-5, 0, 0], max_mm=[4, 0, 0])


def test_bent_ridge_merges_without_double_counting_or_filling_the_gap():
    points = np.array([[0, 0, 0], [8, 0, 0], [4, 0, 0], [8, 4, 0], [8, 8, 0],
                       [2, 0, 0], [0, 8, 0]])
    local = dict(level=0, rules=RULES)
    row = {}
    hs.observe(local, row, points, np.array([100, 99, 98, 97, 96, 95, 10]), np.ones(7))
    site, = row["hotspots"]
    assert row["competitors_covered"] and len(site["ball_centers_mm"]) == 5
    assert site["ips"] == site["volume_mm3"] == 6
    assert site["mean_mpa"] == pytest.approx(97.5)
    local["level"] = 1
    hs.observe(local, row, points, np.array([100, 99, 98, 97, 96, 95, 90]), np.ones(7))
    assert not row["competitors_covered"]
    assert row["uncovered_competitors"]["peak_mm"] == [0, 8, 0]


def test_extended_ridge_stops_at_field_budget():
    count = RULES["max_seed_balls"] + 1
    points = np.array([[4*i, 0, 0] for i in range(count)])
    row = {}
    hs.observe(dict(level=0, rules=RULES), row, points, np.ones(count), np.ones(count))
    assert not row["competitors_covered"] and row["uncovered_competitors"]["ips"] == 1


def test_gmsh_refines_each_arm_on_rectangular_plate(tmp_path):
    cq = pytest.importorskip("cadquery")
    pytest.importorskip("gmsh")
    from aieng.simulation.surface_loads import parse_mesh
    from app.simulation_runner import _mesh_with_gmsh, _SolveMesh

    step = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane("XY").box(50, 36, 5), str(step))
    local = dict(level=0, rules=RULES)
    points = np.array([[-4, -4, 2], [0, -4, 2], [4, -4, 2], [4, 0, 2], [4, 4, 2]])
    for level in range(3):
        local["level"] = level
        setup = _SolveMesh({}, {}, scoped_recipe=True, recipe_local=local)
        path = _mesh_with_gmsh(step, tmp_path, 2, element_order=2, solve_mesh=setup)
        nodes, elements, _ = parse_mesh(path.read_text())
        coords = np.array([[nodes[n] for n in conn] for _, _, conn in elements])
        row = {}
        recipe_mesh.probe_mesh(local, row, 2, coords)
        if level == 0:
            hs.observe(local, row, points, np.ones(5), np.ones(5))
            assert len(row["hotspots"]) == 1
        else:
            assert len(row["mesh_probe"]["current"]["cores"]) == 5


def test_uncovered_competitor_at_threshold_and_site_cap():
    local = dict(level=0, rules=RULES)
    points = np.array([[x, 0., 0.] for x in range(0, 50, 10)])
    row = {}
    hs.observe(local, row, points, np.array([100, 99, 97, 96, 90]), np.ones(5))
    assert len(row["hotspots"]) == 4 and not row["competitors_covered"]
    local["level"] = 1
    hs.observe(local, row, points, np.array([100, 99, 97, 96, 89]), np.ones(5))
    assert row["competitors_covered"]
    assert "uncovered_competitors" not in row
    with pytest.raises(ValueError, match="No eligible"):
        hs.observe(local, {}, points[1:], np.ones(4), np.ones(4))


@pytest.mark.skipif(os.getenv("AIENG_RUN_COMPETING_SHOE") != "1", reason="Three real CalculiX solves")
def test_competing_shoe(tmp_path):
    from aieng.geometry.step_importer import import_step_package
    from aieng.geometry.topology_extractor import extract_topology_package
    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings
    from app.project_io import default_project, project_dir, save_project

    root = Path(__file__).resolve().parents[3]
    case = root / "scripts/bench/agent_ab/step_handover/offset_shoe"
    settings = Settings(platform_root=tmp_path, workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=root / "aieng", sample_step=case / "edited.step")
    create_app(settings)
    pid = save_project(settings, {**default_project("shoe"), "aieng_file": "part.aieng"})["id"]
    path = project_dir(settings, pid) / "part.aieng"
    import_step_package(case / "edited.step", path, overwrite=True)
    extract_topology_package(path, backend="occ")
    draft = json.loads((case / "local_results.json").read_text())["draft"]
    draft["local_hotspot"] = "competing_peaks"
    args = dict(project_id=pid, draft=draft, solver_budget=3, total_solver_budget=3)
    preview = runtime.invoke_tool("cae.preview_recipe", args)
    assert preview["status"] == "ready", preview
    result = runtime.invoke_tool("cae.run_recipe", dict(args, action="trial", token=preview["token"]))
    print(project_dir(settings, pid) / "recipe_runs.jsonl", result.get("message"))
    assert result["status"] == "completed" and result["solver_calls"] == 3
    assert result["budget"]["remaining"] == 0
    assert not result["passed"] and not result["design_limits_met"]
    assert len(result["evidence"]["hotspot_trends"]) >= 2
