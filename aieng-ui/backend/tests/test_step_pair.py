import hashlib
from zipfile import ZipFile

import pytest

from aieng.package import create_package
from app import runtime
from app.app_factory import create_app
from test_agent_context import _make_project, _make_settings


@pytest.fixture
def project(tmp_path):
    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "pair", "part.aieng")
    create_package("pair", package, overwrite=True)

    def inspect(**args):
        return runtime.invoke_tool("aieng.inspect_package", {"project_id": pid, **args})

    return package, inspect


def _step(package, role, shape):
    path = package.with_suffix(".step")
    from build123d import export_step
    export_step(shape, path)
    data = path.read_bytes()
    with ZipFile(package, "a") as archive:
        archive.writestr(f"geometry/{role}.step", data)
    return hashlib.sha256(data).hexdigest()


def test_shifted_equal_volume_and_empty(project):
    pytest.importorskip("build123d")
    from build123d import Box, Pos

    package, inspect = project
    box = Box(6, 4, 2)
    source = _step(package, "source", box)
    generated = _step(package, "generated", Pos(2, 0, 0) * box)
    before = package.read_bytes()
    result = inspect(compare_step_pair=True)
    assert package.read_bytes() == before
    for role, digest in (("source", source), ("generated", generated)):
        assert result[role] == dict(member=f"geometry/{role}.step", sha256=digest, volume_mm3=pytest.approx(48))
    for role, x in (("added", 3), ("removed", -3)):
        assert result[role]["volume_mm3"] == pytest.approx(16)
        assert result[role]["bounds_xyz_mm"]["min"] == pytest.approx([x, -2, -1])
        assert result[role]["bounds_xyz_mm"]["max"] == pytest.approx([x + 2, 2, 1])
    assert result["boolean_fuzzy_mm"] > 0

    create_package("pair", package, overwrite=True)
    for role in ("source", "generated"):
        _step(package, role, box)
    result = inspect(compare_step_pair=True)
    assert result["added"] == result["removed"] == dict(volume_mm3=0, bounds_xyz_mm=None)


def test_step_pair_errors(project):
    package, inspect = project
    for selector in (False, None, 1, "true", {}):
        error = inspect(compare_step_pair=selector)
        assert error["status"] == "error" and "must be true" in error["message"]
    for conflict in (dict(face_query={}), dict(displacement_peak_run="run_001")):
        error = inspect(compare_step_pair=True, **conflict)
        assert error["status"] == "error" and "Cannot combine" in error["message"]

def test_missing_cad_support(project, monkeypatch):
    import sys

    _, inspect = project
    monkeypatch.setitem(sys.modules, "app.runtime_registry.step_pair", None)
    error = inspect(compare_step_pair=True)
    assert error["status"] == "error" and "CAD" in error["message"]


def test_step_pair_invalid_members(project):
    pytest.importorskip("build123d")
    from build123d import Box, Compound, Pos

    package, inspect = project
    box = Box(6, 4, 2)
    _step(package, "source", box)
    assert "Missing geometry/generated.step" in inspect(compare_step_pair=True)["message"]
    with ZipFile(package, "a") as archive:
        archive.writestr("geometry/generated.step", b"invalid")
    assert inspect(compare_step_pair=True)["status"] == "error"
    with pytest.warns(UserWarning, match="Duplicate"):
        _step(package, "generated", box)
    assert "duplicate" in inspect(compare_step_pair=True)["message"]

    create_package("pair", package, overwrite=True)
    _step(package, "source", box)
    _step(package, "generated", Compound(children=[box, Pos(10, 0, 0) * box]))
    assert inspect(compare_step_pair=True)["status"] == "error"
