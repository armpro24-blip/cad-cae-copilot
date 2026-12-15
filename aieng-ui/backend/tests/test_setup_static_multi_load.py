"""cae.setup_static / cae.analyze_step take several forces acting together in one load case."""
from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("build123d")

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture()
def beam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A 200 x 20 x 10 mm beam imported from STEP; returns (runtime, project_id, step_path)."""
    from build123d import Align, Box, export_step

    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings

    monkeypatch.chdir(tmp_path)
    workspace = tmp_path / "workspace"
    create_app(Settings(platform_root=tmp_path / "platform", workspace_root=workspace,
                        data_root=tmp_path / "data", aieng_root=_WORKSPACE_ROOT / "aieng",
                        sample_step=workspace / "sample.step"))
    step = tmp_path / "beam.step"
    export_step(Box(200, 20, 10, align=(Align.MIN, Align.MIN, Align.MIN)), str(step))
    project_id = runtime.invoke_tool("aieng.create_project", {"name": "beam"})["id"]
    converted = runtime.invoke_tool("aieng.convert", {"project_id": project_id, "sourcePath": str(step)})
    assert converted["status"] != "error", converted
    return runtime, project_id, step


def _setup(runtime, project_id: str, load) -> dict:
    return runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": "left", "load": load})


def _loads_in_package(project_id: str, data_root: Path) -> list[dict]:
    package = next((data_root / "projects" / project_id).rglob("*.aieng"))
    with zipfile.ZipFile(package) as zf:
        return json.loads(zf.read("simulation/cae_imports/parsed_loads.json"))["loads"]


def test_one_load_keeps_the_single_object_shape(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, {"at": "right", "force_n": 100, "direction": "-Z"})
    assert out["status"] == "ok", out
    assert isinstance(out["resolved"]["load"], dict)
    assert out["load_share_basis"] == "single_face"


def test_forces_on_one_face_become_their_resultant(beam, tmp_path: Path) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 300, "direction": "-Z"},
        {"at": "right", "force_n": 400, "direction": "+Y"},
    ])
    assert out["status"] == "ok", out
    load = out["resolved"]["load"]
    assert isinstance(load, dict)                                   # one face set, one group
    assert load["total_force_n"] == pytest.approx(500.0)            # 3-4-5
    assert load["direction"] == pytest.approx([0.0, 0.8, -0.6])
    written = _loads_in_package(project_id, tmp_path / "data")
    assert len(written) == 1 and written[0]["value_n"] == pytest.approx(500.0)


def test_forces_on_different_faces_stay_separate(beam, tmp_path: Path) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 100, "direction": "-Z"},
        {"at": "top", "force_n": 50, "direction": "-Z"},
    ])
    assert out["status"] == "ok", out
    loads = out["resolved"]["load"]
    assert isinstance(loads, list) and len(loads) == 2
    assert loads[0]["face_pointers"] != loads[1]["face_pointers"]
    assert out["load_share_basis"] == ["single_face", "single_face"]
    written = _loads_in_package(project_id, tmp_path / "data")
    assert [w["id"] for w in written] == ["load_001", "load_002"]
    assert sorted(w["value_n"] for w in written) == pytest.approx([50.0, 100.0])


def test_a_bad_entry_is_named_by_its_index(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 100, "direction": "-Z"},
        {"at": "right", "force_n": 0, "direction": "-Z"},
    ])
    assert out["code"] == "zero_force" and "load[1]" in out["message"]


def test_forces_that_cancel_are_refused(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 100, "direction": "-Z"},
        {"at": "right", "force_n": 100, "direction": "+Z"},
    ])
    assert out["status"] == "error" and out["code"] == "zero_force"


def _ccx_available() -> bool:
    from app.simulation_runner import _find_ccx

    try:
        return bool(_find_ccx())
    except Exception:  # noqa: BLE001
        return False


def test_two_forces_superpose_on_a_real_solve(beam) -> None:
    """-Z and +Y on the free end: the tip moves by both deflections combined."""
    pytest.importorskip("gmsh")
    if not _ccx_available():
        pytest.skip("CalculiX is not runnable here")
    runtime, _, step = beam
    out = runtime.invoke_tool("cae.analyze_step", {
        "step_path": str(step), "material": "Al6061-T6", "fix": "left", "mesh_size_mm": 3,
        "load": [{"at": "right", "force_n": 100, "direction": "-Z"},
                 {"at": "right", "force_n": 100, "direction": "+Y"}]})
    assert out["status"] == "ok", out
    # Timoshenko, E = 69 GPa, G = E / 2.66: 2.3235 mm about the thin axis, 0.5855 mm about the wide one.
    expected = math.hypot(2.3235, 0.5855)
    tip = out["metrics"]["load_case_001"]["max_displacement"]["value"]
    assert tip == pytest.approx(expected, rel=0.05)
