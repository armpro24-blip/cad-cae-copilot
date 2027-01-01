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
def beam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request):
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
    align = (Align.MIN, Align.MIN, Align.MIN)
    shape = Box(200, 20, 10, align=align)
    if getattr(request, "param", None) == "split":
        shape -= Box(5, 6, 10, align=align).translate((0, 4, 0))
    export_step(shape, str(step))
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


@pytest.mark.parametrize("beam", ["split"], indirect=True)
@pytest.mark.parametrize("edited", [False, True])
def test_static_setup_handoff(beam, tmp_path: Path, edited: bool) -> None:
    from app.project_io import write_artifact_to_package

    runtime, project_id, _ = beam
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    paths = ("README_FOR_AI.md", "ai/summary.md")
    with zipfile.ZipFile(package) as zf:
        assert b"no simulation intent" in zf.read(paths[0])
        for path in paths:
            assert b"No imported CAE deck scaffold" in zf.read(path)
    if edited:
        notes = tmp_path / "notes.md"
        notes.write_bytes(b"Manual review notes")
        write_artifact_to_package(package, paths[0], notes)

    out = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": "right",
        "load": {"at": "all outermost left faces", "force_n": 100, "direction": "+X"},
    })
    assert out["status"] == "ok", out
    with zipfile.ZipFile(package) as zf:
        loads = json.loads(zf.read("simulation/cae_imports/parsed_loads.json"))["loads"]
        assert len(loads) == 2 and len({row["load_group"] for row in loads}) == 1
        if edited:
            assert zf.read(paths[0]) == notes.read_bytes()
            assert any("preserved" in warning for warning in out["warnings"])
            return
        for path in paths:
            text = zf.read(path).decode()
            assert "cae.setup_static" in text
            for kind in ("materials", "boundary_conditions", "loads"):
                assert f"simulation/cae_imports/parsed_{kind}.json" in text
            assert "load_group" in text and "total_force_n" in text
            assert "no simulation intent" not in text and "no analysis intent" not in text
            assert "No imported CAE deck scaffold" not in text
            assert "provide_simulation_setup" not in text


def test_one_load_keeps_the_single_object_shape(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, {"at": "right", "force_n": 100, "direction": "-Z"})
    assert out["status"] == "ok", out
    assert isinstance(out["resolved"]["load"], dict)
    assert out["load_share_basis"] == "single_face"


def test_named_and_explicit_face_setups_validate(beam, tmp_path: Path) -> None:
    from aieng.validate import validate_package

    runtime, project_id, _ = beam
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))

    def setup(fix, force, pressure):
        out = runtime.invoke_tool("cae.setup_static", {
            "project_id": project_id, "material": "Al6061-T6", "fix": fix,
            "load": [{"at": force, "force_n": 100, "direction": "-Z"},
                     {"at": pressure, "type": "pressure", "pressure_mpa": 2}],
        })
        assert out["status"] == "ok", out
        report = validate_package(package)
        assert report.ok, [m.text for m in report.messages if "FAIL" in str(m.level)]
        with zipfile.ZipFile(package) as zf:
            return [entry for kind in ("boundary_conditions", "loads")
                    for entry in json.loads(zf.read(f"simulation/cae_imports/parsed_{kind}.json"))[kind]]

    named = setup("left", "right", "top")
    assert [entry["target_selector"] for entry in named] == ["left", "right", "top"]
    targets = [entry["target"] for entry in named]
    explicit = setup(*[[target] for target in targets])
    assert [entry["target"] for entry in explicit] == targets
    assert all("target_selector" not in entry for entry in explicit)


@pytest.mark.parametrize("beam", ["split"], indirect=True)
def test_all_outermost_left_faces_persist_as_fixed_pads(beam, tmp_path: Path) -> None:
    from app.project_io import validate_cae_topology_references
    from app.simulation_runner import normalize_cae_bindings

    runtime, project_id, _ = beam
    phrase = "all outermost left faces"
    out = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": phrase,
        "load": {"at": "right", "force_n": 100, "direction": "-Z"},
    })
    assert out["status"] == "ok", out
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    normalize_cae_bindings(package)
    validation = validate_cae_topology_references(package)
    assert validation["valid"], validation["warnings"]
    with zipfile.ZipFile(package) as zf:
        entities = json.loads(zf.read("geometry/topology_map.json"))["entities"]
        bcs = json.loads(zf.read("simulation/cae_imports/parsed_boundary_conditions.json"))["boundary_conditions"]
        mappings = json.loads(zf.read("simulation/cae_mapping.json"))["mappings"]
    faces = {e["id"]: e for e in entities if e["type"] == "face"}
    bound = {m["cae_entity"]: m["face_ids"] for m in mappings}
    assert [bc["target_selector"] for bc in bcs if bc["type"] == "fixed"] == [phrase, phrase]
    pads = [faces[fid] for bc in bcs for fid in bound[bc["target"]]]
    assert sorted(p["area"] for p in pads) == pytest.approx([40, 100])
    assert all(abs(p["bounding_box"][3]) < 1e-6 for p in pads)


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


@pytest.mark.parametrize("case", ["same", "moved", "fewer", "invalid"])
def test_a_resolved_setup_replaces_a_stale_mapping(beam, tmp_path: Path, case: str) -> None:
    from app.project_io import validate_cae_topology_references
    from app.simulation_runner import normalize_cae_bindings

    runtime, project_id, _ = beam
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    path = "simulation/cae_mapping.json"

    def mapping():
        with zipfile.ZipFile(package) as zf:
            return json.loads(zf.read(path))

    loads = [{"at": "right", "force_n": 55, "direction": "-Z"},
             {"at": "top", "force_n": 35, "direction": "-Z"}]
    assert _setup(runtime, project_id, loads)["status"] == "ok"
    normalize_cae_bindings(package)
    stale = {"stale": True, "stale_reason": "CAD edit", "stale_at": "2025-01-01T00:00:00Z",
             "topology_hash_at_stale": "0" * 64}
    patch = runtime.invoke_tool("cae.apply_setup_patch", {
        "project_id": project_id,
        "patches": [{"action_type": "create_file", "path": path, "content": {**mapping(), **stale}}],
    })
    assert patch["status"] == "ok", patch
    if case == "fewer":
        loads.pop()
    elif case == "invalid":
        loads[1]["at"] = "@face:missing"
    elif case == "moved":
        loads[1]["at"] = "bottom"
    result = _setup(runtime, project_id, loads)
    assert result["status"] == ("needs_user_input" if case == "invalid" else "ok"), result
    doc = mapping()
    if case == "invalid":
        assert stale.items() <= doc.items()
        return
    assert not stale.keys() & doc.keys()
    assert validate_cae_topology_references(package)["hash_status"] == "ok"
    resolved = result["resolved"]
    bound = resolved["load"] if isinstance(resolved["load"], list) else [resolved["load"]]
    expected = [entry["face_pointers"][0][6:] for entry in [resolved["fix"], *bound]]
    assert [row["face_ids"] for row in doc["mappings"]] == [[fid] for fid in expected]


def test_a_bad_entry_is_named_by_its_index(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 100, "direction": "-Z"},
        {"at": "right", "force_n": 0, "direction": "-Z"},
    ])
    assert out["code"] == "zero_force" and "load[1]" in out["message"]


@pytest.mark.parametrize("load", [
    {"at": "left", "force_n": 100, "direction": "-Z"},
    {"at": "left", "type": "pressure", "pressure_mpa": 2},
    [{"at": "right", "force_n": 100, "direction": "-Z"}, {"at": "left", "force_n": 100, "direction": "-Z"}],
])
def test_a_load_on_the_fixed_face_is_refused(beam, load) -> None:
    """It solved to 0 mm and 0 MPa, reported as a normal result."""
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, load)
    assert out["status"] == "error" and out["code"] == "load_on_fixed_face"
    assert ("load[1]" if isinstance(load, list) else "load acts on @face:") in out["message"]


def test_a_load_on_a_sliding_support_is_allowed(beam) -> None:
    runtime, project_id, _ = beam
    out = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6",
        "fix": ["left", {"at": "bottom", "type": "sliding"}],
        "load": {"at": "bottom", "force_n": 100, "direction": "+X"}})
    assert out["status"] == "ok", out


@pytest.mark.parametrize(("load", "named"), [
    ({"at": "right", "force_n": 100, "dir": "+X"}, "dir"),  # was ignored, and the force acted along -Z
    ({"at": "right", "force_kn": 1}, "force_kn"),
])
def test_an_unknown_load_key_is_named(beam, load, named) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, load)
    assert out["code"] == "bad_load" and f"has no key {named}." in out["message"]


@pytest.mark.parametrize(("words", "vector"), [
    ("downwards", [0, 0, -1]), ("towards the left", [-1, 0, 0]), ("向右", [1, 0, 0]),
])
def test_directions_in_everyday_words(beam, tmp_path: Path, words, vector) -> None:
    runtime, project_id, _ = beam
    assert _setup(runtime, project_id, {"at": "right", "force_n": 100, "direction": words})["status"] == "ok"
    assert _loads_in_package(project_id, tmp_path / "data")[0]["direction"] == vector


def test_a_material_may_differ_in_spelling_but_not_in_temper(beam, tmp_path: Path) -> None:
    runtime, project_id, _ = beam

    def setup(material):
        return runtime.invoke_tool("cae.setup_static", {
            "project_id": project_id, "material": material, "fix": "left",
            "load": {"at": "right", "force_n": 100, "direction": "-Z"}})

    assert setup("aluminium 6061 T6")["status"] == "ok"
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    with zipfile.ZipFile(package) as zf:
        [material] = json.loads(zf.read("simulation/cae_imports/parsed_materials.json"))["materials"]
    assert material["name"] == "Al6061-T6"
    refused = setup("6061")
    assert refused["code"] == "material_not_found" and "Al6061-T6 (yield 276 MPa)" in refused["message"]
    assert "Al6061-T6" not in setup("stainless steel")["message"]
    assert "Call list_materials" in setup("unobtainium")["message"]
    # The impact class does not change the strength; the strength class does.
    assert setup("S235JR")["status"] == setup("steel S355 J2+N")["status"] == "ok"
    assert setup("S275")["code"] == "material_not_found"


@pytest.mark.parametrize(("wrong", "named"), [
    ({"density_kg_m3": 7.85}, "density is 7.85"),                 # g/cm³: gravity was 1000x too small
    ({"youngs_modulus_mpa": 210}, "Young's modulus is 210 MPa"),  # GPa
    ({"poisson_ratio": 0.5}, "poisson_ratio is 0.5"),             # CalculiX stops on it
])
def test_an_impossible_material_value_is_refused(beam, wrong, named) -> None:
    runtime, project_id, _ = beam
    steel = {"name": "steel", "youngs_modulus_mpa": 210000, "poisson_ratio": 0.3, "density_kg_m3": 7850}
    rubber = {"name": "rubber", "youngs_modulus_mpa": 5, "poisson_ratio": 0.49, "density_kg_m3": 1100}

    def setup(material):
        return runtime.invoke_tool("cae.setup_static", {
            "project_id": project_id, "material": material, "fix": "left",
            "load": {"at": "right", "force_n": 100, "direction": "-Z"}})

    assert setup(steel)["status"] == setup(rubber)["status"] == "ok"
    out = setup({**steel, **wrong})
    assert out["code"] == "material_impossible" and named in out["message"]


def test_a_setup_without_a_load_does_not_keep_the_earlier_one(beam) -> None:
    """The response said "load: NONE" while the earlier 1000 N was solved."""
    pytest.importorskip("gmsh")
    runtime, project_id, _ = beam
    assert _setup(runtime, project_id, {"at": "right", "force_n": 1000, "direction": "-Z"})["status"] == "ok"
    out = _setup(runtime, project_id, None)
    assert out["status"] == "ok" and any("earlier setup were removed" in w for w in out["warnings"])
    runtime.invoke_tool("cae.generate_mesh", {"project_id": project_id, "mesh_size_mm": 10})
    deck = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id, "run_id": "run_001"})
    assert deck["status"] == "error" and "missing required setup: loads" in json.dumps(deck)


def test_a_thermal_analysis_without_a_temperature_is_refused_before_the_solve(beam) -> None:
    pytest.importorskip("gmsh")
    runtime, project_id, _ = beam
    setup = {"project_id": project_id, "material": "Al6061-T6", "fix": "left"}
    out = runtime.invoke_tool("cae.setup_static", {**setup, "analysis_type": "thermal"})
    assert out["code"] == "missing_temperature", out
    # A setup patched to thermal bypasses that check and meets the deck's own.
    assert runtime.invoke_tool("cae.setup_static", {
        **setup, "load": {"at": "right", "force_n": 1, "direction": "-Z"}})["status"] == "ok"
    patched = runtime.invoke_tool("cae.apply_setup_patch", {"project_id": project_id, "patches": [{
        "action_type": "merge_object", "path": "simulation/solver_settings.json",
        "value": {"analysis_type": "thermal"}}]})
    assert patched["status"] in ("ok", "completed"), patched
    runtime.invoke_tool("cae.generate_mesh", {"project_id": project_id, "mesh_size_mm": 10})
    deck = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id, "run_id": "run_001"})
    assert deck["status"] == "error" and "needs a temperature or convection on at least one face" in json.dumps(deck)


def test_an_unavailable_analysis_is_refused_at_setup(beam) -> None:
    runtime, project_id, _ = beam
    out = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": "left", "analysis_type": "fatigue",
        "load": {"at": "right", "force_n": 100, "direction": "-Z"}})
    assert out["code"] == "unsupported_analysis_type" and "static" in out["message"]


def test_forces_that_cancel_are_refused(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 100, "direction": "-Z"},
        {"at": "right", "force_n": 100, "direction": "+Z"},
    ])
    assert out["status"] == "error" and out["code"] == "zero_force"


@pytest.mark.parametrize(("analysis", "count"), [("modal", 3), ("frequency", None)])
def test_modal_setup_to_deck(beam, tmp_path, analysis, count) -> None:
    pytest.importorskip("gmsh")
    runtime, project_id, _ = beam
    args = {"project_id": project_id, "material": "Al6061-T6", "fix": "left", "analysis_type": analysis}
    if count is not None:
        args["num_modes"] = count
    setup = runtime.invoke_tool("cae.setup_static", args)
    assert setup["status"] == "ok", setup
    mesh = runtime.invoke_tool("cae.generate_mesh", {"project_id": project_id, "mesh_size_mm": 6})
    assert mesh["status"] == "completed", mesh
    result = runtime.invoke_tool("cae.generate_solver_input", {"project_id": project_id, "run_id": "run_001"})
    assert result["status"] == "completed", result
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    with zipfile.ZipFile(package) as zf:
        lines = zf.read("simulation/runs/run_001/solver_input.inp").decode().splitlines()
    assert "*BOUNDARY" in lines and "*DENSITY" in lines
    assert lines[lines.index("*FREQUENCY, STORAGE=YES") + 1] == str(count or 10)


def test_modal_controls_before_writing(beam, tmp_path) -> None:
    runtime, project_id, _ = beam
    args = {"project_id": project_id, "material": "Al6061-T6", "fix": "left", "analysis_type": "modal"}
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    before = package.read_bytes()
    for bad in (0, 101, True, 2.5, "3", None):
        result = runtime.invoke_tool("cae.setup_static", {**args, "num_modes": bad})
        assert result["code"] == "invalid_num_modes", (bad, result)
    steel = {"youngs_modulus_mpa": 210000, "poisson_ratio": 0.3}
    for overrides, code in [
        ({"analysis_type": "static", "num_modes": 3}, "invalid_num_modes"),
        ({"material": steel}, "material_incomplete"),
        ({"material": {**steel, "density_kg_m3": 0}}, "material_incomplete"),
        ({"material": {**steel, "density_kg_m3": True}}, "material_incomplete"),
        ({"fix": []}, "missing_fix"),
    ]:
        result = runtime.invoke_tool("cae.setup_static", {**args, **overrides})
        assert result["code"] == code, result
    assert package.read_bytes() == before
    for n in (1, 100):
        result = runtime.invoke_tool("cae.setup_static", {**args, "num_modes": n})
        assert result["status"] == "ok", result


def test_modal_partial_support_warns(beam) -> None:
    runtime, project_id, _ = beam
    result = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "analysis_type": "modal",
        "fix": {"at": "left", "type": "symmetry"},
    })
    assert result["status"] == "ok", result
    assert any("rigid-body" in warning for warning in result["warnings"])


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


def test_an_empty_load_list_is_refused_not_run_unloaded(beam) -> None:
    runtime, project_id, _ = beam
    assert _setup(runtime, project_id, [])["code"] == "bad_load"


def _retire_load_face(package: Path, selectors: list[str]) -> None:
    """Bind the load's NSET to a face id that no longer exists, as a geometry edit would."""
    import shutil

    tmp = package.with_suffix(".tmp")
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "simulation/cae_imports/parsed_loads.json":
                doc = json.loads(data)
                for load in doc["loads"]:
                    load["target_selectors"] = selectors
                data = json.dumps(doc).encode()
            elif info.filename == "simulation/cae_mapping.json":
                doc = json.loads(data)
                for m in doc["mappings"]:
                    if m.get("cae_entity", "").startswith("LOAD"):
                        m["face_ids"] = ["face_999"]
                        m.pop("face_signatures", None)
                data = json.dumps(doc).encode()
            dst.writestr(info, data)
    shutil.move(tmp, package)


@pytest.mark.parametrize("second, rebinds", [("+X", True), ("top", False)])
def test_a_resultant_follows_an_edit_only_if_every_phrase_agrees(beam, tmp_path: Path,
                                                                 second: str, rebinds: bool) -> None:
    from app.simulation_runner import normalize_cae_bindings

    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": "right", "force_n": 300, "direction": "-Z"},
        {"at": "+X", "force_n": 400, "direction": "+Y"},      # the same face, in other words
    ])
    assert out["status"] == "ok", out
    written = _loads_in_package(project_id, tmp_path / "data")
    assert len(written) == 1 and written[0]["target_selectors"] == ["right", "+X"]
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    normalize_cae_bindings(package)                          # bound to an NSET, as before any solve
    # After the edit the second phrase still names the same face, or now names another.
    _retire_load_face(package, ["right", second])
    rebound = normalize_cae_bindings(package)["rebound_from_selector"]
    if rebinds:
        assert [r["selectors"] for r in rebound] == [["right", "+X"]]
    else:
        assert rebound == []


def test_a_resultant_from_face_lists_refuses_a_rebind(beam, tmp_path: Path) -> None:
    """A list of faces is not a phrase that can be re-resolved: no signature guess either."""
    from app.simulation_runner import normalize_cae_bindings

    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": ["right"], "force_n": 300, "direction": "-Z"},
        {"at": ["+X"], "force_n": 400, "direction": "+Y"},
    ])
    assert out["status"] == "ok", out
    written = _loads_in_package(project_id, tmp_path / "data")
    assert written[0]["target_selectors"] == [None, None]
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    normalize_cae_bindings(package)
    _retire_load_face(package, [None, None])
    assert normalize_cae_bindings(package)["rebound_from_selector"] == []


def test_a_refused_resultant_keeps_its_set_when_a_restraint_shares_it(beam, tmp_path: Path) -> None:
    """The support recovers its face; the refused load must not ride along on the shared set."""
    from app.simulation_runner import normalize_cae_bindings

    runtime, project_id, _ = beam
    out = runtime.invoke_tool("cae.setup_static", {
        "project_id": project_id, "material": "Al6061-T6", "fix": {"at": "right", "type": "sliding"}, "load": [
            {"at": "right", "force_n": 300, "direction": "-Z"},
            {"at": "+X", "force_n": 400, "direction": "+Y"}]})
    assert out["status"] == "ok", out
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    normalize_cae_bindings(package)
    with zipfile.ZipFile(package) as zf:
        load_set = json.loads(zf.read("simulation/cae_imports/parsed_loads.json"))["loads"][0]["target"]
        mapping = json.loads(zf.read("simulation/cae_mapping.json"))["mappings"]
    right_face = next(m["face_ids"] for m in mapping if m["cae_entity"] == load_set)
    # Retire the shared set's face; the load's phrases now disagree ("top" is another face).
    import shutil

    tmp = package.with_suffix(".tmp")
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "simulation/cae_imports/parsed_loads.json":
                doc = json.loads(data)
                doc["loads"][0]["target_selectors"] = ["right", "top"]
                data = json.dumps(doc).encode()
            elif info.filename == "simulation/cae_mapping.json":
                doc = json.loads(data)
                for m in doc["mappings"]:
                    if m["face_ids"] == right_face:
                        m["face_ids"] = ["face_999"]
                        m.pop("face_signatures", None)
                data = json.dumps(doc).encode()
            dst.writestr(info, data)
    shutil.move(tmp, package)
    normalize_cae_bindings(package)
    with zipfile.ZipFile(package) as zf:
        loads = json.loads(zf.read("simulation/cae_imports/parsed_loads.json"))["loads"]
        bcs = json.loads(zf.read("simulation/cae_imports/parsed_boundary_conditions.json"))["boundary_conditions"]
        mapping = {m["cae_entity"]: m["face_ids"] for m in json.loads(zf.read("simulation/cae_mapping.json"))["mappings"]}
    assert mapping[bcs[0]["target"]] == right_face          # the support recovered its face
    assert mapping[loads[0]["target"]] == ["face_999"]      # the refused load did not follow it


def test_two_face_list_groups_are_re_split_by_area_each_on_their_own(beam, tmp_path: Path) -> None:
    """Same total and direction, no phrase: each split still follows its own faces' areas."""
    import shutil

    from app.simulation_runner import normalize_cae_bindings

    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, [
        {"at": ["top", "right"], "force_n": 100, "direction": "-Z"},    # 4000 + 200 mm²
        {"at": ["front", "back"], "force_n": 100, "direction": "-Z"},   # 2000 + 2000 mm²
    ])
    assert out["status"] == "ok", out
    written = _loads_in_package(project_id, tmp_path / "data")
    first = [w for w in written if w["load_group"] == written[0]["load_group"]]
    assert len(first) == 2 and {w["load_group"] for w in written} != {written[0]["load_group"]}
    authored = {w["id"]: w["value_n"] for w in first}
    # An edit that changed nothing but the stored split of the first group.
    package = next((tmp_path / "data" / "projects" / project_id).rglob("*.aieng"))
    tmp = package.with_suffix(".tmp")
    with zipfile.ZipFile(package) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "simulation/cae_imports/parsed_loads.json":
                doc = json.loads(data)
                for load in doc["loads"]:
                    if load["id"] in authored:
                        load["value_n"] = 50.0
                data = json.dumps(doc).encode()
            dst.writestr(info, data)
    shutil.move(tmp, package)
    normalize_cae_bindings(package)
    after = {w["id"]: w["value_n"] for w in _loads_in_package(project_id, tmp_path / "data")}
    assert {i: after[i] for i in authored} == pytest.approx(authored)


@pytest.mark.skipif(not _ccx_available(), reason="CalculiX is not installed")
def test_the_pipeline_says_when_the_peak_is_above_yield(beam) -> None:
    pytest.importorskip("gmsh")
    runtime, project_id, _ = beam

    def solve(force_n):
        assert _setup(runtime, project_id, {"at": "right", "force_n": force_n, "direction": "-Z"})["status"] == "ok"
        out = runtime.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id, "mesh_size_mm": 10})
        assert out["status"] == "ok", out
        return out["yield_check"]

    within, over = solve(10), solve(10000)
    assert within["yield_mpa"] == over["yield_mpa"] == 276
    assert within["ratio"] > 1 and "note" not in within
    assert over["ratio"] == pytest.approx(within["ratio"] / 1000, rel=0.01) and "above yield" in over["note"]


@pytest.mark.skipif(not _ccx_available(), reason="CalculiX is not installed")
def test_a_new_setup_with_fewer_supports_and_loads_solves_like_a_fresh_one(beam) -> None:
    """After a solve, removing a support or a load was refused as "Failed to write"."""
    pytest.importorskip("gmsh")
    runtime, used, step = beam
    fresh = runtime.invoke_tool("aieng.create_project", {"name": "fresh"})["id"]
    runtime.invoke_tool("aieng.convert", {"project_id": fresh, "sourcePath": str(step)})

    def solve(project_id, fix, load):
        setup = runtime.invoke_tool("cae.setup_static", {
            "project_id": project_id, "material": "Al6061-T6", "fix": fix, "load": load})
        assert setup["status"] == "ok", setup
        out = runtime.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id, "mesh_size_mm": 10})
        assert out["status"] == "ok", out
        return out["metrics"]

    end = {"at": "right", "force_n": 100, "direction": "-Z"}
    solve(used, ["bottom", "left"], [{"at": "top", "force_n": 50, "direction": "-Z"}, end])
    assert solve(used, "left", end) == solve(fresh, "left", end)


@pytest.mark.skipif(not _ccx_available(), reason="CalculiX is not installed")
def test_buckling_under_tension_says_the_load_does_not_buckle_the_part(beam) -> None:
    """The response led with a "lowest_buckling_factor" of -5673 and no remark."""
    pytest.importorskip("gmsh")
    runtime, project_id, _ = beam

    def note(direction):
        setup = runtime.invoke_tool("cae.setup_static", {
            "project_id": project_id, "material": "Al6061-T6", "fix": "left", "analysis_type": "buckling",
            "load": {"at": "right", "force_n": 1000, "direction": direction}})
        assert setup["status"] == "ok", setup
        out = runtime.invoke_tool("cae.run_simulation_pipeline", {"project_id": project_id, "mesh_size_mm": 10})
        assert out["status"] == "ok", out
        return out.get("buckling_note")

    assert "Check the load direction" in note("+X")
    assert note("-X") is None


def test_an_axis_without_a_sign_is_refused_with_both_choices(beam) -> None:
    runtime, project_id, _ = beam
    out = _setup(runtime, project_id, {"at": "right", "force_n": 100, "direction": "z"})
    assert out["code"] == "bad_direction" and '"+Z" or "-Z"' in out["message"]


def test_a_negative_force_needs_a_direction_and_is_pointed_out(beam, tmp_path: Path) -> None:
    runtime, project_id, _ = beam
    refused = _setup(runtime, project_id, {"at": "right", "force_n": -100})
    assert refused["code"] == "bad_direction" and "positive size" in refused["message"]

    out = _setup(runtime, project_id, {"at": "right", "force_n": -100, "direction": "-Z"})
    assert out["status"] == "ok", out
    assert any("opposite to the direction given" in w for w in out["warnings"])
    (load,) = _loads_in_package(project_id, tmp_path / "data")
    assert (load["value_n"], load["direction"]) == (100.0, [0.0, 0.0, 1.0])

    suction = _setup(runtime, project_id, {"at": "right", "pressure_mpa": -1})
    assert suction["status"] == "ok" and not suction["warnings"]


def test_a_missing_direction_is_said(beam) -> None:
    """The load acts along -Z then, which is not down in every model."""
    runtime, project_id = beam[:2]
    load = {"at": "right", "force_n": 10}

    assumed = _setup(runtime, project_id, load)
    given = _setup(runtime, project_id, {**load, "direction": "-Z"})

    assert assumed["status"] == given["status"] == "ok", assumed
    assert any("-Z" in w for w in assumed["warnings"]) and not any("-Z" in w for w in given["warnings"])
