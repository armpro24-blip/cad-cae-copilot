"""The report's stress picture: the run's own von Mises, on the mesh that run solved."""
from __future__ import annotations

import base64
import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("matplotlib")

from _api_support import _make_test_frd_with_coords  # noqa: E402
from app.result_figure import _deck_mesh, render_von_mises_figure  # noqa: E402

_COORDS = {1: (0.0, 0.0, 0.0), 2: (10.0, 0.0, 0.0), 3: (0.0, 10.0, 0.0), 4: (0.0, 0.0, 10.0)}
_DECK = "\n".join([
    "*HEADING", "*NODE",
    *(f"{n}, {x}, {y}, {z}" for n, (x, y, z) in _COORDS.items()),
    "*ELEMENT, TYPE=C3D4, ELSET=EALL", "1, 1, 2, 3, 4",
    "*STEP", "*STATIC", "*END STEP",
])


def _package(path: Path, stresses: dict[int, list[float]], *, metrics_run: str = "run_001") -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("simulation/runs/run_001/solver_input.inp", _DECK)
        zf.writestr("simulation/runs/run_001/outputs/result.frd",
                    _make_test_frd_with_coords(_COORDS, stress_nodes=stresses))
        zf.writestr("results/computed_metrics.json", json.dumps({"metrics_source": {"run_id": metrics_run}}))
    return path


def test_the_figure_reports_the_runs_peak_von_mises(tmp_path: Path) -> None:
    """Uniaxial 100 MPa at node 4 is von Mises 100; uniaxial 10 MPa at node 1 is the minimum."""
    stresses = {1: [10.0, 0, 0, 0, 0, 0], 2: [0, 0, 0, 30.0, 0, 0],
                3: [20.0, 0, 0, 0, 0, 0], 4: [100.0, 0, 0, 0, 0, 0]}
    out = render_von_mises_figure(_package(tmp_path / "p.aieng", stresses))
    assert out["run_id"] == "run_001"
    assert out["peak_mpa"] == pytest.approx(100.0)
    assert out["peak_xyz"] == [0.0, 0.0, 10.0]
    assert out["min_mpa"] == pytest.approx(10.0)
    # A single tetrahedron has four outer faces; the camera sees some, never all.
    assert 1 <= out["surface_triangles"] <= 3
    assert base64.b64decode(out["png_base64"]).startswith(b"\x89PNG")


def test_no_figure_without_a_solved_run(tmp_path: Path) -> None:
    path = tmp_path / "empty.aieng"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", "{}")
    assert render_von_mises_figure(path) is None


def test_a_wrapped_c3d10_record_keeps_its_corner_nodes() -> None:
    """A quadratic element record may wrap; its corners are the first four nodes, not a split."""
    deck = "\n".join(["*NODE", "1,0,0,0", "*ELEMENT, TYPE=C3D10, ELSET=EALL",
                      "7, 1, 2, 3, 4, 5, 6, 7,", "8, 9, 10"])
    _nodes, tets = _deck_mesh(deck)
    assert tets == [(1, 2, 3, 4)]


def test_the_report_section_embeds_the_picture_and_says_what_it_shows(tmp_path: Path) -> None:
    from app.engineering_report import _stress_figure, _stress_figure_html

    stresses = {n: [float(10 * n), 0, 0, 0, 0, 0] for n in _COORDS}
    figure = _stress_figure(_package(tmp_path / "p.aieng", stresses))
    html = _stress_figure_html(figure)
    assert figure["data_uri"].startswith("data:image/png;base64,") and figure["data_uri"] in html
    assert "run_001" in html and "highest value" in html
    assert "No solved stress field" in _stress_figure_html(None)


def test_a_peak_behind_the_part_is_not_called_visible() -> None:
    """A triangle between the point and the camera hides it; the same triangle behind the point does not."""
    import numpy as np

    from app.result_figure import _in_sight

    wall = np.array([[[-9.0, 1.0, -9.0], [9.0, 1.0, -9.0], [0.0, 1.0, 9.0]]])
    assert not _in_sight((0.0, 0.0, 0.0), wall, (0.0, 90.0))  # camera on the +Y side
    assert _in_sight((0.0, 0.0, 0.0), wall, (0.0, -90.0))


def test_the_setup_picture_needs_the_runs_own_record_of_its_faces(tmp_path: Path) -> None:
    from app.result_figure import _node_sets, render_setup_figure

    path = _package(tmp_path / "p.aieng", {n: [1.0, 0, 0, 0, 0, 0] for n in _COORDS})
    assert render_setup_figure(path) is None
    deck = _DECK.replace("*STEP", "*NSET, NSET=Held\n1, 2,\n3\n*NSET, NSET=LOADED\n2, 3, 4\n*STEP")
    assert _node_sets(deck, {"HELD"}) == {"HELD": {1, 2, 3}}
    with zipfile.ZipFile(tmp_path / "q.aieng", "w") as zf:
        with zipfile.ZipFile(path) as old:
            zf.writestr("simulation/runs/run_001/outputs/result.frd", old.read("simulation/runs/run_001/outputs/result.frd"))
        zf.writestr("simulation/runs/run_001/solver_input.inp", deck)
        zf.writestr("simulation/runs/run_001/deck_provenance.json", json.dumps({
            "restraint_dofs": {"bc_001": [1, 3]}, "setup_nsets": {"HELD": ["bc_001"], "LOADED": ["load_001"]}}))
    assert base64.b64decode(render_setup_figure(tmp_path / "q.aieng")["png_base64"]).startswith(b"\x89PNG")


def test_a_sliding_support_counts_as_held() -> None:
    """It is written node by node, and its face was coloured as loaded."""
    from app.result_figure import _held_one_by_one

    deck = "*BOUNDARY\nBASE, 1, 3, 0\n** note\n7, 3, 3, 0\n*EQUATION\n2\n8, 1, 1, 8, 3, 1\n*STEP\n*CLOAD\n9, 3, -5\n"
    assert _held_one_by_one(deck) == {7, 8}
