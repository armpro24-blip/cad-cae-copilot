"""Delivery tests at the STEP checker subprocess boundary."""
import csv
import hashlib
import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from app import cad_convert, sheet_metal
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
        if "--split" not in cmd and "--changes" not in cmd:
            return run(cmd, what)
        step, folder = map(Path, cmd[-2:])
        assert "-I" in cmd and Path(cmd[2]).name == "step_check.py"
        assert step != source and step.read_bytes() == source.read_bytes()
        expected = {folder, step}
        if "--changes" in cmd:
            old = Path(cmd[-3])
            assert cmd[3] == "--changes" and old != tmp_path / "old.step" and old.read_bytes() == b"previous"
            expected.add(old)
        assert set(folder.parent.iterdir()) == expected and not list(folder.iterdir())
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


@pytest.fixture
def supplier(assembly, tmp_path):
    args, receipt, files = assembly
    files["P002.step"] = b"bracket"
    receipt["parts"].append({"id": "P002", "file": "P002.step", "name": "Bracket", "quantity": 1})
    receipt["placements"].append({**receipt["placements"][0], "part": "P002", "path": ["bracket"]})
    path = tmp_path / "drawing.pdf"
    path.write_bytes(b"%PDF-1.7\nnew drawing\n%%EOF\n")
    pdf = dict(path=str(path), part_number="B-12", revision="03", sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    item = dict(name="Bracket", part_number="B-12", revision="03", pdf=pdf)
    args["supplier_parts"] = [item]
    return args, item, path


def test_supplier_original_draft_and_flat(supplier, monkeypatch):
    args, item, path = supplier
    item.update(flat=True, k_factor=0)
    args["supplier_parts"].append(dict(name=" =SUM(1,2)", part_number="Pin", revision="A"))
    run = cad_convert._run

    def draw(cmd, what):
        if "--split" in cmd:
            return run(cmd, what)
        dxf, pdf, _, report = map(Path, cmd[-4:])
        dxf.write_bytes(b"draft")
        pdf.write_bytes(b"draft")
        report.write_text(json.dumps({"projection": "first_angle", "not_dimensioned": [], "warnings": []}))
        return subprocess.CompletedProcess(cmd, 0)

    def unfold(cmd, what):
        assert Path(cmd[-3]).read_bytes() == b"bracket" and float(cmd[-1]) == 0
        Path(cmd[-2]).write_bytes(b"flat")
        return subprocess.CompletedProcess(cmd, 0, json.dumps(
            {"sheet": {"volume_mm3": 10}, "bends": [], "uneven_holes": 1, "volume_off_percent": 0}))

    monkeypatch.setattr(cad_convert, "_run", draw)
    monkeypatch.setattr(sheet_metal, "_run", unfold)
    result = convert_file(dict(args, parts_projection="first_angle"))
    assert result["status"] == "completed", result
    assert any("smallest diameter" in warning for warning in result["warnings"])
    folder = Path(result["path"])
    assert "title block" in (folder / "README.md").read_text("utf-8")
    with zipfile.ZipFile(folder / "parts.zip") as archive:
        manifest = json.loads(archive.read("supplier.json"))
        assert manifest == result["supplier_manifest"] and not manifest["missing"]
        assert manifest["parts"][1]["sha256"] == item["pdf"]["sha256"]
        assert archive.read("B-12_rev-03_original.pdf") == path.read_bytes()
        assert archive.read("B-12_rev-03_draft.pdf") == archive.read("B-12_rev-03_draft.dxf") == b"draft"
        assert archive.read("B-12_rev-03_flat.dxf") == b"flat"
        assert archive.read("B-12_rev-03.step") == b"bracket"
        assert archive.read("Pin_rev-A.step") == b"pin"
        assert b"B-12_rev-03.step" in archive.read("parts.csv")
        assert json.loads(archive.read("placements.json"))["parts"] == result["parts"]


@pytest.mark.parametrize("problem", ["name", "duplicate", "ambiguous", "collision", "traversal", "unknown", "digest", "target"])
def test_supplier_rejects_bad_mapping(assembly, supplier, tmp_path, problem):
    args, item, _ = supplier
    if problem == "name":
        item["name"] = "bracket"
    elif problem == "duplicate":
        args["supplier_parts"].append(dict(item, part_number="other"))
    elif problem == "ambiguous":
        assembly[1]["parts"][0]["name"] = "Bracket"
    elif problem == "collision":
        args["supplier_parts"].append(dict(name=" =SUM(1,2)", part_number="b-12", revision="03"))
    elif problem == "traversal":
        item["revision"] = "../01"
    elif problem == "unknown":
        item["flats"] = True
    elif problem == "digest":
        del item["pdf"]["sha256"]
    else:
        args["target"] = "step"
    result = convert_file(args)
    assert result["code"] == "bad_input" and not list(tmp_path.glob("*-for-*"))


@pytest.mark.parametrize("problem,reason", [
    ("old", "SHA-256 mismatch"), ("revision", "revision"), ("part_number", "part number"),
    ("missing", "readable"), ("format", "header"), ("large", "16 MiB"),
    ("no_k", "workshop k_factor"), ("bad_k", "number from 0 to 1"), ("geometry", "not a sheet"),
])
def test_supplier_partial_review(supplier, monkeypatch, problem, reason):
    args, item, path = supplier
    if problem == "old":
        path.write_bytes(b"%PDF-1.7\nold drawing\n%%EOF\n")
    elif problem in ("revision", "part_number"):
        item["pdf"][problem] = "01"
    elif problem == "missing":
        path.unlink()
    elif problem == "format":
        path.write_bytes(b"not PDF")
        item["pdf"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif problem == "large":
        with path.open("ab") as stream:
            stream.truncate((16 << 20) + 1)
    else:
        del item["pdf"]
        item["flat"] = True
        if problem != "no_k":
            item["k_factor"] = True if problem == "bad_k" else 0.4

    def unfold(cmd, what):
        assert problem == "geometry"
        return subprocess.CompletedProcess(cmd, 0, '{"problem":"not a sheet"}')

    monkeypatch.setattr(sheet_metal, "_run", unfold)
    result = convert_file(args)
    assert result["status"] == "completed", result
    folder = Path(result["path"])
    page = (folder / "README.md").read_text("utf-8")
    assert "Partial review package" in page
    with zipfile.ZipFile(folder / "parts.zip") as archive:
        manifest = json.loads(archive.read("supplier.json"))
        assert any("Partial review package" in line for line in manifest["warnings"])
        missing = manifest["missing"]
        assert len(missing) == 2 and "P001" in missing[0] and reason in missing[1]
        assert all(line in page and line in result["warnings"] for line in missing)
        assert not any(name.endswith((".pdf", ".dxf")) for name in archive.namelist())
        assert archive.read("P001.step") == b"pin"


@pytest.fixture
def delta(assembly, tmp_path):
    args, report, files = assembly
    old = tmp_path / "old.step"
    old.write_bytes(b"previous")
    args.update(previous_step=str(old), revision="B_2")
    files["P003.step"] = files.pop("P001.step")
    part = report["parts"][0]
    part.update(id="P003", file="P003.step")
    before = [report["placements"][0]]
    after = [{**item, "part": "P003"} for item in report["placements"]]
    report.update(placements=after, changes=[{"name": part["name"], "kind": "modified",
                                             "before": before, "after": after}])
    return assembly


def test_revision_drafts_and_manifest(delta):
    b3d = pytest.importorskip("build123d")
    args, report, files = delta
    box = Path(args["source_path"]).with_name("box.step")
    b3d.export_step(b3d.Box(10, 20, 30), box)
    files["P003.step"] = box.read_bytes()
    result = convert_file(dict(args, parts_projection="first_angle"))
    assert result["status"] == "completed", result
    expected = [dict(report["changes"][0], before_count=1, after_count=2)]
    assert result["revision"] == "B_2" and result["changes"] == expected
    assert result["parts"][0]["file"] == "P003-B_2.step" and result["placement_count"] == 2
    with zipfile.ZipFile(Path(result["path"]) / "parts-B_2.zip") as archive:
        assert archive.read("P003-B_2.step") == files["P003.step"]
        assert archive.read("P003-B_2.pdf").startswith(b"%PDF")
        assert archive.read("P003-B_2.dxf").count(b"P003-B_2") >= 2
        assert json.loads(archive.read("changes.json")) == {
            "units": "mm", "revision": "B_2", "changes": expected}
        assert json.loads(archive.read("placements.json"))["parts"] == result["parts"]
        assert b"P003-B_2.step,2" in archive.read("parts.csv")


@pytest.mark.parametrize("kind", ["placement", "quantity", "removed", "added", None])
def test_revision_manifest_only(delta, kind):
    args, report, files = delta
    files.clear()
    change = report["changes"][0]
    change["kind"] = kind
    if kind == "placement":
        change["after"] = [dict(change["after"][0], path=["moved"])]
        change["after"][0]["matrix"][0][3] = 50
    elif kind == "added":
        change["before"] = []
    elif kind == "removed":
        change["after"] = []
    report.update(parts=[], placements=[], changes=[change] if kind else [])
    result = convert_file(dict(args, parts_projection="first_angle"))
    expected = [dict(change, before_count=len(change["before"]), after_count=len(change["after"]))] if kind else []
    assert result["status"] == "completed" and result["changes"] == expected
    folder = Path(result["path"])
    assert "Manifest only" in (folder / "README.md").read_text("utf-8")
    with zipfile.ZipFile(folder / "parts-B_2.zip") as archive:
        assert archive.namelist() == ["changes.json"]
        assert json.loads(archive.read("changes.json"))["changes"] == expected


def test_revision_unpaired_not_exported(delta):
    args, report, _ = delta
    pin = report["placements"][0]
    unpaired = dict(name="Bracket", kind="unpaired",
                    before=[dict(pin, part="P002", path=["old", "bracket"])],
                    after=[dict(pin, part="P004", path=["new", "bracket"])])
    report["changes"].append(unpaired)
    result = convert_file(args)
    assert result["status"] == "completed" and any("unpaired" in line for line in result["warnings"])
    with zipfile.ZipFile(Path(result["path"]) / "parts-B_2.zip") as archive:
        assert set(archive.namelist()) == {"P003-B_2.step", "parts.csv", "placements.json", "changes.json"}
        assert json.loads(archive.read("placements.json"))["placements"] == report["placements"]
        assert json.loads(archive.read("changes.json"))["changes"][1] == dict(unpaired, before_count=1, after_count=1)


@pytest.mark.parametrize("options", [{"revision": "A"}, {"previous_step": "a.step"}, {"revision": None},
                                      {"revision": "../B"}, {"revision": "Ä"}, {"revision": "a"*17},
                                      {"previous_step": "relative.step"}, {"target": "step"},
                                      {"supplier_parts": [{"name": "pin", "part_number": "P", "revision": "A"}]}])
def test_invalid_revision_options(delta, options, tmp_path):
    args, _, _ = delta
    if options in ({"revision": "A"}, {"previous_step": "a.step"}):
        del args["previous_step" if "revision" in options else "revision"]
    assert convert_file({**args, **options})["code"] == "bad_input"
    assert not list(tmp_path.glob("*-for-*"))


@pytest.mark.parametrize("problem", ["kind", "missing", "extra", "name", "matrix", "mismatch", "count", "ambiguous"])
def test_invalid_revision_report(delta, problem, tmp_path):
    args, report, files = delta
    change = report["changes"][0]
    if problem == "kind":
        change.update(kind="added", before=[])
    elif problem == "missing":
        report["changes"] = []
    elif problem == "extra":
        files["P004.step"] = b"unexpected"
    elif problem == "name":
        change["name"] = "other"
    elif problem == "matrix":
        change["before"][0]["matrix"][0][0] = -1
    elif problem == "mismatch":
        report["placements"] = [dict(item, path=["wrong", str(i)]) for i, item in enumerate(report["placements"])]
    elif problem == "count":
        change["after"] = change["after"][:1]
    else:
        report["problems"] = ["Ambiguous assembly."]
    result = convert_file(args)
    assert result["code"] == ("not_usable" if problem == "ambiguous" else "not_converted")
    assert not list(tmp_path.glob("*-for-*"))
