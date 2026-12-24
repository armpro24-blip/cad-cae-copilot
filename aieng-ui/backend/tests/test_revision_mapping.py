"""Strict reopening after CAD edits must retain authored simulation targets."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from _api_support import _make_patch_settings
from aieng.validate import Level, validate_package
from app import runtime
from app.cad_generation import edit_build123d_parameter
from app.main import create_app

BEAM = Path(__file__).resolve().parents[3] / "docs/assets/cantilever/beam.aieng"
MAPPING = "simulation/cae_mapping.json"


def _import(source):
    pid = runtime.invoke_tool("aieng.create_project", {"name": source.stem})["id"]
    result = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(source)})
    assert result["ok"], result
    return pid, Path(result["out_path"])


def test_reopen_edited_beam(tmp_path):
    pytest.importorskip("build123d")
    settings = _make_patch_settings(tmp_path)
    create_app(settings)
    pid, package = _import(BEAM)
    with ZipFile(package) as archive:
        original = json.loads(archive.read(MAPPING))
    for name, value in [("width_mm", 16), ("thickness_mm", 12)]:
        result = edit_build123d_parameter(
            settings, pid, "feat_body_001", name, value, thumbnail=False, confirm_scope_risk=True,
        )
        assert result["status"] == "ok", result
        report = validate_package(package)
        assert not [m.text for m in report.messages if m.level == Level.FAIL]
        assert any(m.level == Level.WARN for m in report.messages)
        with ZipFile(package) as archive:
            mapping = json.loads(archive.read(MAPPING))
            assert mapping["stale"] is True
            assert mapping["mappings"] == original["mappings"]
            assert mapping["topology_hash"] == original["topology_hash"]
            assert mapping["topology_hash_at_stale"] != original["topology_hash"]
    _, reopened = _import(package)
    assert reopened.read_bytes() == package.read_bytes()


@pytest.mark.parametrize("member, mutate, error", [
    ("graph/feature_graph.json", lambda d: d.update(
        features=[f for f in d["features"] if f["id"] != "FIXED_END"]
    ), "unknown feature FIXED_END"),
    ("simulation/setup.yaml", lambda d: d["loads"][0].update(target_face_ids=["face_missing"]), "unknown face"),
    (MAPPING, lambda d: d["mappings"][0].update(face_ids=["face_missing"]), "unknown face"),
    (MAPPING, lambda d: d.update(unexpected=True), "Additional properties"),
    (MAPPING, lambda d: d.update(stale="true"), "not of type"),
])
def test_invalid_stale_bindings_fail(tmp_path, member, mutate, error):
    package = tmp_path / "invalid.aieng"
    with ZipFile(BEAM) as source, ZipFile(package, "w") as out:
        for path in source.namelist():
            data = source.read(path)
            if path in {member, MAPPING}:
                doc = json.loads(data)
                if path == MAPPING:
                    doc["stale"] = True
                if path == member:
                    mutate(doc)
                data = json.dumps(doc).encode()
            out.writestr(path, data)
    failures = [m.text for m in validate_package(package).messages if m.level == Level.FAIL]
    assert any(error in message for message in failures), failures
