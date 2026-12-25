import json

import pytest

from aieng.simulation.static_mesh_summary import mesh_summary
from aieng.simulation.surface_loads import parse_mesh


_NODES = """*NODE
1,-1,2,0
2,1,2,0
3,-1,5,0
4,-1,2,4
"""
_LINEAR = _NODES + "*ELEMENT, TYPE=C3D4\n7,1,2,3,4\n"
_QUADRATIC = _NODES + """5,0,2,0
6,0,3.5,0
7,-1,3.5,0
8,-1,2,2
9,0,2,2
10,-1,3.5,2
*element,type=c3d10
7,1,2,3,4,5,
** continued
6,7,8,9,10
"""


def _summary(deck):
    nodes, elements, _ = parse_mesh(deck, strict_nsets=True)
    result = mesh_summary(deck, nodes, elements)
    json.dumps(result, allow_nan=False)
    return result


@pytest.mark.parametrize("deck", [_LINEAR, _QUADRATIC])
def test_tetrahedron_occupies_one_sixth_of_box(deck):
    result = _summary(deck)
    assert result["status"] == "computed"
    assert result["bounds_mm"] == {"min": [-1, 2, 0], "max": [1, 5, 4]}
    assert result["volume_mm3"] == pytest.approx(4)
    assert "warning" not in result


@pytest.mark.parametrize("scale", [0.001, 1, 1000])
@pytest.mark.parametrize("height, expected", [(0.00075, True), (0.0008, False)])
def test_mean_six_edge_threshold(scale, height, expected):
    # Fourth corner nearly coincides with the first. Mean edge ~1.373;
    # ratio ~9.66e-5 or ~1.03e-4 either side of the threshold.
    deck = (f"*NODE\n1,0,0,0\n2,{scale},0,0\n3,0,{2*scale},0\n4,0,0,{height*scale}\n"
            "*ELEMENT,TYPE=C3D4\n7,1,2,3,4\n")
    assert ("warning" in _summary(deck)) is expected


def test_flat_quadratic_corner_tets_use_corner_edges_only():
    deck = _QUADRATIC.replace("4,-1,2,4", "4,-1,2,0.0001")
    for node in ("8,-1,2", "9,0,2", "10,-1,3.5"):
        deck = deck.replace(node + ",2", node + ",0.00005")
    result = _summary(deck)
    assert result["warning"]["element_ids"] == [7]
    assert result["volume_mm3"] == pytest.approx(0.0001)


def test_degenerate_count_not_capped_with_ids():
    nodes = "".join(f"{i},-1,2,{i*1e-6}\n" for i in range(5, 16))
    cells = "".join(f"{i+10},1,2,3,{i}\n" for i in range(5, 16))
    result = _summary(_LINEAR + "*NODE\n" + nodes + "*ELEMENT,TYPE=C3D4\n" + cells)
    assert result["warning"]["count"] == 11
    assert result["warning"]["element_ids"] == list(range(15, 25))


@pytest.mark.parametrize("corner, warn", [
    ("1,5,0", True), ("-1,2,0", True), ("-1,2,-0.0001", True), ("-1,2,-4", False),
])
def test_nonpositive_volume_unknown(corner, warn):
    result = _summary(_LINEAR.replace("4,-1,2,4", f"4,{corner}"))
    assert result["status"] == "unknown"
    assert result["reason"]
    assert "volume_mm3" not in result and "bounds_mm" not in result
    assert ("warning" in result) is warn


def test_two_tetrahedra_sharing_a_base():
    result = _summary(_LINEAR + "*NODE\n5,-1,2,-2\n*ELEMENT,TYPE=C3D4\n8,1,3,2,5\n")
    assert result["volume_mm3"] == pytest.approx(6)
    assert result["bounds_mm"]["min"] == [-1, 2, -2]


@pytest.mark.parametrize("deck", [
    _NODES,
    _LINEAR + "*ELEMENT,TYPE=C3D8\n8,1,2,3,4,5,6,7,8\n",
    _LINEAR + "8,1,2,3\n",
    _LINEAR + "8,1,2,3,\n*STEP\n",
    _LINEAR + "8,1,2,3,",
    _LINEAR + "8,1,2,3,9",
    _LINEAR + "8,2,3,1,4",
    _LINEAR + "*NODE\n5,-1,2,-2\n*ELEMENT,TYPE=C3D4\n7,1,3,2,5",
    _LINEAR + "*NODE\n1,-1,2,0",
    _LINEAR.replace("4,-1,2,4", "4,-1,2,nan"),
    _QUADRATIC.replace("10,-1,3.5,2", "10,-1.01,3.5,2"),
])
def test_no_partial_geometry_evidence(deck):
    result = _summary(deck)
    assert result["status"] == "unknown"
    assert result["reason"]
    assert set(result) == {"status", "reason"}
