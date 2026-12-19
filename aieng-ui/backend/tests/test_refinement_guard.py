import zipfile
from unittest.mock import Mock

import pytest

from app import simulation_runner as sr


@pytest.mark.parametrize("count, expected", [
    (2196, "insufficient_refinement"),
    (2197, "success"),  # (2197 / 1000) ** (1/3) = 1.3, exactly at both limits
    (2198, "mesh_budget"),
    (1, "success"),  # unguarded solve
])
def test_refinement_guard(tmp_path, monkeypatch, count, expected):
    pkg = tmp_path / "test.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("simulation/setup.yaml", "mesh: {target_size_mm: 3.5}")
        archive.writestr("geometry/model.step", b"fixture")
    monkeypatch.setattr(sr, "normalize_cae_bindings", lambda path: None)
    monkeypatch.setattr(sr, "validate_cae_topology_references", lambda path: {"valid": True})
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})

    def mesh(step, work, size, *, sizing_patch, solve_mesh):
        sizing_patch.report.update(status="repaired")
        sizing_patch.original_max_node = 4
        path = work / "mesh.inp"
        path.write_text(
            "*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n*ELEMENT,TYPE=C3D4\n"
            + "".join(f"{i},1,2,3,4\n" for i in range(1, count + 1))
        )
        return path

    monkeypatch.setattr(sr, "_mesh_with_gmsh", mesh)
    monkeypatch.setattr(sr, "_build_core_solver_deck_from_mesh", Mock(return_value=("deck", 1, 1, [])))
    solver = Mock(return_value=(0, "", tmp_path / "unused.frd", None))
    monkeypatch.setattr(sr, "_run_calculix_with_crash_retry", solver)
    monkeypatch.setattr(sr, "_extract_metrics", lambda path: {})

    options = {} if count == 1 else {"refinement_counts": (1000, 2197), "mesh_size_mm": 1.5}
    result = sr.solve_package_static(pkg, repair_marginal_tets=True, **options)
    assert result["status"] == expected, result
    assert result["element_count"] == count
    assert result["mesh_accuracy"]["local_tet_patch"]["status"] == "repaired"
    if expected == "success":
        solver.assert_called_once()
        assert result["solver_executed"]
        assert result["mesh_size_mm"] == options.get("mesh_size_mm", 3.5)
    else:
        solver.assert_not_called()
        assert not result["solver_executed"]
        assert result["metrics"] == {} and result["error"]
