"""Audit fixed, freshly solved N-mm-MPa contact fixtures for issue 659."""
import argparse
import json
from time import perf_counter

from benchmark import GAPS, LOADS, cost, solve, solve_deck

from aieng.converters.assembly_interface_resolution import _screen_loaded_clearance


def bars(contact):
    # Two guided 10 x 10 bars. WALL = left tip; END = same loaded plane.
    lines = ["*NODE"]
    for i, x in enumerate((0, 100, 100.1, 150.1)):
        for j, (y, z) in enumerate(((0, 0), (10, 0), (10, 10), (0, 10))):
            lines.append(f"{4*i+j+1},{x},{y},{z}")
    lines += [
        "*ELEMENT,TYPE=C3D8,ELSET=BARS",
        "1,1,2,3,4,5,6,7,8", "2,9,10,11,12,13,14,15,16",
        "*MATERIAL,NAME=ELASTIC", "*ELASTIC", "1000.,0.",
        "*SOLID SECTION,ELSET=BARS,MATERIAL=ELASTIC",
        "*NSET,NSET=CLAMP", "1,2,3,4", "*NSET,NSET=BOLT", "13,14,15,16",
        "*NSET,NSET=WALL", "5,6,7,8", "*NSET,NSET=END", "5,6,7,8",
        "*NSET,NSET=TIPS", "5,6,7,8,9,10,11,12",
        "*BOUNDARY", "CLAMP,1,3", "BOLT,1,3", "TIPS,2,3",
    ]
    if contact:
        lines += [
            "*SURFACE,NAME=LEFT", "1,S2", "*SURFACE,NAME=RIGHT", "2,S1",
            "*SURFACE INTERACTION,NAME=FIT",
            "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR", "200000.",
            "*CONTACT PAIR,INTERACTION=FIT,TYPE=SURFACE TO SURFACE", "LEFT,RIGHT",
            "*STEP,NLGEOM,INC=100", "*STATIC", "0.25,1.,1.e-6,0.25",
        ]
    else:
        lines += ["*STEP", "*STATIC"]
    lines += ["*CLOAD", "END,1,50."]
    for name in ("CLAMP", "BOLT", "WALL", "END"):
        lines += [f"*NODE PRINT,NSET={name},FREQUENCY=9999",
                  "U" if name in ("WALL", "END") else "RF"]
    return solve_deck(200, contact, perf_counter(), ("\n".join(lines + ["*END STEP", ""]), 2))


def route(name, gap, load, motion):
    result = _screen_loaded_clearance({"loaded_clearance": dict(
        minimum_surface_gap_mm=gap, gap_tolerance_mm=0.01,
        relative_closing_min_mm=motion * .95 * .75,
        relative_closing_max_mm=motion * 1.05 * 1.25,
        load_envelope=f"{load} N +/-5%, motion +/-25%",
        source=f"{name} gap {gap} mm, fresh linear WALL +x vs stationary target",
    )})
    if result["route"] not in ("assume_open", "nonlinear_contact"):
        raise ValueError(result)
    return dict(model=name, gap_mm=gap, load_N=load, screen=result)


def replay(budget, audit):
    units = {g: solve(g, LOADS[0], 2, False) for g in GAPS}
    free = bars(False)
    if abs(free["wall_mm"] - .2) > 1e-6:
        raise ValueError(free)
    cases = [route("strip", g, f, u["wall_mm"] * f / LOADS[0])
             for g, u in units.items() for f in LOADS]
    cases.append(route("bars", .1, 200, free["wall_mm"]))
    selected, skipped, checks = [], [], []
    missed = unnecessary = 0
    for case in cases:
        g, f = case["gap_mm"], case["load_N"]
        escalate = case["screen"]["route"] == "nonlinear_contact"
        is_bar = case["model"] == "bars"
        if escalate and len(selected) >= budget:
            raise RuntimeError(f"Unresolved: contact budget exhausted for {case}")
        if not escalate:
            case["linear_end_mm"] = free["end_mm"] if is_bar else units[g]["end_mm"] * f / LOADS[0]
            if not audit:
                continue
        job = bars(True) if is_bar else solve(g, f, 1, True)
        (selected if escalate else skipped).append(job)
        reaction = job["bolt_N"]
        case["contact" if escalate else "audit_only"] = job
        if is_bar:
            # Independent small-strain hard stop: F = k1*u + k2*(u-gap).
            displacement = (200 + 2000 * .1) / 3000
            transfer = 2000 * (displacement - .1)
            if (abs(job["end_mm"] / displacement - 1) >= .01
                    or abs(reaction / transfer - 1) >= .01
                    or abs(job["clamp_N"] / (1000 * displacement) - 1) >= .01):
                raise ValueError(case)
        elif audit:
            coarse = solve(g, f, 2, True)
            checks.append(coarse)
            case["contact_coarse"] = coarse
            if (abs(coarse["end_mm"] / job["end_mm"] - 1) >= .05
                    or abs(coarse["bolt_N"] - reaction) >= .05 * f):
                raise ValueError(case)
        engaged = reaction > .001 * f
        unnecessary += escalate and not engaged
        missed += not escalate and engaged
        if not escalate and (job["wall_mm"] >= g
                             or abs(case["linear_end_mm"] / job["end_mm"] - 1) >= .05):
            raise ValueError(case)
    report = dict(cases=cases, adaptive=cost([*units.values(), free, *selected]),
                  nominally_unnecessary=unnecessary)
    if audit:
        report.update(missed=missed, all_contact=cost(selected + skipped),
                      audit_extra=cost(skipped + checks))
    print(json.dumps(report, indent=2, allow_nan=False))
    expected = ["separated_within_bounds", "predicted_closure",
                "separated_within_bounds", "uncertain",
                "separated_within_bounds", "separated_within_bounds", "predicted_closure"]
    if ([c["screen"]["status"] for c in cases] != expected or missed
            or len(selected) != 3 or unnecessary != 1
            or cases[1]["contact"]["bolt_N"] <= .6):
        raise ValueError("Unexpected screen or contact outcome")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--budget", type=int, default=3, help="adaptive contact job limit")
    args = parser.parse_args()
    replay(args.budget, args.audit)
