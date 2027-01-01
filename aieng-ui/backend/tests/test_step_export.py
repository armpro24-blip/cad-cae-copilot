"""STEP export through the runtime tool and binary project route."""
import hashlib
import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import runtime
from app.app_factory import create_app
from app.config import Settings
from aieng.package import create_package
from app.project_io import compute_topology_hash, get_project, resolve_project_path, save_project
from app.runtime_tool_schemas import TOOL_SCHEMAS

cad = pytest.importorskip("build123d")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "sample.step")
    client = TestClient(create_app(settings))
    pid = runtime.invoke_tool("aieng.create_project", {"name": "block"})["id"]
    yield settings, client, pid
    runtime.set_after_write(None)


@pytest.fixture
def packaged(project, tmp_path):
    settings, _, pid = project
    root = settings.projects_root / pid
    package = create_package("block", root / "block.aieng")
    loose = root / "loose.step"
    cad.export_step(cad.Box(1, 2, 3), str(loose))
    save_project(settings, {**get_project(settings, pid), "aieng_file": package.name, "source_step": loose.name})
    step = tmp_path / "box.step"
    cad.export_step(cad.Box(4, 5, 6), str(step))
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/normalized.step", step.read_bytes())
    return package, {"project_id": pid, "output_path": "out.step"}


@pytest.mark.parametrize("edited", [False, True])
def test_source_and_current(packaged, edited, tmp_path):
    package, inp = packaged
    step = tmp_path / "source.step"
    cad.export_step(cad.Box(7, 8, 9), str(step))
    original = step.read_bytes()
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/source.step", original)
        if edited:
            cad.export_step(cad.Box(10, 11, 12), str(step))
            archive.writestr("geometry/generated.step", step.read_bytes())
        current = archive.read("geometry/generated.step" if edited else "geometry/normalized.step")
    before = package.read_bytes()
    result = runtime.invoke_tool("cad.export_step", inp)
    target = Path(result["path"])
    assert target.read_bytes() == current
    assert runtime.invoke_tool("cad.export_step", dict(inp, step_member="current", overwrite=True)) == result
    source = dict(inp, step_member="source")
    assert runtime.invoke_tool("cad.export_step", source)["code"] == "file_exists"
    assert target.read_bytes() == current
    exported = runtime.invoke_tool("cad.export_step", dict(source, overwrite=True))
    assert exported["status"] == "completed", exported
    assert exported["member"] == "geometry/source.step" and exported.get("geometry_id") is None
    assert exported["sha256"] == hashlib.sha256(original).hexdigest()
    assert target.read_bytes() == original and package.read_bytes() == before


@pytest.mark.parametrize("with_solid", [True, False])
def test_original_step_with_standalone_points(packaged, tmp_path, with_solid):
    package, inp = packaged
    parts = [cad.Vertex(10, 0, 0), cad.Vertex(20, 0, 0)]
    if with_solid:
        parts.append(cad.Box(4, 5, 6))
    step = tmp_path / "points.step"
    cad.export_step(cad.Compound(children=parts), str(step))
    original = step.read_bytes()
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/source.step", original)
    before = package.read_bytes()
    result = runtime.invoke_tool("cad.export_step", dict(inp, step_member="source"))
    assert package.read_bytes() == before
    if not with_solid:
        assert result["code"] == "source_unavailable"
        assert not (package.parent / "exports" / inp["output_path"]).exists()
        return
    assert result["preserved_vertex_count"] == 2 and "excluded_vertex_count" not in result
    assert Path(result["path"]).read_bytes() == original
    assert result["sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("both_solids", [True, False])
def test_export_paired_source(packaged, tmp_path, both_solids):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from test_step_pair_import import write

    package, inp = packaged
    second = BRepPrimAPI_MakeBox(4, 5, 6)
    source = write(tmp_path / "pair.step", BRepPrimAPI_MakeBox(1, 2, 3).Shape(),
                   second.Shape() if both_solids else second.TopFace()).read_bytes()
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/source.step", source)
    before = package.read_bytes()
    result = runtime.invoke_tool("cad.export_step", dict(inp, step_member="source"))
    assert package.read_bytes() == before
    if both_solids:
        assert result["root_count"] == 2
        assert Path(result["path"]).read_bytes() == source
        assert result["sha256"] == hashlib.sha256(source).hexdigest()
    else:
        assert result["code"] == "source_unavailable"
        assert not (package.parent / "exports" / inp["output_path"]).exists()


@pytest.mark.parametrize("case", ["missing", "duplicate", "case_alias", "invalid", "empty"])
def test_source_refuses_bad_member(packaged, case):
    package, inp = packaged
    with zipfile.ZipFile(package, "a") as archive:
        valid = archive.read("geometry/normalized.step")
        if case in ("duplicate", "case_alias"):
            archive.writestr("geometry/source.step", valid)
            if case == "duplicate":
                with pytest.warns(UserWarning, match="Duplicate"):
                    archive.writestr("geometry/source.step", valid)
            else:
                archive.writestr("geometry/SOURCE.step", valid)
        elif case != "missing":
            archive.writestr("geometry/source.step", b"" if case == "empty" else b"not STEP")
    target = package.parent / "exports" / inp["output_path"]
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b"keep")
    result = runtime.invoke_tool("cad.export_step", dict(inp, step_member="source", overwrite=True))
    assert result["code"] == "source_unavailable" and target.read_bytes() == b"keep"


def test_step_member_schema_and_validation(packaged):
    package, inp = packaged
    schema = TOOL_SCHEMAS["cad.export_step"]
    assert "include_changes" not in schema["required"]
    assert schema["properties"]["include_changes"] == dict(type="boolean", default=False)
    assert "step_member" not in schema["required"]
    assert schema["properties"]["step_member"] == dict(type="string", enum=["current", "source", "undo"], default="current")
    for bad in (None, "", False, [], "generated", "geometry/source.step"):
        assert runtime.invoke_tool("cad.export_step", dict(inp, step_member=bad))["code"] == "invalid_step_member"
    assert not (package.parent / "exports" / inp["output_path"]).exists()


@pytest.mark.parametrize("options", [dict(include_changes="true"), dict(step_member="source"), dict(overwrite=True)])
def test_invalid_change_options(packaged, options):
    package, inp = packaged
    result = runtime.invoke_tool("cad.export_step", {**inp, "include_changes": True, **options})
    assert result["code"] == "invalid_include_changes"
    assert not list((package.parent / "exports").glob("out.*"))


def test_download_measured_step(project, packaged, tmp_path):
    _, client, pid = project
    package, _ = packaged
    step = tmp_path / "cylinder.step"
    with zipfile.ZipFile(package, "a") as archive:
        for member, radius in (("source", 2), ("generated", 3)):
            cad.export_step(cad.Cylinder(radius, 10), str(step))
            archive.write(step, f"geometry/{member}.step")

    def state():
        return {p: p.read_bytes() for p in package.parent.rglob("*") if p.is_file()}

    before = state()
    response = client.get(f"/api/projects/{pid}/model.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == 'attachment; filename="model.zip"'
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(BytesIO(response.content)) as bundle:
        assert sorted(bundle.namelist()) == ["model.changes.md", "model.step"]
        assert bundle.read("model.step") == step.read_bytes()
        report = bundle.read("model.changes.md").decode("utf-8")
        assert "outer diameter 4.0000 → 6.0000 mm" in report
        assert str(tmp_path) not in report and pid not in report
    plain = client.get(f"/api/projects/{pid}/model.step")
    assert plain.status_code == 200 and plain.content == step.read_bytes()
    assert state() == before


@pytest.mark.parametrize("source", [None, b"not a STEP solid"])
def test_download_requires_measurable_pair(project, packaged, source):
    _, client, pid = project
    package, _ = packaged
    with zipfile.ZipFile(package, "a") as archive:
        current = archive.read("geometry/normalized.step")
        archive.writestr("geometry/generated.step", current)
        if source is not None:
            archive.writestr("geometry/source.step", source)
    response = client.get(f"/api/projects/{pid}/model.zip")
    assert response.status_code == 422
    assert "content-disposition" not in response.headers
    detail = response.json()["detail"]
    assert "download STEP alone" in detail and "source.step" not in detail and "snapshot" not in detail
    assert client.get(f"/api/projects/{pid}/model.step").content == current


@pytest.mark.parametrize("missing", ["source", "generated", "case_alias"])
def test_changes_require_valid_pair(packaged, missing):
    package, inp = packaged
    with zipfile.ZipFile(package, "a") as archive:
        step = archive.read("geometry/normalized.step")
        for member in ("source", "generated"):
            if member != missing:
                archive.writestr(f"geometry/{member}.step", step)
        if missing == "case_alias":
            archive.writestr("geometry/SOURCE.step", step)
    result = runtime.invoke_tool("cad.export_step", dict(inp, include_changes=True))
    assert result["code"] == "changes_unavailable"
    assert not list((package.parent / "exports").glob("out.*"))


def test_measured_export_and_collisions(packaged, tmp_path):
    from aieng.geometry.backend import MockGeometryBackend

    package, inp = packaged
    topology = MockGeometryBackend().extract_topology(b"")
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("geometry/topology_map.json", json.dumps(topology))
        for member, radius in (("source", 2), ("generated", 3)):
            step = tmp_path / f"{member}.step"
            cad.export_step(cad.Cylinder(radius, 10), str(step))
            archive.write(step, f"geometry/{member}.step")
    before = package.read_bytes()
    options = dict(inp, output_path="part.v2.stp", include_changes=True)
    result = runtime.invoke_tool("cad.export_step", options)
    assert result["status"] == "completed", result
    assert result["geometry_id"] == compute_topology_hash(topology)
    target = Path(result["path"])
    companion = target.with_suffix(".changes.md")
    assert Path(result["change_list_path"]) == companion
    report = companion.read_text(encoding="utf-8")
    assert "outer diameter 4.0000 → 6.0000 mm" in report
    for member in ("current", "source"):
        overwrite = dict(options, include_changes=False, overwrite=True, step_member=member)
        assert runtime.invoke_tool("cad.export_step", overwrite)["code"] == "file_exists"
    assert target.read_bytes() == step.read_bytes()
    assert companion.read_text(encoding="utf-8") == report
    assert package.read_bytes() == before

    for name in ("taken.step", "notes.changes.md"):
        existing = target.parent / name
        existing.write_bytes(b"keep")
        output = name.split(".")[0] + ".step"
        assert runtime.invoke_tool("cad.export_step", dict(options, output_path=output))["code"] == "file_exists"
        assert existing.read_bytes() == b"keep"
    assert not (target.parent / "taken.changes.md").exists()
    assert not (target.parent / "notes.step").exists()


def test_empty_project(project):
    _, client, pid = project
    response = client.get(f"/api/projects/{pid}/model.step")
    assert response.status_code == 422
    assert runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "out.step"})["code"] == "no_geometry"


def test_part_names_with_other_letters_reach_other_cad(project):
    """"Träger" used to reach the exported file as "TrÃ¤ger"."""
    _, _, pid = project
    built = runtime.invoke_tool("cad.execute_build123d", {
        "project_id": pid, "code": "from build123d import *\na = Box(30, 20, 10); a.label = 'Träger'\n"
        "b = Pos(0, 0, 10) * Box(9, 9, 10); b.label = '支架'\nresult = Compound(children=[a, b])"})
    assert built["status"] != "error", built
    path = Path(runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "out.step"})["path"])

    data = path.read_bytes()
    assert data.isascii() and b"PRODUCT('Tr\\X2\\00E4\\X0\\ger'" in data
    assert [part.label for part in cad.import_step(str(path)).children] == ["Träger", "支架"]


def test_current_step_after_edit(project):
    settings, client, pid = project
    built = runtime.invoke_tool("cad.execute_build123d", {
        "project_id": pid, "code": "from build123d import *\nWIDTH = 30.0\nresult = Box(WIDTH, 20, 10)"})
    assert built["status"] != "error", built
    inp = {"project_id": pid, "output_path": "out.step"}
    first = runtime.invoke_tool("cad.export_step", inp)
    path = Path(first["path"])
    assert cad.import_step(str(path)).volume == pytest.approx(6000)
    before = path.read_bytes()
    params = runtime.invoke_tool("cad.list_editable_parameters", {"project_id": pid})["parameters"]
    width = next(p for p in params if p["cad_parameter_name"] == "WIDTH")
    edited = runtime.invoke_tool("cad.edit_parameter", {
        "project_id": pid, "featureId": width["featureId"], "parameterName": width["parameterName"],
        "newValue": 40, "confirmScopeRisk": True})
    assert edited["status"] != "error", edited
    assert runtime.invoke_tool("cad.export_step", inp)["code"] == "file_exists"
    assert runtime.invoke_tool("cad.export_step", {**inp, "overwrite": "false"})["code"] == "file_exists"
    assert path.read_bytes() == before
    result = runtime.invoke_tool("cad.export_step", {**inp, "output_path": str(path), "overwrite": True})
    assert result["bytes"] == path.stat().st_size
    package = resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
    with zipfile.ZipFile(package) as zf:
        topology = json.loads(zf.read("geometry/topology_map.json"))
    assert result["geometry_id"] == compute_topology_hash(topology) != first["geometry_id"]
    assert cad.import_step(str(path)).volume == pytest.approx(8000)
    response = client.get(f"/api/projects/{pid}/model.step")
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.content == path.read_bytes()

    middle = path.read_bytes()
    edited = runtime.invoke_tool("cad.edit_parameter", {
        "project_id": pid, "featureId": width["featureId"], "parameterName": width["parameterName"],
        "newValue": 50, "confirmScopeRisk": True})
    assert edited["status"] != "error", edited
    with zipfile.ZipFile(package) as archive:
        revision = str(json.loads(archive.read("state/revalidation_status.json"))["current_geometry_revision"])
    undo = dict(inp, step_member="undo", output_path="undo.step", expected_revision_id=revision)
    root = settings.projects_root / pid
    history = root / "snapshots"

    def state():
        return {p: p.read_bytes() for p in [package, root / "metadata.json", *history.iterdir()] if p.is_file()}

    saved = state()
    for bad in (None, int(revision), "0" + revision, revision + "\n", str(int(revision) - 1)):
        assert runtime.invoke_tool("cad.export_step", dict(undo, expected_revision_id=bad))["status"] == "error"
    for options in (dict(overwrite=True), dict(include_changes=True), dict(snapshot_id="snap_0001"),
                    dict(snapshot_path=str(package)), dict(redo=False)):
        assert runtime.invoke_tool("cad.export_step", {**undo, **options})["status"] == "error"
    assert not list(path.parent.glob("undo.*"))
    exported = runtime.invoke_tool("cad.export_step", undo)
    assert exported["status"] == "completed", exported
    assert exported["member"] == "geometry/generated.step" and exported["step_member"] == "undo"
    assert exported["live_revision_id"] == revision and exported["geometry_id"] == result["geometry_id"]
    assert exported["sha256"] == hashlib.sha256(middle).hexdigest()
    assert Path(exported["path"]).read_bytes() == middle
    assert runtime.invoke_tool("cad.export_step", undo)["code"] == "file_exists"
    assert state() == saved
    undone = runtime.invoke_tool("cad.undo", dict(project_id=pid, expected_revision_id=revision))
    assert undone["status"] == "ok", undone
    assert client.get(f"/api/projects/{pid}/model.step").content == middle
    saved = state()
    redo_only = dict(undo, output_path="redo.step", expected_revision_id=undone["revision_id"])
    assert runtime.invoke_tool("cad.export_step", redo_only)["code"] == "undo_unavailable"
    assert not (path.parent / "redo.step").exists() and state() == saved


def test_undo_import_requires_verified_history(project, packaged):
    from aieng.geometry.backend import MockGeometryBackend
    from app import snapshots
    from app.cad_generation import _replace_member

    settings, _, pid = project
    package, inp = packaged
    source = (package.parent / "loose.step").read_bytes()
    with zipfile.ZipFile(package, "a") as archive:
        normalized = archive.read("geometry/normalized.step")
        archive.writestr("geometry/source.step", source)
        archive.writestr("geometry/topology_map.json", json.dumps(MockGeometryBackend().extract_topology(b"")))
    before = snapshots.record_snapshot(settings, pid, "cad.edit_parameter")
    _replace_member(package, "geometry/normalized.step", source)
    undo = dict(inp, step_member="undo", expected_revision_id="0")
    runtime.set_after_write(lambda _: pytest.fail("Undo export must not refresh drawings"))

    def rejected():
        assert runtime.invoke_tool("cad.export_step", undo)["code"] == "undo_unavailable"
        assert not (package.parent / "exports" / inp["output_path"]).exists()

    rejected()
    snapshots.record_undo(settings, pid, before)
    result = runtime.invoke_tool("cad.export_step", dict(undo, output_path="old.step"))
    assert result["status"] == "completed", result
    assert result["member"] == "geometry/normalized.step"
    assert Path(result["path"]).read_bytes() == normalized != source
    _replace_member(package, "geometry/normalized.step", normalized)
    rejected()  # stale CAD despite matching revision
    _replace_member(package, "geometry/normalized.step", source)
    snapshot = package.parent / "snapshots" / f"{before['snapshot_id']}.aieng"
    _replace_member(snapshot, "geometry/normalized.step", source)
    rejected()  # structurally valid but not the bound backup


@pytest.mark.parametrize("data", [b"broken", b"ISO-10303-21; HEADER;"])
def test_current_refuses_unreadable_import(project, tmp_path, data):
    settings, _, pid = project
    source = tmp_path / "broken.step"
    source.write_bytes(data)
    converted = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(source)})
    assert converted["status"] == "completed", converted
    assert "Packaged only" in converted["geometry_warning"]
    result = runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "copy.step"})
    assert result["status"] == "error" and result["code"] == "invalid_step", result
    assert not (settings.projects_root / pid / "exports" / "copy.step").exists()
    assert not (tmp_path / "copy.step").exists()


def test_current_preserves_surface_step(project, tmp_path):
    _, _, pid = project
    source = tmp_path / "surface.step"
    cad.export_step(cad.Box(1, 2, 3).faces()[0], str(source))
    converted = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(source)})
    assert converted["status"] == "completed", converted
    result = runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "copy.step"})
    assert result["status"] == "completed", result
    assert Path(result["path"]).read_bytes() == source.read_bytes()


def test_imported_step(project, tmp_path):
    settings, client, pid = project
    source = tmp_path / "original.step"
    cad.export_step(cad.Box(11, 12, 13), str(source))
    before = source.read_bytes()
    converted = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(source)})
    assert converted["status"] == "completed", converted
    inp = {"project_id": pid, "output_path": "copy.stp"}
    result = runtime.invoke_tool("cad.export_step", inp)
    path = Path(result["path"])
    assert cad.import_step(str(path)).volume == pytest.approx(11 * 12 * 13)
    assert client.get(f"/api/projects/{pid}/model.step").content == path.read_bytes()
    for target in (str(source), "../escape.step", "bad.txt", "a:stream.step"):
        rejected = runtime.invoke_tool("cad.export_step", {**inp, "output_path": target, "overwrite": True})
        assert rejected["status"] == "error", target
    assert path == settings.projects_root / pid / "exports" / "copy.stp"
    alias = path.parent / "alias.step"
    alias.hardlink_to(source)
    rejected = runtime.invoke_tool("cad.export_step", {**inp, "output_path": alias.name, "overwrite": True})
    assert rejected["code"] == "invalid_output_path"
    assert source.read_bytes() == before

    reimported = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(path)})
    assert reimported["status"] == "completed", reimported
    assert runtime.invoke_tool("cad.export_step", {**inp, "overwrite": True})["code"] == "invalid_output_path"
    save_project(settings, {**get_project(settings, pid), "source_step": None})
    assert runtime.invoke_tool("cad.export_step", {**inp, "overwrite": True})["code"] == "invalid_output_path"
