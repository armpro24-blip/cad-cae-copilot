"""Compare named MCP cases with separate reference solves from run.py."""
import argparse
import asyncio
import json
from pathlib import Path

from run import BOXES, LOADS, WORK, prepare


def check(result, names, references):
    assert result["status"] == "ok" and result["solve_count"] == len(names), result
    assert not result["thinning_allowed"]
    assert result["verdict"] == ("exceeds_limit" if names == ["XY"] else "unverified")
    assert result["whole_part"]["verdict"] == result["verdict"]
    observed = {}
    for name in names:
        case = result["cases"][name]
        assert case["mesh"]["element_count"] == references[name]["elements"]
        regions = {key: dict(nodes=row["node_count"], peak_mpa=round(row["stress_mpa"], 4),
                             displacement_mm=round(row["displacement_mm"], 6))
                   for key, row in case["regions"].items()}
        metrics = case["metrics"]
        observed[name] = dict(peak_mpa=metrics["max_von_mises_stress"]["value"],
                              displacement_mm=metrics["max_displacement"]["value"], regions=regions)
        for key, value in observed[name].items():
            assert value == references[name][key], (name, key, value, references[name][key])
    for region in result["regions"]:
        key = region["name"]
        expected = max(names, key=lambda n: references[n]["regions"][key]["peak_mpa"])
        assert region["stress_case"] == expected
        assert region["governing_case"] == expected
    assert {r["name"] for r in result["regions"]} == BOXES.keys()
    return dict(observed=observed, whole_part=result["whole_part"], regions=result["regions"], solve_count=result["solve_count"],
                verdict=result["verdict"], thinning_allowed=result["thinning_allowed"])


async def compare(groups):
    if not __debug__ or any(WORK.iterdir()):
        raise SystemExit("Run in an empty temporary directory with assertions enabled")
    args = prepare()
    from app.mcp_server import _build_mcp_server

    server = _build_mcp_server(compact_surface=False)
    await server.call_tool("aieng_guide", {"topic": "cae"})
    refs = json.loads(Path(__file__).with_name("reference.json").read_text())["reference"]
    limits = dict(allowable_mpa=20, displacement_limit_mm=0.04)
    boxes = [dict(name=k, min_mm=low, max_mm=high) for k, (low, high) in BOXES.items()]
    report = dict(limits=limits)
    for group, names in groups:
        cases = [dict(name=n, load=LOADS[n]) for n in names]
        request = dict(**args, **limits, load_cases=cases, expected_cases=names, regions=boxes)
        response = await server.call_tool("cae_analyze_step", request)
        raw = getattr(response, "content", response)[0].text
        (WORK / f"{group}.json").write_text(raw, encoding="utf-8")
        report[group] = check(json.loads(raw), names, refs)
        print(group, "matched", flush=True)
    (WORK / "comparison.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n",
                                          encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--independent-only", action="store_true",
                        help="Skip the combined load when preparing the two-run audit package.")
    groups = [("independent", ["X", "Y"])]
    if not parser.parse_args().independent_only:
        groups.append(("simultaneous", ["XY"]))
    asyncio.run(compare(groups))
