"""A solve that does not fit in memory is refused before it slows the computer down."""
from __future__ import annotations



import pytest

from app import solver_memory



def _deck(nodes: int) -> bytes:
    return b"*NODE\n" + b"1,0,0,0\n" * nodes + b"*NODE PRINT, NSET=ALL\nU\n*NODE FILE\nU\n"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(solver_memory, "_uses_pardiso", False)


# Peak memory of real solves, GB: CalculiX 2.24 with PARDISO, then 2.23 with SPOOLES.
@pytest.mark.parametrize("pardiso, nodes, measured", [
    (True, 92361, 3.85), (True, 109623, 6.48), (True, 236958, 10.86), (False, 38787, 0.52), (False, 92361, 1.82)])
def test_estimate_is_on_the_lower_side_of_measured_solves(monkeypatch, pardiso, nodes, measured) -> None:
    monkeypatch.setattr(solver_memory, "_uses_pardiso", pardiso)
    assert 0.65 * measured < solver_memory.estimated_gb(nodes) < 1.05 * measured


def test_only_a_large_solve_that_does_not_fit_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(solver_memory, "available_gb", lambda: 1.0)
    solver_memory.require_memory(_deck(90_000))  # small enough to always run
    with pytest.raises(solver_memory.SolverMemoryError, match=r"400,000 nodes.* 12 GB.* 1 GB is free.*times larger"):
        solver_memory.require_memory(_deck(400_000))
    for free in (13.0, None):  # enough, or not known on this system
        monkeypatch.setattr(solver_memory, "available_gb", lambda: free)
        solver_memory.require_memory(_deck(400_000))


def test_a_pardiso_log_raises_the_estimate() -> None:
    before = solver_memory.estimated_gb(400_000)
    solver_memory.note_solver("Factoring the system of equations using the symmetric pardiso solver")
    assert solver_memory.estimated_gb(400_000) > 1.5 * before


def test_free_memory_is_read_on_this_computer() -> None:
    free = solver_memory.available_gb()
    assert free is None or 0 < free < 100_000
