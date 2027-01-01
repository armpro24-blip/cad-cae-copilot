"""Delivery tests at the STEP checker subprocess boundary."""
import csv
import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from app import cad_convert
from app.analysis_convert import convert_file


@pytest.fixture
def assembly(tmp_path, monkeypatch):
    source = tmp_path / "set.STP"
    source.write_bytes(b"assembly")
    receipt = {"parts": [{"id": "P001", "file": "P001.step", "name": " =SUM(1,2)", "quantity": 2}],
               "placements": [{"part": "P001", "path": ["root", f"pin[{i}]"],
                               "matrix": [[1, 0, 0, i * 50], [0, 1, 0, 0], [0, 0, 1, 0]]} for i in range(2)],
               "warnings": ["Verify pin direction."]}
    files = {"P001.step": b"pin"}
    run = cad_convert._run

    def split(cmd, what):
        if "--split" not in cmd:
            return run(cmd, what)
        step, folder = map(Path, cmd[-2:])
        assert "-I" in cmd and Path(cmd[2]).name == "step_check.py"
        assert step != source and step.read_bytes() == source.read_bytes()
        assert set(folder.parent.iterdir()) == {folder, step} and not list(folder.iterdir())
        for name, data in files.items():
            (folder / name).write_bytes(data)
        return subprocess.CompletedProcess(cmd, 0, "progress\n" + json.dumps(receipt), "")

    monkeypatch.setattr(cad_convert, "_run", split)
    return {"target": "parts", "source_path": str(source)}, receipt, files


def test_local_keys_quantities_and_world_placements(assembly, tmp_path):
    args, receipt, files = assembly
    files["P002.step"] = b"other pin"
    receipt["parts"].append({"id": "P002", "file": "P002.step", "name": "é,../pin", "quantity": 1})
    receipt["placements"].append({**receipt["placements"][0], "part": "P002", "path": ["other"]})
    previous = tmp_path / "set-for-parts"
    previous.mkdir()
    result = convert_file(args)
    assert result["status"] == "completed" and result["placement_count"] == 3
    folder = Path(result["path"])
    assert folder.parent == tmp_path and not list(previous.iterdir())
    assert result["files"] == ["parts.zip", "README.md"]
    assert Path(args["source_path"]).read_bytes() == b"assembly"
    page = (folder / "README.md").read_text("utf-8")
    assert "Verify pin" in page and "not for release" in page and "materials" in page
    with zipfile.ZipFile(folder / "parts.zip") as archive:
        assert sorted(archive.namelist()) == ["P001.step", "P002.step", "parts.csv", "placements.json"]
        assert all(archive.read(k) == v for k, v in files.items())
        rows = list(csv.DictReader(io.StringIO(archive.read("parts.csv").decode("utf-8-sig"))))
        assert rows[0] == {"id": "P001", "name": "' =SUM(1,2)", "file": "P001.step", "quantity": "2"}
        assert rows[1]["name"] == "é,../pin"
        assert json.loads(archive.read("placements.json")) == {
            "units": "mm", "parts": receipt["parts"], "placements": receipt["placements"]}


@pytest.mark.parametrize("problem", ["refused", "quantity", "unsafe", "matrix", "missing", "projection", "option", "extension"])
def test_failed_package_writes_nothing(assembly, problem, tmp_path):
    args, receipt, files = assembly
    if problem == "refused":
        receipt.clear()
        receipt["problems"] = ["Not an assembly."]
    elif problem == "quantity":
        receipt["parts"][0]["quantity"] = 1
    elif problem == "unsafe":
        receipt["parts"][0]["file"] = "../assembly.step"
    elif problem == "matrix":
        receipt["placements"][0]["matrix"][0][0] = -1
    elif problem == "missing":
        files.clear()
    elif problem == "projection":
        args["parts_projection"] = "guess"
    elif problem == "option":
        args["k_factor"] = 0
    else:
        args["source_path"] = str(tmp_path / "set.zip")
        Path(args["source_path"]).touch()
    result = convert_file(args)
    assert result["status"] == "error" and not list(tmp_path.glob("*-for-*"))
    if problem == "refused":
        assert result["code"] == "not_usable" and "Not an assembly" in result["message"]
    else:
        assert result["code"] == ("bad_input" if problem in ("projection", "option", "extension") else "not_converted")


def test_draft_per_definition(assembly, tmp_path):
    b3d = pytest.importorskip("build123d")
    args, _, files = assembly
    box = tmp_path / "box.step"
    b3d.export_step(b3d.Box(10, 20, 30), box)
    files["P001.step"] = box.read_bytes()
    result = convert_file(dict(args, parts_projection="third_angle"))
    assert result["status"] == "completed", result
    folder = Path(result["path"])
    assert "third_angle" in (folder / "README.md").read_text("utf-8")
    with zipfile.ZipFile(folder / "parts.zip") as archive:
        assert archive.read("P001.pdf").startswith(b"%PDF")
        assert b"Third angle" in archive.read("P001.dxf")


def test_drawing_omissions_and_missing_pdf(assembly, monkeypatch, tmp_path):
    args, _, _ = assembly
    run = cad_convert._run
    args["parts_projection"] = "first_angle"

    def draw(cmd, what):
        if "--split" in cmd:
            return run(cmd, what)
        dxf, pdf, _, report = map(Path, cmd[-4:])
        dxf.write_bytes(b"draft")
        if complete:
            pdf.write_bytes(b"draft")
        report.write_text(json.dumps({"projection": "first_angle", "not_dimensioned": ["radius"], "warnings": []}))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cad_convert, "_run", draw)
    complete = False
    result = convert_file(args)
    assert result["code"] == "not_converted" and "P001.pdf" in result["message"]
    assert not list(tmp_path.glob("*-for-*"))
    complete = True
    result = convert_file(args)
    assert "P001 not dimensioned: radius" in result["warnings"]
    assert "radius" in (Path(result["path"]) / "README.md").read_text("utf-8")
