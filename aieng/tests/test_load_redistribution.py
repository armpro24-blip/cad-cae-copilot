from pathlib import Path

import pytest

from aieng.simulation.load_envelope import review_load_envelope

PACKAGE = (Path(__file__).resolve().parents[2] /
           "scripts/bench/agent_ab/transfer_fork/ribbed.aieng")
FINE = ["run_007", "run_008"]


def review(force, ids):
    return review_load_envelope(PACKAGE, component="Uz", limit_mm=.120,
                                run_ids=ids, redistribute_force_n=force)


# OFFSET.md: 3 mm mesh, +Y and -Y respectively. A corner attains each bound.
@pytest.mark.parametrize("load, status, plus, minus", [
    (90, "pass", .117629, .114136),
    (100, "fail", .130699, .126817),
])
def test_whole_load_on_either_tip(load, status, plus, minus):
    result = review([0, 0, -load], FINE)
    assert result["status"] == status
    expected = {"LOAD_001": plus, "LOAD_002": minus}
    assert sorted(e["loaded_nset"] for e in result["endpoints"]) == sorted(expected)
    for endpoint in result["endpoints"]:
        loaded = endpoint["loaded_nset"]
        assert endpoint["status"] == status
        assert sorted(f["nset"] for f in endpoint["faces"]) == sorted(expected)
        for face in endpoint["faces"]:
            assert 0 <= face["sampled_max"] <= face["bernstein_upper_bound"]
            assert face["bernstein_upper_bound"] <= expected[loaded] + .0000005
        peak = endpoint["governing"]
        assert peak["nset"] == loaded
        assert peak["sampled_max"] == pytest.approx(expected[loaded], abs=.0000005)
        assert peak["bernstein_upper_bound"] == pytest.approx(expected[loaded], abs=.0000005)
    governing = result["governing"]
    assert governing["loaded_nset"] == "LOAD_001"
    assert governing["sampled_max"] == pytest.approx(plus, abs=.0000005)
    assert governing["bernstein_upper_bound"] == pytest.approx(plus, abs=.0000005)


@pytest.mark.parametrize("force, ids", [
    ([0, 0, -90], ["run_005", "run_008"]),  # different meshes
    ([0, -90, 0], FINE),  # wrong axis
    ([0, 0, -90], ["run_007", "run_999"]),  # missing basis run
])
def test_unsupported_basis(force, ids):
    result = review(force, ids)
    assert result["status"] == "insufficient_evidence"
    assert result["reason"]


@pytest.mark.parametrize("force, ids", [
    ([0, 0, -90], None),
    ([0, 0, -90], FINE[:1]),
    ([0, 0, -90], FINE + ["run_005"]),
    ([0, 0, -90], ["run_007", "run_007"]),
    ([0, -90], FINE),
    ([0, 0, 0], FINE),
    ([0, 1, -90], FINE),
    ([0, 0, True], FINE),
    ([0, 0, "-90"], FINE),
    ([0, 0, float("inf")], FINE),
])
def test_invalid_redistribution_request(force, ids):
    with pytest.raises(ValueError):
        review(force, ids)
