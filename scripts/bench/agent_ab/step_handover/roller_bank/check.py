"""Run with python -IB check.py (CadQuery 2.7, build123d and backend dependencies)."""

import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from build123d import import_step

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path[:0] = [str(HERE), str(ROOT / "aieng-ui/backend"), str(ROOT / "aieng/src")]
from app import brep_geometry_checks as checks
from generate import generate


def topology(step):
    # Match occurrence names by geometry, not STEP serialization order.
    engine = {"__name__": "mapping"}
    exec(checks._BREP_RUNNER_TEMPLATE, engine)
    info = [engine["_solid_info"](s) for s in engine["_load_solids"](step)]
    leaves = []
    for child in import_step(str(step)).children:
        (solid,) = child.solids()
        box = [round(v, 4) for v in engine["_bbox_of"](solid.wrapped)]
        leaves.append(dict(type="solid", name=child.label, bounding_box=box))
    names = {engine["_match_solid_index"](e["name"], info, leaves): e["name"] for e in leaves}
    assert len(leaves) == len(set(names.values())) == len(info) == 26
    assert set(names) == set(range(len(info)))
    return {"entities": leaves}, names


def mismatch(row, passed, expected):
    status = "pass" if passed else "fail"
    value = row.get("measured")
    if isinstance(value, dict):
        value = value.get("axis_distance_mm", value.get("plane_distance_mm"))
    return (
        row.get("status") != status or value is None or not math.isclose(value, expected, abs_tol=1e-6)
    )


def run(step):
    targets, answers, volumes = generate(step)
    topo, names = topology(step)
    collisions = {pair for pair, volume in volumes.items() if volume}
    original_step, original_topo = step, topo
    errors = []
    for mode, budget in [
        ("fixed", 10), ("adaptive", "auto"), ("full", len(volumes)),
        ("revised", "auto"), ("cold", "auto"),
    ]:
        if mode == "revised":
            step = step.with_name("revised.step")
            _, _, volumes = generate(step, liner_k_radius=799)
            topo, names = topology(step)
            previous = collisions
            collisions = {pair for pair, volume in volumes.items() if volume}
            assert collisions == previous - {("Drum_K", "Liner_K")}
        start = perf_counter()
        report = checks.run_brep_checks(
            step, [], topo, assembly_pair_limit=budget,
            project_id="roller-bank" if mode in {"adaptive", "revised"} else None,
        )
        assert not report.get("error"), report.get("error")
        elapsed = perf_counter() - start
        if mode == "revised":
            incremental = report["results"]
        if mode == "cold":
            assert not report["reused_pairs"] and report["results"] == incremental
        seen = set()
        for target in report["targets"]:
            pair = tuple(sorted((names[target["part_a"]], names[target["part_b"]])))
            assert pair not in seen, pair
            seen.add(pair)
            row = report["results"][target["id"]]
            if mismatch(row, volumes[pair] == 0, volumes[pair]):
                errors.append(f"{mode} {pair}: expected {volumes[pair]:g} mm³, got {row}")
        assert len(seen) == len(report["results"]) == (min(10, report["candidates"]) if mode == "fixed" else report["candidates"])
        if mode == "revised":
            affected = sum("Liner_K" in pair for pair in seen)
            assert 0 < affected < len(seen)
            assert report["reused_pairs"] == len(seen) - affected
            print(f"revised: {affected} fresh checks, {len(seen) - affected} reused")
        missed = sorted(collisions - seen)
        print(
            f"{mode} ({elapsed:.3f}s): checked {len(seen)}/{report['candidates']} candidates from {len(volumes)} pairs; "
            f"covered {len(seen & collisions)}/{len(collisions)} collisions; untested {missed}"
        )
        if mode != "fixed" and missed:
            errors.append(f"{mode} missed {missed}")

    report = checks.run_brep_checks(original_step, targets, original_topo)
    assert not report.get("error"), report.get("error")
    results = report["results"]
    assert results.keys() == answers.keys()
    wrong = 0
    for code, (passed, distance) in answers.items():
        if mismatch(results[code], passed, distance):
            wrong += 1
            errors.append(
                f"{code}: expected {'pass' if passed else 'fail'} at {distance:g} mm, got {results[code]}"
            )
    print(f"explicit: {len(answers)-wrong}/{len(answers)} verdicts and distances match")
    if errors:
        raise SystemExit("\n".join(errors))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable geometry assertions")
    with TemporaryDirectory() as tmp:
        run(Path(tmp) / "bank.step")
