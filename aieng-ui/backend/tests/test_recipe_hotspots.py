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


def test_missed_extent_within_seed_separation():
    local = dict(level=0, rules=RULES)
    points = np.array([[x, 0., 0.] for x in (0, 3, 4, -5, 6)])
    row = {}
    hs.observe(local, row, points, np.array([100, 99, 90, 95, 89]), np.ones(5))
    assert not row["competitors_covered"]
    assert row["uncovered_competitors"] == dict(
        ips=2, total_competitor_ips=4, peak_mm=[-5, 0, 0], peak_mpa=95,
        min_mm=[-5, 0, 0], max_mm=[4, 0, 0])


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
