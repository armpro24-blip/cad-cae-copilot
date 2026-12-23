"""Screen square-neck bearing and solve contact selectively or audit all cases."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from time import perf_counter

import cadquery as cq
import numpy as np

HERE = Path(__file__).resolve().parent
GAPS = (0.08, 0.13, 0.25)
LOADS = (200, 600)


def assembly(g):
    plate = cq.Workplane("XY").box(80, 24, 4).translate((40, 0, 0))
    opening = cq.Workplane("XY").box(10+2*g, 12, 6).translate((50, 0, 0))
    neck = cq.Workplane("XY").box(10, 10, 5)
    head = cq.Workplane("XY", origin=(0, 0, 2.5)).circle(9).extrude(4)
    shank = cq.Workplane("XY", origin=(0, 0, -2.5)).circle(4).extrude(-16)
    model = cq.Assembly(name="Bearing")
    model.add(plate.cut(opening), name="Slotted_strip")
    model.add(neck.union(head).union(shank).translate((50, 0, 0)), name="Square_neck_bolt")
    path = HERE / f"bearing_{round(g*1000)}um.step"
    model.export(str(path))
    solids = cq.importers.importStep(str(path)).solids().vals()
    volumes = sorted(s.Volume() for s in solids)
    expected = [500 + np.pi*(81*4 + 16*16), 4*(80*24 - (10+2*g)*12)]
    if len(solids) != 2 or not np.allclose(volumes, expected) or solids[0].intersect(solids[1]).Volume() > 1e-6:
        raise ValueError("Invalid STEP solid count, volume or interference")


def deck(g, force, h, contact):
    # Structured full strip; align cell boundaries with the slot corners.
    dy_mm = 1 if contact else h  # resolve both neck edges at y = +/-5
    nx, ny, nz = 80//h, 24//dy_mm, 4//h
    a, b = 44//h, 54//h
    xs = np.interp(np.arange(nx+1), [0, a, b, nx], [0, 45-g, 55+g, 80])
    lines = ["*NODE"]
    nodes = {}
    sets = {s: [] for s in ("CLAMP", "END", "WALL", "BOLT")}
    loads = []
    for i, x in enumerate(xs):
        for j in range(ny+1):
            y = j*dy_mm - 12
            if a < i < b and abs(y) < 6:
                continue
            for k in range(nz+1):
                n = len(nodes)+1
                nodes[i, j, k] = n
                lines.append(f"{n},{x:.9f},{y},{k*h-2}")
                if i == 0:
                    sets["CLAMP"].append(n)
                if i == a and abs(y) <= 6:
                    sets["WALL"].append(n)
                if i == nx:
                    sets["END"].append(n)
                    weight = (1 if 0 < j < ny else .5)*(1 if 0 < k < nz else .5)
                    loads.append(f"{n},1,{force*weight/(ny*nz):.10f}")

    corners = [(0,0), (1,0), (1,1), (0,1)]
    if contact:
        for z in (-2, 2):
            for dx, dy in corners:
                n = len(nodes)+len(sets["BOLT"])+1
                lines.append(f"{n},{45+10*dx},{10*dy-5},{z}")
                sets["BOLT"].append(n)
    lines.append("*ELEMENT,TYPE=C3D8,ELSET=STRIP")
    count = 0
    wall = []
    for i in range(nx):
        for j in range(ny):
            inside = 6 <= j*dy_mm < 18
            if a <= i < b and inside:
                continue
            for k in range(nz):
                count += 1
                ids = [nodes[i+dx,j+dy,k+dz] for dz in (0,1) for dx,dy in corners]
                lines.append(",".join(map(str, [count]+ids)))
                if i == a-1 and inside:
                    wall.append(f"{count},S4")
    lines += ["*MATERIAL,NAME=POLYMER", "*ELASTIC", "2000.,0.35",
              "*SOLID SECTION,ELSET=STRIP,MATERIAL=POLYMER"]
    for name, ids in sets.items():
        if ids:
            lines += [f"*NSET,NSET={name}", *map(str, ids)]
    lines += ["*BOUNDARY", "CLAMP,1,3"]
    if contact:
        count += 1
        lines += ["BOLT,1,3", "*ELEMENT,TYPE=C3D8,ELSET=NECK",
                  ",".join(map(str, [count]+sets["BOLT"])),
                  "*SOLID SECTION,ELSET=NECK,MATERIAL=POLYMER",
                  "*SURFACE,NAME=SLAVE", *wall, "*SURFACE,NAME=MASTER", "NECK,S6",
                  "*SURFACE INTERACTION,NAME=FIT", "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR",
                  "200000.", "*CONTACT PAIR,INTERACTION=FIT,TYPE=SURFACE TO SURFACE",
                  "SLAVE,MASTER", "*STEP,NLGEOM,INC=100", "*STATIC", "0.25,1.,1.e-6,0.25"]
    else:
        lines += ["*STEP", "*STATIC"]
    lines += ["*CLOAD", *loads]
    for name, ids in sets.items():
        if ids:
            lines += [f"*NODE PRINT,NSET={name},FREQUENCY=9999",
                      "U" if name in ("WALL", "END") else "RF"]
    return "\n".join(lines + ["*END STEP", ""]), count


def solve(g, force, h, contact):
    return solve_deck(force, contact, perf_counter(), deck(g, force, h, contact))


def solve_deck(force, contact, start, model):
    source, elements = model
    with tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "fit"
        job.with_suffix(".inp").write_text(source, encoding="ascii")
        result = subprocess.run([shutil.which("conda"), "run", "-n", "calculix-env", "ccx", "fit"],
                                cwd=tmp, capture_output=True, text=True, timeout=120,
                                env=dict(os.environ, OMP_NUM_THREADS="1"))
        log = result.stdout + result.stderr
        if result.returncode or "Job finished" not in log or "*ERROR" in log:
            raise RuntimeError(log[-2500:])
        data = job.with_suffix(".dat").read_text()
    fields = {}
    for line in data.splitlines():
        if " for set " in line:
            name, time = line.split(" for set ")[1].split(" and time ")
            if float(time) != 1:
                raise ValueError("Incomplete load")
            fields[name] = []
        elif line.split() and line.split()[0].isdigit():
            fields[name].append(float(line.split()[1]))
    clamp = -sum(fields["CLAMP"])
    bolt = -sum(fields["BOLT"]) if contact else 0
    residual = abs(force-clamp-bolt)/force
    values = dict(elements=elements, seconds=round(perf_counter()-start, 3),
                  clamp_N=round(clamp, 5), bolt_N=round(bolt, 5), balance=round(residual, 8),
                  end_mm=round(float(np.mean(fields["END"])), 7), wall_mm=max(fields["WALL"]))
    if not (residual < .001 and bolt >= -.001 and values["end_mm"] > 0):
        raise ValueError(values)
    return values


def screen(g, force, unit):
    scale = force/LOADS[0]
    wall = unit["wall_mm"]*scale
    low, high = .95*.75*wall, 1.05*1.25*wall
    if high < g-.01:
        route = "simplified"
    elif low > g+.01:
        route = "bearing_expected"
    else:
        route = "inconclusive"
    return dict(gap_mm=g, load_N=force, free_wall_mm=round(wall, 7),
                wall_band_mm=[round(low, 7), round(high, 7)],
                free_end_mm=round(unit["end_mm"]*scale, 7), route=route)


def audit(case):
    g, force = case["gap_mm"], case["load_N"]
    medium = solve(g, force, 2, True)
    fine = solve(g, force, 1, True)
    end_change = abs(medium["end_mm"]/fine["end_mm"]-1)
    share_change = abs(medium["bolt_N"]-fine["bolt_N"])/force
    error = abs(case["free_end_mm"]/fine["end_mm"]-1)
    share = fine["bolt_N"]/force
    stable = end_change < .05 and share_change < .05
    if case["route"] == "simplified":
        stable &= share < .001 and error < .05 and fine["wall_mm"] < g
    if case["route"] == "bearing_expected":
        stable &= share > .001
    case.update(contact_2x1x2=medium, contact_1mm=fine, free_end_error=round(error, 5),
                end_mesh_change=round(end_change, 5), share_mesh_change=round(share_change, 5),
                audit_ok=stable)


def cost(jobs):
    return dict(jobs=len(jobs), elements=sum(j["elements"] for j in jobs),
                seconds=round(sum(j["seconds"] for j in jobs), 3))


def adaptive(cases, units, pool):
    escalated = [c for c in cases if c["route"] != "simplified"]
    jobs = [pool.submit(solve, c["gap_mm"], c["load_N"], 1, True) for c in escalated]
    for c in cases:
        if c["route"] == "simplified":
            c["selected"] = dict(source="linear_assume_open", end_mm=c["free_end_mm"], bolt_N=0)
    solved = []
    for c, job in zip(escalated, jobs):
        try:
            fine = job.result()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            c["selected"] = dict(source="unresolved", end_mm=None, bolt_N=None, error=str(exc))
            continue
        solved.append(fine)
        c["contact_1mm"] = fine
        c["selected"] = dict(source="contact_nominal", end_mm=fine["end_mm"], bolt_N=fine["bolt_N"])
    report = dict(cases=cases, contact_attempts=len(jobs), completed_cost=cost(units+solved))
    print(json.dumps(report, indent=2, allow_nan=False))
    if len(solved) != len(jobs):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true", help="regenerate STEP and results.json with all references")
    args = parser.parse_args()
    if args.audit:
        for g in GAPS:
            assembly(g)
    with ThreadPoolExecutor(max_workers=2) as pool:
        units = list(pool.map(lambda g: solve(g, LOADS[0], 2, False), GAPS))
        cases = [screen(g, f, u) for g, u in zip(GAPS, units) for f in LOADS]
        if not args.audit:
            return adaptive(cases, units, pool)
        print(json.dumps(cases), flush=True)
        list(pool.map(audit, cases))
    selected = [c["contact_1mm"] for c in cases if c["route"] != "simplified"]
    baseline = [c["contact_1mm"] for c in cases]
    report = dict(screen_200N=dict(zip(GAPS, units)), cases=cases,
                  adaptive=cost(units+selected), all_fine=cost(baseline),
                  audit_extra=cost([c["contact_2x1x2"] for c in cases]+[j for j in baseline if j not in selected]))
    (HERE/"results.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf8")
    if not (0 < len(selected) < len(cases) and all(c["audit_ok"] for c in cases)):
        raise ValueError("Selection or reference check failed; inspect results")


if __name__ == "__main__":
    main()
