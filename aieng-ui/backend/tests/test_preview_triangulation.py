"""Delabella saves memory on crowded faces, but it can loop forever or drop faces on ordinary parts."""
import os

import pytest

from app import cad_generation
from app.providers.build123d_preview import select_triangulation

build123d = pytest.importorskip("build123d")


@pytest.mark.parametrize("holes, algorithm", [(100, "watson"), (101, "delabella")])
def test_only_a_crowded_face_uses_delabella(monkeypatch, holes, algorithm) -> None:
    monkeypatch.setenv("CSF_MeshAlgo", "unset")
    wires = [build123d.Wire.make_circle(1, build123d.Plane((x * 4, 0, 0))) for x in range(holes)]
    plate = build123d.Face.make_rect(4 * holes + 8, 8, build123d.Plane((2 * holes, 0, 0))).make_holes(wires)
    select_triangulation(plate)
    assert os.environ["CSF_MeshAlgo"] == algorithm


@pytest.mark.parametrize("holes, algorithm", [(1, "watson"), (101, "delabella")])
def test_the_build_runner_applies_the_same_rule(holes, algorithm) -> None:
    code = f"""
import build123d, os
from build123d import *
wires = [Wire.make_circle(1, Plane((x * 4, 0, 0))) for x in range({holes})]
face = Face.make_rect(4 * {holes} + 8, 8, Plane((2 * {holes}, 0, 0))).make_holes(wires)
result = Solid.extrude(face, Vector(0, 0, 1))
real = build123d.export_stl
def spy(*args, **kwargs):
    print("algorithm:", os.environ["CSF_MeshAlgo"])
    return real(*args, **kwargs)
build123d.export_stl = spy
"""
    printed: list[str] = []
    _step, stl, _glb, _topology, _meta = cad_generation._execute_build123d_code(code, stdout_sink=printed)
    assert f"algorithm: {algorithm}" in "".join(printed) and len(stl) > 84
