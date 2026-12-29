"""With no mesh size given, the default scales with the part instead of a fixed 2.5 mm.

A fixed 2.5 mm on a real 315 mm STEP part (3.06e6 mm^3) meant about 1.2 million
quadratic tets and a 13.7 GB CalculiX run; on a 5 m assembly gmsh ran 16 minutes
and failed. Small parts keep 2.5 mm, so nothing that worked changes.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.simulation_runner import (
    AUTO_MESH_TARGET_ELEMENTS,
    DEFAULT_MESH_SIZE_MM,
    _TET_VOLUME_FACTOR,
    _auto_mesh_size_mm,
)


def _package(tmp_path: Path, volumes: list[float] | None) -> Path:
    path = tmp_path / "p.aieng"
    entities = [{"id": f"body_{i:03d}", "type": "solid", **({"volume": v} if v is not None else {})}
                for i, v in enumerate(volumes or [], start=1)]
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": entities}))
    return path


def test_a_large_part_gets_a_size_aimed_at_the_element_budget(tmp_path: Path) -> None:
    size, basis = _auto_mesh_size_mm(_package(tmp_path, [3.06e6]))
    expected = (3.06e6 / (_TET_VOLUME_FACTOR * AUTO_MESH_TARGET_ELEMENTS)) ** (1 / 3)
    assert size == pytest.approx(expected, rel=0.02) and size > DEFAULT_MESH_SIZE_MM
    assert "scaled to the part" in basis and "mesh_size_mm" in basis


def test_bodies_are_summed_so_an_assembly_is_sized_as_a_whole(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "split").mkdir()
    one, _ = _auto_mesh_size_mm(_package(tmp_path / "one", [2.0e6]))
    split, _ = _auto_mesh_size_mm(_package(tmp_path / "split", [1.0e6, 1.0e6]))
    assert split == pytest.approx(one)


def test_a_small_part_keeps_the_old_default(tmp_path: Path) -> None:
    """A 120 x 80 x 8 mm plate stays at 2.5 mm: its mesh is unchanged."""
    size, basis = _auto_mesh_size_mm(_package(tmp_path, [120 * 80 * 8.0]))
    assert size == DEFAULT_MESH_SIZE_MM and "default" in basis


def test_no_recorded_volume_falls_back_and_says_so(tmp_path: Path) -> None:
    size, basis = _auto_mesh_size_mm(_package(tmp_path, [None]))
    assert size == DEFAULT_MESH_SIZE_MM and "no solid volume" in basis


def test_a_mesh_that_could_not_finish_is_refused_before_gmsh(tmp_path: Path, monkeypatch) -> None:
    """A stand modelled 25.4 times too large, at 6 mm, sat in gmsh without an answer."""
    from app import simulation_runner as sr

    package = _package(tmp_path, [1.86e9])
    monkeypatch.setattr(sr, "_gmsh_available", lambda: True)
    monkeypatch.setattr(sr, "_mesh_with_gmsh", lambda *a, **k: pytest.fail("gmsh was started"))
    result = sr.generate_mesh_for_package(package, mesh_size_mm=6)
    assert (result["status"], result["code"]) == ("mesh_failed", "mesh_too_fine")
    suggested = float(result["message"].rsplit("such as ", 1)[1].rstrip("."))
    assert sr._too_fine_message(package, suggested) is None
    assert sr._too_fine_message(_package(tmp_path, [None]), 0.01) is None  # unknown volume: not judged


@pytest.mark.parametrize("given, stated", [(None, True), (6.0, False)])
def test_a_default_mesh_far_above_the_stated_count_says_its_real_count(tmp_path, monkeypatch, given, stated) -> None:
    """A housing was described as "about 60,000 elements" and got 161,005."""
    build123d = pytest.importorskip("build123d")
    pytest.importorskip("gmsh")
    from app import simulation_runner as sr

    step = tmp_path / "box.step"
    build123d.export_step(build123d.Box(30, 30, 30), str(step))
    package = _package(tmp_path, [27_000.0])
    with zipfile.ZipFile(package, "a") as zf:
        zf.write(step, "geometry/generated.step")
    monkeypatch.setattr(sr, "AUTO_MESH_TARGET_ELEMENTS", 100)

    result = sr.generate_mesh_for_package(package, mesh_size_mm=given)

    assert result["status"] == "success", result
    count = result["element_count"]
    assert count > 150
    with zipfile.ZipFile(package) as zf:
        basis = json.loads(zf.read("simulation/mesh/mesh_metadata.json"))["size_basis"]
    assert (f"The mesh has {count:,} elements" in basis) is stated
    if not stated:
        assert basis == "given"
