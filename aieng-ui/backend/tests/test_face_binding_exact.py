"""Face -> node binding uses the mesh's own surfaces, and the mesher checks Jacobians.

Three measured defects, each fixed at the layer that caused it:

1. **Interior nodes in a face set.** The tolerance band (2 % of the face's
   longest side) caught nodes up to 1.83 mm inside a 10 mm bar: a symmetry BC on
   its 100 x 20 face restrained 412 interior nodes, and a uniform-tension patch
   test (exact answer sigma = F/A) came back +8 % at the peak. Binding by gmsh's
   per-CAD-surface element sets is exact.
2. **Any cylinder that is not along Z.** The cylinder branch measured radial
   distance in XY from the bbox centre. On a 10 mm hole along X it selected 108
   nodes, 13 of them not on the hole, out of the hole's 774.
3. **Inverted quadratic tets.** Curving mid-side nodes onto small holes and
   fillets folded elements inside out (4 at 6 mm, 26 at 3 mm, on a plate with
   M3 holes and 1 mm fillets). `cae.generate_mesh` reported success and ccx
   aborted with "nonpositive jacobian".
"""
from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

import numpy as np
import pytest

from app.simulation_runner import _FaceNodeResolver, _nodes_on_face

pytest.importorskip("gmsh", reason="exact binding is read off a real gmsh mesh")
build123d = pytest.importorskip("build123d", reason="the geometry comes from the CAD kernel")


FRONTAL = {"algorithm_3d": 4}  # For tests of one repair step. By default HXT is tried first.


def _mesh(part, size: float, work: Path | None = None, **options) -> tuple[str, dict, dict]:
    from app.simulation_runner import _mesh_here, _parse_inp_nodes

    work = work or Path(tempfile.mkdtemp(prefix="aieng_binding_"))
    step = work / "part.step"
    build123d.export_step(part, str(step))
    quality: dict = {}
    inp = _mesh_here(step, work, size, quality_out=quality, **options)
    return inp.read_text(), _parse_inp_nodes(inp), quality


def test_a_plane_face_set_holds_exactly_the_surface_nodes() -> None:
    bar = build123d.Box(100, 20, 10, align=(build123d.Align.MIN,) * 3)
    text, nodes, _ = _mesh(bar, 5.0)
    bottom = {"id": "f", "type": "face", "surface_type": "plane", "normal": [0, 0, -1],
              "center": [50, 10, 0], "bounding_box": [0, 0, 0, 100, 20, 0]}

    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(bottom)

    assert method == "mesh_surface"
    assert ids and all(abs(nodes[n][2]) < 1e-9 for n in ids)
    on_plane = {n for n, p in nodes.items() if abs(p[2]) < 1e-9}
    assert set(ids) == on_plane
    # The band this replaces: interior nodes up to 2 mm deep.
    band = _nodes_on_face(nodes, bottom)
    assert any(nodes[n][2] > 1e-6 for n in band)


def test_a_hole_along_x_is_bound_completely_and_only() -> None:
    block = build123d.Box(40, 30, 30) - build123d.Cylinder(5, 40, rotation=(0, 90, 0))
    text, nodes, _ = _mesh(block, 3.0)
    hole = {"id": "h", "type": "face", "surface_type": "cylinder", "radius": 5.0,
            "axis": [1.0, 0.0, 0.0], "axis_point": [0.0, 0.0, 0.0],
            "bounding_box": [-20, -5, -5, 20, 5, 5]}
    on_hole = {n for n, p in nodes.items() if abs((p[1] ** 2 + p[2] ** 2) ** 0.5 - 5) < 1e-6}

    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(hole)
    assert method == "mesh_surface" and set(ids) == on_hole

    # The tolerance-band fallback now honours the recorded axis too.
    assert set(_nodes_on_face(nodes, hole)) >= on_hole


def test_inverted_quadratic_elements_are_repaired_before_the_solver_sees_them() -> None:
    from build123d import Axis, Box, BuildPart, Hole, Locations, fillet

    with BuildPart() as bp:
        Box(100, 60, 6)
        with Locations((35, 20, 0), (-35, 20, 0), (35, -20, 0), (-35, -20, 0)):
            Hole(radius=1.6)
        fillet(bp.edges().filter_by(Axis.Z), radius=1.0)
    text, nodes, quality = _mesh(bp.part, 3.0, **FRONTAL)

    assert quality["inverted_element_count"] == 0, quality
    assert quality["min_scaled_jacobian"] > 0
    # Evidence the case still exercises the repair (26 inverted when measured).
    assert quality["straightened_element_count"] == 0
    assert quality["curvature_retry"]["initial_inverted_element_count"] > 0
    resolver = _FaceNodeResolver(nodes, text)
    for x in (-35, 35):
        for y in (-20, 20):
            face = _bore(x, y, 1.6, -3, 3)
            ids, method = resolver.nodes_for_face(face)
            assert method == "mesh_surface" and ids
            _assert_radius(nodes, ids, x, y, 1.6)


def _without_optimizer(monkeypatch) -> None:
    def fail(*_args):
        raise RuntimeError("no optimizer")

    monkeypatch.setattr("app.mesh_fold_optimizer.optimized_nodes", fail)


def _block_with_tangent_pocket():
    """A pocket whose wall touches the side face of the block along a line."""
    from build123d import Box, Cylinder, Pos

    return Box(40, 30, 10) - Pos(0, 7, 0) * Cylinder(8, 10) + Pos(0, 0, -7) * Box(40, 30, 4)


def test_folds_that_netgen_leaves_are_removed_without_a_finer_mesh() -> None:
    text, nodes, quality = _mesh(_block_with_tangent_pocket(), 4.0)

    assert quality["netgen_retry"]["status"] == "inverted", "the case no longer reaches the optimizer"
    assert quality["fold_optimization"]["status"] == "positive", quality
    assert quality["inverted_element_count"] == 0 and quality["min_scaled_jacobian"] > 0
    assert "fold_retry" not in quality
    # The nodes that moved stayed on the CAD surface.
    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(_bore(0, 7, 8, -5, 5))
    assert method == "mesh_surface" and ids
    _assert_radius(nodes, ids, 0, 7, 8)


@pytest.mark.parametrize("size", [4.0, 2.0])
def test_a_boss_flush_with_a_side_face_is_meshed(size) -> None:
    """Its circle meets the straight edge in two vertices at one place: refused at every size before."""
    from build123d import Box, Cylinder, Pos

    text, nodes, quality = _mesh(Box(40, 30, 10) + Pos(0, 7, 10) * Cylinder(8, 10), size)

    assert quality["inverted_element_count"] == 0 and quality["element_count"] > 500
    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(_bore(0, 7, 8, 5, 15))
    assert method == "mesh_surface" and ids
    _assert_radius(nodes, ids, 0, 7, 8)


@pytest.mark.parametrize("rib_height, size", [(40, 2.5), (40, 3.0), (40, 3.5), (28, 3.0)])
def test_one_flat_element_does_not_have_a_ribbed_plate_refused(rib_height, size) -> None:
    """Which of these meshes has a flat element differs by platform. The 28 mm rib had one after a remesh."""
    from build123d import Axis, Box, Compound, Cylinder, Pos, SortBy, fillet

    from app.simulation_runner import _parse_inp_elements, compute_mesh_quality

    plate = Box(80, 50, 14)
    for x, y in ((-26, -11), (-26, 11), (26, -11), (26, 11)):
        plate -= Pos(x, y, 0) * Cylinder(5.5, 14)
    plate = fillet(plate.edges().filter_by(Axis.Z).group_by(SortBy.LENGTH)[0], 3)
    part = Compound(children=[plate, Pos(0, 0, 7 + rib_height / 2) * Box(40, 6, rib_height)])
    work = Path(tempfile.mkdtemp(prefix="aieng_flat_"))
    _, nodes, quality = _mesh(part, size, work)

    assert quality["inverted_element_count"] == 0
    assert compute_mesh_quality(nodes, _parse_inp_elements(work / "mesh.inp"))["verdict"] != "fail"


def test_a_long_channel_gets_no_more_elements_than_its_length_asks_for() -> None:
    from build123d import Box, Pos

    counts = [_mesh(Box(length, 40, 100) - Pos(0, 7, 0) * Box(length, 40, 86), 4.0)[2]["element_count"]
              for length in (300, 350)]
    assert counts[1] / counts[0] < 1.3  # 350/300 = 1.17


@pytest.mark.parametrize("per_circle", [None, 12, 24])
def test_a_small_hole_gets_enough_elements_for_its_stress(tmp_path, per_circle) -> None:
    """With the plain element size, the peak stress at this hole was 13 % lower.

    A sizing study passes the number, and doubles it when its convergence check halves the size.
    """
    from app.simulation_runner import _mesh_with_gmsh, _parse_inp_nodes, _SizingPatch

    step, quality = tmp_path / "part.step", {}
    build123d.export_step(build123d.Box(100, 40, 6) - build123d.Cylinder(1.7, 6), str(step))
    nodes = _parse_inp_nodes(_mesh_with_gmsh(step, tmp_path, 2.5, quality_out=quality,
                                               sizing_patch=_SizingPatch(per_circle) if per_circle else None))
    on_edge = [p for p in (nodes.values() if isinstance(nodes, dict) else nodes)
               if abs(p[2] - 3) < 1e-6 and abs(math.hypot(p[0], p[1]) - 1.7) < 1e-3]

    assert per_circle or quality["algorithm_3d"] == "hxt"
    assert len(on_edge) >= 2 * (per_circle or 12)  # Each quadratic edge has a corner and a midside node.


def test_many_small_holes_do_not_make_the_whole_plate_fine() -> None:
    """Every hole edge keeps its elements, and the default size still gives about the count it aims at."""
    from app.simulation_runner import AUTO_MESH_TARGET_ELEMENTS

    holes = build123d.GridLocations(20, 20, 8, 6) * build123d.Cylinder(2.5, 20)
    _, nodes, quality = _mesh(build123d.Box(160, 120, 10) - holes, 2.5)
    on_edge = [p for p in nodes.values() if abs(p[2] - 5) < 1e-6 and abs(math.hypot(p[0] - 10, p[1] - 10) - 2.5) < 1e-3]

    assert quality["algorithm_3d"] == "hxt"
    assert len(on_edge) >= 24  # Twelve quadratic edges round the hole.
    assert quality["element_count"] < 1.5 * AUTO_MESH_TARGET_ELEMENTS


@pytest.mark.parametrize("problem", ["raises", "folded", "flat"])
def test_hxt_is_used_only_when_all_its_elements_are_good(monkeypatch, problem) -> None:
    from app import simulation_runner as sr

    part = build123d.Box(20, 20, 10)
    assert _mesh(part, 5)[2]["algorithm_3d"] == "hxt"
    _, *plain = _mesh(part, 5, **FRONTAL)
    measure, corners, meshes = sr._validate_element_jacobians, sr._bad_corners, []

    def first_is_bad(gmsh):
        meshes.append(None)
        if len(meshes) == 1 and problem == "raises":
            raise RuntimeError("HXT 3D mesh failed")
        return {**measure(gmsh), **({"inverted_element_count": 1} if (len(meshes), problem) == (1, "folded") else {})}

    monkeypatch.setattr(sr, "_validate_element_jacobians", first_is_bad)
    monkeypatch.setattr(sr, "_bad_corners",
                        lambda gmsh: (corners(gmsh)[0], (len(meshes), problem) == (1, "flat")))
    assert _mesh(part, 5)[1:] == tuple(plain)


def test_healing_that_would_change_a_solid_is_refused() -> None:
    from unittest.mock import Mock

    from app.mesh_fold_optimizer import heal_geometry

    gmsh = Mock()
    gmsh.model.occ.getEntities.return_value = [(3, 1)]
    gmsh.model.occ.getMass.side_effect = [100.0, 99.0]
    with pytest.raises(RuntimeError, match="change its solids"):
        heal_geometry(gmsh)


def test_the_optimizer_is_not_started_where_netgen_is_enough() -> None:
    """On a torus Netgen takes 0.3 s; the optimizer ran for 50 s and found nothing."""
    quality = _mesh(build123d.Torus(30, 5), 5.0, **FRONTAL)[2]

    assert quality["netgen_retry"]["status"] == "positive", quality
    assert "fold_optimization" not in quality


def test_an_optimizer_that_does_not_help_leaves_the_mesh_as_it_was(monkeypatch) -> None:
    from app import simulation_runner as sr

    before, reported = {}, []

    def nodes_of(gmsh) -> dict:
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        return dict(zip(tags.tolist(), xyz.reshape(-1, 3).tolist(), strict=True))

    def scramble(gmsh, *_args) -> dict:
        before.update(nodes_of(gmsh))
        return {tag: [0.0, 0.0, 0.0] for tag in list(before)[-50:]}

    unfold = sr._unfold_in_place

    def check_restored(gmsh, *args) -> None:
        unfold(gmsh, *args)
        if not reported:
            reported.append(nodes_of(gmsh) == before)

    monkeypatch.setattr("app.mesh_fold_optimizer.optimized_nodes", scramble)
    monkeypatch.setattr(sr, "_unfold_in_place", check_restored)
    quality = _mesh(_block_with_tangent_pocket(), 4.0)[2]

    assert quality["fold_optimization"]["status"] == "failed"
    assert reported == [True]


def test_an_optimizer_process_that_ends_is_reported(tmp_path) -> None:
    import gmsh

    from app.mesh_fold_optimizer import optimized_nodes

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.model.mesh.generate(3)
        with pytest.raises(RuntimeError, match="gave no mesh"):
            optimized_nodes(gmsh, tmp_path / "missing.step", tmp_path)
    finally:
        gmsh.finalize()


def test_generate_mesh_tries_netgen_when_the_curvature_retry_leaves_an_inversion(monkeypatch) -> None:
    """A 40-pin plate at 3.4 mm kept 1 inverted element of 159,689 and was refused.

    The leftover inversion is simulated: which part triggers it depends on the
    gmsh build. The Netgen pass and the final mesh are real.
    """
    from app import simulation_runner as sr

    measure = sr._validate_element_jacobians
    calls = []

    def leave_one_inverted(gmsh):
        calls.append(None)
        quality = measure(gmsh)
        return {**quality, "inverted_element_count": 1} if len(calls) <= 2 else quality

    monkeypatch.setattr(sr, "_validate_element_jacobians", leave_one_inverted)
    _without_optimizer(monkeypatch)
    block = build123d.Box(40, 30, 12) - build123d.Cylinder(5, 12)
    text, nodes, quality = _mesh(block, 4.0, **FRONTAL)

    assert quality["curvature_retry"]["status"] == "inverted"
    assert quality["netgen_retry"]["status"] == "positive", quality
    assert quality["inverted_element_count"] == 0 and quality["min_scaled_jacobian"] > 0
    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(_bore(0, 0, 5, -6, 6))
    assert method == "mesh_surface" and ids
    _assert_radius(nodes, ids, 0, 0, 5)


def test_solver_points_agree_with_gmsh_where_calculix_evaluates_a_tet10() -> None:
    import gmsh

    from app.simulation_runner import _solver_points

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        mesh = gmsh.model.mesh
        mesh.setSize(gmsh.model.getEntities(0), 5)
        mesh.generate(3)
        mesh.setOrder(2)
        a, b = (5 + 3 * 5 ** .5) / 20, (5 - 5 ** .5) / 20
        node = int(mesh.getElementsByType(11)[1][9])
        xyz = mesh.getNode(node)[0]
        seen = set()
        for shift in (0, 1, 2, 4):
            mesh.setNode(node, xyz + [shift, 0, 0], [])
            det = mesh.getJacobians(11, [b, b, b, a, b, b, b, a, b, b, b, a])[1].reshape(-1, 4)
            points = _solver_points(gmsh)
            assert points["nonpositive_element_count"] == (det.min(axis=1) <= 0).sum()
            seen.add((points["nonpositive_element_count"] > 0, bool(points["folded_locations_mm"])))
        # Sound, folded only outside the solver's points, and folded at them.
        assert seen == {(False, False), (False, True), (True, True)}
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("outcome", ["positive", "failed", "inverted"])
def test_a_fold_at_a_solver_point_refines_the_mesh_near_it_only(monkeypatch, outcome) -> None:
    """A rod holder kept 22 folded elements at 2 mm, 2 of them where CalculiX evaluates."""
    from app import simulation_runner as sr

    measure = sr._validate_element_jacobians
    calls = []

    def fold(gmsh):
        calls.append(None)
        # First mesh, curvature retry and Netgen; then two calls per refinement.
        if len(calls) <= 5 or outcome == "inverted":
            return {**measure(gmsh), "inverted_element_count": 1}
        if outcome == "failed":
            raise RuntimeError("no finer mesh")
        return measure(gmsh)

    monkeypatch.setattr(sr, "_validate_element_jacobians", fold)
    _without_optimizer(monkeypatch)
    monkeypatch.setattr(sr, "_solver_points", lambda _gmsh: {
        "nonpositive_element_count": 1, "min_det_ratio": -0.1, "folded_locations_mm": [[0, 0, 0]]})
    part = build123d.Box(40, 30, 12) - build123d.Cylinder(5, 12)
    plain = _mesh(part, 4.0, **FRONTAL)[1] if outcome == "positive" else {}
    calls.clear()
    # One folded tetrahedron with 2 mm edges at a corner of the box.
    corner = np.array([20.0, 15, 6]) - [[0, 0, 0], [2, 0, 0], [0, 2, 0], [0, 0, 2]]
    monkeypatch.setattr(sr, "_bad_corners", lambda _gmsh: (corner[None], False))
    _text, nodes, quality = _mesh(part, 4.0, **FRONTAL)

    retry = quality["fold_retry"]
    attempts = 3 if outcome == "inverted" else 2
    assert (retry["status"], retry["attempts"]) == (outcome, attempts)
    assert retry["refined_places"] == attempts
    assert sr.jacobian_solvable(quality) is (outcome == "positive")
    if outcome == "positive":
        def count(points, end):
            return sum(math.dist(p, (end * 20, end * 15, end * 6)) < 6 for p in points.values())
        assert count(nodes, 1) > 3 * count(plain, 1)
        assert count(nodes, -1) == pytest.approx(count(plain, -1), rel=0.5)


@pytest.mark.parametrize("fails", [False, True])
def test_a_collapsed_element_left_by_the_retries_is_meshed_again(monkeypatch, fails) -> None:
    """One collapsed element of 12,312 refused a raised plate that had no folds left at 5 mm."""
    from app import simulation_runner as sr

    measure, retries, checks = sr._validate_element_jacobians, iter([1]), []
    monkeypatch.setattr(sr, "_validate_element_jacobians",
                        lambda gmsh: {**measure(gmsh), "inverted_element_count": next(retries, 0)})
    corner = np.array([20.0, 15, 6]) - [[0, 0, 0], [2, 0, 0], [0, 2, 0], [0, 0, 2]]
    # Still collapsed after Netgen, which is tried first.
    monkeypatch.setattr(sr, "_bad_corners",
                        lambda _gmsh: (corner[None], len(checks) < 2 and not checks.append(None)))
    part = build123d.Box(40, 30, 12) - build123d.Cylinder(5, 12)
    if fails:
        # An incomplete mesh has no folds to refuse it, so the failure itself must.
        monkeypatch.setattr(sr, "_refine_near", lambda *_args: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            _mesh(part, 4.0, **FRONTAL)
        return
    quality = _mesh(part, 4.0, **FRONTAL)[2]
    assert (quality["fold_retry"]["status"], quality["fold_retry"]["attempts"]) == ("positive", 1)


@pytest.mark.parametrize("allow_folded", [True, False])
def test_a_face_the_first_mesh_could_not_match_is_matched_on_the_final_one(
        tmp_path, monkeypatch, allow_folded) -> None:
    """At 5 mm a hook's loaded face missed the 0.5 % area check; at 2.45 mm it passed."""
    from app import simulation_runner as sr

    step = tmp_path / "part.step"
    build123d.export_step(build123d.Box(20, 20, 10), str(step))
    topology = {"entities": [{"id": "f", "type": "face", "surface_type": "plane", "area": 400.0,
                              "normal": [0, 0, -1], "center": [0, 0, -5],
                              "bounding_box": [-10, -10, -5, 10, 10, -5]}]}
    mapped, measure, seen = sr._mapped_surfaces, sr._validate_element_jacobians, []
    monkeypatch.setattr(sr, "_mapped_surfaces", lambda gmsh, state: (
        mapped(gmsh, state) if seen else seen.append(None) or {"f": set()}))
    folded = iter([1])
    monkeypatch.setattr(sr, "_validate_element_jacobians", lambda gmsh: {
        **measure(gmsh), "inverted_element_count": next(folded, 0)})

    state = sr._SolveMesh(topology, {"mappings": [{"cae_entity": "F", "face_ids": ["f"]}]},
                          allow_folded=allow_folded)
    sr._mesh_with_gmsh(step, tmp_path, 5, solve_mesh=state)
    assert bool(state.original_surfaces["f"]) is allow_folded


@pytest.mark.parametrize("at_solver_points", [0, 1])
def test_a_fold_is_meshed_with_a_warning_only_outside_the_solver_points(
        tmp_path, monkeypatch, at_solver_points) -> None:
    import json
    import zipfile

    from app import simulation_runner as sr

    measure = sr._validate_element_jacobians
    monkeypatch.setattr(sr, "_mesh_with_gmsh", sr._mesh_here)  # In this process, where a measurement can be replaced.
    monkeypatch.setattr(sr, "_validate_element_jacobians", lambda gmsh: {
        **measure(gmsh), "inverted_element_count": 1, "min_scaled_jacobian": -0.01})
    monkeypatch.setattr(sr, "_solver_points", lambda _gmsh: {
        "nonpositive_element_count": at_solver_points, "min_det_ratio": 0.4,
        "folded_locations_mm": [[1.0, 2.0, 3.0]]})
    step = tmp_path / "part.step"
    build123d.export_step(build123d.Box(20, 20, 10), str(step))
    package = tmp_path / "part.aieng"
    with zipfile.ZipFile(package, "w") as zf:
        zf.write(step, "geometry/generated.step")

    result = sr.generate_mesh_for_package(package, mesh_size_mm=5)

    if at_solver_points:
        assert (result["status"], result["code"]) == ("mesh_failed", "inverted_elements")
        return
    assert (result["status"], result["quality_verdict"]) == ("success", "warning")
    with zipfile.ZipFile(package) as zf:
        quality = json.loads(zf.read(sr.MESH_METADATA_PATH))["quality"]
    fold, = [f for f in quality["findings"] if f["code"] == "folded_c3d10"]
    assert fold["count"] == 1 and fold["locations_mm"] == [[1.0, 2.0, 3.0]]
    assert quality["jacobian"]["inverted_element_count"] == 1


@pytest.mark.parametrize("crash", ["first mesh", "curvature retry", "netgen", "both processes"])
def test_a_gmsh_crash_is_meshed_again_in_a_new_process(tmp_path, monkeypatch, crash) -> None:
    """Gmsh 4.15.2 crashed on a drilled lever at 5 and 6 mm; going on after it once ended the process."""
    import subprocess
    import zipfile

    import gmsh

    from app import simulation_runner as sr

    mesh, measure, generate, runs = gmsh.model.mesh, sr._validate_element_jacobians, gmsh.model.mesh.generate, []

    def crashed(*_args):
        raise OSError("exception: access violation reading 0x0000000000000000")

    def generate_until_crash(dim):
        runs.append(dim)
        if crash == "netgen" or (crash == "curvature retry" and len(runs) == 1):
            return generate(dim)
        return crashed()

    again = sr._mesh_in_new_process

    def first_here(step, work, size, deadline, **options):
        # The first process is this one, without the HXT attempt before the repairs, so that it can be made to crash.
        return again(step, work, size, deadline, **options) if "algorithm_3d" in options else sr._mesh_healed(step, work, size, **options)

    monkeypatch.setattr(sr, "_mesh_in_new_process", first_here)
    monkeypatch.setattr(mesh, "generate", generate_until_crash)
    monkeypatch.setattr(mesh, "optimize", crashed)
    monkeypatch.setattr(sr, "_validate_element_jacobians",
                        lambda gmsh: {**measure(gmsh), "inverted_element_count": 1})
    if crash == "both processes":
        monkeypatch.setattr(sr.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0xC0000005))
    step, package = tmp_path / "part.step", tmp_path / "part.aieng"
    build123d.export_step(build123d.Box(20, 20, 10), str(step))
    with zipfile.ZipFile(package, "w") as zf:
        zf.write(step, "geometry/generated.step")

    result = sr.generate_mesh_for_package(package, mesh_size_mm=5)

    assert len(runs) == (1 if crash in ("first mesh", "both processes") else 2)  # Gmsh is left alone after a crash.
    if crash == "both processes":
        assert (result["status"], result["code"]) == ("mesh_failed", "gmsh_error")
        assert "twice" in result["message"]
        return
    assert result["status"] == "success", result
    with zipfile.ZipFile(package) as zf:
        jacobian = json.loads(zf.read(sr.MESH_METADATA_PATH))["quality"]["jacobian"]
    assert jacobian["new_process"] == "Delaunay" and jacobian["inverted_element_count"] == 0


def test_a_mesh_that_takes_too_long_is_stopped(tmp_path, monkeypatch):
    """It used to run inside the server, where a mesh without an end kept the project locked."""
    import time
    import zipfile

    from app import simulation_runner as sr

    step, package = tmp_path / "part.step", tmp_path / "part.aieng"
    build123d.export_step(build123d.Box(120, 120, 60), str(step))
    with zipfile.ZipFile(package, "w") as zf:
        zf.write(step, "geometry/generated.step")
    before = package.read_bytes()
    monkeypatch.setattr(sr, "MESH_TIME_LIMIT_S", 2.0)
    started = time.monotonic()

    result = sr.generate_mesh_for_package(package, mesh_size_mm=3)

    assert (result["status"], result["code"]) == ("mesh_failed", "mesh_timeout"), result
    assert "larger mesh_size_mm" in result["message"]
    assert time.monotonic() - started < 10 and package.read_bytes() == before


def test_a_failed_mesh_names_the_solids_that_overlap(tmp_path, monkeypatch):
    """The joining step knows them, and another element size does not help."""
    import zipfile

    from app import simulation_runner as sr

    step, package = tmp_path / "part.step", tmp_path / "part.aieng"
    plate, pin = build123d.Box(40, 40, 10), build123d.Pos(0, 0, 9) * build123d.Box(10, 10, 10)
    plate.label, pin.label = "plate", "pin"

    def mesh_of(*solids):
        build123d.export_step(build123d.Compound(children=list(solids)), str(step))
        with zipfile.ZipFile(package, "w") as zf:
            zf.write(step, "geometry/generated.step")
        return sr.generate_mesh_for_package(package, mesh_size_mm=5)

    solved = mesh_of(plate, pin)
    assert solved["status"] == "success", solved
    with zipfile.ZipFile(package) as zf:
        assert "algorithm_3d_fallback" not in json.loads(zf.read(sr.MESH_METADATA_PATH))

    def fails(_gmsh):
        raise RuntimeError("PLC Error")

    monkeypatch.setattr(sr, "_mesh_with_gmsh", sr._mesh_here)  # In this process, where a measurement can be replaced.
    monkeypatch.setattr(sr, "_validate_element_jacobians", fails)
    message = mesh_of(plate, pin)["message"]
    assert "1 (plate) and 2 (pin) share 100 mm3 near (0, 0, 4.5)" in message
    assert "another mesh_size_mm" not in message
    touching = build123d.Pos(0, 0, 10) * build123d.Box(10, 10, 10)
    touching.label = "pin"
    assert "overlap" not in mesh_of(plate, touching)["message"]


def _bore(x, y, radius, bottom, top):
    return dict(id=f"hole_{x}_{y}", type="face", surface_type="cylinder",
                axis=[0, 0, 1], axis_point=[x, y, 0], radius=radius,
                bounding_box=[x-radius, y-radius, bottom, x+radius, y+radius, top])


def _assert_radius(nodes, ids, x, y, radius):
    import math

    assert max(abs(math.hypot(nodes[n][0]-x, nodes[n][1]-y)-radius) for n in ids) < 1e-6


@pytest.mark.parametrize("size", [6, 6.5, 7, 5.25])
def test_gripper_cad_retry_and_marginal_control(tmp_path, size):
    from app import simulation_runner as sr

    step = (Path(__file__).resolve().parents[3] /
            "scripts/bench/agent_ab/step_handover/vacuum_gripper/final.step")
    holes = [(0, 0, 12)] + [(x, y, 5) for x in (-70, 70) for y in (-42, 42)]
    faces = [_bore(x, y, r, 0, 12) for x, y, r in holes]
    mapping = {"mappings": [{"cae_entity": f["id"], "face_ids": [f["id"]]} for f in faces]}
    state = sr._SolveMesh({"entities": faces}, mapping)
    patch = sr._SizingPatch(elements_per_circle=0)  # Leave the folds for the repair.
    inp = sr._mesh_with_gmsh(step, tmp_path, size, sizing_patch=patch, solve_mesh=state)
    q = state.quality
    assert q["min_scaled_jacobian"] >= 0.1 and q["straightened_element_count"] == 0
    assert q["element_count"] == len(sr._parse_inp_elements(inp))
    if size == 5.25:
        assert "curvature_retry" not in q and patch.report["status"] == "repaired"
        assert 0 < patch.report["min_scaled_jacobian_before"] < 0.1
    else:
        retry = q["curvature_retry"]
        assert retry["initial_min_scaled_jacobian"] < 0 and retry["status"] == "positive"
        assert state.original_surfaces
    nodes = sr._parse_inp_nodes(inp)
    text = inp.read_text()
    nsets = sr._build_nsets(nodes, state.topology, mapping, text,
                            original_surfaces=state.original_surfaces)
    for f, (x, y, radius) in zip(faces, holes):
        _assert_radius(nodes, nsets[f["id"]], x, y, radius)
    if size == 6:
        union = {"mappings": [{"cae_entity": "load", "face_ids": [f["id"] for f in faces]}]}
        lost = faces[-1]["id"]
        # The other four surfaces would leave a nonempty union.
        with pytest.raises(ValueError, match=lost):
            sr._build_nsets(nodes, {"entities": faces[:-1]}, union, text,
                            original_surfaces=state.original_surfaces)
        with pytest.raises(ValueError, match=lost):
            sr._build_nsets(nodes, state.topology, union, text,
                            original_surfaces={**state.original_surfaces, lost: {"Surface999"}})


# ── review follow-ups (#546) ────────────────────────────────────────────────


def test_a_caller_without_diagnostics_cannot_receive_an_inverted_mesh(monkeypatch) -> None:
    """The sizing and legacy solve paths pass no `quality_out`, so they could not
    refuse on it; the mesher refuses for them instead of handing ccx the mesh."""
    from app import simulation_runner as sr

    monkeypatch.setattr(sr, "_validate_element_jacobians", lambda _gmsh: {
        "inverted_element_count": 1, "straightened_element_count": 0,
        "min_scaled_jacobian": -0.5, "element_count": 10,
    })
    box = build123d.Box(10, 10, 10)
    with pytest.raises(sr.InvertedElementsError):
        _mesh_without_quality(box, 5.0)
    # A caller that asks for the diagnostics keeps the structured check.
    _text, _nodes, quality = _mesh(box, 5.0)
    assert quality["inverted_element_count"] == 1


@pytest.mark.parametrize("clearance", [0.2, 0.05])
def test_a_pin_in_a_narrow_clearance_is_meshed(clearance) -> None:
    """The coarse circles of the pin and its hole crossed, and the mesh had no elements."""
    b = build123d
    block = b.Pos(0, 0, 10) * b.Box(60, 40, 20) - b.Pos(0, 0, 16) * b.Cylinder(8 + clearance, 10)
    _text, nodes, quality = _mesh(block + b.Pos(0, 0, 12) * b.Cylinder(8, 24), 5.0)
    assert quality["element_count"] and not quality["inverted_element_count"]
    # The clearance is still open: between its floor and the top face nothing lies inside it.
    in_gap = [p for p in nodes.values() if 11.1 < p[2] < 19.9
              and 8 + 0.2 * clearance < (p[0] ** 2 + p[1] ** 2) ** 0.5 < 8 + 0.8 * clearance]
    assert not in_gap
    _mesh_without_quality(block + b.Pos(0, 0, 12) * b.Cylinder(8, 24), 5.0)  # As a sizing study calls it.


def _mesh_without_quality(part, size: float) -> None:
    from app.simulation_runner import _mesh_here

    work = Path(tempfile.mkdtemp(prefix="aieng_binding_"))
    step = work / "part.step"
    build123d.export_step(part, str(step))
    _mesh_here(step, work, size)


def _two_bodies(*parts) -> tuple[str, dict]:
    compound = build123d.Compound(children=list(parts))
    text, nodes, _ = _mesh(compound, 3.0)
    return text, nodes


def test_a_glued_interface_binds_nothing_rather_than_its_perimeter() -> None:
    """Both sides of the interface are internal after the OCC fragment. The
    band fallback used to bind the interface's PERIMETER nodes (they are also on
    the outer boundary), so a load or restraint 'on' it looked bound."""
    lower = build123d.Box(10, 10, 10, align=(build123d.Align.MIN,) * 3)
    upper = build123d.Pos(0, 0, 10) * build123d.Box(10, 10, 10, align=(build123d.Align.MIN,) * 3)
    text, nodes = _two_bodies(lower, upper)
    interface = {"id": "f", "type": "face", "surface_type": "plane", "normal": [0, 0, 1],
                 "center": [5, 5, 10], "bounding_box": [0, 0, 10, 10, 10, 10], "area": 100.0}

    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(interface)

    assert (ids, method) == ([], "internal_surface")


def test_planar_area_accounts_for_a_curved_quadratic_edge() -> None:
    # The edge y = 0.3 x (1-x) removes 0.05 from the unit right triangle.
    nodes = {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0), 4: (0, 0, 1),
             5: (0.5, 0.075, 0), 6: (0.5, 0.5, 0), 7: (0, 0.5, 0),
             8: (0, 0, 0.5), 9: (0.5, 0, 0.5), 10: (0, 0.5, 0.5)}
    mesh = """*ELEMENT, TYPE=CPS6, ELSET=Surface1
1, 1, 2, 3, 5, 6, 7
*ELEMENT, TYPE=C3D10, ELSET=Volume1
2, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
"""
    face = {"normal": [0, 0, -1], "bounding_box": [0, 0, 0, 1, 1, 0], "area": 0.45}
    assert _FaceNodeResolver(nodes, mesh).nodes_for_face(face) == ([1, 2, 3, 5, 6, 7], "mesh_surface")


def test_equal_coplanar_halves_with_the_same_box_are_ambiguous() -> None:
    nodes = {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0), 4: (1, 1, 0), 5: (0, 0, 1)}
    mesh = """*ELEMENT, TYPE=CPS3, ELSET=Surface1
1, 1, 2, 3
*ELEMENT, TYPE=CPS3, ELSET=Surface2
2, 2, 4, 3
*ELEMENT, TYPE=C3D4, ELSET=Volume1
3, 1, 2, 3, 5
4, 2, 4, 3, 5
"""
    face = {"normal": [0, 0, -1], "bounding_box": [0, 0, 0, 1, 1, 0], "area": 0.5}
    assert _FaceNodeResolver(nodes, mesh).nodes_for_face(face) == ([], "ambiguous_surface")


def test_a_ring_face_does_not_absorb_a_flush_cap_in_its_hole() -> None:
    """A plate's top face around a flush pin's cap: both are coplanar and inside
    the ring's box. Their areas must add up to the face, so the cap is left out."""
    import math

    plate = build123d.Box(40, 40, 5) - build123d.Cylinder(5, 5)
    pin = build123d.Cylinder(5, 5)
    text, nodes = _two_bodies(plate, pin)
    ring_area = 40 * 40 - math.pi * 25
    ring = {"id": "f", "type": "face", "surface_type": "plane", "normal": [0, 0, 1],
            "center": [0, 0, 2.5], "bounding_box": [-20, -20, 2.5, 20, 20, 2.5],
            "area": round(ring_area, 4)}

    ids, method = _FaceNodeResolver(nodes, text).nodes_for_face(ring)

    assert method == "mesh_surface"
    assert ids and all(abs(nodes[n][2] - 2.5) < 1e-9 for n in ids)
    assert all(math.hypot(nodes[n][0], nodes[n][1]) > 5 - 1e-6 for n in ids)
