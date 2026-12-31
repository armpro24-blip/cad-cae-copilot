"""Tests for the simulation runner module."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from fastapi.testclient import TestClient

from app.app_factory import create_app
from app.config import Settings
from app.project_io import (
    compute_topology_hash,
    rebind_cae_faces,
    validate_cae_topology_references,
)

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _make_settings(tmp_path: Path) -> Settings:
    workspace = tmp_path / "workspace"
    return Settings(
        platform_root=tmp_path / "platform",
        workspace_root=workspace,
        data_root=tmp_path / "data",
        aieng_root=_WORKSPACE_ROOT / "aieng",
        sample_step=workspace / "sample.step",
    )


def _make_project(settings: Settings, name: str, package: str) -> tuple[str, Path]:
    from app.main import default_project, project_dir, save_project

    project = save_project(settings, default_project(name))
    project_id = project["id"]
    pkg_path = project_dir(settings, project_id) / package
    project["aieng_file"] = package
    save_project(settings, project)
    return project_id, pkg_path


def test_read_member_does_not_enumerate_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.simulation_runner import _read_member

    pkg = tmp_path / "simulation.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("simulation/setup.yaml", b"analysis_type: linear_static\n")

    def fail_namelist(self):
        raise AssertionError("namelist should not be needed for direct member reads")

    monkeypatch.setattr(zipfile.ZipFile, "namelist", fail_namelist)

    assert _read_member(pkg, "simulation/setup.yaml") == b"analysis_type: linear_static\n"


_TOPOLOGY: dict[str, Any] = {
    "entities": [
        {"id": "face_001", "type": "face", "surface_type": "plane",
         "area": 5000.0, "normal": [0, 0, -1], "bounding_box": [0, 0, 0, 100, 50, 0]},
        {"id": "face_002", "type": "face", "surface_type": "plane",
         "area": 5000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 100, 50, 10]},
        {"id": "face_003", "type": "face", "surface_type": "cylinder",
         "radius": 4.0, "bounding_box": [8, 8, 0, 12, 12, 10]},
    ]
}

_SETUP_YAML: dict[str, Any] = {
    "schema_version": "0.1",
    "ai_generated": True,
    "analysis_type": "static_structural",
    "material_name": "Al6061-T6",
    "material_reason": "lightweight bracket material",
    "materials": {
        "Al6061-T6": {
            "youngs_modulus_mpa": 69000,
            "poisson_ratio": 0.33,
            "density_kg_m3": 2700,
            "yield_strength_mpa": 276,
        }
    },
    "boundary_conditions": [
        {"id": "bc_001", "target_feature": "feat_hole_001", "type": "fixed", "reason": "bolted"},
    ],
    "loads": [
        {"id": "load_001", "target_feature": "feat_base_001", "type": "force",
         "value_n": 500.0, "direction": [0.0, 0.0, -1.0], "reason": "downward"},
    ],
    "mesh": {"target_size_mm": 2.5, "refinement_note": ""},
    "assumptions": [],
    "warnings": [],
}

_CAE_MAPPING: dict[str, Any] = {
    "schema_version": "0.1",
    "ai_generated": True,
    "mappings": [
        {
            "cae_entity": "FEAT_HOLE_001",
            "maps_to": {"feature_id": "feat_hole_001", "role": "fixed_support"},
            "face_ids": ["face_003"],
        },
        {
            "cae_entity": "FEAT_BASE_001_L",
            "maps_to": {"feature_id": "feat_base_001", "role": "load_application"},
            "face_ids": ["face_002"],
        },
    ],
}

_FAKE_STEP = b"ISO-10303-21;DATA;END-ISO-10303-21;"


def _build_test_package(pkg_path: Path, *, include_step: bool = True) -> None:
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/topology_map.json", json.dumps(_TOPOLOGY))
        zf.writestr("simulation/setup.yaml", yaml.dump(_SETUP_YAML))
        zf.writestr("simulation/cae_mapping.json", json.dumps(_CAE_MAPPING))
        if include_step:
            zf.writestr("geometry/generated.step", _FAKE_STEP)


# ── mesh preview helpers ──────────────────────────────────────────────────────

_TWO_TET_MESH_INP = """\
*Node
1, 0.0, 0.0, 0.0
2, 10.0, 0.0, 0.0
3, 5.0, 10.0, 0.0
4, 5.0, 5.0, 10.0
5, 15.0, 5.0, 10.0
*Element, type=C3D4, ELSET=EALL
1, 1, 2, 3, 4
2, 2, 3, 4, 5
"""

_HIGH_ASPECT_TET_MESH_INP = """\
*Node
1, 0.0, 0.0, 0.0
2, 100.0, 0.0, 0.0
3, 0.0, 1.0, 0.0
4, 0.0, 0.0, 1.0
*Element, type=C3D4, ELSET=EALL
11, 1, 2, 3, 4
"""


def test_parse_inp_elements_c3d4() -> None:
    from app.simulation_runner import _parse_inp_elements

    with tempfile.TemporaryDirectory() as tmp:
        inp = Path(tmp) / "mesh.inp"
        inp.write_text(_MINIMAL_MESH_INP)
        elements = _parse_inp_elements(inp)

    assert len(elements) == 2
    assert elements[0]["id"] == 1
    assert elements[0]["type"] == "C3D4"
    assert elements[0]["nodes"] == [1, 2, 3, 4]


def test_extract_surface_wireframe_two_tets() -> None:
    from app.simulation_runner import _parse_inp_nodes, _parse_inp_elements, _extract_surface_wireframe

    with tempfile.TemporaryDirectory() as tmp:
        inp = Path(tmp) / "mesh.inp"
        inp.write_text(_TWO_TET_MESH_INP)
        nodes = _parse_inp_nodes(inp)
        elements = _parse_inp_elements(inp)

    coords, edges = _extract_surface_wireframe(nodes, elements)
    # Five nodes are all on the surface of this two-tet strip.
    assert len(coords) == 5
    # Each tet has 4 triangular faces; the shared face is internal.  Surface
    # faces = 4 + 4 - 2 = 6 triangles → 6 * 3 / 2 (each edge shared by 2 tris)
    # = 9 unique edges.
    assert len(edges) == 9
    # Coordinates are in model frame (mm).
    assert [5.0, 5.0, 10.0] in coords


def test_get_mesh_preview_unavailable() -> None:
    from app.simulation_runner import get_mesh_preview

    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "empty.aieng"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(pkg, "w") as zf:
            zf.writestr("manifest.json", "{}")
        result = get_mesh_preview(pkg)

    assert result["available"] is False


def test_get_mesh_preview_available() -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH, get_mesh_preview

    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "mesh.aieng"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", "{}")
            zf.writestr(CANONICAL_MESH_INP_PATH, _TWO_TET_MESH_INP)
            zf.writestr("simulation/setup.yaml", yaml.dump(_SETUP_YAML))
        result = get_mesh_preview(pkg)

    assert result["available"] is True
    assert result["mesh_path"] == CANONICAL_MESH_INP_PATH
    assert result["node_count"] == 5
    assert result["element_count"] == 2
    assert result["element_type"] == "C3D4"
    assert result["target_size_mm"] == 2.5
    assert result["quality"]["coarse_flag"] is True
    assert len(result["nodes"]) == 5
    assert len(result["edges"]) == 9


# ── check_simulation_tools ────────────────────────────────────────────────────

def test_check_tools_structure() -> None:
    from app.simulation_runner import check_simulation_tools

    result = check_simulation_tools()
    assert "gmsh" in result
    assert "calculix" in result
    assert "ready" in result
    assert "missing" in result
    assert isinstance(result["missing"], list)


def test_check_tools_ready_only_when_both_present() -> None:
    from app.simulation_runner import check_simulation_tools

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value=["/usr/bin/ccx"]):
        result = check_simulation_tools()
        assert result["ready"] is True
        assert result["missing"] == []
        assert result["calculix_cmd"] == "/usr/bin/ccx"

    with patch("app.simulation_runner._gmsh_available", return_value=False), \
         patch("app.simulation_runner._find_ccx", return_value=None):
        result = check_simulation_tools()
        assert result["ready"] is False
        assert set(result["missing"]) == {"gmsh", "ccx"}
        assert result["calculix_cmd"] is None


def test_find_ccx_honours_aieng_ccx_cmd(monkeypatch) -> None:
    """The sweep/DOE/convergence solver must resolve ccx the same way
    cae.run_solver does — via AIENG_CCX_CMD, not a bare PATH lookup.

    Regression: reading only ``shutil.which("ccx")`` made every sizing-sweep
    variant report "required tools unavailable: ccx" on the documented Windows
    setup (AIENG_CCX_CMD="conda run -n calculix-env ccx"), so the whole sizing
    optimization path was unusable on a correctly configured machine.
    """
    import app.simulation_runner as sr

    monkeypatch.setenv("AIENG_CCX_CMD", "conda run -n calculix-env ccx")
    monkeypatch.setattr(
        "app.runtime_tool_registry.shutil.which",
        lambda name: r"C:\conda\condabin\conda.BAT" if name == "conda" else None,
    )

    argv = sr._find_ccx()
    assert argv is not None
    # multi-token launcher preserved, and argv[0] resolved to an ABSOLUTE path so
    # a later PATH mutation cannot break the launch
    assert argv[0] == r"C:\conda\condabin\conda.BAT"
    assert argv[1:] == ["run", "-n", "calculix-env", "ccx"]

    with patch("app.simulation_runner._gmsh_available", return_value=True):
        assert sr.check_simulation_tools()["ready"] is True


def test_run_calculix_passes_explicit_env_and_full_argv(tmp_path, monkeypatch) -> None:
    """ccx must be launched with the full multi-token argv AND an explicit env.

    Regression: gmsh corrupts the native Win32 environment block that children
    inherit (PATH loses even System32) while Python's os.environ stays intact,
    so any flow that meshes then solves in one process failed to launch ccx.
    Passing env= explicitly bypasses the corrupted block.
    """
    import subprocess as _subprocess

    import app.simulation_runner as sr

    captured: dict = {}

    class _Result:
        returncode = 0
        stdout = "Job finished"
        stderr = ""

    def _fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _Result()

    monkeypatch.setattr(sr, "_find_ccx", lambda: ["conda-abs", "run", "-n", "env", "ccx"])
    monkeypatch.setattr(_subprocess, "run", _fake_run)

    deck = tmp_path / "job.inp"
    deck.write_text("*HEADING\n")
    rc, _log, _frd = sr._run_calculix(deck, tmp_path, timeout=60)

    assert rc == 0
    # every launcher token survives, with the deck stem appended
    assert captured["argv"] == ["conda-abs", "run", "-n", "env", "ccx", "job"]
    env = captured["kwargs"].get("env")
    assert isinstance(env, dict) and env, "ccx must receive an explicit environment"
    assert env.get("PATH") == os.environ.get("PATH")


@pytest.mark.parametrize("returncode", [0, 3])
def test_run_calculix_keeps_undecodable_process_diagnostics(tmp_path, monkeypatch, returncode) -> None:
    import subprocess
    import sys

    import app.simulation_runner as sr

    real_run = subprocess.run

    def run_utf8(*args, **kwargs):
        # Exercise a UTF-8 parent even on Windows installations using an ANSI codec.
        return real_run(*args, encoding="utf-8", **kwargs)

    code = (
        "import os, sys; "
        "os.write(1, b'solver stdout: \\xff\\n'); "
        "os.write(2, b'solver stderr: \\xff\\n'); "
        f"sys.exit({returncode})"
    )
    monkeypatch.setattr(sr, "_find_ccx", lambda: [sys.executable, "-c", code])
    monkeypatch.setattr(subprocess, "run", run_utf8)

    (tmp_path / "job.inp").write_text("*NODE\n")
    rc, log, frd = sr._run_calculix(tmp_path / "job.inp", tmp_path, timeout=10)

    assert rc == returncode
    assert log == "solver stdout: \ufffd\n\nsolver stderr: \ufffd\n"
    assert frd is None


# ── _nodes_on_face ────────────────────────────────────────────────────────────

def test_nodes_on_planar_face() -> None:
    from app.simulation_runner import _nodes_on_face

    nodes = {
        1: (10.0, 10.0, 10.0),   # on top face (z=10)
        2: (50.0, 25.0, 10.0),   # on top face
        3: (50.0, 25.0, 5.0),    # mid-body — not on top
        4: (0.0, 0.0, 0.0),      # on bottom face (z=0)
    }
    top_face = {"type": "face", "surface_type": "plane",
                "bounding_box": [0, 0, 10, 100, 50, 10]}
    on_top = _nodes_on_face(nodes, top_face)
    assert 1 in on_top
    assert 2 in on_top
    assert 3 not in on_top
    assert 4 not in on_top


def test_nodes_on_cylinder_face() -> None:
    from app.simulation_runner import _nodes_on_face
    import math

    r = 4.0
    cx, cy = 10.0, 10.0
    nodes = {
        1: (cx + r, cy, 5.0),          # on cylinder surface
        2: (cx, cy + r, 3.0),          # on cylinder surface
        3: (cx, cy, 5.0),              # at center — NOT on surface
        4: (cx + r + 2, cy, 5.0),      # outside
    }
    cyl_face = {"type": "face", "surface_type": "cylinder", "radius": r,
                "bounding_box": [8, 8, 0, 12, 12, 10]}
    on_cyl = _nodes_on_face(nodes, cyl_face)
    assert 1 in on_cyl
    assert 2 in on_cyl
    assert 3 not in on_cyl
    assert 4 not in on_cyl


def test_nodes_on_face_empty_bbox() -> None:
    from app.simulation_runner import _nodes_on_face

    nodes = {1: (0.0, 0.0, 0.0)}
    result = _nodes_on_face(nodes, {"surface_type": "plane", "bounding_box": []})
    assert result == []


# ── _build_nsets ──────────────────────────────────────────────────────────────

def test_build_nsets_maps_cylinder_face() -> None:
    from app.simulation_runner import _build_nsets
    import math

    r = 4.0
    cx, cy = 10.0, 10.0
    nodes = {
        1: (cx + r, cy, 5.0),
        2: (cx, cy + r, 3.0),
        3: (50.0, 25.0, 10.0),  # top face node
    }
    nsets = _build_nsets(nodes, _TOPOLOGY, _CAE_MAPPING)
    # face_003 is a cylinder → FEAT_HOLE_001 NSET
    assert "FEAT_HOLE_001" in nsets
    assert 1 in nsets["FEAT_HOLE_001"]
    assert 2 in nsets["FEAT_HOLE_001"]
    assert 3 not in nsets["FEAT_HOLE_001"]


def test_build_nsets_empty_when_no_topology() -> None:
    from app.simulation_runner import _build_nsets

    nodes = {1: (0.0, 0.0, 0.0)}
    nsets = _build_nsets(nodes, {}, _CAE_MAPPING)
    # no topology entities → all NSETs are empty lists
    for node_list in nsets.values():
        assert node_list == []


# ── _unresolved_bc_load_faces (fail-fast on empty mapped NSETs) ────────────────

def test_unresolved_bc_load_faces_flags_empty_mapped_nset() -> None:
    from app.simulation_runner import _unresolved_bc_load_faces

    # bc target's NSET (FEAT_HOLE_001) caught no nodes; load target is fine.
    nsets = {"FEAT_HOLE_001": [], "FEAT_BASE_001_L": [3, 4]}
    problems = _unresolved_bc_load_faces(_SETUP_YAML, _CAE_MAPPING, nsets)
    assert len(problems) == 1
    assert problems[0]["kind"] == "boundary_condition"
    assert problems[0]["cae_entity"] == "FEAT_HOLE_001"
    assert problems[0]["face_pointers"] == ["@face:face_003"]


def test_unresolved_bc_load_faces_none_when_all_resolved() -> None:
    from app.simulation_runner import _unresolved_bc_load_faces

    nsets = {"FEAT_HOLE_001": [5], "FEAT_BASE_001_L": [4]}
    assert _unresolved_bc_load_faces(_SETUP_YAML, _CAE_MAPPING, nsets) == []


# ── _build_calculix_deck ──────────────────────────────────────────────────────

_MINIMAL_MESH_INP = """\
*Node
1, 0.0, 0.0, 0.0
2, 10.0, 0.0, 0.0
3, 5.0, 10.0, 0.0
4, 5.0, 5.0, 10.0
5, 14.0, 10.0, 5.0
*Element, type=C3D4, ELSET=EALL
1, 1, 2, 3, 4
2, 2, 3, 4, 5
"""
# Node 4 lands on the top face (face_002 → load NSET); node 5 on the cylinder
# surface (face_003 → fixed-support NSET) so the full-mock run resolves both
# the load and the BC and reaches the solver (see fail-fast on empty mappings).
# Node 5 belongs to element 2: face binding only takes nodes on the mesh's free
# boundary, and a node no element uses restrains nothing — the fixture used to
# "bind" its BC to exactly such a dangling node.


def test_build_calculix_deck_structure() -> None:
    from app.simulation_runner import _build_calculix_deck

    nsets = {
        "FEAT_HOLE_001": [1, 2],
        "FEAT_BASE_001_L": [3, 4],
    }
    deck, bc_count, load_count = _build_calculix_deck(_MINIMAL_MESH_INP, _SETUP_YAML, nsets, _CAE_MAPPING)

    assert "*MATERIAL" in deck
    assert "Al6061_T6" in deck
    assert "*ELASTIC" in deck
    assert "*SOLID SECTION" in deck
    assert "*STEP" in deck
    assert "*STATIC" in deck
    assert "*END STEP" in deck
    assert "*NODE FILE" in deck
    assert "*EL FILE" in deck
    assert bc_count == 1
    assert load_count == 1


def test_build_calculix_deck_nset_definitions() -> None:
    from app.simulation_runner import _build_calculix_deck

    nsets = {"FEAT_HOLE_001": [10, 20, 30]}
    deck, _, _ = _build_calculix_deck(_MINIMAL_MESH_INP, _SETUP_YAML, nsets, _CAE_MAPPING)

    assert "NSET=FEAT_HOLE_001" in deck
    assert "10, 20, 30" in deck


def test_build_calculix_deck_no_bc_when_nset_empty() -> None:
    from app.simulation_runner import _build_calculix_deck

    nsets = {"FEAT_HOLE_001": [], "FEAT_BASE_001_L": []}
    _, bc_count, load_count = _build_calculix_deck(_MINIMAL_MESH_INP, _SETUP_YAML, nsets, _CAE_MAPPING)

    assert bc_count == 0
    assert load_count == 0


def test_build_calculix_deck_is_solid_only() -> None:
    """The legacy deck builder must also drop Gmsh's 2D surface elements — mixing
    CPS3 with C3D4 aborts ccx (gen3delem), which would crash opt.sizing_sweep /
    cae.mesh_convergence on real CalculiX. (_MIXED_GMSH_MESH_INP defined below.)"""
    from app.simulation_runner import _build_calculix_deck

    nsets = {"FEAT_HOLE_001": [1, 2]}
    deck, _, _ = _build_calculix_deck(_MIXED_GMSH_MESH_INP, _SETUP_YAML, nsets, _CAE_MAPPING)

    assert "CPS3" not in deck.upper()
    assert "2, 1, 2, 3" not in deck                      # surface element dropped
    assert "*ELEMENT, TYPE=C3D4, ELSET=EALL" in deck     # solid under canonical EALL
    assert "1, 1, 2, 3, 4" in deck                       # volume element kept
    assert "*SOLID SECTION, ELSET=EALL" in deck


# ── endpoint: requires confirmed=true ─────────────────────────────────────────

def test_run_simulation_requires_confirmed(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    project_id, pkg_path = _make_project(settings, "sim-test", "sim.aieng")
    _build_test_package(pkg_path)

    resp = client.post(f"/api/projects/{project_id}/run-simulation", json={})
    assert resp.status_code == 400
    assert "confirmed" in resp.text


# ── endpoint: missing package ─────────────────────────────────────────────────

def test_run_simulation_missing_package(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    from app.main import default_project, save_project
    project = save_project(settings, default_project("no-pkg"))
    project_id = project["id"]

    resp = client.post(
        f"/api/projects/{project_id}/run-simulation",
        json={"confirmed": True},
    )
    assert resp.status_code == 404


# ── endpoint: tools unavailable ───────────────────────────────────────────────

def test_run_simulation_tools_unavailable(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(settings, "sim-notools", "sim_notools.aieng")
    _build_test_package(pkg_path)

    with patch("app.simulation_runner._gmsh_available", return_value=False), \
         patch("app.simulation_runner._find_ccx", return_value=None):
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation",
            json={"confirmed": True},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "tools_unavailable"
    assert "gmsh" in data["missing_tools"]
    assert "ccx" in data["missing_tools"]


# ── endpoint: missing setup.yaml ─────────────────────────────────────────────

def test_run_simulation_missing_setup_yaml(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    project_id, pkg_path = _make_project(settings, "sim-nosetup", "sim_nosetup.aieng")
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr("geometry/generated.step", _FAKE_STEP)

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"):
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation",
            json={"confirmed": True},
        )

    assert resp.status_code == 422
    assert "setup.yaml" in resp.text


# ── endpoint: full mock run ───────────────────────────────────────────────────

_MOCK_FRD_METRICS = {
    "schema_version": "0.1",
    "metrics_source": "CalculiX",
    "load_cases": {
        "load_case_001": {
            "max_displacement_mm": 0.123,
            "max_von_mises_stress_mpa": 45.6,
        }
    },
    "warnings": [],
}


def _fake_mesh(step_path, work_dir, mesh_size_mm, **kwargs):
    """Write a minimal valid .inp mesh file without running Gmsh."""
    out = work_dir / "mesh.inp"
    out.write_text(_MINIMAL_MESH_INP)
    return out


def _fake_calculix(inp_path, work_dir, timeout=180):
    """Pretend CalculiX succeeded and create a fake .frd file."""
    frd = work_dir / f"{inp_path.stem}.frd"
    frd.write_bytes(b"fake frd content")
    return 0, "CalculiX completed\n", frd



@pytest.mark.parametrize("entrypoint", ["static", "stream"])
@pytest.mark.parametrize("outcome", ["timeout_bytes", "timeout_text", "timeout_empty", "timeout_large", "timeout_unknown", "launch_error"])
def test_solver_failures_retain_diagnostics(tmp_path, monkeypatch, entrypoint, outcome) -> None:
    import subprocess

    import app.simulation_runner as sr

    settings = _make_settings(tmp_path)
    create_app(settings)
    project_id, pkg_path = _make_project(settings, "solver-timeout", "timeout.aieng")
    _build_test_package(pkg_path)
    monkeypatch.setattr(sr, "_gmsh_available", lambda: True)
    monkeypatch.setattr(sr, "_find_ccx", lambda: ["fake-ccx"])
    monkeypatch.setattr(sr, "_mesh_with_gmsh", _fake_mesh)
    stdout = stderr = None
    if outcome == "timeout_bytes":
        stdout, stderr = b"solver stdout: \xff\n", b"solver stderr: \xfe\n"
    elif outcome == "timeout_text":
        stdout, stderr = "solver stdout: \u00e4\n", "solver stderr: \u00f6\n"
    elif outcome == "timeout_large":
        stdout = b"stdout start\n" + b"x\xff" * 10000 + b"\n*ERROR: custom middle cause\n" + b"x" * 20000 + b"\nstdout end"
        stderr = b"stderr start\n" + b"y" * 20000 + b"\nSINGULAR MATRIX\n" + b"y" * 20000 + b"\nstderr end"
    elif outcome == "timeout_unknown":
        stdout, stderr = b"progress \xff\n" * 4000, "still running\n" * 4000
    failure = (
        FileNotFoundError("ccx not found") if outcome == "launch_error"
        else subprocess.TimeoutExpired(["fake-ccx"], 7, output=stdout, stderr=stderr)
    )
    with patch.object(subprocess, "run", side_effect=failure) as run:
        if entrypoint == "static":
            result = sr.solve_package_static(pkg_path, timeout=7)
            assert result["status"] == "solve_error"
            assert result["solver_executed"] is False
            assert result["metrics"] == {}
            message = result["error"]
            assert message.startswith(type(failure).__name__ + ": ")
        else:
            events = _parse_sse_events("".join(sr.run_simulation_stream(
                settings, project_id, {"confirmed": True, "timeout_s": 7},
            )))
            assert events[-1]["step"] == "error"
            assert not any(event["step"] == "done" for event in events)
            message = events[-1]["message"]
    run.assert_called_once()
    assert str(failure) in message
    if outcome == "timeout_unknown":
        assert "timed out" in message
        assert "exited" not in message.lower()
        assert "return code" not in message.lower()
        assert "solver_log" not in message
        assert len(message) < 10000
        assert "truncated" in message and "\ufffd" in message
        return
    if outcome == "timeout_large":
        assert len(message) < 10000
        for expected in ("timed out", "stdout start", "stdout end", "stderr start", "stderr end",
                         "custom middle cause", "singular", "truncated"):
            assert expected in message.lower()
        assert "\ufffd" in message
        return
    for output in (stdout, stderr):
        if output is not None:
            expected = output.decode(errors="replace") if isinstance(output, bytes) else output
            assert expected in message
    if outcome in {"timeout_empty", "launch_error"}:
        expected = str(failure)
        if entrypoint == "static":
            expected = type(failure).__name__ + ": " + expected
        assert message == expected


@pytest.mark.parametrize("second", ["success", "burst", "error", "timeout", "no_retry"])
def test_interactive_retry(tmp_path, monkeypatch, second):
    import subprocess
    import app.simulation_runner as sr

    settings = _make_settings(tmp_path)
    create_app(settings)
    pid, package = _make_project(settings, "crash", "crash.aieng")
    _build_test_package(package)
    monkeypatch.setattr(sr, "_gmsh_available", lambda: True)
    monkeypatch.setattr(sr, "_find_ccx", lambda: ["fake-ccx"])
    monkeypatch.setattr(sr, "_mesh_with_gmsh", _fake_mesh)
    decks = []
    wrapper = "ERROR conda.cli.main_run:execute(49): `conda run ccx aieng_run` failed. (See above for error)"

    def launch(deck, work, timeout):
        decks.append(deck.read_bytes())
        if len(decks) == 1 or (second == "burst" and len(decks) < 5):
            error = "\n*ERROR: invalid set" if second == "no_retry" else ""
            return 4294967295, f"property cards: 0\n{wrapper}{error}\n", None
        if second == "timeout":
            raise subprocess.TimeoutExpired("ccx", timeout)
        rc, log, frd = _fake_calculix(deck, work)
        return rc, "*ERROR: failed" if second == "error" else log, frd

    monkeypatch.setattr(sr, "_run_calculix", launch)
    with patch.object(sr, "_extract_metrics", return_value=_MOCK_FRD_METRICS) as extract:
        end = _parse_sse_events("".join(sr.run_simulation_stream(settings, pid, {"confirmed": True})))[-1]
    solved = second in {"success", "burst"}
    assert extract.call_count == int(solved)
    if second != "timeout":
        with zipfile.ZipFile(package) as zf:
            log = zf.read("simulation/solver_log.txt").decode()
            assert wrapper in log
    if second == "no_retry":
        assert len(decks) == 1 and "*ERROR: invalid set" in log
        assert "invalid set" in str(end["result"]["diagnosis"])
        return
    assert len(decks) == (5 if second == "burst" else 2) and len(set(decks)) == 1
    if second == "timeout":
        assert end["step"] == "error" and "retry" in end["message"] and "timed out" in end["message"]
    else:
        assert str(end["result"]["warnings"]).count("retry") == 1
        assert end["result"]["status"] == ("success" if solved else "solver_error")


def test_run_simulation_full_mock(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(settings, "sim-full", "sim_full.aieng")
    _build_test_package(pkg_path)

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix), \
         patch("app.simulation_runner._extract_metrics", return_value=_MOCK_FRD_METRICS), \
         patch(
             "app.simulation_runner._build_calculix_deck",
             side_effect=AssertionError("REST solve must use the core deck generator"),
         ):
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation",
            json={"confirmed": True},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "success"
    assert data["von_mises_max_mpa"] == pytest.approx(45.6)
    assert data["displacement_max_mm"] == pytest.approx(0.123)
    assert "simulation/solver_log.txt" in data["written_artifacts"]
    assert "simulation/result.frd" in data["written_artifacts"]
    assert "simulation/results_summary.json" in data["written_artifacts"]

    # Verify artifacts written to package
    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = zf.namelist()
        assert "simulation/solver_log.txt" in names
        assert "simulation/results_summary.json" in names
        assert "simulation/result.frd" in names
        summary = json.loads(zf.read("simulation/results_summary.json"))
        assert summary["status"] == "success"
        assert summary["von_mises_max_mpa"] == pytest.approx(45.6)


def _fake_mesh_missing_hole(step_path, work_dir, mesh_size_mm, **kwargs):
    """Mesh that covers the top (load) face but NOT the cylinder (BC) face."""
    out = work_dir / "mesh.inp"
    out.write_text(
        "*Node\n"
        "1, 0.0, 0.0, 0.0\n"
        "4, 5.0, 5.0, 10.0\n"   # on top face → load NSET resolves; nothing on hole
        "*Element, type=C3D4, ELSET=EALL\n"
        "1, 1, 1, 1, 4\n"
    )
    return out


def test_run_simulation_aborts_on_unresolved_face(tmp_path: Path) -> None:
    """A load/BC face that matches zero mesh nodes aborts before the solver."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    project_id, pkg_path = _make_project(settings, "sim-unresolved", "sim_unresolved.aieng")
    _build_test_package(pkg_path)

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh_missing_hole), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix) as ccx, \
         patch("app.simulation_runner._extract_metrics", return_value=_MOCK_FRD_METRICS):
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation",
            json={"confirmed": True},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "unresolved_face_mapping"
    assert any("@face:face_003" in p["face_pointers"] for p in detail["unresolved"])
    # The solver must NOT have been invoked.
    ccx.assert_not_called()


# ── topology reference validation ─────────────────────────────────────────────

def _build_test_package_with_hash(
    pkg_path: Path,
    *,
    include_step: bool = True,
    topology_hash: str | None = None,
    cae_mapping: dict[str, Any] | None = None,
) -> None:
    """Build a package with an optional recorded topology hash."""
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    mapping = dict(_CAE_MAPPING)
    setup = dict(_SETUP_YAML)
    if topology_hash is not None:
        mapping["topology_hash"] = topology_hash
        setup["topology_hash"] = topology_hash
    if cae_mapping is not None:
        mapping = cae_mapping
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/topology_map.json", json.dumps(_TOPOLOGY))
        zf.writestr("simulation/setup.yaml", yaml.dump(setup))
        zf.writestr("simulation/cae_mapping.json", json.dumps(mapping))
        if include_step:
            zf.writestr("geometry/generated.step", _FAKE_STEP)


def test_compute_topology_hash_is_stable() -> None:
    h1 = compute_topology_hash(_TOPOLOGY)
    h2 = compute_topology_hash(_TOPOLOGY)
    assert h1 is not None
    assert h1 == h2
    # Mutating the topology changes the hash.
    changed = dict(_TOPOLOGY)
    changed["entities"] = _TOPOLOGY["entities"][:-1]
    assert compute_topology_hash(changed) != h1


def test_validate_topology_references_valid_without_hash(tmp_path: Path) -> None:
    project_id, pkg_path = _make_project(_make_settings(tmp_path), "valid-no-hash", "valid_no_hash.aieng")
    _build_test_package(pkg_path)
    result = validate_cae_topology_references(pkg_path)
    assert result["topology_available"] is True
    assert result["hash_status"] == "missing_hash"
    assert result["valid"] is True
    assert result["missing_face_ids"] == []


def test_validate_topology_references_detects_hash_mismatch(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg_path = _make_project(settings, "hash-mismatch", "hash_mismatch.aieng")
    _build_test_package_with_hash(pkg_path, topology_hash="deadbeef")
    result = validate_cae_topology_references(pkg_path)
    assert result["hash_status"] == "mismatch"
    assert result["valid"] is False
    assert result["topology_hash_expected"] == "deadbeef"
    assert result["topology_hash_current"] == compute_topology_hash(_TOPOLOGY)


def test_validate_topology_references_detects_missing_face(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    project_id, pkg_path = _make_project(settings, "missing-face", "missing_face.aieng")
    bad_mapping = dict(_CAE_MAPPING)
    bad_mapping["mappings"] = [
        dict(_CAE_MAPPING["mappings"][0]),
        {
            "cae_entity": "FEAT_GONE_L",
            "maps_to": {"feature_id": "feat_gone", "role": "load_application"},
            "face_ids": ["face_999"],
        },
    ]
    _build_test_package_with_hash(pkg_path, cae_mapping=bad_mapping)
    result = validate_cae_topology_references(pkg_path)
    assert result["hash_status"] == "missing_hash"
    assert result["valid"] is False
    assert "face_999" in result["missing_face_ids"]
    assert any(r["face_id"] == "face_999" for r in result["stale_references"])


def test_run_simulation_aborts_on_topology_hash_mismatch(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    project_id, pkg_path = _make_project(settings, "sim-stale", "sim_stale.aieng")
    _build_test_package_with_hash(pkg_path, topology_hash="deadbeef")

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix) as ccx:
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation",
            json={"confirmed": True},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "stale_topology_references"
    ccx.assert_not_called()


def test_run_simulation_aborts_on_missing_face(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    project_id, pkg_path = _make_project(settings, "sim-missing-face", "sim_missing_face.aieng")
    bad_mapping = dict(_CAE_MAPPING)
    bad_mapping["mappings"] = [
        dict(_CAE_MAPPING["mappings"][0]),
        {
            "cae_entity": "FEAT_GONE_L",
            "maps_to": {"feature_id": "feat_gone", "role": "load_application"},
            "face_ids": ["face_999"],
        },
    ]
    _build_test_package_with_hash(pkg_path, cae_mapping=bad_mapping)

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix) as ccx:
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation",
            json={"confirmed": True},
        )

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "stale_topology_references"
    assert "face_999" in detail["topology_validation"]["missing_face_ids"]
    ccx.assert_not_called()


# ── GET /api/simulation/tools ─────────────────────────────────────────────────

def test_get_simulation_tools_endpoint(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    resp = client.get("/api/simulation/tools")
    assert resp.status_code == 200
    data = resp.json()
    assert "gmsh" in data
    assert "calculix" in data
    assert "ready" in data
    assert "missing" in data


# ── GET /api/projects/{project_id}/mesh-preview ───────────────────────────────

def test_mesh_preview_endpoint_missing_package(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    from app.main import default_project, save_project
    project = save_project(settings, default_project("mesh-preview-no-pkg"))
    project_id = project["id"]

    resp = client.get(f"/api/projects/{project_id}/mesh-preview")
    assert resp.status_code == 404


def test_mesh_preview_endpoint_no_mesh(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "mesh-preview-no-mesh", "no_mesh.aieng")
    _build_test_package(pkg_path)

    resp = client.get(f"/api/projects/{project_id}/mesh-preview")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is False


def test_mesh_preview_endpoint_with_mesh(tmp_path: Path) -> None:
    from app.simulation_runner import LEGACY_MESH_INP_PATH

    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "mesh-preview", "mesh_preview.aieng")
    _build_test_package(pkg_path)
    with zipfile.ZipFile(pkg_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(LEGACY_MESH_INP_PATH, _TWO_TET_MESH_INP)

    resp = client.get(f"/api/projects/{project_id}/mesh-preview")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["mesh_path"] == LEGACY_MESH_INP_PATH
    assert data["node_count"] == 5
    assert data["element_count"] == 2
    assert data["element_type"] == "C3D4"
    assert data["target_size_mm"] == 2.5
    assert len(data["nodes"]) == 5
    assert len(data["edges"]) == 9


# ── mesh quality diagnostics (#279) ──────────────────────────────────────────

def test_compute_mesh_quality_good_tet_is_ok() -> None:
    from app.simulation_runner import compute_mesh_quality

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0), 4: (0.0, 0.0, 1.0)}
    elements = [{"id": 1, "type": "C3D4", "nodes": [1, 2, 3, 4]}]

    q = compute_mesh_quality(nodes, elements)
    assert q["verdict"] == "ok"
    assert q["tet_count"] == 1
    assert q["degenerate_element_count"] == 0
    assert q["poor_element_count"] == 0
    assert q["max_aspect_ratio"] < 2.0


def test_compute_mesh_quality_degenerate_tet_fails() -> None:
    from app.simulation_runner import compute_mesh_quality

    # Four coplanar nodes (z=0) → zero volume → degenerate element.
    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0), 4: (1.0, 1.0, 0.0)}
    elements = [{"id": 7, "type": "C3D4", "nodes": [1, 2, 3, 4]}]

    q = compute_mesh_quality(nodes, elements)
    assert q["verdict"] == "fail"
    assert q["degenerate_element_count"] == 1
    assert 7 in q["degenerate_element_ids"]
    assert q["findings"][0]["code"] == "degenerate_tetrahedra"


def test_compute_mesh_quality_high_aspect_tet_warns_with_actionable_finding() -> None:
    from app.simulation_runner import compute_mesh_quality

    nodes = {
        1: (0.0, 0.0, 0.0),
        2: (100.0, 0.0, 0.0),
        3: (0.0, 1.0, 0.0),
        4: (0.0, 0.0, 1.0),
    }
    elements = [{"id": 11, "type": "C3D4", "nodes": [1, 2, 3, 4]}]

    q = compute_mesh_quality(nodes, elements)
    assert q["verdict"] == "warning"
    assert q["poor_element_count"] == 1
    assert q["poor_element_ids"] == [11]
    assert q["max_aspect_ratio"] > q["thresholds"]["poor_aspect_ratio"]
    finding = q["findings"][0]
    assert finding["code"] == "poor_tetrahedra"
    assert finding["worst_element_id"] == 11
    assert "mesh-sensitive" in finding["message"]


def test_compute_mesh_quality_missing_node_is_broken() -> None:
    from app.simulation_runner import compute_mesh_quality

    nodes = {1: (0.0, 0.0, 0.0), 2: (1.0, 0.0, 0.0), 3: (0.0, 1.0, 0.0)}  # node 4 absent
    elements = [{"id": 3, "type": "C3D4", "nodes": [1, 2, 3, 4]}]

    q = compute_mesh_quality(nodes, elements)
    assert q["verdict"] == "fail"
    assert q["broken_element_count"] == 1
    assert q["findings"][0]["code"] == "broken_element_connectivity"


def test_compute_mesh_quality_non_tet_is_unknown() -> None:
    from app.simulation_runner import compute_mesh_quality

    nodes = {i: (float(i), 0.0, 0.0) for i in range(1, 9)}
    elements = [{"id": 1, "type": "C3D8", "nodes": list(range(1, 9))}]

    q = compute_mesh_quality(nodes, elements)
    assert q["verdict"] == "unknown"
    assert q["tet_count"] == 0
    assert "C3D8" in q["unsupported_element_types"]
    assert q["findings"][0]["code"] == "quality_not_computed"


@pytest.mark.parametrize("scale", [0.001, 1000.0])
def test_mesh_quality_quadratic_edge_collapse(tmp_path: Path, scale: float) -> None:
    from app import simulation_runner as sr

    # Move midpoint 9 along edge 2-4 toward vertex 2. At vertex 2 the
    # tangent along this edge shrinks by 4*t - 1; corner shape never changes.
    points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1),
              (.5, 0, 0), (.5, .5, 0), (0, .5, 0), (0, 0, .5),
              (.745, 0, .255), (0, .5, .5)]
    nodes = {i: tuple(scale * x for x in p) for i, p in enumerate(points, 1)}
    elements = [{"id": 17, "type": "C3D10", "nodes": list(nodes)},
                {"id": 33, "type": "C3D4", "nodes": [1, 2, 3, 4]}]
    q = sr.compute_mesh_quality(nodes, elements)
    assert q["verdict"] == "warning"
    finding = q["findings"][0]
    assert finding["severity"] == "warning"
    assert finding["element_ids"] == [17]
    assert finding["min_det_ratio"] == pytest.approx(.02)
    assert finding["location_mm"] == pytest.approx([scale, 0, 0])

    deck = "*NODE\n" + "".join(f"{i},{x},{y},{z}\n" for i, (x, y, z) in nodes.items())
    deck += "*ELEMENT,TYPE=C3D10\n17,1,2,3,4,5,6,\n7,8,9,10\n"
    deck += "*ELEMENT,TYPE=C3D10M\n18,1,2,3,4,5,6,7,8,9,10\n"
    pkg = tmp_path / "curved.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("geometry/generated.step", _FAKE_STEP)
    mesh = tmp_path / "mesh.inp"
    mesh.write_text(deck)
    with patch.object(sr, "_gmsh_available", return_value=True), \
         patch.object(sr, "_mesh_with_gmsh", return_value=mesh):
        generated = sr.generate_mesh_for_package(pkg, mesh_size_mm=1)
    assert generated["quality_verdict"] == "warning"
    assert generated["quality"]["findings"] == q["findings"]
    # A mixed export cannot be accepted as C3D10. The diagnostic reader must
    # still handle such meshes already present in imported packages.
    assert generated["code"] == "mesh_validation_failed"
    with zipfile.ZipFile(pkg, "a") as archive:
        assert sr.CANONICAL_MESH_INP_PATH not in archive.namelist()
        archive.writestr(sr.CANONICAL_MESH_INP_PATH, deck)
    persisted = sr.get_mesh_quality_diagnostics(pkg)
    assert persisted["overall_verdict"] == "warning"
    assert persisted["unsupported_element_types"] == ["C3D10M"]
    assert persisted["findings"] == q["findings"]

    # Past 3/4 the edge folds back at vertex 2 only; past the end of the edge the
    # fold reaches an integration point, where CalculiX would abort.
    for t, verdict, code in [(.5, "ok", "tet_quality_ok"), (.45, "ok", "tet_quality_ok"),
                             (.24, "warning", "folded_c3d10"),
                             (-.2, "fail", "nonpositive_c3d10_jacobian")]:
        nodes[9] = ((1 - t) * scale, 0, t * scale)
        moved = sr.compute_mesh_quality(nodes, elements)
        assert (moved["verdict"], moved["findings"][0]["code"]) == (verdict, code)
    nodes[9] = (float("nan"), 0, 0)
    assert sr.compute_mesh_quality(nodes, elements)["broken_element_ids"] == [17]


def test_mesh_quality_names_each_element_whatever_the_order_of_types_and_nodes() -> None:
    from app.simulation_runner import compute_mesh_quality

    nodes = {40: (0., 0., 1.), 7: (0., 0., 0.), 30: (0., 1., 0.), 2: (1., 0., 0.),
             9: (1., 1., 0.), 5: (float("nan"), 0., 0.),
             11: (.5, 0., 0.), 12: (.5, .5, 0.), 13: (0., .5, 0.),
             14: (0., 0., .5), 15: (.5, 0., .5), 16: (0., .5, .5)}
    curved = [7, 2, 30, 40, 11, 12, 13, 14, 15, 16]
    q = compute_mesh_quality(nodes, [
        {"id": 90, "type": "C3D4", "nodes": [7, 2, 30, 99]},
        {"id": 80, "type": "C3D10", "nodes": curved},
        {"id": 70, "type": "C3D4", "nodes": [7, 2, 30, 9]},
        {"id": 60, "type": "C3D10", "nodes": curved[:9]},
        {"id": 50, "type": "C3D4", "nodes": [7, 2, 30, 5]},
        {"id": 20, "type": "C3D4", "nodes": [7, 2, 30, 40]},
    ])
    assert q["broken_element_ids"] == [90, 60, 50]
    assert q["degenerate_element_ids"] == [70]
    assert q["max_aspect_ratio"] == pytest.approx(2 ** .5, abs=1e-4)
    assert {f["code"] for f in q["findings"]} == {
        "broken_element_connectivity", "degenerate_tetrahedra"}


@pytest.mark.parametrize("tail", ["", ",10,11", ",9", ",99", ",invalid"])
def test_mesh_quality_invalid_quadratic_connectivity(tmp_path: Path, tail: str) -> None:
    from app import simulation_runner as sr

    deck = tmp_path / "mesh.inp"
    deck.write_text(f"*ELEMENT,TYPE=C3D10\n41,1,2,3,4,5,6,7,8,9{tail}\n")
    nodes = {i: (float(i), 0., 0.) for i in range(1, 12)}
    q = sr.compute_mesh_quality(nodes, sr._parse_inp_elements(deck))
    assert q["verdict"] == "fail"
    assert q["broken_element_ids"] == [41]


def test_mesh_diagnostics_endpoint_with_mesh(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH

    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "mesh-diag", "mesh_diag.aieng")
    _build_test_package(pkg_path)
    with zipfile.ZipFile(pkg_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(CANONICAL_MESH_INP_PATH, _TWO_TET_MESH_INP)

    resp = client.get(f"/api/projects/{project_id}/mesh-diagnostics")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["mesh_path"] == CANONICAL_MESH_INP_PATH
    assert data["verdict"] in {"ok", "warning", "fail"}
    assert data["tet_count"] == 2
    assert data["findings"]


def test_mesh_diagnostics_endpoint_exposes_poor_element_finding(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH

    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "mesh-diag-poor", "mesh_diag_poor.aieng")
    _build_test_package(pkg_path)
    with zipfile.ZipFile(pkg_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(CANONICAL_MESH_INP_PATH, _HIGH_ASPECT_TET_MESH_INP)

    resp = client.get(f"/api/projects/{project_id}/mesh-diagnostics")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["verdict"] == "warning"
    assert data["poor_element_ids"] == [11]
    assert data["findings"][0]["code"] == "poor_tetrahedra"
    assert data["findings"][0]["worst_element_id"] == 11


def test_mesh_diagnostics_endpoint_no_mesh(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "mesh-diag-no-mesh", "mesh_diag_none.aieng")
    _build_test_package(pkg_path)

    resp = client.get(f"/api/projects/{project_id}/mesh-diagnostics")
    assert resp.status_code == 200
    assert resp.json()["available"] is False


# ── surface-set coverage (#279 D3, the set-mapping half) ──────────────────────

def _coverage_topology():
    return {"entities": [
        {"id": "f_bottom", "type": "face", "surface_type": "plane",
         "normal": [0.0, 0.0, -1.0], "bounding_box": [0.0, 0.0, 0.0, 10.0, 10.0, 0.0]},
        {"id": "f_top", "type": "face", "surface_type": "plane",
         "normal": [0.0, 0.0, 1.0], "bounding_box": [0.0, 0.0, 100.0, 10.0, 10.0, 100.0]},
    ]}


def test_compute_set_coverage_resolved_is_ok() -> None:
    from app.simulation_runner import compute_set_coverage

    nodes = {1: (1.0, 1.0, 0.0), 2: (9.0, 1.0, 0.0), 3: (1.0, 9.0, 0.0), 4: (9.0, 9.0, 0.0)}
    cae_mapping = {"mappings": [{"cae_entity": "fixed_support", "face_ids": ["f_bottom"]}]}

    cov = compute_set_coverage(nodes, _coverage_topology(), cae_mapping)
    assert cov["verdict"] == "ok"
    fs = next(s for s in cov["sets"] if s["cae_entity"] == "fixed_support")
    assert fs["status"] == "ok"
    assert fs["resolved_node_count"] == 4


def test_compute_set_coverage_empty_set_fails() -> None:
    from app.simulation_runner import compute_set_coverage

    # All nodes are at z=0, but the load is bound to f_top (z=100) -> 0 nodes.
    nodes = {1: (1.0, 1.0, 0.0), 2: (9.0, 1.0, 0.0), 3: (1.0, 9.0, 0.0)}
    cae_mapping = {"mappings": [{"cae_entity": "pressure_load", "face_ids": ["f_top"]}]}

    cov = compute_set_coverage(nodes, _coverage_topology(), cae_mapping)
    assert cov["verdict"] == "fail"
    load = next(s for s in cov["sets"] if s["cae_entity"] == "pressure_load")
    assert load["status"] == "empty"
    assert cov["empty_set_count"] == 1


def test_compute_set_coverage_unresolved_face_fails() -> None:
    from app.simulation_runner import compute_set_coverage

    nodes = {1: (1.0, 1.0, 0.0), 2: (9.0, 1.0, 0.0), 3: (1.0, 9.0, 0.0)}
    cae_mapping = {"mappings": [{"cae_entity": "bc", "face_ids": ["f_ghost"]}]}

    cov = compute_set_coverage(nodes, _coverage_topology(), cae_mapping)
    assert cov["verdict"] == "fail"
    bc = next(s for s in cov["sets"] if s["cae_entity"] == "bc")
    assert bc["status"] == "unresolved_face"
    assert "f_ghost" in bc["missing_face_ids"]


def test_compute_set_coverage_no_mappings_is_unknown() -> None:
    from app.simulation_runner import compute_set_coverage

    cov = compute_set_coverage({}, _coverage_topology(), {"mappings": []})
    assert cov["verdict"] == "unknown"


def test_mesh_diagnostics_endpoint_flags_broken_set_mapping(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH

    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)

    project_id, pkg_path = _make_project(settings, "mesh-diag-set", "mesh_diag_set.aieng")
    _build_test_package(pkg_path)
    # Mesh nodes are near the origin (from _TWO_TET_MESH_INP); bind a load to a
    # face far away so it resolves to zero nodes -> broken surface-set mapping.
    topology = {"entities": [
        {"id": "f_far", "type": "face", "surface_type": "plane",
         "normal": [0.0, 0.0, 1.0], "bounding_box": [1000.0, 1000.0, 1000.0, 1010.0, 1010.0, 1000.0]},
    ]}
    cae_mapping = {"mappings": [{"cae_entity": "load_1", "face_ids": ["f_far"]}]}
    with zipfile.ZipFile(pkg_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(CANONICAL_MESH_INP_PATH, _TWO_TET_MESH_INP)
        zf.writestr("geometry/topology_map.json", json.dumps(topology))
        zf.writestr("simulation/cae_mapping.json", json.dumps(cae_mapping))

    resp = client.get(f"/api/projects/{project_id}/mesh-diagnostics")
    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert data["set_coverage"]["verdict"] == "fail"
    assert data["overall_verdict"] == "fail"


# ── streaming endpoint (run_simulation_stream) ────────────────────────────────
#
# These pin the streaming path, which previously had no coverage and had
# drifted from the sync path (notably it skipped the stale-topology guard).
# Both REST entry points now share _run_simulation_core, so these assert parity.

def _parse_sse_events(text: str) -> list[dict[str, Any]]:
    """Parse `data: {json}` lines out of a buffered SSE response body."""
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: "):]))
    return events


def test_run_simulation_stream_aborts_on_topology_hash_mismatch(tmp_path: Path) -> None:
    """Parity guard: the streaming path must enforce the stale-topology check
    that the sync path enforces — previously it did not, so it could solve
    against stale face references and stream a wrong result as success."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=False)

    project_id, pkg_path = _make_project(settings, "sim-stream-stale", "sim_stream_stale.aieng")
    _build_test_package_with_hash(pkg_path, topology_hash="deadbeef")

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix) as ccx:
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation-stream",
            json={"confirmed": True},
        )

    events = _parse_sse_events(resp.text)
    error_events = [e for e in events if e["step"] == "error"]
    assert error_events, f"expected a stale-topology error event, got {events}"
    assert error_events[-1]["code"] == "stale_topology_references"
    # The solver must NOT have been invoked.
    ccx.assert_not_called()


def test_run_simulation_stream_full_mock(tmp_path: Path) -> None:
    """Streaming success path emits progress steps then a terminal done event
    carrying the same result shape as the sync path."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(settings, "sim-stream-full", "sim_stream_full.aieng")
    _build_test_package(pkg_path)

    with patch("app.simulation_runner._gmsh_available", return_value=True), \
         patch("app.simulation_runner._find_ccx", return_value="/usr/bin/ccx"), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix), \
         patch("app.simulation_runner._extract_metrics", return_value=_MOCK_FRD_METRICS):
        resp = client.post(
            f"/api/projects/{project_id}/run-simulation-stream",
            json={"confirmed": True},
        )

    events = _parse_sse_events(resp.text)
    steps = [e["step"] for e in events]
    assert "meshing" in steps
    assert "solving" in steps
    done = [e for e in events if e["step"] == "done"]
    assert done, f"expected a done event, got {steps}"
    result = done[-1]["result"]
    assert result["status"] == "success"
    assert result["von_mises_max_mpa"] == pytest.approx(45.6)
    assert "simulation/results_summary.json" in result["written_artifacts"]

    # Artifacts were written to the package, same as the sync path.
    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "simulation/results_summary.json" in zf.namelist()


# ── adaptive face rebind tests ────────────────────────────────────────────────

def _build_package_from_topology(
    pkg_path: Path,
    topology: dict[str, Any],
    *,
    cae_mapping: dict[str, Any] | None = None,
    setup: dict[str, Any] | None = None,
    include_step: bool = True,
) -> None:
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    mapping = cae_mapping if cae_mapping is not None else dict(_CAE_MAPPING)
    setup_doc = setup if setup is not None else dict(_SETUP_YAML)
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/topology_map.json", json.dumps(topology))
        zf.writestr("simulation/setup.yaml", yaml.dump(setup_doc))
        zf.writestr("simulation/cae_mapping.json", json.dumps(mapping))
        if include_step:
            zf.writestr("geometry/generated.step", _FAKE_STEP)


def test_rebind_cae_faces_maps_planes_after_geometry_change(tmp_path: Path) -> None:
    old_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_load", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 5000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 100, 50, 10]},
            {"id": "face_hole", "type": "face", "surface_type": "cylinder", "body_id": "body_1",
             "radius": 4.0, "normal": [0, 0, 1], "bounding_box": [8, 8, 0, 12, 12, 10]},
        ]
    }
    # Same bracket scaled in X; face IDs renamed.
    new_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 120, 50, 10]},
            {"id": "face_load_v2", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 6000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 120, 50, 10]},
            {"id": "face_hole_v2", "type": "face", "surface_type": "cylinder", "body_id": "body_1",
             "radius": 4.0, "normal": [0, 0, 1], "bounding_box": [8, 8, 0, 12, 12, 10]},
        ]
    }
    old_mapping = {
        "mappings": [
            {"cae_entity": "LOAD", "maps_to": {"feature_id": "load"}, "face_ids": ["face_load"]},
            {"cae_entity": "FIX", "maps_to": {"feature_id": "hole"}, "face_ids": ["face_hole"]},
        ]
    }
    report = rebind_cae_faces(old_mapping, old_topology, new_topology)
    assert report["all_resolved"] is True
    assert not report["unresolved_face_ids"]
    new_mapping = report["cae_mapping"]
    assert "face_load_v2" in new_mapping["mappings"][0]["face_ids"]
    assert "face_hole_v2" in new_mapping["mappings"][1]["face_ids"]
    assert new_mapping["topology_hash"] == compute_topology_hash(new_topology)


def test_rebind_cae_faces_returns_independent_mapping_copy() -> None:
    old_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_load", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 5000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 100, 50, 10]},
        ]
    }
    new_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 120, 50, 10]},
            {"id": "face_load_v2", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 6000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 120, 50, 10]},
        ]
    }
    old_mapping = {
        "mappings": [
            {"cae_entity": "LOAD", "maps_to": {"feature_id": "load"}, "face_ids": ["face_load"]},
        ]
    }

    report = rebind_cae_faces(old_mapping, old_topology, new_topology)

    assert report["cae_mapping"] is not old_mapping
    assert report["cae_mapping"]["mappings"][0] is not old_mapping["mappings"][0]
    assert old_mapping == {
        "mappings": [
            {"cae_entity": "LOAD", "maps_to": {"feature_id": "load"}, "face_ids": ["face_load"]},
        ]
    }


def test_rebind_cae_faces_rejects_ambiguous_match() -> None:
    old_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_old", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 10, 10, 10]},
        ]
    }
    new_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_a", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 10, 10, 10]},
            {"id": "face_b", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0.1, 0.1, 10, 10.1, 10.1, 10]},
        ]
    }
    old_mapping = {"mappings": [{"cae_entity": "X", "maps_to": {"feature_id": "x"}, "face_ids": ["face_old"]}]}
    report = rebind_cae_faces(old_mapping, old_topology, new_topology)
    assert report["all_resolved"] is False
    assert "face_old" in report["ambiguous_face_ids"]


def test_rebind_cae_faces_rejects_surface_type_change() -> None:
    old_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "face_old", "type": "face", "surface_type": "cylinder", "body_id": "body_1",
             "radius": 4.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 0, 10, 10, 10]},
        ]
    }
    new_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 10, 10, 10]},
            {"id": "face_new", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 0, 10, 10, 0]},
        ]
    }
    old_mapping = {"mappings": [{"cae_entity": "X", "maps_to": {"feature_id": "x"}, "face_ids": ["face_old"]}]}
    report = rebind_cae_faces(old_mapping, old_topology, new_topology)
    assert report["all_resolved"] is False
    assert "face_old" in report["unresolved_face_ids"]


def test_solve_package_static_rebinds_faces_when_stale(tmp_path: Path) -> None:
    from app.simulation_runner import solve_package_static, check_simulation_tools

    # Baseline package with original face IDs.
    baseline_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_load", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 5000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 100, 50, 10]},
            {"id": "face_hole", "type": "face", "surface_type": "cylinder", "body_id": "body_1",
             "radius": 4.0, "normal": [0, 0, 1], "bounding_box": [8, 8, 0, 12, 12, 10]},
        ]
    }
    baseline_mapping = {
        "schema_version": "0.1",
        "ai_generated": True,
        "mappings": [
            {"cae_entity": "FEAT_HOLE_001", "maps_to": {"feature_id": "feat_hole_001", "role": "fixed_support"},
             "face_ids": ["face_hole"]},
            {"cae_entity": "FEAT_BASE_001_L", "maps_to": {"feature_id": "feat_base_001", "role": "load_application"},
             "face_ids": ["face_load"]},
        ],
    }
    baseline_pkg = tmp_path / "baseline.aieng"
    _build_package_from_topology(baseline_pkg, baseline_topology, cae_mapping=baseline_mapping)

    # Variant package: same geometry, renamed face IDs.
    variant_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_load_v2", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 5000.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 100, 50, 10]},
            {"id": "face_hole_v2", "type": "face", "surface_type": "cylinder", "body_id": "body_1",
             "radius": 4.0, "normal": [0, 0, 1], "bounding_box": [8, 8, 0, 12, 12, 10]},
        ]
    }
    variant_pkg = tmp_path / "variant.aieng"
    _build_package_from_topology(variant_pkg, variant_topology, cae_mapping=baseline_mapping)

    with patch("app.simulation_runner.check_simulation_tools", return_value={"ready": True, "missing": []}), \
         patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh), \
         patch("app.simulation_runner._run_calculix", side_effect=_fake_calculix), \
         patch("app.simulation_runner._extract_metrics", return_value=_MOCK_FRD_METRICS):
        result = solve_package_static(
            variant_pkg,
            rebind_faces=True,
            baseline_package_path=baseline_pkg,
        )

    assert result["solver_executed"] is True, result
    assert result["status"] == "success"


# ── generate_mesh_for_package (STEP -> Gmsh -> persisted mesh artifacts) ──────

def _build_real_step_package(pkg_path: Path) -> None:
    """Build a minimal package with a REAL build123d box STEP (meshable)."""
    build123d = pytest.importorskip("build123d")
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        step_path = Path(tmp) / "box.step"
        box = build123d.Box(20.0, 20.0, 20.0)
        build123d.export_step(box, str(step_path))
        step_bytes = step_path.read_bytes()
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("geometry/generated.step", step_bytes)


def test_mesh_preview_does_not_ascribe_new_settings_to_old_mesh(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH, get_mesh_preview

    pkg = tmp_path / "mesh.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr(CANONICAL_MESH_INP_PATH, _TWO_TET_MESH_INP)
        zf.writestr("simulation/solver_settings.json", '{"mesh_size_mm": 4}')
    assert get_mesh_preview(pkg)["target_size_mm"] is None


def test_generate_mesh_uses_authored_size_on_fresh_step(tmp_path: Path) -> None:
    pytest.importorskip("gmsh")
    from app.simulation_runner import MESH_METADATA_PATH, generate_mesh_for_package, get_mesh_preview

    pkg = tmp_path / "box.aieng"
    _build_real_step_package(pkg)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/solver_settings.json", '{"mesh_size_mm": 4}')

    result = generate_mesh_for_package(pkg)
    assert result["status"] == "success", result
    assert result["target_size_mm"] == 4
    with zipfile.ZipFile(pkg) as zf:
        assert json.loads(zf.read(MESH_METADATA_PATH))["target_size_mm"] == 4

    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/setup.yaml", "mesh: {target_size_mm: 6}")
    assert get_mesh_preview(pkg)["target_size_mm"] == 4


@pytest.mark.parametrize("override,setup,settings,expected", [
    (8, 6, 4, 8), (None, 6, 4, 6), (None, None, 4, 4), (None, None, None, 3),
])
def test_generate_mesh_size_precedence(tmp_path, override, setup, settings, expected):
    from app.simulation_runner import generate_mesh_for_package

    pkg = tmp_path / "box.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/generated.step", "step")
        zf.writestr("simulation/results_summary.json", '{"mesh_size_mm": 3}')
        if setup:
            zf.writestr("simulation/setup.yaml", yaml.safe_dump({"mesh": {"target_size_mm": setup}}))
        if settings:
            zf.writestr("simulation/solver_settings.json", json.dumps({"mesh_size_mm": settings}))
    with (
        patch("app.simulation_runner._gmsh_available", return_value=True),
        patch("app.simulation_runner._mesh_with_gmsh", side_effect=_fake_mesh) as mesh,
    ):
        result = generate_mesh_for_package(pkg, mesh_size_mm=override)
    assert mesh.call_args.args[2] == expected
    assert result["target_size_mm"] == expected


@pytest.mark.parametrize("raw", ["{", "[]", '{"mesh_size_mm": true}', '{"mesh_size_mm": 0}',
                                  '{"mesh_size_mm": "nan"}', '{"mesh_size_mm": 1e999}'])
def test_generate_mesh_rejects_bad_solver_settings(tmp_path: Path, raw: str) -> None:
    from app.simulation_runner import generate_mesh_for_package

    pkg = tmp_path / "bad.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("simulation/solver_settings.json", raw)
    with patch("app.simulation_runner._gmsh_available", return_value=True):
        result = generate_mesh_for_package(pkg)
    assert result["code"] == "bad_input"
    assert "solver_settings.json" in result["message"]


def test_generate_mesh_for_package_meshes_real_box(tmp_path: Path) -> None:
    pytest.importorskip("gmsh")
    from app.simulation_runner import (
        CANONICAL_MESH_INP_PATH,
        MESH_METADATA_PATH,
        generate_mesh_for_package,
        get_mesh_preview,
        _read_member,
    )

    pkg = tmp_path / "box.aieng"
    _build_real_step_package(pkg)

    result = generate_mesh_for_package(pkg, mesh_size_mm=8.0)

    assert result["status"] == "success", result
    assert result["node_count"] > 0
    assert result["element_count"] > 0
    # Quadratic by default: linear tets shear-lock in bending and returned only
    # ~48% of the analytical root stress on the #368 cantilever.
    assert result["element_type"] == "C3D10"
    assert result["element_order"] == 2
    assert result["target_size_mm"] == 8.0
    assert CANONICAL_MESH_INP_PATH in result["written_artifacts"]
    assert MESH_METADATA_PATH in result["written_artifacts"]

    # Both artifacts are actually in the package.
    with zipfile.ZipFile(pkg, "r") as zf:
        names = zf.namelist()
        assert CANONICAL_MESH_INP_PATH in names
        assert MESH_METADATA_PATH in names
        # has_mesh preflight scans the simulation/mesh/ prefix.
        assert any(n.startswith("simulation/mesh/") for n in names)
        metadata = json.loads(zf.read(MESH_METADATA_PATH))
        assert metadata["node_count"] == result["node_count"]
        assert metadata["element_count"] == result["element_count"]
        assert metadata["generator"] == "gmsh"
        assert metadata["element_order"] == 2
        assert metadata["accuracy"]["element_order"] == 2

    # The persisted mesh.inp lights up the existing mesh-preview reader.
    preview = get_mesh_preview(pkg)
    assert preview["available"] is True
    assert preview["mesh_path"] == CANONICAL_MESH_INP_PATH
    assert preview["element_count"] == result["element_count"]


def test_generate_mesh_can_be_forced_back_to_linear(tmp_path: Path) -> None:
    """element_order=1 still available for a cheap/coarse pass — and the accuracy
    verdict must then say the result is not trustworthy for bending."""
    pytest.importorskip("gmsh")
    from app.simulation_runner import generate_mesh_for_package

    pkg = tmp_path / "box.aieng"
    _build_real_step_package(pkg)

    result = generate_mesh_for_package(pkg, mesh_size_mm=8.0, element_order=1)

    assert result["status"] == "success", result
    assert result["element_type"] == "C3D4"
    assert result["element_order"] == 1
    acc = result["accuracy"]
    assert acc["element_order"] == 1
    # a linear mesh this coarse cannot resolve a bending gradient
    assert acc["reliable_for_bending"] is False
    assert acc["band"] == "unreliable"
    assert "non-conservative" in acc["reason"]
    assert "element_order=2" in (acc["recommended_action"] or "")


def test_mesh_accuracy_verdict_is_pure_and_honest() -> None:
    """assess_mesh_accuracy judges elements-through-thinnest against an
    order-dependent floor, and degrades honestly on unusable input."""
    from app.simulation_runner import assess_mesh_accuracy

    # 10 mm thin direction, 1 mm quadratic elements -> 10 across, plenty
    nodes = {1: (0.0, 0.0, 0.0), 2: (100.0, 20.0, 10.0)}
    good = assess_mesh_accuracy(nodes, "C3D10", 1.0)
    assert good["element_order"] == 2
    assert good["reliable_for_bending"] is True
    assert good["elements_through_thinnest"] == 10.0
    assert "mesh_convergence" in good["reason"]  # never claims convergence

    # same geometry, linear elements at 6 mm -> ~1.7 across: not trustworthy
    bad = assess_mesh_accuracy(nodes, "C3D4", 6.0)
    assert bad["element_order"] == 1
    assert bad["band"] == "unreliable"
    assert bad["reliable_for_bending"] is False
    assert bad["min_elements_required"] == 6
    assert bad["recommended_action"].startswith("re-mesh with mesh_size_mm <=")

    # ...but QUADRATIC at that same ~1.7 elements measured 97% of theory, so it
    # must NOT be flagged. Crying wolf on an accurate mesh costs credibility
    # exactly like missing a bad one.
    ok_quadratic = assess_mesh_accuracy(nodes, "C3D10", 6.0)
    assert ok_quadratic["band"] == "reliable"
    assert ok_quadratic["reliable_for_bending"] is True

    # Between the bars (1.25 quadratic elements): usable first pass, but say so.
    marginal = assess_mesh_accuracy(nodes, "C3D10", 8.0)
    assert marginal["band"] == "marginal"
    assert marginal["reliable_for_bending"] is False
    assert "first-pass" in marginal["reason"]
    assert "mesh_convergence" in marginal["recommended_action"]

    # unusable input degrades instead of guessing
    empty = assess_mesh_accuracy({}, "C3D10", 1.0)
    assert empty["reliable_for_bending"] is None
    assert "cannot assess" in empty["reason"]



def test_generate_mesh_for_package_no_geometry(tmp_path: Path) -> None:
    from app.simulation_runner import generate_mesh_for_package

    pkg = tmp_path / "empty.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", "{}")

    # Gmsh is checked first; force it "available" so we reach the geometry branch.
    with patch("app.simulation_runner._gmsh_available", return_value=True):
        result = generate_mesh_for_package(pkg)

    assert result["status"] == "no_geometry"


def test_generate_mesh_for_package_tools_unavailable(tmp_path: Path) -> None:
    from app.simulation_runner import generate_mesh_for_package

    pkg = tmp_path / "nogmsh.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr("geometry/generated.step", _FAKE_STEP)

    with patch("app.simulation_runner._gmsh_available", return_value=False):
        result = generate_mesh_for_package(pkg)

    assert result["status"] == "tools_unavailable"
    assert "gmsh" in result["missing_tools"]


def test_cae_generate_mesh_tool_registered(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    tools = {t["name"]: t for t in client.get("/api/runtime/tools").json()}

    assert "cae.generate_mesh" in tools
    assert "cae.mesh_diagnostics" in tools
    # Meshing is non-destructive geometry compute (like generate_solver_input):
    # no approval gate; only cae.run_solver is approval-gated.
    assert tools["cae.generate_mesh"]["requires_approval"] is False
    assert tools["cae.mesh_diagnostics"]["requires_approval"] is False
    assert tools["cae.mesh_diagnostics"]["read_only"] is True


def test_cae_mesh_diagnostics_tool_reports_existing_mesh(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH

    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(settings, "mesh-diag-tool", "mesh_diag_tool.aieng")
    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr(CANONICAL_MESH_INP_PATH, _HIGH_ASPECT_TET_MESH_INP)

    resp = client.post(
        "/api/agent/invoke-tool",
        json={"tool": "cae.mesh_diagnostics", "input": {"project_id": project_id}},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["tool"] == "cae.mesh_diagnostics"
    assert data["ok"] is True
    assert data["status"] == "warning"
    assert data["claim_advancement"] == "none"
    assert data["project_id"] == project_id
    assert data["available"] is True
    assert data["poor_element_ids"] == [11]
    assert data["findings"][0]["code"] == "poor_tetrahedra"


def test_mesh_diagnostics_archived_run(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH

    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg = _make_project(settings, "archived", "archived.aieng")
    pkg.parent.mkdir(parents=True, exist_ok=True)
    prefix = "simulation/runs/old/"
    member = prefix + "solver_input.inp"

    def inspect_run(run_id: str) -> dict:
        return client.post("/api/agent/invoke-tool", json={
            "tool": "cae.mesh_diagnostics", "input": {"project_id": project_id, "run_id": run_id},
        }).json()

    def archive(mesh: str, step: str = "*STEP\n*STATIC\n*END STEP\n", force_unit="N", **overrides) -> str:
        data = (mesh + step).encode()
        digest = hashlib.sha256(data).hexdigest()
        provenance = {"run_id": "old", "solver_input": member,
                      "geometry_link": {"solver_input_sha256": digest}, **overrides}
        with zipfile.ZipFile(pkg, "w") as zf:
            zf.writestr("manifest.json", json.dumps({"units": {"force": force_unit, "length": "mm"}}))
            zf.writestr(CANONICAL_MESH_INP_PATH, _HIGH_ASPECT_TET_MESH_INP)
            zf.writestr("simulation/mesh/mesh_metadata.json", '{"element_size_mm": 123}')
            zf.writestr(member, data)
            zf.writestr(prefix + "deck_provenance.json", json.dumps(provenance))
        return digest

    mesh = _HIGH_ASPECT_TET_MESH_INP.replace("100.0", "1.0")
    digest = archive(mesh)
    before = pkg.read_bytes()
    active = client.post("/api/agent/invoke-tool", json={
        "tool": "cae.mesh_diagnostics", "input": {"project_id": project_id},
    }).json()
    assert active["status"] == "warning" and "set_coverage" in active
    result = inspect_run("old")
    assert pkg.read_bytes() == before
    assert result["ok"] and result["verdict"] == "ok"
    assert result["run_id"] == "old" and result["solver_input_member"] == member
    assert result["solver_input_sha256"] == digest
    assert result["claim_advancement"] == "none"
    assert "set_coverage" not in result and "element_size_mm" not in result
    assert "applied_load" not in active
    assert result["applied_load"]["status"] == "unavailable"

    step = ("*BOUNDARY\n1,1,3,0\n*STEP, NAME=static\n*STATIC\n1,1\n*CLOAD\n"
            "2,2,7\n2,2,-2\n2,3,4\n3,1,3\n4,2,-5\n*END STEP\n")
    loaded_digest = archive(mesh, step)
    loaded = inspect_run("old")
    assert loaded["verdict"] == "ok" and loaded["claim_advancement"] == "none"
    assert loaded["solver_input_sha256"] == loaded_digest
    assert loaded["applied_load"]["force_n"] == [3, 0, 4]
    assert loaded["applied_load"]["moment_about_origin_n_mm"] == [5, -4, 2]
    assert "load_sets" not in loaded["applied_load"]
    first = "*NSET,NSET=LOAD_001\n1,2,3\n"
    second = "*NSET,NSET=LOAD_002\n"
    archive(mesh + first + second + "1,4\n*NSET,NSET=BC_001\n2\n", step)
    applied = inspect_run("old")["applied_load"]
    assert "Archived node sets only" in applied["scope"]
    assert applied["load_sets"] == {
        "LOAD_001": {"force_n": [3, 5, 4], "moment_about_origin_n_mm": [0, -4, 2]},
        "LOAD_002": {"force_n": [0, -5, 0], "moment_about_origin_n_mm": [5, 0, 0]},
    }
    at_limit = second + "4\n" + "".join(f"*NSET,NSET=LOAD_{i:075d}\n1\n" for i in range(3, 33))
    archive(mesh + first + at_limit, step)
    assert len(inspect_run("old")["applied_load"]["load_sets"]) == 32
    for other in (second + "2,4\n", second + "1\n", second + "4,99\n", second + "4,4\n",
                  second, "*NSET,NSET=LOAD_END\n4\n", f"*NSET,NSET=LOAD_{2:076d}\n4\n",
                  at_limit + "*NSET,NSET=LOAD_033\n1\n"):
        archive(mesh + first + other, step)
        total = inspect_run("old")["applied_load"]
        assert total["status"] == "available" and total["force_n"] == [3, 0, 4]
        assert total["moment_about_origin_n_mm"] == [5, -4, 2]
        assert total["load_sets_reason"] and "load_sets" not in total

    for unsupported in ("*DLOAD\n11,P1,2", "*TRANSFORM", "*CLOAD,OP=NEW\n2,1,1",
                        "*CLOAD\n2,4,1", "*CLOAD\n99,1,1", "*CLOAD\n2,1,nan",
                        "*END STEP\n*STEP\n*STATIC"):
        archive(mesh, step.replace("*END STEP", unsupported + "\n*END STEP"))
        withheld = inspect_run("old")
        assert withheld["available"] and withheld["verdict"] == "ok", unsupported
        assert withheld["applied_load"]["status"] == "unavailable", unsupported
        assert "force_n" not in withheld["applied_load"]
    archive(mesh, step, force_unit="lbf")
    assert inspect_run("old")["applied_load"]["status"] == "unavailable"
    archive(mesh, step, geometry_link={"solver_input_sha256": digest})
    assert "applied_load" not in inspect_run("old")

    archive(mesh.replace("4, 0.0, 0.0, 1.0", "4, 0.0, 0.0, 0.0"))
    flat = inspect_run("old")
    assert flat["verdict"] == "fail" and flat["error_element_ids"] == [11]

    quadratic = """*NODE
1,0,0,0
2,1,0,0
3,0,1,0
4,0,0,1
5,.5,0,0
6,.5,.5,0
7,0,.5,0
8,0,0,.5
9,.745,0,.255
10,0,.5,.5
*ELEMENT,TYPE=C3D10
17,1,2,3,4,5,6,
7,8,9,10
"""
    archive(quadratic)
    warning = inspect_run("old")
    assert warning["status"] == "warning" and warning["warnings"]
    assert "between samples" in warning["note"]
    archive(quadratic.replace(".745,0,.255", ".8,0,.2"))  # Folded at a corner only.
    assert [f["code"] for f in inspect_run("old")["findings"]] == ["folded_c3d10"]
    archive(quadratic.replace(".745,0,.255", "1.2,0,-.2"))
    failed = inspect_run("old")
    assert not failed["ok"] and failed["status"] == "fail"
    assert failed["error_element_ids"] == [17]
    assert failed["findings"][0]["code"] == "nonpositive_c3d10_jacobian"

    for overrides in ({"geometry_link": {}}, {"run_id": "other"}, {"solver_input": "other"}):
        archive(mesh, **overrides)
        assert not inspect_run("old")["available"]
    for bad_id in ("missing", "", "../old"):
        assert not inspect_run(bad_id)["ok"]
    for extra in ("*ELEMENT,TYPE=C3D8\n2,1,2,3,4,5,6,7,8\n", "12,1,2,3\n",
                  "*NSET,NSET=bad\nx\n", "*INCLUDE,INPUT=other.inp\n"):
        archive(mesh + extra)
        assert not inspect_run("old")["ok"], extra
    archive(mesh, geometry_link={"solver_input_sha256": "0" * 64})
    mismatch = inspect_run("old")
    assert not mismatch["ok"] and mismatch["solver_input_sha256"] == digest
    for name in (member, prefix + "deck_provenance.json"):
        archive(mesh)
        with zipfile.ZipFile(pkg, "a") as zf, pytest.warns(UserWarning, match="Duplicate name"):
            zf.writestr(name, zf.read(name))
        assert not inspect_run("old")["ok"]


def test_cae_mesh_diagnostics_tool_handles_missing_mesh(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(
        settings, "mesh-diag-tool-empty", "mesh_diag_tool_empty.aieng"
    )
    _build_test_package(pkg_path)

    resp = client.post(
        "/api/agent/invoke-tool",
        json={"tool": "cae.mesh_diagnostics", "input": {"project_id": project_id}},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["tool"] == "cae.mesh_diagnostics"
    assert data["ok"] is False
    assert data["status"] == "missing_mesh"
    assert data["claim_advancement"] == "none"
    assert data["available"] is False


def test_strict_jacobian_retries_solver_safe_folds_and_preserves_good_mesh(tmp_path, monkeypatch):
    gmsh = pytest.importorskip("gmsh")
    settings = _make_settings(tmp_path)
    client = TestClient(create_app(settings))
    project_id, pkg = _make_project(settings, "strict", "strict.aieng")
    _build_real_step_package(pkg)

    def invoke(**kwargs):
        args = dict(project_id=project_id, mesh_size_mm=8, **kwargs)
        return client.post("/api/agent/invoke-tool",
                           json={"tool": "cae.generate_mesh", "input": args}).json()

    from app.simulation_runner import _mesh_here  # In this process, where the measurement can be replaced.
    monkeypatch.setattr("app.simulation_runner._mesh_with_gmsh", _mesh_here)
    # Inject one minSJ failure without changing the box's positive integration points.
    mesh = gmsh.model.mesh
    measure = mesh.getElementQualities
    persistent = False

    def folded(tags, metric):
        values = measure(tags, metric)
        if persistent or not len(mesh.field.list()):
            values[0] = 0
        return values

    monkeypatch.setattr(mesh, "getElementQualities", folded)
    default = invoke()
    assert default["ok"] and default["quality_verdict"] == "warning"
    assert "fold_retry" not in default["quality"]["jacobian"]

    strict = invoke(strict_jacobian=True)
    assert strict["ok"], strict
    jacobian = strict["quality"]["jacobian"]
    assert jacobian["fold_retry"]["attempts"] == 1
    assert jacobian["min_scaled_jacobian"] > 0
    good = pkg.read_bytes()

    persistent = True
    failed = invoke(strict_jacobian=True)
    assert not failed["ok"] and failed["code"] == "inverted_elements"
    assert failed["jacobian"]["fold_retry"]["attempts"] == 3
    assert "local_repair_limit" not in failed["jacobian"]
    assert not failed["artifacts"] and pkg.read_bytes() == good

    monkeypatch.setattr("app.simulation_runner._FOLD_RETRY_MAX_ELEMENTS", 1)
    failed = invoke(strict_jacobian=True)
    assert not failed["ok"] and failed["code"] == "inverted_elements"
    assert failed["jacobian"]["local_repair_limit"] == 1
    assert "fold_retry" not in failed["jacobian"]
    assert str(failed["jacobian"]["element_count"]) in failed["message"]
    assert "larger mesh_size_mm" in failed["message"]
    assert not failed["artifacts"] and pkg.read_bytes() == good
    for options in (dict(element_order=1), dict(element_order=2, refine_area_mismatches="token")):
        rejected = invoke(strict_jacobian=True, **options)
        assert not rejected["ok"] and rejected["code"] == "bad_input"
        assert pkg.read_bytes() == good


def test_cae_generate_mesh_tool_meshes_via_invoke(tmp_path: Path) -> None:
    from app.simulation_runner import CANONICAL_MESH_INP_PATH, MESH_METADATA_PATH

    pytest.importorskip("gmsh")
    pytest.importorskip("build123d")
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(settings, "mesh-tool", "mesh_tool.aieng")
    _build_real_step_package(pkg_path)

    resp = client.post(
        "/api/agent/invoke-tool",
        json={"tool": "cae.generate_mesh", "input": {"project_id": project_id, "mesh_size_mm": 8.0}},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("ok") is True, data
    assert data["status"] == "completed"
    assert data["node_count"] > 0
    assert data["element_count"] > 0

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = zf.namelist()
        assert CANONICAL_MESH_INP_PATH in names
        assert MESH_METADATA_PATH in names


# ── source solver deck synthesis (close the decoupled MCP solve loop) ─────────

def test_build_source_deck_from_mesh_structure() -> None:
    from app.simulation_runner import build_source_deck_from_mesh

    nsets = {"FEAT_HOLE_001": [5], "FEAT_BASE_001_L": [4], "EMPTY_SET": []}
    deck, empty = build_source_deck_from_mesh(_MINIMAL_MESH_INP, _SETUP_YAML, nsets)

    # Mesh preserved + a solid section assigned to the volume element set.
    assert "*NODE" in deck.upper()
    assert "*ELEMENT" in deck.upper()
    assert "*SOLID SECTION, ELSET=EALL, MATERIAL=Al6061-T6" in deck
    # NSETs named per cae_entity so the deck generator's BC/load targets resolve.
    assert "*NSET, NSET=FEAT_HOLE_001" in deck
    assert "*NSET, NSET=FEAT_BASE_001_L" in deck
    # Empty sets are reported, never emitted as a dangling NSET reference.
    assert "*NSET, NSET=EMPTY_SET" not in deck
    assert empty == ["EMPTY_SET"]
    # All-nodes set for thermal-structural *INITIAL CONDITIONS (#371).
    assert "*NSET, NSET=NALL" in deck


# A Gmsh-style mesh mixing 3D solids (C3D4) with 2D surface elements (CPS3) and
# Gmsh's comma-attached EALL set — the two things that broke real CalculiX.
_MIXED_GMSH_MESH_INP = """\
*Node
1, 0.0, 0.0, 0.0
2, 10.0, 0.0, 0.0
3, 5.0, 10.0, 0.0
4, 5.0, 5.0, 10.0
*Element, type=C3D4, ELSET=Volume1
1, 1, 2, 3, 4
*Element, type=CPS3, ELSET=Surface1
2, 1, 2, 3
3, 2, 3, 4
*ELSET,ELSET=EALL
1
*ELSET,ELSET=SURF1
2, 3
"""


def test_build_source_deck_is_solid_only_and_canonical() -> None:
    from app.simulation_runner import build_source_deck_from_mesh

    deck, empty = build_source_deck_from_mesh(
        _MIXED_GMSH_MESH_INP, _SETUP_YAML, {"FIXED_END": [1, 2]}
    )

    # 2D surface elements are dropped — mixing them with C3D4 aborts ccx (gen3delem).
    assert "CPS3" not in deck.upper()
    assert "2, 1, 2, 3" not in deck   # the CPS3 element data line is gone
    assert "3, 2, 3, 4" not in deck
    # The solid element is re-emitted under a canonical EALL header (one space,
    # which the deck generator's mesh extractor recognizes — Gmsh's comma form
    # was silently dropped, leaving EALL undefined).
    assert "*ELEMENT, TYPE=C3D4, ELSET=EALL" in deck
    assert "1, 1, 2, 3, 4" in deck     # the C3D4 element survives
    assert "*SOLID SECTION, ELSET=EALL" in deck
    # Gmsh's own comma-attached sets are not carried through verbatim.
    assert "*ELSET,ELSET=SURF1" not in deck
    assert "*NSET, NSET=FIXED_END" in deck
    assert empty == []


def test_synthesized_deck_mesh_section_survives_deck_generator_extraction() -> None:
    """Regression for the bug where Gmsh's comma-attached *ELSET,ELSET=EALL was
    dropped by the core deck generator, leaving *SOLID SECTION referencing an
    undefined EALL. The canonical solid-only deck must round-trip through
    _extract_mesh_section with EALL + the solid elements intact."""
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_WORKSPACE_ROOT / "aieng" / "src"))
    from aieng.simulation.deck_generator import _extract_mesh_section
    from app.simulation_runner import build_source_deck_from_mesh

    deck, _ = build_source_deck_from_mesh(
        _MIXED_GMSH_MESH_INP, _SETUP_YAML, {"FIXED_END": [1, 2]}
    )
    mesh_section = _extract_mesh_section(deck)
    assert mesh_section is not None
    upper = mesh_section.upper()
    assert "ELSET=EALL" in upper          # EALL defined (was dropped before the fix)
    assert "C3D4" in upper                # solid elements retained
    assert "CPS3" not in upper            # surface elements never present


def _replace_member(pkg_path: Path, member: str, content: bytes) -> None:
    """Replace a member inside an existing .aieng zip package atomically."""
    tmp = pkg_path.with_suffix(".tmp.aieng")
    with zipfile.ZipFile(pkg_path, "r") as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            if item.filename != member:
                dst.writestr(item, src.read(item.filename))
        dst.writestr(member, content)
    tmp.replace(pkg_path)


def _build_meshed_setup_package(pkg_path: Path) -> None:
    """A package with a mesh + setup + cae_mapping but NO imported source deck."""
    from app.simulation_runner import CANONICAL_MESH_INP_PATH

    pkg_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1", "model_id": "src-deck-test"}))
        zf.writestr("geometry/topology_map.json", json.dumps(_TOPOLOGY))
        zf.writestr("geometry/generated.step", _FAKE_STEP)
        zf.writestr("simulation/setup.yaml", yaml.dump(_SETUP_YAML))
        zf.writestr("simulation/cae_mapping.json", json.dumps(_CAE_MAPPING))
        zf.writestr(CANONICAL_MESH_INP_PATH, _MINIMAL_MESH_INP)


@pytest.mark.parametrize("section,selector,levels,valid,recovered", [
    ("boundary_conditions", "both outermost top faces", {"a": 5, "b": 4}, False, False),
    ("boundary_conditions", "both outermost top faces", {"a": 5}, False, False),
    ("loads", "all outermost top faces", {"a": 5, "b": 5, "c": 5}, False, False),
    ("loads", "all outermost top faces", {"a": 4, "c": 5, "d": 5}, False, False),
    ("boundary_conditions", "both outermost top faces", {"a": 5, "c": 5}, True, True),
    ("loads", "all outermost top faces", {"a": 6, "b": 6}, True, False),
])
def test_outer_group_after_edit(tmp_path, section, selector, levels, valid, recovered):
    from app.project_io import compute_topology_hash
    from app.simulation_runner import normalize_cae_bindings

    def topology(pads):
        return {"entities": [
            {"id": fid, "type": "face", "surface_type": "plane", "area": 10,
             "normal": [0, 0, 1], "center": [i * 10, 0, z]}
            for i, (fid, z) in enumerate(pads.items())
        ]}

    pkg = tmp_path / "pads.aieng"
    physics = ({"type": "fixed"} if section == "boundary_conditions" else
               {"type": "force", "direction": [0, 0, -1], "value_n": 50})
    entries = [{**physics, "id": f"entry_{fid}", "target": f"@face:{fid}",
                "target_selector": selector, "target_signature": {"surface_type": "plane", "area": 10}}
               for fid in ("a", "b")]
    original = topology({"a": 5, "b": 5})
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("geometry/topology_map.json", json.dumps(original))
        zf.writestr("simulation/setup.yaml", yaml.dump({"topology_hash": compute_topology_hash(original)}))
        zf.writestr(f"simulation/cae_imports/parsed_{section}.json", json.dumps({section: entries}))
    normalize_cae_bindings(pkg)
    assert validate_cae_topology_references(pkg)["valid"]
    _replace_member(pkg, "geometry/topology_map.json", json.dumps(topology(levels)).encode())
    report = normalize_cae_bindings(pkg)
    result = validate_cae_topology_references(pkg)
    if "b" in levels:
        assert result["hash_status"] == "mismatch" and not result["missing_face_ids"]
    assert bool(report["rebound_from_selector"]) is recovered, report
    assert result["valid"] is valid, result
    assert result["references_reverified"] is valid, result
    if not valid:
        now = ", ".join(sorted(fid for fid, z in levels.items() if z == max(levels.values())))
        [warning] = [w for w in result["warnings"] if selector in w]
        # "both" refuses one face, so that phrase then picks nothing.
        assert f"holds a, b, and the words now pick {'no clear group' if now == 'a' else now}." in warning


def test_an_unsplittable_area_group_keeps_warning_on_a_cached_deck(tmp_path: Path) -> None:
    """The up-to-date return dropped `area_shares`, so the warning vanished.

    A group whose shares cannot be re-split keeps its authored values on every
    deck; the second call must say so as plainly as the first.
    """
    from app.simulation_runner import ensure_source_deck_from_mesh

    pkg = tmp_path / "meshed.aieng"
    _build_meshed_setup_package(pkg)
    loads = [
        {"id": f"load_{i}", "type": "force", "target": target, "target_selector": "top",
         "value_n": 300.0, "direction": [0.0, 0.0, -1.0],
         "load_share_basis": "area", "total_force_n": 1000.0}   # 600 != 1000
        for i, target in enumerate(["FEAT_HOLE_001", "FEAT_BASE_001_L"], start=1)
    ]
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("simulation/cae_imports/parsed_loads.json", json.dumps({"loads": loads}))

    first = ensure_source_deck_from_mesh(pkg)
    again = ensure_source_deck_from_mesh(pkg)

    assert again["reason"] == "up_to_date", again
    for result in (first, again):
        assert [g["status"] for g in result["area_shares"]] == ["not_recomputed"], result


def test_ensure_source_deck_from_mesh_synthesizes_and_is_idempotent(tmp_path: Path) -> None:
    from app.simulation_runner import (
        CANONICAL_MESH_INP_PATH,
        SOURCE_SOLVER_DECK_PATH,
        _read_member,
        ensure_source_deck_from_mesh,
    )

    pkg = tmp_path / "meshed.aieng"
    _build_meshed_setup_package(pkg)

    result = ensure_source_deck_from_mesh(pkg)
    assert result["created"] is True
    assert result["status"] == "synthesized"
    assert result["mesh_path"] == CANONICAL_MESH_INP_PATH
    # node 5 -> cylinder face_003 (FEAT_HOLE_001); node 4 -> top face_002 (FEAT_BASE_001_L)
    assert set(result["nset_names"]) == {"FEAT_HOLE_001", "FEAT_BASE_001_L"}

    deck_bytes = _read_member(pkg, SOURCE_SOLVER_DECK_PATH)
    assert deck_bytes is not None
    assert b"*NSET, NSET=FEAT_HOLE_001" in deck_bytes

    # Idempotent: an existing (or imported) source deck is never overwritten.
    again = ensure_source_deck_from_mesh(pkg)
    assert again["created"] is False
    assert again["status"] == "exists"
    # A repeat call still says HOW each set was bound — `geometric_band` is an
    # approximation, and the up-to-date return used to drop that.
    assert result["binding_methods"]
    assert again["binding_methods"] == result["binding_methods"]


def test_ensure_source_deck_from_mesh_no_mesh(tmp_path: Path) -> None:
    from app.simulation_runner import ensure_source_deck_from_mesh

    pkg = tmp_path / "nomesh.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", "{}")
    result = ensure_source_deck_from_mesh(pkg)
    assert result["created"] is False
    assert result["status"] == "no_mesh"


def test_generate_solver_input_consumes_synthesized_source_deck(tmp_path: Path) -> None:
    """End-to-end (no ccx): a meshed+setup package with no imported source deck
    now produces a runnable solver input deck via the staged MCP path, because
    cae.generate_solver_input synthesizes the source deck from the mesh first."""
    from app import aieng_bridge, simulation_runner
    from app.simulation_runner import _read_member

    pkg = tmp_path / "loop.aieng"
    _build_meshed_setup_package(pkg)

    synth = simulation_runner.ensure_source_deck_from_mesh(pkg)
    assert synth["created"] is True

    result = aieng_bridge.generate_solver_input(
        pkg, aieng_root=_WORKSPACE_ROOT / "aieng", run_id="run_001", overwrite=True
    )
    assert result["status"] == "ok"
    assert result["out_path"] == "simulation/runs/run_001/solver_input.inp"

    # The assembled deck binds the BC to the synthesized NSET name + has a step.
    deck = _read_member(pkg, "simulation/runs/run_001/solver_input.inp")
    assert deck is not None
    text = deck.decode(errors="replace")
    assert "FEAT_HOLE_001" in text   # fixed-support BC target NSET
    assert "*STEP" in text
    assert "*STATIC" in text


def _parse_physics_cards(deck: str) -> dict[str, Any]:
    """Extract the solver-result-bearing cards from a CalculiX deck so the two
    assemblers can be compared structurally (#352): elastic constants, density,
    and the normalized *set* of *BOUNDARY / *CLOAD lines (target NSET, DOFs,
    value). Comparing the full sets — not just a sample substring — catches any
    drift in DOF mapping, force-per-node distribution, or unit conversion."""
    cards: dict[str, Any] = {"elastic": None, "density": None, "boundary": set(), "cload": set()}
    section: str | None = None
    for raw in deck.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("**"):
            continue
        up = ln.upper()
        if up.startswith("*ELASTIC"):
            section = "elastic"
            continue
        if up.startswith("*DENSITY"):
            section = "density"
            continue
        if up.startswith("*BOUNDARY"):
            section = "boundary"
            continue
        if up.startswith("*CLOAD"):
            section = "cload"
            continue
        if ln.startswith("*"):
            section = None
            continue
        parts = [p.strip() for p in ln.split(",")]
        if section == "elastic" and cards["elastic"] is None:
            cards["elastic"] = (float(parts[0]), float(parts[1]))
        elif section == "density" and cards["density"] is None:
            cards["density"] = float(parts[0])
        elif section == "boundary":
            target = parts[0].upper()
            dof_start = int(float(parts[1]))
            dof_end = int(float(parts[2])) if len(parts) > 2 else dof_start
            value = float(parts[3]) if len(parts) > 3 else 0.0
            cards["boundary"].add((target, dof_start, dof_end, round(value, 6)))
        elif section == "cload":
            target = parts[0].upper()
            dof = int(float(parts[1]))
            value = float(parts[2])
            cards["cload"].add((target, dof, round(value, 6)))
    return cards


def test_legacy_and_core_static_deck_semantics_match(tmp_path: Path) -> None:
    """Regression guard for #352: the legacy REST runner and canonical MCP deck
    path must agree on the static setup semantics that affect solver results."""
    from app import aieng_bridge, simulation_runner
    from app.simulation_runner import _build_calculix_deck, _read_member

    def _first_numeric_after(deck: str, keyword: str) -> float:
        lines = deck.splitlines()
        for idx, line in enumerate(lines):
            if line.strip().upper() == keyword.upper():
                return float(lines[idx + 1].split(",", 1)[0].strip())
        raise AssertionError(f"{keyword} not found in deck:\n{deck}")

    pkg = tmp_path / "parity.aieng"
    _build_meshed_setup_package(pkg)
    simulation_runner.ensure_source_deck_from_mesh(pkg)
    core_result = aieng_bridge.generate_solver_input(
        pkg, aieng_root=_WORKSPACE_ROOT / "aieng", run_id="run_parity", overwrite=True
    )
    assert core_result["status"] == "ok"
    core_deck = _read_member(pkg, "simulation/runs/run_parity/solver_input.inp").decode()

    nsets = {"FEAT_HOLE_001": [5], "FEAT_BASE_001_L": [4]}
    legacy_deck, bc_count, load_count = _build_calculix_deck(
        _MINIMAL_MESH_INP, _SETUP_YAML, nsets, _CAE_MAPPING
    )
    assert bc_count == 1
    assert load_count == 1

    # Solid elements expose translational DOFs only; both paths must avoid the
    # old legacy 1..6 rotational constraint.
    assert "FEAT_HOLE_001, 1, 3" in legacy_deck
    assert "FEAT_HOLE_001, 1, 3" in core_deck
    assert "FEAT_HOLE_001, 1, 6" not in legacy_deck
    assert "FEAT_HOLE_001, 1, 6" not in core_deck

    # setup.yaml density is kg/m^3; both decks must emit tonne/mm^3.
    assert abs(_first_numeric_after(legacy_deck, "*DENSITY") - 2.7e-9) < 1e-15
    assert abs(_first_numeric_after(core_deck, "*DENSITY") - 2.7e-9) < 1e-15

    # The downward setup load must remain negative and distributed over the NSET.
    assert "FEAT_BASE_001_L, 3, -500.000000" in legacy_deck
    assert "FEAT_BASE_001_L, 3, -500.000000" in core_deck

    # Structural parity: the two assemblers must emit the SAME set of
    # result-bearing cards, not merely share a sampled substring. Any future
    # drift in elastic constants, density units, the DOF range of a constraint,
    # or the per-node force distribution now fails this guard.
    legacy_cards = _parse_physics_cards(legacy_deck)
    core_cards = _parse_physics_cards(core_deck)
    assert legacy_cards["elastic"] == core_cards["elastic"], (legacy_cards, core_cards)
    assert legacy_cards["density"] == core_cards["density"], (legacy_cards, core_cards)
    assert legacy_cards["boundary"] == core_cards["boundary"], (legacy_cards, core_cards)
    assert legacy_cards["cload"] == core_cards["cload"], (legacy_cards, core_cards)

    # Pin the expected physics so a silent same-on-both-sides regression is caught too.
    assert core_cards["elastic"] == (69000.0, 0.33)
    assert core_cards["boundary"] == {("FEAT_HOLE_001", 1, 3, 0.0)}
    assert core_cards["cload"] == {("FEAT_BASE_001_L", 3, -500.0)}


def test_cae_generate_solver_input_synthesizes_source_deck_via_invoke(tmp_path: Path) -> None:
    """Handler wiring: cae.generate_solver_input synthesizes the source deck from a
    persisted mesh, so a meshed+setup project produces a deck via MCP with no
    externally-imported source deck."""
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app, raise_server_exceptions=True)

    project_id, pkg_path = _make_project(settings, "gen-input", "gen_input.aieng")
    _build_meshed_setup_package(pkg_path)

    resp = client.post(
        "/api/agent/invoke-tool",
        json={"tool": "cae.generate_solver_input", "input": {"project_id": project_id, "overwrite": True}},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("ok") is True, data
    assert data["status"] == "completed"
    assert data["source_deck_synthesis"]["created"] is True
    assert data["out_path"] == "simulation/runs/run_001/solver_input.inp"

    with zipfile.ZipFile(pkg_path, "r") as zf:
        assert "simulation/cae_imports/source_solver_deck.inp" in zf.namelist()
        assert "simulation/runs/run_001/solver_input.inp" in zf.namelist()


def test_ensure_source_deck_from_mesh_resynthesizes_when_cae_mapping_changes(tmp_path: Path) -> None:
    """Changing cae_mapping.json invalidates the cached source deck hash and triggers re-synthesis."""
    from app.simulation_runner import (
        SOURCE_SOLVER_DECK_PATH,
        _SYNTH_MARKER_PATH,
        _read_member,
        ensure_source_deck_from_mesh,
    )

    pkg = tmp_path / "resynth-mapping.aieng"
    _build_meshed_setup_package(pkg)

    first = ensure_source_deck_from_mesh(pkg)
    assert first["created"] is True
    assert first["status"] == "synthesized"
    first_hash = first["input_hash"]
    original_deck = _read_member(pkg, SOURCE_SOLVER_DECK_PATH)
    assert original_deck is not None

    # Mutate cae_mapping (add a new mapping) and re-run.
    import copy
    new_mapping = copy.deepcopy(_CAE_MAPPING)
    new_mapping["mappings"].append({
        "cae_entity": "EXTRA_NSET",
        "maps_to": {"feature_id": "feat_extra", "role": "contact"},
        "face_ids": ["face_002"],
    })
    _replace_member(pkg, "simulation/cae_mapping.json", json.dumps(new_mapping).encode())

    second = ensure_source_deck_from_mesh(pkg)
    assert second["created"] is True
    assert second["status"] == "synthesized"
    assert second["input_hash"] != first_hash
    second_deck = _read_member(pkg, SOURCE_SOLVER_DECK_PATH)
    assert second_deck is not None
    assert second_deck != original_deck
    assert b"*NSET, NSET=EXTRA_NSET" in second_deck

    stored_marker = _read_member(pkg, _SYNTH_MARKER_PATH)
    assert stored_marker is not None
    assert json.loads(stored_marker)["input_hash"] == second["input_hash"]

    # Same inputs again -> exists, no re-synthesis.
    third = ensure_source_deck_from_mesh(pkg)
    assert third["created"] is False
    assert third["status"] == "exists"
    assert third["input_hash"] == second["input_hash"]


def test_ensure_source_deck_from_mesh_resynthesizes_when_mesh_changes(tmp_path: Path) -> None:
    """Changing the mesh deck invalidates the cached source deck hash and triggers re-synthesis."""
    from app.simulation_runner import (
        CANONICAL_MESH_INP_PATH,
        SOURCE_SOLVER_DECK_PATH,
        _read_member,
        ensure_source_deck_from_mesh,
    )

    pkg = tmp_path / "resynth-mesh.aieng"
    _build_meshed_setup_package(pkg)

    first = ensure_source_deck_from_mesh(pkg)
    assert first["created"] is True
    first_hash = first["input_hash"]
    original_deck = _read_member(pkg, SOURCE_SOLVER_DECK_PATH)

    # Add an extra node/element to the mesh.
    new_mesh = _MINIMAL_MESH_INP.rstrip() + "\n6, 20.0, 5.0, 10.0\n*Element, type=C3D4, ELSET=EALL\n3, 2, 3, 4, 6\n"
    _replace_member(pkg, CANONICAL_MESH_INP_PATH, new_mesh.encode())

    second = ensure_source_deck_from_mesh(pkg)
    assert second["created"] is True
    assert second["status"] == "synthesized"
    assert second["input_hash"] != first_hash
    assert _read_member(pkg, SOURCE_SOLVER_DECK_PATH) != original_deck


def test_validate_cae_mapping_flags_corrupt_package(tmp_path: Path) -> None:
    """_validate_cae_mapping_for_solver reports invalid instead of hiding a corrupt package."""
    from app.runtime_registry.cae import _validate_cae_mapping_for_solver

    pkg = tmp_path / "corrupt.aieng"
    pkg.write_bytes(b"not a zip")
    result = _validate_cae_mapping_for_solver(pkg)
    assert result["valid"] is False
    assert any("read package" in w.lower() for w in result["warnings"])


def test_validate_cae_mapping_flags_broken_topology(tmp_path: Path) -> None:
    """_validate_cae_mapping_for_solver treats unverifiable face IDs as missing when topology is broken."""
    from app.runtime_registry.cae import _validate_cae_mapping_for_solver

    pkg = tmp_path / "bad-topo.aieng"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"model_id": "bad-topo"}))
        zf.writestr("simulation/setup.yaml", yaml.dump({
            "loads": [{"id": "l1", "type": "force", "target_feature": "top", "value": 100}],
        }))
        zf.writestr("simulation/cae_mapping.json", json.dumps({
            "mappings": [
                {"cae_entity": "top_nset", "maps_to": {"feature_id": "top"}, "face_ids": ["face_001"]},
            ]
        }))
        zf.writestr("geometry/topology_map.json", "not valid json")

    result = _validate_cae_mapping_for_solver(pkg)
    assert result["valid"] is False
    assert "face_001" in result["missing_face_ids"]
    assert any("topology_map.json" in w for w in result["warnings"])


def test_solve_package_static_refuses_rebind_when_ambiguous(tmp_path: Path) -> None:
    from app.simulation_runner import solve_package_static

    baseline_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_old", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 10, 10, 10]},
        ]
    }
    baseline_mapping = {
        "schema_version": "0.1",
        "ai_generated": True,
        "mappings": [
            {"cae_entity": "X", "maps_to": {"feature_id": "x"}, "face_ids": ["face_old"]},
        ],
    }
    baseline_pkg = tmp_path / "baseline.aieng"
    _build_package_from_topology(baseline_pkg, baseline_topology, cae_mapping=baseline_mapping)

    variant_topology = {
        "entities": [
            {"id": "body_1", "type": "solid", "bounding_box": [0, 0, 0, 100, 50, 10]},
            {"id": "face_a", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0, 0, 10, 10, 10, 10]},
            {"id": "face_b", "type": "face", "surface_type": "plane", "body_id": "body_1",
             "area": 100.0, "normal": [0, 0, 1], "bounding_box": [0.1, 0.1, 10, 10.1, 10.1, 10]},
        ]
    }
    variant_pkg = tmp_path / "variant.aieng"
    _build_package_from_topology(variant_pkg, variant_topology, cae_mapping=baseline_mapping)

    with patch("app.simulation_runner.check_simulation_tools", return_value={"ready": True, "missing": []}):
        result = solve_package_static(
            variant_pkg,
            rebind_faces=True,
            baseline_package_path=baseline_pkg,
        )

    assert result["solver_executed"] is False
    assert result["status"] == "stale_topology_references"
    assert "rebind_report" in result


# ── #376: agent-surface CAE setup normalization ───────────────────────────────

def test_canonical_material_converts_si_to_mm_mpa_tonne() -> None:
    """Documented flat-SI material -> the deck generator's mm-MPa-tonne form."""
    from app import simulation_runner as sr

    m = sr._canonical_material(
        {
            "name": "aluminum_6061",
            "youngs_modulus_pa": 69e9,
            "poisson_ratio": 0.33,
            "density_kg_m3": 2700,
            "yield_strength_pa": 276e6,
        }
    )
    assert m["elastic"]["youngs_modulus"] == 69000.0  # Pa -> MPa
    assert m["elastic"]["poisson_ratio"] == 0.33
    assert m["density"] == 2.7e-09  # kg/m^3 -> t/mm^3, clean width (no FP noise)
    assert m["yield_strength"] == 276.0  # Pa -> MPa


def test_canonical_material_carries_thermal_properties() -> None:
    """Thermal conductivity + expansion pass through for thermal / thermal-structural."""
    from app import simulation_runner as sr

    m = sr._canonical_material(
        {"name": "al", "thermal_conductivity_w_mk": 167.0, "thermal_expansion_per_k": 2.4e-5,
         "specific_heat_j_kg_k": 900.0}
    )
    assert m["conductivity"] == 167.0
    assert m["expansion"] == 2.4e-5
    assert m["specific_heat_j_kg_k"] == 900.0


def test_canonical_material_leaves_canonical_form_untouched() -> None:
    from app import simulation_runner as sr

    m = sr._canonical_material(
        {"name": "al", "elastic": {"youngs_modulus": 69000, "poisson_ratio": 0.3}, "density": 2.7e-9}
    )
    assert m["elastic"]["youngs_modulus"] == 69000
    assert m["density"] == 2.7e-9


def test_normalize_cae_bindings_derives_mapping_from_face_targets(tmp_path: Path) -> None:
    """The documented pointer-centric agent path (no hand-written cae_mapping) is
    normalized into a runnable setup: @face targets -> derived NSET mapping,
    load_cases loads -> parsed_loads, SI material -> canonical material (#376)."""
    from app import simulation_runner as sr

    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr(
            "geometry/topology_map.json",
            json.dumps({"entities": [
                {"type": "face", "id": "face_005"},
                {"type": "face", "id": "face_016"},
            ]}),
        )
        zf.writestr(
            "simulation/cae_imports/parsed_boundary_conditions.json",
            json.dumps({"boundary_conditions": [
                {"id": "bc_fixed", "target": "@face:face_005", "dof_start": 1, "dof_end": 3, "value": 0}
            ]}),
        )
        zf.writestr(
            "simulation/load_cases/load_case_001.json",
            json.dumps({"id": "load_case_001", "loads": [
                {"id": "load_001", "target": "@face:face_016", "dof": 3, "value": -500}
            ]}),
        )
        zf.writestr(
            "simulation/cae_imports/parsed_materials.json",
            json.dumps({"materials": [
                {"name": "aluminum_6061", "youngs_modulus_pa": 69e9, "poisson_ratio": 0.33, "density_kg_m3": 2700}
            ]}),
        )

    result = sr.normalize_cae_bindings(pkg)

    assert result["normalized"] is True
    assert result["loads_promoted"] is True
    assert result["materials_normalized"] is True
    assert len(result["derived_entities"]) == 2

    mapping = json.loads(sr._read_member(pkg, "simulation/cae_mapping.json"))
    bound = {m["cae_entity"]: m["face_ids"] for m in mapping["mappings"]}
    assert sorted(v[0] for v in bound.values()) == ["face_005", "face_016"]

    # loads promoted into parsed_loads.json with the target rewritten to the NSET
    loads = json.loads(sr._read_member(pkg, "simulation/cae_imports/parsed_loads.json"))["loads"]
    assert len(loads) == 1
    assert loads[0]["target"] in bound  # an NSET name, no longer "@face:..."
    assert not loads[0]["target"].startswith("@face")

    # BC target rewritten to the NSET name too
    bcs = json.loads(
        sr._read_member(pkg, "simulation/cae_imports/parsed_boundary_conditions.json")
    )["boundary_conditions"]
    assert bcs[0]["target"] in bound

    # material canonicalized with an elastic block in MPa
    mats = json.loads(sr._read_member(pkg, "simulation/cae_imports/parsed_materials.json"))["materials"]
    assert mats[0]["elastic"]["youngs_modulus"] == 69000.0

    # idempotent: a second pass changes nothing
    again = sr.normalize_cae_bindings(pkg)
    assert again["derived_entities"] == []
    assert again["loads_promoted"] is False


def test_ensure_source_deck_reports_faces_that_caught_no_nodes(tmp_path: Path) -> None:
    """A load/BC face that resolves to zero mesh nodes is reported with its @face
    pointer so the solver-input gate can refuse a silently-wrong solve (#376)."""
    from app import simulation_runner as sr

    mesh = (
        "*NODE\n"
        "1, 0,0,0\n2, 10,0,0\n3, 10,10,0\n4, 0,10,0\n"
        "5, 0,0,10\n6, 10,0,10\n7, 10,10,10\n8, 0,10,10\n"
        "*ELEMENT, TYPE=C3D8, ELSET=EALL\n1, 1,2,3,4,5,6,7,8\n"
    )
    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr("simulation/mesh/mesh.inp", mesh)
        zf.writestr(
            "geometry/topology_map.json",
            json.dumps({"entities": [
                {"type": "face", "id": "face_bottom", "surface_type": "plane",
                 "normal": [0, 0, -1], "center": [5, 5, 0],
                 "bounding_box": [0, 0, 0, 10, 10, 0]},
                {"type": "face", "id": "face_ghost", "surface_type": "plane",
                 "normal": [0, 0, 1], "center": [5, 5, 1000],
                 "bounding_box": [0, 0, 1000, 10, 10, 1000]},  # far from every node
            ]}),
        )
        zf.writestr(
            "simulation/cae_mapping.json",
            json.dumps({"schema_version": "0.1", "mappings": [
                {"cae_entity": "BASE", "face_ids": ["face_bottom"], "maps_to": {"feature_id": "f1"}},
                {"cae_entity": "LOAD", "face_ids": ["face_ghost"], "maps_to": {"feature_id": "f2"}},
            ]}),
        )

    result = sr.ensure_source_deck_from_mesh(pkg)

    assert result["status"] == "synthesized"
    assert "BASE" in result["nset_names"]  # bottom face caught the 4 z=0 nodes
    assert result["empty_nsets"] == ["LOAD"]  # ghost face caught nothing
    assert result["empty_nset_faces"]["LOAD"] == ["@face:face_ghost"]


def test_read_parsed_setup_members_collects_present_artifacts(tmp_path: Path) -> None:
    """The runtime deck path must carry the package's parsed_* setup artifacts.

    Regression: the synthesized runtime package held only manifest + setup.yaml
    + cae_mapping + source deck, so the core generator lost its fallback to
    parsed_boundary_conditions/parsed_loads. A package that
    cae.generate_solver_input decks fine (it reads the full package) failed here
    with "missing required setup: boundary_conditions, loads" — which blocked
    every sizing-sweep / DOE / mesh-convergence variant.
    """
    import app.simulation_runner as sr

    pkg = tmp_path / "p.aieng"
    with zipfile.ZipFile(pkg, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"schema_version": "0.1"}))
        zf.writestr(
            "simulation/cae_imports/parsed_boundary_conditions.json",
            json.dumps({"boundary_conditions": [{"id": "bc", "target": "FIXED_END"}]}),
        )
        zf.writestr(
            "simulation/cae_imports/parsed_loads.json",
            json.dumps({"loads": [{"id": "ld", "target": "LOAD_END", "dof": 3, "value": -50}]}),
        )
        # parsed_materials deliberately absent — only present members are carried

    members = sr._read_parsed_setup_members(pkg)

    assert set(members) == {
        "simulation/cae_imports/parsed_boundary_conditions.json",
        "simulation/cae_imports/parsed_loads.json",
    }
    assert json.loads(members["simulation/cae_imports/parsed_loads.json"])["loads"][0]["value"] == -50


def test_core_deck_from_mesh_writes_parsed_members_into_runtime_package(monkeypatch) -> None:
    """_build_core_solver_deck_from_mesh must place the parsed_* artifacts in the
    package it hands to the core deck generator."""
    import app.simulation_runner as sr

    seen: dict = {}

    def _fake_generate(pkg_path, run_id="", overwrite=False):
        with zipfile.ZipFile(pkg_path, "a") as zf:
            seen["members"] = set(zf.namelist())
            zf.writestr(f"simulation/runs/{run_id}/solver_input.inp", "*HEADING\ndeck\n")
        return {"warnings": []}

    import aieng.simulation.deck_generator as dg

    monkeypatch.setattr(dg, "generate_solver_input_package", _fake_generate)
    monkeypatch.setattr(
        sr, "build_source_deck_from_mesh", lambda *_a, **_k: ("*HEADING\nsrc\n", [])
    )

    parsed = {
        "simulation/cae_imports/parsed_loads.json": b'{"loads": []}',
        "simulation/cae_imports/parsed_boundary_conditions.json": b'{"boundary_conditions": []}',
    }
    sr._build_core_solver_deck_from_mesh(
        "*NODE\n", {"material_name": "Al"}, {"FIXED_END": [1]}, {"mappings": []},
        run_id="t", parsed_members=parsed,
    )

    assert parsed.keys() <= seen["members"], seen["members"]


# ── Face-binding re-verification (evidence beats suspicion) ───────────────────

def test_annotate_records_bound_face_character(tmp_path: Path) -> None:
    """Binding-time annotation is what makes later re-verification possible."""
    from app.project_io import annotate_cae_mapping_face_character

    pkg = tmp_path / "annot.aieng"
    _build_test_package_with_hash(pkg)

    out = annotate_cae_mapping_face_character(pkg)
    assert out["status"] == "ok"
    assert out["annotated_face_ids"]

    with zipfile.ZipFile(pkg) as zf:
        mapping = json.loads(zf.read("simulation/cae_mapping.json"))
    sigs = [m.get("face_signatures") for m in mapping["mappings"] if m.get("face_signatures")]
    assert sigs, "no face_signatures were written"
    # character only — NOT position/area, which a dimensional edit is meant to change
    for sig in sigs:
        for face_sig in sig.values():
            assert set(face_sig) <= {"surface_type", "normal"}


def test_stale_flag_is_forgiven_when_every_face_reverifies(tmp_path: Path) -> None:
    """A dimensional edit marks the mapping stale but breaks nothing.

    Measured on the reference beam: after a thickness edit all six face ids still
    resolve. The old rule declared the setup invalid anyway, which is what forced
    adaptive-rebind machinery into every solver path — and mesh convergence,
    which forgot to pass it, could not complete a single solve.
    """
    from app.project_io import (
        annotate_cae_mapping_face_character,
        validate_cae_topology_references,
    )

    pkg = tmp_path / "stale_ok.aieng"
    _build_test_package_with_hash(pkg)
    annotate_cae_mapping_face_character(pkg)

    with zipfile.ZipFile(pkg) as zf:
        mapping = json.loads(zf.read("simulation/cae_mapping.json"))
    mapping["stale"] = True  # what every CAD write sets
    _build_test_package_with_hash(pkg, cae_mapping=mapping)

    result = validate_cae_topology_references(pkg)
    assert result["cae_mapping_stale"] is True
    assert result["references_reverified"] is True
    assert result["valid"] is True
    assert "re-verified" in result["reverification_note"]


def test_reverification_refuses_when_a_bound_face_changed_character(tmp_path: Path) -> None:
    """A face that flipped direction is no longer the face the load was bound to."""
    from app.project_io import (
        annotate_cae_mapping_face_character,
        validate_cae_topology_references,
    )

    pkg = tmp_path / "flipped.aieng"
    _build_test_package_with_hash(pkg)
    annotate_cae_mapping_face_character(pkg)

    with zipfile.ZipFile(pkg) as zf:
        mapping = json.loads(zf.read("simulation/cae_mapping.json"))
    # pretend it was bound to a face pointing the other way
    for entry in mapping["mappings"]:
        for fid, sig in (entry.get("face_signatures") or {}).items():
            if isinstance(sig.get("normal"), list) and len(sig["normal"]) == 3:
                sig["normal"] = [-float(c) for c in sig["normal"]]
                break
    mapping["stale"] = True
    _build_test_package_with_hash(pkg, cae_mapping=mapping)

    result = validate_cae_topology_references(pkg)
    assert result["face_character_mismatches"], "a flipped normal must be caught"
    assert result["references_reverified"] is False
    assert result["valid"] is False


def test_legacy_mapping_without_signatures_keeps_the_conservative_refusal(tmp_path: Path) -> None:
    """No silent loosening for packages we cannot actually check.

    A mapping written before face_signatures existed carries no evidence of what
    the binding pointed at, so a stale flag still refuses — existence alone is
    not proof the id still means the same physical face.
    """
    from app.project_io import validate_cae_topology_references

    pkg = tmp_path / "legacy.aieng"
    mapping = json.loads(json.dumps(_CAE_MAPPING))
    mapping["stale"] = True
    _build_test_package_with_hash(pkg, cae_mapping=mapping)

    result = validate_cae_topology_references(pkg)
    assert result["references_reverified"] is False
    assert result["valid"] is False
