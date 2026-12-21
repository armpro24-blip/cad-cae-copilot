import json

import numpy as np
import pytest

import targeted as t


def test_mesh_gates():
    base = dict(elements=100, exterior_count=50, exterior_h_mm=5, core_h_mm=[4, 4])
    good = dict(base, core_h_mm=[3, 3])
    t.inspect(base, base, good)
    for change in (dict(elements=50001), dict(exterior_count=56),
                   dict(exterior_h_mm=4.4), dict(core_h_mm=[3, 3.5])):
        with pytest.raises(ValueError):
            t.inspect(base, base, good | change)


def test_location_and_response_gates():
    sites = t.centers([dict(peak_mm=[1, 2, 3])])
    assert len(sites) == 4 and np.all(sites[:, 2] == 3)
    rows = [dict(peak_mm=[x, -2, 3], vm_mpa=98, uz_upper_mm=.1, target_mm=h)
            for x, h in zip([-1, 1, -1], t.TARGETS)]
    assert t.decision(rows, sites)["action"] == "locally stable"
    for change in (dict(peak_mm=[1, 3, 3]), dict(peak_mm=[1, 2, 9]),
                   dict(vm_mpa=99.5), dict(vm_mpa=90), dict(uz_upper_mm=.102)):
        assert t.decision(rows[:-1]+[rows[-1] | change], sites)["action"] == "stop"


def test_replay():
    report = json.loads(t.c.STEP.with_name("targeted_results.json").read_text())
    prior = json.loads(t.c.STEP.with_name("convergence_results.json").read_text())
    seed = prior["rows"][:2]
    sites = t.centers(seed)
    np.testing.assert_array_equal(report["sites_mm"], sites)
    base = previous = report["base"]
    rows = report["rows"]
    assert tuple(row["target_mm"] for row in rows) == t.TARGETS
    for i, (row, event) in enumerate(zip(rows, report["trace"], strict=True), 1):
        current = event["resolution"]
        t.inspect(base, previous, current)
        previous = current
        assert current["elements"] == row["element_count"]
        assert 0 < row["uz_lower_mm"] <= row["uz_upper_mm"] <= .120
        assert row["distance_mm"] >= 5 and 0 < row["vm_mpa"] <= 100
        assert row["force_z_N"] == pytest.approx(-4000)
        assert event == dict(resolution=current, target_mm=row["target_mm"],
                             **t.decision(rows[:i], sites))
    assert report["branch_work"] == t.work(seed + rows)
    assert report["global_work"] == t.work(prior["rows"])
    assert report["locally_stable"] == (event["action"] == "locally stable")
