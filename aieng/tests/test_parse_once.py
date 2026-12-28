"""Identical mesh and result text is parsed once per analysis, never across analyses."""
from __future__ import annotations

import pytest

from aieng.simulation import frd_result_extractor, static_mesh_summary, surface_loads
from aieng.simulation.field_region_extractor import _extract_node_coords_from_frd
from aieng.simulation.frd_result_extractor import _parse_frd_text
from aieng.simulation.parse_once import reuse_parsed_files
from aieng.simulation.surface_loads import parse_mesh

MESH = "*NODE\n" + "".join(f"{n}, {n}.0, 0.0, 0.0\n" for n in range(1, 5)) + (
    "*ELEMENT, TYPE=C3D4, ELSET=EALL\n1, 1, 2, 3, 4\n*NSET, NSET=FIX\n1, 2\n")
BAD_SET = MESH + "*NSET, NSET=LOAD, GENERATE\n1\n"
FRD = (
    "    1C\n  100CL  101 1.000000000           2                     0    1           1\n"
    " -4  DISP        4    1\n -5  D1          1    2    1    0\n -5  D2          1    2    2    0\n"
    " -5  D3          1    2    3    0\n -5  ALL         1    2    0    0    1ALL\n"
    " -1         1 1.00000E+00 2.00000E+00 3.00000E+00\n"
    " -1         2 4.00000E+00             6.00000E+00\n -3\n")


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The texts that were really parsed."""
    texts: list[str] = []
    for module, name in ((surface_loads, "_parse_mesh"), (frd_result_extractor, "_read_datasets")):
        def spy(text, _parse=getattr(module, name), **options):
            texts.append(text)
            return _parse(text, **options)
        monkeypatch.setattr(module, name, spy)
    return texts


def test_identical_text_is_parsed_once_until_the_analysis_ends(parsed: list[str]) -> None:
    fresh = parse_mesh(MESH), _parse_frd_text(FRD)
    parsed.clear()
    with reuse_parsed_files():
        for _ in range(3):
            assert (parse_mesh(MESH), _parse_frd_text(FRD)) == fresh
        assert parsed == [MESH, FRD]
        parse_mesh(MESH.replace("4.0", "5.0"))
        assert len(parsed) == 3
    parse_mesh(MESH)
    assert len(parsed) == 4


def test_a_caller_cannot_change_what_the_next_one_reads() -> None:
    with reuse_parsed_files():
        nodes, elements, sets = parse_mesh(MESH)
        datasets = _parse_frd_text(FRD)
        nodes.clear(), elements.clear(), sets["FIX"].clear(), sets.pop("FIX")
        datasets[0]["node_data"].clear(), datasets.clear()
        nodes, elements, sets = parse_mesh(MESH)
        assert (len(nodes), len(elements), sets) == (4, 1, {"FIX": [1, 2]})
        assert len(_parse_frd_text(FRD)[0]["node_data"]) == 2


def test_changed_coordinates_do_not_reach_the_next_reader(tmp_path) -> None:
    frd = tmp_path / "result.frd"
    frd.write_text("    2C                             2\n -1         1 1.00000E+00 2.00000E+00 3.00000E+00\n"
                   " -1         2 4.00000E+00 5.00000E+00 6.00000E+00\n -3\n")
    with reuse_parsed_files():
        _extract_node_coords_from_frd(frd).clear()
        assert _extract_node_coords_from_frd(frd) == {1: (1.0, 2.0, 3.0), 2: (4.0, 5.0, 6.0)}


@pytest.mark.parametrize("nodes, elements", [(3, 1), (5, 1), (4, 0), (4, 2)])
def test_a_counted_mesh_is_still_checked_against_each_caller(nodes: int, elements: int) -> None:
    with reuse_parsed_files():
        static_mesh_summary._check_coverage(MESH, 4, 1)
        with pytest.raises(ValueError, match="Incomplete mesh or duplicate nodes"):
            static_mesh_summary._check_coverage(MESH, nodes, elements)


def test_strict_reading_still_refuses_a_malformed_set() -> None:
    with reuse_parsed_files():
        assert parse_mesh(BAD_SET)[2] == {"FIX": [1, 2], "LOAD": [1]}
        with pytest.raises(ValueError, match="invalid generated NSET"):
            parse_mesh(BAD_SET, strict_nsets=True)


def test_missing_result_columns_stay_missing() -> None:
    values = _parse_frd_text(FRD)[0]["node_data"]
    assert values == {1: [1.0, 2.0, 3.0, None], 2: [4.0, None, 6.0, None]}
