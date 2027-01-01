import pytest

from app.point_op2 import read


DECK = b"""SOL 101
CEND
BEGIN BULK
GRID,2,,40.,0.,0.
GRID,1,,0.,0.,0.
ENDDATA
"""


@pytest.fixture(scope="module", autouse=True)
def optional_reader():
    pytest.importorskip("pyNastran")
    try:
        from pyNastran.op2.op2 import OP2
    except (ImportError, AttributeError) as exc:
        pytest.skip(f"Optional OP2 reader incompatible: {exc}")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    import numpy as np
    from pyNastran.op2.op2 import OP2
    from pyNastran.op2.tables.oug.oug_displacements import RealDisplacementArray

    model = OP2(debug=False, mode="msc")
    model.displacements[1] = RealDisplacementArray.add_static_case(
        "OUGV1",
        np.array([[1, 1], [2, 1]], dtype="int32"),
        np.array([[[0] * 6, [1, -2, 3, 4, 5, 6]]], dtype="float32"),
        1,
    )
    path = tmp_path_factory.mktemp("op2") / "test.op2"
    model.write_op2(str(path), nastran_format="msc")
    return path.read_bytes()


def test_static_translations_by_id(result, capsys):
    points = read(result, DECK, 1)
    assert set(points) == {1, 2}
    xyz, displacement = points[2]
    assert tuple(xyz) == (40, 0, 0)
    assert tuple(displacement) == (1, -2, 3)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("deck, case, reason", [
    (None, 1, "companion"),
    (DECK, 2, "subcase"),
    (DECK.replace(b"GRID,1", b"GRID,3"), 1, "match"),
    (DECK.replace(b"GRID,1,,", b"GRID,1,7,"), 1, "basic"),
    (DECK.replace(b"0.\nEND", b"0.,7\nEND"), 1, "basic"),
    (DECK.replace(b"ENDDATA", b"INCLUDE 'missing.bdf'\nENDDATA"), 1, "INCLUDE"),
])
def test_reject_unsupported(result, deck, case, reason):
    with pytest.raises(ValueError, match=reason):
        read(result, deck, case)


def test_bad_result():
    with pytest.raises(ValueError, match="OP2"):
        read(b"invalid", DECK, 1)


def test_bad_grid_does_not_print_to_protocol(result, capsys):
    with pytest.raises(ValueError, match="BDF"):
        read(result, DECK.replace(b"GRID,1", b"GRID,BAD"), 1)
    assert not capsys.readouterr().out
