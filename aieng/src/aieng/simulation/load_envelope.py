"""Read-only loaded-face displacement review of archived CalculiX runs."""
from __future__ import annotations

import json
import math
import re
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np

from ..cae_run_comparison import (
    RUNS_PREFIX, _active_geometry, _deck_geometry, _geometry_link, _revision, _run_id_of,
)
from .archived_forces import _mesh
from .deck_generator import _setup_bindings, _setup_nsets
from .displacement_peak import _check_static, _member, _peak
from .force_balance import force_balance
from .frd_result_extractor import _static_model, parse_frd_steps
from .scoped_measurements import _StaticResults, _require
from .solver_warnings import run_warnings

_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_UNKNOWN = "insufficient_evidence"
_OMITTED = object()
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
            mesh = _mesh(deck, coords, lines)
        except (ValueError, IndexError) as exc:
            raise ValueError("Invalid or inconsistent deck/FRD mesh or step") from exc
        results = _StaticResults(deck, mesh=mesh)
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
                 and any(any(force) for force in forces.values()),
                 balance.get("load_sets_reason", "Incomplete or unsupported uniform face load sets"))
        values = results._displacements(frd)
        faces = []
        for name in names:
            target, = sets[name]
            box = boxes[bindings[target][0]]
            _require(len(box) == 6 and all(
                box[i] - 1e-6 <= x <= box[i + 3] + 1e-6
                for n in results._sets[name] for i, x in enumerate(results._nodes[n])
            ), f"{name} outside bound topology face")
            face = results._archived_face(
                values, path, set(results._sets[name]), target, bindings[target], component
            )
            faces.append(dict(face, run_id=run_id, geometry_revision=revision, nset=name,
                              force_n=forces[name], status=_face_status(face, limit)))
    warnings = run_warnings(package, prefix + "solver_log.txt", solver.get("warnings"))
    row = dict(run_id=run_id, faces=faces, equilibrium=balance, warnings=warnings,
               geometry_link=link, static_model=_static_model(prefix, deck, *mesh),
               setup_bindings=provenance["setup_bindings"], setup_nsets=provenance["setup_nsets"],
               **_deck_geometry(package, run_id, provenance), **_verdict(faces))
    return row, (deck, results, values, link["mesh_sha256"])


def _face_status(face, limit):
    upper = face["bernstein_upper_bound"]
    _require(math.isfinite(upper), "Nonfinite displacement bound")
    return "fail" if face["sampled_max"] > limit else "pass" if upper <= limit else _UNKNOWN


def _verdict(items, failure="Verified loaded-face nodal displacement exceeds limit"):
    if any(item["status"] == "fail" for item in items):
        return dict(status="fail", reason=failure)
    if items and all(item["status"] == "pass" for item in items):
        return dict(status="pass", reason="All loaded-face upper bounds within limit")
    reason = ("Incomplete run evidence; see run reasons" if any(not r.get("faces", True) for r in items)
              else "Nodal peak within limit but whole-face upper bound exceeds it")
    return dict(status=_UNKNOWN, reason=reason)


def _linear_model(deck):
    """Conservatively compare generated models, excluding only heading and force rows."""
    blocks = {}
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            card = line.upper().replace(" ", "")
            _require(card not in blocks, f"Repeated model card {card}")
            blocks[card] = []
        else:
            _require(blocks, "Unexpected data before model")
            blocks[card].append(line)

    # _mesh checked mesh/set records, force_balance checked zero boundaries and
    # every CLOAD row against the generated area weights of the corresponding set.
    section = next((k for k in blocks if k.startswith("*SOLIDSECTION,")), "")
    match = re.fullmatch(r"\*SOLIDSECTION,ELSET=EALL,MATERIAL=([A-Z_][A-Z_0-9-]*)", section)
    _require(match and not blocks[section], "Expected one solid section covering EALL")
    material = "*MATERIAL,NAME=" + match[1]
    step = next((k for k in blocks if k.startswith("*STEP")), "")
    nsets = [k for k in blocks if k.startswith("*NSET,")]
    expected = ["*HEADING", "*NODE", "*ELEMENT,TYPE=C3D10,ELSET=EALL", section, *nsets,
                material, "*ELASTIC"]
    if "*DENSITY" in blocks:
        expected.append("*DENSITY")
        density, = blocks["*DENSITY"]
        _require(0 < float(density) < math.inf, "Invalid density")
    expected.extend(["*BOUNDARY", step, "*STATIC", "*CLOAD", "*NODEFILE", "*ELFILE", "*ENDSTEP"])
    _require(list(blocks) == expected and not blocks[material] and not blocks[step]
             and not blocks["*ENDSTEP"] and len(blocks["*STATIC"]) == 1
             and [s.replace(" ", "").upper() for s in blocks["*NODEFILE"]] == ["U,RF"]
             and blocks["*ELFILE"] == ["S"], "Unsupported linear static deck or options")
    elastic, = blocks["*ELASTIC"]
    modulus, poisson = map(float, elastic.split(","))
    _require(0 < modulus < math.inf and -1 < poisson < 0.5, "Invalid isotropic elasticity")
    del blocks["*HEADING"], blocks["*CLOAD"]
    return blocks


def _governing(faces, status):
    key = "sampled_max" if status == "fail" else "bernstein_upper_bound"
    return dict(governing=max(faces, key=lambda face: face[key], default=None), governing_metric=key)


def _predict(rows, basis, force, component, limit, min_share_fraction):
    for row in rows:
        _require(len(row["faces"]) == 2, f"{row['run_id']}: " + (
            row["reason"] if not row["faces"] else "Expected exactly two loaded faces"))
    (first, mesh, u, digest), (second, _, v, other_digest) = basis
    _require(digest == other_digest, "Different recorded mesh hashes")
    _require(_linear_model(first) == _linear_model(second),
             "Different mesh, material, restraints or other model data")
    faces = rows[0]["faces"]
    _require(faces[0]["face_ids"] != faces[1]["face_ids"], "Expected distinct topology faces")
    axis = next(i for i, x in enumerate(force) if x)
    total = float(force[axis])
    loads = [f["force_n"] for row in rows for f in row["faces"]]
    _require(all(sum(bool(x) for x in load) == 1 and load[axis]
                 and (load[axis] > 0) == (total > 0) for load in loads),
             "Basis forces must match the requested axis and direction")
    # Rows are runs; each row of the inverse gives the combination for one face.
    matrix = np.array([load[axis] for load in loads]).reshape(2, 2)
    # FRD values have only six significant digits; reject large amplification.
    condition = float(np.linalg.cond(matrix))
    _require(condition <= 1e3, "Dependent or ill-conditioned load splits")
    inverse = np.linalg.inv(matrix)
    weights = inverse * total
    _require(np.isfinite(weights).all() and (weights != 0).all(), "Unrepresentable load scaling")
    if min_share_fraction is not _OMITTED:
        low = min_share_fraction
        fractions = [[1 - low, low], [low, 1 - low]]
        targets = np.array(fractions) * total
        _require(not low or (targets != 0).all(), "Unrepresentable endpoint force")
        # A target matching an archived split can legitimately use just one run.
        weights = targets @ inverse
        _require(np.isfinite(weights).all() and weights.any(axis=1).all(),
                 "Unrepresentable endpoint coefficients")
    index = ("Ux", "Uy", "Uz").index(component)
    endpoints = []
    for i, (loaded, pair) in enumerate(zip(faces, weights)):
        a, b = map(float, pair)
        predicted = []
        for face in faces:
            name = face["nset"]
            signed = {n: a * u[n][index] + b * v[n][index] for n in mesh._sets[name]}
            metrics = mesh._face_metrics(signed)
            predicted.append(dict(metrics, nset=name, target=face["target"], face_ids=face["face_ids"],
                                  component=component, frame="global", source="linear prediction",
                                  loaded_nset=loaded["nset"], status=_face_status(metrics, limit)))
        verdict = _verdict(predicted, "Predicted nodal displacement exceeds limit")
        endpoints.append(dict(**verdict, loaded_nset=loaded["nset"], faces=predicted,
                              coefficients={rows[0]["run_id"]: a, rows[1]["run_id"]: b},
                              **_governing(predicted, verdict["status"])))
        if min_share_fraction is not _OMITTED:
            endpoints[-1]["fractions_by_nset"] = dict(zip((f["nset"] for f in faces), fractions[i]))
    verdict = _verdict(endpoints, "Predicted endpoint nodal displacement exceeds limit")
    return dict(**verdict, endpoints=endpoints, mesh_sha256=digest, basis_condition_number=condition,
                **_governing([f for e in endpoints for f in e["faces"]], verdict["status"]))


def review_load_envelope(package_path: str | Path, *, component: str, limit_mm: float,
                         run_ids: list[str] | None = None, redistribute_force_n=_OMITTED,
                         min_share_fraction=_OMITTED) -> dict:
    """Check archived faces or predict redistribution, optionally bounding each face's share below."""
    _require(isinstance(package_path, (str, Path)) and package_path, "Expected package path")
    _require(isinstance(component, str) and component in ("Ux", "Uy", "Uz"), "Expected component Ux, Uy or Uz")
    _require(type(limit_mm) in (float, int) and 0 < limit_mm < math.inf,
             "Expected finite positive limit_mm")
    if run_ids is not None:
        _require(isinstance(run_ids, list) and run_ids
                 and all(isinstance(r, str) and _ID.fullmatch(r) for r in run_ids)
                 and len(run_ids) == len(set(run_ids)), "Expected a nonempty list of unique safe run IDs")
    redistribute = redistribute_force_n is not _OMITTED
    if min_share_fraction is not _OMITTED:
        _require(redistribute, "min_share_fraction requires redistribute_force_n")
        _require(type(min_share_fraction) in (float, int) and 0 <= min_share_fraction <= .5,
                 "Expected finite min_share_fraction in [0, 0.5]")
    if redistribute:
        force = redistribute_force_n
        _require(isinstance(force, list) and len(force) == 3
                 and all(type(x) in (float, int) and abs(x) <= sys.float_info.max for x in force)
                 and sum(bool(x) for x in force) == 1,
                 "Expected redistribute_force_n as three finite numbers with one nonzero axis")
        _require(run_ids and len(run_ids) == 2, "Redistribution requires exactly two explicit run_ids")
    basis = []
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
                    row, data = _measure(package, run_id, current, component, limit_mm)
                    rows.append(row)
                    if redistribute:
                        basis.append(data)
                    del data
                except _ERRORS as exc:
                    rows.append(dict(run_id=run_id, status=_UNKNOWN, faces=[],
                                     reason=str(exc) or "Invalid run records"))
    except _ERRORS as exc:
        error = str(exc) or "Invalid package records"
        rows = [dict(run_id=r, status=_UNKNOWN, faces=[], reason=error)
                for r in sorted(run_ids or archived)]
    if redistribute:
        try:
            result = _predict(rows, basis, force, component, limit_mm, min_share_fraction)
        except (*_ERRORS, np.linalg.LinAlgError) as exc:
            result = dict(status=_UNKNOWN, reason=str(exc) or "Unsupported load basis",
                          endpoints=[], governing=None)
        splits = ("every nonnegative split. Each signed displacement is a convex "
                  "combination of the two single-face endpoints.")
        if min_share_fraction is not _OMITTED:
            result["min_share_fraction"] = min_share_fraction
            splits = (f"every split giving each face at least {min_share_fraction} of the total force. "
                      "Each signed displacement is a convex combination of the endpoint values.")
        return dict(**result, component=component, limit_mm=limit_mm, runs=rows,
                    basis_run_ids=sorted(run_ids), redistribute_force_n=force,
                    warnings=[w for row in rows for w in row.get("warnings", [])],
                    excluded_run_ids=sorted(archived.difference(run_ids)),
                    scope="Linear predictions, not solves: absolute global component on both FE faces "
                          "for " + splits,
                    limitations=["Fixed uniform load shapes, linear elasticity and unchanged zero restraints.",
                                 "Archived precision and superposition roundoff; no convergence or safety claim."])
    verdict = _verdict(rows)
    if error or not rows:
        verdict["reason"] = error or "No archived runs"
    faces = [face for row in rows for face in row["faces"]]
    return dict(**verdict, component=component, limit_mm=limit_mm, runs=rows,
                excluded_run_ids=sorted(archived.difference(run_ids or archived)),
                **_governing(faces, verdict["status"]),
                scope="Absolute global component on static loaded faces of requested archived FE meshes",
                limitations=["Archived field precision; no mesh convergence or overall safety claim.",
                             "Governing face is among measured faces only; bounds are not exact peaks."])
