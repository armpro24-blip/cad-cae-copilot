"""Conditional clearance screen from a trusted AIENG linear-static run."""
from __future__ import annotations

import hashlib
import json
import math
import tempfile
import zipfile
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from aieng.converters.assembly_interface_resolution import _screen_loaded_clearance
from aieng.simulation.field_region_extractor import _deck_matches_frd_mesh, _extract_node_coords_from_frd
from aieng.simulation.frd_result_extractor import parse_frd_steps
from aieng.simulation.surface_loads import parse_mesh


def _read_run(package: Path, run_id: str, load_case_id: str):
    prefix = f"simulation/runs/{run_id}/"
    inp = prefix + "solver_input.inp"
    out = prefix + "outputs/result.frd"
    with zipfile.ZipFile(package) as z:
        if len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("Ambiguous duplicate package members")
        provenance = json.loads(z.read(prefix + "deck_provenance.json"))
        state = "state/revalidation_status.json"
        current = json.loads(z.read(state)) if state in z.namelist() else {}
        revision = provenance["geometry_revision"]
        if (provenance["run_id"] != run_id or provenance["solver_input"] != inp
                or type(revision) is not int or revision != current.get("current_geometry_revision", 0)
                or current.get("requires_revalidation")):
            raise ValueError("Stale deck or pending revalidation")
        run = json.loads(z.read(prefix + "solver_run.json"))
        log = z.read(prefix + "solver_log.txt")
        if (run["run_id"] != run_id or run["state"] != "completed" or run["solved"] is not True
                or run["return_code"] != 0 or run["errors"] or run["converged"] is False
                or run["solver"] != "CalculiX" or run["analysis_type"] != "static"
                or run["input_files"] != [inp] or not isinstance(run["output_files"], list)
                or out not in run["output_files"] or b"Job finished" not in log or b"*ERROR" in log):
            raise ValueError("Expected a successful static CalculiX solve")
        metrics = json.loads(z.read("results/computed_metrics.json"))
        source = metrics["metrics_source"]
        case, = metrics["load_cases"]
        if (source["run_id"] != run_id or source["source_files"] != [out]
                or case["id"] != load_case_id):
            raise ValueError("Latest extracted metrics do not match this run and load case")
        peak = case["metrics"]["max_displacement"]
        deck = z.read(inp).decode()
        raw = z.read(out)

    cards = [s.strip().upper().replace(" ", "") for s in deck.splitlines()
             if s.strip().startswith("*") and not s.strip().startswith("**")]
    allowed = {"*HEADING", "*NODE", "*ELEMENT", "*SOLIDSECTION", "*NSET", "*ELSET",
               "*MATERIAL", "*DENSITY", "*ELASTIC", "*BOUNDARY", "*STEP", "*STATIC",
               "*CLOAD", "*DLOAD", "*NODEFILE", "*ELFILE", "*ENDSTEP"}
    keywords = [card.split(",")[0] for card in cards]
    if (not set(keywords) <= allowed or any("NLGEOM" in card for card in cards)
            or keywords.count("*STEP") != 1 or keywords.count("*STATIC") != 1
            or "*ELASTIC" not in keywords or not {"*CLOAD", "*DLOAD"}.intersection(keywords)):
        raise ValueError("Expected a single linear elastic free-motion deck")
    nodes, _, _ = parse_mesh(deck)
    if not raw.rstrip().endswith(b"9999"):
        raise ValueError("Incomplete FRD")
    with tempfile.TemporaryDirectory() as tmp:
        frd = Path(tmp) / "result.frd"
        frd.write_bytes(raw)
        fields = parse_frd_steps(frd)
        coords = _extract_node_coords_from_frd(frd)
    if "DISP" not in fields or any(
        len(blocks) != 1 or not (step := blocks[0]["step"])
        or (step["analysis_code"], step["step_number"], step["value"]) != (0, 1, 1.0)
        for blocks in fields.values()
    ):
        raise ValueError("Expected one static FRD displacement step")
    disp = fields["DISP"][0]
    if (not nodes or nodes.keys() != coords.keys() or nodes.keys() != disp["node_data"].keys()
            or not all(math.isfinite(x) for mesh in (coords, nodes) for p in mesh.values() for x in p)
            or not _deck_matches_frd_mesh(deck, set(nodes), coords)):
        raise ValueError("Incomplete or mismatched mesh and displacement field")
    axes = [disp["components"].index(c) for c in ("D1", "D2", "D3")]
    motion = {}
    for node, row in disp["node_data"].items():
        if any(i >= len(row) or row[i] is None or not math.isfinite(row[i]) for i in axes):
            raise ValueError(f"Incomplete displacement at node {node}")
        motion[node] = tuple(row[i] for i in axes)
    maximum = max(math.hypot(*v) for v in motion.values())
    if not 0 < maximum < math.inf or peak["unit"] != "mm" or peak["value"] != round(maximum, 6):
        raise ValueError("Missing or inconsistent peak displacement")
    return nodes, motion, f"{out} revision {revision} SHA256 {hashlib.sha256(raw).hexdigest()}"


def screen_loaded_clearance(
    package: Path, *, run_id: str, load_case_id: str,
    surface_a: Collection[int], surface_b: Collection[int], normal: Sequence[float],
    gap_mm: float, gap_tolerance_mm: float, load_fraction: float, model_fraction: float,
) -> dict[str, Any]:
    """Screen a declared planar gap from a completed cae.run_solver package.

    Use a trusted, freshly generated, single-step linear elastic free-motion
    solve (mm, global XYZ, no contact, proportional loading, latest extracted
    metrics). Supply all node IDs on each opposing planar face and a normal
    pointing from A to B. The nominal gap must match the undeformed planes.
    The worst nodal approach uses independent extrema; predicted closure
    need not mean contact at coincident locations. Fractional +/- allowances
    on load and modeled relative motion multiply. Include discretization and
    geometry effects in the model allowance; these are not certified bounds.

    Pass parameters={"loaded_clearance": result["loaded_clearance"]["evidence"]}
    to define_assembly_mate for that same clearance. Recompute after changes:
    run checks cannot authenticate artifacts, selection coverage or applicability
    to another assembly. Missing/invalid evidence raises; no deck is executed.
    """
    if any(not isinstance(s, str) or not s.strip() for s in (run_id, load_case_id)):
        raise ValueError("Specify a run and load case")
    axis = _check_faces(surface_a, surface_b, normal, gap_mm, gap_tolerance_mm,
                        load_fraction, model_fraction)
    nodes, motion, source = _read_run(package, run_id, load_case_id)
    return _relative_motion(nodes, motion, surface_a, surface_b, axis, gap_mm, gap_tolerance_mm,
                            load_fraction, model_fraction, load_case_id, source)


def _check_faces(surface_a, surface_b, normal, gap_mm, gap_tolerance_mm, load_fraction, model_fraction):
    for value, high in ((gap_mm, math.inf), (gap_tolerance_mm, math.inf),
                        (load_fraction, 1), (model_fraction, 1)):
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= high:
            raise ValueError("Expected nonnegative finite mm values and fractions in [0, 1]")
    if gap_mm == 0:
        raise ValueError("Expected positive nominal clearance")
    if (not isinstance(normal, Sequence) or len(normal) != 3 or any(type(x) not in (int, float) for x in normal)
            or not 0 < math.hypot(*normal) < math.inf):
        raise ValueError("Expected a finite nonzero XYZ normal")
    length = math.hypot(*normal)
    axis = tuple(x / length for x in normal)
    for side in (surface_a, surface_b):
        if not isinstance(side, Collection) or not side or any(type(n) is not int or n <= 0 for n in side):
            raise ValueError("Expected nonempty surface node sets")
    if set(surface_a).intersection(surface_b):
        raise ValueError("Surface node sets must be disjoint")
    return axis


def _relative_motion(nodes, motion, surface_a, surface_b, axis, gap_mm, gap_tolerance_mm,
                     load_fraction, model_fraction, load_case_id, source):
    if not set(surface_a).union(surface_b) <= nodes.keys() & motion.keys():
        raise ValueError("Unknown surface node")

    def project(vector):
        if len(vector) != 3 or not all(math.isfinite(x) for x in vector):
            raise ValueError("Expected finite XYZ coordinates and motion")
        return math.fsum(x * d for x, d in zip(vector, axis))

    a = [project(nodes[n]) for n in surface_a]
    b = [project(nodes[n]) for n in surface_b]
    if (min(b) <= max(a) or not math.isclose(min(b) - max(a), gap_mm, abs_tol=1e-8)
            or not math.isclose(max(b) - min(a), gap_mm, abs_tol=1e-8)):
        raise ValueError("Surface planes disagree with gap or normal")
    approach = max(project(motion[n]) for n in surface_a) - min(project(motion[n]) for n in surface_b)
    if not math.isfinite(approach):
        raise ValueError("Nonfinite relative motion")
    return _screen_approach(approach, gap_mm, gap_tolerance_mm, load_fraction, model_fraction,
                            load_case_id, f"{source}; max(A) - min(B) projected onto {axis}")


def _screen_approach(approach, gap_mm, gap_tolerance_mm, load_fraction, model_fraction,
                     load_case_id, source):
    closing = max(0.0, approach)
    evidence = {
        "minimum_surface_gap_mm": gap_mm, "gap_tolerance_mm": gap_tolerance_mm,
        "relative_closing_min_mm": closing * (1 - load_fraction) * (1 - model_fraction),
        "relative_closing_max_mm": closing * (1 + load_fraction) * (1 + model_fraction),
        "load_envelope": f"{load_case_id}: load +/-{load_fraction} fractional, model +/-{model_fraction} fractional",
        "source": source,
    }
    return {"free_closing_mm": closing, "loaded_clearance": _screen_loaded_clearance({"loaded_clearance": evidence})}
