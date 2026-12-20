"""Optimize two draw links under shared travel; see README.md for the brief."""
from functools import cache
from itertools import product
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import build123d as b

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[4] / "aieng-ui/backend"))
from app.brep_geometry_checks import run_brep_checks

LENGTHS = (120, 80)
NAMES = ("LongLink", "ShortLink")
WIDTHS = (12, 16, 20, 24)
LIMITS = (0.090, 0.080)
LOAD = 20000
ALLOW = 95
E = 69000


def mass(widths):
    return sum(8 * (24 * 24 + (length - 24) * w) * .0027
               for length, w in zip(LENGTHS, widths))


def link(length, w, y):
    stock = b.Pos(120 - length / 2, y, 0) * b.Box(length, 24, 8)
    if w < 24:
        for sign in (-1, 1):
            stock -= b.Pos(120 - length / 2, y + sign * (24 + w) / 4, 0) * b.Box(
                length - 24, (24 - w) / 2, 10)
    return stock


def verify_step(path, widths):
    parts = [link(length, w, y) for length, w, y in zip(LENGTHS, widths, (-20, 20))]
    for part, name in zip(parts, NAMES):
        part.label = name
    b.export_step(b.Compound(label="DrawLinks", children=parts), path)
    assembly = b.import_step(path)
    actual = {part.label: part for part in assembly.children}
    assert set(actual) == set(NAMES) and len(assembly.solids()) == 2
    for name, reference in zip(NAMES, parts):
        part = actual[name]
        assert part.is_valid and len(part.solids()) == 1
        assert abs(part.volume - reference.volume) < 1e-5
        assert abs((part & reference).volume - reference.volume) < 1e-5
        ends = part.faces().filter_by(b.Axis.X).sort_by(b.Axis.X)
        assert all(abs(face.area - 192) < 1e-6 for face in (ends[0], ends[-1]))
    checks = run_brep_checks(path, [
        dict(id="fit", kind="no_interference", part_a=0, part_b=1, tolerance_mm=.01)
    ])["results"]
    assert checks["fit"]["status"] == "pass"
    clearance = actual[NAMES[0]].distance_to(actual[NAMES[1]])
    grams = sum(p.volume for p in actual.values()) * .0027
    assert abs(clearance - 16) < 1e-6 and abs(grams - mass(widths)) < 1e-6
    return dict(names=NAMES, clearance_mm=round(clearance, 6), mass_g=round(grams, 6),
                no_interference=True, grip_area_mm2=192)


def deck(path, length, width, h):
    # Local coordinates: left lower corner at origin. Shared nodes across shoulders.
    nodes = {}
    cells = []
    for x in range(0, length, h):
        cut = (24 - width) // 2 if 12 <= x < length - 12 else 0
        for y, z in product(range(cut, 24 - cut, h), range(0, 8, h)):
            cell = []
            for dz in (0, h):
                for dx, dy in ((0, 0), (h, 0), (h, h), (0, h)):
                    cell.append(nodes.setdefault((x + dx, y + dy, z + dz), len(nodes) + 1))
            cells.append(cell)
    assert len(cells) * h**3 == 8 * (24 * 24 + (length - 24) * width)
    with path.open("w") as out:
        print("*NODE", file=out)
        for xyz, i in nodes.items():
            print(i, *xyz, sep=",", file=out)
        print("*ELEMENT,TYPE=C3D8,ELSET=LINK", file=out)
        for i, cell in enumerate(cells, 1):
            print(i, *cell, sep=",", file=out)
        for name, end in (("FIX", 0), ("PULL", length)):
            print("*NSET,NSET=" + name, file=out)
            for (x, _, _), i in nodes.items():
                if x == end:
                    print(i, file=out)
        print(f"""*MATERIAL,NAME=AL
*ELASTIC
{E},0.33
*SOLID SECTION,ELSET=LINK,MATERIAL=AL
*BOUNDARY
FIX,1,3
PULL,2,3
*STEP
*STATIC
*BOUNDARY
PULL,1,1,0.1
*NODE PRINT,NSET=FIX,TOTALS=ONLY
RF
*NODE PRINT,NSET=PULL,TOTALS=ONLY
RF
*END STEP""", file=out)


@cache
def reactions(length, width, h):
    """Return left and right force vectors per mm of imposed travel."""
    with tempfile.TemporaryDirectory() as tmp:
        deck(Path(tmp) / "link.inp", length, width, h)
        run = subprocess.run([os.environ["CONDA_EXE"], "run", "-n", "calculix-env", "ccx", "link"],
                             cwd=tmp, capture_output=True, text=True, timeout=300,
                             env=dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1"))
        if run.returncode or "Job finished" not in run.stdout or "*ERROR" in run.stdout:
            raise RuntimeError(run.stdout[-1200:] + run.stderr[-500:])
        lines = (Path(tmp) / "link.dat").read_text().splitlines()
    left, right = [tuple(float(s) / .1 for s in lines[i + 2].split())
                   for i, line in enumerate(lines) if "total force" in line]
    assert len(left) == len(right) == 3 and left[0] < 0 < right[0]
    assert math.dist(left, tuple(-s for s in right)) < 1e-5 * right[0]
    return left, right


def response(widths, h):
    pairs = [reactions(length, w, h) for length, w in zip(LENGTHS, widths)]
    travel = LOAD / sum(right[0] for _, right in pairs)
    forces = [right[0] * travel for _, right in pairs]
    stresses = [force / (8 * w) for force, w in zip(forces, widths)]
    fixed = [sum(v) * travel for v in zip(*(left for left, _ in pairs))]
    residual = math.dist(fixed, (-LOAD, 0, 0))
    assert residual < .2
    return dict(travel_mm=travel, forces_N=forces, nominal_MPa=stresses,
                fixed_N=fixed, imbalance_N=residual)


def screen(widths):
    edits = [name for name, w in zip(NAMES, widths) if w != 24]
    k = sum(E * 8 / (1 + (length - 24) / w) for length, w in zip(LENGTHS, widths))
    return dict(widths_mm=widths, edits=edits, mass_g=mass(widths), cost_g=6 * len(edits),
                score_g=mass(widths) + 6 * len(edits), spring_mm=LOAD / k)


def evaluate(row):
    widths = row["widths_mm"]
    coarse, fine = (response(widths, h) for h in (2, 1))
    change = max(abs(a / b - 1) for a, b in zip(
        [coarse["travel_mm"], *coarse["nominal_MPa"]], [fine["travel_mm"], *fine["nominal_MPa"]]))
    stress_margin = ALLOW - max(*coarse["nominal_MPa"], *fine["nominal_MPa"])
    travel = max(coarse["travel_mm"], fine["travel_mm"])
    return dict(**row, coarse=coarse, fine=fine, relative_change=change,
                stress_margin_MPa=stress_margin,
                travel_margin_mm=[limit - travel for limit in LIMITS],
                passes=[change <= .02 and stress_margin >= 0 and travel <= limit for limit in LIMITS])


def main():
    incoming = verify_step(HERE / "incoming.step", (24, 24))
    ranked = sorted(map(screen, product(WIDTHS, repeat=2)),
                    key=lambda r: (r["score_g"], len(r["edits"]), r["widths_mm"]))
    winners = [{} for _ in LIMITS]
    tested = []
    with tempfile.TemporaryDirectory() as tmp:
        for row in ranked:
            group = "+".join(row["edits"]) or "stock"
            if all(group in best for best in winners):
                continue
            result = evaluate(row)
            result["clearance_mm"] = verify_step(Path(tmp) / "trial.step", row["widths_mm"])["clearance_mm"]
            for passed, best in zip(result["passes"], winners):
                if passed:
                    best.setdefault(group, len(tested))
            tested.append(result)
    # First passing row in global score order wins, independent of edit subset.
    selected = [min(best.values()) for best in winners]
    outgoing = verify_step(HERE / "selected.step", tested[selected[0]]["widths_mm"])
    report = dict(load_N=LOAD, nominal_limit_MPa=ALLOW, travel_limits_mm=LIMITS,
                  incoming=incoming, selected=outgoing, screened=len(ranked),
                  ccx_runs=reactions.cache_info().misses, best_indices=winners,
                  selected_indices=selected, tested=tested)
    (HERE / "result.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n",
                                      encoding="utf8")
    print("Selected widths:", [tested[i]["widths_mm"] for i in selected])


if __name__ == "__main__":
    main()
