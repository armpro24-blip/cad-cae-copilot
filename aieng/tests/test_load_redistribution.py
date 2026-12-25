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
    assert "min_share_fraction" not in result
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


def bounded(share, ids=FINE):
    return review_load_envelope(PACKAGE, component="Uz", limit_mm=.120, run_ids=ids,
                                redistribute_force_n=[0, 0, -100], min_share_fraction=share)


@pytest.mark.parametrize("share, status, plus, minus", [
    (0, "fail", .130699, .126817),
    (.05, "fail", .124772278, .121013921),
    (.1, "pass", .118845778, .115210492),
])
def test_minimum_share(share, status, plus, minus):
    result = bounded(share)
    assert result["status"] == status
    assert result["min_share_fraction"] == share
    assert f"each face at least {share}" in result["scope"]
    expected = {"LOAD_001": plus, "LOAD_002": minus}
    assert sorted(e["loaded_nset"] for e in result["endpoints"]) == sorted(expected)
    for endpoint in result["endpoints"]:
        loaded = endpoint["loaded_nset"]
        assert endpoint["fractions_by_nset"] == {
            name: 1 - share if name == loaded else share for name in expected
        }
        assert endpoint["status"] == status
        for metric in ("sampled_max", "bernstein_upper_bound"):
            assert endpoint["governing"][metric] == pytest.approx(expected[loaded], abs=.0000005)


def test_equal_split():
    first, second = bounded(.5)["endpoints"]
    assert first["loaded_nset"] != second["loaded_nset"]
    assert first["fractions_by_nset"] == second["fractions_by_nset"] == {
        "LOAD_001": .5, "LOAD_002": .5
    }
    assert first["coefficients"] == second["coefficients"]


def test_minimum_share_with_missing_basis():
    result = bounded(.1, ["run_007", "run_999"])
    assert result["status"] == "insufficient_evidence"
    assert result["min_share_fraction"] == .1
    assert "each face at least 0.1" in result["scope"]


@pytest.mark.parametrize("share", [None, False, "0.1", -.001, .501, float("nan"), float("inf")])
def test_invalid_share(share):
    with pytest.raises(ValueError, match="min_share_fraction"):
        bounded(share)


def test_share_requires_redistribution():
    with pytest.raises(ValueError, match="redistribute_force_n"):
        review_load_envelope(PACKAGE, component="Uz", limit_mm=.120, run_ids=FINE,
                             min_share_fraction=0)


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
