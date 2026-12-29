"""A constant is reported as local, shared or unbound by the parts its value reaches."""
import pytest

from app.part_constants import constants_by_part

_TAIL = "\np.label = 'plate'\nr = Box(5, 6, 7)\nr.label = 'rib'\nresult = Compound(children=[p, r])\n"


@pytest.mark.parametrize("plate", [
    "p = Box(9, 9, 9)\np -= Cylinder(D, 9)",
    "p = Box(9, 9, 9)\nfor x in (1, 2): p -= Pos(x, 0, 0) * Cylinder(D, 9)",
    "p = Box(9, 9, 9)\nfor i in range(D):\n    p -= Pos(i, 0, 0) * Cylinder(1, 9)",
    "p = (\n    Box(9, 9, 9)\n    - Cylinder(D, 9)\n)",
    "hole = Cylinder(D, 9)\np = Box(9, 9, 9) - hole",
    "RADIUS = D / 2\np = Cylinder(RADIUS, 9)",
    "holes = []\nholes.append(Cylinder(D, 9))\np = Box(9, 9, 9) - holes",
    "def drill():\n    return Cylinder(D, 9)\np = Box(9, 9, 9) - drill()",
    "with BuildPart() as bp:\n    Box(9, 9, 9)\n    Hole(D)\np = bp.part",
])
def test_a_constant_of_one_part_binds_to_it(plate: str) -> None:
    assert constants_by_part("D = 2\n" + plate + _TAIL, ["D"]) == {"D": {"plate"}}


@pytest.mark.parametrize("source", [
    "p = Box(9, 9, T)\np.label = 'plate'\nr = Box(5, 6, 7)\nr = r.moved(Pos(0, 0, T))\nr.label = 'rib'",
    "p = Box(9, 9, T)\np.label = 'plate'\nr = Box(5, 6, 7)\nr -= Box(1, 1, T)\nr.label = 'rib'",
    "cut = Box(1, 1, T)\np = Box(9, 9, 9) - cut\np.label = 'plate'\nr = Box(5, 6, 7) - cut\nr.label = 'rib'",
    "p = Box(9, 9, T)\np.label = 'plate'\nr = Box(5, 6, 7)\nr.label = 'rib'\nr.position = (0, 0, T)",
    "result = Compound(children=[boss(T, 9, label='plate'), boss(5, T, label='rib')])",
])
def test_a_constant_of_two_parts_is_shared(source: str) -> None:
    assert constants_by_part("T = 2\n" + source, ["T"]) == {"T": {"plate", "rib"}}


@pytest.mark.parametrize("source", [
    "b = Box(A, 1, 1)\nb.label = 'plate'\nparts = [b]\nb = Box(B, 1, 1)\nb.label = 'rib'",
    "with BuildPart() as bp:\n    Box(A, 1, 1)\np = bp.part\np.label = 'plate'\n"
    "with BuildPart() as bp:\n    Box(B, 1, 1)\nr = bp.part\nr.label = 'rib'",
])
def test_a_reused_variable_does_not_mix_two_parts(source: str) -> None:
    assert constants_by_part("A = 1\nB = 2\n" + source, ["A", "B"]) == {"A": {"plate"}, "B": {"rib"}}


def test_an_unreadable_or_unlabelled_script_binds_nothing() -> None:
    assert constants_by_part("A = 1\nb = Box(A, 1, 1)", ["A"]) == {}
    assert constants_by_part("A = = 1", ["A"]) == {}
