import json

import numpy as np
import convergence as c


def test_support_union():
    points = np.array([[57,0,4], [-80,-12,3], [75,12,0], [90,24,0]])
    np.testing.assert_allclose(c.support_distance(points), [5,3,4.5,6*np.sqrt(2)-6])


def test_interior_bound():
    # A midside value alone can create a Bernstein coefficient twice as large.
    assert c.bounds(np.array([[0,0,0,-1.,0,0]])) == (1., 2.)


def test_load_and_support_mesh():
    x, tet, faces, fixed, _ = c.mesh(6.)
    area, loads = c.pressure(x, faces)
    assert abs(area-np.pi*18**2) < 1
    assert np.isclose(loads.sum(), -4000)
    assert np.allclose(loads[1:] @ x[1:,:2], 0, atol=.1)
    np.testing.assert_array_equal(fixed, np.flatnonzero(abs(x[:,2]) < 1e-7))
    assert np.isin(faces, tet).all()


def test_metric_gates():
    rows = [dict(size=h, element_count=n, peak_mm=[px,2,7],
                 vm_mpa=80-h*h/4, uz_upper_mm=.1-h*h/4000)
            for h,n,px in [(4,100,55),(2,800,-55),(1,6400,55)]]
    assert all(c.decide(rows)[k]["verified"] for k in c.LIMITS)
    rows[-1]["peak_mm"][1] = 4
    result = c.decide(rows)
    assert not result["vm_mpa"]["verified"] and result["uz_upper_mm"]["verified"]
    rows[-1]["peak_mm"][1] = 2
    for row in rows:
        row["vm_mpa"] += 20
    assert not c.decide(rows)["vm_mpa"]["verified"]  # insufficient headroom
    rows[-1]["uz_upper_mm"] = .0985
    assert not c.decide(rows)["uz_upper_mm"]["verified"]


def test_study_replay():
    record = json.loads(c.STEP.with_name("convergence_results.json").read_text())
    assert record["step_sha256"] == c.DIGEST
    assert tuple(row["size"] for row in record["rows"]) == c.SIZES
    for n, trace in enumerate(record["trace"], 3):
        assert c.decide(record["rows"][:n]) == trace
    first, last = record["trace"]
    assert first["uz_upper_mm"]["verified"] and not first["vm_mpa"]["verified"]
    assert last["uz_upper_mm"]["apparent_order"] > 4
    assert not any(last[k]["verified"] for k in c.LIMITS)
    assert not record["verified"]
