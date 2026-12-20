"""Named STEP load cases: screen the same boxes against each independent static run."""
from __future__ import annotations

import json
import math
import tempfile
import zipfile
from pathlib import Path

from aieng.simulation.deck_generator import next_run_id
from aieng.simulation.surface_loads import parse_mesh

from .stress_observation import verified_static_fields


def _names(names: list, field: str) -> None:
    if (not isinstance(names, list) or not names
            or any(not isinstance(n, str) or not n.strip() or n != n.strip() for n in names)
            or len(set(names)) != len(names)):
        raise ValueError(f"{field} requires unique, nonblank names without surrounding whitespace.")


def _finite(value) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def validate_cases(inp: dict) -> None:
    """Check the batch before creating a project or running any solver."""
    cases = inp["load_cases"]
    if not isinstance(cases, list) or not all(isinstance(c, dict) and set(c) == {"name", "load"} for c in cases):
        raise ValueError("load_cases must contain {name, load} objects.")
    _names([case["name"] for case in cases], "load_cases")
    for case in cases:
        load = case["load"]
        loads = load if isinstance(load, list) else [load]
        if not loads or not all(isinstance(item, dict) and item for item in loads):
            raise ValueError(f"{case['name']}: supply a load object or non-empty array of simultaneous loads.")
    _names(inp.get("expected_cases"), "expected_cases")
    for key in ("allowable_mpa", "displacement_limit_mm"):
        if not _finite(inp.get(key)) or inp[key] <= 0:
            raise ValueError(f"Supply a finite positive {key}.")
    regions = inp.get("regions")
    if not isinstance(regions, list) or not all(isinstance(r, dict) for r in regions):
        raise ValueError("Supply regions as named min_mm / max_mm boxes.")
    _names([r.get("name") for r in regions], "regions")
    for box in regions:
        low, high = box.get("min_mm"), box.get("max_mm")
        if (not all(isinstance(v, list) and len(v) == 3 and all(map(_finite, v)) for v in (low, high))
                or any(a > b for a, b in zip(low, high))):
            raise ValueError(f"{box['name']}: require min_mm <= max_mm on all three axes.")


def _observations(package: Path, run_id: str, metrics: dict, regions: list) -> tuple[dict, dict]:
    prefix = f"simulation/runs/{run_id}/"
    with zipfile.ZipFile(package) as zf:
        provenance = json.loads(zf.read(prefix + "deck_provenance.json"))
        state = "state/revalidation_status.json"
        current = json.loads(zf.read(state)) if state in zf.namelist() else {}
        if (provenance["run_id"] != run_id or provenance["geometry_revision"] != current.get("current_geometry_revision", 0)
                or current.get("requires_revalidation")):
            raise ValueError("Stale deck or pending revalidation")
        record = json.loads(zf.read(prefix + "solver_run.json"))
        if record["run_id"] != run_id or record["state"] != "completed" or record["solved"] is not True:
            raise ValueError("Missing or failed solve")
        deck = zf.read(prefix + "solver_input.inp").decode()
        stress = metrics["max_von_mises_stress"]
        displacement = metrics["max_displacement"]
        if stress["unit"] != "MPa" or displacement["unit"] != "mm":
            raise ValueError("Expected MPa and mm")
        with tempfile.TemporaryDirectory() as tmp:
            frd = Path(tmp) / "result.frd"
            frd.write_bytes(zf.read(prefix + "outputs/result.frd"))
            vm, fields = verified_static_fields(frd, stress["value"], deck)

    nodes, _, _ = parse_mesh(deck)
    disp, = fields["DISP"]
    axes = [disp["components"].index(c) for c in ("D1", "D2", "D3")]
    norms = {n: math.hypot(*(row[i] for i in axes)) for n, row in disp["node_data"].items()}
    if (nodes.keys() != vm.keys() or norms.keys() != vm.keys() or not all(map(math.isfinite, norms.values()))
            or round(max(norms.values()), 6) != displacement["value"]):
        raise ValueError("Incomplete fields or displacement disagrees with global metric")

    observations = {}
    for box in regions:
        ids = [n for n, xyz in nodes.items()
               if all(a <= p <= b for a, p, b in zip(box["min_mm"], xyz, box["max_mm"]))]
        if ids:
            observations[box["name"]] = {"node_count": len(ids), "stress_mpa": max(vm[n] for n in ids),
                                          "displacement_mm": max(norms[n] for n in ids)}
    # Compare limits before the pipeline's summary rounding, including peaks outside the boxes.
    return observations, {"stress_mpa": max(vm.values()), "displacement_mm": max(norms.values())}


def _envelope(cases: dict, missing: list, allowable: float, limit: float, box: dict | None = None) -> dict:
    samples = {}
    for name, case in cases.items():
        sample = case.get("regions", {}).get(box["name"]) if box else case.get("whole_part")
        if sample:
            samples[name] = sample
    absent = missing + [name for name in cases if name not in samples]
    result = {"allowable_mpa": allowable, "displacement_limit_mm": limit,
              "missing_evidence": absent, "convergence": "unverified_single_mesh",
              "verdict": "incomplete", "thinning_allowed": False, "governing_case": None}
    if box:
        result.update({k: box[k] for k in ("name", "min_mm", "max_mm")})
    if absent:
        return result

    stress_case = max(samples, key=lambda n: samples[n]["stress_mpa"])
    disp_case = max(samples, key=lambda n: samples[n]["displacement_mm"])
    stress = samples[stress_case]["stress_mpa"]
    disp = samples[disp_case]["displacement_mm"]
    stress_controls = stress / allowable >= disp / limit
    result.update(governing_case=stress_case if stress_controls else disp_case,
                  governing_metric="stress" if stress_controls else "displacement",
                  stress_case=stress_case, stress_mpa=stress, stress_margin_mpa=allowable - stress,
                  displacement_case=disp_case, displacement_mm=disp, displacement_margin_mm=limit - disp,
                  verdict="exceeds_limit" if stress > allowable or disp > limit else "unverified")
    return result


def analyze_cases(inp: dict, package: Path, setup_input: dict, pipeline_input: dict) -> dict:
    """Solve distinct loads on one import; compare nodal maxima by fraction of limit."""
    from .runtime import invoke_tool

    cases = {}
    solved = {}
    count = 0
    for case in inp["load_cases"]:
        name, load = case["name"], case["load"]
        # Same call only: all physics except load are shared. Never use a previous project's result.
        key = json.dumps(load, sort_keys=True)
        if key in solved:
            original = solved[key]
            cases[name] = {**cases[original], "reused_from": original, "solver_execution_performed": False}
            continue

        row = cases[name] = {"status": "error", "solver_execution_performed": False}
        setup = invoke_tool("cae.setup_static", {**setup_input, "load": load})
        if setup.get("status") != "ok":
            row.update(stopped_at="setup", detail=setup)
            continue
        row["setup"] = {k: setup.get(k) for k in ("resolved", "warnings", "load_share_basis")}
        with zipfile.ZipFile(package) as zf:
            run_id = next_run_id(set(zf.namelist()))
        out = invoke_tool("cae.run_simulation_pipeline", {**pipeline_input, "run_id": run_id})
        executed = out.get("solver_execution_performed") is True
        count += int(executed)
        row.update(run_id=run_id, solver_execution_performed=executed)
        if (not executed or out.get("status") != "ok" or out.get("ok") is not True
                or out.get("run_id") != run_id or out.get("project_id") != pipeline_input["project_id"]):
            row.update(stopped_at="analysis", code=out.get("code"), message=out.get("message"))
            continue
        try:
            metrics = out["metrics"]["load_case_001"]
            observations, whole = _observations(package, run_id, metrics, inp["regions"])
        except (KeyError, ValueError, TypeError, IndexError, OSError, zipfile.BadZipFile) as exc:
            row.update(stopped_at="evidence", message=f"{type(exc).__name__}: {exc}")
            continue
        row.update(status="ok", regions=observations, whole_part=whole, metrics=metrics,
                   convergence="unverified_single_mesh")
        for field in ("mesh", "stress_peak", "large_deformation"):
            if field in out:
                row[field] = out[field]
        solved[key] = name

    missing = [n for n in inp["expected_cases"] if n not in cases]
    limits = inp["allowable_mpa"], inp["displacement_limit_mm"]
    whole_part = _envelope(cases, missing, *limits)
    regions = [_envelope(cases, missing, *limits, box) for box in inp["regions"]]
    complete = not any(r["missing_evidence"] for r in regions)
    return {"ok": complete, "status": "ok" if complete else "error", "solve_count": count,
            "cases": cases, "expected_cases": inp["expected_cases"], "missing_cases": missing,
            "regions": regions, "units": {"stress": "MPa", "displacement": "mm"},
            "whole_part": whole_part, "verdict": whole_part["verdict"] if complete else "incomplete",
            "convergence": "unverified_single_mesh", "thinning_allowed": False}
