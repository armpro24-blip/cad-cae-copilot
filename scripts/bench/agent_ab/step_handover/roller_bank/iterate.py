"""Compare successive STEP checks with separate runner calls for each design."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from check import checks, generate, mismatch, topology


def inspect(step, design, index):
    start = perf_counter()
    targets, answers, volumes = generate(step, **design)
    topo, names = topology(step)
    shared = perf_counter() - start
    runs = {}
    for combined in ((True, False) if index % 2 else (False, True)):
        start = perf_counter()
        if not combined:
            fits = checks.run_brep_checks(step, targets, topo)
            assert not fits.get("error"), fits
        report = checks.run_brep_checks(
            step, targets if combined else [], topo, assembly_pair_limit="auto",
            project_id=f"{step.parent}:{combined}",
        )
        elapsed = perf_counter() - start
        assert not report.get("error"), report
        assert len(report["targets"]) == len(report["results"]) == report["candidates"]
        runs[combined] = report, elapsed

    separate, baseline = runs[False]
    warm, actual = runs[True]
    for key in ("targets", "results", "reused_pairs", "candidates"):
        assert warm[key] == separate[key], key
    assert warm["explicit_results"] == fits["results"]
    issues = []
    for target in targets:
        key = target["id"]
        row = warm["explicit_results"][key]
        assert not mismatch(row, *answers[key]), (target, row)
        if row["status"] == "fail":
            issues.append((target["part_a"], target["kind"], target["part_b"]))

    clashes = set()
    for target in warm["targets"]:
        pair = tuple(sorted((names[target["part_a"]], names[target["part_b"]])))
        row = warm["results"][target["id"]]
        assert not mismatch(row, volumes[pair] == 0, volumes[pair]), (pair, row)
        if row["status"] == "fail":
            clashes.add(pair)
    assert clashes == {pair for pair, volume in volumes.items() if volume}
    total = warm["candidates"]
    fresh = total - warm["reused_pairs"]
    print(index, "collisions", sorted(clashes), "fit failures", issues)
    print(f"fresh {fresh}/{total}, combined/split {actual:.3f}/{baseline:.3f}s, shared {shared:.3f}s")
    return len(clashes), len(issues), fresh, total, actual, baseline, shared


def replay(folder):
    # Replay the agent's accepted edits, in hundredths of a millimetre.
    edits = [
        {},
        dict(m_top=4200),
        dict(k_offset=0, liner_k_radius=799, k_top=4200),
        dict(l_head=5000, s_shoulder=4400),
        dict(l_tail=0),
    ]
    design = {}
    rows = []
    for index, changes in enumerate(edits):
        design.update(changes)
        row = inspect(folder / "bank.step", design, index)
        if rows:
            assert row[:2] < rows[-1][:2] and row[2] < row[3]
        rows.append(row)
    assert rows[0][:2] == (4, 7) and rows[-1][:2] == (0, 0)
    for label, selection in [("all", rows), ("edits", rows[1:])]:
        fresh, total, actual, baseline, shared = map(sum, list(zip(*selection))[2:])
        print(f"{label}: fresh {fresh}/{total}, combined/split {actual:.3f}/{baseline:.3f}s, "
              f"including shared work {actual+shared:.3f}/{baseline+shared:.3f}s")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable geometry assertions")
    with TemporaryDirectory() as tmp:
        replay(Path(tmp))
