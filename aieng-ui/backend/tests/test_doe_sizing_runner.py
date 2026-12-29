"""Tests for multi-parameter DOE sizing study runner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.doe_sizing_runner import (
    _generate_design_points,
    _safe_param_key,
    run_doe_sizing_study,
)
from app import project_io


def test_safe_param_key_and_parse() -> None:
    key = _safe_param_key("f_wall", "thickness")
    assert key == "f_wall#thickness"


def test_full_factorial_generates_cartesian_product() -> None:
    points = _generate_design_points(
        {"a": [1.0, 2.0], "b": [10.0, 20.0]},
        "full_factorial",
        budget=64,
    )
    assert len(points) == 4
    assert all("a" in p and "b" in p for p in points)


def test_full_factorial_respects_budget() -> None:
    with pytest.raises(ValueError, match="budget"):
        _generate_design_points(
            {"a": list(range(10)), "b": list(range(10))},
            "full_factorial",
            budget=64,
        )


def _strata(points: list[dict[str, float]], key: str, lo: float, hi: float) -> list[int]:
    n = len(points)
    return sorted(min(int((p[key] - lo) / (hi - lo) * n), n - 1) for p in points)


def test_lhs_is_a_latin_hypercube() -> None:
    """McKay, Beckman & Conover (1979): every 1-D projection has exactly one point
    per stratum. The previous sampler shuffled replicated grid levels, so a
    6-point "LHS" over [1, 3] put three points on each of two levels and none in
    four of the six strata."""
    bounds = {"a": (1.0, 3.0), "b": (10.0, 20.0)}
    points = _generate_design_points(None, "lhs", budget=8, seed=7, bounds=bounds)
    assert len(points) == 8
    for key, (lo, hi) in bounds.items():
        assert _strata(points, key, lo, hi) == list(range(8)), key
        assert all(lo <= p[key] <= hi for p in points)
    # Seeded → reproducible; another seed → another design.
    assert points == _generate_design_points(None, "lhs", budget=8, seed=7, bounds=bounds)
    assert points != _generate_design_points(None, "lhs", budget=8, seed=8, bounds=bounds)


def test_budget_outside_cap_is_refused() -> None:
    for budget in (1, 65):
        with pytest.raises(ValueError, match="budget"):
            _generate_design_points({"a": [1.0], "b": [2.0]}, "full_factorial", budget=budget)


def test_lhs_study_reports_seed_and_refuses_discrete_levels(monkeypatch, tmp_path: Path) -> None:
    pkg = tmp_path / "proj.aieng"
    _make_minimal_pkg(pkg)
    monkeypatch.setattr(project_io, "get_project", lambda settings, pid: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda settings, pid, f: pkg)
    seen: list[dict[str, float]] = []

    def evaluate(point):
        seen.append(point)
        return {"value": str(point), "parameters": dict(point),
                "metrics": {"mass": 1.0, "max_von_mises_stress": 1.0}, "solver_executed": True}

    report = run_doe_sizing_study(
        None, "proj1", method="lhs", budget=5,
        parameters=[
            {"featureId": "f_wall", "parameterName": "thickness", "range": {"min": 2.0, "max": 4.0}},
            # declared max is 5.0 → clamped
            {"featureId": "f_rib", "parameterName": "thickness", "range": {"min": 1.0, "max": 9.0}},
        ],
        stress_limit=200.0, evaluate_design_point=evaluate,
    )
    assert report["status"] == "ok", report
    assert isinstance(report["seed"], int)
    assert report["parameters"][1]["interval"] == [1.0, 5.0]
    assert len(seen) == 5 and all(1.0 <= p["f_rib#thickness"] <= 5.0 for p in seen)

    refused = run_doe_sizing_study(
        None, "proj1", method="lhs", budget=5,
        parameters=[
            {"featureId": "f_wall", "parameterName": "thickness", "values": [2.0, 3.0]},
            {"featureId": "f_rib", "parameterName": "thickness", "range": {"min": 1.0, "max": 2.0}},
        ],
        evaluate_design_point=evaluate,
    )
    assert refused["code"] == "bad_input"
    assert "Latin hypercube" in refused["message"]


def test_doe_default_evaluator_ranks_mass_from_the_real_solver_shape(monkeypatch, tmp_path: Path) -> None:
    """The DOE derived mass from a `volume_mm3` solver metric no solver writes
    (`solve_package_static` returns only stress/displacement), so its DEFAULT
    objective, min_mass, had nothing to rank and could never recommend a point —
    while its tests injected `mass` directly and passed. Mass now comes from the
    variant's topology, as in opt.sizing_sweep."""
    import re
    import zipfile

    from app import cad_generation, simulation_runner

    pkg = tmp_path / "proj.aieng"
    _make_minimal_pkg(pkg)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("geometry/source.py", "WALL_THICKNESS = 2.5\nRIB_THICKNESS = 1.5\nresult = None\n")
    monkeypatch.setattr(project_io, "get_project", lambda settings, pid: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda settings, pid, f: pkg)

    def fake_build(settings, source, **kwargs):
        wall = float(re.search(r"WALL_THICKNESS = ([0-9.]+)", source).group(1))
        rib = float(re.search(r"RIB_THICKNESS = ([0-9.]+)", source).group(1))
        topo = {"entities": [{"type": "solid", "volume": 100.0 * (wall + rib)}],
                "_stress": 1000.0 / (wall * rib)}
        return {"topo": topo, "step_bytes": b"", "feature_graph": {}}

    def fake_solve(package_path, **kwargs):
        with zipfile.ZipFile(package_path) as zf:
            source = zf.read("geometry/source.py").decode()
        wall = float(re.search(r"WALL_THICKNESS = ([0-9.]+)", source).group(1))
        rib = float(re.search(r"RIB_THICKNESS = ([0-9.]+)", source).group(1))
        # exactly the keys solve_package_static returns
        return {"solver_executed": True, "status": "success",
                "metrics": {"max_von_mises_stress": 1000.0 / (wall * rib), "max_displacement": 0.1},
                "mesh_accuracy": {"band": "reliable"}}

    def fake_write(pkg_path, generated_code, **kwargs):
        with zipfile.ZipFile(pkg_path) as zf:
            members = {n: zf.read(n) for n in zf.namelist() if n != "geometry/source.py"}
        with zipfile.ZipFile(pkg_path, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
            zf.writestr("geometry/source.py", generated_code)

    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", fake_build)
    monkeypatch.setattr(cad_generation, "_write_cad_artifacts", fake_write)
    monkeypatch.setattr(simulation_runner, "solve_package_static", fake_solve)

    report = run_doe_sizing_study(
        None, "proj1",
        parameters=[
            {"featureId": "f_wall", "parameterName": "thickness", "values": [2.0, 3.0]},
            {"featureId": "f_rib", "parameterName": "thickness", "values": [1.0, 2.0]},
        ],
        stress_limit=300.0, density=2700.0,
    )
    assert report["status"] == "ok", report
    # stress = 1000/(w r) <= 300 → w r >= 3.33: (2,2) mass 400, (3,2) 500; (3,1) is 333 MPa.
    assert report["recommended"]["parameters"] == {"f_wall#thickness": 2.0, "f_rib#thickness": 2.0}
    assert report["recommended"]["metrics"]["mass"] == pytest.approx(400.0 * 1e-9 * 2700.0)
    assert report["recommended"]["metrics"]["mass_unit"] == "kg"


def test_doe_missing_constant_is_an_error_not_the_baseline_value(monkeypatch, tmp_path: Path) -> None:
    """A constant absent from source.py was skipped silently, so the point was
    solved at the BASELINE value while labelled with the requested one."""
    import zipfile

    from app.doe_sizing_runner import make_default_evaluate_design_point

    pkg = tmp_path / "proj.aieng"
    _make_minimal_pkg(pkg)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("geometry/source.py", "WALL_THICKNESS = 2.5\nresult = None\n")  # no RIB_THICKNESS
    evaluate = make_default_evaluate_design_point(
        None, pkg,
        [{"featureId": "f_wall", "parameterName": "thickness"},
         {"featureId": "f_rib", "parameterName": "thickness"}],
        mesh_size_mm=None, timeout=10, density=None,
    )
    out = evaluate({"f_wall#thickness": 3.0, "f_rib#thickness": 2.0})
    assert out["solver_executed"] is False
    assert "RIB_THICKNESS" in out["error"]


@pytest.fixture
def marginal_mesh(monkeypatch, tmp_path):
    """Run the batch path with a marginal Gmsh element and no real FEA."""
    import sys
    import zipfile
    import numpy as np
    from unittest.mock import Mock

    from app import local_tet_patch, simulation_runner as sr

    pkg = tmp_path / "proj.aieng"
    _make_minimal_pkg(pkg)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("geometry/source.py", "WALL_THICKNESS = 2.5\nRIB_THICKNESS = 1.5\n")
        zf.writestr("geometry/model.step", b"fixture")
        zf.writestr("simulation/setup.yaml", "material_name: fixture")
        zf.writestr("geometry/topology_map.json", json.dumps({"entities": [
            {"id": name, "type": "face", "bounding_box": [x, 0, 0, x, 1, 1]}
            for name, x in [("fixed", 0), ("force", 2)]
        ]}))
        zf.writestr("simulation/cae_mapping.json", json.dumps({"mappings": [
            {"cae_entity": name, "face_ids": [name]} for name in ("fixed", "force")
        ]}))
    monkeypatch.setattr(sr, "normalize_cae_bindings", lambda path: None)
    monkeypatch.setattr(sr, "validate_cae_topology_references", lambda path: {"valid": True})
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    gmsh = Mock()
    gmsh.model.occ.getEntities.return_value = [(3, 1)]
    gmsh.model.getEntities.side_effect = lambda dim: [(3, 1)] if dim == 3 else []
    mesh = gmsh.model.mesh
    mesh.getElements.return_value = ([11], [[42]], [list(range(1, 11))])
    mesh.getElementQualities.return_value = [0.09999999]
    coords = [(0, 0, 0), (2, 0, 0), (1, 1, 0), (1, 0, 1),
              (1, 0, 0), (1.5, .5, 0), (.5, .5, 0),
              (.5, 0, .5), (1.5, 0, .5), (1, .5, .5)]
    mesh.getNodes.return_value = (list(range(1, 11)), np.array(coords).ravel(), [])
    repair = Mock(return_value={"status": "unresolved", "detected_ids": [42]})
    monkeypatch.setattr(local_tet_patch, "reconstruct", repair)
    monkeypatch.setitem(sys.modules, "gmsh", gmsh)
    # The optimizer needs a real mesh; without it the later steps run.
    monkeypatch.setattr("app.mesh_fold_optimizer.optimized_nodes", Mock(side_effect=RuntimeError("no optimizer")))
    monkeypatch.setattr(sr, "_bad_corners", lambda _gmsh: (np.empty((0, 4, 3)), False))

    def export(path):
        nodes = list(coords)
        elements = "42,1,2,3,4,5,6,7,8,9,10\n"
        if repair.called:
            # Split edge 1-2 at node 5. New midsides 11 and 12 lie in the
            # binding bands and on free facets, but must not enter the sets.
            nodes.extend([(.5, 0, 0), (1.5, 0, 0), (1, .5, 0), (1, 0, .5)])
            elements = ("43,1,5,3,4,11,13,7,8,14,10\n"
                        "44,5,2,3,4,12,6,13,14,9,10\n")
        rows = "".join(f"{i},{x},{y},{z}\n" for i, (x, y, z) in enumerate(nodes, 1))
        Path(path).write_text("*NODE\n" + rows + "*ELEMENT,TYPE=C3D10\n" + elements)

    gmsh.write.side_effect = export
    deck = Mock(return_value=("fixture", 1, 1, []))
    solver = Mock(return_value=(0, "", tmp_path / "unused.frd", None))
    monkeypatch.setattr(sr, "_build_core_solver_deck_from_mesh", deck)
    monkeypatch.setattr(sr, "_run_calculix_with_crash_retry", solver)
    monkeypatch.setattr(sr, "_extract_metrics", lambda path: {})
    return pkg, gmsh, repair, deck, solver


def test_sizing_patch_scope_and_fallback(marginal_mesh):
    from app import simulation_runner as sr
    from app.mesh_convergence_runner import make_default_evaluate_size

    pkg, gmsh, repair, deck, solver = marginal_mesh
    assert make_default_evaluate_size(pkg, timeout=1)(2)["solver_executed"]
    original = deck.call_args.args[2]
    assert original == {"fixed": [1, 7, 8], "force": [2, 6, 9]}
    mesh = gmsh.model.mesh
    mesh.getElementQualities.return_value = [0.1]
    assert sr.solve_package_static(pkg, repair_marginal_tets=True)["solver_executed"]
    repair.assert_not_called()
    mesh.getNodes.assert_not_called()
    mesh.getElementQualities.return_value = [0.05]
    repair.return_value = {"status": "repaired", "removed_ids": [42], "added_ids": [43, 44]}
    result = sr.solve_package_static(pkg, repair_marginal_tets=True)
    assert result["solver_executed"] and result["node_count"] == 14
    assert result["element_count"] == 2 and result["element_order"] == 2
    assert deck.call_args.args[2] == original
    assert result["mesh_accuracy"]["local_tet_patch"]["added_ids"] == [43, 44]
    assert solver.call_count == 3


def test_inversion_refusal_precedes_patch(marginal_mesh, monkeypatch):
    import numpy as np

    from app import simulation_runner as sr

    monkeypatch.setattr(sr, "_bad_corners", lambda _gmsh: (np.eye(4, 3)[None], False))

    pkg, gmsh, repair, _, solver = marginal_mesh
    mesh = gmsh.model.mesh
    mesh.getElementQualities.return_value = [0.0]
    result = sr.solve_package_static(pkg, repair_marginal_tets=True)
    assert result["status"] == "inverted_elements"
    jacobian = result["mesh_accuracy"]["jacobian"]
    assert jacobian["curvature_retry"]["status"] == "inverted"
    assert (jacobian["fold_retry"]["status"], jacobian["fold_retry"]["attempts"]) == ("inverted", 3)
    assert mesh.generate.call_count == 5
    mesh.setNode.assert_not_called()
    repair.assert_not_called()
    gmsh.write.assert_not_called()
    solver.assert_not_called()


@pytest.mark.parametrize("patch", [False, True])
def test_ordinary_solve_accepts_folds_only_outside_the_solver_points(marginal_mesh, monkeypatch, patch):
    from app import simulation_runner as sr

    pkg, gmsh, repair, _, solver = marginal_mesh
    gmsh.model.mesh.getElementQualities.return_value = [-0.01]
    monkeypatch.setattr(sr, "_retry_netgen",
                        lambda _gmsh, _volumes, quality: quality.update(netgen_retry={"status": "inverted"}))
    monkeypatch.setattr(sr, "_build_nsets", lambda *a, **kw: {"fixed": [1], "force": [2]})
    monkeypatch.setattr(sr, "_folded_warning", lambda _frd, jacobian, _size: [
        f"{jacobian['inverted_element_count']} folded"])
    points = {"nonpositive_element_count": 0, "min_det_ratio": 0.4, "folded_locations_mm": [[1, 0, 0]]}
    monkeypatch.setattr(sr, "_solver_points", lambda _gmsh: points)

    result = sr.solve_package_static(pkg, repair_marginal_tets=patch)
    assert result["solver_executed"] and "1 folded" in result["warnings"]
    assert result["mesh_accuracy"]["jacobian"]["solver_points"] == points
    repair.assert_not_called()

    points["nonpositive_element_count"] = 1
    refused = sr.solve_package_static(pkg, repair_marginal_tets=patch)
    assert refused["status"] == "inverted_elements" and solver.call_count == 1


@pytest.mark.parametrize("case", [
    "valid", "curvature_ok", "ordinary", "patch", "budget", "binding",
    "unavailable", "error", "inverted", "nonfinite", "partial", "moved", "rewired",
])
def test_multi_load_netgen_retry(marginal_mesh, monkeypatch, case):
    from unittest.mock import Mock, call

    import numpy as np
    from app import recipe_deck, simulation_runner as sr

    pkg, gmsh, repair, deck, solver = marginal_mesh
    reserve = Mock()
    intent = None if case == "ordinary" else {"reserve_multi": reserve}
    monkeypatch.setattr(recipe_deck, "verify_authored_setup", lambda *_: None)
    monkeypatch.setattr(sr, "_run_calculix", lambda *_a, **_kw: pytest.fail("unexpected launch"))
    monkeypatch.setattr(sr, "_mapped_surfaces", lambda *_: {"fixed": {"Surface1"}})
    mesh = gmsh.model.mesh
    mesh.getElementQualities.side_effect = [
        [0.2 if case == "valid" else -0.2], [0.3 if case == "curvature_ok" else -0.1],
        [{"inverted": 0.0, "nonfinite": float("nan")}.get(case, 0.4)],
    ]
    gmsh.option.getString.return_value = "Mesh" if case == "unavailable" else "Mesh Netgen"
    if case == "error":
        mesh.optimize.side_effect = RuntimeError("optimization failed")
    gmsh.model.getEntities.side_effect = lambda dim: [(3, 1), (3, 2)] if dim == 3 else [(2, 1)]

    def elements(dim, tag=None):
        if dim == 2:
            return [9], [[1]], [[1, 2, 3, 5, 6, 7]]
        if case == "partial" and mesh.optimize.called and tag == 2:
            return [], [], []
        return mesh.getElements.return_value

    mesh.getElements.side_effect = elements
    tri = np.array([1, 2, 3, 5, 6, 7])
    xyz = mesh.getNodes.return_value[1].reshape(-1, 3)[tri - 1].ravel()
    mesh.getNodes.side_effect = [(tri, xyz, []), (tri, xyz + int(case == "moved"), [])]
    after = tri[[0, 1, 2, 4, 3, 5]] if case == "rewired" else tri
    mesh.getElementsByType.side_effect = [([1], tri), ([1], after)]
    result = sr.solve_package_static(pkg, recipe_intent=intent, repair_marginal_tets=case == "patch",
                                     refinement_counts=(None, 1 if case == "binding" else 0))
    assert not result["solver_executed"]
    repair.assert_not_called()
    deck.assert_not_called()
    solver.assert_not_called()
    reserve.assert_not_called()
    quality = result["mesh_accuracy"]["jacobian"]
    if case in {"valid", "curvature_ok", "patch"}:
        assert result["status"] == ("mesh_budget" if case in {"valid", "curvature_ok"} else "inverted_elements")
        mesh.optimize.assert_not_called()
        mesh.getNodes.assert_not_called()
        assert "netgen_retry" not in quality
        return
    report = quality["netgen_retry"]
    assert report["initial_min_scaled_jacobian"] == -0.1
    assert mesh.generate.call_count == 2
    if case == "unavailable":
        mesh.optimize.assert_not_called()
    else:
        mesh.optimize.assert_called_once_with("Netgen")
        if case != "error":
            assert mesh.setOrder.call_args_list == [call(2), call(2), call(1), call(2)]
    if case in {"budget", "ordinary", "binding"}:
        assert report["status"] == "positive" and quality["min_scaled_jacobian"] == 0.4
        assert "CAD binding" in result["error"] if case == "binding" else result["status"] == "mesh_budget"
    else:
        gmsh.write.assert_not_called()
        assert result["status"] == "inverted_elements" and quality["inverted_element_count"] == 1
        assert report["status"] == ("inverted" if case == "inverted" else "failed")
        if case in {"moved", "rewired"}:
            assert "changed the quadratic boundary" in report["error"]


@pytest.mark.parametrize("reason", ["nonfinite", "missing", "partial", "band", "legacy"])
def test_retry_refuses_invalid_candidate_before_solver(marginal_mesh, reason):
    import zipfile
    from app import simulation_runner as sr

    pkg, gmsh, repair, deck, solver = marginal_mesh
    mesh = gmsh.model.mesh
    retry_quality = {"nonfinite": [float("nan")], "missing": []}.get(reason, [0.5])
    mesh.getElementQualities.side_effect = [[-1e-10], retry_quality]
    if reason == "partial":
        gmsh.model.getEntities.side_effect = lambda dim: [(3, 1), (3, 2)] if dim == 3 else []
        original = mesh.getElements.return_value
        mesh.getElements.side_effect = lambda dim, tag=None: (
            ([], [], []) if tag == 2 and mesh.generate.call_count == 2 else original
        )
    if reason == "legacy":
        with zipfile.ZipFile(pkg, "a") as zf:
            zf.writestr(sr._PARSED_LOADS_PATH, json.dumps({"loads": [{"element_ids": [42]}]}))
    result = sr.solve_package_static(pkg, repair_marginal_tets=True)
    retry = result["mesh_accuracy"]["jacobian"]["curvature_retry"]
    assert retry["initial_min_scaled_jacobian"] == -1e-10
    assert not result["solver_executed"] and mesh.generate.call_count == 2
    if reason in ("legacy", "band"):
        assert retry["status"] == "positive"
        assert ("element IDs" if reason == "legacy" else "CAD binding") in result["error"]
    else:
        assert retry["status"] == "failed"
        assert ("volume 2" if reason == "partial" else "minSJ") in retry["error"]
        gmsh.write.assert_not_called()
    deck.assert_not_called()
    repair.assert_not_called()
    solver.assert_not_called()


def test_patch_refuses_legacy_element_target(marginal_mesh):
    import zipfile
    from app import simulation_runner as sr

    pkg, _, repair, _, solver = marginal_mesh
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr(sr._PARSED_LOADS_PATH, json.dumps({"loads": [{"element_ids": [42]}]}))
    repair.return_value = {"status": "repaired"}
    result = sr.solve_package_static(pkg, repair_marginal_tets=True)
    assert not result["solver_executed"] and "element IDs" in result["error"]
    solver.assert_not_called()


@pytest.mark.parametrize("study", ["sweep", "doe"])
@pytest.mark.parametrize("outcome", ["unresolved_patch", "unrepaired_but_solvable", "inverted", "positive"])
def test_mesh_evidence_and_refusal_in_variants(marginal_mesh, monkeypatch, study, outcome):
    from app import cad_generation, simulation_runner as sr
    from app.sizing_sweep_runner import run_sizing_sweep

    pkg, gmsh, repair, deck, solver = marginal_mesh
    if "patch" in outcome or "solvable" in outcome:
        monkeypatch.setattr(sr, "_solver_points", lambda _gmsh: {
            "nonpositive_element_count": int(outcome == "unresolved_patch"), "min_det_ratio": 0.1})
    if outcome == "inverted":
        gmsh.model.mesh.getElementQualities.return_value = [-0.01]
    if outcome == "positive":
        from itertools import cycle

        gmsh.model.mesh.getElementQualities.side_effect = cycle([[-0.01], [0.25]])
        # Binding is tested on real STEP meshes; this fixture has no surface sets.
        monkeypatch.setattr(sr, "_build_nsets", lambda *a, **kw: {"fixed": [1], "force": [2]})
        monkeypatch.setattr(sr, "_extract_metrics", lambda path: {})
    monkeypatch.setattr(project_io, "get_project", lambda settings, pid: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda settings, pid, f: pkg)
    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", lambda *a, **kw: {
        "topo": {"entities": [{"type": "solid", "volume": 100}]},
        "step_bytes": b"", "feature_graph": {},
    })
    monkeypatch.setattr(cad_generation, "_write_cad_artifacts", lambda **kw: None)
    if study == "sweep":
        report = run_sizing_sweep(None, "p", feature_id="f_wall", parameter_name="thickness",
                                  values=[2, 3], density=2700)
    else:
        report = run_doe_sizing_study(None, "p", density=2700, parameters=[
            {"featureId": feature, "parameterName": "thickness", "values": [2, 3]}
            for feature in ("f_wall", "f_rib")
        ])
    assert report["status"] == "ok" and report["variants"]
    for variant in report["variants"]:
        if outcome in ("unresolved_patch", "unrepaired_but_solvable"):
            patch = variant["mesh_accuracy"]["local_tet_patch"]
            assert patch["detected_ids"] == [42] and patch["status"] == "unresolved"
        else:
            q = variant["mesh_accuracy"]["jacobian"]
            assert q["curvature_retry"]["status"] == outcome
            assert q["min_scaled_jacobian"] == (0.25 if outcome == "positive" else -0.01)
            repair.assert_not_called()
        if outcome in ("positive", "unrepaired_but_solvable"):
            assert variant["solver_executed"] and variant["solve_status"] == "success"
        else:
            assert variant["status"] == "error" and not variant["solver_executed"]
    if outcome in ("positive", "unrepaired_but_solvable"):
        assert solver.call_count == len(report["variants"])
        return
    assert report["recommended"] is None
    if outcome == "unresolved_patch":
        assert repair.call_count == len(report["variants"])
    gmsh.write.assert_not_called()
    deck.assert_not_called()
    solver.assert_not_called()


def _fake_evaluator(expected: dict[tuple[float, float], dict[str, float]]) -> Any:
    def evaluate(point: dict[str, float]) -> dict[str, Any]:
        key = (point["f_wall#thickness"], point["f_rib#thickness"])
        metrics = expected.get(key, {"mass": 10.0, "max_von_mises_stress": 100.0})
        return {
            "value": f"wall={point['f_wall#thickness']},rib={point['f_rib#thickness']}",
            "parameters": dict(point),
            "metrics": dict(metrics),
            "solver_executed": True,
            "error": None,
        }
    return evaluate


def _make_minimal_pkg(path: Path) -> None:
    import zipfile
    feature_graph = {
        "features": [
            {
                "id": "f_wall",
                "parameters": {
                    "thickness": {"current_value": 2.5, "min_value": 1.0, "max_value": 10.0, "cad_parameter_name": "WALL_THICKNESS"}
                },
            },
            {
                "id": "f_rib",
                "parameters": {
                    "thickness": {"current_value": 1.5, "min_value": 0.5, "max_value": 5.0, "cad_parameter_name": "RIB_THICKNESS"}
                },
            },
        ]
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("graph/feature_graph.json", json.dumps(feature_graph))


def test_doe_ranks_2_parameter_full_factorial(monkeypatch, tmp_path: Path) -> None:
    pkg = tmp_path / "proj.aieng"
    _make_minimal_pkg(pkg)
    monkeypatch.setattr(project_io, "get_project", lambda settings, pid: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda settings, pid, f: pkg)

    expected = {
        (2.0, 1.0): {"mass": 8.0, "max_von_mises_stress": 210.0},  # infeasible
        (2.0, 2.0): {"mass": 9.0, "max_von_mises_stress": 180.0},  # feasible
        (3.0, 1.0): {"mass": 10.0, "max_von_mises_stress": 150.0},  # feasible
        (3.0, 2.0): {"mass": 12.0, "max_von_mises_stress": 120.0},  # feasible
    }

    report = run_doe_sizing_study(
        None,
        "proj1",
        parameters=[
            {"featureId": "f_wall", "parameterName": "thickness", "values": [2.0, 3.0]},
            {"featureId": "f_rib", "parameterName": "thickness", "values": [1.0, 2.0]},
        ],
        method="full_factorial",
        objective="min_mass",
        stress_limit=200.0,
        evaluate_design_point=_fake_evaluator(expected),
    )

    assert report["status"] == "ok"
    assert report["method"] == "full_factorial"
    assert report["design_points_count"] == 4
    feasible = [v for v in report["variants"] if v["status"] == "feasible"]
    assert len(feasible) == 3
    # Best feasible is the lightest feasible point.
    assert report["recommended"]["parameters"]["f_wall#thickness"] == 2.0
    assert report["recommended"]["parameters"]["f_rib#thickness"] == 2.0


def test_doe_rejects_single_parameter() -> None:
    report = run_doe_sizing_study(
        None,
        "proj1",
        parameters=[{"featureId": "f_wall", "parameterName": "thickness", "values": [2.0, 3.0]}],
    )
    assert report["status"] == "error"
    assert report["code"] == "bad_input"


_ACCESS = {"tool_diameter_mm": 4, "directions": [[0, 0, 2]]}


@pytest.mark.parametrize("tool", ["opt.sizing_sweep", "opt.doe_sizing_study"])
def test_cnc_screen_gates_registered_sizing_tools(tool, monkeypatch, tmp_path: Path) -> None:
    import zipfile

    from app import cad_generation, cnc_access, runtime, simulation_runner
    from app.app_factory import create_app
    from app.config import Settings

    monkeypatch.chdir(tmp_path)
    create_app(Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path / "workspace",
        data_root=tmp_path / "data", aieng_root=Path(__file__).resolve().parents[3] / "aieng",
        sample_step=tmp_path / "sample.step",
    ))
    schema = next(t["input_schema"] for t in runtime.list_tools_for_mcp() if t["name"] == tool)
    assert schema["properties"]["verify_convergence"]["default"] is False
    assert set(schema["properties"]["cnc_access"]["required"]) == {"tool_diameter_mm", "directions"}

    pkg = tmp_path / "proj.aieng"
    _make_minimal_pkg(pkg)
    with zipfile.ZipFile(pkg, "a") as zf:
        zf.writestr("geometry/source.py", "WALL_THICKNESS = 2.5\nRIB_THICKNESS = 1.5\n")
        zf.writestr("geometry/model.stl", b"baseline")
    monkeypatch.setattr(project_io, "get_project", lambda *args: {"aieng_file": str(pkg)})
    monkeypatch.setattr(project_io, "resolve_project_path", lambda *args: pkg)
    solved, applied, screened = [], [], []

    def build(settings, source, **kwargs):
        wall = float(source.splitlines()[0].split("=")[1])
        return {"topo": {"entities": [{"type": "solid", "volume": wall}]},
                "stl_bytes": str(wall).encode() if wall != 2 else None,
                "step_bytes": b"", "feature_graph": {}}

    def screen(stl, config):
        wall = float(stl)
        screened.append((wall, config))
        status = {1: "blocked", 3: "unknown", 5: "clear", 6: "clear"}.get(wall, "blocked")
        return {"status": status, "reason": "sample", "limitations": ["sampled"], "evidence": {"wall": wall}}

    def solve(pkg, **kwargs):
        wall = screened[-1][0]
        solved.append(wall)
        return {"solver_executed": True, "metrics": {"max_von_mises_stress": 3000 / wall**2},
                "mesh_accuracy": {"band": "reliable"}}

    def apply(settings, pid, feature, parameter, value, **kwargs):
        applied.append(value)
        return {"status": "ok"}

    monkeypatch.setattr(cad_generation, "_execute_build123d_cached", build)
    monkeypatch.setattr(cad_generation, "_write_cad_artifacts", lambda **kwargs: None)
    monkeypatch.setattr(cad_generation, "edit_build123d_parameter", apply)
    monkeypatch.setattr(cnc_access, "screen_cnc_access", screen)
    monkeypatch.setattr(simulation_runner, "solve_package_static", solve)
    sweep = tool == "opt.sizing_sweep"
    wall = {"featureId": "f_wall", "parameterName": "thickness", "values": [1, 2, 3]}
    rib = {"featureId": "f_rib", "parameterName": "thickness", "values": [1]}
    args = (dict(wall, refine_boundary=True, apply_winner=True) if sweep else {"parameters": [wall, rib]})
    args.update(project_id="proj1", stress_limit=100)
    assert runtime.invoke_tool(tool, dict(args, verify_convergence=True, stress_limit=None))["code"] == "bad_input"
    assert runtime.invoke_tool(tool, dict(args, cnc_access={}))["code"] == "bad_input"
    assert not solved and not screened

    args["cnc_access"] = _ACCESS
    rejected = runtime.invoke_tool(tool, args)
    assert rejected["recommended"] is None and not rejected["safe_to_apply"]
    assert not solved and not applied
    assert screened == [(1, _ACCESS), (3, _ACCESS)]
    assert [v["cnc_access"]["status"] for v in rejected["variants"]] == ["blocked", "unknown", "unknown"]
    assert all(not v["solver_executed"] for v in rejected["variants"])

    wall["values"].extend([5, 6])
    report = runtime.invoke_tool(tool, args)
    assert solved == [5, 6]
    assert report["recommended"]["cnc_access"]["status"] == "clear"
    assert report["recommended"]["cnc_access"]["evidence"] == {"wall": 6}
    if sweep:
        refined = next(v for v in report["variants"] if v.get("origin") == "boundary_refinement")
        assert refined["cnc_access"]["status"] == "blocked" and not refined["solver_executed"]
        assert applied == [6]


def test_screen_cannot_be_bypassed_by_injected_evaluation() -> None:
    from app.sizing_sweep_runner import run_sizing_sweep

    def unexpected(*args):
        pytest.fail("screen bypassed")

    sweep = run_sizing_sweep(None, "proj", feature_id="f", parameter_name="t", values=[1],
                             cnc_access=_ACCESS, evaluate_value=unexpected)
    doe = run_doe_sizing_study(None, "proj", parameters=[{}, {}], cnc_access=_ACCESS,
                               evaluate_design_point=unexpected)
    for result in (sweep, doe):
        assert result["code"] == "bad_input" and "cnc_access" in result["message"]


def test_a_stress_peak_beside_a_fold_is_named_for_the_solve_and_the_variant() -> None:
    from app.simulation_runner import _folded_warning
    from app.sizing_sweep_runner import folded_peak_warnings

    frd = Path(__file__).resolve().parents[3] / "aieng/tests/fixtures/frd_ccx_2_23/static.frd"
    jacobian = {"inverted_element_count": 1, "solver_points": {"folded_locations_mm": [[1e4, 0.0, 0.0]]}}
    assert "away from the stress peak" in _folded_warning(frd, jacobian, 2.0)[0]
    assert folded_peak_warnings([{"value": 6, "mesh_accuracy": {"jacobian": jacobian}}]) == []

    # Large enough that the same fold counts as beside the peak.
    assert "do not rely on that stress" in _folded_warning(frd, jacobian, 2e4)[0]
    assert "stress peak of 6 " in folded_peak_warnings([{"value": 6, "mesh_accuracy": {"jacobian": jacobian}}])[0]
    assert _folded_warning(frd, {"inverted_element_count": 0}, 2.0) == []
