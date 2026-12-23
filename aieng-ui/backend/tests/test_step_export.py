"""STEP export through the runtime tool and binary project route."""
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import runtime
from app.app_factory import create_app
from app.config import Settings
from app.project_io import compute_topology_hash, get_project, resolve_project_path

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


def test_empty_project(project):
    _, client, pid = project
    response = client.get(f"/api/projects/{pid}/model.step")
    assert response.status_code == 422
    assert runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "out.step"})["code"] == "no_geometry"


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
    from app.project_io import get_project, save_project
    save_project(settings, {**get_project(settings, pid), "source_step": None})
    assert runtime.invoke_tool("cad.export_step", {**inp, "overwrite": True})["code"] == "invalid_output_path"
