import pytest

cq = pytest.importorskip("cadquery")
pytest.importorskip("gmsh")

from aieng.assembly.step_contact_solve import FaceMotion, planar_faces, solve_step_contact
from aieng.nafems_verification import _find_ccx


@pytest.fixture
def assembly(tmp_path):
    path = tmp_path / "pair.step"
    parts = [cq.Solid.makeBox(4, 4, 2, cq.Vector(0, 0, z)) for z in (0, 2.04)]
    cq.Compound.makeCompound(parts).exportStep(str(path))
    return dict(path=path, materials={1: (1000, 0), 2: (2000, 0)},
                max_gap_mm=.2, mesh_mm=1, penalty_n_mm3=200000,
                motions=[FaceMotion(1, (0, 0, -1), (2, 2, 0), (0, 0, 0)),
                         FaceMotion(2, (0, 0, 1), (2, 2, 4.04), (0, 0, -.06))])


@pytest.mark.skipif(not _find_ccx(), reason="requires CalculiX")
@pytest.mark.parametrize("travel", [.01, .06])
def test_solve(assembly, travel):
    assert len(planar_faces(assembly["path"])) == 12
    assembly["motions"][1] = FaceMotion(2, (0, 0, 1), (0, 0, 4.04), (0, 0, -travel))
    report = solve_step_contact(**assembly)
    pair, = report["pairs"]
    assert report["load_fraction"] == 1
    assert report["max_u_mm"] == pytest.approx(travel)
    # Series compliance of two elastic bars and the penalty layer.
    pressure = max(0, travel-.04)/(2/1000+2/2000+1/200000)
    for reaction, sign in zip(report["part_reactions_N"], (1, -1)):
        assert reaction[2] == pytest.approx(sign*16*pressure, rel=.05, abs=1e-5)
    assert pair["engaged"] == (travel > .04)
    assert pair["peak_pressure_MPa"] == pytest.approx(pressure, rel=.05)
    gap = -pressure/200000 if pressure else .04-travel
    assert pair["mean_plane_gap_mm"] == pytest.approx(gap, rel=.05)


def test_invalid_inputs(assembly):
    with pytest.raises(ValueError, match="materials"):
        solve_step_contact(**(assembly | dict(materials={})))
    with pytest.raises(ValueError, match="No planar"):
        solve_step_contact(**(assembly | dict(max_gap_mm=.01)))
    assembly["motions"].pop()
    with pytest.raises(ValueError, match="No restraints"):
        solve_step_contact(**assembly)
    assembly["motions"].append(FaceMotion(1, (0, 0, -1), (0, 0, 0), (0, 0, 1)))
    with pytest.raises(ValueError, match="Conflicting"):
        solve_step_contact(**assembly)
    assembly["motions"][1] = FaceMotion(2, (0, 0, 1), (0, 0, 4), (0, 0, 1))
    with pytest.raises(ValueError, match="one planar"):
        solve_step_contact(**assembly)


@pytest.mark.skipif(not _find_ccx(), reason="requires CalculiX")
def test_truncated_load(assembly, monkeypatch):
    from aieng.assembly import step_contact_solve as solver

    run = solver._run_ccx

    def truncate(cmd, folder, job):
        result = run(cmd, folder, job)
        sta = folder / f"{job}.sta"
        sta.write_text(sta.read_text().rstrip().rsplit("\n", 1)[0])
        return result

    monkeypatch.setattr(solver, "_run_ccx", truncate)
    with pytest.raises(ValueError, match="Incomplete load step"):
        solve_step_contact(**assembly)


def test_invalid_joints(assembly):
    with pytest.raises(ValueError, match="unique planar"):
        solve_step_contact(**assembly, bonded_pairs=[[1, 2], [2, 1]])
    with pytest.raises(ValueError, match="unique planar"):
        solve_step_contact(**assembly, bonded_pairs=[[1, 3]])
    with pytest.raises(ValueError, match="start seated"):
        solve_step_contact(**assembly, bolt_preload={"part": 1, "shrink_strain": .001})
    assembly["motions"].append(FaceMotion(1, (0, 0, 1), (0, 0, 2), (0, None, None)))
    with pytest.raises(ValueError, match="dependent bond"):
        solve_step_contact(**assembly, bonded_pairs=[[1, 2]])
