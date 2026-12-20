import zipfile
from unittest.mock import Mock

import pytest

from app import simulation_runner as sr


@pytest.mark.parametrize("order", [True, False, 0, 3, 1.0, "2", []])
def test_invalid_order_rejected_before_meshing(tmp_path, monkeypatch, order):
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: pytest.fail("invalid order"))
    result = sr.solve_package_static(tmp_path / "unused.aieng", element_order=order)
    assert not result["solver_executed"] and "element_order" in result["error"]


@pytest.mark.parametrize("order, types, counts, status", [
    (1, ["C3D4"], (None, 1), "success"),
    (1, ["C3D4"], (None, 10), "solver_error"),
    (2, ["C3D10"], (None, 90000), "success"),
    (1, ["C3D4"] * 2, (None, 1), "mesh_budget"),
    (2, ["C3D10"], (1, 90000), "insufficient_refinement"),
    (1, ["C3D10"], None, "solve_error"),
    (2, ["C3D4"], None, "solve_error"),
    (2, ["C3D10", "C3D4"], None, "solve_error"),
])
def test_static_order(tmp_path, monkeypatch, order, types, counts, status):
    pkg = tmp_path / "fixture.aieng"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("simulation/setup.yaml", "mesh: {target_size_mm: 3}")
        archive.writestr("geometry/generated.step", b"fixture")
    monkeypatch.setattr(sr, "check_simulation_tools", lambda: {"ready": True})
    monkeypatch.setattr(sr, "normalize_cae_bindings", lambda path: None)
    monkeypatch.setattr(sr, "validate_cae_topology_references", lambda path: {"valid": True})
    mesh = tmp_path / "mesh.inp"
    mesh.write_text(
        "*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n"
        "5,.5,0,0\n6,.5,.5,0\n7,0,.5,0\n8,0,0,.5\n9,.5,0,.5\n10,0,.5,.5\n"
        + "".join(f"*ELEMENT,TYPE={kind}\n{i},1,2,3,4"
                  + (",5,6,7,8,9,10" if kind == "C3D10" else "") + "\n"
                  for i, kind in enumerate(types, 1))
    )
    mesher = Mock(return_value=mesh)
    monkeypatch.setattr(sr, "_mesh_with_gmsh", mesher)
    monkeypatch.setattr(sr, "_build_core_solver_deck_from_mesh", Mock(return_value=("deck", 1, 1, [])))
    solver = Mock(return_value=(0, "", tmp_path / "unused.frd", None))
    monkeypatch.setattr(sr, "_run_calculix_with_crash_retry", solver)
    monkeypatch.setattr(sr, "_extract_metrics", lambda path: {})

    once = Mock(return_value=(1, "", None))
    monkeypatch.setattr(sr, "_run_calculix", once)
    result = sr.solve_package_static(pkg, element_order=order, refinement_counts=counts,
                                     allow_crash_retry=status != "solver_error")
    if status == "solver_error":
        once.assert_called_once()
    assert mesher.call_args.kwargs.get("element_order", sr.DEFAULT_ELEMENT_ORDER) == order
    assert result["status"] == status, result
    if status == "success":
        solver.assert_called_once()
        assert result["element_order"] == order and type(result["element_order"]) is int
    else:
        solver.assert_not_called()
        assert not result["solver_executed"]
        if status == "solve_error":
            assert "C3D" in result["error"]
