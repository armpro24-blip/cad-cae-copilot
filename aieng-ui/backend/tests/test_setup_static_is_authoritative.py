"""`cae.setup_static` must solve what it says it bound.

It writes `simulation/cae_imports/parsed_*.json`. Every reader — the deck
generator first — prefers a non-empty `simulation/setup.yaml` (written by AI
preprocessing or a hand `cae.apply_setup_patch`): its materials always, its
loads/BCs whenever `cae_mapping.json` resolves their `target_feature`. Measured
before the fix on a 100 x 20 x 10 mm beam whose `setup.yaml` held steel and a
mapped 100 N tip load: `cae.setup_static` with Al6061-T6 and 200 N returned
`status: ok` echoing 200 N, and the deck carried `*CLOAD` summing to -100 N and
`*ELASTIC 210000, 0.3`. Nothing warned.
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from pathlib import Path

import pytest
import yaml

pytest.importorskip("build123d", reason="the setup resolves faces on real geometry")
pytest.importorskip("gmsh", reason="the deck is generated from a real mesh")

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
_CODE = (
    "from build123d import *\n"
    "BEAM_LENGTH = 100.0\n"
    "beam = Box(BEAM_LENGTH, 20, 10)\n"
    "beam.label = 'beam'\n"
    "result = Compound(children=[beam])\n"
)
_FOREIGN_SETUP = {
    "ai_generated": True,
    "materials": {"Steel": {"youngs_modulus_mpa": 210000, "poisson_ratio": 0.3}},
    "loads": [{"id": "load_tip", "target_feature": "tip", "type": "force",
               "value_n": 100.0, "direction": [0.0, 0.0, -1.0]}],
    "mesh": {"target_size_mm": 6.0},
}


def _setup(runtime, project_id: str, force_n: float) -> dict:
    return runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": "left",
        "load": {"at": "right", "force_n": force_n, "direction": "-Z"},
    })


def _rewrite(package: Path, change) -> None:
    with zipfile.ZipFile(package) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    change(members)
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, blob in members.items():
            zf.writestr(name, blob)


def _deck(package: Path, run_id: str) -> tuple[list[float], list[str]]:
    """Total `*CLOAD` force per axis and the `*ELASTIC` data lines."""
    with zipfile.ZipFile(package) as zf:
        deck = zf.read(f"simulation/runs/{run_id}/solver_input.inp").decode()
    total, in_cload = [0.0, 0.0, 0.0], False
    for line in deck.splitlines():
        if line.startswith("*"):
            in_cload = line.upper().startswith("*CLOAD")
        elif in_cload and line.strip():
            _node, dof, value = (part.strip() for part in line.split(","))
            total[int(dof) - 1] += float(value)
    return total, re.findall(r"\*ELASTIC[^\n]*\n([^\n]+)", deck)


@pytest.fixture(scope="module")
def replaced(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """Baseline 100 N setup, then a foreign setup.yaml, then setup_static with 200 N."""
    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings
    from app.main import default_project, save_project
    from app.project_io import project_dir

    root = tmp_path_factory.mktemp("authoritative")
    previous_cwd = Path.cwd()
    os.chdir(root)  # keep the geometry cache local to this run
    try:
        settings = Settings(
            platform_root=root / "platform", workspace_root=root / "workspace",
            data_root=root / "data", aieng_root=_WORKSPACE_ROOT / "aieng",
            sample_step=root / "workspace" / "sample.step",
        )
        create_app(settings)
        project_id = save_project(settings, default_project("authoritative"))["id"]
        built = runtime.invoke_tool("cad.execute_build123d", {"project_id": project_id, "code": _CODE})
        assert built["status"] == "ok", built
        package = project_dir(settings, project_id) / f"{project_id}.aieng"

        assert _setup(runtime, project_id, 100)["status"] == "ok"
        assert runtime.invoke_tool("cae.generate_mesh",
                                   {"project_id": project_id, "mesh_size_mm": 6})["status"] == "completed"
        deck = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id, "run_id": "run_001"})
        assert deck["status"] == "completed", deck

        def add_foreign_setup(members: dict[str, bytes]) -> None:
            # What a pre-rename AI preprocessing run leaves: setup.yaml plus a
            # mapping that resolves its `target_feature` to the tip face's NSET.
            mapping = json.loads(members["simulation/cae_mapping.json"])
            tip = next(m for m in mapping["mappings"] if m["cae_entity"] == "LOAD_001")
            mapping["mappings"].append({"cae_entity": "NS_TIP", "face_ids": tip["face_ids"],
                                        "maps_to": {"feature_id": "tip", "role": "load_application"}})
            members["simulation/cae_mapping.json"] = json.dumps(mapping).encode()
            members["simulation/setup.yaml"] = yaml.safe_dump(_FOREIGN_SETUP).encode()
            manifest = json.loads(members["manifest.json"])
            manifest.setdefault("resources", {}).setdefault("simulation", {})["setup"] = "simulation/setup.yaml"
            members["manifest.json"] = json.dumps(manifest).encode()

        _rewrite(package, add_foreign_setup)
        response = _setup(runtime, project_id, 200)
        assert response["status"] == "ok", response
        deck = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id, "run_id": "run_002"})
        assert deck["status"] == "completed", deck
        return {"package": package, "response": response, "deck": _deck(package, "run_002")}
    finally:
        os.chdir(previous_cwd)


def test_the_deck_carries_the_load_setup_static_bound(replaced) -> None:
    total, _elastic = replaced["deck"]
    assert total[2] == pytest.approx(-200.0, rel=1e-6), total
    assert total[0] == pytest.approx(0.0, abs=1e-6) and total[1] == pytest.approx(0.0, abs=1e-6)


def test_the_deck_carries_the_material_setup_static_bound(replaced) -> None:
    _total, elastic = replaced["deck"]
    modulus = replaced["response"]["resolved"]["material"]["elastic"]["youngs_modulus"]
    assert len(elastic) == 1, elastic
    assert float(elastic[0].split(",")[0]) == pytest.approx(modulus), (elastic, modulus)
    assert modulus != pytest.approx(210000)


def test_the_replacement_is_reported(replaced) -> None:
    response = replaced["response"]
    assert response["replaced_setup_yaml"] == sorted(_FOREIGN_SETUP)
    assert any("simulation/setup.yaml" in w and "loads" in w and "materials" in w
               for w in response["warnings"]), response["warnings"]
    assert "simulation/setup.yaml" not in response["written_artifacts"]


def test_the_package_no_longer_holds_or_indexes_the_old_setup(replaced) -> None:
    with zipfile.ZipFile(replaced["package"]) as zf:
        assert "simulation/setup.yaml" not in zf.namelist()
        manifest = json.loads(zf.read("manifest.json"))
    assert "simulation/setup.yaml" not in json.dumps(manifest.get("resources") or {})


def test_the_setup_read_back_reports_the_new_load(replaced) -> None:
    """`setup_description` reads through the same precedence as the deck."""
    from app.runtime_registry.cae import _describe_cae_setup

    lines = _describe_cae_setup(replaced["package"])
    load_lines = [line for line in lines if line.startswith("load")]
    assert load_lines and all("200" in line for line in load_lines), lines


def test_without_a_setup_yaml_nothing_is_reported_replaced(replaced) -> None:
    """The ordinary call (no foreign setup) carries no replacement and no warning."""
    from app import runtime

    project_id = replaced["package"].stem
    again = _setup(runtime, project_id, 200)
    assert again["status"] == "ok" and again["replaced_setup_yaml"] is None
    assert not any("setup.yaml" in w for w in again["warnings"])


@pytest.mark.parametrize(("document", "sections", "listed"), [
    (b"", [], "none, empty document"),
    (b"mesh:\n  target_size_mm: 6.0\n", ["mesh"], "sections: mesh"),
])
def test_a_setup_yaml_without_physics_is_not_said_to_supply_it(replaced, document, sections, listed) -> None:
    """An empty or mesh-only setup.yaml is reported as what it held, not as material and loads."""
    from app import runtime

    package = replaced["package"]
    _rewrite(package, lambda members: members.__setitem__("simulation/setup.yaml", document))
    response = _setup(runtime, package.stem, 200)
    assert response["status"] == "ok", response
    assert response["replaced_setup_yaml"] == sections
    warning = next(w for w in response["warnings"] if "simulation/setup.yaml" in w)
    assert listed in warning and "held no materials, loads or boundary conditions" in warning, warning
    assert "would have used" not in warning, warning


def test_a_load_replaced_by_gravity_does_not_block_the_next_solve(tmp_path: Path, monkeypatch) -> None:
    """The force's face set outlived it, and removing its part then refused every deck."""
    from app import runtime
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
        result = runtime.invoke_tool(tool, {"project_id": pid, **inp})
        assert result.get("status") in ("ok", "completed"), result
        return result

    call("cad.execute_build123d", thumbnail=False, code=(
        "from build123d import *\n"
        "foot = Box(60, 40, 10)\nfoot.label = 'foot'\n"
        "arm = Pos(0, 0, 15) * Box(20, 20, 20)\narm.label = 'arm'\n"
        "result = Compound(children=[foot, arm])\n"))
    setup = {"material": "Al6061-T6", "fix": "foot bottom"}
    call("cae.setup_static", **setup, load={"at": "arm top", "force_n": 100, "direction": "-Z"})
    call("cae.generate_mesh", mesh_size_mm=8)
    call("cae.generate_solver_input", run_id="run_001")
    call("cae.setup_static", **setup, load={"type": "gravity", "direction": "-Z"})
    call("cad.remove_part", label="arm")
    call("cae.generate_mesh", mesh_size_mm=8)
    call("cae.generate_solver_input", run_id="run_002")

    call("cad.execute_build123d", mode="append", thumbnail=False, code=(
        "from build123d import *\n"
        "arm = Pos(0, 0, 15) * Box(20, 20, 20)\narm.label = 'arm'\n"
        "result = Compound(children=[previous_result, arm])\n"))
    call("cae.setup_static", **setup, load={"at": "arm top", "force_n": 100, "direction": "-Z"})
    call("cad.remove_part", label="arm")
    call("cae.generate_mesh", mesh_size_mm=8)
    refused = runtime.invoke_tool("cae.generate_solver_input", {"project_id": pid, "run_id": "run_003"})
    assert refused["status"] == "error"
    assert "'arm' is no longer in the model. Parts: foot" in refused["message"]
