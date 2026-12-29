"""Compare two solver runs inside one `.aieng` package.

The promised task ends with "交付能追溯到几何版本和求解记录的前后对比" — a
before/after comparison traceable to the geometry version and the solver record.
Every ingredient for that already existed and none of it was assembled:

- `results/computed_metrics.json` is a **single fixed path**, so the second
  extraction replaces the first. The baseline's numbers leave the package the
  moment the re-solve is extracted. The FRD that produced them is still there
  under `simulation/runs/<run_id>/outputs/`, so nothing is lost — but recovering
  it was the reader's problem, not the workbench's.
- nothing in the repo read two runs together. The only before/after comparison
  that existed lived in the assertions of
  `aieng-ui/backend/tests/test_acceptance_edit_resolve_compare.py`, i.e. the
  deliverable existed as a test, not as something a user could be handed.

So this module derives each run's metrics from **that run's own FRD**, never from
the shared `computed_metrics.json`, and reports the geometry revision each deck
was built for beside the numbers. That last part is the point: a comparison
between two solves of the *same* geometry is the exact failure P0-2 found (0.0%
change on a beam whose thickness had doubled, `status: completed`), so it is
stated rather than left for the reader to notice.

Read-only: it opens the package, stages FRDs to a temporary directory, and
writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
import threading
import zipfile
import zlib
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from .revalidation_status import REVALIDATION_STATUS_PATH
from .simulation import GEOMETRY_STEP_MEMBERS
from .simulation.frd_result_extractor import _modal_model, extract_computed_metrics, folded_stress_peaks

__all__ = [
    "compare_runs",
    "list_runs",
    "metrics_link_check",
    "metrics_link_mismatch",
]

RUNS_PREFIX = "simulation/runs/"
_FRD_SUFFIX = ".frd"


def _read_json(zf: zipfile.ZipFile, name: str) -> Any | None:
    try:
        return json.loads(zf.read(name).decode("utf-8"))
    except Exception:  # noqa: BLE001 - a missing/corrupt member is not fatal here
        return None


def _revision(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _active_geometry(zf: zipfile.ZipFile) -> tuple[int | None, bool | None, str | None]:
    return _active_state(zf)[:3]


def _active_state(zf: zipfile.ZipFile) -> tuple[int | None, bool | None, str | None, bool | None]:
    if zf.namelist().count(REVALIDATION_STATUS_PATH) != 1:
        return None, None, None, None
    status = _read_json(zf, REVALIDATION_STATUS_PATH)
    if not isinstance(status, dict):
        return None, None, None, None
    revision = _revision(status.get("current_geometry_revision"))
    pending = status.get("requires_revalidation")
    last = status.get("last_validated_geometry_revision")
    stale = status.get("stale_since_geometry_revision")
    geometry_pending = pending
    setup_pending = status.get("reason") == "setup_changed"
    if setup_pending:
        if (pending is not True or status.get("geometry_modified") is not False
                or status.get("validated_by_run_id") is not None):
            return None, None, None, None
        geometry_pending = False
    if (revision is None or type(pending) is not bool
            or status.get("geometry_modified", pending) is not geometry_pending
            or (last is not None and (_revision(last) is None
                                      or (last >= revision if geometry_pending else last != revision)))
            or (stale is not None and (not geometry_pending or _revision(stale) != revision))):
        return None, None, None, None
    validator = status.get("validated_by_run_id")
    return revision, pending, validator if not pending and isinstance(validator, str) else None, setup_pending


def _run_id_of(member: str) -> str | None:
    """`simulation/runs/run_002/outputs/result.frd` -> `run_002`."""
    if not member.startswith(RUNS_PREFIX):
        return None
    rest = member[len(RUNS_PREFIX):]
    run_id = rest.split("/", 1)[0]
    return run_id or None


def _sort_key(run_id: str) -> tuple[int, str]:
    """Order `run_2` before `run_10` — trailing digits sort numerically.

    Run ids are generated as `run_001`, so plain lexical order is usually right;
    a hand-written `run_2` would otherwise sort after `run_10` and pick the wrong
    baseline.
    """
    match = re.search(r"(\d+)$", run_id)
    return (int(match.group(1)) if match else -1, run_id)


def _solver_status(data: dict) -> dict:
    record = {}
    state = str(data.get("state") or data.get("status") or "").lower()
    # Same definition as `cae_result_summary._solver_run_completed`:
    # a record that exists is not a run that succeeded.
    record["solver_executed"] = state == "completed" and data.get("solved") is True
    record["analysis_type"] = data.get("analysis_type")
    return record


def _deck_geometry(zf: zipfile.ZipFile, run_id: str, data: dict) -> dict:
    record = {"geometry_revision": None}
    member = f"{RUNS_PREFIX}{run_id}/deck_provenance.json"
    revision = data.get("geometry_revision")
    # `None` = no provenance recorded, which is NOT revision 0.
    # A deck written before provenance existed cannot say what
    # geometry it was built for, and saying "0" would invent it.
    inp = f"{RUNS_PREFIX}{run_id}/solver_input.inp"
    # Older decks identify the run by its directory alone.
    if (data.get("run_id", run_id) == run_id and zf.namelist().count(member) == 1
            and data.get("solver_input", inp) == inp):
        record["geometry_revision"] = _revision(revision)
        size = data.get("element_size_mm")
        if type(size) in (int, float) and 0 < size < math.inf:
            record["recorded_target_element_size_mm"] = size
    return record


def list_runs(package_path: str | Path) -> list[dict[str, Any]]:
    """Every solver run the package records, oldest id first.

    A run is anything with a directory under `simulation/runs/`; it is listed
    even when it has no result, because "this run exists and produced nothing"
    is a fact the caller needs in order to refuse honestly.
    """
    return _run_inventory(Path(package_path))[0]


def _run_inventory(package: Path) -> tuple[list[dict[str, Any]], list[str]]:
    runs: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(package, "r") as zf:
        names = zf.namelist()
        for member in names:
            run_id = _run_id_of(member)
            if not run_id:
                continue
            record = runs.setdefault(
                run_id,
                {
                    "run_id": run_id,
                    "frd_member": None,
                    "geometry_revision": None,
                    "solver_executed": None,
                    "analysis_type": None,
                    "solver": None,
                    "finished_at": None,
                    "solver_run_member": None,
                    "deck_provenance_member": None,
                    "setup_bindings": None,
                },
            )
            if member.endswith(_FRD_SUFFIX) and f"/{run_id}/outputs/" in member:
                record["frd_member"] = member
            elif member == f"{RUNS_PREFIX}{run_id}/solver_run.json":
                record["solver_run_member"] = member
                data = _read_json(zf, member)
                if isinstance(data, dict):
                    record.update(_solver_status(data))
                    record["solver"] = data.get("solver")
                    record["finished_at"] = data.get("finished_at")
            elif member == f"{RUNS_PREFIX}{run_id}/deck_provenance.json":
                record["deck_provenance_member"] = member
                data = _read_json(zf, member)
                if isinstance(data, dict):
                    record.update(_deck_geometry(zf, run_id, data))
                    bindings = data.get("setup_bindings")
                    # `None` = the deck did not record what it bound, which is
                    # not the same as "it bound nothing".
                    if isinstance(bindings, dict):
                        record["setup_bindings"] = {
                            str(k): sorted(str(f) for f in (v or []))
                            for k, v in bindings.items()
                        }
                    # Decks that also record `setup_nsets` list only the
                    # entities they APPLIED; earlier ones listed every mapping
                    # entry, stale ones included.
                    record["bindings_applied_only"] = isinstance(data.get("setup_nsets"), dict)
    return [runs[key] for key in sorted(runs, key=_sort_key)], names


def _sha256(zf: zipfile.ZipFile, member: str) -> str:
    digest = hashlib.sha256()
    with zf.open(member) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _geometry_relation(revision: int | None, active: int | None) -> str:
    if active is None or revision is None or revision > active:
        return "unknown"
    return "older" if revision < active else "same_revision"


def metrics_link_mismatch(package_path: str | Path) -> str | None:
    """Report a known mismatch for the saved extraction, independent of pair selection."""
    return metrics_link_check(package_path)[1]


def metrics_link_check(package_path: str | Path) -> tuple[bool, str | None]:
    """Return whether the extraction matches the current STEP and any known mismatch reason."""
    with zipfile.ZipFile(package_path, "r") as zf:
        metrics = _read_json(zf, "results/computed_metrics.json")
        source = metrics.get("metrics_source") if isinstance(metrics, dict) else None
        if not isinstance(source, dict):
            return False, None
        run_id = source.get("run_id")
        files = source.get("source_files")
        if not run_id and isinstance(files, list):
            ids = {_run_id_of(f) for f in files if isinstance(f, str) and f.endswith(_FRD_SUFFIX)}
            ids.discard(None)
            if len(ids) == 1:
                run_id = ids.pop()
        if not run_id:
            return False, None  # Legacy extraction with no attributable run.
        run = next((r for r in list_runs(package_path) if r["run_id"] == run_id), None)
        if run is None:
            return False, None
        active, _, _ = _active_geometry(zf)
        run["geometry_relation"] = _geometry_relation(run["geometry_revision"], active)
        link = _geometry_link(zf, run)
        if link["status"] == "mismatch":
            return False, f"{run_id}: geometry link mismatch: {link['reason']}."
        return link["status"] == "matched" and link["matches_current_step"] is True, None


_SnapshotStep = Callable[[str], tuple[Path, str, bytes] | None]


def _geometry_link(
    zf: zipfile.ZipFile, run: dict[str, Any], snapshot_step: _SnapshotStep | None = None,
) -> dict[str, Any]:
    """Check archive consistency. The intermediate mesh digest is recorded only."""
    run_id = run["run_id"]
    prefix = f"{RUNS_PREFIX}{run_id}/"
    names = zf.namelist()
    steps = [name for name in GEOMETRY_STEP_MEMBERS if name in names]
    result: dict[str, Any] = {
        "status": "unverified",
        "matching_step_members": [],
        "current_step_member": steps[0] if steps and names.count(steps[0]) == 1 else None,
        "matches_current_step": None,
    }

    def mismatch(reason: str) -> dict[str, Any]:
        return {**result, "status": "mismatch", "reason": reason}

    for member in (prefix + "deck_provenance.json", prefix + "solver_run.json"):
        if names.count(member) > 1:
            return mismatch(f"Duplicate member: {member}")
    deck = _read_json(zf, prefix + "deck_provenance.json")
    solver = _read_json(zf, prefix + "solver_run.json")
    deck = deck if isinstance(deck, dict) else {}
    solver = solver if isinstance(solver, dict) else {}
    if "geometry_link" not in deck and "artifact_sha256" not in solver:
        return result

    inp, frd, dat = "solver_input.inp", "outputs/result.frd", "outputs/result.dat"
    outputs = [prefix + frd]
    if prefix + dat in names:
        outputs.append(prefix + dat)
    for member in [prefix + inp, *outputs, *steps]:
        if names.count(member) > 1:
            return mismatch(f"Duplicate member: {member}")
    archived = [name for name in names if name.startswith(prefix + "outputs/")
                and name.lower().endswith((".frd", ".dat"))]
    if sorted(archived) != sorted(outputs) or run["frd_member"] != prefix + frd:
        return mismatch("Unexpected FRD or DAT path")

    if deck.get("run_id", run_id) != run_id or deck.get("solver_input", prefix + inp) != prefix + inp:
        return mismatch("Deck run_id or solver_input path")
    files = solver.get("output_files", outputs)
    if (solver.get("run_id", run_id) != run_id or solver.get("input_files", [prefix + inp]) != [prefix + inp]
            or not isinstance(files, list) or not all(isinstance(f, str) for f in files)
            or sorted(files) != sorted(outputs)):
        return mismatch("Solver run_id or input/output paths")
    if prefix + inp not in names:
        return mismatch("Missing solver_input.inp")
    input_hash = _sha256(zf, prefix + inp)
    if "geometry_link" in deck:
        link = deck["geometry_link"]
        for key in ("step_sha256", "mesh_sha256", "solver_input_sha256"):
            value = link.get(key) if isinstance(link, dict) else None
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                return mismatch(f"Invalid {key}")
            result[key] = value
        if input_hash != result["solver_input_sha256"]:
            return mismatch("Deck solver_input.inp hash")
        if steps:
            matches = [name for name in steps if _sha256(zf, name) == result["step_sha256"]]
            result["matching_step_members"] = matches
            result["matches_current_step"] = steps[0] in matches
            if run["geometry_relation"] == "same_revision" and steps[0] not in matches:
                return mismatch("Active STEP differs from the recorded mesh input")
            if not matches:
                if run["geometry_relation"] != "older":
                    return mismatch("No packaged STEP matches the recorded STEP hash")
                result["reason"] = "Historical STEP unavailable. Only archived results can be compared."

    if "artifact_sha256" in solver:
        hashes = solver["artifact_sha256"]
        expected = [inp, frd] + ([dat] if prefix + dat in names else [])
        if not isinstance(hashes, dict) or set(hashes) != set(expected):
            return mismatch("Solver artifact hash paths")
        for path in expected:
            actual = input_hash if path == inp else _sha256(zf, prefix + path)
            if actual != hashes[path]:
                return mismatch(f"Solver {path} hash")
        result["artifact_sha256"] = hashes

    if (deck.keys() >= {"geometry_link", "run_id", "solver_input"}
            and solver.keys() >= {"artifact_sha256", "run_id", "input_files", "output_files"}
            and run["analysis_type"] in ("static", "modal") and run["solver_executed"] is True):
        if result["matching_step_members"]:
            result["status"] = "matched"
        elif run["geometry_relation"] == "older" and snapshot_step is not None:
            match = snapshot_step(result["step_sha256"])
            if match:
                path, member, step = match
                if hashlib.sha256(step).hexdigest() == result["step_sha256"]:
                    result["matching_snapshot"] = {"snapshot_id": path.stem, "member": member}
                    result["status"] = "matched"
                    result.pop("reason", None)
    return result


def _stage_frd(zf: zipfile.ZipFile, member: str, into: Path) -> Path:
    target = into / member.replace("/", "_")
    target.write_bytes(zf.read(member))
    return target


# The analysis, the comparison and the report each ask for the same archived runs.
_KEPT_RUNS = 8
_kept_metrics: dict[tuple, dict] = {}
_keeping = threading.Lock()


def _deck_title(zf: zipfile.ZipFile, member: str) -> list[bytes]:
    """The title and time stamp as a result file repeats them, cut at 66 characters."""
    with zf.open(member) as deck:
        deck.readline()
        return [deck.readline()[:66].rstrip(), deck.readline()[:66].rstrip()]


def _metrics_key(package: Path, run: dict, staged: Path) -> tuple | None:
    """Everything the extraction reads, or None when the archive cannot be read.

    Checking a run reads another run only if it is a retry or shares its deck title.
    """
    if not isinstance(run["analysis_type"], (str, type(None))):
        return None
    own = f"{RUNS_PREFIX}{run['run_id']}/"
    try:
        with zipfile.ZipFile(package) as zf:
            members = zf.infolist()
            # Reading the run's own records also detects a damaged archive.
            records = {m.filename: (m.file_size, m.CRC, _sha256(zf, m.filename))
                       for m in members if m.filename.startswith(own)}
            deck = own + "solver_input.inp"
            title = _deck_title(zf, deck) if deck in records else None
            retry = own + "deck_provenance.json"
            retried = retry in records and b"retry_from_run_id" in zf.read(retry)
            # Every run adds itself to the manifest. Only its units are read.
            manifest = _read_json(zf, "manifest.json")
            units = json.dumps(manifest.get("units") if isinstance(manifest, dict) else None, sort_keys=True)
            others = tuple(
                (m.filename, m.file_size, m.CRC) for m in members
                if m.filename.startswith(RUNS_PREFIX) and not m.filename.startswith(own)
                and (retried or m.filename.endswith("/solver_input.inp") and _deck_title(zf, m.filename) == title)
            )
    except (zipfile.BadZipFile, zlib.error, OSError):
        return None
    duplicates = len(members) != len({m.filename for m in members})
    with staged.open("rb") as stream:
        result = hashlib.file_digest(stream, "sha256").digest()
    return tuple(records.items()), units, others, duplicates, result, run["run_id"], run["frd_member"], run["analysis_type"]


def _extract_run_metrics(package: Path, run: dict, staged: Path) -> dict:
    return extract_computed_metrics(
        staged,
        source_files=[run["frd_member"]],
        run_id=run["run_id"],
        # So buckling mode shapes are compared as buckling factors,
        # not as "mm" and "MPa" of a normalised eigenvector.
        analysis_type=run.get("analysis_type"),
        run_package=package,
        _retain_peaks=True,
        _compare_static_balance=(
            run["analysis_type"] == "static"
            and run["frd_member"] == f"{RUNS_PREFIX}{run['run_id']}/outputs/result.frd"
        ),
    )


def _run_metrics(package: Path, run: dict, staged: Path, *, for_comparison: bool = False) -> dict:
    key = _metrics_key(package, run, staged)
    kept = _kept_metrics.get(key) if key else None
    if kept is None:
        kept = _extract_run_metrics(package, run, staged)
        if key:
            with _keeping:
                while len(_kept_metrics) >= _KEPT_RUNS:
                    del _kept_metrics[next(iter(_kept_metrics))]
                _kept_metrics[key] = kept
    # Geometry promotion and downstream annotations are caller-specific.
    metrics = deepcopy(kept)
    # Case evidence compares entire metric dictionaries with persisted metrics.
    if not for_comparison:
        for case in metrics["load_cases"]:
            for entry in case["metrics"].values():
                entry.pop("_peak", None)
                entry.pop("_peak_locations", None)
    if "_face_bounds" in metrics and run["geometry_link"]["status"] == "matched":
        metrics["load_set_displacement_bounds"] = metrics.pop("_face_bounds")
    return metrics


def _mesh_warning(run_id: str, metrics: dict) -> str | None:
    model = metrics.get("static_model") or metrics.get("modal_model", {})
    finding = model.get("mesh", {}).get("warning")
    if finding:
        return (
            f"{run_id}: Degenerate tetrahedra in archived deck: {finding['count']} "
            f"(sample element IDs: {finding['element_ids']}). Results are diagnostic only."
        )
    return None


def _static_run_evidence(package: Path, zf: zipfile.ZipFile, run_id: str, solver: dict, staged: Path) -> dict:
    """Check the selected run before making any peak or setup claims."""
    prefix = f"{RUNS_PREFIX}{run_id}/"
    deck = _read_json(zf, prefix + "deck_provenance.json")
    evidence = _deck_geometry(zf, run_id, deck if isinstance(deck, dict) else {})
    active, pending, _ = _active_geometry(zf)
    evidence.update(
        active_geometry_revision=active,
        requires_revalidation=pending,
        geometry_relation=_geometry_relation(evidence["geometry_revision"], active),
    )
    run = {"run_id": run_id, "frd_member": prefix + "outputs/result.frd",
           **_solver_status(solver), **evidence}
    link = run["geometry_link"] = evidence["geometry_link"] = _geometry_link(zf, run)
    if link["status"] == "mismatch":
        raise ValueError(f"{run_id}: geometry link mismatch: {link['reason']}.")
    if run["analysis_type"] == "static":
        metrics = _run_metrics(package, run, staged)
        if warning := _mesh_warning(run_id, metrics):
            evidence["warnings"] = [warning]
        for key in ("force_balance", "load_set_displacements", "load_set_displacement_bounds", "static_model"):
            if key in metrics:
                evidence[key] = metrics[key]
    return evidence


def _metrics_by_load_case(metrics: dict[str, Any]) -> dict[str, dict[str, Any]]:
    cases = metrics.get("load_cases")
    if not isinstance(cases, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        case_id = str(case.get("id") or "")
        values = case.get("metrics")
        if case_id and isinstance(values, dict):
            out[case_id] = values
    return out


def _numeric(entry: Any) -> tuple[float | None, str | None]:
    """(value, unit) from a metric entry, or (None, unit) when it is not a number.

    A metric whose `value` is null is recorded but not extracted — the same
    distinction `cae_result_summary.read_parsed_metrics` makes. Booleans are not
    numbers here even though Python says otherwise.
    """
    if isinstance(entry, dict):
        raw = entry.get("value")
        unit = entry.get("unit")
        unit_str = str(unit) if unit is not None else None
    else:
        raw = entry
        unit_str = None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, unit_str
    value = float(raw)
    return (value if math.isfinite(value) else None), unit_str


def _compare_one(
    metric: str,
    before_entry: Any,
    after_entry: Any,
    *,
    load_case_id: str,
) -> dict[str, Any]:
    before, before_unit = _numeric(before_entry)
    after, after_unit = _numeric(after_entry)
    row: dict[str, Any] = {
        "metric": metric,
        "load_case_id": load_case_id,
        "before": before,
        "after": after,
        "unit": before_unit or after_unit,
        "delta": None,
        "percent_change": None,
        "status": "unknown",
        "reason": None,
    }
    if before is None or after is None:
        missing = [
            side
            for side, value in (("baseline", before), ("current", after))
            if value is None
        ]
        row["reason"] = f"no extracted value in {' and '.join(missing)}"
        return row
    if before_unit and after_unit and before_unit != after_unit:
        # Subtracting mm from m produces a number, and that number is the lie.
        row["status"] = "incomparable"
        row["reason"] = f"unit changed between runs: {before_unit} -> {after_unit}"
        return row

    if metric in ("max_displacement", "max_von_mises_stress"):
        left = before_entry if isinstance(before_entry, dict) else {}
        right = after_entry if isinstance(after_entry, dict) else {}
        if left.get("basis") != right.get("basis"):
            row["status"] = "incomparable"
            row["reason"] = "nodal peak basis changed between runs"
            return row
        if "_peak" in left and "_peak" in right:
            before = row["before"] = left["_peak"]
            after = row["after"] = right["_peak"]
        elif before == after:
            row["reason"] = "rounded peaks match; change is unknown at retained FRD precision"
            return row
        else:
            row["reason"] = "comparing rounded peaks; retained precision unavailable"

    row["status"] = "compared"
    row["delta"] = after - before
    if before == 0.0:
        row["reason"] = ("rounded " if row["reason"] else "") + "baseline is zero; percent change is undefined"
    else:
        row["percent_change"] = (after - before) / abs(before) * 100.0
    return row


def _is_list_metric(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("value"), list)


def _compare_list(
    metric: str, before_entry: Any, after_entry: Any, *, load_case_id: str
) -> list[dict[str, Any]]:
    """Per-mode rows for a list-valued metric (natural frequencies, buckling factors).

    A list used to fall through `_numeric` as "no extracted value" although both
    runs had it, so only the first/lowest scalar was compared and a change in a
    higher mode went unreported. Mode n of one run is compared with mode n of
    the other — the solver's own ordering. That is NOT mode tracking: a
    geometry change can swap two modes' order, and the row cannot tell.
    """
    def _values(entry: Any) -> list[Any] | None:
        return entry.get("value") if _is_list_metric(entry) else None

    def _unit(entry: Any) -> Any:
        return entry.get("unit") if isinstance(entry, dict) else None

    before, after = _values(before_entry), _values(after_entry)
    n = max(len(before or []), len(after or []))
    rows: list[dict[str, Any]] = []
    for i in range(n):
        b = before[i] if before is not None and i < len(before) else None
        a = after[i] if after is not None and i < len(after) else None
        row = _compare_one(
            f"{metric}[mode_{i + 1}]",
            {"value": b, "unit": _unit(before_entry)},
            {"value": a, "unit": _unit(after_entry)},
            load_case_id=load_case_id,
        )
        if row["status"] == "unknown" and before is not None and after is not None:
            row["reason"] = (
                f"mode {i + 1} exists in only one run ({len(before)} vs {len(after)} modes)"
            )
        rows.append(row)
    if before is not None and after is not None and len(before) > 1:
        for row in rows:
            row.setdefault(
                "note",
                "compared by mode number (solver ordering), not by tracked mode shape",
            )
    return rows


def _pick(
    runs: list[dict[str, Any]],
    requested: str | None,
    *,
    role: str,
    fallback: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve one side of the comparison; returns (run, refusal)."""
    if not requested:
        return fallback, None
    match = next((run for run in runs if run["run_id"] == requested), None)
    if match is None:
        return None, {
            "status": "error",
            "code": "run_not_found",
            "message": (
                f"{role} run {requested!r} is not in this package. "
                f"Runs present: {', '.join(run['run_id'] for run in runs) or 'none'}."
            ),
        }
    if not match["frd_member"]:
        # Answering with a different run is the `asked-a-got-b` defect this
        # package's provenance work has fixed twice already.
        return None, {
            "status": "error",
            "code": "run_has_no_result",
            "message": (
                f"{role} run {requested!r} has no result file "
                f"({RUNS_PREFIX}{requested}/outputs/*.frd). It cannot be compared."
            ),
        }
    return match, None


def _compare_setups(
    baseline: dict[str, Any], current: dict[str, Any]
) -> tuple[bool | None, list[str]]:
    """Did the two runs bind the same NUMBER of faces per setup entity?

    Deliberately not "the same face ids". Comparing ids looked right and was
    wrong: an edit that moves a bound face retires its id, so the deterministic
    re-resolution correctly gives it a new one, and an id test therefore fires
    on the very shapes the rebind exists to support. Measured while building
    this: on a thin-wall housing the load went from `face_011` (3996 mm² =
    74x54) to `face_013` (3264 mm² = 68x48) — the SAME inner floor face,
    resized exactly as a wall going 3 mm to 6 mm dictates. Flagging that as
    "the two runs did not solve the same setup" would have called a correct
    comparison invalid, on the canonical bracket too.

    A change in the face COUNT is different: no resize produces it. Losing two
    of four bolt holes means the run solved a different restraint, and that is
    worth stopping on.
    """
    before = baseline.get("setup_bindings")
    after = current.get("setup_bindings")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None, [
            "At least one deck records which faces it bound, the other does not, "
            "so whether both runs restrained and loaded the same number of faces "
            "cannot be established from the package."
        ]

    # A deck recorded before `setup_nsets` listed every mapping entry, so a
    # target only IT lists may never have been applied — not a change.
    baseline_lists_all = baseline.get("bindings_applied_only") is False
    current_lists_all = current.get("bindings_applied_only") is False
    mixed = baseline_lists_all != current_lists_all
    notes: list[str] = []
    if mixed:
        legacy = baseline if baseline_lists_all else current
        notes.append(
            f"{legacy['run_id']} predates per-deck NSET records and listed every mapping "
            "entry, applied or not; targets only it lists are not counted as a change."
        )
    warnings: list[str] = []
    unknowable: list[str] = []
    for target in sorted(set(before) | set(after)):
        was, now = before.get(target), after.get(target)
        if was is None:
            if mixed and current_lists_all:
                unknowable.append(target)
                continue
            warnings.append(f"{target} is bound in {current['run_id']} only.")
        elif now is None:
            if mixed and baseline_lists_all:
                unknowable.append(target)
                continue
            warnings.append(f"{target} is bound in {baseline['run_id']} only.")
        elif len(was) != len(now):
            warnings.append(
                f"{target} acted on {len(was)} face(s) in {baseline['run_id']} "
                f"but {len(now)} in {current['run_id']} ({was} vs {now})."
            )
    if warnings:
        warnings.insert(
            0,
            "THE TWO RUNS DID NOT BIND THE SAME NUMBER OF FACES, so the deltas "
            "below may compare different restraints rather than a design change:",
        )
        return True, warnings + notes
    if unknowable:
        # "Listed but never applied" and "applied, then dropped" read the same
        # in a pre-upgrade record: losing two of four bolt holes must not come
        # back as `false`. Cannot tell is the honest answer.
        return None, notes + [
            "Whether these were applied in the earlier run cannot be told from its "
            f"record: {', '.join(unknowable)}. If they were, the later run dropped them."
        ]
    return False, notes


def _finish_time(run: dict[str, Any]) -> datetime | None:
    try:
        finished = datetime.fromisoformat(run["finished_at"])
    except (TypeError, ValueError):
        return None
    return finished if finished.tzinfo else None


def _order_results(
    solved: list[dict[str, Any]], active: int | None, validator: str | None
) -> None:
    # Generated IDs fill gaps, so comparable finish times outrank their numbers.
    # A later solve can reuse an earlier revision and need not be its validator.
    generated = all(re.fullmatch(r"run_\d+", run["run_id"]) for run in solved)

    # Stable sorts retain legacy numeric order when evidence is tied or absent.
    # Never treat a missing revision or timestamp as earlier than a known one.
    if not generated and all(run["geometry_revision"] is not None for run in solved):
        solved.sort(key=lambda run: run["geometry_revision"])
    if all(_finish_time(run) is not None for run in solved):
        solved.sort(key=_finish_time)
    if not generated and validator:
        solved.sort(key=lambda run: run["run_id"] == validator and run["geometry_revision"] == active)


def compare_runs(
    package_path: str | Path,
    *,
    baseline_run: str | None = None,
    current_run: str | None = None,
    load_case_id: str | None = None,
    snapshot_step: _SnapshotStep | None = None,
) -> dict[str, Any]:
    """Before/after comparison of two solver runs in one package.

    Args:
        package_path: the `.aieng` package.
        baseline_run: the "before" run id. Defaults to the oldest run with a
            result.
        current_run: the "after" run id. Defaults to the newest run with a
            result.
        load_case_id: compare only this load case. Defaults to every load case
            the two runs share, plus an honest `unknown` row for any case only
            one of them has.
        snapshot_step: optional project lookup by STEP digest returning the
            indexed snapshot path, archive member and STEP bytes.

    `current` is the second selection, not approval of the active geometry.
    Each side reports its relation to the active revision and, for verified
    static evidence, force_balance (including applied_n in XYZ order).
    """
    package = Path(package_path)
    if not package.exists():
        return {
            "status": "error",
            "code": "package_not_found",
            "message": f"No package at {package}",
        }

    runs, members = _run_inventory(package)
    solved = [run for run in runs if run["frd_member"]]
    if not baseline_run and not current_run and len(solved) < 2:
        message = (
            f"A before/after comparison needs two runs with results; this "
            f"package has {len(solved)}. Re-solve after the edit under a new "
            "run_id (see workflow E)."
        )
        if not runs and "engineering_context/multi_load.json" in members:
            evidence = " and evidence manifest" if "engineering_context/evidence/manifest.json" in members else ""
            message = (
                "Comparison needs two project runs with results. Found zero project runs. "
                f"Portable plan{evidence} detected by filename only. "
                "Inspect each imported project with cae_preview_recipe(project_id=..., imported=true, solver_budget=0)."
            )
        return {
            "status": "error",
            "code": "not_enough_runs",
            "message": message,
            "runs": [run["run_id"] for run in runs],
        }

    with zipfile.ZipFile(package, "r") as zf:
        active, pending, validator, setup_pending = _active_state(zf)
    if not baseline_run or not current_run:
        _order_results(solved, active, validator)

    baseline, refusal = _pick(
        runs, baseline_run, role="baseline", fallback=solved[0] if solved else None
    )
    if refusal:
        return refusal
    current, refusal = _pick(
        runs, current_run, role="current", fallback=solved[-1] if solved else None
    )
    if refusal:
        return refusal
    if baseline is None or current is None:
        return {
            "status": "error",
            "code": "not_enough_runs",
            "message": "This package has no solver run with a result to compare.",
            "runs": [run["run_id"] for run in runs],
        }
    if baseline["run_id"] == current["run_id"]:
        return {
            "status": "error",
            "code": "same_run",
            "message": (
                f"baseline and current are both {baseline['run_id']!r}; comparing a "
                "run with itself reports no change whatever the geometry did."
            ),
        }

    warnings: list[str] = []
    with tempfile.TemporaryDirectory(prefix="aieng_compare_") as tmp:
        tmpdir = Path(tmp)
        with zipfile.ZipFile(package, "r") as zf:
            if pending is None:
                warnings.append("Active geometry or revalidation status is unknown or inconsistent.")
            elif setup_pending:
                warnings.append(
                    "The setup changed and requires revalidation. Archived results do not validate "
                    "the active setup, even when geometry matches."
                )
            elif pending:
                warnings.append(f"Active geometry revision {active} requires revalidation.")
            sides: dict[str, dict[str, Any]] = {}
            stress_holds: dict[str, list[str]] = {}
            for role, run in (("baseline", baseline), ("current", current)):
                revision = run["geometry_revision"]
                run["geometry_relation"] = _geometry_relation(revision, active)
                if run["geometry_relation"] == "unknown":
                    warnings.append(f"{run['run_id']}: relation to active geometry is unknown.")
                elif run["geometry_relation"] == "older":
                    warnings.append(f"{run['run_id']}: revision {revision} predates active revision {active}.")
                link = run["geometry_link"] = _geometry_link(zf, run, snapshot_step)
                if link["status"] == "unverified" and "reason" in link:
                    warnings.append(f"{run['run_id']}: {link['reason']}")
            failures = [
                f"{run['run_id']}: geometry link mismatch: {run['geometry_link']['reason']}."
                for run in (baseline, current) if run["geometry_link"]["status"] == "mismatch"
            ]
            if failures:
                return {
                    "status": "error",
                    "code": "geometry_link_mismatch",
                    "message": " ".join(failures),
                    "baseline": _side(baseline, explicit=bool(baseline_run)),
                    "current": _side(current, explicit=bool(current_run)),
                    "comparison": [],
                    "warnings": failures + warnings,
                }
            for role, run in (("baseline", baseline), ("current", current)):
                staged = _stage_frd(zf, run["frd_member"], tmpdir)
                metrics = _run_metrics(package, run, staged, for_comparison=True)
                if run["analysis_type"] == "modal" and run["geometry_link"]["status"] == "matched":
                    if model := _modal_model(zf, run["run_id"]):
                        metrics["modal_model"] = model
                if warning := _mesh_warning(run["run_id"], metrics):
                    warnings.append(warning)
                for warning in metrics.get("warnings") or []:
                    warnings.append(f"{run['run_id']}: {warning}")
                sides[role] = _metrics_by_load_case(metrics)
                if load_case_id and load_case_id not in sides[role]:
                    continue
                for key in ("load_set_displacements", "load_set_displacement_bounds", "modal_model"):
                    if key in metrics:
                        run[key] = metrics[key]
                if run["analysis_type"] == "static":
                    # The mesh metadata can change independently of the cached run.
                    for case_id, reason in folded_stress_peaks(zf, metrics, _retained_peaks=True).items():
                        stress_holds.setdefault(case_id, []).append(reason)
                    balance = metrics["force_balance"]
                    run["force_balance"] = balance
                    if "static_model" in metrics:
                        run["static_model"] = metrics["static_model"]
                    if balance["status"] != "balanced":
                        warnings.append(f"{run['run_id']}: Static force balance: {balance['status']}. "
                                        "Withhold acceptance.")

    before_force = baseline.get("force_balance", {}).get("applied_n")
    after_force = current.get("force_balance", {}).get("applied_n")
    if before_force is not None and after_force is not None:
        if before_force == after_force:
            warnings.append("Equal resultant forces do not establish equivalent setups or load distributions.")
        elif all(f"{a:.6g}" == f"{b:.6g}" for a, b in zip(before_force, after_force, strict=True)):
            delta = max(abs(a - b) for a, b in zip(before_force, after_force, strict=True))
            warnings.append(
                f"Applied resultants match at six significant digits (largest component difference: "
                f"{delta:.3g} N). Check load distribution and supports separately."
            )
        else:
            warnings.append("The applied resultant force vectors differ between runs.")

    for role, run in (("baseline", baseline), ("current", current)):
        if run["solver_executed"] is False:
            warnings.append(
                f"{run['run_id']} did not complete ({run['solver_run_member']}); "
                "its numbers are from an FRD the solver did not finish writing."
            )
        elif run["solver_executed"] is None:
            warnings.append(
                f"{run['run_id']} records no solver_run.json, so whether the solver "
                "completed is unknown."
            )

    before_cases, after_cases = sides["baseline"], sides["current"]
    if load_case_id:
        case_ids = [load_case_id]
    else:
        case_ids = sorted(set(before_cases) | set(after_cases))

    comparison: list[dict[str, Any]] = []
    for case_id in case_ids:
        before_values = before_cases.get(case_id) or {}
        after_values = after_cases.get(case_id) or {}
        if not before_values and not after_values:
            comparison.append(
                {
                    "metric": None,
                    "load_case_id": case_id,
                    "status": "unknown",
                    "reason": "neither run has this load case",
                }
            )
            continue
        for metric in sorted(set(before_values) | set(after_values)):
            before_entry = before_values.get(metric)
            after_entry = after_values.get(metric)
            if _is_list_metric(before_entry) or _is_list_metric(after_entry):
                comparison.extend(
                    _compare_list(metric, before_entry, after_entry, load_case_id=case_id)
                )
                continue
            row = _compare_one(metric, before_entry, after_entry, load_case_id=case_id)
            if metric == "max_von_mises_stress" and case_id in stress_holds:
                reasons = stress_holds[case_id]
                warnings.extend(reasons)
                row.update(status="unknown", reason=" ".join(reasons), delta=None, percent_change=None)
            comparison.append(row)

    setup_changed, setup_warnings = _compare_setups(baseline, current)
    warnings.extend(setup_warnings)

    before_rev = baseline["geometry_revision"]
    after_rev = current["geometry_revision"]
    if before_rev is None or after_rev is None:
        geometry_changed: bool | None = None
        warnings.append(
            "At least one deck records no geometry revision, so whether the "
            "geometry changed between these runs cannot be established from the "
            "package."
        )
    else:
        geometry_changed = before_rev != after_rev
        if (not geometry_changed and baseline["geometry_link"]["status"] == "matched"
                and current["geometry_link"]["status"] == "matched"
                and baseline["geometry_link"]["step_sha256"] != current["geometry_link"]["step_sha256"]):
            warnings.append(f"Both decks record revision {before_rev} but their STEP bytes differ.")
        elif not geometry_changed:
            warnings.append(
                f"Both decks were built for geometry revision {before_rev}: this "
                "compares two solves of the SAME geometry. Differences may reflect "
                "changes in loads, supports, materials or mesh, not a geometry edit."
            )

    return {
        "status": "ok",
        "package": str(package),
        "baseline": _side(baseline, explicit=bool(baseline_run)),
        "current": _side(current, explicit=bool(current_run)),
        "geometry_changed": geometry_changed,
        "active_geometry_revision": active,
        "requires_revalidation": pending,
        # A different question from `geometry_changed`: did both runs restrain
        # and load the same number of faces? `true` means the deltas may be
        # comparing different restraints. Face IDS are deliberately not
        # compared — see `_compare_setups`.
        "binding_count_changed": setup_changed,
        "comparison": comparison,
        "warnings": warnings,
    }


def _side(run: dict[str, Any], *, explicit: bool) -> dict[str, Any]:
    return {
        "run_id": run["run_id"],
        "selected": "explicit" if explicit else "default",
        "geometry_revision": run["geometry_revision"],
        "geometry_relation": run["geometry_relation"],
        "geometry_link": run["geometry_link"],
        **({"recorded_target_element_size_mm": run["recorded_target_element_size_mm"]}
           if "recorded_target_element_size_mm" in run else {}),
        **({"force_balance": run["force_balance"]} if "force_balance" in run else {}),
        **({"static_model": run["static_model"]} if "static_model" in run else {}),
        **({"modal_model": run["modal_model"]} if "modal_model" in run else {}),
        "solver_executed": run["solver_executed"],
        "analysis_type": run["analysis_type"],
        "solver": run["solver"],
        "finished_at": run["finished_at"],
        "result_file": run["frd_member"],
        "setup_bindings": run["setup_bindings"],
        "solver_run_record": run["solver_run_member"],
        "deck_provenance": run["deck_provenance_member"],
        **({"load_set_displacements": run["load_set_displacements"]}
           if "load_set_displacements" in run else {}),
        **({"load_set_displacement_bounds": run["load_set_displacement_bounds"]}
           if "load_set_displacement_bounds" in run else {}),
    }
