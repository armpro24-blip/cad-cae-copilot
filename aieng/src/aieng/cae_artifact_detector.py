"""CAE artifact detector for .aieng packages.

Scans a package ZIP and reports which CAE-related artifacts are present.
This is pure detection — no solver is executed, no results are synthesized.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

# Canonical CAE artifact paths inside a .aieng package.
# Keep this list ordered by logical phase (setup → mesh → solve → post → validation).
CAE_ARTIFACT_PATHS: tuple[str, ...] = (
    # CAD/CAE setup
    "graph/constraints.json",
    "simulation/cae_imports/parsed_materials.json",
    "simulation/cae_imports/parsed_boundary_conditions.json",
    "simulation/cae_imports/parsed_loads.json",
    "simulation/cae_mapping.json",
    # Mesh
    "simulation/mesh/mesh_metadata.json",
    "simulation/mesh/model.vtk",
    "simulation/mesh/model.vtu",
    # Solver settings (scaffold / handoff)
    "simulation/solver_settings.json",
    # Results / external solver-output integration
    "simulation/results_summary.json",
    "results/evidence_index.json",
    "results/result_summary.json",
    "results/field_regions.json",
    "results/field_summary.json",
    "results/fields/displacement.vtu",
    "results/fields/von_mises_stress.vtu",
    "results/fields/safety_factor.vtu",
    # Validation / review
    "validation/status.yaml",
)

# Paths that indicate CAE setup phase
_CAE_SETUP_PATHS: set[str] = {
    "graph/constraints.json",
    "simulation/cae_imports/parsed_materials.json",
    "simulation/cae_imports/parsed_boundary_conditions.json",
    "simulation/cae_imports/parsed_loads.json",
    "simulation/cae_mapping.json",
    "simulation/solver_settings.json",
}

# Paths that indicate mesh presence
_MESH_PATHS: set[str] = {
    "simulation/mesh/mesh_metadata.json",
    "simulation/mesh/model.vtk",
    "simulation/mesh/model.vtu",
}

# Paths that indicate result presence (external solver-output integration)
_RESULT_PATHS: set[str] = {
    "simulation/results_summary.json",
    "results/computed_metrics.json",
    "results/field_regions.json",
    "results/field_summary.json",
}

# Paths that indicate field presence (external solver-output fields)
_FIELD_PATHS: set[str] = {
    "results/fields/displacement.vtu",
    "results/fields/von_mises_stress.vtu",
    "results/fields/safety_factor.vtu",
}

#: Where the workbench actually writes field artifacts, and with what suffix.
#: The three `.vtu` paths above are an import-era shape that nothing produces:
#: measured across the 44 packages on disk, `has_fields` was False on ALL of
#: them, including the 8 that carry `results/fields/*.summary.json` and can
#: serve two fields each through `/cae-result-fields`.
_FIELD_MEMBER_PREFIX = "results/fields/"
_FIELD_MEMBER_SUFFIXES = (".summary.json", ".vtu")


def field_members(members: set[str] | frozenset[str]) -> list[str]:
    """Field artifacts present in a package, whichever era wrote them.

    Public because "which fields does this package carry" is asked in more than
    one place, and the answer drifted apart once already.
    """
    return sorted(
        name for name in members
        if name.startswith(_FIELD_MEMBER_PREFIX)
        and name.endswith(_FIELD_MEMBER_SUFFIXES)
    )


def field_names(members: set[str] | frozenset[str]) -> list[str]:
    """The field NAMES a package carries, e.g. ["displacement", "stress"]."""
    names: list[str] = []
    for member in field_members(members):
        stem = member[len(_FIELD_MEMBER_PREFIX):]
        for suffix in _FIELD_MEMBER_SUFFIXES:
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        if stem and stem not in names:
            names.append(stem)
    return names


def solver_run_completed(run: dict[str, Any]) -> bool:
    """A run record is positive only if the solver explicitly completed and solved."""
    status = str(run.get("state") or run.get("status") or "").lower()
    return status == "completed" and run.get("solved") is True and run.get("return_code") in (None, 0)


def _metadata(package: zipfile.ZipFile, path: str) -> dict[str, Any]:
    try:
        data = json.loads(package.read(path))
    except (ValueError, KeyError):
        return {}
    return data if isinstance(data, dict) else {}


def audit_only_paths(package: zipfile.ZipFile) -> set[str]:
    """Identify unsuccessful runs and their outputs, including linked postprocessing."""
    names = set(package.namelist())
    excluded = set()
    failed_ids = set()
    failed_folders = set()
    for path in names:
        if not (path.startswith("simulation/runs/") and path.endswith("/solver_run.json")):
            continue
        run = _metadata(package, path)
        if solver_run_completed(run):
            continue
        folder = path.rsplit("/", 1)[0]
        failed_ids.add(folder.rsplit("/", 1)[-1])
        if run.get("run_id"):
            failed_ids.add(str(run["run_id"]))
        failed_folders.add(folder)
        outputs = run.get("output_files")
        if isinstance(outputs, list):
            excluded.update(name for name in outputs if isinstance(name, str))

    legacy = "simulation/results_summary.json"
    if legacy in names and _metadata(package, legacy).get("status") != "success":
        excluded.add(legacy)
    if failed_ids:
        def failed_output(name: str) -> bool:
            return name in excluded or "/".join(name.split("/", 3)[:3]) in failed_folders

        excluded.update(name for name in names if failed_output(name))
        metrics = "results/computed_metrics.json"
        source = _metadata(package, metrics).get("metrics_source")
        if isinstance(source, dict):
            files = source.get("source_files")
            if str(source.get("run_id")) in failed_ids or (
                isinstance(files, list) and any(isinstance(f, str) and failed_output(f) for f in files)
            ):
                excluded.add(metrics)
        summaries = [p for p in field_members(names) if p.endswith(".summary.json")]
        for path in ("results/field_regions.json", "results/field_summary.json", *summaries):
            if path not in names:
                continue
            doc = _metadata(package, path)
            source = doc.get("source")
            if not isinstance(source, dict):
                source = doc
            if any(failed_output(str(source.get(key))) for key in (
                "source_frd", "frd_path", "computed_metrics_path", "field_regions_path"
            )):
                excluded.add(path)
    return excluded


def detect_cae_artifacts(package_path: str | Path) -> dict[str, Any]:
    """Scan a .aieng package and return honest CAE artifact presence.

    Args:
        package_path: Path to the .aieng ZIP package.

    Returns:
        dict with keys:
            - mode: "cad_only" | "cae_setup" | "cae_result" | "cae_validation"
            - artifacts: {path: bool} for each CAE_ARTIFACT_PATHS entry
            - has_cae_setup: bool
            - has_mesh: bool
            - has_solver_settings: bool
            - has_results: bool
            - has_fields: bool
            - has_validation: bool
            - detected_count: int
            - total_count: int
    """
    path = Path(package_path)
    if not path.exists():
        raise FileNotFoundError(f"package not found: {path}")

    with zipfile.ZipFile(path, "r") as zf:
        members = set(zf.namelist())
        usable = members - audit_only_paths(zf)

    artifacts: dict[str, bool] = {}
    for artifact_path in CAE_ARTIFACT_PATHS:
        # zipfile namelist may contain trailing slashes for directories;
        # we only care about actual files.
        artifacts[artifact_path] = artifact_path in members

    has_cae_setup = any(artifacts[p] for p in _CAE_SETUP_PATHS)
    has_mesh = any(artifacts[p] for p in _MESH_PATHS)
    has_solver_settings = artifacts.get("simulation/solver_settings.json", False)
    has_results = bool(usable & _RESULT_PATHS) or any(
        name.startswith("simulation/runs/") and "/outputs/" in name and name.lower().endswith(".frd")
        for name in usable
    )
    has_fields = any(artifacts[p] for p in _FIELD_PATHS) or bool(field_members(members))
    has_validation = artifacts.get("validation/status.yaml", False)

    # Determine mode
    if has_validation:
        mode = "cae_validation"
    elif has_results or field_members(usable):
        mode = "cae_result"
    elif has_cae_setup or has_mesh or has_solver_settings or any(n.endswith("/solver_run.json") for n in members):
        mode = "cae_setup"
    else:
        mode = "cad_only"

    detected_count = sum(artifacts.values())

    return {
        "mode": mode,
        "artifacts": artifacts,
        "has_cae_setup": has_cae_setup,
        "has_mesh": has_mesh,
        "has_solver_settings": has_solver_settings,
        "has_results": has_results,
        "has_fields": has_fields,
        "has_validation": has_validation,
        "detected_count": detected_count,
        "total_count": len(CAE_ARTIFACT_PATHS),
    }
