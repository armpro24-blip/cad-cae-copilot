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
    return _check(deck, data)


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


_TET = """*NODE
1,0,0,0
2,1,0,0
3,0,1,0
4,0,0,1
*ELEMENT,TYPE=C3D4,ELSET=EALL
1,1,2,3,4
*MATERIAL, NAME=M
*ELASTIC
1000,0.3
*DENSITY
24
*SOLID SECTION, ELSET=EALL, MATERIAL=M
*NSET,NSET=BASE
1,2,3
*BOUNDARY
BASE,1,3,0
*EQUATION
2
4,1,1,4,3,1
*STEP
*STATIC
*DLOAD
EALL,GRAV,1,0,0,-1
*END STEP
"""


def _check(deck, values, **kwargs):
    return force_balance(deck, [{"field_name": "FORC", "components": ["F1", "F2", "F3"],
                                 "step": {"value": 1}, "node_data": values}], **kwargs)


@pytest.mark.parametrize("extra", ["", "*CLOAD\n1,2,3\n"])
def test_gravity_with_full_node_coverage_is_not_a_set_force(extra):
    deck = _TET.replace("*BOUNDARY", "*NSET,NSET=LOAD_ALL\n1,2,3,4\n*BOUNDARY")
    deck = deck.replace("*DLOAD", extra + "*DLOAD")
    values = {n: [0, 0, 0] for n in range(1, 5)}
    values[4][2] = -1  # Body load only; no reaction on the inclined restraint.
    result = _check(deck, values, load_set_names=["LOAD_ALL"])
    assert result["applied_n"] == pytest.approx([0, 3 if extra else 0, -4])
    assert "Gravity" in result.pop("load_sets_reason")
    assert result == _check(deck, values)


def test_gravity_and_sliding_share_a_loaded_node():
    # Unit simplex, mass 4. Each node carries -1 N. At the tip, Kxx:Kzz
    # = G:(lambda+2G) = 2:7, and ux=-uz, so Rx=Rz=2/9 N.
    values = {1: [1/9, 1/3, 5/9], 2: [-1/3, 0, 2/9], 3: [0, -1/3, 0], 4: [2/9, 0, -7/9]}
    result = _check(_TET, values)
    assert result["status"] == "balanced"
    assert result["supports_n"]["4"] == pytest.approx([2/9, 0, 2/9])
    assert result["applied_n"] == pytest.approx([0, 0, -4])
    # The deck names the restraint by a node set: the reaction goes under that name. A node of two sets gets both.
    for sets, name in (("*NSET,NSET=BC_002\n4\n", "BC_002"),
                       ("*NSET,NSET=BC_002\n4\n*NSET,NSET=BC_003\n3,4\n", "BC_002+BC_003")):
        named = _check(_TET.replace("*BOUNDARY", sets + "*BOUNDARY"), values)
        assert named["supports_n"].keys() == {"BASE", name}
        assert named["supports_n"][name] == pytest.approx([2/9, 0, 2/9])
    assert _check(_TET.replace("4,3,1", "4,3,-1"), values)["status"] == "unknown"
    values[4][0] = 0
    assert _check(_TET, values)["status"] != "balanced"
    del values[4]
    assert _check(_TET, values)["status"] == "unknown"


_QUADRATIC = _TET.replace("*ELEMENT,TYPE=C3D4", """5,.5,0,0
6,.5,.5,0
7,0,.5,0
8,0,0,.5
9,.5,0,.5
10,0,.5,.5
*ELEMENT,TYPE=C3D10""").replace("1,1,2,3,4", "1,1,2,3,4,5,6,7,8,9,10")


def test_quadratic_gravity_requires_consistent_corner_and_edge_forces():
    deck = _QUADRATIC.replace("1,2,3\n*BOUNDARY", "1,2,3,5,6,7\n*BOUNDARY").replace("24", "120")
    deck = deck.replace("*EQUATION\n2\n4,1,1,4,3,1\n", "")
    # 20 N at (1/4,1/4,1/4); shape integrals give +1 per corner,
    # -4 per edge. Superpose a statically equivalent base reaction.
    values = {n: [0, 0, 1 if n <= 4 else -4] for n in range(1, 11)}
    for n, reaction in enumerate((10, 5, 5), 1):
        values[n][2] += reaction
    result = _check(deck, values)
    assert result["status"] == "balanced"
    assert result["applied_moment_n_mm"] == pytest.approx([5/3, -5/3, 0])
    assert _check(deck.replace("MATERIAL=M", "MATERIAL=X"), values)["status"] == "unknown"
    values[2][2] -= 1
    values[3][2] += 1
    bad = _check(deck, values)
    assert bad["residual_n"] == pytest.approx(0, abs=1e-12)
    assert bad["status"] == "unbalanced"


def _vector_balance(rows):
    # Fully restrained, so zero net nodal forces balance even damaged blocks.
    deck = _QUADRATIC.split("*NSET")[0] + f"""*NSET,NSET=BASE
1,2,3,4,5,6,7,8,9,10
*NSET,NSET=LOAD_001
1,2,3,5,6,7
*NSET,NSET=LOAD_002
1,2,4,5,8,9
*BOUNDARY
BASE,1,3,0
*STEP
*STATIC
*CLOAD
{rows}
*END STEP
"""
    return _check(deck, {n: [0, 0, 0] for n in range(1, 11)},
                  load_set_names=["LOAD_001", "LOAD_002"])


_Y = "5,2,2\n6,2,2\n7,2,2\n"
_Z = "5,3,-4\n6,3,-4\n7,3,-4\n"
_OTHER = "5,3,-1\n8,3,-1\n9,3,-1"


def test_uniform_vector_blocks_on_adjacent_quadratic_faces():
    result = _vector_balance(_Y + _Z + _OTHER)
    assert result["status"] == "balanced"
    assert result["uniform_face_loads_n"] == {"LOAD_001": [0, 6, -12], "LOAD_002": [0, 0, -3]}
    assert "load_sets_n" not in result  # shared loaded edge


@pytest.mark.parametrize("rows", [
    _Y + "5,3,-4\n6,3,-5\n7,3,-3\n" + _OTHER,  # same total, unequal weights
    _Y + "5,3,-4\n6,3,-4\n" + _OTHER,
    _Y + _Z,
    _Y + _Y + _Z + _OTHER,
    _Z + _Y + _OTHER,
    _Y + "*CLOAD\n" + _Z + _OTHER,
])
def test_invalid_vector_blocks_withhold_uniform_evidence(rows):
    result = _vector_balance(rows)
    assert result["status"] == "balanced"
    assert "uniform_face_loads_n" not in result
