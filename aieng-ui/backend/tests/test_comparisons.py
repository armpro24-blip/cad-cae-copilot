"""Two STEP files in, a list of measured changes out."""
from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

b3d = pytest.importorskip("build123d")

from app import file_compare, step_diff  # noqa: E402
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


def test_the_part_that_moved_is_named_and_not_the_ones_that_stayed(step):
    """The moved part has most of the surfaces. The file was aligned on it, and the others were reported as moved."""
    def build(z):
        block = b3d.Pos(0, 0, -40) * b3d.Box(150, 100, 20)
        return b3d.Compound(children=[block, b3d.Pos(0, 0, z) * _plate()])

    answer = step_diff.compare(step("pair", lambda: build(0)), step("pair_moved", lambda: build(-12.5)))
    assert answer["placed"] is None and _said(answer) == [("solid_moved", [12.5], 1)]
    assert answer["changes"][0]["by"] == [0, 0, -12.5]
    # When everything moved, that is said with the distance, so nobody takes it for the move of one part.
    far = step("pair_far", lambda: b3d.Pos(0, 0, 30) * build(0))
    said = file_compare.tell_agent(Path(far).parent / "kept", {"old_path": step("pair", None), "new_path": far})
    assert said["same_shape"] and "lies 0, 0, 30 mm" in said["placed_first"]["meaning"]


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
    drawing = send(("a.dwg", b"x"), ("b.step", good))
    assert (drawing["status"], drawing["code"], drawing["side"]) == ("error", "file_type", "old") and "STEP" in drawing["message"]
    b3d.export_brep(_plate(diameter=6.62), str(tmp_path / "wider.brep"))
    assert _said(send(("a.step", good), ("b.brep", (tmp_path / "wider.brep").read_bytes()))) == [("hole_size", [6.6, 6.62], 4)]
    assert not list(tmp_path.glob("data/projects/*"))


def test_an_agent_gets_words_and_the_page_gets_the_same_comparison_with_its_colours(step, tmp_path):
    client = TestClient(create_app(Settings(platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
                                            aieng_root=tmp_path / "missing", sample_step=tmp_path / "missing.step")))

    def ask(old, new):
        said = client.post("/api/agent/invoke-tool", json={"tool": "aieng.compare_files", "input": {"old_path": old, "new_path": new}})
        assert said.status_code == 200, said.text
        return said.json()

    said = ask(step("old", _plate), step("wider_longer", lambda: _plate(diameter=8, length=130)))
    said = said.get("result", said)
    where = {change["what"]: change["box_mm"] for change in said["changes"]}
    assert where["4 × Hole Ø 6.6 → 8 mm"] == [pytest.approx([-49, -29, 0], abs=0.02), pytest.approx([49, 29, 8], abs=0.02)]
    assert where["2 × Flat face 5 mm further out"][1][0] == 65
    assert said["overall"][0] == "Size 120 × 80 × 33 → 130 × 80 × 33 mm" and said["overall"][1].startswith("Volume +")
    assert not said["same_shape"] and not said["cautions"]
    assert len(str(said)) < 2000  # no triangles

    shown = client.get(f"/api/comparisons/{said['comparison']}")
    assert shown.status_code == 200 and shown.json()["names"] == ["old.step", "wider_longer.step"]
    assert _area(shown.json()["changes"][0]["new"]) > 0
    assert client.get("/api/comparisons/" + "0" * 32).status_code == 404
    assert not list(tmp_path.glob("data/projects/*"))

    gone = ask(step("old", _plate), str(tmp_path / "gone.step"))
    gone = gone.get("result", gone)
    assert (gone["code"], gone["side"]) == ("file_not_found", "new")


@pytest.mark.parametrize("kind, values, text", [
    ("hole_length", [8, 5, 6.5], "Hole Ø 8: depth 5 → 6.5 mm"),
    ("solid_added", [1234.5, 20.04, 5], "New solid, 1,230 × 20 × 5 mm"),
    ("shape", [30, 10, 2], "Area reshaped, 30 × 10 × 2 mm"),
    ("rounding_size", [0.0004, 100000], "Rounding R 0.0004 → 100,000 mm"),
])
def test_a_change_is_worded_like_a_drawing(kind, values, text):
    assert file_compare.sentence(kind, values) == text


def test_every_kind_of_change_has_words():
    import re
    from pathlib import Path

    source = Path(step_diff.__file__).read_text(encoding="utf-8")
    named = set(re.findall(r'"((?:hole|pin|solid|face|rounding)_[a-z]+)"', source))
    round_ones = {f"{a}_{b}" for a in ("hole", "pin") for b in ("size", "length", "moved", "added", "removed")}
    for kind in named | round_ones | {"shape"}:
        assert file_compare.sentence(kind, [1, 2, 3])


def test_doubtful_comparisons_carry_a_caution(step):
    from pathlib import Path

    old = Path(step("old", _plate))
    inch = file_compare.compare_files(old, Path(step("inch", lambda: b3d.scale(_plate(), 25.4))))
    assert "25.4 times" in inch["cautions"][0]
    other = file_compare.compare_files(old, Path(step("ball", lambda: b3d.Sphere(20))))
    assert "almost no surface in common" in other["cautions"][0]


def test_a_move_says_which_way_unless_the_moves_differ(step):
    one = file_compare.compare_files(Path(step("old", _plate)), Path(step("shifted_x", lambda: _plate(holes=(*CORNERS[:3], (-40, -25))))))
    assert one["changes"][0]["by"] == [5, 0, 0]
    apart = file_compare.compare_files(
        Path(step("old", _plate)), Path(step("apart", lambda: _plate(holes=((40, 25), (-40, 25), *CORNERS[2:])))))
    assert [(c["kind"], c["count"], "by" in c) for c in apart["changes"]] == [("hole_moved", 2, False)]


def test_the_list_is_saved_as_a_page_and_never_over_a_file(step, tmp_path):
    new = step("fractional_shift", lambda: _plate(holes=(*CORNERS[:3], (-44.75, -25))))
    wanted = tmp_path / "for the customer" / "changes.html"
    ask = {"old_path": step("old", _plate), "new_path": new, "output_path": str(wanted)}
    first = file_compare.tell_agent(tmp_path / "store", ask)
    assert first["user_files"] == [str(wanted)]
    page = wanted.read_text(encoding="utf-8")
    assert "Hole Ø 6.6 moved by 0.25 mm" in page and "<td>0.25, 0, 0</td>" in page

    wanted.write_text("mine", encoding="utf-8")
    second = file_compare.tell_agent(tmp_path / "store", ask)
    assert wanted.read_text(encoding="utf-8") == "mine"
    assert second["user_files"] == [str(wanted.with_name("changes-2.html"))]

    for path in ("changes.html", str(tmp_path / "changes.docx"), "\\\\server\\share\\changes.pdf"):
        assert file_compare.tell_agent(tmp_path / "store", {**ask, "output_path": path})["code"] == "invalid_output_path"


def test_local_step_handoff(step, tmp_path, capsys, monkeypatch):
    import json
    from app.mcp_server import main

    monkeypatch.delenv("AIENG_MCP_BLOCK_APPROVAL_TOOLS", raising=False)
    new = step("new & revised", lambda: _plate(diameter=7))
    output = tmp_path / "review.html"
    output.write_text("existing", encoding="utf-8")
    args = ["--review-step", step("old", _plate), new, str(output)]
    assert main(args) == 0
    answer = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert output.read_text(encoding="utf-8") == "existing"
    page = Path(answer["user_files"][0]).read_text(encoding="utf-8")
    assert "new &amp; revised" in page and "6.6" in page and "7 mm" in page
    assert "Fit not fully verified" in page and "Static interference" in page
    assert "<b>Revision</b>new &amp; revised" in page and "<b>Units</b>mm" in page
    assert answer["recommendation"] in page
    assert str(tmp_path) not in page
    with pytest.raises(SystemExit):
        main(["--approval-mode", "block", *args])
    assert main(["--review-step", args[1], args[2], str(tmp_path / "wrong.step")]) == 1
    assert not (tmp_path / "wrong.step").exists()


def test_handoff_does_not_clear_unresolved_pairs():
    uncertain = dict(pairs=1, clear=0, overlaps=[], unknown=1, notes=["1 / 2 unresolved"])
    blocked = dict(pairs=1, clear=0, overlaps=[dict(pair="1 / 2", volume_mm3=0.25)], unknown=0, notes=[])
    page = file_compare._fit_section(dict(old={"name": "a"}, new={"name": "b"},
                                         fit={"old": uncertain, "new": blocked}, recommendation="Hold"))
    assert "1 / 2 unresolved" in page and "0.25 mm³ overlap" in page
