"""Optimistic concurrency for cad.execute_build123d source edits."""
import zipfile

import pytest

from app import cad_generation as cad
from app.project_io import get_project, project_dir, require_project_package, save_project
from test_snapshots import _make_project, _make_settings


BOX = "from build123d import Box\nLENGTH = 40\nWIDTH = 20\nresult = Box(LENGTH, WIDTH, 5)"


@pytest.fixture
def project(tmp_path):
    settings = _make_settings(tmp_path)
    return settings, _make_project(settings, "Box")


def test_stale_source_then_reread_and_retry(project, tmp_path, monkeypatch):
    build123d = pytest.importorskip("build123d")
    settings, pid = project

    def build(code, **args):
        return cad.execute_build123d_code(settings, pid, {"code": code, "thumbnail": False, **args})

    def dimensions():
        with zipfile.ZipFile(require_project_package(settings, pid)) as archive:
            path = tmp_path / "saved.step"
            path.write_bytes(archive.read("geometry/generated.step"))
        return tuple(build123d.import_step(str(path)).bounding_box().size)

    assert build(BOX)["status"] == "ok"
    original = cad.read_cad_source(settings, pid)
    assert original["revision_id"] == "0"
    assert build(BOX.replace("WIDTH = 20", "WIDTH = 30"))["status"] == "ok"
    with monkeypatch.context() as m:
        m.setattr(cad, "_read_build123d_cache", lambda *_: pytest.fail("stale edit reached build"))
        result = build(original["source"].replace("40", "50"), expected_revision_id="0", name="Lost edit")
    assert result["code"] == "stale_revision" and "cad.get_source" in result["message"]
    assert get_project(settings, pid)["name"] == "Box"
    assert dimensions() == pytest.approx((40, 30, 5))

    current = cad.read_cad_source(settings, pid)
    retry = build(current["source"].replace("40", "50"), expected_revision_id=current["revision_id"])
    assert retry["status"] == "ok", retry
    assert dimensions() == pytest.approx((50, 30, 5))


@pytest.mark.parametrize("value", [None, False, 0, "00", "1\n", "-1", ""])
def test_invalid_revision_is_not_omission(project, value):
    result = cad.execute_build123d_code(*project, {"code": BOX, "expected_revision_id": value})
    assert result["code"] == "invalid_request"


@pytest.mark.parametrize("base", ["missing", "corrupt", "empty"])
def test_no_readable_base_is_not_revision_zero(project, base, monkeypatch):
    monkeypatch.setattr(cad.Build123dBackend, "can_generate", lambda self: True)
    settings, pid = project
    if base != "missing":
        package = project_dir(settings, pid) / "base.aieng"
        save_project(settings, {**get_project(settings, pid), "aieng_file": package.name})
        if base == "corrupt":
            package.write_bytes(b"not an archive")
        else:
            with zipfile.ZipFile(package, "w"):
                pass
    before = get_project(settings, pid)
    result = cad.execute_build123d_code(settings, pid, {"code": BOX, "expected_revision_id": "0"})
    assert result["code"] == "stale_revision"
    assert get_project(settings, pid) == before


@pytest.mark.parametrize("cached", [False, True])
def test_active_package_changes_before_save(project, monkeypatch, cached):
    settings, pid = project
    root = project_dir(settings, pid)
    package = root / "base.aieng"
    other = root / "other.aieng"
    for path, code in [(package, BOX), (other, BOX.replace("40", "60"))]:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("geometry/source.py", code)
    save_project(settings, {**get_project(settings, pid), "aieng_file": package.name})
    other_bytes = other.read_bytes()

    def build(*args, **kwargs):
        yield {"kind": "result", "step_bytes": b"step", "stl_bytes": b"stl", "glb_bytes": b"",
               "topo": {"entities": []}}

    monkeypatch.setattr(cad.Build123dBackend, "can_generate", lambda self: True)
    monkeypatch.setattr(cad, "_execute_build123d_code_streaming", build)
    monkeypatch.setattr(cad, "before_edit", lambda *_: pytest.fail("must reject before snapshot"))
    payload = {"code": BOX.replace("40", "50"), "thumbnail": False, "expected_revision_id": "0"}
    if cached:
        preview = cad.execute_build123d_code(settings, pid, {**payload, "write_files": False})
        assert preview["status"] == "ok"
        monkeypatch.setattr(cad, "_execute_build123d_code_streaming", lambda *_a, **_kw: pytest.fail("cache miss"))

    def switch(event):
        if event["phase"] == "writing":
            if cached:
                save_project(settings, {**get_project(settings, pid), "aieng_file": other.name})
            else:
                other.replace(package)

    result = cad.execute_build123d_code(settings, pid, {**payload, "name": "Lost edit"}, on_progress=switch)
    assert result["code"] == "stale_revision"
    assert require_project_package(settings, pid).read_bytes() == other_bytes
    assert get_project(settings, pid)["name"] == "Box"
