"""Audit #703's generated CalculiX deck and ASCII FRD, without solving."""

import argparse
from zipfile import ZipFile

import numpy as np


def require(ok, message):
    if not ok:
        raise ValueError(message)


def deck(text, newtons):
    # This benchmark changes only CLOAD, not the generated card layout.
    cards = {}
    for line in text.upper().splitlines():
        line = line.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            key = line.replace(" ", "")
            require(key not in cards, f"repeated {key}")
            cards[key] = []
        else:
            cards[key].append(line)

    supports = [f"BC_{i:03}" for i in range(1, 5)]
    require(list(cards) == [
        "*HEADING", "*NODE", "*ELEMENT,TYPE=C3D10,ELSET=EALL",
        "*SOLIDSECTION,ELSET=EALL,MATERIAL=AIENG_MATERIAL",
        *(f"*NSET,NSET={name}" for name in ["NALL", *supports, "LOAD_001"]),
        "*MATERIAL,NAME=AIENG_MATERIAL", "*ELASTIC", "*BOUNDARY",
        "*STEP,NAME=STATIC", "*STATIC", "*CLOAD", "*NODEFILE", "*ELFILE", "*ENDSTEP",
    ], "unexpected deck layout")
    require(cards["*ELASTIC"] == ["210000, 0.3"], "wrong elasticity")
    require(cards["*BOUNDARY"] == [f"{name}, 1, 3, 0" for name in supports],
            "expected fully fixed mounting bores")
    nodes = np.loadtxt(cards["*NODE"], delimiter=",", comments=None)
    require(np.array_equal(nodes[:, 0], np.arange(1, len(nodes) + 1)), "node IDs")
    xyz = nodes[:, 1:]
    x, y, z = xyz.T

    def nset(name):
        return sorted(int(i) for row in cards[f"*NSET,NSET={name}"] for i in row.split(","))

    tol = 1e-6  # mm, includes both rims
    bores = []
    for cx in (-42, 42):
        for cy in (-23, 23):
            wall = (abs(np.hypot(x - cx, y - cy) - 3) <= tol) & (z >= -8 - tol) & (z <= tol)
            bores.append(list(np.flatnonzero(wall) + 1))
    require(all(bores) and sorted(bores) == sorted(map(nset, supports)), "wrong support walls")
    fixed = np.concatenate(bores) - 1
    ear = np.flatnonzero((abs(np.hypot(x, z - 28) - 10) <= tol)
                         & (y >= 31 - tol) & (y <= 43 + tol))
    require(nset("LOAD_001") == list(ear + 1), "wrong ear set")
    ids, dofs, values = np.loadtxt(cards.pop("*CLOAD"), delimiter=",", comments=None).T
    require(np.array_equal(np.sort(ids), ear + 1), "CLOAD must cover ear wall exactly once")
    require(np.all(dofs == 3) and np.all(values < 0) and abs(values.sum() + newtons) < 1e-4,
            f"expected {newtons} N in -Z")
    loads = np.zeros_like(xyz)
    loads[ear, 2] = values[np.argsort(ids)]
    cards.pop("*HEADING")
    return cards, xyz, fixed, ear, loads


def vectors(lines, prefix, count):
    # FRD long-format node number followed by three adjacent E12.5 fields.
    start, = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    start += 1
    while lines[start].startswith(" -5"):
        start += 1
    require(lines[start + count].strip() == "-3", f"incomplete {prefix}")
    result = np.empty((count, 3))
    for i, row in enumerate(lines[start:start + count]):
        require(row[:3] == " -1" and int(row[3:13]) == i + 1, f"{prefix} node {i + 1}")
        result[i] = float(row[13:25]), float(row[25:37]), float(row[37:49])
    require(np.isfinite(result).all(), f"nonfinite {prefix}")
    return result


def check(package, run, newtons):
    """Check one frozen-mesh run and return its model and nodal responses."""
    root = f"simulation/runs/{run}/"
    cards, xyz, fixed, ear, loads = deck(package.read(root + "solver_input.inp").decode(), newtons)
    lines = package.read(root + "outputs/result.frd").decode().splitlines()
    coords = vectors(lines, "    2C", len(xyz))
    require(np.allclose(coords, xyz, rtol=6e-6, atol=1e-9), "FRD coordinates differ from deck")
    u = vectors(lines, " -4  DISP ", len(xyz))
    forces = vectors(lines, " -4  FORC ", len(xyz))
    require(not u[fixed].any(), "nonzero support displacement")
    support = forces[fixed]
    reaction = support.sum(axis=0)
    forces[fixed] = 0
    require(np.allclose(forces, loads, rtol=6e-6, atol=1e-8), "free-node forces differ from deck")
    require(np.max(abs(reaction + loads.sum(axis=0))) < 0.01, "force imbalance")
    moment = np.cross(xyz[fixed], support).sum(axis=0) + np.cross(xyz[ear], loads[ear]).sum(axis=0)
    require(np.max(abs(moment)) < 0.5, "moment imbalance")
    uz = u[ear, 2].min()
    peak = np.linalg.norm(u, axis=1).max()
    print(f"{run}: Fz={loads[:, 2].sum():.8g} N ({len(ear)} ear nodes), "
          f"support RF={reaction} N ({len(fixed)} nodes), "
          f"ear min Uz={uz:.9g} mm, global max |U|={peak:.9g} mm")
    # Independent readings from the frozen 500 N FRD, scaled for linear elasticity.
    require(np.allclose([uz, peak], np.array([-0.00168314, 0.004231174]) * (newtons / 500),
                        rtol=2e-5, atol=0), "unexpected displacement extrema")
    return cards, loads, u, support


def main():
    """Validate run_001 alone or both runs in one package."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package")
    parser.add_argument("--pair", action="store_true", help="also require run_002 at 750 N")
    args = parser.parse_args()
    try:
        with ZipFile(args.package) as package:
            first = check(package, "run_001", 500)
            if args.pair:
                second = check(package, "run_002", 750)
                require(first[0] == second[0], "mesh or non-load cards changed")
                for label, a, b, tol in zip(("CLOAD", "U", "RF"), first[1:], second[1:],
                                           (1e-9, 1e-10, 1e-6)):
                    require(np.allclose(b, 1.5 * a, rtol=2e-5, atol=tol), f"{label} not proportional")
    except Exception as exc:
        parser.exit(1, f"FAIL: {exc}\n")
    print("PASS")


if __name__ == "__main__":
    main()
