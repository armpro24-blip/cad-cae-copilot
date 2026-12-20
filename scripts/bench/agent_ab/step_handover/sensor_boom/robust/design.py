"""Run conda run -n aieng311 python -B design.py with the parent solve.py environments."""
import json
import math
from pathlib import Path
import sys

import build123d as b
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import solve as trial

DT, DD, OFFSET = .1, .02, .03
D = trial.BORE_MM
E_LOW, F_HIGH, RHO_HIGH = 69000*.95, 30*1.10, .0027*1.02


def bounds(t):
    """Separate extrema: the smallest bore controls clearance and mass."""
    r = (D-DD)/2
    assert 6 <= t-DT and t+DT <= 14 and (D+DD)/2 + OFFSET < 12
    return dict(min_gap_mm=r-3-OFFSET, max_mass_g=(4800-math.pi*r*r)*(t+DT)*RHO_HIGH)


def estimate(t):
    """Euler-Bernoulli free-tip displacement, seat resultant at x=148."""
    inertia = 30*(t-DT)**3/12
    return F_HIGH*148**2*(3*160-148)/(6*E_LOW*inertia)


def solve(cad, size):
    """Keep adverse geometry in the report instead of solver timing."""
    case = trial.solve(cad, size, force_N=F_HIGH, modulus_MPa=E_LOW)
    del case["elapsed_s"]
    return dict(**case, geometry=cad)


def check(path, t, selected):
    """Check nominal STEP, then sample tolerance cases at minimum thickness."""
    _, cad = trial.inspect(path)
    assert cad["cad_pass"] and abs(cad["t_mm"]-t) < 1e-7
    assert np.linalg.norm(np.array(cad["bore_xy_mm"])-[148, 0]) < 1e-7
    cad["overlap_mm3"] = cad.pop("repo")["no_interference"]["measured"]
    assert cad["overlap_mm3"] == 0
    limits = bounds(t)
    assert limits["min_gap_mm"] >= .10 and limits["max_mass_g"] <= 165
    nominal = [trial.solve(cad, size) for size in ((5, 3.5) if selected else (3.5,))]
    assert all(c["service_pass"] for c in nominal)
    for c in nominal:
        del c["elapsed_s"]
    cases = [(D+DD, -OFFSET, 0)]
    if selected:
        cases += [(D-DD, -OFFSET, 0), (D+DD, OFFSET, 0), (D+DD, 0, OFFSET)]
    adverse = []
    for diameter, dx, dy in cases:
        geom = dict(t_mm=t-DT, bore_xy_mm=[148+dx, dy], diameter_mm=diameter)
        adverse.append(solve(geom, 5))
    # Refine the case with highest observed displacement on the coarse mesh.
    worst = max(adverse, key=lambda c: c["max_U_mm"])
    adverse.append(solve(worst["geometry"], 3.5))
    assert all(c["service_pass"] == selected for c in adverse)
    return dict(step=cad, **limits, estimate_mm=estimate(t), nominal=nominal, adverse=adverse)


def main():
    """Choose the lightest screened tenth-mm thickness; verify rather than optimize."""
    if not __debug__:
        raise RuntimeError("Run without -O: verification needs assertions")
    baseline = trial.inspect(HERE.parent/"final.step")[1]
    t = next(i/10 for i in range(61, 125)
             if estimate(i/10) <= .95*.16 and bounds(i/10)["max_mass_g"] <= 165)
    head = next(p for p in b.import_step(HERE.parent/"incoming.step").children
                if p.label == "OpticalHead")
    boom = trial.bar(t, 148, 0).solid()
    boom.label = "Boom"
    path = HERE/"uniform.step"
    assert b.export_step(b.Compound(children=[boom, head], label="OpticalStation"),
                         path, timestamp="2026-01-01T00:00:00")
    old = check(HERE.parent/"lightweight/uniform.step", 11, False)
    new = check(path, t, True)
    assert new["max_mass_g"] < baseline["mass_g"]
    report = dict(baseline_mass_g=baseline["mass_g"], previous=old, selected=new,
                  adverse_E_MPa=E_LOW, adverse_force_N=F_HIGH, max_density_g_mm3=RHO_HIGH)
    (HERE/"result.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n",
                                    encoding="utf8")


if __name__ == "__main__":
    main()
