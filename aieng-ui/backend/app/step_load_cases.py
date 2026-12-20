"""Named STEP load cases: screen the same boxes against each independent static run."""
from __future__ import annotations

import hashlib
import json
import math
import tempfile
import zipfile
from pathlib import Path
from uuid import uuid4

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


def _geometry(zf: zipfile.ZipFile) -> dict:
    from .simulation_runner import GEOMETRY_STEP_MEMBERS

    state = "state/revalidation_status.json"
    current = json.loads(zf.read(state)) if state in zf.namelist() else {}
    source = "geometry/source.step"
    meshed = next((m for m in GEOMETRY_STEP_MEMBERS if m in zf.namelist() and zf.getinfo(m).file_size), source)
    return {"geometry_revision": current.get("current_geometry_revision", 0),
            "geometry_sha256": {m: hashlib.sha256(zf.read(m)).hexdigest() for m in {source, meshed}},
            "meshed_step": meshed}


_RUN_FILES = ("deck_provenance.json", "solver_run.json", "solver_input.inp", "outputs/result.frd")


def _observations(package: Path, run_id: str, metrics: dict, regions: list) -> tuple[dict, dict, dict]:
    prefix = f"simulation/runs/{run_id}/"
    with zipfile.ZipFile(package) as zf:
        raw = {f: zf.read(prefix + f) for f in _RUN_FILES}
        provenance = json.loads(raw["deck_provenance.json"])
        state = "state/revalidation_status.json"
        current = json.loads(zf.read(state)) if state in zf.namelist() else {}
        if (provenance["run_id"] != run_id or provenance["geometry_revision"] != current.get("current_geometry_revision", 0)
                or provenance["solver_input"] != prefix + "solver_input.inp"
                or current.get("requires_revalidation")):
            raise ValueError("Stale deck or pending revalidation")
        record = json.loads(raw["solver_run.json"])
        if (record["run_id"] != run_id or record["state"] != "completed" or record["solved"] is not True
                or record["input_files"] != [prefix + "solver_input.inp"]
                or prefix + "outputs/result.frd" not in record["output_files"]):
            raise ValueError("Missing, failed or mismatched solve")
        deck = raw["solver_input.inp"].decode()
        stress = metrics["max_von_mises_stress"]
        displacement = metrics["max_displacement"]
        if stress["unit"] != "MPa" or displacement["unit"] != "mm":
            raise ValueError("Expected MPa and mm")
        with tempfile.TemporaryDirectory() as tmp:
            frd = Path(tmp) / "result.frd"
            frd.write_bytes(raw["outputs/result.frd"])
            vm, fields = verified_static_fields(frd, stress["value"], deck)
        hashes = {prefix + f: hashlib.sha256(data).hexdigest() for f, data in raw.items()}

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
    return observations, {"stress_mpa": max(vm.values()), "displacement_mm": max(norms.values())}, hashes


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


def _screen(inp: dict, package: Path, setup_input: dict, pipeline_input: dict, geometry: dict) -> dict:
    """Solve distinct loads on one import; compare nodal maxima by fraction of limit."""
    from .runtime import invoke_tool

    cases = {}
    solved = {}
    count = 0
    last_run_id = None
    last_setup_case = None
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
        last_setup_case = name
        with zipfile.ZipFile(package) as zf:
            run_id = next_run_id(set(zf.namelist()))
        out = invoke_tool("cae.run_simulation_pipeline", {**pipeline_input, "run_id": run_id})
        executed = out.get("solver_execution_performed") is True
        count += int(executed)
        if executed:
            last_run_id = run_id
        row.update(run_id=run_id, solver_execution_performed=executed)
        if (not executed or out.get("status") != "ok" or out.get("ok") is not True
                or out.get("run_id") != run_id or out.get("project_id") != pipeline_input["project_id"]):
            row.update(stopped_at="analysis", code=out.get("code"), message=out.get("message"))
            continue
        try:
            metrics = out["metrics"]["load_case_001"]
            observations, whole, hashes = _observations(package, run_id, metrics, inp["regions"])
        except (KeyError, ValueError, TypeError, IndexError, OSError, zipfile.BadZipFile) as exc:
            row.update(stopped_at="evidence", message=f"{type(exc).__name__}: {exc}")
            continue
        row.update(status="ok", regions=observations, whole_part=whole, metrics=metrics,
                   convergence="unverified_single_mesh", evidence_sha256=hashes)
        for field in ("mesh", "stress_peak", "large_deformation"):
            if field in out:
                row[field] = out[field]
        solved[key] = name

    # Later setup/solve calls rewrite the same ZIP. Check earlier evidence survived.
    with zipfile.ZipFile(package) as zf:
        state = "state/revalidation_status.json"
        names = set(zf.namelist())
        stale = ("geometry/source.step" not in names or _geometry(zf) != geometry
                 or (state in names and json.loads(zf.read(state)).get("requires_revalidation")))
        for name, row in cases.items():
            if row["status"] != "ok":
                continue
            if stale or any(m not in names or hashlib.sha256(zf.read(m)).hexdigest() != digest
                            for m, digest in row["evidence_sha256"].items()):
                cases[name] = {k: row[k] for k in ("run_id", "setup", "solver_execution_performed", "reused_from")
                               if k in row}
                cases[name].update(status="error", stopped_at="evidence", message="Evidence changed during analysis")

    missing = [n for n in inp["expected_cases"] if n not in cases]
    limits = inp["allowable_mpa"], inp["displacement_limit_mm"]
    whole_part = _envelope(cases, missing, *limits)
    regions = [_envelope(cases, missing, *limits, box) for box in inp["regions"]]
    complete = not any(r["missing_evidence"] for r in regions)
    return {"ok": complete, "status": "ok" if complete else "error", "solve_count": count,
            "last_run_id": last_run_id, "last_setup_case": last_setup_case,
            "cases": cases, "expected_cases": inp["expected_cases"], "missing_cases": missing,
            "regions": regions, "units": {"stress": "MPa", "displacement": "mm"},
            "whole_part": whole_part, "verdict": whole_part["verdict"] if complete else "incomplete",
            "convergence": "unverified_single_mesh", "thinning_allowed": False}


def analyze_cases(inp: dict, package: Path, setup_input: dict, pipeline_input: dict) -> dict:
    """Index each named screen in manifest.resources.results.step_load_cases."""
    from .project_io import write_json_artifact_to_package

    path = f"results/step_load_cases/{uuid4().hex}.json"
    with zipfile.ZipFile(package) as zf:
        geometry = _geometry(zf)
    cases = {}
    for spec in inp["load_cases"]:
        loads = spec["load"] if isinstance(spec["load"], list) else [spec["load"]]
        cases[spec["name"]] = {"simultaneous_loads": [
            {k: load[k] for k in ("at", "force_n", "direction") if k in load} for load in loads]}
    record = {
        "schema_version": "1.0", "tool": "cae.analyze_step", **geometry,
        "status": "pending", "verdict": "incomplete", "thinning_allowed": False,
        "expected_cases": inp["expected_cases"], "cases": cases,
        "fix": inp.get("fix"), "fixed_dofs": [1, 2, 3],
        "material": inp["material"] if isinstance(inp.get("material"), str) else "explicit",
        "allowable_mpa": inp["allowable_mpa"], "displacement_limit_mm": inp["displacement_limit_mm"],
        "regions": [{k: r[k] for k in ("name", "min_mm", "max_mm")} for r in inp["regions"]],
        "readback": (
            "Historical single-mesh screen, never a pass or permission to thin. Cases are independent; "
            "forces within a case act together (N; default -Z). Resolved material uses MPa and tonne/mm^3. "
            "Regions are closed undeformed mm boxes; nodal von Mises and displacement magnitude compete "
            "by fraction of limit. Follow governing_case to cases, not last_run_id or the current setup. "
            "Require status ok, matching current_geometry_revision in state/revalidation_status.json "
            "(default 0), no pending revalidation, "
            "and all geometry_sha256 and evidence_sha256 ZIP members present and matching; otherwise incomplete."
        ),
    }
    # Publish before touching the setup: interruption must not leave the previous batch as latest.
    write_json_artifact_to_package(package, path, record, result_resource="step_load_cases", overwrite=False)
    result = _screen(inp, package, setup_input, pipeline_input, geometry)
    for name, row in result["cases"].items():
        # Never copy pipeline diagnostics (local paths), package paths or arbitrary load metadata.
        cases[name].update({k: row[k] for k in (
            "status", "solver_execution_performed", "stopped_at", "run_id", "reused_from",
            "regions", "whole_part", "evidence_sha256", "stress_peak", "large_deformation") if k in row})
        if row.get("stopped_at") == "analysis":
            # A refused pipeline may leave no run directory; that ID may be used later.
            cases[name]["attempted_run_id"] = cases[name].pop("run_id")
        if "setup" in row:
            cases[name]["setup"] = {k: row["setup"][k] for k in ("resolved", "load_share_basis")}
    record.update({k: v for k, v in result.items() if k != "cases"})
    write_json_artifact_to_package(package, path, record, result_resource="step_load_cases")
    return {**result, "evidence_path": path}
