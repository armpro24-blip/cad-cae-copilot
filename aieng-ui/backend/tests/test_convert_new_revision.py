"""Safe STEP revision imports through the registered runtime tool."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import runtime
from app.app_factory import create_app
from app.config import Settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data", aieng_root=Path(__file__).resolve().parents[3] / "aieng",
        sample_step=tmp_path / "sample.step",
    )
    return TestClient(create_app(settings))


@pytest.fixture
def project_id(client):
    return runtime.invoke_tool("aieng.create_project", {"name": "supplier"})["id"]


@pytest.fixture
def project(tmp_path, project_id):
    cad = pytest.importorskip("build123d")
    source = tmp_path / "seat.step"
    cad.export_step(cad.Box(10, 20, 30), str(source))
    return {"project_id": project_id, "sourcePath": str(source)}


def convert(**args):
    return runtime.invoke_tool("aieng.convert", args)


def context(project):
    return runtime.invoke_tool("aieng.agent_context", {"project_id": project["project_id"]})


def test_convert_warns_on_invalid_solid_without_changing_topology(project):
    import build123d as cad
    from aieng.geometry.backend import _extract_topology_ocp

    # Overlapping inner wires survive STEP transfer as an invalid solid.
    holes = [cad.Wire.make_circle(3, cad.Plane((x, 0, 0))) for x in (0, 4)]
    face = cad.Face(cad.Wire.make_rect(20, 20), holes)
    source = Path(project["sourcePath"])
    cad.export_step(cad.Solid.extrude(face, (0, 0, 30)), str(source))
    step = source.read_bytes()
    result = convert(**project)
    assert result["ok"] and result["status"] == "completed", result
    assert result["imported"]["size_mm"] == [20, 20, 30]
    with ZipFile(result["out_path"]) as archive:
        assert archive.read("geometry/source.step") == step
        assert json.loads(archive.read("geometry/topology_map.json")) == _extract_topology_ocp(step)
    assert any("invalid" in w and "BRepCheck_Analyzer" in w for w in result["step_enrichment"]["warnings"])


def test_convert_reports_archived_inch_size(project, monkeypatch):
    from app import aieng_bridge

    source = Path(project["sourcePath"])
    mm = source.read_bytes()
    # Keep the exported coordinates but declare each unit to be 25.4 mm.
    unit = b"LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.)"
    inch = b"CONVERSION_BASED_UNIT('INCH',#9001) LENGTH_UNIT() NAMED_UNIT(#9002)"
    records = (b"#9001=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#9003);\n"
               b"#9002=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
               b"#9003=(" + unit + b");\n")
    source.write_bytes(mm.replace(unit, inch).replace(b"DATA;", b"DATA;\n" + records))
    enrich = aieng_bridge.enrich_imported_package

    def replace_source(*args, **kwargs):
        result = enrich(*args, **kwargs)
        source.write_bytes(mm)
        return result

    monkeypatch.setattr(aieng_bridge, "enrich_imported_package", replace_source)
    result = convert(**project)
    assert result["status"] == "completed", result
    imported = result["imported"]
    assert imported["declared_length_unit"] == "inch"
    assert imported["size_mm"] == pytest.approx([254, 508, 762], abs=0.001)
    assert "converted to mm" in imported["note"]


def test_optional_summary_failure_preserves_import(project, monkeypatch):
    from app import step_import_summary

    def unavailable(*args, **kwargs):
        raise KeyError("geometry/source.step")

    monkeypatch.setattr(step_import_summary, "imported_summary", unavailable)
    result = convert(**project)
    assert result["status"] == "completed" and "imported" not in result


def test_truncated_step_cannot_replace_active_package(project_id, tmp_path):
    damaged = tmp_path / "damaged.step"
    damaged.write_bytes(b"ISO-10303-21;")
    request = {"project_id": project_id, "sourcePath": str(damaged)}
    # Legacy imports still allow placeholder topology, even on CI without OCC.
    initial = convert(**request)
    assert initial["status"] == "completed", initial
    assert "imported" not in initial
    active = Path(initial["out_path"])
    metadata = active.parent.parent / "metadata.json"
    before = metadata.read_bytes(), active.read_bytes()
    result = convert(**request, newRevision=True)
    assert result["status"] == "error" and "OCC" in result["message"], result
    assert (metadata.read_bytes(), active.read_bytes()) == before
    assert list(active.parent.glob("*.aieng")) == [active]


def test_same_name_revision_switch_preserves_packages(project, tmp_path):
    import build123d as cad

    initial = convert(**project)
    assert initial["imported"] == {"declared_length_unit": "millimetre", "size_mm": [10, 20, 30], "bodies": 1}
    assert initial["step_enrichment"]["warnings"] == []
    original = Path(initial["out_path"])
    before = context(project)
    assert before["revision_id"] == "0" and before["geometry_id"]
    other = tmp_path / "supplier" / "seat.step"
    other.parent.mkdir()
    cad.export_step(cad.Box(10, 20, 40), str(other))
    request = {**project, "sourcePath": str(other)}
    collision = original.with_name("seat-r1.aieng")
    collision.write_bytes(b"reserved")
    preserved = {path: path.read_bytes() for path in (original, collision, Path(project["sourcePath"]), other)}
    for options in ({}, {"newRevision": False}):
        assert convert(**request, **options)["status"] == "error"
    result = convert(**request, newRevision=True)
    assert result["status"] == "completed", result
    active = Path(result["out_path"])
    metadata = active.parent.parent / "metadata.json"
    assert json.loads(metadata.read_bytes())["previous_aieng_file"] == f"packages/{original.name}"
    assert active.parent == original.parent and active not in preserved
    with ZipFile(active) as package:
        assert package.read("geometry/source.step") == preserved[other]
    after = context(project)
    assert after["revision_id"] == "1"
    assert after["geometry_id"] and after["geometry_id"] != before["geometry_id"]
    preserved[active] = active.read_bytes()
    alias = other.with_suffix(".STP")
    alias.write_bytes(preserved[other])
    assert convert(**{**request, "sourcePath": str(alias)}, newRevision=True)["status"] == "completed"
    assert context(project)["revision_id"] == "2"
    assert json.loads(metadata.read_bytes())["previous_aieng_file"] == f"packages/{active.name}"
    for path, data in preserved.items():
        assert path.read_bytes() == data


def test_revision_rejects_bad_requests_without_switching(project, tmp_path):
    request = {**project, "newRevision": True}
    assert convert(**request)["status"] == "error"
    active = Path(convert(**project)["out_path"])
    original = active.read_bytes()
    unsupported = tmp_path / "seat.FCStd"
    unsupported.write_bytes(b"unsupported")
    for invalid in (
        {"project_id": None}, {"project_id": "ffffffffffff"}, {"sourcePath": None},
        {"sourcePath": str(unsupported)}, {"sourcePath": str(tmp_path / "missing.step")},
        {"overwrite": True}, {"outPath": str(active)}, {"out_path": str(active)},
        {"converterId": "custom"}, {"converter_id": "custom"},
        {"newRevision": "false"}, {"newRevision": 1}, {"newRevision": None},
    ):
        result = convert(**{**request, **invalid})
        assert result["status"] == "error", (invalid, result)
        if "newRevision" in invalid:
            assert "boolean" in result["message"]
    assert context(project)["revision_id"] == "0"
    assert list(active.parent.glob("*.aieng")) == [active]
    assert active.read_bytes() == original


def test_missing_occ_preserves_real_active_model(project, monkeypatch):
    from app import aieng_bridge

    active = Path(convert(**project)["out_path"])
    before = context(project)
    monkeypatch.setattr(aieng_bridge, "_ocp_step_runtime_importable", lambda: False)
    result = convert(**project, newRevision=True)
    assert result["status"] == "error" and "OCC" in result["message"]
    after = context(project)
    assert after["geometry_id"] == before["geometry_id"]
    assert after["revision_id"] == before["revision_id"]
    assert list(active.parent.glob("*.aieng")) == [active]


def test_revision_reports_failed_activation(project, monkeypatch):
    from app.runtime_registry import aieng

    active = Path(convert(**project)["out_path"])
    original = active.read_bytes()

    def fail_save(*args):
        raise RuntimeError("save failed")

    monkeypatch.setattr(aieng, "save_project", fail_save)
    result = convert(**project, newRevision=True)
    assert result["status"] == "error" and "save failed" in result["message"]
    monkeypatch.setattr(aieng, "save_project", lambda settings, metadata: metadata)
    result = convert(**project, newRevision=True)
    assert result["status"] == "error" and "did not retain" in result["message"]
    assert context(project)["revision_id"] == "0"
    assert active.read_bytes() == original


@pytest.mark.parametrize("new_revision", [True, False])
def test_live_step_replacement(client, project, tmp_path, monkeypatch, new_revision):
    import build123d as cad
    from app import agent_activity
    from app.runtime_registry import aieng

    pid = project["project_id"]
    active = Path(convert(**project)["out_path"])
    root = active.parent.parent
    preview = runtime.invoke_tool("aieng.generate_preview", {"project_id": pid})
    assert preview["status"] == "ok", preview
    url = preview["viewer_url"]
    old = client.get(url).content
    other = tmp_path / "other.step"
    cad.export_step(cad.Box(10, 20, 40), str(other))
    args = {**project, "sourcePath": str(other), "newRevision": new_revision}
    if not new_revision:
        def fail_preview(*args):
            raise RuntimeError("preview unavailable")

        monkeypatch.setattr(aieng, "convert_asset", fail_preview)

    result = client.post("/api/agent/invoke-tool", json={"tool": "aieng.convert", "input": args}).json()
    assert result["status"] == "completed", result
    meta = json.loads((root / "metadata.json").read_bytes())
    if new_revision:
        assert (root / meta["source_step"]).read_bytes() == other.read_bytes()
        asset = client.get(result["preview"]["viewer_url"])
        assert asset.status_code == 200 and asset.content != old
        assert meta["preview_info"]["selected_asset"] == meta["web_asset"]
    else:
        assert meta["web_asset"] is meta["web_asset_format"] is meta["preview_info"] is None
        assert client.get(url).status_code == 404
        assert not (root / "viewer" / "preview.json").exists()
    events = agent_activity.recent(pid)
    assert [event["type"] for event in events] == ["tool_started", "tool_completed", "project_changed"]
    assert events[-1]["tool"] == "aieng.convert" and events[-1]["status"] == "completed"
