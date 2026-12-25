"""Read-only loaded-face displacement review of archived CalculiX runs."""
from __future__ import annotations

import json
import math
import re
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

from ..cae_run_comparison import RUNS_PREFIX, _active_geometry, _geometry_link, _revision, _run_id_of
from .archived_forces import _mesh
from .deck_generator import _setup_bindings, _setup_nsets
from .displacement_peak import _check_static, _member, _peak
from .force_balance import force_balance
from .frd_result_extractor import parse_frd_steps
from .scoped_measurements import _StaticResults, _require
from .solver_warnings import run_warnings

_ID = re.compile(r"run_[0-9]{3}")
_UNKNOWN = "insufficient_evidence"
_ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError,
           OSError, zipfile.BadZipFile, RuntimeError)


def _record(package, member):
    def unique(pairs):
        result = dict(pairs)
        _require(len(result) == len(pairs), f"Duplicate JSON key in {member}")
        return result

    data = json.loads(_member(package, member), object_pairs_hook=unique)
    _require(isinstance(data, dict), f"Invalid {member}")
    return data


def _current(package, manifest):
    units = manifest["units"]
    _require(units.get("length") == "mm" and units.get("force") == "N"
             and units.get("stress") == "MPa", "Expected mm, N and MPa units")
    status = _record(package, "state/revalidation_status.json")
    revision, pending, validator = _active_geometry(package)
    _require(revision is not None and pending is False and validator and _ID.fullmatch(validator)
             and f"{RUNS_PREFIX}{validator}/solver_run.json" in package.namelist()
             and status.get("geometry_modified") is False
             and status.get("last_validated_geometry_revision") == revision,
             "Stale or unvalidated current geometry")
    mapping = _record(package, "simulation/cae_mapping.json")
    bindings, sets = _setup_bindings(mapping), _setup_nsets(mapping, [])
    _require(len(bindings) == len(sets) == len(mapping["mappings"])
             and all(m.get("mapping_status") == "mapped" for m in mapping["mappings"]),
             "Missing or ambiguous current setup mappings")
    topology = _record(package, "geometry/topology_map.json")["entities"]
    faces = [e["id"] for e in topology if e["type"] == "face"]
    _require(all(len(ids) == 1 and faces.count(ids[0]) == 1 for ids in bindings.values()),
             "Expected one unambiguous topology face per binding")
    boxes = {e["id"]: e["bounding_box"] for e in topology if e["type"] == "face"}
    return revision, bindings, sets, boxes


def _measure(package, run_id, current, component, limit):
    revision, bindings, sets, boxes = current
    _require(_ID.fullmatch(run_id), "Unsupported archive run ID")
    prefix = f"{RUNS_PREFIX}{run_id}/"
    provenance = _record(package, prefix + "deck_provenance.json")
    solver = _record(package, prefix + "solver_run.json")
    recorded = _revision(provenance.get("geometry_revision"))
    _require(recorded is not None, f"Missing or invalid geometry revision (active revision {revision})")
    _require(recorded <= revision, f"Unknown geometry relation: stale metadata or future revision {recorded} "
                                   f"(active revision {revision})")
    _require(solver.get("solver") == "CalculiX" and solver.get("analysis_type") == "static"
             and solver.get("state") == solver.get("status", "completed") == "completed"
             and solver.get("solved") is True and type(solver.get("return_code")) is int
             and solver["return_code"] == 0 and not solver.get("errors")
             and (solver.get("converged") is None or solver["converged"] is True),
             "No completed static CalculiX solve")
    path = prefix + "outputs/result.frd"
    if recorded == revision:
        deck = _member(package, prefix + "solver_input.inp").decode()
        raw = _member(package, path)
    link = _geometry_link(package, dict(run_id=run_id, frd_member=path,
                                        geometry_relation="older" if recorded < revision else "same_revision",
                                        analysis_type="static", solver_executed=True))
    if recorded < revision:
        _require(link["status"] == "matched" and link["matches_current_step"] is False
                 and "geometry/source.step" in link["matching_step_members"],
                 link.get("reason", "Cannot verify a distinct source STEP for this revision"))
        raise ValueError(f"Older geometry revision {recorded}: verified link to geometry/source.step; "
                         f"not active revision {revision} ({link['current_step_member']})")
    _require(link["status"] == "matched" and link["matches_current_step"] is True,
             link.get("reason", "Missing STEP, deck or result integrity link"))
    _require(provenance.get("setup_bindings") == bindings and provenance.get("setup_nsets") == sets,
             "Stale or missing setup bindings or node sets")
    names = sorted(name for name in sets if name.startswith("LOAD_"))
    _require(names and all(len(sets[name]) == 1 for name in names),
             "Missing or ambiguous load sets")
    _check_static(deck)
    with tempfile.TemporaryDirectory() as tmp:
        frd = Path(tmp) / "result.frd"
        frd.write_bytes(raw)
        _, coords, lines = _peak(frd)
        try:
            _mesh(deck, coords, lines)
        except (ValueError, IndexError) as exc:
            raise ValueError("Invalid or inconsistent deck/FRD mesh or step") from exc
        results = _StaticResults(deck)
        rf = parse_frd_steps(frd).get("FORC", [])
        # The general parser can inherit a previous field's step when a header is missing.
        headers = [i for i, line in enumerate(lines) if re.match(r"\s*-4\s+FORC\b", line, re.I)]
        _require(len(headers) == len(rf) == 1 and not rf[0].get("invalid_block")
                 and lines[headers[0] - 1].lstrip().startswith("100C")
                 and lines[headers[0] - 1][24:36].strip() == str(len(coords))
                 and lines[headers[0]].split()[2:3] == [str(len(rf[0]["components"]))]
                 and rf[0]["components"] in (["F1", "F2", "F3"], ["F1", "F2", "F3", "ALL"]),
                 "Missing or ambiguous final reaction records")
        balance = force_balance(deck, rf, load_set_names=names)
        _require(balance["status"] == "balanced",
                 balance.get("reason", "Force or moment equilibrium failed"))
        forces = balance.get("load_sets_n")
        _require(forces and forces == balance.get("uniform_face_loads_n")
                 and all(any(force) for force in forces.values()),
                 balance.get("load_sets_reason", "Incomplete or unsupported uniform face load sets"))
        faces = []
        for name in names:
            target, = sets[name]
            box = boxes[bindings[target][0]]
            _require(len(box) == 6 and all(
                box[i] - 1e-6 <= x <= box[i + 3] + 1e-6
                for n in results._sets[name] for i, x in enumerate(results._nodes[n])
            ), f"{name} outside bound topology face")
            face = results._face_displacement(
                frd, path, set(results._sets[name]), target, bindings[target], component
            )
            upper = face["bernstein_upper_bound"]
            _require(math.isfinite(upper), "Nonfinite displacement bound")
            status = "fail" if face["sampled_max"] > limit else "pass" if upper <= limit else _UNKNOWN
            faces.append(dict(face, run_id=run_id, geometry_revision=revision, nset=name,
                              force_n=forces[name], status=status))
    warnings = run_warnings(package, prefix + "solver_log.txt", solver.get("warnings"))
    return dict(run_id=run_id, faces=faces, equilibrium=balance, warnings=warnings, **_verdict(faces))


def _verdict(items):
    if any(item["status"] == "fail" for item in items):
        return dict(status="fail", reason="Verified loaded-face nodal displacement exceeds limit")
    if items and all(item["status"] == "pass" for item in items):
        return dict(status="pass", reason="All loaded-face upper bounds within limit")
    reason = ("Incomplete run evidence; see run reasons" if any(not r.get("faces", True) for r in items)
              else "Nodal peak within limit but whole-face upper bound exceeds it")
    return dict(status=_UNKNOWN, reason=reason)


def review_load_envelope(package_path: str | Path, *, component: str, limit_mm: float,
                         run_ids: list[str] | None = None) -> dict:
    """Check absolute global component displacement on each requested archived loaded FE face."""
    _require(isinstance(package_path, (str, Path)) and package_path, "Expected package path")
    _require(isinstance(component, str) and component in ("Ux", "Uy", "Uz"), "Expected component Ux, Uy or Uz")
    _require(type(limit_mm) in (float, int) and 0 < limit_mm < math.inf,
             "Expected finite positive limit_mm")
    if run_ids is not None:
        _require(isinstance(run_ids, list) and run_ids
                 and all(isinstance(r, str) and _ID.fullmatch(r) for r in run_ids)
                 and len(run_ids) == len(set(run_ids)), "Expected a nonempty unique list of run_### IDs")
    archived = set()
    rows = []
    error = None
    try:
        with zipfile.ZipFile(Path(package_path)) as package:
            files = package.namelist()
            archived.update(r for n in files if (r := _run_id_of(n)))
            for name, count in Counter(files).items():
                _require(count == 1, f"Duplicate archive member: {name}")
            manifest = _record(package, "manifest.json")
            declared = manifest.get("resources", {}).get("simulation", {}).get("runs", {})
            _require(isinstance(declared, dict), "Invalid manifest run index")
            archived.update(declared)
            current = _current(package, manifest)
            for run_id in sorted(run_ids or archived):
                try:
                    rows.append(_measure(package, run_id, current, component, limit_mm))
                except _ERRORS as exc:
                    rows.append(dict(run_id=run_id, status=_UNKNOWN, faces=[],
                                     reason=str(exc) or "Invalid run records"))
    except _ERRORS as exc:
        error = str(exc) or "Invalid package records"
        rows = [dict(run_id=r, status=_UNKNOWN, faces=[], reason=error)
                for r in sorted(run_ids or archived)]
    verdict = _verdict(rows)
    if error or not rows:
        verdict["reason"] = error or "No archived runs"
    faces = [face for row in rows for face in row["faces"]]
    key = "sampled_max" if verdict["status"] == "fail" else "bernstein_upper_bound"
    governing = max(faces, key=lambda face: face[key], default=None)
    return dict(**verdict, component=component, limit_mm=limit_mm, runs=rows,
                excluded_run_ids=sorted(archived.difference(run_ids or archived)),
                governing=governing, governing_metric=key,
                scope="Absolute global component on static loaded faces of requested archived FE meshes",
                limitations=["Archived field precision; no mesh convergence or overall safety claim.",
                             "Governing face is among measured faces only; bounds are not exact peaks."])
