"""Named STEP load cases: screen the same boxes against each independent static run."""
from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
import zipfile
import zlib
from collections import defaultdict
from contextlib import nullcontext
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
    _validate_regions(inp.get("regions"))


def _validate_regions(regions: list) -> None:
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


class _ForceMismatch(ValueError):
    pass


def _check_targets(deck, nodes, elements, sets, parsed, topology, provenance):
    """Replay the generated force distribution, not continuous CAD face coverage."""
    from aieng.simulation.force_balance import _cards
    from aieng.simulation.surface_loads import consistent_weights, facets_within, free_facets

    from .cae_setup_intent import resolve_face_intent

    faces = {f["id"]: f for f in topology["entities"] if f.get("type") == "face"}
    by_face = defaultdict(list)
    for load in parsed:
        hit = resolve_face_intent(topology, load["at"])
        if hit["status"] != "ok" or not hit["face_ids"]:
            raise _ForceMismatch("cannot resolve recorded force target")
        # setup_static splits each group by area, or equally if any area is unknown.
        ids = hit["face_ids"]
        areas = [float(faces[f].get("area") or 0) for f in ids]
        if not all(areas):
            areas = [1] * len(ids)
        total = sum(areas)
        for fid, area in zip(ids, areas):
            by_face[fid].append([load["size"] * c * area / total for c in load["direction"]])

    targets = {}
    for name, members in sets.items():
        if not name.startswith("LOAD_"):
            continue
        entity, = provenance["setup_nsets"][name]
        fid, = provenance["setup_bindings"][entity]
        if fid not in by_face or targets.setdefault(fid, members) != members:
            raise _ForceMismatch("recorded force target disagrees with run bindings")
        # Thin bounds locate axis-aligned planes. For other faces this is only
        # an exclusion test, not proof of membership in a trimmed surface.
        bounds = faces[fid]["bounding_box"]
        if (len(bounds) != 6 or not all(map(_finite, bounds))
                or any(not bounds[i] - 1e-6 <= x <= bounds[i + 3] + 1e-6
                       for n in members for i, x in enumerate(nodes[n]))):
            raise _ForceMismatch("force nodes outside recorded face bounds")
    if targets.keys() != by_face.keys():
        raise _ForceMismatch("missing force target in run bindings")

    free = free_facets(elements)
    expected = defaultdict(float)
    for fid, members in targets.items():
        weights = consistent_weights(facets_within(free, members), nodes)
        if not weights:  # Deck generator's point/line fallback
            weights = dict.fromkeys(members, 1 / len(members))
        for dof, components in enumerate(zip(*by_face[fid]), 1):
            force = math.fsum(components)
            for n, weight in weights.items():
                expected[n, dof] += force * weight

    actual = defaultdict(float)
    for key, fields in _cards(deck):
        if key == "*CLOAD":
            target, dof, value = fields
            for n in ([int(target)] if target.isdigit() else set(sets[target])):
                actual[n, int(dof)] += float(value)
    if any(not math.isclose(expected[k], actual[k], rel_tol=1e-7, abs_tol=1e-6)
           for k in expected.keys() | actual.keys()):
        raise _ForceMismatch("nodal force disagrees with recorded targets")


def _check_force(deck: str, mesh: tuple, loads: list, zf: zipfile.ZipFile, provenance: dict) -> None:
    from aieng.simulation.static_setup_summary import setup_summary

    from .cae_setup_intent import parse_load

    nodes, _, sets = mesh
    summary = setup_summary(deck, nodes, sets)
    if summary["status"] != "available":
        raise _ForceMismatch("cannot verify static deck force")
    actual = summary["concentrated_force"]["total_n"]
    parsed = [parse_load(load) for load in loads]
    for axis, applied in enumerate(actual):
        expected = math.fsum(load["size"] * load["direction"][axis] for load in parsed)
        # Deck rows use eight significant digits or six decimal places. Compare
        # net components so large opposing authored loads cannot inflate tolerance.
        if not math.isclose(expected, applied, rel_tol=1e-7, abs_tol=1e-6):
            raise _ForceMismatch("recorded force or direction disagrees with deck resultant")
    try:
        topology = json.loads(zf.read("geometry/topology_map.json"), object_pairs_hook=_unique_object)
        _check_targets(deck, *mesh, parsed, topology, provenance)
    except _ForceMismatch:
        raise
    except _READ_ERRORS as exc:
        raise _ForceMismatch("cannot verify force target from topology and run bindings") from exc


def _observations(package: Path | zipfile.ZipFile, run_id: str, metrics: dict, regions: list,
                  loads: list | None = None) -> tuple[dict, dict, dict]:
    prefix = f"simulation/runs/{run_id}/"
    with nullcontext(package) if isinstance(package, zipfile.ZipFile) else zipfile.ZipFile(package) as zf:
        raw = {f: zf.read(prefix + f) for f in _RUN_FILES}
        provenance = json.loads(raw["deck_provenance.json"], object_pairs_hook=_unique_object)
        state = "state/revalidation_status.json"
        current = json.loads(zf.read(state)) if state in zf.namelist() else {}
        if (provenance["run_id"] != run_id or type(provenance["geometry_revision"]) is not int
                or provenance["geometry_revision"] != current.get("current_geometry_revision", 0)
                or provenance["solver_input"] != prefix + "solver_input.inp"
                or current.get("requires_revalidation")):
            raise ValueError("Stale deck or pending revalidation")
        record = json.loads(raw["solver_run.json"])
        if (record["run_id"] != run_id or record["state"] != "completed" or record["solved"] is not True
                or record["input_files"] != [prefix + "solver_input.inp"]
                or not isinstance(record["output_files"], list)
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
        mesh = parse_mesh(deck, strict_nsets=loads is not None)
        if loads is not None:
            _check_force(deck, mesh, loads, zf, provenance)

    nodes = mesh[0]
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


_READ_ERRORS = (KeyError, ValueError, TypeError, IndexError, AttributeError, ArithmeticError,
                OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error)
_UNITS = {"stress": "MPa", "displacement": "mm"}


def _unique_object(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _read_loads(loads: list) -> list:
    from .cae_setup_intent import normalize_direction

    if not isinstance(loads, list) or not loads:
        raise ValueError("Missing simultaneous loads")
    result = []
    for load in loads:
        at, force = load["at"], float(load["force_n"])
        selectors = at if isinstance(at, list) else [at]
        direction = load.get("direction", "-Z")
        vector = normalize_direction(direction)
        if (not selectors or not all(isinstance(s, str) and s.strip() for s in selectors)
                or isinstance(load["force_n"], bool) or not math.isfinite(force) or not force
                or not vector or not all(map(_finite, vector)) or not any(vector)
                or isinstance(direction, list) and (len(direction) != 3 or not all(map(_finite, direction)))):
            raise ValueError("Malformed load")
        result.append({"at": at, "force_n": force, "direction": direction})
    return result


def _read_case(zf: zipfile.ZipFile, row: dict, loads: list, boxes: list, verified: dict) -> dict:
    run = row["run_id"]
    if row["status"] != "ok" or not re.fullmatch(r"run_(?:00[1-9]|0[1-9][0-9]|[1-9][0-9]{2,})", run):
        raise ValueError("Failed or invalid run")
    case = {"run_id": run, "simultaneous_loads": loads,
            "stress_peak_singular": row.get("stress_peak", {}).get("singular") is True,
            "large_deformation": row.get("large_deformation", {}).get("large") is True}
    if "reused_from" in row:
        source = verified[row["reused_from"]]
        if ("reused_from" in source or row["solver_execution_performed"] is not False
                or any(case[k] != source[k] for k in case)):
            raise ValueError("Unmatched reused evidence")
        case["reused_from"] = row["reused_from"]
        regions, whole, hashes = source["regions"], source["whole_part"], source["evidence_sha256"]
    else:
        if row["solver_execution_performed"] is not True:
            raise ValueError("No executed run")
        # The index stores unrounded observations, not the pipeline's summary metrics.
        metrics = {"max_von_mises_stress": {"value": round(row["whole_part"]["stress_mpa"], 4), "unit": "MPa"},
                   "max_displacement": {"value": round(row["whole_part"]["displacement_mm"], 6), "unit": "mm"}}
        regions, whole, hashes = _observations(zf, run, metrics, boxes, loads)
    if (row["evidence_sha256"] != hashes or row["whole_part"] != whole or row["regions"] != regions
            or any(not _finite(v) for sample in [row["whole_part"], *row["regions"].values()]
                   for v in sample.values())
            or any(type(sample["node_count"]) is not int for sample in row["regions"].values())):
        raise ValueError("Changed evidence")
    return {**case, "regions": regions, "whole_part": whole, "evidence_sha256": hashes}


def _read_screen(zf: zipfile.ZipFile, record: dict, report: dict) -> None:
    issues = report["issues"]
    expected = record["expected_cases"]
    _names(expected, "expected_cases")
    report["expected_cases"] = expected
    rows = record["cases"]
    _names(list(rows.keys()), "cases")
    # Keep authored loads visible for failed cases, never link an attempted or unverified run.
    for name in sorted(rows):
        try:
            loads = _read_loads(rows[name]["simultaneous_loads"])
        except _READ_ERRORS:
            loads = []
        report["cases"][name] = {"simultaneous_loads": loads}
    if record.get("status") != "ok" or record.get("ok") is not True:
        issues.append("The indexed screen is pending or failed.")
        if record.get("status") != "error":
            return
    if (record["schema_version"] != "1.0" or record["tool"] != "cae.analyze_step"
            or record["units"] != _UNITS or record["convergence"] != "unverified_single_mesh"
            or record["thinning_allowed"] is not False):
        raise ValueError("Invalid screen")
    geometry = _geometry(zf)
    state = "state/revalidation_status.json"
    current = json.loads(zf.read(state)) if state in zf.namelist() else {}
    if (type(record["geometry_revision"]) is not int or type(geometry["geometry_revision"]) is not int
            or geometry["geometry_revision"] < 0 or current.get("requires_revalidation", False) is not False
            or any(record[k] != v for k, v in geometry.items())):
        issues.append("Geometry changed or requires revalidation.")
        return
    boxes = record.get("regions")
    try:
        _validate_regions(boxes)
    except ValueError:
        issues.append("Regional checks require named boxes with valid bounds in mm.")
        return
    for key, label in (("allowable_mpa", "stress allowable (MPa)"),
                       ("displacement_limit_mm", "displacement limit (mm)")):
        value = record.get(key)
        if not _finite(value) or value <= 0:
            issues.append(f"Missing or invalid {label}.")
        else:
            report[key] = value
    allowable, limit = report["allowable_mpa"], report["displacement_limit_mm"]
    if allowable is None or limit is None:
        return
    missing = [n for n in expected if n not in rows]
    if missing:
        issues.append("Missing cases: " + ", ".join(missing))

    # Validate direct solves before aliases; one run cannot back two independent solves.
    verified = {}
    owners = {}
    for name, row in rows.items():
        if isinstance(row, dict) and "reused_from" not in row and isinstance(row.get("run_id"), str):
            owners.setdefault(row["run_id"], []).append(name)
    for name in sorted(rows, key=lambda n: isinstance(rows[n], dict) and "reused_from" in rows[n]):
        row = rows[name]
        try:
            loads = report["cases"][name]["simultaneous_loads"]
            if not loads or len(owners[row["run_id"]]) != 1:
                raise ValueError("Invalid loads or ambiguous run")
            verified[name] = _read_case(zf, row, loads, boxes, verified)
        except _ForceMismatch as exc:
            issues.append(f"{name}: {exc} for {row['run_id']}. Check simultaneous loads and rerun.")
        except _READ_ERRORS:
            issues.append(f"{name}: failed, missing or inconsistent run evidence.")

    # Insertion order breaks equal maxima in _envelope. Never use ZIP or solve order.
    cases = {name: verified.get(name, {}) for name in sorted(rows)}
    report["evaluated_cases"] = sorted(verified)
    report["cases"].update(verified)
    whole = _envelope(cases, missing, allowable, limit)
    regions = [_envelope(cases, missing, allowable, limit, box) for box in boxes]
    report.update(whole_part=whole, regions=regions)
    for region in regions:
        if region["missing_evidence"]:
            issues.append(f"{region['name']}: missing regional evidence.")
    if not issues:
        report.update(status="ok", verdict=whole["verdict"])


def read_case_screen(package: Path) -> dict | None:
    """Rebuild the indexed screen only. Unverified means within limits on this mesh, never strength verification."""
    report = {"status": "incomplete", "verdict": "incomplete", "issues": [], "evidence_path": None,
              "expected_cases": [], "evaluated_cases": [], "cases": {}, "whole_part": {}, "regions": [],
              "allowable_mpa": None, "displacement_limit_mm": None, "units": _UNITS.copy(),
              "convergence": "unverified_single_mesh", "thinning_allowed": False}
    try:
        with zipfile.ZipFile(package) as zf:
            if "manifest.json" not in zf.namelist():
                return None
            manifest = json.loads(zf.read("manifest.json"), object_pairs_hook=_unique_object)
            results = manifest.get("resources", {}).get("results", {})
            if "step_load_cases" not in results:
                return None
            path = results["step_load_cases"]
            if not re.fullmatch(r"results/step_load_cases/[A-Za-z0-9_-]+\.json", path):
                raise ValueError("Invalid index")
            report["evidence_path"] = path
            if len(set(zf.namelist())) != len(zf.namelist()):
                raise ValueError("Ambiguous package members")
            record = json.loads(zf.read(path), object_pairs_hook=_unique_object)
            # Reject non-finite JSON and unpaired surrogates before projecting text into the report.
            json.dumps(record, ensure_ascii=False, allow_nan=False).encode()
            _read_screen(zf, record, report)
    except _READ_ERRORS:
        report["issues"].append("Missing or malformed STEP screen evidence.")
    return report
