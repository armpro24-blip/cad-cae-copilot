"""An MCP-authored CAE setup must be usable by the optimize→verify loop (#489).

Measured failure (dogfood, 2026-08-11): a package whose materials/loads/BCs were
authored the documented, key-free way — `cae.apply_setup_patch` writing
`simulation/cae_imports/parsed_*.json` — solved fine through `cae.run_solver`
(0.001064 mm / 11.3865 MPa) but every `opt.sizing_sweep` variant came back

    solver_executed: false
    reason: "simulation/setup.yaml not found — run CAE setup first"

because `solve_package_static` read only `setup.yaml`, which only the
LLM-backed `ai_preprocessing` writes. The flagship optimize→verify loop was
therefore unreachable from the documented agent path.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.simulation_runner import _synthesize_setup_from_parsed


def _write_parsed_package(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps(
            {"materials": [{"name": "Al6061-T6", "density_kg_m3": 2700,
                            "youngs_modulus_pa": 69_000_000_000, "poisson_ratio": 0.33}]}))
        zf.writestr("simulation/cae_imports/parsed_boundary_conditions.json", json.dumps(
            {"boundary_conditions": [{"id": "bc_001", "type": "fixed", "target": "BC_001",
                                      "dof_start": 1, "dof_end": 3, "value": 0}]}))
        zf.writestr("simulation/cae_imports/parsed_loads.json", json.dumps(
            {"loads": [{"id": "load_001", "type": "force", "target": "LOAD_001",
                        "value_n": 500, "direction": [0, 0, -1]}]}))
        zf.writestr("simulation/cae_mapping.json", json.dumps({"mappings": [
            {"cae_entity": "BC_001", "face_ids": ["face_005"],
             "maps_to": {"feature_id": "bc_001", "role": "fixed_support"}},
            {"cae_entity": "LOAD_001", "face_ids": ["face_020"],
             "maps_to": {"feature_id": "load_001", "role": "load_application"}},
        ]}))
        zf.writestr("simulation/solver_settings.json", json.dumps(
            {"solver": "CalculiX", "analysis_type": "static", "mesh_size_mm": 3}))
    return path


def test_parsed_artifacts_become_a_deck_ready_setup(tmp_path: Path) -> None:
    setup = _synthesize_setup_from_parsed(_write_parsed_package(tmp_path / "p.aieng"))

    assert setup is not None

    # Material: Pa -> MPa, keyed by name, with material_name selected.
    assert setup["material_name"] == "Al6061-T6"
    assert setup["materials"]["Al6061-T6"]["youngs_modulus_mpa"] == 69000.0
    assert setup["materials"]["Al6061-T6"]["poisson_ratio"] == 0.33

    # NSET targets are mapped back to the feature ids the deck builder resolves.
    # The DOF range travels with it: dropping it turned a roller into a clamp.
    assert setup["boundary_conditions"] == [
        {"target_feature": "bc_001", "type": "fixed", "dof_start": 1, "dof_end": 3, "value": 0}
    ]
    assert setup["loads"][0]["target_feature"] == "load_001"
    assert setup["loads"][0]["value_n"] == 500
    assert setup["loads"][0]["direction"] == [0, 0, -1]

    assert setup["mesh"]["target_size_mm"] == 3
    assert setup["synthesized_from"].endswith("parsed_*.json")


def test_explicit_target_feature_is_preserved(tmp_path: Path) -> None:
    """Setup-shaped entries that already name a feature must not be remapped."""
    pkg = tmp_path / "explicit.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("simulation/cae_imports/parsed_loads.json", json.dumps(
            {"loads": [{"target_feature": "feat_load", "value_n": 10, "direction": [1, 0, 0]}]}))
        zf.writestr("simulation/cae_mapping.json", json.dumps({"mappings": []}))
    setup = _synthesize_setup_from_parsed(pkg)
    assert setup is not None
    assert setup["loads"][0]["target_feature"] == "feat_load"


def test_empty_package_synthesizes_nothing(tmp_path: Path) -> None:
    """Nothing to translate must stay an honest 'no setup', not an empty deck."""
    pkg = tmp_path / "empty.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", "{}")
    assert _synthesize_setup_from_parsed(pkg) is None


def test_unmappable_target_is_dropped_not_guessed(tmp_path: Path) -> None:
    """A target with no cae_mapping entry must not be bound to a random feature."""
    pkg = tmp_path / "unmapped.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("simulation/cae_imports/parsed_loads.json", json.dumps(
            {"loads": [{"target": "GHOST_NSET", "value_n": 10, "direction": [0, 0, -1]}]}))
        zf.writestr("simulation/cae_imports/parsed_materials.json", json.dumps(
            {"materials": [{"name": "M", "youngs_modulus_pa": 1e11}]}))
        zf.writestr("simulation/cae_mapping.json", json.dumps({"mappings": []}))
    setup = _synthesize_setup_from_parsed(pkg)
    assert setup is not None          # the material alone is still worth reporting
    assert setup["loads"] == []


@pytest.fixture
def solver_free_package(tmp_path, monkeypatch):
    """Keep synthesis/normalization/deck real; replace geometry and solver boundaries."""
    import app.simulation_runner as sr

    mesh = ("*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n"
            "*ELEMENT,TYPE=C3D4,ELSET=EALL\n1,1,2,3,4\n")
    nsets = {"N_FIX": [1, 2, 3], "N_LOAD": [4]}
    mapping = {"mappings": [
        {"cae_entity": "N_FIX", "maps_to": {"feature_id": "fix"}},
        {"cae_entity": "N_LOAD", "maps_to": {"feature_id": "load"}},
    ]}
    captured = []

    def make_package(material):
        pkg = tmp_path / "material.aieng"
        source, _ = sr.build_source_deck_from_mesh(mesh, {"material_name": material["name"]}, nsets)
        members = {
            "manifest.json": {"schema_version": "0.1", "model_id": "material_roundtrip"},
            "simulation/cae_mapping.json": mapping,
            "simulation/cae_imports/parsed_materials.json": {"materials": [material]},
            "simulation/cae_imports/parsed_boundary_conditions.json": {"boundary_conditions": [
                {"id": "fix", "type": "fixed", "target": "N_FIX", "dof_start": 1, "dof_end": 3}]},
            "simulation/cae_imports/parsed_loads.json": {"loads": [
                {"id": "load", "type": "force", "target": "N_LOAD", "value_n": 3.3,
                 "direction": [0, 0, -1]}]},
        }
        with zipfile.ZipFile(pkg, "w") as zf:
            for name, value in members.items():
                zf.writestr(name, json.dumps(value))
            zf.writestr(sr.SOURCE_SOLVER_DECK_PATH, source)
            zf.writestr(sr.CANONICAL_MESH_INP_PATH, mesh)
        return pkg

    def fake_mesh(step, work, size, **kwargs):
        path = work / "mesh.inp"
        path.write_text(mesh)
        return path

    def fake_solver(inp, work, timeout):
        captured.append(inp.read_text())
        # PIRA: metrics below are fixtures, not a physical solver result.
        return 0, "synthetic solver boundary", work / "unused.frd"

    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True, "missing": []})
    monkeypatch.setattr(sr, "_extract_step", lambda pkg, work: work / "unused.step")
    monkeypatch.setattr(sr, "_mesh_with_gmsh", fake_mesh)
    monkeypatch.setattr(sr, "_build_nsets", lambda *args, **kwargs: nsets)
    monkeypatch.setattr(sr, "judge_mesh_accuracy", lambda *args: {})
    # Default stress convergence bypasses crash retry; both paths call this boundary.
    monkeypatch.setattr(sr, "_run_calculix", fake_solver)
    monkeypatch.setattr(sr, "_extract_metrics", lambda path: {
        "global_metrics": {"max_displacement": 1.0}, "warnings": ["synthetic extraction warning"]})
    return make_package, captured


def _material_cards(deck):
    lines = deck.splitlines()
    return {card: tuple(float(v.strip()) for v in lines[lines.index(card) + 1].split(","))
            for card in ("*ELASTIC", "*DENSITY") if card in lines}


@pytest.mark.parametrize("name, modulus, poisson, density", [
    ("ABS", 2200, 0.35, 1040),
    ("Steel", 210000, 0.28, 7850),
])
def test_convergence_material_matches_direct_deck(
    tmp_path, monkeypatch, solver_free_package, name, modulus, poisson, density,
) -> None:
    import app.project_io as project_io
    import app.simulation_runner as sr
    from app.mesh_convergence_runner import run_mesh_convergence
    from aieng.simulation.deck_generator import generate_solver_input_package

    make_package, captured = solver_free_package
    # The exact writer used by cae.setup_static, not a flat-only artificial fixture.
    material = sr._canonical_material({"name": name, "youngs_modulus_mpa": modulus,
                                       "poisson_ratio": poisson, "density_kg_m3": density})
    pkg = make_package(material)
    generate_solver_input_package(pkg, run_id="direct")
    with zipfile.ZipFile(pkg) as zf:
        direct_deck = zf.read("simulation/runs/direct/solver_input.inp").decode()
        original_members = {n: zf.read(n) for n in zf.namelist()}
    original_bytes = pkg.read_bytes()
    solve = sr.solve_package_static(pkg, mesh_size_mm=0.8)
    assert solve["solver_executed"] is True
    assert pkg.read_bytes() == original_bytes
    assert solve.get("assumed_properties", []) == []

    monkeypatch.setattr(project_io, "get_project", lambda *args: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *args: pkg)
    report = run_mesh_convergence(None, "synthetic", mesh_sizes=[0.8, 0.56, 0.4])
    assert report["solved_count"] == 3
    assert len(captured) == 4
    expected = {"*ELASTIC": (modulus, poisson), "*DENSITY": (density * 1e-12,)}
    for deck in [direct_deck, *captured]:
        cards = _material_cards(deck)
        assert cards.keys() == expected.keys()
        for card, values in expected.items():
            assert cards[card] == pytest.approx(values, abs=1e-18)
    assert solve["synthesized_from"] == "simulation/cae_imports/parsed_*.json"
    for row in report["solves"]:
        assert row["warnings"] == solve["warnings"]
        assert "synthetic extraction warning" in row["warnings"]
        assert not row.get("assumed_properties")
        assert row["synthesized_from"] == solve["synthesized_from"]
    with zipfile.ZipFile(pkg) as zf:
        assert all(zf.read(n) == value for n, value in original_members.items())
        persisted = json.loads(zf.read("analysis/mesh_convergence_report.json"))
        assert persisted["solves"] == report["solves"]


@pytest.mark.parametrize("failure", [None, "no_step", "mesh_error", "solver_error"])
def test_material_defaults_reach_convergence_user_on_success_and_failure(
    monkeypatch, solver_free_package, failure,
) -> None:
    import app.project_io as project_io
    import app.simulation_runner as sr
    from app.mesh_convergence_runner import run_mesh_convergence

    make_package, captured = solver_free_package
    pkg = make_package({"name": "Unknown"})
    if failure == "no_step":
        monkeypatch.setattr(sr, "_extract_step", lambda *args: None)
    elif failure == "mesh_error":
        def fail_mesh(*args, **kwargs):
            raise RuntimeError("synthetic mesh failure")
        monkeypatch.setattr(sr, "_mesh_with_gmsh", fail_mesh)
    elif failure == "solver_error":
        monkeypatch.setattr(sr, "_run_calculix",
                            lambda *args, **kwargs: (1, "*ERROR: synthetic failure", None))
    original = pkg.read_bytes()
    solve = sr.solve_package_static(pkg, mesh_size_mm=0.8)
    assert pkg.read_bytes() == original
    assert solve["solver_executed"] is (failure is None)
    if failure:
        assert solve["status"] == {"mesh_error": "solve_error"}.get(failure, failure)
    assumptions = [f"Unknown.{field}" for field in
                   ("youngs_modulus_mpa", "poisson_ratio", "density_kg_m3")]
    assert solve["assumed_properties"] == assumptions
    for field in assumptions:
        assert any(field in warning for warning in solve["warnings"])
    assert any("assum" in warning.lower() for warning in solve["warnings"])
    monkeypatch.setattr(project_io, "get_project", lambda *args: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *args: pkg)
    report = run_mesh_convergence(None, "synthetic", mesh_sizes=[0.8, 0.4])
    assert report["solved_count"] == (0 if failure else 2)
    for row in report["solves"]:
        assert row["warnings"] == solve["warnings"]
        assert row["assumed_properties"] == assumptions
        assert row["synthesized_from"] == "simulation/cae_imports/parsed_*.json"


@pytest.mark.parametrize("properties, expected_modulus, expected_poisson, assumed_fields", [
    pytest.param({"elastic": {"youngs_modulus": 2200}, "density": 1.04e-9},
                 2200, 0.33, ["poisson_ratio"], id="nested-missing-ratio"),
    pytest.param({"youngs_modulus_pa": 2.2e9, "density_kg_m3": 1040},
                 2200, 0.33, ["poisson_ratio"], id="flat-si-missing-ratio"),
    pytest.param({"elastic": {"youngs_modulus": 2200, "poisson_ratio": 0.0},
                  "density": 1.04e-9}, 2200, 0.0, [], id="nested-explicit-zero"),
    pytest.param({"youngs_modulus_pa": 2.2e9, "poisson_ratio": 0.35,
                  "density_kg_m3": 1040}, 2200, 0.35, [], id="flat-si-explicit"),
    pytest.param({"elastic": {"youngs_modulus": 2200}, "poisson_ratio": 0.35,
                  "density": 1.04e-9}, 2200, 0.35, [], id="mixed-explicit"),
    pytest.param({"poisson_ratio": 0.35, "density_kg_m3": 1040},
                 69000, 0.35, ["youngs_modulus_mpa"], id="flat-ratio-only"),
    pytest.param({"elastic": {"poisson_ratio": 0.35}, "density": 1.04e-9},
                 69000, 0.35, ["youngs_modulus_mpa"], id="nested-ratio-only"),
    pytest.param({"youngs_modulus_pa": 2.2e9, "poisson_ratio": 0.0,
                  "density_kg_m3": 1040}, 2200, 0.0, [], id="flat-si-zero"),
])
def test_normalization_preserves_material_declarations_through_convergence(
    monkeypatch, solver_free_package, properties, expected_modulus, expected_poisson, assumed_fields,
) -> None:
    import app.project_io as project_io
    import app.simulation_runner as sr
    from app.mesh_convergence_runner import run_mesh_convergence

    from app.runtime_registry.cae import _material_display

    display_name, modulus_gpa, ratio = _material_display({"name": "ABS", **properties})
    assert display_name == "ABS"
    assert modulus_gpa == (None if "youngs_modulus_mpa" in assumed_fields else expected_modulus / 1000)
    assert ratio == (None if "poisson_ratio" in assumed_fields else expected_poisson)
    make_package, captured = solver_free_package
    pkg = make_package({"name": "ABS", **properties})
    # Exercise the direct-generation caller that invokes normalization.
    source = sr.ensure_source_deck_from_mesh(pkg)
    assert source["reason"] == "imported_deck"
    with zipfile.ZipFile(pkg) as zf:
        material = json.loads(zf.read(sr._PARSED_MATERIALS_PATH))["materials"][0]
    assert material["name"] == "ABS"
    elastic = material.get("elastic", {})
    if "poisson_ratio" in assumed_fields:
        assert "poisson_ratio" not in elastic
    else:
        assert elastic["poisson_ratio"] == expected_poisson
    if "youngs_modulus_mpa" in assumed_fields:
        assert "youngs_modulus" not in elastic
    else:
        assert elastic["youngs_modulus"] == expected_modulus
    normalized = pkg.read_bytes()
    sr.normalize_cae_bindings(pkg)
    assert pkg.read_bytes() == normalized

    solve = sr.solve_package_static(pkg, mesh_size_mm=0.8)
    assert solve["solver_executed"] is True
    assert pkg.read_bytes() == normalized
    assumptions = [f"ABS.{field}" for field in assumed_fields]
    assert solve.get("assumed_properties", []) == assumptions
    for field in assumptions:
        assert any(field in warning for warning in solve["warnings"])
    if not assumptions:
        assert not any("assumed" in warning for warning in solve["warnings"])
    monkeypatch.setattr(project_io, "get_project", lambda *args: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *args: pkg)
    report = run_mesh_convergence(None, "synthetic", mesh_sizes=[0.8, 0.4])
    assert report["solved_count"] == 2
    for row in report["solves"]:
        assert row["warnings"] == solve["warnings"]
        assert row["assumed_properties"] == assumptions
        assert row["synthesized_from"] == solve["synthesized_from"]
    assert len(captured) == 3
    for deck in captured:
        assert "*MATERIAL, NAME=ABS" in deck
        cards = _material_cards(deck)
        assert cards["*ELASTIC"] == pytest.approx((expected_modulus, expected_poisson))
        assert cards["*DENSITY"] == pytest.approx((1.04e-9,), abs=1e-18)

    from app.aieng_bridge import generate_solver_input
    before_direct = pkg.read_bytes()
    if "youngs_modulus_mpa" in assumed_fields:
        # Direct export has no declared stiffness; static synthesis can disclose its own.
        with pytest.raises(ValueError, match=r"ABS.*youngs_modulus"):
            generate_solver_input(pkg, aieng_root=Path(__file__).resolve().parents[3] / "aieng")
        assert pkg.read_bytes() == before_direct
    else:
        result = generate_solver_input(
            pkg, aieng_root=Path(__file__).resolve().parents[3] / "aieng", run_id="direct")
        assert result["status"] == "ok"
        assert any("ABS.poisson_ratio" in w for w in result["warnings"]) is bool(assumptions)
        with zipfile.ZipFile(pkg) as zf:
            direct = zf.read(result["out_path"]).decode()
            assert json.loads(zf.read(sr._PARSED_MATERIALS_PATH))["materials"][0] == material
        assert "*MATERIAL, NAME=ABS" in direct
        assert _material_cards(direct) == _material_cards(captured[0])
    with zipfile.ZipFile(pkg) as zf:
        persisted = json.loads(zf.read("analysis/mesh_convergence_report.json"))
        assert persisted["solves"] == report["solves"]


@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
@pytest.mark.parametrize("ratio", [None, 0.35, 0.0])
def test_setup_static_writer_preserves_material_missingness(tmp_path, monkeypatch, nested, ratio) -> None:
    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings

    monkeypatch.setattr(runtime, "_REGISTRY", {})
    create_app(Settings(platform_root=tmp_path / "platform", workspace_root=tmp_path,
                        data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng",
                        sample_step=tmp_path / "unused.step"))
    pkg = tmp_path / "authored.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format_version": "0.1.0", "model_id": "authored"}))
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [
            {"id": "face_fix", "type": "face", "surface_type": "plane", "area": 1,
             "normal": [-1, 0, 0], "centroid": [0, 0, 0]}]}))
    properties = {"youngs_modulus": 2200} if nested else {"youngs_modulus_mpa": 2200}
    if ratio is not None:
        properties["poisson_ratio"] = ratio
    material = {"name": "ABS", **({"elastic": properties} if nested else properties)}
    result = runtime.invoke_tool("cae.setup_static", {
        "package_path": str(pkg), "material": material, "fix": "@face:face_fix"})
    assert result["status"] == "ok", result
    recorded = result["resolved"]["material"]
    assert recorded["name"] == "ABS"
    assert recorded["elastic"]["youngs_modulus"] == 2200
    assert recorded["elastic"].get("poisson_ratio") == ratio
    assert ("poisson_ratio" in recorded["elastic"]) is (ratio is not None)
    with zipfile.ZipFile(pkg) as zf:
        assert json.loads(zf.read("simulation/cae_imports/parsed_materials.json"))["materials"] == [recorded]
