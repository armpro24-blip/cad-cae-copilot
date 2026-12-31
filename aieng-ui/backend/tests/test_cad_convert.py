"""Native CAD parts to STEP. The reader itself is cadmpeg, so the tests that need it run where AIENG_CADMPEG_CMD is set."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

b3d = pytest.importorskip("build123d")

from app import cad_convert, step_check  # noqa: E402
from app.analysis_convert import convert_file  # noqa: E402

CHECKER = Path(step_check.__file__)


def _check(folder: Path, shape, dump: dict | None = None) -> dict:
    """Run the checker as the converter does: in its own process."""
    b3d.export_step(shape, folder / "in.step")
    call = [sys.executable, "-I", str(CHECKER), str(folder / "in.step"), str(folder / "out.step")]
    if dump is not None:
        (folder / "dump.json").write_text(json.dumps(dump))
        call.append(str(folder / "dump.json"))
    ran = subprocess.run(call, capture_output=True, text=True, timeout=120)
    return json.loads(ran.stdout.strip().splitlines()[-1])


def _drawn(shape) -> dict:
    points, triangles = shape.tessellate(0.1)
    vertices = [dict(zip("xyz", tuple(p))) for p in points]
    return {"model": {"tessellations": [{"mesh": {"kind": "list", "vertices": vertices, "triangles": triangles}}]}}


def _box(x: float, *size: float):
    return b3d.Pos(x, 0, 0) * b3d.Box(*size, align=(b3d.Align.MIN,) * 3)


def test_a_good_part_is_measured(tmp_path):
    found = _check(tmp_path, _box(0, 40, 20, 10) - b3d.Pos(20, 10, 5) * b3d.Cylinder(4, 10))
    assert found["problems"] == [] and found["solids"] == 1 and found["faces"] == 7 and not found["repaired"]
    assert found["size_mm"] == [40, 20, 10]
    assert found["volume_mm3"] == pytest.approx(8000 - 3.14159265 * 16 * 10, rel=2e-3)


def test_neighbours_that_touch_overlap_or_almost_touch_are_told_apart(tmp_path):
    parts = [_box(0, 10, 10, 10), _box(10, 10, 10, 10), _box(20.05, 10, 10, 10), _box(29, 10, 10, 10), _box(80, 10, 10, 10)]
    near = _check(tmp_path, b3d.Compound(children=parts))["neighbours"]
    assert near["touching"] == 1 and near["pairs_not_examined"] == 0
    assert [(g["solids"], g["gap_mm"]) for g in near["gaps"]] == [([2, 3], 0.05)]
    assert [(o["solids"], o["volume_mm3"]) for o in near["overlaps"]] == [([3, 4], pytest.approx(105))]


def test_loose_faces_that_close_are_joined_and_an_open_box_is_refused(tmp_path):
    faces = _box(0, 30, 20, 10).faces()
    joined = _check(tmp_path, b3d.Compound(children=list(faces)))
    assert joined["problems"] == [] and joined["repaired"] and joined["volume_mm3"] == pytest.approx(6000)
    assert b3d.import_step(tmp_path / "out.step").solids()[0].volume == pytest.approx(6000)
    assert _check(tmp_path, b3d.Compound(children=list(faces[1:])))["problems"] == ["The file holds no closed solid."]


def test_the_shape_stored_by_the_cad_program_shows_a_missing_and_an_added_feature(tmp_path):
    plain = _box(0, 60, 40, 10)
    boss = plain + b3d.Pos(30, 20, 12) * b3d.Cylinder(5, 4)
    assert _check(tmp_path, boss, _drawn(boss))["problems"] == []
    for solid, drawn in ((plain, boss), (boss, plain)):
        assert "differs by 4 mm" in _check(tmp_path, solid, _drawn(drawn))["problems"][0]


@pytest.mark.parametrize("name", ["part.sldprt", "part.PRT.5"])
def test_without_cadmpeg_the_user_is_told_what_to_install(tmp_path, monkeypatch, name):
    monkeypatch.delenv("AIENG_CADMPEG_CMD", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(cad_convert, "_programs", lambda: tmp_path / "none")
    (tmp_path / name).write_bytes(b"x")
    said = convert_file({"source_path": str(tmp_path / name), "target": "step"})
    assert said["code"] == "cadmpeg_missing" and "Ask the user" in said["message"]
    assert [p.name for p in tmp_path.iterdir()] == [name]


def test_cadmpeg_is_found_where_the_user_unpacked_it(tmp_path, monkeypatch):
    monkeypatch.delenv("AIENG_CADMPEG_CMD", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(cad_convert, "_programs", lambda: tmp_path)
    program = tmp_path / "cadmpeg-1" / ("cadmpeg.exe" if os.name == "nt" else "cadmpeg")
    program.parent.mkdir()
    program.write_bytes(b"x")
    program.chmod(0o755)
    assert cad_convert._command() == str(program)


def test_an_assembly_is_refused(tmp_path):
    (tmp_path / "all.sldasm").write_bytes(b"x")
    assert convert_file({"source_path": str(tmp_path / "all.sldasm"), "target": "step"})["code"] == "bad_input"


# ── With the real reader ────────────────────────────────────────────────────

def _freecad(path: Path, shape) -> Path:
    """A FreeCAD document with one shape, written by hand."""
    b3d.export_brep(shape, path.with_suffix(".brp"))
    document = """<?xml version='1.0' encoding='utf-8'?>
<Document SchemaVersion="4" ProgramVersion="0.21" FileVersion="1">
<Properties Count="0"></Properties>
<Objects Count="1"><Object type="Part::Feature" name="Body" id="1"/></Objects>
<ObjectData Count="1"><Object name="Body"><Properties Count="1">
<Property name="Shape" type="Part::PropertyPartShape"><Part file="PartShape.brp"/></Property>
</Properties></Object></ObjectData>
</Document>
"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Document.xml", document)
        archive.write(path.with_suffix(".brp"), "PartShape.brp")
    path.with_suffix(".brp").unlink()
    return path


@pytest.fixture()
def cadmpeg():
    import os

    if not os.environ.get("AIENG_CADMPEG_CMD"):
        pytest.skip("Set AIENG_CADMPEG_CMD to a cadmpeg executable")


def test_a_native_part_becomes_a_checked_step_file(tmp_path, cadmpeg):
    solid = _box(0, 40, 20, 10) - b3d.Pos(20, 10, 5) * b3d.Cylinder(4, 10)
    source = _freecad(tmp_path / "plate 2.5.FCStd", solid)
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["status"] == "completed", said
    folder = tmp_path / "plate 2.5-for-step"
    assert Path(said["path"]) == folder and said["files"] == ["plate 2.5.step", "README.md"]
    assert b3d.import_step(folder / "plate 2.5.step").volume == pytest.approx(solid.volume)
    assert "| Size (mm) | 40 x 20 x 10 |" in (folder / "README.md").read_text(encoding="utf-8")
    assert any("no stored shape" in w for w in said["warnings"])


def test_a_part_that_does_not_close_is_not_delivered(tmp_path, cadmpeg):
    source = _freecad(tmp_path / "open.FCStd", b3d.Shell(list(_box(0, 30, 20, 10).faces()[1:])))
    said = convert_file({"source_path": str(source), "target": "step"})
    assert said["code"] in ("not_usable", "not_converted")
    assert [p.name for p in tmp_path.iterdir()] == ["open.FCStd"]
