"""Two STEP files in, a list of measured changes out."""
from __future__ import annotations

import base64

import numpy as np
import pytest
from fastapi.testclient import TestClient

b3d = pytest.importorskip("build123d")

from app import step_diff  # noqa: E402
from app.app_factory import create_app  # noqa: E402
from app.config import Settings  # noqa: E402

CORNERS = ((45, 25), (-45, 25), (45, -25), (-45, -25))
UP = (b3d.Align.CENTER, b3d.Align.CENTER, b3d.Align.MIN)
DOWN = (b3d.Align.CENTER, b3d.Align.CENTER, b3d.Align.MAX)


def _plate(length=120, holes=CORNERS, diameter=6.6, blind=5, rounding=4, rib=25, pocket=False):
    with b3d.BuildPart() as part:
        b3d.Box(length, 80, 8, align=UP)
        b3d.fillet(part.edges().filter_by(b3d.Axis.Z), rounding)
        with b3d.Locations(*((x, y, 0) for x, y in holes)):
            b3d.Cylinder(diameter / 2, 8, align=UP, mode=b3d.Mode.SUBTRACT)
        with b3d.Locations((0, 0, 8)):
            b3d.Box(60, 6, rib, align=UP)
        with b3d.Locations((0, 25, 8)):
            b3d.Cylinder(4, blind, align=DOWN, mode=b3d.Mode.SUBTRACT)
        if pocket:
            with b3d.Locations((0, -25, 8)):
                b3d.Box(30, 10, 2, align=DOWN, mode=b3d.Mode.SUBTRACT)
    return part.part


@pytest.fixture(scope="module")
def step(tmp_path_factory):
    folder, made = tmp_path_factory.mktemp("steps"), {}

    def write(name, build):
        if name not in made:
            made[name] = str(folder / f"{name}.step")
            b3d.export_step(build(), made[name])
        return made[name]

    write("old", _plate)
    return write


def _said(answer):
    assert answer["status"] == "completed", answer
    return [(c["kind"], c["values"], c["count"]) for c in answer["changes"]]


def _area(packed):
    t = np.frombuffer(base64.b64decode(packed), "<f4").reshape(-1, 3, 3)
    return np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2


@pytest.mark.parametrize("name, change, expected", [
    ("same", {}, []),
    ("wider", {"diameter": 6.62}, [("hole_size", [6.6, 6.62], 4)]),
    ("shifted", {"holes": (*CORNERS[:3], (-40, -25))}, [("hole_moved", [6.6, 5], 1)]),
    ("fewer", {"holes": CORNERS[:3]}, [("hole_removed", [6.6], 1)]),
    ("deeper", {"blind": 6.5}, [("hole_length", [8, 5, 6.5], 1)]),
    ("rounder", {"rounding": 6}, [("rounding_size", [4, 6], 4)]),
    ("longer", {"length": 130}, [("face_out", [5], 2)]),
    ("lower_rib", {"rib": 20}, [("face_in", [5], 1)]),
    ("pocket", {"pocket": True}, [("shape", [30, 10, 2], 1)]),
])
def test_an_edit_is_named_by_what_was_edited(step, name, change, expected):
    answer = step_diff.compare(step("old", _plate), step(name, lambda: _plate(**change)))
    assert _said(answer) == expected
    assert answer["placed"] is None and not answer["unexplained"] and answer["scale"] is None


def test_only_the_changed_part_of_a_surface_is_coloured(step):
    change, = step_diff.compare(step("old", _plate), step("longer", lambda: _plate(length=130)))["changes"]
    # At each end 5 mm more on all four long sides, and the end itself with its two roundings.
    ends = 2 * (5 * (80 + 80 + 8 + 8) + 72 * 8 + np.pi * 4 * 8)
    assert _area(change["new"]) == pytest.approx(ends, rel=0.03)


@pytest.mark.parametrize("name, place, turned", [
    ("elsewhere", lambda p: p.moved(b3d.Location((100, 20, -3))), False),
    ("y_up", lambda p: p.rotate(b3d.Axis.X, -90), True),
])
def test_a_part_in_another_place_is_brought_back_first(step, name, place, turned):
    answer = step_diff.compare(step("old", _plate), step(name, lambda: place(_plate(diameter=8))))
    assert _said(answer) == [("hole_size", [6.6, 8], 4)]
    assert answer["placed"]["turned"] is turned
    if not turned:
        assert answer["placed"]["shift_mm"] == [100, 20, -3]


def test_solids_of_an_assembly_are_followed(step):
    def assembly(x, *more):
        return b3d.Compound(children=[_plate(), b3d.Cylinder(3, 20).moved(b3d.Location((x, 25, 10))), *more])
    answer = step_diff.compare(step("two", lambda: assembly(45)),
                               step("three", lambda: assembly(-45, b3d.Box(5, 5, 5).moved(b3d.Location((0, 0, 60))))))
    assert _said(answer) == [("solid_moved", [90], 1), ("solid_added", [5, 5, 5], 1)]


def test_inches_read_as_millimetres_and_unrelated_parts_are_noticed(step):
    assert step_diff.compare(step("old", _plate), step("inch", lambda: b3d.scale(_plate(), 25.4)))["scale"] == pytest.approx(25.4)
    assert step_diff.compare(step("old", _plate), step("ball", lambda: b3d.Sphere(20)))["kept"] < 0.05


def test_the_route_compares_uploads_and_names_the_file_it_cannot_read(step, tmp_path):
    client = TestClient(create_app(Settings(platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
                                            aieng_root=tmp_path / "missing", sample_step=tmp_path / "missing.step")))

    def send(old, new):
        said = client.post("/api/comparisons", files={"old": old, "new": new})
        assert said.status_code == 200, said.text
        return said.json()

    good = open(step("old", _plate), "rb").read()
    wider = open(step("wider", lambda: _plate(diameter=6.62)), "rb").read()
    assert _said(send(("Träger 支架.STP", good), ("Träger 支架.STP", wider))) == [("hole_size", [6.6, 6.62], 4)]
    bad = send(("a.step", good), ("b.step", b"not a STEP file"))
    assert (bad["status"], bad["code"], bad["side"]) == ("error", "not_step", "new")
    assert send(("a.dwg", b"x"), ("b.step", good)) == {"status": "error", "side": "old", "code": "file_type"}
    b3d.export_brep(_plate(diameter=6.62), str(tmp_path / "wider.brep"))
    assert _said(send(("a.step", good), ("b.brep", (tmp_path / "wider.brep").read_bytes()))) == [("hole_size", [6.6, 6.62], 4)]
    assert not list(tmp_path.glob("data/projects/*"))
