"""Local native-session contract; real GUI requires explicit opt-in."""

import asyncio
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from app import mcp_server
from app.freecad_desktop import Desktop, _digest
from app.cad_import import _read_freecad


def test_discovery(monkeypatch):
    def names():
        server = mcp_server._build_mcp_server()
        return {tool.name for tool in asyncio.run(server.list_tools())}

    monkeypatch.delenv("AIENG_FREECAD_DOCUMENT", raising=False)
    default = names()
    monkeypatch.setenv("AIENG_FREECAD_DOCUMENT", "unavailable.FCStd")
    assert names() - default == {"cad_document_dimension"}
    assert "cad_document_dimension" not in default


def test_session(tmp_path):
    source = tmp_path / "plate.FCStd"
    source.write_bytes(b"plate")
    session = Desktop(str(source))
    edit = dict(session=session.key, object="Stock", property="Pitch", mm=50)
    assert session(edit)["status"] == "error"
    session.process = SimpleNamespace(poll=lambda: None)
    session.folder = tmp_path
    session.copy = Path(shutil.copyfile(source, tmp_path / "input.FCStd"))
    session.revision = _digest(source)
    (tmp_path / "ready.json").write_text(json.dumps(dict(
        status="ready", dimensions=[dict(object="Stock", property="Pitch", mm=40)])))
    assert session({})["status"] == "ready"
    for patch in (dict(session="other"), dict(property="Code"), dict(path="other"),
                  dict(mm=True), dict(mm=float("nan")), dict(mm=-1)):
        assert session({**edit, **patch})["status"] == "error"
    row = {k: edit[k] for k in ("object", "property", "mm")}
    batch = dict(session=session.key, changes=[row])
    for invalid in ([], [row, row], [row, {**row, "property": "Constraints[1]"}],
                    [{**row, "script": "no"}], [row] * 13, None):
        assert session({**batch, "changes": invalid})["status"] == "error"
    assert session({**batch, **row})["status"] == "error"
    source.write_bytes(b"changed")
    assert "changed" in session(edit)["message"]
    assert not (tmp_path / "edit.json").exists()
    (tmp_path / "edit.json").write_text("{}")
    assert session(edit)["status"] == "error"
    (tmp_path / "done.json").write_text('{"status":"completed"}')
    (tmp_path / "revision.FCStd").write_bytes(b"revision")
    assert session({})["original_unchanged"] is False
    assert session(edit)["status"] == "error"


def test_batch_submits_one_request(tmp_path, monkeypatch):
    source = tmp_path / "input.FCStd"
    source.write_bytes(b"fixture")
    session = Desktop(str(source))
    session.folder = tmp_path
    session.copy = source
    session.revision = _digest(source)
    session.process = SimpleNamespace(poll=lambda: None)
    changes = [dict(object="Pad", property="Length", mm=5),
               dict(object="Sketch", property="Constraints[3]", mm=6.5)]

    def respond(name):
        if name == "ready.json":
            return dict(status="ready", dimensions=[{**c, "mm": 4} for c in changes])
        assert json.loads((tmp_path / "edit.json").read_text()) == {"changes": changes}
        return dict(status="completed", changes=changes)

    monkeypatch.setattr(session, "_wait", respond)
    request = dict(session=session.key, changes=changes)
    assert session(request)["changes"] == changes
    assert session(request)["status"] == "error"


@pytest.mark.skipif(not (os.getenv("TEST_FREECAD_GUI") and os.getenv("TEST_FREECAD_PLATE40")),
                    reason="requires isolated desktop FreeCAD and plate40 fixture")
def test_native_pitch(tmp_path, monkeypatch):
    exe = Path(os.environ["TEST_FREECAD_GUI"]).resolve(strict=True)
    monkeypatch.setenv("FREECAD_CMD", str(exe.with_name("FreeCADCmd" + exe.suffix)))
    source = tmp_path / "plate.FCStd"
    shutil.copyfile(os.environ["TEST_FREECAD_PLATE40"], source)
    session = Desktop(str(source))
    try:
        ready = session({})
        assert ready["status"] == "ready" and ready["gui"] is True, ready
        pitch = {"object": "Stock", "property": "Pitch", "mm": 40}
        assert pitch in ready["dimensions"]
        edit = {**pitch, "session": ready["session"], "mm": 44}
        result = session(edit)
        assert result["status"] == "completed" and result["mm"] == 44, result
        assert result["original_unchanged"] and Path(result["path"]).is_file()
        bodies = list(_read_freecad(Path(result["path"]), [], strict=True))
        assert [name for name, _ in bodies] == ["Final"]
        assert session.process.wait(timeout=45) == 0
        assert session({}) == result
        assert session(edit)["status"] == "error"
    finally:
        if session.process and session.process.poll() is None:
            (session.folder / "stop.json").touch()


@pytest.mark.parametrize("fixture", ["TEST_FREECAD_SK60", "TEST_FREECAD_STRAIGHT"])
def test_sheet_source(fixture, monkeypatch):
    """Opt in with trusted FreeCAD-library SKXX and Straight_brackets files."""
    if not os.getenv("TEST_FREECAD_GUI") or not os.getenv(fixture):
        pytest.skip("requires native GUI and local FreeCAD library sample")
    exe = Path(os.environ["TEST_FREECAD_GUI"]).resolve(strict=True)
    monkeypatch.setenv("FREECAD_CMD", str(exe.with_name("FreeCADCmd" + exe.suffix)))
    session = Desktop(os.environ[fixture])
    try:
        ready = session({})
        if fixture == "TEST_FREECAD_STRAIGHT":
            # FreeCAD 1.1.0 changes the stored 5.5 mm holes on recompute.
            assert ready["status"] == "error" and "volume" in ready["message"], ready
            assert not (session.folder / "revision.FCStd").exists()
            return
        rows = [r for r in ready["dimensions"] if r.get("kind") == "Spreadsheet"]
        target, = [r for r in rows if r["mm"] == 120]
        assert target["property"] == "cells.J15" and target["via"] == "J3"
        assert not any(r["property"] in ("cells.J3", "cells.J14") for r in rows)
        edit = dict(session=ready["session"], object=target["object"], mm=116)
        assert session(dict(edit, property="cells.J3"))["status"] == "error"
        result = session(dict(edit, property=target["property"]))
        assert result["status"] == "completed" and result["original_unchanged"], result
    finally:
        if session.process and session.process.poll() is None:
            (session.folder / "stop.json").touch()


@pytest.mark.skipif(not (os.getenv("TEST_FREECAD_GUI") and os.getenv("TEST_FREECAD_MOTOR_MOUNT")),
                    reason="requires isolated FreeCAD and the upstream NEMA17 mounting bracket")
def test_motor_pitch_and_clearance(monkeypatch):
    """Use the unmodified blacfangs/NEMA17_Mounting_Bracket fixture."""
    exe = Path(os.environ["TEST_FREECAD_GUI"]).resolve(strict=True)
    monkeypatch.setenv("FREECAD_CMD", str(exe.with_name("FreeCADCmd" + exe.suffix)))
    session = Desktop(os.environ["TEST_FREECAD_MOTOR_MOUNT"])
    try:
        ready = session({})
        rows = {r["name"]: r for r in ready["dimensions"] if r.get("kind") == "Spreadsheet"}
        assert rows["hole_pitch"]["mm"] == 31
        assert len(rows["hole_pitch"]["drives"]) == 8
        assert len(rows["hole_d"]["drives"]) == 4
        changes = [dict(object=rows[name]["object"], property=rows[name]["property"], mm=value)
                   for name, value in (("hole_pitch", 23), ("hole_d", 3))]
        result = session(dict(session=ready["session"], changes=changes))
        assert result["status"] == "completed" and result["original_unchanged"], result
        from build123d import Compound, GeomType

        (_, body), = _read_freecad(Path(result["path"]), [], strict=True)
        holes = [f for f in Compound(body).solids()[0].faces()
                 if f.geom_type == GeomType.CYLINDER and abs(f.radius - 1.5) < 1e-6]
        centers = [f.bounding_box().center() for f in holes]
        assert sorted((round(v.X, 5), round(v.Z, 5)) for v in centers) == [
            (-11.5, 18.5), (-11.5, 41.5), (11.5, 18.5), (11.5, 41.5)]
    finally:
        if session.process and session.process.poll() is None:
            (session.folder / "stop.json").touch()
