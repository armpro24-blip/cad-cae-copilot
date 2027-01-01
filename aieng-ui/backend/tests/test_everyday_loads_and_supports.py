"""Gravity, torque, remote force, bearing, sliding, symmetry, hinge and temperatures vs theory.

Every case is stated in words to `cae.setup_static` and solved with real
CalculiX through the tools an agent calls. References are closed forms:

- cantilever under its own weight: w L^4/(8EI) + w L^2/(2kGA)
- round shaft under torque: T L/(GJ), exact for a circular section
- force acting beyond the end of a cantilever: F L^3/(3EI) + F e L^2/(2EI) + F L/(kGA)
- pin in a hole: cosine pressure with peak 2F/(pi r t) on the pushed side
- clamped-clamped beam under its own weight: w L^4/(384EI) + w L^2/(8kGA), half against full
- slanted bar in tension on three sliding faces: F/A at every node, for any mesh
- bar between two temperatures: linear along its length
- heated bar held in length only: E alpha (T - T0) everywhere
- beam with one end guided (it moves without turning): F L^3/(12EI) + F L/(kGA)
- beam on two pins: 5 w L^4/(384EI) + w L^2/(8kGA) - w a^2 L^2/(16EI), a = overhang

I = second moment of area, k = 5/6, w = weight per length.
"""
from __future__ import annotations

import json
import math
from importlib import resources

import pytest
from jsonschema import Draft202012Validator

from tests.test_product_path_benchmarks import (  # noqa: F401 - `bench` is a fixture
    _build, _faces, _frd, _member, _nodes, _solve, _stress, _von_mises, bench,
)

E, NU, RHO, G0 = 210000.0, 0.3, 7.85e-9, 9806.65
G = E / (2 * (1 + NU))
STEEL = {"name": "steel", "youngs_modulus_mpa": E, "poisson_ratio": NU, "density_kg_m3": 7850}
WEIGHT = RHO * G0  # N/mm^3


def _setup(bench, pid: str, **spec) -> dict:
    return bench["runtime"].invoke_tool("cae.setup_static", {"project_id": pid, "material": STEEL, **spec})


def _solved(bench, pid: str, pkg, mesh_mm: float, **spec):
    result = _setup(bench, pid, **spec)
    assert result["status"] == "ok", result
    _solve(bench, pid, mesh_mm)
    return _nodes(pkg), _frd(pkg)


def _mean_displacement(nodes, fields, axis: int, component: int, value: float) -> float:
    picked = [fields["DISP"][n][component] for n, p in nodes.items()
              if n in fields["DISP"] and abs(p[axis] - value) < 1e-6]
    assert picked
    return sum(picked) / len(picked)


def _bar(length: float, extra: str = "", side: float = 10.0) -> str:
    return f"""from build123d import *
LENGTH = {length}
bar = Box(LENGTH, {side}, {side}, align=(Align.MIN, Align.CENTER, Align.CENTER))
{extra}
bar.label = "bar"
result = Compound(children=[bar])
"""


def test_cantilever_sags_under_its_own_weight(bench) -> None:
    length, side = 200.0, 10.0
    pid, pkg = _build(bench, _bar(length), "self weight")
    nodes, fields = _solved(bench, pid, pkg, 5.0, fix="left", load={"type": "gravity"})
    w, area, inertia = WEIGHT * side**2, side**2, side**4 / 12
    theory = w * length**4 / (8 * E * inertia) + w * length**2 / (2 * 5 / 6 * G * area)
    assert _mean_displacement(nodes, fields, 0, 2, length) == pytest.approx(-theory, rel=0.02)

    # Sizing sweeps and convergence studies build their deck on another path.
    from app.simulation_runner import solve_package_static

    batch = solve_package_static(pkg, mesh_size_mm=5.0)
    peak = max(math.hypot(*u[:3]) for u in fields["DISP"].values())
    assert batch["metrics"]["max_displacement"] == pytest.approx(peak, rel=1e-3), batch


def test_torque_twists_a_round_shaft(bench) -> None:
    radius, length, torque = 10.0, 100.0, 50.0
    pid, pkg = _build(bench, f"""from build123d import *
shaft = Cylinder({radius}, {length}, rotation=(0, 90, 0), align=(Align.CENTER, Align.CENTER, Align.MIN))
shaft.label = "shaft"
result = Compound(children=[shaft])
""", "shaft")
    nodes, fields = _solved(bench, pid, pkg, 4.0, fix="left",
                            load={"at": "right", "torque_n_m": torque, "direction": "+X"})
    theory = torque * 1000 * length / (G * math.pi * radius**4 / 2)
    twists = [(y * fields["DISP"][n][2] - z * fields["DISP"][n][1]) / radius**2
              for n, (x, y, z) in nodes.items()
              if abs(x - length) < 1e-6 and abs(math.hypot(y, z) - radius) < 1e-6]
    assert len(twists) > 10
    assert min(twists) == pytest.approx(theory, rel=0.01)
    assert max(twists) == pytest.approx(theory, rel=0.01)


def test_remote_force_bends_like_force_plus_moment(bench) -> None:
    length, side, arm, force = 100.0, 10.0, 50.0, 100.0
    pid, pkg = _build(bench, _bar(length), "remote force")
    nodes, fields = _solved(bench, pid, pkg, 4.0, fix="left", load={
        "at": "right", "force_n": force, "direction": "-Z", "point_mm": [length + arm, 0, 0]})
    stiffness = E * side**4 / 12
    theory = (force * length**3 / (3 * stiffness) + force * arm * length**2 / (2 * stiffness)
              + force * length / (5 / 6 * G * side**2))
    assert _mean_displacement(nodes, fields, 0, 2, length) == pytest.approx(-theory, rel=0.015)


def test_equipment_lowers_the_frequency_and_weighs(bench) -> None:
    """A pump on a bracket was modelled as a steel block, which then was in the STEP file and on the drawing."""
    length, side, mass, arm = 200.0, 10.0, 1.0, 50.0
    pid, pkg = _build(bench, _bar(length), "equipment")
    load = {"at": "right", "mass_kg": mass, "point_mm": [length + arm, 0, 0]}
    result = _setup(bench, pid, fix="left", analysis_type="modal", load=load)
    assert result["status"] == "ok" and "mass 1 kg with its centre at (250, 0, 0) mm" in str(result), result
    solved = bench["runtime"].invoke_tool("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 5.0})
    stiffness = E * side**4 / 12
    give = (length**3 / 3 + arm * length**2 + arm**2 * length) / stiffness  # of the centre of the mass, per newton
    own = 33 / 140 * RHO * side**2 * length
    theory = 1 / (2 * math.pi * math.sqrt(give * (mass / 1000 + own)))
    assert solved["metrics"]["load_case_001"]["first_natural_frequency_hz"]["value"] == pytest.approx(theory, rel=0.03)

    # In a static analysis it weighs, and without gravity it would do nothing.
    assert _setup(bench, pid, fix="left", load=load)["code"] == "mass_without_gravity"
    pid, pkg = _build(bench, _bar(length), "equipment at rest")
    nodes, fields = _solved(bench, pid, pkg, 5.0, fix="left", load=[load, {"type": "gravity"}])
    weight, w, shear = mass / 1000 * G0, WEIGHT * side**2, 5 / 6 * G * side**2
    sag = (weight * (length**3 / 3 + arm * length**2 / 2) / stiffness + weight * length / shear
           + w * length**4 / (8 * stiffness) + w * length**2 / (2 * shear))
    assert _mean_displacement(nodes, fields, 0, 2, length) == pytest.approx(-sag, rel=0.015)


def test_force_on_a_point_of_a_long_face(bench) -> None:
    """The point is no mesh node. Spread over the whole top face the beam would sag far less at its end."""
    length, side, force = 100.0, 10.0, 100.0
    pid, pkg = _build(bench, _bar(length), "point force")
    at = [63.7, 0.0, side / 2]
    load = {"type": "point_force", "at": "top", "force_n": force, "direction": "-Z", "point_mm": at}
    nodes, fields = _solved(bench, pid, pkg, 4.0, fix="left", load=load)
    a, stiffness = at[0], E * side**4 / 12
    theory = force * a**2 * (3 * length - a) / (6 * stiffness) + force * a / (5 / 6 * G * side**2)
    assert _mean_displacement(nodes, fields, 0, 2, length) == pytest.approx(-theory, rel=0.015)

    # The run records the point, so a stress peak beside it can be named as singular.
    provenance = json.loads(_member(pkg, "simulation/runs/run_001/deck_provenance.json"))
    assert provenance["point_loads_mm"] == [at]

    for wrong, code in (({"point_mm": [63.7, 0.0, 40.0]}, "bad_point"), ({"point_mm": None}, "bad_point")):
        refused = _setup(bench, pid, fix="left", load={**load, **wrong})
        assert refused["code"] == code, refused


def test_point_force_has_the_exact_total_and_moment_on_a_curved_face() -> None:
    import numpy as np

    from aieng.simulation.surface_loads import Facet, point_forces

    on = lambda angle, z: (5 * math.cos(angle), 5 * math.sin(angle), z)  # noqa: E731 - a cylinder's wall
    nodes = {1: on(0, 0), 2: on(0.6, 0), 3: on(0, 3), 4: on(0.3, 0), 5: on(0.3, 1.5), 6: on(0, 1.5), 7: (0, 0, 1)}
    facet = Facet(element_id=1, face_number=1, corners=(1, 2, 3), midsides=(4, 5, 6), opposite=7)
    point, force = np.array(on(0.2, 0.7)), np.array([3.0, -20.0, 7.0])
    result = point_forces([facet], nodes, force, point)
    assert sum(result.values()) == pytest.approx(force)
    moment = sum(np.cross(nodes[n], f) for n, f in result.items())
    assert moment == pytest.approx(np.cross(point, force), abs=0.1)
    assert point_forces([facet], nodes, force, nodes[4]).keys() == {4}
    with pytest.raises(ValueError, match="off the loaded surface"):
        point_forces([facet], nodes, force, on(1.5, 0))


def test_bearing_load_presses_on_one_side_of_the_hole(bench) -> None:
    radius, thickness, force = 10.0, 10.0, 2000.0
    pid, pkg = _build(bench, f"""from build123d import *
lug = Box(120, 80, {thickness}, align=(Align.MIN, Align.CENTER, Align.CENTER))
lug -= Pos(80, 0, 0) * Cylinder({radius}, 20)
lug.label = "lug"
result = Compound(children=[lug])
""", "lug")
    hole = next(f["id"] for f in _faces(pkg) if f["surface_type"] == "cylinder")
    nodes, fields = _solved(bench, pid, pkg, 3.0, fix="left", load={
        "type": "bearing", "at": f"@face:{hole}", "force_n": force, "direction": "+X"})

    def radial_stress(angle: float) -> float:
        wall = [n for n, (x, y, z) in nodes.items()
                if abs(math.hypot(x - 80, y) - radius) < 1e-4 and abs(z) < thickness / 4
                and abs(math.atan2(y, x - 80) - angle) < 0.2]
        assert wall
        return sum(_stress(fields)[n][0] for n in wall) / len(wall)

    peak = 2 * force / (math.pi * radius * thickness)
    assert radial_stress(0.0) == pytest.approx(-peak, rel=0.06)
    assert abs(radial_stress(math.pi - 0.1)) < 0.06 * peak


def test_symmetry_half_matches_the_full_beam(bench) -> None:
    span, side = 200.0, 10.0
    pid, pkg = _build(bench, _bar(span), "full")
    nodes, fields = _solved(bench, pid, pkg, 5.0, fix=[{"at": "left"}, {"at": "right"}],
                            load={"type": "gravity"})
    full = max(-u[2] for n, u in fields["DISP"].items() if abs(nodes[n][0] - span / 2) < 5)
    pid, pkg = _build(bench, _bar(span / 2), "half")
    nodes, fields = _solved(bench, pid, pkg, 5.0, load={"type": "gravity"},
                            fix=[{"at": "left", "type": "fixed"}, {"at": "right", "type": "symmetry"}])
    half = max(-u[2] for u in fields["DISP"].values())
    w = WEIGHT * side**2
    theory = w * span**4 / (384 * E * side**4 / 12) + w * span**2 / (8 * 5 / 6 * G * side**2)
    assert half == pytest.approx(full, rel=0.005)
    assert half == pytest.approx(theory, rel=0.03)


def test_sliding_on_slanted_faces_leaves_uniform_tension(bench) -> None:
    pid, pkg = _build(bench, """from build123d import *
bar = Rotation(20, 35, 50) * Box(60, 20, 10)
bar.label = "bar"
result = Compound(children=[bar])
""", "slanted bar")
    faces = sorted(_faces(pkg), key=lambda f: f["area"])  # two ends, two sides, two large
    ends, sides, large = faces[:2], faces[2:4], faces[4:]
    pull = ends[1]["normal"]
    nodes, fields = _solved(
        bench, pid, pkg, 6.0,
        fix=[{"at": f"@face:{pair[0]['id']}", "type": "sliding"} for pair in (ends, sides, large)],
        load={"at": f"@face:{ends[1]['id']}", "force_n": 10000, "direction": pull})
    stress = [_von_mises(s) for s in _stress(fields).values()]
    assert min(stress) == pytest.approx(50.0, rel=1e-3)
    assert max(stress) == pytest.approx(50.0, rel=1e-3)


def test_end_held_along_two_axes_moves_without_turning(bench) -> None:
    length, side, force = 200.0, 10.0, 100.0
    pid, pkg = _build(bench, _bar(length), "guided end")
    nodes, fields = _solved(bench, pid, pkg, 4.0, fix=["left", {"at": "right", "axes": "yx"}],
                            load={"at": "right", "force_n": force, "direction": "-Z"})
    theory = -(force * length**3 / (12 * E * side**4 / 12) + force * length / (5 / 6 * G * side**2))
    end = [fields["DISP"][n] for n, p in nodes.items() if abs(p[0] - length) < 1e-6]
    assert sum(u[2] for u in end) / len(end) == pytest.approx(theory, rel=0.01)
    assert max(abs(u[axis]) for u in end for axis in (0, 1)) < 1e-9


def _pinned_sag(span: float, side: float, overhang: float) -> float:
    w, stiffness = WEIGHT * side**2, E * side**4 / 12
    return (5 * w * span**4 / (384 * stiffness) + w * span**2 / (8 * 5 / 6 * G * side**2)
            - w * overhang**2 * span**2 / (16 * stiffness))


def test_hinged_beam_turns_at_its_pins_and_follows_an_edit(bench) -> None:
    pid, pkg = _build(bench, """from build123d import *
SPAN = 200.0
bar = Box(SPAN + 20, 10, 10)
bar -= [Pos(x, 0, 0) * Cylinder(2, 20, rotation=(90, 0, 0)) for x in (-SPAN / 2, SPAN / 2)]
bar.label = "bar"
result = Compound(children=[bar])
""", "pinned beam")
    result = _setup(bench, pid, fix={"at": "bolt holes", "type": "hinge"}, load={"type": "gravity"})
    assert result["status"] == "ok", result
    tool = bench["runtime"].invoke_tool

    def peak() -> float:
        solved = tool("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 4.0})
        assert solved["status"] in ("ok", "completed"), solved
        return solved["metrics"]["load_case_001"]["max_displacement"]["value"]

    # A bore held rigidly instead of turning would sag about a fifth of this.
    assert peak() == pytest.approx(_pinned_sag(200.0, 10.0, 10.0), rel=0.04)
    edited = tool("cad.edit_parameter", {
        "project_id": pid, "featureId": "bar", "parameterName": "SPAN", "newValue": 240.0})
    assert edited["status"] == "ok", edited
    assert peak() == pytest.approx(_pinned_sag(240.0, 10.0, 10.0), rel=0.04)


HEATED = {"name": "Al6061-T6", "thermal_conductivity_w_mk": 167, "thermal_expansion_per_k": 2.36e-5}


def test_temperatures_in_words_give_the_field_and_the_stress(bench) -> None:
    pid, pkg = _build(bench, _bar(100.0), "heated bar")
    tool = bench["runtime"].invoke_tool

    def solve() -> dict:
        solved = tool("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 5.0})
        assert solved["status"] in ("ok", "completed"), solved
        return {name: metric["value"] for name, metric in solved["metrics"]["load_case_001"].items()}

    result = _setup(bench, pid, material=HEATED, analysis_type="thermal",
                    fix=[{"at": "left", "temperature_c": 100}, {"at": "right", "temperature_c": 20}])
    assert result["status"] == "ok", result
    assert any("temperature 100 °C" in line for line in result["summary"])
    solve()
    nodes, fields = _nodes(pkg), _frd(pkg)
    assert len(fields["NDTEMP"]) > 100
    for node, (temperature, *_rest) in fields["NDTEMP"].items():
        assert temperature == pytest.approx(100 - 0.8 * nodes[node][0], abs=0.01)

    edited = tool("cad.edit_parameter", {
        "project_id": pid, "featureId": "bar", "parameterName": "LENGTH", "newValue": 140.0})
    assert edited["status"] == "ok", edited
    # More entries than the first setup, right after an edit: all of them are bound to the new faces.
    result = _setup(bench, pid, material=HEATED, analysis_type="thermal_structural", reference_temperature_c=20, fix=[
        *({"at": side, "type": "sliding"} for side in ("left", "right", "front", "bottom")),
        {"at": "left", "temperature_c": 100}, {"at": "right", "temperature_c": 100}])
    assert result["status"] == "ok" and result["warnings"] == [], result
    assert solve()["max_von_mises_stress"] == pytest.approx(69000 * 2.36e-5 * 80, rel=1e-3)


def _temperatures(bench, pid, pkg) -> dict:
    solved = bench["runtime"].invoke_tool("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 5.0})
    assert solved["status"] in ("ok", "completed"), solved
    return {node: value[0] for node, value in _frd(pkg)["NDTEMP"].items()}


def test_heat_that_leaves_through_the_air_gives_the_temperature(bench) -> None:
    """A fin with heat at its root, cooled all round: theta(x) = Q cosh(m(Lc-x)) / (k A m sinh(m Lc))."""
    pid, pkg = _build(bench, _bar(100.0), "fin")
    conductivity, film, power, ambient = 20.0, 50.0, 1.0, 40.0
    material = {"name": "stainless steel", "thermal_conductivity_w_mk": conductivity}
    result = _setup(bench, pid, material=material, analysis_type="thermal", fix=None, load=[
        {"at": "left", "power_w": power}, {"film_w_m2k": film, "ambient_c": ambient}])
    assert result["status"] == "ok" and result["warnings"] == [], result
    assert any("heat 1 W" in line for line in result["summary"]), result["summary"]
    field, nodes = _temperatures(bench, pid, pkg), _nodes(pkg)
    spans = [max(p[i] for p in nodes.values()) - min(p[i] for p in nodes.values()) for i in (1, 2)]
    area, rim = spans[0] * spans[1] / 1e6, 2 * sum(spans) / 1e3
    m = math.sqrt(film * rim / (conductivity * area))
    reach = 0.1 + area / rim
    start = min(p[0] for p in nodes.values())
    for end in (0.05, 0.1):
        across = [t for n, t in field.items() if abs(nodes[n][0] - start - end * 1000) < 1e-3]
        rise = power * math.cosh(m * (reach - end)) / (conductivity * area * m * math.sinh(m * reach))
        assert across and sum(across) / len(across) - ambient == pytest.approx(rise, rel=0.02)


@pytest.mark.parametrize("analysis", ["thermal", "thermal_structural"])
def test_air_on_one_face_and_a_fixed_temperature_on_the_other(bench, analysis) -> None:
    pid, pkg = _build(bench, _bar(100.0), "wall")
    material = {"name": "filled plastic", "thermal_conductivity_w_mk": 2.0}
    fix = [{"at": "left", "temperature_c": 90}]
    if analysis == "thermal_structural":
        material |= {"youngs_modulus_mpa": 3000, "poisson_ratio": 0.35, "thermal_expansion_per_k": 5e-5}
        fix += [{"at": side, "type": "sliding"} for side in ("left", "front", "bottom")]
    result = _setup(bench, pid, material=material, analysis_type=analysis, fix=fix, reference_temperature_c=20,
                    load={"at": "right", "type": "convection", "film_w_m2k": 20, "ambient_c": 10})
    assert result["status"] == "ok", result
    field, nodes = _temperatures(bench, pid, pkg), _nodes(pkg)
    last = max(p[0] for p in nodes.values())
    # The same flux crosses the bar (L/k = 0.05) and the air film (1/h = 0.05): half the 80 degrees each.
    surface = [t for n, t in field.items() if abs(nodes[n][0] - last) < 1e-6]
    assert surface and all(t == pytest.approx(50, abs=0.05) for t in surface)
    # The report shows the temperatures, and says in which unit.
    page = bench["runtime"].invoke_tool("report.generate", {"project_id": pid, "include_html": True})["html"]
    assert "Temperature contour" in page and "Calculated temperature in °C" in page and "90 °C" in page
    assert ("Von Mises stress contour" in page) == (analysis == "thermal_structural")


def test_a_part_that_can_still_move_is_refused_by_name(bench) -> None:
    pid, pkg = _build(bench, """from build123d import *
shaft = Cylinder(10, 60)
shaft.label = "shaft"
result = Compound(children=[shaft])
""", "free shaft")
    wall = next(f["id"] for f in _faces(pkg) if f["surface_type"] == "cylinder")
    tool = bench["runtime"].invoke_tool
    assert _setup(bench, pid, load={"at": "top", "force_n": 100}, fix=[
        {"at": f"@face:{wall}", "type": "sliding"}, {"at": "bottom", "type": "sliding"}])["status"] == "ok"
    assert tool("cae.generate_mesh", {"project_id": pid, "mesh_size_mm": 6})["status"] == "completed"
    deck = tool("cae.generate_solver_input", {"project_id": pid, "run_id": "run_001"})
    assert deck["status"] != "completed"
    assert "turn about [0, 0, 1]" in json.dumps(deck), deck


_HOT = {"at": "top", "temperature_c": 100}
_AIR = {"film_w_m2k": 8, "ambient_c": 40}


@pytest.fixture(scope="module")
def plate(bench):
    return _build(bench, """from build123d import *
plate = Box(60, 40, 10)
plate -= Cylinder(5, 20)
plate.label = "plate"
result = Compound(children=[plate])
""", "plate")


@pytest.mark.parametrize("change, code", [
    ({"load": [{"at": "top", "mass_kg": 2}, {"type": "gravity"}]}, "bad_load"),
    ({"load": [{"at": "top", "mass_kg": -2, "point_mm": [0, 0, 50]}, {"type": "gravity"}]}, "bad_load"),
    ({"fix": {"at": "bottom", "type": "hinge"}}, "hinge_surface"),
    ({"fix": {"at": "bolt holes", "type": "symmetry"}}, "symmetry_surface"),
    ({"fix": {"at": "bottom", "type": "glued"}}, "unsupported_type"),
    ({"fix": {"at": "bottom", "axes": "xq"}}, "bad_support"),
    ({"fix": {"at": "bottom", "axes": "xz", "type": "sliding"}}, "bad_support"),
    ({"fix": {"at": "the wobbly bit", "type": "sliding"}}, "fix_not_found"),
    ({"load": {"type": "bearing", "at": "top", "force_n": 10}}, "bearing_surface"),
    ({"load": {"at": "top", "torque_n_m": 5}}, "bad_direction"),
    ({"load": {"at": "top", "type": "bolt preload", "force_n": 5}}, "unsupported_type"),
    ({"load": {"at": "top", "force_n": 5, "torque_n_m": 5, "direction": "+Z"}}, "bad_load"),
    ({"load": {"at": "top", "type": "gravity"}}, "bad_load"),
    ({"load": {"at": "top", "force_n": 5, "point_mm": [1, 2]}}, "bad_point"),
    ({"load": {"type": "gravity"}, "material": {"name": "x", "youngs_modulus_mpa": E, "poisson_ratio": NU}},
     "material_incomplete"),
    ({"fix": ["bottom", _HOT]}, "temperature_not_used"),
    ({"analysis_type": "thermal", "load": None}, "missing_temperature"),
    ({"analysis_type": "thermal", "load": None, "fix": ["bottom", _HOT]}, "not_thermal"),
    ({"analysis_type": "thermal", "fix": _HOT}, "not_thermal"),
    ({"analysis_type": "thermal", "load": None, "fix": _HOT, "material": "Al6061-T6"}, "material_incomplete"),
    ({"load": {"at": "top", "power_w": 20}}, "temperature_not_used"),
    ({"analysis_type": "thermal", "fix": None, "load": {"at": "top", "power_w": 20}}, "missing_temperature"),
    ({"analysis_type": "thermal", "fix": None, "load": {"film_w_m2k": 8}}, "bad_load"),
    ({"analysis_type": "thermal", "fix": None, "load": [_AIR, {"at": "top", "force_n": 5}]}, "not_thermal"),
    ({"analysis_type": "thermal", "fix": None, "load": {**_AIR, "film_w_m2k": -8}}, "bad_load"),
    ({"analysis_type": "thermal_structural", "fix": _HOT, "reference_temperature_c": 20}, "missing_support"),
    ({"analysis_type": "thermal_structural", "fix": ["bottom", _HOT]}, "missing_reference_temperature"),
    ({"analysis_type": "thermal", "load": None, "fix": {"at": "top", "temperature_c": "100"}}, "bad_temperature"),
    ({"analysis_type": "thermal", "load": None, "fix": {**_HOT, "type": "sliding"}}, "bad_support"),
    # A misread modulus must not be replaced by the library's.
    ({"material": {"name": "Al6061-T6", "E_mpa": 200000}}, "material_incomplete"),
])
def test_unclear_requests_are_refused_and_change_nothing(bench, plate, change, code) -> None:
    pid, pkg = plate
    before = pkg.read_bytes()
    result = _setup(bench, pid, **{"fix": "bottom", "load": {"at": "top", "force_n": 5}, **change})
    assert result["status"] != "ok"
    assert result["code"] == code, result
    if code.endswith("_surface"):
        assert any("@face:" in line for line in result["candidates"])
    assert pkg.read_bytes() == before


def test_loads_on_one_face_add_up(bench, plate) -> None:
    """Force, pressure and torque on one face are separate loads, each stated once."""
    pid, pkg = plate
    result = _setup(bench, pid, fix="bottom", load=[
        {"at": "top", "force_n": 300, "direction": "+X"},
        {"at": "top", "torque_n_m": 2, "direction": "+Z"},
        {"at": "top", "force_n": 100, "direction": "-Z", "point_mm": [30, 0, 50]}])
    assert result["status"] == "ok", result
    tool = bench["runtime"].invoke_tool
    assert tool("cae.generate_mesh", {"project_id": pid, "mesh_size_mm": 5})["status"] == "completed"
    deck = tool("cae.generate_solver_input", {"project_id": pid, "run_id": "run_001"})
    assert deck["status"] == "completed", deck

    nodes = _nodes(pkg)
    lines = iter(_member(pkg, "simulation/runs/run_001/solver_input.inp").decode().splitlines())
    force, moment = [0.0] * 3, [0.0] * 3
    inside = False
    for line in lines:
        if line.startswith("*"):
            inside = line.startswith("*CLOAD") or (inside and line.startswith("**"))
        elif inside and line.strip():
            node, dof, value = line.split(",")
            vector = [0.0] * 3
            vector[int(dof) - 1] = float(value)
            x, y, z = nodes[int(node)]
            force = [a + b for a, b in zip(force, vector)]
            moment = [a + b for a, b in zip(moment, (
                y * vector[2] - z * vector[1], z * vector[0] - x * vector[2], x * vector[1] - y * vector[0]))]
    # Top face at z = 5, centred: 300 N * 5 mm about Y, 100 N at x = 30 about Y, 2 N·m about Z.
    assert force == pytest.approx([300, 0, -100], abs=1e-3)
    assert moment == pytest.approx([0, 1500 + 3000, 2000], abs=0.05)


def test_topology_optimization_refuses_loads_it_cannot_carry(bench, plate) -> None:
    """Dropping the torque would optimize the part for the force alone."""
    pid, _pkg = plate
    assert _setup(bench, pid, fix="left", load=[
        {"at": "right", "force_n": 300, "direction": "-Y"},
        {"at": "right", "torque_n_m": 2, "direction": "+X"}])["status"] == "ok"
    for dimension in ("2d", "3d"):
        derived = bench["runtime"].invoke_tool(
            "opt.derive_problem_from_cae", {"project_id": pid, "dimension": dimension})
        assert "torque" in json.dumps(derived) and "needs_user_input" in json.dumps(derived), derived


def test_a_recorded_load_case_applies_the_same_words(bench, plate) -> None:
    pid, pkg = plate
    tool = bench["runtime"].invoke_tool
    case = {"project_id": pid, "name": "shaft", "material": STEEL,
            "fix": [{"at": "bolt holes", "type": "hinge"}, "left"],
            "load": [{"type": "gravity"}, {"at": "right", "torque_n_m": 2, "direction": "+X"}]}
    refused = tool("cae.author_load_case", {**case, "fix": {"at": "bottom", "type": "hinge"}})
    assert refused["code"] == "hinge_surface" and "Recorded nothing" in refused["message"]
    assert tool("cae.author_load_case", case)["status"] == "ok"
    assert tool("cae.apply_load_case", {"project_id": pid, "name": "shaft"})["status"] == "ok"
    bcs = json.loads(_member(pkg, "simulation/cae_imports/parsed_boundary_conditions.json"))
    loads = json.loads(_member(pkg, "simulation/cae_imports/parsed_loads.json"))
    assert [bc["type"] for bc in bcs["boundary_conditions"]] == ["hinge", "fixed"]
    assert [load["type"] for load in loads["loads"]] == ["gravity", "torque"]
    for name, document in (("loads", loads), ("boundary_conditions", bcs)):
        schema = resources.files("aieng.schemas").joinpath(f"parsed_cae_{name}.schema.json").read_text("utf-8")
        assert [e.message for e in Draft202012Validator(json.loads(schema)).iter_errors(document)] == []


def test_a_bolted_bracket_is_solved_again_after_each_edit(bench) -> None:
    """A thicker centred plate moves every face, and all four supports were refused afterwards."""
    pid, _ = _build(bench, """from build123d import *
THICK = 10.0
RIB_H = 30.0
HOLE_D = 8.0
plate = Box(80, 50, THICK)
for x, y in ((-30, -15), (-30, 15), (30, -15), (30, 15)):
    plate -= Pos(x, y, 0) * Cylinder(HOLE_D / 2, THICK)
plate.label = "base_plate"
rib = Pos(0, 0, THICK / 2 + RIB_H / 2) * Box(40, 6, RIB_H)
rib.label = "rib"
result = Compound(children=[plate, rib])
""", "bolted bracket")
    invoke = bench["runtime"].invoke_tool
    setup = _setup(bench, pid, fix="bolt holes", load={"at": "rib top", "force_n": 500, "direction": "+Y"})
    assert setup["status"] == "ok", setup

    def deflection() -> float:
        run = invoke("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 4})
        assert run["status"] == "ok", run
        return next(iter(run["metrics"].values()))["max_displacement"]["value"]

    first = deflection()
    for part, name, value in (("base_plate", "THICK", 14), ("base_plate", "HOLE_D", 9), ("rib", "RIB_H", 40)):
        edit = invoke("cad.edit_parameter", {
            "project_id": pid, "featureId": part, "parameterName": name, "newValue": value, "confirmScopeRisk": True})
        assert edit["status"] == "ok", edit
        last = deflection()
    # The rib bends as a cantilever: about (40/30)^3 = 2.4, less the shear and the plate.
    assert 1.8 < last / first < 2.5


def test_a_solve_that_does_not_fit_in_memory_stops_and_can_be_repeated(bench, monkeypatch) -> None:
    from app import solver_memory

    pid, pkg = _build(bench, _bar(100.0), "memory bar")
    assert _setup(bench, pid, fix="left", load={"at": "right", "force_n": 100, "direction": "-Z"})["status"] == "ok"
    monkeypatch.setattr(solver_memory, "ALWAYS_RUN_GB", 0.0)
    monkeypatch.setattr(solver_memory, "available_gb", lambda: 0.001)

    def solve() -> dict:
        return bench["runtime"].invoke_tool("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 5.0})

    refused = solve()
    assert refused["code"] == "not_enough_memory" and "Not started" in refused["message"]
    monkeypatch.setattr(solver_memory, "available_gb", lambda: 64.0)
    assert solve()["status"] in ("ok", "completed")
