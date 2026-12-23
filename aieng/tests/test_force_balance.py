"""Static RF equilibrium on small, hand-checkable nodal load systems."""
import pytest

from aieng.simulation.force_balance import force_balance


def _balance(cards, reactions, offset=0):
    # Three fixed nodes centred at (offset, 0, 0); loaded end at x = offset + 10.
    deck = f"""*NODE
1,{offset},-1,0
2,{offset},1,0
3,{offset},0,0
4,{offset + 10},-1,0
5,{offset + 10},1,0
*NSET,NSET=BASE
1,2,3
*BOUNDARY
BASE,1,3,0
*STEP
*STATIC
{cards}
*END STEP
"""
    data = {n: [0, 0, 0] for n in range(1, 6)}
    data.update(reactions)
    field = {"field_name": "FORC", "components": ["F1", "F2", "F3"],
             "step": {"value": 1}, "node_data": data}
    return force_balance(deck, [field])


@pytest.mark.parametrize("factor, status", [(1.0001, "balanced"), (0.99, "unbalanced"), (0, "unbalanced")])
def test_torque_requires_an_opposing_couple(factor, status):
    # A pure 20 N mm couple, even with zero net force on both ends.
    result = _balance("*CLOAD\n4,3,-10\n5,3,10", {1: [0, 0, 10 * factor], 2: [0, 0, -10 * factor]})
    assert result["residual_n"] == 0
    assert result["applied_moment_n_mm"] == [20, 0, 0]
    assert result["reaction_moment_n_mm"] == pytest.approx([-20 * factor, 0, 0])
    assert result["status"] == status


@pytest.mark.parametrize("offset", [0, 1000000000])
def test_remote_force_needs_its_full_lever_arm(offset):
    # 10 N along Y at x=15: end force plus a 50 N mm couple at x=10.
    cards = "*CLOAD\n4,2,5\n5,2,5\n4,1,25\n5,1,-25"
    for couple, status in [(75, "balanced"), (50, "unbalanced")]:
        result = _balance(cards, {1: [-couple, 0, 0], 2: [couple, 0, 0], 3: [0, -10, 0]}, offset)
        assert result["moment_origin_mm"] == [offset, 0, 0]
        assert result["applied_moment_n_mm"] == [0, 0, 150]
        assert result["supports_n"]["BASE"] == [0, -10, 0]
        assert result["moment_residual_n_mm"] == 150 - 2 * couple
        assert result["status"] == status


def test_constrained_load_is_subtracted_before_summing_moments():
    result = _balance("*CLOAD\n1,3,10", {})
    assert result["reaction_moment_n_mm"] == [10, 0, 0]
    assert result["status"] == "balanced"


@pytest.mark.parametrize("cards, reason", [
    ("*DLOAD\nEALL,GRAV,9806.65,0,0,-1", "GRAV"),
    ("*EQUATION\n2\n4,1,1,5,1,-1", "*EQUATION"),
])
def test_unverified_contributions_withhold_balance(cards, reason):
    result = _balance("*CLOAD\n1,3,10\n" + cards, {})
    assert result["status"] == "unknown"
    assert reason in result["reason"]
