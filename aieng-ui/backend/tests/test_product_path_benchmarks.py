"""Authoritative benchmarks run through the PRODUCT path, not around it.

The NAFEMS suite in `aieng/src/aieng/nafems_verification.py` solves hand-written
C3D8 decks, so it never touches the path users take: build123d geometry ->
`cae.setup_static` / `cae.apply_setup_patch` -> `cae.generate_mesh` (gmsh,
C3D10) -> `cae.generate_solver_input` -> `cae.run_solver`. That is how the
default path once ran 2x off while the suite stayed green. Every case here goes
through `runtime.invoke_tool`, the surface a connected agent drives, and is
checked against a closed form or a published reference value.

Reference values and tolerances (measured value at the time of writing in
brackets; tolerance chosen so a real regression fails and mesh noise does not):

- Uniform tension patch test, symmetry rollers on three faces: sigma_xx = F/A
  at EVERY node, u_x(L) = F L / (E A) — exact for any mesh. Tol 0.1 %
  [0.001 %]. Before this module's fixes: peak von Mises +295 %, u_x +11.4 %.
- End-loaded cantilever via `cae.setup_static`: sigma_xx at mid-span top fibre
  = M c / I (Saint-Venant flexure, exact away from the ends), tol 1 %
  [-0.02 %]; tip deflection vs Timoshenko F L^3/(3EI) + F L/(k G A), k = 5/6,
  tol 2 % [-0.76 %; the fully clamped face is stiffer than beam theory].
- NAFEMS LE1 elliptic membrane (NAFEMS, "The Standard NAFEMS Benchmarks",
  rev. 3, 1990, test LE1): sigma_yy at D = 92.7 MPa, tol 2 % [+0.02 %]. Needs
  a PRESSURE on the curved outer edge, which the product could not express.
- Cantilever first bending frequency vs Euler-Bernoulli
  f1 = (1.8751^2 / 2 pi) sqrt(EI / (rho A L^4)), L/h = 20, tol 1 % [+0.06 %].
- 1D steady conduction, T fixed at x = 0 and a total heat flux Q on x = L:
  T(x) = T0 + Q x / (k A), exact for any mesh. Tol 0.01 K [5e-4 K].
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import zipfile
from pathlib import Path

import pytest

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]

pytest.importorskip("build123d", reason="the benchmarks need the real CAD stack")
pytest.importorskip("gmsh", reason="the benchmarks need the real mesher")


def _ccx_available() -> bool:
    from app.simulation_runner import _find_ccx

    try:
        return bool(_find_ccx())
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="module")
def bench(tmp_path_factory: pytest.TempPathFactory):
    if not _ccx_available():
        pytest.skip("CalculiX is not runnable here; the gate counts this as a failure")
    from app import runtime
    from app.app_factory import create_app
    from app.config import Settings

    root = tmp_path_factory.mktemp("benchmarks")
    previous_cwd = Path.cwd()
    os.chdir(root)  # `.aieng_cache` is CWD-relative; keep it private to this run
    try:
        workspace = root / "workspace"
        settings = Settings(
            platform_root=root / "platform", workspace_root=workspace,
            data_root=root / "data", aieng_root=_WORKSPACE_ROOT / "aieng",
            sample_step=workspace / "sample.step",
        )
        create_app(settings)
        yield {"runtime": runtime, "settings": settings}
    finally:
        os.chdir(previous_cwd)


def _build(bench, code: str, name: str) -> tuple[str, Path]:
    from app.main import default_project, save_project
    from app.project_io import project_dir

    pid = save_project(bench["settings"], default_project(name))["id"]
    built = bench["runtime"].invoke_tool(
        "cad.execute_build123d",
        {"project_id": pid, "code": code, "timeout": 300, "thumbnail": False},
    )
    assert built["status"] == "ok", built
    return pid, project_dir(bench["settings"], pid) / f"{pid}.aieng"


def _member(pkg: Path, name: str) -> bytes:
    with zipfile.ZipFile(pkg) as zf:
        return zf.read(name)


def _faces(pkg: Path) -> list[dict]:
    topo = json.loads(_member(pkg, "geometry/topology_map.json"))
    return [e for e in topo.get("entities", []) if e.get("type") == "face"]


def _plane(pkg: Path, axis: int, value: float) -> str:
    hits = [
        f["id"] for f in _faces(pkg)
        if f.get("surface_type") == "plane" and abs(abs(f["normal"][axis]) - 1) < 1e-6
        and abs(f["center"][axis] - value) < 1e-6
    ]
    assert len(hits) == 1, hits
    return hits[0]


def _write_setup(bench, pid: str, material: dict, bcs: list, loads: list,
                 analysis_type: str = "static") -> None:
    from aieng.simulation.cae_setup_writer import authored_setup_document

    patches = [
        {"action_type": "create_file", "path": "simulation/solver_settings.json",
         "content": {"solver": "CalculiX", "analysis_type": analysis_type}},
        {"action_type": "create_file", "path": "simulation/cae_imports/parsed_materials.json",
         "content": authored_setup_document("materials", [material], authored_by="benchmark")},
        {"action_type": "create_file",
         "path": "simulation/cae_imports/parsed_boundary_conditions.json",
         "content": authored_setup_document("boundary_conditions", bcs, authored_by="benchmark")},
        {"action_type": "create_file", "path": "simulation/cae_imports/parsed_loads.json",
         "content": authored_setup_document("loads", loads, authored_by="benchmark")},
    ]
    result = bench["runtime"].invoke_tool(
        "cae.apply_setup_patch", {"project_id": pid, "patches": patches}
    )
    assert result.get("status") == "ok", result


def _solve(bench, pid: str, mesh_size_mm: float) -> dict:
    tool = bench["runtime"].invoke_tool
    meshed = tool("cae.generate_mesh", {"project_id": pid, "mesh_size_mm": mesh_size_mm})
    assert meshed["status"] == "completed", meshed
    deck = tool("cae.generate_solver_input", {"project_id": pid, "run_id": "run_001"})
    assert deck["status"] == "completed", deck
    # Generous timeout: the default 120 s is meant for interactive use, and a
    # loaded CI runner (or a parallel suite) must not turn a benchmark into a
    # timeout. The errors/diagnosis are named in the message if it still fails.
    solved = tool("cae.run_solver", {
        "project_id": pid, "input_deck_path": "simulation/runs/run_001/solver_input.inp",
        "timeout_seconds": 900,
    })
    assert solved["status"] == "completed", (
        solved.get("errors"), solved.get("diagnosis"), solved.get("warnings")
    )
    return {"mesh": meshed, "deck": deck, "solve": solved}


def _frd(pkg: Path) -> dict:
    from aieng.simulation.frd_result_extractor import parse_frd_steps

    with zipfile.ZipFile(pkg) as zf:
        name = next(n for n in zf.namelist()
                    if n.startswith("simulation/runs/run_001/") and n.endswith(".frd"))
        data = zf.read(name)
    path = Path(tempfile.mkdtemp(prefix="aieng_bench_")) / "result.frd"
    path.write_bytes(data)
    fields = parse_frd_steps(path)
    return {name: datasets[0]["node_data"] for name, datasets in fields.items()}


def _nodes(pkg: Path) -> dict[int, tuple[float, float, float]]:
    from aieng.simulation.surface_loads import parse_mesh

    return parse_mesh(_member(pkg, "simulation/mesh/mesh.inp").decode())[0]


def _stress(fields: dict) -> dict:
    return fields.get("STRESS") or fields["S"]


def _von_mises(s: list[float]) -> float:
    sxx, syy, szz, sxy, syz, szx = s[:6]
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
                     + 3 * (sxy ** 2 + syz ** 2 + szx ** 2))


_STEEL = {"name": "STEEL", "elastic": {"youngs_modulus": 210000.0, "poisson_ratio": 0.3}}


def _roller(name: str, face: str, dof: int) -> dict:
    return {"id": name, "type": "symmetry", "target": f"@face:{face}",
            "dof_start": dof, "dof_end": dof, "value": 0}


@pytest.mark.parametrize("load_form", ["force", "pressure"])
def test_uniform_tension_patch_test_is_exact(bench, load_form: str) -> None:
    length, width, thick, force = 100.0, 20.0, 10.0, 2000.0
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        f"bar = Box({length}, {width}, {thick}, align=(Align.MIN, Align.MIN, Align.MIN))\n"
        "bar.label = 'bar'\nresult = Compound(children=[bar])\n"
    ), f"patch_{load_form}")
    end = _plane(pkg, 0, length)
    load = (
        {"id": "pull", "type": "force", "target": f"@face:{end}", "value_n": force,
         "direction": [1, 0, 0]}
        if load_form == "force" else
        # Tension = a NEGATIVE pressure (positive pushes into the face).
        {"id": "pull", "type": "pressure", "target": f"@face:{end}",
         "pressure_mpa": -force / (width * thick)}
    )
    _write_setup(bench, pid, _STEEL, [
        _roller("sym_x", _plane(pkg, 0, 0.0), 1),
        _roller("sym_y", _plane(pkg, 1, 0.0), 2),
        _roller("sym_z", _plane(pkg, 2, 0.0), 3),
    ], [load])
    run = _solve(bench, pid, 5.0)
    assert not [w for w in run["deck"].get("warnings") or [] if "split equally" in w]

    fields, exact = _frd(pkg), force / (width * thick)
    stresses = _stress(fields).values()
    worst = max(abs(s[0] - exact) / exact for s in stresses)
    assert worst < 1e-3, f"sigma_xx deviates {worst:.3%} from F/A somewhere"
    assert max(_von_mises(s) for s in stresses) == pytest.approx(exact, rel=1e-3)
    tip = max(u[0] for u in fields["DISP"].values())
    assert tip == pytest.approx(exact * length / 210000.0, rel=1e-3)


def test_cantilever_matches_beam_theory(bench) -> None:
    length, width, height, force = 200.0, 20.0, 20.0, 100.0
    young, poisson = 210000.0, 0.3
    pid, pkg = _build(bench, (
        "from build123d import *\nBEAM_LENGTH = 200.0\n"
        f"beam = Box(BEAM_LENGTH, {width}, {height}, align=(Align.MIN, Align.MIN, Align.MIN))\n"
        "beam.label = 'beam'\nresult = Compound(children=[beam])\n"
    ), "cantilever")
    setup = bench["runtime"].invoke_tool("cae.setup_static", {
        "project_id": pid,
        "material": {"name": "STEEL", "youngs_modulus_mpa": young, "poisson_ratio": poisson},
        "fix": "left", "load": {"at": "right", "force_n": force, "direction": "-Z"},
    })
    assert setup["status"] == "ok", setup
    run = _solve(bench, pid, 4.0)
    # A solid square bar is its own wall; the accuracy band must say so.
    assert run["mesh"]["accuracy"]["band"] == "reliable", run["mesh"]["accuracy"]

    fields, nodes = _frd(pkg), _nodes(pkg)
    inertia, area = width * height ** 3 / 12, width * height
    shear_modulus = young / (2 * (1 + poisson))
    timoshenko = (force * length ** 3 / (3 * young * inertia)
                  + force * length / ((5 / 6) * shear_modulus * area))
    tip = [abs(fields["DISP"][n][2]) for n, p in nodes.items() if abs(p[0] - length) < 1e-6]
    assert sum(tip) / len(tip) == pytest.approx(timoshenko, rel=0.02)

    stress = _stress(fields)
    top_mid = [stress[n][0] for n, p in nodes.items()
               if abs(p[0] - length / 2) < 1.0 and abs(p[2] - height) < 1e-6]
    assert top_mid, "no nodes on the top fibre at mid-span"
    sigma = force * (length / 2) * (height / 2) / inertia
    assert sum(top_mid) / len(top_mid) == pytest.approx(sigma, rel=0.01)


def test_nafems_le1_elliptic_membrane(bench) -> None:
    half_thickness = 50.0  # the z = 0 face is the mid-plane: a symmetry plane
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        "sk = (Ellipse(3250, 2750) - Ellipse(2000, 1000)) & "
        "Rectangle(4000, 4000, align=(Align.MIN, Align.MIN))\n"
        f"plate = extrude(sk, amount={half_thickness}); plate.label = 'membrane'\n"
        "result = Compound(children=[plate])\n"
    ), "nafems_le1")
    outer = [f["id"] for f in _faces(pkg)
             if f.get("surface_type") != "plane" and f["bounding_box"][3] > 3000]
    assert len(outer) == 1
    _write_setup(bench, pid, _STEEL, [
        _roller("sym_x", _plane(pkg, 0, 0.0), 1),
        _roller("sym_y", _plane(pkg, 1, 0.0), 2),
        _roller("sym_z", _plane(pkg, 2, 0.0), 3),
    ], [{"id": "tension", "type": "pressure", "target": f"@face:{outer[0]}",
         "pressure_mpa": -10.0}])
    _solve(bench, pid, 60.0)

    stress, nodes = _stress(_frd(pkg)), _nodes(pkg)
    at_d = sorted((p[2], stress[n][1]) for n, p in nodes.items()
                  if abs(p[0] - 2000.0) < 1e-3 and abs(p[1]) < 1e-3)
    assert len(at_d) >= 2
    # Plane stress is the through-thickness average of the 3D field.
    average = sum((b[0] - a[0]) * (a[1] + b[1]) / 2 for a, b in zip(at_d, at_d[1:]))
    assert average / half_thickness == pytest.approx(92.7, rel=0.02)


def test_cantilever_first_frequency(bench) -> None:
    from aieng.simulation.dat_result_extractor import parse_eigenfrequencies

    length, side, young, density = 200.0, 10.0, 210000.0, 7850.0
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        f"beam = Box({length}, {side}, {side}, align=(Align.MIN, Align.MIN, Align.MIN))\n"
        "beam.label = 'beam'\nresult = Compound(children=[beam])\n"
    ), "modal")
    setup = bench["runtime"].invoke_tool("cae.setup_static", {
        "project_id": pid, "analysis_type": "modal", "fix": "left",
        "material": {"name": "STEEL", "youngs_modulus_mpa": young, "poisson_ratio": 0.3,
                     "density_kg_m3": density},
    })
    assert setup["status"] == "ok", setup
    _solve(bench, pid, 2.5)
    frequencies = parse_eigenfrequencies(
        _member(pkg, "simulation/runs/run_001/outputs/result.dat").decode()
    )
    inertia = side ** 4 / 12
    euler_bernoulli = 1.87510407 ** 2 / (2 * math.pi) * math.sqrt(
        young * inertia / (density * 1e-12 * side * side * length ** 4)
    )
    assert frequencies[0] == pytest.approx(euler_bernoulli, rel=0.01)


def test_one_dimensional_conduction_is_exact(bench) -> None:
    length, area, conductivity, flux, t0 = 100.0, 200.0, 200.0, 40000.0, 100.0
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        f"bar = Box({length}, 20, 10, align=(Align.MIN, Align.MIN, Align.MIN))\n"
        "bar.label = 'bar'\nresult = Compound(children=[bar])\n"
    ), "conduction")
    material = {"name": "AL", "elastic": {"youngs_modulus": 70000.0, "poisson_ratio": 0.33},
                "conductivity": conductivity}
    _write_setup(bench, pid, material, [
        {"id": "hot", "type": "temperature", "target": f"@face:{_plane(pkg, 0, 0.0)}",
         "dof_start": 11, "dof_end": 11, "value": t0},
    ], [
        {"id": "flux", "type": "heat_flux", "target": f"@face:{_plane(pkg, 0, length)}",
         "dof": 11, "value": flux},
    ], analysis_type="thermal")
    _solve(bench, pid, 5.0)

    temperature, nodes = _frd(pkg)["NDTEMP"], _nodes(pkg)
    worst = max(abs(temperature[n][0] - (t0 + flux * p[0] / (conductivity * area)))
                for n, p in nodes.items())
    assert worst < 0.01, f"temperature off the exact linear field by {worst:.3g} K"


def test_a_force_spread_over_faces_is_shared_by_area(bench) -> None:
    """One total force on two faces is one traction: each face carries its area share."""
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        "blk = Box(40, 20, 10, align=(Align.MIN, Align.MIN, Align.MIN)); blk.label = 'blk'\n"
        "result = Compound(children=[blk])\n"
    ), "area_share")
    big, small = _plane(pkg, 2, 10.0), _plane(pkg, 0, 40.0)  # 800 mm² and 200 mm²
    setup = bench["runtime"].invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "left",
        "load": {"at": f"@face:{big} @face:{small}", "force_n": 1000, "direction": "-Z"},
    })
    assert setup["status"] == "ok", setup
    loads = json.loads(_member(pkg, "simulation/cae_imports/parsed_loads.json"))["loads"]
    shares = {entry["target"].split(":", 1)[1]: entry["value_n"] for entry in loads}
    assert shares[big] == pytest.approx(800.0) and shares[small] == pytest.approx(200.0)
    assert setup["load_share_basis"] == "area" and setup["warnings"] == []

    # A face with no recorded area cannot be area-shared: the equal fallback is
    # reported and warned about instead of passing as `status: ok` alone.
    topo_path = "geometry/topology_map.json"
    topology = json.loads(_member(pkg, topo_path))
    for entity in topology["entities"]:
        if entity.get("id") == small:
            entity.pop("area", None)
    members: dict[str, bytes] = {}
    with zipfile.ZipFile(pkg) as zf:
        for name in zf.namelist():
            members[name] = zf.read(name)
    members[topo_path] = json.dumps(topology).encode()
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    fallback = bench["runtime"].invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "left",
        "load": {"at": f"@face:{big} @face:{small}", "force_n": 1000, "direction": "-Z"},
    })
    assert fallback["status"] == "ok", fallback
    assert fallback["load_share_basis"] == "equal"
    assert any("EQUALLY" in w for w in fallback["warnings"])


def test_an_area_split_follows_the_faces_after_an_edit(bench) -> None:
    """The split is re-derived from the faces' areas at deck time.

    It used to be frozen when `cae.setup_static` ran: lengthening the block
    doubles the top face (800 -> 1600 mm²) and leaves the end face at 200 mm²,
    yet the deck kept 800 N / 200 N instead of 888.9 N / 111.1 N.
    """
    def block(length: float) -> str:
        return (
            "from build123d import *\n"
            f"blk = Box({length}, 20, 10, align=(Align.MIN, Align.MIN, Align.MIN))\n"
            "blk.label = 'blk'\nresult = Compound(children=[blk])\n"
        )

    pid, pkg = _build(bench, block(40), "area_share_edit")
    top, end = _plane(pkg, 2, 10.0), _plane(pkg, 0, 40.0)
    setup = bench["runtime"].invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "left",
        "load": {"at": f"@face:{top} @face:{end}", "force_n": 1000, "direction": "-Z"},
    })
    assert setup["status"] == "ok", setup
    loads = json.loads(_member(pkg, "simulation/cae_imports/parsed_loads.json"))["loads"]
    assert {(e["load_share_basis"], e["total_force_n"]) for e in loads} == {("area", 1000)}

    rebuilt = bench["runtime"].invoke_tool(
        "cad.execute_build123d",
        {"project_id": pid, "code": block(80), "timeout": 300, "thumbnail": False},
    )
    assert rebuilt["status"] == "ok", rebuilt
    assert (_plane(pkg, 2, 10.0), _plane(pkg, 0, 80.0)) == (top, end)  # ids kept

    tool = bench["runtime"].invoke_tool
    assert tool("cae.generate_mesh", {"project_id": pid, "mesh_size_mm": 5.0})["status"] == "completed"
    deck = tool("cae.generate_solver_input", {"project_id": pid, "run_id": "run_001"})
    assert deck["status"] == "completed", deck
    assert any("re-split" in w for w in deck["warnings"]), deck["warnings"]

    loads = json.loads(_member(pkg, "simulation/cae_imports/parsed_loads.json"))["loads"]
    shares = {entry["id"]: entry["value_n"] for entry in loads}
    on_face = {
        m["face_ids"][0]: shares[m["maps_to"]["cae_target_id"]]
        for m in json.loads(_member(pkg, "simulation/cae_mapping.json"))["mappings"]
        if m["maps_to"]["cae_target_id"] in shares
    }
    assert on_face[top] == pytest.approx(1000 * 1600 / 1800)
    assert on_face[end] == pytest.approx(1000 * 200 / 1800)

    deck_text = _member(pkg, "simulation/runs/run_001/solver_input.inp").decode()
    cload = deck_text.split("*CLOAD", 1)[1].split("*", 1)[0]
    total = sum(float(line.split(",")[2]) for line in cload.strip().splitlines() if line.strip())
    assert total == pytest.approx(-1000.0, rel=1e-6)


def test_the_preflight_after_an_edit_points_at_the_rebind_that_works(bench) -> None:
    """The cold-agent trial's path: words-authored setup, thickness edit, preflight.

    The preflight's first recommendation was `ai_preprocessing` (an API key) and
    the second a hand-written cae_mapping.json, while deck generation recovered
    every moved face from the setup's recorded phrases on its own. It now
    measures that recovery on a copy and recommends the path that works. It also
    reported `mesh_geometry_revision: null` for a fresh mesh.
    """
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        "PLATE_THICKNESS = 8.0\n"
        "with BuildPart() as bp:\n"
        "    Box(120, 80, PLATE_THICKNESS, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "    with Locations((45, 25, 0), (-45, 25, 0), (45, -25, 0), (-45, -25, 0)):\n"
        "        Cylinder(5, PLATE_THICKNESS, align=(Align.CENTER, Align.CENTER, Align.MIN),\n"
        "                 mode=Mode.SUBTRACT)\n"
        "plate = bp.part; plate.label = 'base_plate'\n"
        "rib = Box(60, 5, 25, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "rib = rib.moved(Location((0, 0, PLATE_THICKNESS))); rib.label = 'rib_main'\n"
        "result = Compound(children=[plate, rib])\n"
    ), "preflight_rebind")
    tool = bench["runtime"].invoke_tool
    setup = tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "bolt holes",
        "load": {"at": "rib_main top", "force_n": 500, "direction": "-Z"},
    })
    assert setup["status"] == "ok", setup
    assert tool("cae.generate_mesh", {"project_id": pid, "mesh_size_mm": 6.0})["status"] == "completed"
    fresh = tool("cae.prepare_solver_run", {"project_id": pid})
    assert fresh["preflight"]["mesh_geometry_revision"] == 0, fresh["preflight"]
    first = tool("cae.generate_solver_input", {"project_id": pid, "run_id": "run_001"})
    assert first["status"] == "completed", first

    params = tool("cad.list_editable_parameters", {"project_id": pid})["parameters"]
    entry = next(p for p in params if p.get("cad_parameter_name") == "PLATE_THICKNESS")
    edit = tool("cad.edit_parameter", {
        "project_id": pid, "featureId": entry["featureId"],
        "parameterName": entry["parameterName"], "newValue": 12.0, "confirmScopeRisk": True,
    })
    assert edit["status"] == "ok", edit
    mapping_before = _member(pkg, "simulation/cae_mapping.json")

    pre = tool("cae.prepare_solver_run", {"project_id": pid})

    rebind = pre["preflight"]["selector_rebind"]
    assert rebind and rebind["recovers_all"], rebind
    tools = [r.get("tool") for r in pre["recommended_next_calls"]]
    assert "ai_preprocessing.run_ai_preprocessing" not in tools, tools
    assert "cae.apply_setup_patch" not in tools, tools
    assert tools.index("cae.generate_mesh") < tools.index("cae.generate_solver_input")
    assert any("rebinds them" in w for w in pre["warnings"]), pre["warnings"]
    # The preview ran on a copy: the package still holds the authored binding.
    assert _member(pkg, "simulation/cae_mapping.json") == mapping_before

    # ...and following the recommendation works.
    deck_rec = next(r for r in pre["recommended_next_calls"]
                    if r.get("tool") == "cae.generate_solver_input")
    assert tool("cae.generate_mesh", {"project_id": pid, "mesh_size_mm": 6.0})["status"] == "completed"
    deck = tool("cae.generate_solver_input", deck_rec["input"])
    assert deck["status"] == "completed", deck
    assert {r["id"] for r in deck["rebound_from_selector"]} == {r["id"] for r in rebind["rebound"]}


def test_an_edit_receipt_reports_the_face_ids_the_package_kept(bench) -> None:
    """The edit receipt described OCCT enumeration ids; the write re-identified them.

    A cold-agent trial read "face 16/16 survived, stale_reference_risk: false"
    after doubling a bracket's plate thickness (which also positions the rib),
    while the package write had retired 14 of those 16 ids.
    """
    pid, pkg = _build(bench, (
        "from build123d import *\n"
        "PLATE_THICKNESS = 8.0\n"
        "plate = Box(120, 80, PLATE_THICKNESS, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "plate.label = 'base_plate'\n"
        "rib = Box(60, 5, 25, align=(Align.CENTER, Align.CENTER, Align.MIN))\n"
        "rib = rib.moved(Location((0, 0, PLATE_THICKNESS))); rib.label = 'rib_main'\n"
        "result = Compound(children=[plate, rib])\n"
    ), "edit_receipt")
    tool = bench["runtime"].invoke_tool
    params = tool("cad.list_editable_parameters", {"project_id": pid})["parameters"]
    entry = next(p for p in params if p.get("cad_parameter_name") == "PLATE_THICKNESS")
    edit = tool("cad.edit_parameter", {
        "project_id": pid, "featureId": entry["featureId"],
        "parameterName": entry["parameterName"], "newValue": 12.0,
        "confirmScopeRisk": True,
    })
    assert edit["status"] == "ok", edit

    stability = json.loads(_member(pkg, "diagnostics/topology_id_stability.json"))
    retired = stability.get("retired_ids") or []
    assert retired, stability  # the case is only meaningful when ids really retired
    faces = edit["topology_change"]["entity_id_changes"]["face"]
    assert faces["removed_count"] == len(retired), (faces, stability)
    assert edit["topology_change"]["stale_reference_risk"] is True


def test_two_material_bar_stretches_as_springs_in_series(bench) -> None:
    """u_x(L) = (F / A) (L1/E1 + L2/E2); nu = 0 in both, so it is exact for any mesh.

    Solved as one material it would be 0.0290 mm (aluminium) instead of 0.0194 mm.
    """
    pid, pkg = _build(bench, """
from build123d import *
LENGTH = 50.0
a = Box(LENGTH, 10, 10).moved(Location((LENGTH / 2, 0, 0))); a.label = "left"
b = Box(LENGTH, 10, 10).moved(Location((LENGTH * 1.5, 0, 0))); b.label = "right"
result = Compound(children=[a, b])
""", "two material bar")
    tool = bench["runtime"].invoke_tool
    steel = {"youngs_modulus_mpa": 210000.0, "poisson_ratio": 0.0, "density_kg_m3": 7850}
    assert tool("set_part_material", {
        "project_id": pid, "part_name": "left", "material_name": "steel",
        "override_properties": steel})["status"] == "ok"
    force, area, e_alu = 2000.0, 100.0, 69000.0
    setup = tool("cae.setup_static", {
        "project_id": pid,
        "material": {"name": "alu", "youngs_modulus_mpa": e_alu, "poisson_ratio": 0.0, "density_kg_m3": 2700},
        "fix": "left -X", "load": {"at": "right +X", "force_n": force, "direction": "+X"}})
    assert setup["status"] == "ok", setup
    assert setup["resolved"]["part_materials"] == {"left": "steel_left"}

    exact = force / area * (50 / 210000.0 + 50 / e_alu)
    _solve(bench, pid, 5.0)
    metrics = tool("cae.extract_solver_results", {"project_id": pid, "run_id": "run_001"})
    assert metrics["status"] not in ("error",), metrics
    cases = json.loads(_member(pkg, "results/computed_metrics.json"))["load_cases"]
    assert cases[0]["metrics"]["max_displacement"]["value"] == pytest.approx(exact, rel=1e-3)

    # The sizing sweep, DOE and convergence solve through a second path.
    from app.simulation_runner import solve_package_static

    batch = solve_package_static(pkg, mesh_size_mm=5.0)
    assert batch["solver_executed"], batch
    assert batch["metrics"]["max_displacement"] == pytest.approx(exact, rel=1e-3)
