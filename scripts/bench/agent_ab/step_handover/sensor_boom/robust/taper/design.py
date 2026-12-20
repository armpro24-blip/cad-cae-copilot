"""From this folder: conda run -n aieng311 python -B design.py (parent setup)."""
import json
import math
from pathlib import Path
import sys
import time
from unittest.mock import patch

import build123d as b
import numpy as np

HERE = Path(__file__).resolve().parent
BOOM = HERE.parents[1]
sys.path.insert(0, str(BOOM))
from lightweight import search
from robust import design as uniform
from robust.design import D, DD, DT, OFFSET, E_LOW, F_HIGH, RHO_HIGH
import solve as trial

TARGET = .147
MESH = trial.mesh


def mass(root, pad, diameter=D, density=.0027):
    """Trapezoid to x=136 plus bored rectangular pad, grams."""
    return density*(2040*(root+pad) + (720-math.pi*(diameter/2)**2)*pad)


def screen():
    """Rank by mass using adverse point-load virtual work, not a bound."""
    x = np.arange(.25, 148, .5)
    fraction = np.minimum(x/136, 1)
    weights = .5*F_HIGH*(148-x)*(160-x)/(E_LOW*2.5)
    shortlist = []
    count = 0
    for i in range(62, 140):
        for j in range(61, i):
            root, pad = i/10, j/10
            count += 1
            thickness = root-DT + (pad-root)*fraction
            u = float(np.sum(weights/thickness**3))
            if u <= TARGET-.0015 and mass(root+DT, pad+DT, D-DD, RHO_HIGH) <= 165:
                shortlist.append((mass(root, pad), root, pad, u))
    m, root, pad, u = min(shortlist)
    return root, pad, dict(candidates=count, shortlisted=len(shortlist),
                           estimated_U_mm=u, mass_g=m)


def mesh(cad, size):
    """Map the partitioned parent mesh upstream of the pad only.

    The bilinear z map is quadratic on straight-sided C3D10s; curved
    elements at the bore, the top surface and all pad nodes stay fixed.
    """
    xyz, elements = MESH(cad, size)
    x, _, z = xyz.T
    pad = cad["t_mm"]
    z *= 1 + (cad["root_mm"]/pad-1)*np.maximum(0, 1-x/136)
    assert abs(z.min()+cad["root_mm"]) < 1e-7
    return xyz, elements


def adverse(root, pad, diameter, dx, dy, size=5):
    """Solve actual adverse dimensions, modulus and applied force."""
    cad = dict(t_mm=pad, root_mm=root, diameter_mm=diameter, bore_xy_mm=[148+dx, dy])
    with patch.object(trial, "mesh", mesh):
        case = uniform.solve(cad, size)
    cad["pad_mm"] = cad.pop("t_mm")
    return case


def concise(case):
    """Keep extrema, locations, mesh counts and equilibrium in the run record."""
    keys = ("geometry", "type", "size_mm", "nodes", "elements", "applied_N", "support_N",
            "max_U_mm", "node", "node_xyz_mm", "max_VM_MPa", "element", "ip",
            "element_vertices_mm", "service_pass")
    return {k: case[k] for k in keys if k in case}


def main():
    """Export, reimport and test a screened taper under sampled tolerances."""
    if not __debug__:
        raise RuntimeError("Run without -O: verification needs assertions")
    start = time.perf_counter()
    root, pad, estimates = screen()
    estimates["seconds"] = round(time.perf_counter()-start, 3)
    limits = uniform.bounds(11.9)
    max_mass = mass(root+DT, pad+DT, D-DD, RHO_HIGH)
    assert 6 <= pad-DT < root+DT <= 14 and (D+DD)/2+OFFSET < 12
    assert limits["min_gap_mm"] >= .10 and max_mass < limits["max_mass_g"] <= 165
    head = next(p for p in b.import_step(BOOM/"incoming.step").children
                if p.label == "OpticalHead")
    boom = search.shape(root, pad, 148, 0).solid()
    boom.label = "Boom"
    path = HERE/"tapered.step"
    assert b.export_step(b.Compound(children=[boom, head], label="OpticalStation"),
                         path, timestamp="2026-01-01T00:00:00")
    cad = search.check(path, pad)
    assert abs(cad["root_mm"]-root) < 1e-7
    assert abs(cad["mass_g"]-estimates["mass_g"]) < 1e-6
    assert cad["mass_g"] < mass(11.9, 11.9)
    nominal = cad.pop("fea")
    assert all(c["service_pass"] for c in nominal)

    # Previous 6 mm pad permits 5.9 mm; show failure even at legal thickness.
    old = adverse(13.9-DT, 6, D+DD, -OFFSET, 0, 3.5)
    assert old["max_U_mm"] > .16
    low = root-DT, pad-DT
    samples = [adverse(*low, diameter, dx, dy) for diameter, dx, dy in (
        (D+DD, -OFFSET, 0), (D-DD, -OFFSET, 0), (D+DD, OFFSET, 0),
        (D+DD, 0, OFFSET), (D+DD, -.8*OFFSET, .6*OFFSET))]
    for dr, dp in ((DT, -DT), (-DT, DT), (DT, DT)):
        samples.append(adverse(root+dr, pad+dp, D+DD, -OFFSET, 0))
    worst = max(samples, key=lambda c: c["max_U_mm"])["geometry"]
    x, y = worst["bore_xy_mm"]
    for size in (3.5, 2.8):
        samples.append(adverse(worst["root_mm"], worst["pad_mm"],
                               worst["diameter_mm"], x-148, y, size))
    assert all(c["service_pass"] and c["max_U_mm"] <= TARGET for c in samples)
    report = dict(screen=estimates, step=cad, min_gap_mm=limits["min_gap_mm"],
                  max_mass_g=max_mass, uniform_mass_g=mass(11.9, 11.9),
                  uniform_max_mass_g=limits["max_mass_g"], max_density_g_mm3=RHO_HIGH,
                  nominal=list(map(concise, nominal)), adverse_E_MPa=E_LOW,
                  adverse_force_N=F_HIGH, target_mm=TARGET, previous_adverse=concise(old),
                  adverse=list(map(concise, samples)), solves=len(nominal)+1+len(samples),
                  elapsed_s=round(time.perf_counter()-start, 2))
    (HERE/"result.json").write_text(json.dumps(report, allow_nan=False, indent=2)+"\n",
                                    encoding="utf8")


if __name__ == "__main__":
    main()
