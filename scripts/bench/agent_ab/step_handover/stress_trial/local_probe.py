"""With aieng311 and AIENG_CCX_CMD set, run --mesh then --solve in empty temp.

Local sensitivity only. Embedded mid-plane probes sample the same material
points; their positional errors do not bound FE or stress recovery errors.
"""
import json
import math
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import run
import gmsh
from aieng.simulation.field_derivation import stress_tensor_from_frd, von_mises
from aieng.simulation.frd_result_extractor import parse_frd_steps

OUTER = 2.45
LOCAL = (1.0, 0.65)
RADIUS = 3.5


def refine(center, size):
    """Cover the peak cluster through the entire 6 mm stock, including both skins."""
    x, y = center
    mesh = gmsh.model.mesh
    # Frontal meshing missed the embedded points in the sharp-notch preflight.
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    field = mesh.field
    box = field.add("Box")
    for key, value in dict(XMin=x-RADIUS, XMax=x+RADIUS, YMin=y-RADIUS, YMax=y+RADIUS,
                           ZMin=-1, ZMax=7, VIn=size, VOut=OUTER, Thickness=3).items():
        field.setNumber(box, key, value)
    field.setAsBackgroundMesh(box)
    # Both cuts open toward +Y; probe into the ligament along -Y.
    points = [gmsh.model.occ.addPoint(x, y-d, 3) for d in (1, 2, 3)]
    gmsh.model.occ.synchronize()
    (_, volume), = gmsh.model.getEntities(3)
    mesh.embed(0, points, 3, volume)


def measure(deck, center):
    nodes, tets, sets = run.parse_mesh(deck)
    assert 0 < len(tets) < 30000 and all(kind == "C3D10" for _, kind, _ in tets)
    x, y = center
    local = sum(abs(a-x) <= RADIUS and abs(b-y) <= RADIUS for a, b, _ in nodes.values())
    samples = []
    for d in (1, 2, 3):
        target = [x, y-d, 3]
        node = min(nodes, key=lambda i: math.dist(nodes[i], target))
        error = math.dist(nodes[node], target)
        assert error < 1e-6 and any(node in ids[:4] for _, _, ids in tets)
        samples.append(dict(target_mm=target, node=node, error_mm=error))
    return dict(c3d10=len(tets), nodes=len(nodes), box_nodes=local, samples=samples), nodes, sets


def probe(path, package, center, size, solve, launches):
    sim = run.sim
    generate = gmsh.model.mesh.generate
    launch = sim._run_calculix
    row = dict(local_target_mm=size)
    configured = False

    def generate_local(dim):
        nonlocal configured
        if not configured:
            refine(center, size)
            configured = True
        return generate(dim)

    def checked_launch(inp, *args, **kwargs):
        assert configured and len(launches) < 4 and "launch" not in row
        deck = inp.read_text()
        data, nodes, sets = measure(deck, center)
        assert "69000, 0.33" in deck and "BASE, 1, 3, 0.0" in deck
        assert sets["BASE"] and all(abs(nodes[i][0]) < 1e-6 for i in sets["BASE"])
        total = 0
        for line in deck.split("*CLOAD")[1].split("*")[0].strip().splitlines():
            node, dof, force = line.split(",")
            assert int(dof) == 1 and math.isclose(nodes[int(node)][0], 48)
            total += float(force)
        assert math.isclose(total, 1320, abs_tol=0.001)
        launches.append(size)
        row.update(data, launch=len(launches), force_x_N=total)
        result = launch(inp, *args, **kwargs)
        code, _, frd = result
        row["exit_code"] = code
        if not code and frd:
            fields = parse_frd_steps(frd)
            block, = fields.get("STRESS", []) + fields.get("S", [])
            for sample in row["samples"]:
                tensor = stress_tensor_from_frd(block["components"], block["node_data"][sample["node"]])
                sample["vm_mpa"] = von_mises(tensor)
        return result

    with patch.object(gmsh.model.mesh, "generate", generate_local):
        if not solve:
            with TemporaryDirectory() as work:
                quality = {}
                mesh = sim._mesh_with_gmsh(path, Path(work), OUTER, quality_out=quality)
                assert configured and quality["min_scaled_jacobian"] > 0
                row.update(measure(mesh.read_text(), center)[0], min_sj=quality["min_scaled_jacobian"])
        else:
            with patch.object(sim, "_run_calculix", checked_launch):
                result = sim.solve_package_static(package, mesh_size_mm=OUTER, element_order=2,
                                                  inspect_stress_peak=True, allow_crash_retry=False)
            row.update(status=result["status"], peak_mpa=result["metrics"].get(run.METRIC),
                       peak=result.get("stress_peak"), warning_count=len(result["warnings"]))
    return row


def main():
    output = Path("local.json")
    if not __debug__ or sys.argv[1:] not in (["--mesh"], ["--solve"]) or output.exists():
        raise SystemExit("Use --mesh or --solve in an empty directory with assertions enabled")
    archive = json.loads(Path(__file__).with_name("thick.json").read_text(encoding="utf-8"))
    solve = sys.argv[1] == "--solve"
    launches = []
    report = dict(outer_target_mm=OUTER, box_half_width_mm=RADIUS, cases={})
    with TemporaryDirectory() as tmp:
        settings = SimpleNamespace(projects_root=Path(tmp))
        for cut in ("sharp", "round"):
            prior = archive[cut]
            assert prior["stress_diagnosis"]["withhold_reinforcement"] is True
            peaks = [s["stress_peak"]["location_mm"] for s in prior["solves"]]
            center = [median(p[i] for p in peaks) for i in (0, 1)]
            assert all(math.dist(center, p[:2]) < RADIUS for p in peaks)
            _, path, package = run.prepare(settings, cut, 6, 1320)
            rows = [probe(path, package, center, size, solve, launches) for size in LOCAL]
            report["cases"][cut] = dict(center_xy_mm=center, withhold_reinforcement=True, grids=rows)
            if not solve:
                print(cut, rows)
                assert rows[1]["box_nodes"] > rows[0]["box_nodes"]
    if solve:
        with output.open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, allow_nan=False)
            out.write("\n")


if __name__ == "__main__":
    main()
