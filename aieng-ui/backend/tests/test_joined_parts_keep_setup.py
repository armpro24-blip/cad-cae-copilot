"""Joining parts keeps the loads and supports set on them; removing a part does not."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("build123d")
pytest.importorskip("gmsh")

from app import runtime  # noqa: E402

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]

# The arm stands in the corner of the L-shaped foot, inside its bounding box.
_TWO_PARTS = (
    "from build123d import *\n"
    "foot = Box(60, 40, 10) + Pos(-25, 0, 15) * Box(10, 40, 40)\nfoot.label = 'foot'\n"
    "arm = Pos(5, 0, 15) * Box(20, 20, 20)\narm.label = 'arm'\n"
    "result = Compound(children=[foot, arm])\n"
)
_JOIN = (
    "from build123d import *\n"
    "top = next(f for f in previous_result.faces() if abs(f.center().Z - 25) < 1e-6 and f.normal_at().Z > 0.99)\n"
    "result = previous_result + extrude(top, 2)\n"
)


@pytest.fixture
def stand(tmp_path, monkeypatch):
    from app.app_factory import create_app
    from app.config import Settings
    from app.main import default_project, save_project

    monkeypatch.chdir(tmp_path)
    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data", aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=tmp_path / "workspace" / "sample.step",
    )
    create_app(settings)
    pid = save_project(settings, default_project("stand"))["id"]

    def call(tool: str, **inp) -> dict:
        return runtime.invoke_tool(tool, {"project_id": call.project_id, **inp})

    def package(member: str) -> dict:
        path = next((settings.projects_root / call.project_id).rglob("*.aieng"))
        with zipfile.ZipFile(path) as zf:
            return json.loads(zf.read(member))

    call.package, call.project_id = package, pid
    assert call("cad.execute_build123d", thumbnail=False, code=_TWO_PARTS)["status"] == "ok"
    return call


def _setup(call) -> None:
    done = call("cae.setup_static", material="Al6061-T6", fix="foot bottom",
                load={"at": "arm top", "force_n": 100, "direction": "-Z"})
    assert done["status"] == "ok", done


def _edit(call, code: str) -> dict:
    done = call("cad.execute_build123d", mode="append", thumbnail=False, code=code)
    assert done["status"] == "ok", done
    return done


def _deck(call) -> dict:
    assert call("cae.generate_mesh", mesh_size_mm=8)["status"] == "completed"
    return call("cae.generate_solver_input", run_id="run_001")


# `arm top` names a part that is gone, so the load is found by its face: one of the same
# type, direction and area. A second edit before the solve must not lose the record.
@pytest.mark.parametrize("then", [None, "result = previous_result - Pos(20, 15, 0) * Cylinder(2, 40)\n"])
def test_joined_parts_keep_their_load_and_support(stand, then) -> None:
    _setup(stand)
    joined = _edit(stand, _JOIN)
    assert [sorted(parts) for parts in joined["parts_joined"].values()] == [["arm", "foot"]]
    if then:
        assert "parts_joined" not in _edit(stand, "from build123d import *\n" + then)

    deck = _deck(stand)
    assert deck["status"] == "completed", deck
    told = [w for w in deck["warnings"] if "joined" in w]
    assert any("'arm'" in w for w in told) and any("'foot'" in w for w in told)

    faces = {e["id"]: e for e in stand.package("geometry/topology_map.json")["entities"] if e["type"] == "face"}
    held = {m["maps_to"]["role"]: faces[m["face_ids"][0]]["bounding_box"]
            for m in stand.package("simulation/cae_mapping.json")["mappings"]}
    assert held["load_application"] == pytest.approx([-5, -10, 27, 15, 10, 27], abs=1e-3)
    assert held["fixed_support"] == pytest.approx([-30, -20, -5, 30, 20, -5], abs=1e-3)

    # Confirmed once: the setup now belongs to the joined part.
    assert not [w for w in stand("cae.generate_solver_input", run_id="run_002")["warnings"] if "joined" in w]


def test_parts_without_names_keep_their_setup_when_cut_and_then_joined(stand, tmp_path) -> None:
    """The cut labelled both parts "ASSEMBLY", and the join then looked for parts without a name."""
    from build123d import Box, Compound, Pos, export_step

    foot = Box(60, 40, 10) + Pos(-25, 0, 15) * Box(10, 40, 40)
    parts = [Compound(children=[part]) for part in (foot, Pos(5, 0, 15) * Box(20, 20, 20))]
    export_step(Compound(children=parts), str(tmp_path / "bare.step"))
    stand.project_id = runtime.invoke_tool("aieng.create_project", {"name": "bare"})["id"]
    assert stand("aieng.convert", sourcePath=str(tmp_path / "bare.step"))["status"] in ("ok", "completed")
    done = stand("cae.setup_static", material="Al6061-T6", fix="largest bottom",
                 load={"at": "largest top", "force_n": 100, "direction": "-Z"})
    assert done["status"] == "ok", done
    _edit(stand, "from build123d import *\nresult = previous_result - Pos(5, 0, 0) * Cylinder(2, 80)\n")
    _edit(stand, _JOIN)
    deck = _deck(stand)
    assert deck["status"] == "completed", deck


def test_a_removed_part_inside_the_box_of_another_still_refuses(stand) -> None:
    _setup(stand)
    done = _edit(stand, (
        "from build123d import *\n"
        "foot = next(c for c in previous_result.children if c.label == 'foot')\n"
        "result = foot - Pos(20, 15, 0) * Cylinder(2, 40)\nresult.label = 'foot'\n"))
    assert "parts_joined" not in done
    refused = _deck(stand)
    assert refused["status"] == "error"
    assert "'arm' is no longer in the model" in refused["message"]


def test_joining_parts_of_different_materials_refuses(stand) -> None:
    assert stand("set_part_material", part_name="arm", material_name="Steel-316L")["status"] == "ok"
    _setup(stand)
    _edit(stand, _JOIN)
    refused = _deck(stand)
    assert refused["code"] == "part_material_mismatch", refused
    assert "arm: Steel-316L" in refused["message"] and "foot: Al6061-T6" in refused["message"]
