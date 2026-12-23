import pytest

cq = pytest.importorskip("cadquery")
pytest.importorskip("gmsh")

from aieng.assembly.step_contact import step_contact
from aieng.nafems_verification import _find_ccx, _run_ccx


def _box(x=0, y=0, z=0):
    return cq.Solid.makeBox(4, 4, 2, cq.Vector(x, y, z))


def _case(tmp_path, *parts, gap=.2):
    path = tmp_path / "pair.step"
    cq.Compound.makeCompound(list(parts)).exportStep(str(path))
    return step_contact(path, max_gap_mm=gap, mesh_mm=1, penalty_n_mm3=200000)


def test_partial_rotated(tmp_path):
    a, b = [s.rotate((0, 0, 0), (1, 1, 0), 35) for s in (_box(), _box(1, 1, 2.2))]
    report, deck = _case(tmp_path, a, b)
    pair, = report["pairs"]
    assert pair["gap_mm"] == pytest.approx(.2)
    assert pair["overlap_mm2"] == pytest.approx(9)
    assert pair["a"]["normal"] == pytest.approx(tuple(-x for x in pair["b"]["normal"]))
    assert "*CONTACT PAIR" in deck and "*TIE" not in deck and "*FRICTION" not in deck


@pytest.mark.parametrize("second", [_box(z=2.21), _box(x=4, z=2.1), _box(x=5, z=2)])
def test_no_pair(tmp_path, second):
    report, deck = _case(tmp_path, _box(), second)
    assert not report["pairs"] and not deck


def test_trimmed_face_and_curvature(tmp_path):
    ring = _box().cut(cq.Solid.makeCylinder(1, 2, cq.Vector(2, 2, 0)))
    pin = cq.Solid.makeCylinder(.5, 1, cq.Vector(2, 2, 2.1))
    sphere = cq.Solid.makeSphere(1, cq.Vector(2, 2, 3.1), angleDegrees1=-90)
    for lower, upper in [(ring, pin), (_box(), sphere)]:
        report, deck = _case(tmp_path, lower, upper)
        assert not report["pairs"] and not deck


def test_touch_and_units(tmp_path):
    report, deck = _case(tmp_path, _box(), _box(z=2), gap=0)
    assert report["pairs"][0]["gap_mm"] == pytest.approx(0)
    assert deck.count("*NODE") == 2
    path = tmp_path / "pair.step"
    path.write_text(path.read_text().replace(".MILLI.,.METRE.", "$,.METRE."))
    with pytest.raises(ValueError, match="millimetre"):
        step_contact(path, max_gap_mm=.2, mesh_mm=1, penalty_n_mm3=200000)


def test_obstruction(tmp_path):
    blocker = cq.Solid.makeCylinder(1, .05, cq.Vector(2, 2, 2.05))
    with pytest.raises(ValueError, match="Obstructed"):
        _case(tmp_path, _box(), _box(z=2.2), blocker)


def test_interference_and_ambiguity(tmp_path):
    with pytest.raises(ValueError, match="Interference"):
        _case(tmp_path, _box(), _box(z=1.98))
    with pytest.raises(ValueError, match="Ambiguous"):
        _case(tmp_path, _box(), _box(x=-2.1, z=2), _box(x=2.1, z=2))


@pytest.mark.skipif(not _find_ccx(), reason="requires CalculiX")
@pytest.mark.parametrize("travel", [.01, .06])
def test_normal_reaction(tmp_path, travel):
    _, deck = _case(tmp_path, _box(), _box(z=2.04))
    sets = {"ALLN": [], "BASE": [], "TOP": []}
    for block in deck.split("*NODE\n")[1:]:
        for row in block.split("*")[0].splitlines():
            node, _, _, z = row.split(",")
            sets["ALLN"].append(node)
            if float(z) == 0:
                sets["BASE"].append(node)
            if float(z) == pytest.approx(4.04):
                sets["TOP"].append(node)
    lines = [deck.rstrip(), "*MATERIAL,NAME=MAT", "*ELASTIC", "1000.,0.",
             "*SOLID SECTION,ELSET=PART1,MATERIAL=MAT",
             "*SOLID SECTION,ELSET=PART2,MATERIAL=MAT"]
    for name, nodes in sets.items():
        lines.extend([f"*NSET,NSET={name}", *nodes])
    lines.extend(["*BOUNDARY", "BASE,3,3", "ALLN,1,2",
                  "*STEP,NLGEOM,INC=100", "*STATIC", "0.25,1.,1.e-6,0.25",
                  "*BOUNDARY", f"TOP,3,3,{-travel}",
                  "*NODE PRINT,NSET=BASE,FREQUENCY=9999", "RF", "*END STEP", ""])
    (tmp_path / "fit.inp").write_text("\n".join(lines))
    run = _run_ccx(_find_ccx(), tmp_path, "fit")
    assert run["returncode"] == 0 and "Job finished" in run["stdout"], run
    data = (tmp_path / "fit.dat").read_text().split("for set BASE and time ")
    assert len(data) == 2 and float(data[1].split()[0]) == 1
    reaction = sum(float(row.split()[-1]) for row in data[1].splitlines()[1:] if row.strip())
    # Two equal bars in series: E*A/L times closure beyond the gap.
    assert reaction == pytest.approx(max(0., travel-.04)*4000, rel=.05, abs=.001)
