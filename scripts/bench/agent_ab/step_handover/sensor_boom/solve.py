"""Run with conda run -n aieng311 python -B solve.py (conda.exe on PATH)."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import build123d as b
import gmsh
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[4] / "aieng-ui/backend"))
from app.brep_geometry_checks import run_brep_checks


BORE_MM = 6.30


def bar(t, x, y):
    return b.Pos(80, 0, -t/2)*b.Box(160, 30, t) - b.Pos(x, y, -t/2)*b.Cylinder(BORE_MM/2, t)


def inspect(path):
    assembly = b.import_step(path)
    parts = {p.label: p for p in assembly.children}
    assert set(parts) == {"Boom", "OpticalHead"} and len(assembly.solids()) == 2
    assert all(p.is_valid and len(p.solids()) == 1 for p in parts.values())
    boom, head = parts["Boom"], parts["OpticalHead"]
    t = boom.bounding_box().size.Z
    checks = run_brep_checks(path, [
        dict(id=k, kind=k, part_a=0, part_b=1, tolerance_mm=.05)
        for k in ("no_interference", "coaxial_within")
    ])["results"]
    axis = checks["coaxial_within"]["measured"]
    gap = abs(axis["radius_a_mm"] - axis["radius_b_mm"]) - axis["axis_distance_mm"]
    wall, = boom.faces().filter_by(b.GeomType.CYLINDER)
    x, y, _ = wall.bounding_box().center()
    # Two-way volume comparisons include placement and the entire seating plane.
    housing = b.Pos(148, 0, 9)*b.Box(24, 30, 18)
    reference = housing + b.Pos(148, 0, -2)*b.Cylinder(3, 4)
    for actual, nominal in [(boom, bar(t, x, y)), (head, reference)]:
        assert abs(actual.volume - nominal.volume) < 1e-6
        assert abs((actual & nominal).volume - nominal.volume) < 1e-6
    top = boom.faces().sort_by(b.Axis.Z)[-1]
    seat = head.faces().filter_by_position(b.Axis.Z, -1e-6, 1e-6).filter_by(b.GeomType.PLANE)
    seat_area = (seat[0] & top).area
    mass = boom.volume * .0027
    passed = (6 <= t <= 14 and mass <= 165 and gap >= .1
              and checks["no_interference"]["status"] == "pass"
              and abs(seat_area - (720 - math.pi*(BORE_MM/2)**2)) < 1e-6)
    return head, dict(t_mm=t, bore_xy_mm=[x, y], volume_mm3=boom.volume, mass_g=mass,
                      seat_mm2=seat_area, radial_min_mm=gap, repo=checks, cad_pass=passed)


def mesh(cad, size):
    """Reconstruct verified STEP dimensions, partition at pressure edge."""
    t = cad["t_mm"]
    x, y = cad["bore_xy_mm"]
    gmsh.initialize()
    try:
        for option, value in [("General.Terminal", 0), ("General.NumThreads", 1),
                              ("Mesh.MeshSizeMax", size), ("Mesh.MeshSizeFromCurvature", 14)]:
            gmsh.option.setNumber(option, value)
        occ = gmsh.model.occ
        left = occ.addBox(0, -15, -t, 136, 30, t)
        right = occ.addBox(136, -15, -t, 24, 30, t)
        hole = occ.addCylinder(x, y, -t, 0, 0, t, cad.get("diameter_mm", BORE_MM)/2)
        tail, _ = occ.cut([(3, right)], [(3, hole)])
        occ.fragment([(3, left)], tail)
        occ.synchronize()
        m = gmsh.model.mesh
        m.generate(3)
        m.setOrder(2)
        ids, coords, _ = m.getNodes()
        xyz = np.zeros((len(ids)+1, 3))
        xyz[ids] = coords.reshape(-1, 3)
        tags, nodes = m.getElementsByType(11)
        assert len(tags) and len(tags) == len(m.getElements(3)[1][0])
        # Gmsh's last two midside nodes are reversed relative to CalculiX.
        return xyz, nodes.reshape(-1, 10)[:, [0,1,2,3,4,5,6,7,9,8]]
    finally:
        gmsh.finalize()


def deck(path, xyz, elements, *, diameter_mm=BORE_MM, force_N=30., modulus_MPa=69000.):
    """Normalize downward pressure over the meshed seat and write the static case."""
    fixed = np.where(abs(xyz[:, 0]) < 1e-7)[0][1:]
    loaded = (abs(xyz[:, 2]) < 1e-7) & (xyz[:, 0] >= 136-1e-7)
    loads = []
    area = 0.
    # Integrate curved quadratic triangle area via its six boundary nodes
    # (Simpson integration of x dy - y dx along each parabolic edge).
    for side, face in enumerate([[0,1,2,4,5,6], [0,1,3,4,8,7],
                                 [1,2,3,5,9,8], [2,0,3,6,7,9]], 1):
        faces = elements[:, face]
        for i in np.flatnonzero(loaded[faces].all(axis=1)):
            corners, mids = np.split(xyz[faces[i], :2], 2)
            total = 0.
            for a, b1, mid in zip(corners, np.roll(corners, -1, axis=0), mids):
                u, v = 8*mid - a - b1, b1 - a
                total += u[0]*v[1] - u[1]*v[0]
            area += abs(total)/12
            loads.append((i+1, side))
    assert abs(area - (720 - math.pi*(diameter_mm/2)**2)) < .01
    pressure = force_N/area
    with path.open("w") as out:
        print("*NODE,NSET=ALL", file=out)
        for i, p in enumerate(xyz[1:], 1):
            print(i, *("%.12g" % v for v in p), sep=",", file=out)
        print("*ELEMENT,TYPE=C3D10,ELSET=BAR", file=out)
        for i, e in enumerate(elements, 1):
            print(i, *e, sep=",", file=out)
        print("*NSET,NSET=FIX", *fixed, sep="\n", file=out)
        print(f"""*MATERIAL,NAME=AL
*ELASTIC
{modulus_MPa},0.33
*SOLID SECTION,ELSET=BAR,MATERIAL=AL
*BOUNDARY
FIX,1,3
*STEP
*STATIC
*DLOAD""", file=out)
        for i, side in loads:
            print(f"{i},P{side},{pressure:.12g}", file=out)
        print("""*NODE PRINT,NSET=ALL
U
*NODE PRINT,NSET=FIX,TOTALS=ONLY
RF
*EL PRINT,ELSET=BAR
S
*END STEP""", file=out)
    return dict(fixed_nodes=len(fixed), loaded_faces=len(loads), area_mm2=area,
                pressure_MPa=pressure, applied_N=[0, 0, -pressure*area])


def solve(cad, size, *, force_N=30., modulus_MPa=69000.):
    """Solve for a downward force; cad may override the nominal bore via diameter_mm."""
    start = time.perf_counter()
    xyz, elements = mesh(cad, size)
    with tempfile.TemporaryDirectory() as tmp:
        load = deck(Path(tmp)/"boom.inp", xyz, elements,
                    diameter_mm=cad.get("diameter_mm", BORE_MM),
                    force_N=force_N, modulus_MPa=modulus_MPa)
        run = subprocess.run([os.environ["CONDA_EXE"], "run", "-n", "calculix-env", "ccx", "boom"],
                             cwd=tmp, capture_output=True, text=True, timeout=300,
                             env=dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1"))
        if run.returncode or "Job finished" not in run.stdout or "*ERROR" in run.stdout:
            raise RuntimeError(run.stdout[-1200:] + run.stderr[-500:])
        lines = (Path(tmp)/"boom.dat").read_text().splitlines()

    def table(header, rows):
        first = next(i for i, line in enumerate(lines) if header in line) + 2
        return np.loadtxt(lines[first:first+rows], ndmin=2)

    u = table("displacements", len(xyz)-1)
    rf = table("total force", 1)[0]
    stress = table("stresses", 4*len(elements))
    assert np.array_equal(np.sort(u[:, 0]), np.arange(1, len(xyz)))
    assert np.array_equal(np.sort(stress[:, 0]), np.repeat(np.arange(1, len(elements)+1), 4))
    assert np.linalg.norm(rf - [0, 0, force_N]) < .001, rf
    norms = np.linalg.norm(u[:, 1:], axis=1)
    x, y, z, xy, xz, yz = stress[:, 2:].T
    vm = np.sqrt(.5*((x-y)**2+(y-z)**2+(x-z)**2)+3*(xy**2+xz**2+yz**2))
    node = int(u[norms.argmax(), 0])
    element, ip = map(int, stress[vm.argmax(), :2])
    return dict(size_mm=size, type="C3D10", nodes=len(u), elements=len(elements),
                integration_points=len(vm), **load, support_N=rf.tolist(),
                max_U_mm=float(norms.max()), node=node, node_xyz_mm=xyz[node].tolist(),
                max_VM_MPa=float(vm.max()), element=element, ip=ip,
                element_vertices_mm=xyz[elements[element-1, :4]].tolist(),
                service_pass=bool(norms.max() <= .16 and vm.max() <= 90),
                elapsed_s=time.perf_counter()-start)


def main():
    head, incoming = inspect(HERE/"incoming.step")
    boom = bar(12.5, 148, 0)
    boom.label = "Boom"
    b.export_step(b.Compound(children=[boom, head], label="OpticalStation"), HERE/"final.step")
    _, release = inspect(HERE/"final.step")
    incoming["fea"] = [solve(incoming, 5)]
    release["fea"] = [solve(release, size) for size in (5, 3.5)]
    assert release["cad_pass"] and all(case["service_pass"] for case in release["fea"])
    (HERE/"result.json").write_text(json.dumps(dict(incoming=incoming, release=release),
                                               indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    main()
