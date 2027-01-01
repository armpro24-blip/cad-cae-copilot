"""Generate a runnable CalculiX solver input deck from existing .aieng setup artifacts.

Phase 33 — Honest deck generation from CAE setup.

This module assembles a runnable `.inp` deck by:
1. Extracting the mesh section (and existing BC/load mappings) from a previously
   imported source solver deck (`simulation/cae_imports/source_solver_deck.inp`).
2. Generating *MATERIAL cards from current setup artifacts.
3. Generating *STEP / *STATIC / output-request cards.

It does NOT generate mesh nodes or elements. If no source deck with mesh is
present, generation refuses with an explicit `missing_items` list.

## Why hand-assembled keyword cards instead of `pyccx`?

A reasonable off-the-shelf option for this layer is
[`pyccx`](https://github.com/drlukeparry/pyccx) (BSD-2, v0.2.0 2025-08),
which exposes Python wrappers around CalculiX cards. We chose to hand-
assemble the cards directly here for three reasons that are load-bearing
for the Phase 33 honesty boundary:

1. **No solver execution.** `pyccx`'s purpose is to drive CalculiX —
   build a model and run `ccx`. Phase 33 explicitly forbids solver
   execution: AIENG generates the deck, an external runtime (e.g.
   `aieng-ui` or a separate orchestrator) runs the solver and writes
   back evidence. Importing `pyccx` would pull in execution machinery
   we are contractually not allowed to call from this module.
2. **Explicit refusal surface.** The `missing_items` path
   (`missing_items=["materials", ...]`) is the contract surface for
   "setup is incomplete". A library that builds a model object before
   you can serialize it makes the *which-piece-is-missing* signal
   harder to surface honestly. The hand-written `_resolve_*` paths
   keep the rejection reasons explicit.
3. **Minimal runtime dependency.** `pyccx` would become a required
   dependency of the simulation extra; today the runtime needs only
   `pyyaml`. Phase 33 is intentionally a *linear-static-only*
   generator; the surface is small enough that the
   maintenance/legibility trade favors keeping it in-tree.

If a future phase needs nonlinear/modal/transient cards or
`pyccx`-style abstractions for re-export, we should add it as an
optional `[solver]` extra in `pyproject.toml` (mirroring `[geometry]`
for CadQuery) rather than pulling it into the core runtime. Re-visit
this decision when Phase 36 closed-loop benchmark shows a concrete
need for richer deck features that the hand-assembled path cannot
honestly express.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
import tempfile
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aieng.replace_file import replace_file
from aieng.zip_copy import FAST_LEVEL, copy_member
import yaml

from aieng import FORMAT_VERSION
from aieng.cae_setup_view import DEFAULT_POISSON_RATIO
from aieng.simulation import GEOMETRY_STEP_MEMBERS
from aieng.simulation.cae_mapping_writer import mapping_target_id
from aieng.simulation.support_constraints import constraint_lines
from aieng.simulation.surface_loads import (
    BODY_AND_RESULTANT_LOADS,
    HEAT_LOADS,
    WHOLE_PART,
    bearing_forces,
    point_forces,
    resultant_forces,
)

SOLVER_INPUT_PATH_TEMPLATE = "simulation/runs/{run_id}/solver_input.inp"

#: What geometry a deck was built for, written beside it. Without this a deck
#: outlives the model it describes and nothing downstream can tell: measured on
#: the acceptance run, re-solving after a parameter edit re-ran the FIRST deck
#: and reported the old displacement and stress as the new ones, 0.0% change on
#: a beam whose thickness had doubled.
DECK_PROVENANCE_PATH_TEMPLATE = "simulation/runs/{run_id}/deck_provenance.json"
REVALIDATION_STATUS_PATH = "state/revalidation_status.json"
SOURCE_DECK_PATH = "simulation/cae_imports/source_solver_deck.inp"
SETUP_PATH = "simulation/setup.yaml"
PARSED_MATERIALS_PATH = "simulation/cae_imports/parsed_materials.json"
PARSED_BCS_PATH = "simulation/cae_imports/parsed_boundary_conditions.json"
PARSED_LOADS_PATH = "simulation/cae_imports/parsed_loads.json"
SOLVER_SETTINGS_PATH = "simulation/solver_settings.json"
CAE_MAPPING_PATH = "simulation/cae_mapping.json"

SYNTH_MARKER_PATH = "simulation/cae_imports/.source_deck_synth.json"
#: Bump when face -> node binding changes, so synthesized decks are rebuilt.
#: v2: exact mesh-surface binding (`_FaceNodeResolver`) replaced the band.
#: v3: internal-only / area-ambiguous matches are refused, not banded.
#: v4: planar area includes curved quadratic edges.
_NSET_BINDER_VERSION = "nset-binder:v4"


# Keywords that belong to the mesh / structural section of a CalculiX deck.
# Stored as the first token (before any space or comma) for robust matching.
_MESH_KEYWORDS = frozenset(
    {
        "*NODE",
        "*ELEMENT",
        "*NSET",
        "*ELSET",
        "*SOLID",       # *SOLID SECTION
        "*SHELL",       # *SHELL SECTION
        "*BEAM",        # *BEAM SECTION
        "*SURFACE",
    }
)

# Keywords that terminate a data block.
_CONTROL_KEYWORDS = frozenset(
    {
        "*MATERIAL",
        "*ELASTIC",
        "*DENSITY",
        "*BOUNDARY",
        "*STEP",
        "*STATIC",
        "*CLOAD",
        "*DLOAD",
        "*NODE FILE",
        "*EL FILE",
        "*END STEP",
    }
)


class DeckGenerationError(Exception):
    """Raised when deck generation cannot proceed due to missing or invalid data."""


class MissingSetupError(DeckGenerationError):
    """Raised when required setup artifacts are absent."""

    def __init__(self, message: str, *, missing_items: list[str] | None = None) -> None:
        super().__init__(message)
        self.missing_items = missing_items or []


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _setup_sha256(zf: zipfile.ZipFile) -> str:
    """Fingerprint deck inputs, not run results, validation flags or mapping history."""
    setup = _read_optional_yaml(zf, SETUP_PATH)
    settings = _read_optional_json(zf, SOLVER_SETTINGS_PATH)
    mapping = _read_optional_json(zf, CAE_MAPPING_PATH)
    materials = _resolve_materials(
        setup, _read_optional_json(zf, PARSED_MATERIALS_PATH),
        cycling=isinstance(settings, dict) and "thermal_cycle" in settings,
    )
    bcs = _resolve_boundary_conditions(setup, _read_optional_json(zf, PARSED_BCS_PATH), mapping, [])
    loads = _resolve_loads(setup, _read_optional_json(zf, PARSED_LOADS_PATH), mapping, [])
    inputs = [
        normalize_analysis_type(settings, setup), settings, materials, bcs, loads,
        _setup_bindings(_applied_mapping(mapping, bcs, loads)),
    ]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()


def _legacy_static_changed(zf: zipfile.ZipFile, deck: str, nsets: dict) -> bool:
    """Compare only simple restraints and unambiguously attributable CLOADs."""
    from .force_balance import _load_set_resultants, _loads_and_supports
    from .static_setup_summary import _simple_cards

    if not _simple_cards(deck):
        return False
    nodes, supports, forces, _, sets, gravity, _ = _loads_and_supports(deck, strict_nsets=True)
    setup = _read_optional_yaml(zf, SETUP_PATH)
    mapping = _read_optional_json(zf, CAE_MAPPING_PATH)
    bcs = _resolve_boundary_conditions(setup, _read_optional_json(zf, PARSED_BCS_PATH), mapping, [])
    fixed = {}
    for bc in bcs:
        first, last = bc["dof_start"], bc["dof_end"]
        if not 1 <= first <= last <= 3 or float(bc.get("value", 0)) != 0:
            return False
        fixed.setdefault(bc["target"], set()).update(range(first - 1, last))
    if fixed.keys() == supports.keys() and fixed.keys() <= nsets.keys():
        if any(fixed[name] != {axis for _, axis in rows} for name, rows in supports.items()):
            return True

    names = [name for name in nsets if name.startswith("LOAD_")]
    actual = _load_set_resultants(deck, sets, names, forces, gravity).get("load_sets_n")
    if not actual or not all(math.isfinite(f) for f in forces.values()):
        return False
    parsed = _read_optional_json(zf, PARSED_LOADS_PATH)
    # The emitter can default malformed or absent components. Those defaults
    # are not evidence of an edit to a legacy setup.
    raw = setup.get("loads") if isinstance(setup, dict) else None
    if not raw:
        raw = parsed["loads"]
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("type", "force") != "force":
            return False
        if "dof" not in entry:
            vector = entry["direction"]
            if (not isinstance(vector, list) or len(vector) != 3
                    or not all(math.isfinite(x) for x in vector)
                    or not any(abs(x) > 1e-9 for x in vector)
                    or not math.isfinite(float(entry["value_n"]))):
                return False
    loads = _resolve_loads(setup, parsed, mapping, [])
    expected = {}
    for load in loads:
        axis, value = load["dof"], float(load["value"])
        if axis not in (1, 2, 3) or not math.isfinite(value):
            return False
        expected.setdefault(load["target"], [0.0] * 3)[axis - 1] += value
    if actual.keys() != expected.keys():
        return False
    # Distributed cards use .8g; equal splits use .6f per node.
    return any(
        not math.isclose(a, b, rel_tol=1e-7, abs_tol=len(sets[name]) * 5e-7)
        for name in names if any(actual[name]) and set(sets[name]) <= nodes.keys()
        for a, b in zip(actual[name], expected[name])
    )


def deck_setup_changed(zf: zipfile.ZipFile, provenance: dict[str, Any], member: str) -> bool:
    """Return true only for evidence of a setup mismatch on this generated input."""
    if provenance.get("solver_input") != member:
        return False
    recorded = provenance.get("setup_sha256")
    if isinstance(recorded, str) and len(recorded) == 64 and all(c in "0123456789abcdef" for c in recorded):
        try:
            return recorded != _setup_sha256(zf)
        except (DeckGenerationError, ValueError, TypeError, OverflowError):
            # A setup that no longer resolves cannot match the one we generated.
            return True

    link = provenance.get("geometry_link")
    deck_hash = link.get("solver_input_sha256") if isinstance(link, dict) else None
    nsets = provenance.get("setup_nsets")
    if not deck_hash and (link is not None or not isinstance(nsets, dict) or not nsets):
        return False
    data = zf.read(member)
    if deck_hash and hashlib.sha256(data).hexdigest() != deck_hash:
        return False
    try:
        deck = data.decode("utf-8")
        # Some generated inputs predate geometry links. Match the run stamp
        # before using their recorded NSETs to interpret the archived cards.
        title = deck.split("\n", 2)[1].strip()
        if (isinstance(nsets, dict) and recorded is None
                and title.startswith(("AIENG generated solver input - model_id=", "AIENG run_id="))
                and title.endswith(f" run_id={provenance['run_id']}")
                and _legacy_static_changed(zf, deck, nsets)):
            return True
    except (DeckGenerationError, KeyError, IndexError, ValueError, TypeError, OverflowError):
        pass

    # Elastic evidence still requires a verified geometry link.
    if not deck_hash:
        return False
    from aieng.simulation.static_material_summary import material_evidence
    try:
        materials = _resolve_materials(
            _read_optional_yaml(zf, SETUP_PATH), _read_optional_json(zf, PARSED_MATERIALS_PATH)
        )
        if len(materials) != 1 or not isinstance(materials[0].get("elastic"), dict):
            return False
        elastic = materials[0]["elastic"]
        evidence = material_evidence(data.decode("utf-8"), analysis_type="modal")
        actual = evidence.get("elasticity", evidence["material"])
        return any(
            card in actual and elastic.get(key) is not None
            and actual[card] != float(_fmt_card_number(float(elastic[key])))
            for key, card in (("youngs_modulus", "youngs_modulus_mpa"), ("poisson_ratio", "poisson_ratio"))
        )
    except (DeckGenerationError, ValueError, TypeError, OverflowError):
        return False


def generate_solver_input_package(
    package_path: str | Path,
    *,
    run_id: str = "run_001",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate a runnable CalculiX `.inp` inside a `.aieng` package.

    Args:
        package_path: Path to the `.aieng` package.
        run_id: Solver run identifier (used in output path).
        overwrite: Whether to overwrite an existing solver input deck.

    Returns:
        Dict with ``ok``, ``out_path``, ``missing_items``, ``warnings``.

    Raises:
        MissingSetupError: If required setup is missing or elastic constants are invalid.
        FileNotFoundError: If the package does not exist.
        ValueError: If the package is not a valid `.aieng` archive.
        FileExistsError: If the output deck already exists and overwrite=False.
    """
    package_file = Path(package_path)
    if not package_file.exists():
        raise FileNotFoundError(f"package does not exist: {package_file}")
    if package_file.suffix != ".aieng":
        raise ValueError("package path must end with .aieng")

    out_path_in_zip = SOLVER_INPUT_PATH_TEMPLATE.format(run_id=run_id)

    try:
        with zipfile.ZipFile(package_file, mode="r") as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                raise ValueError("package is missing manifest.json")

            if out_path_in_zip in names and not overwrite:
                # Name the way forward, and which one keeps the baseline. The
                # old text said "use --overwrite", a CLI flag this tool does
                # not take, and overwriting is the option that DESTROYS the
                # run you are comparing against.
                raise FileExistsError(
                    f"{out_path_in_zip} already exists. Pass a new run_id "
                    f"(e.g. run_id='{next_run_id(names)}') to solve the current "
                    "geometry while keeping this run, or overwrite=True to "
                    "replace it and lose the earlier result."
                )

            manifest = json.loads(zf.read("manifest.json"))
            setup = _read_optional_yaml(zf, SETUP_PATH)
            parsed_materials = _read_optional_json(zf, PARSED_MATERIALS_PATH)
            parsed_bcs = _read_optional_json(zf, PARSED_BCS_PATH)
            parsed_loads = _read_optional_json(zf, PARSED_LOADS_PATH)
            solver_settings = _read_optional_json(zf, SOLVER_SETTINGS_PATH)
            cae_mapping = _read_optional_json(zf, CAE_MAPPING_PATH)
            topology = _read_optional_json(zf, "geometry/topology_map.json")
            part_boxes = {
                str(e["name"]): e["bounding_box"]
                for e in (topology.get("entities") or [] if isinstance(topology, dict) else [])
                if isinstance(e, dict) and e.get("type") == "solid" and e.get("name")
                and not e.get("assembly") and len(e.get("bounding_box") or []) == 6
            }
            source_deck_text = (
                zf.read(SOURCE_DECK_PATH).decode("utf-8", errors="replace")
                if SOURCE_DECK_PATH in names
                else None
            )
            geometry_revision = _current_geometry_revision(zf)
            setup_sha256 = _setup_sha256(zf)
            mesh_revision = _mesh_geometry_revision(zf)
            element_size_mm = _mesh_element_size(zf)
            provenance_member = DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=run_id)
            # Overwriting a run's deck clears what was solved from the old one:
            # a retained FRD beside a replaced provenance would be judged
            # against a deck the solve never used. The run then reads as
            # "deck written, not solved".
            cleared = sorted(
                n for n in names
                if overwrite and n.startswith(f"simulation/runs/{run_id}/")
                and n not in (out_path_in_zip, provenance_member, f"simulation/runs/{run_id}/")
            )
            members = _read_existing_members(
                zf, out_path_in_zip, provenance_member, *cleared
            )
    except zipfile.BadZipFile as exc:
        raise ValueError(f"package is not a valid zip archive: {package_file}") from exc

    # --- readiness check -----------------------------------------------------
    missing: list[str] = []
    warnings: list[str] = []
    cleared_files = [n for n in cleared if not n.endswith("/")]
    if cleared_files:
        warnings.append(
            f"Overwrote run {run_id}: removed its earlier solve "
            f"({', '.join(cleared_files)}); the run has no result until it is solved again."
        )
        run_entry = ((manifest.get("resources") or {}).get("simulation") or {}).get("runs", {}).get(run_id)
        if isinstance(run_entry, dict):
            for key in [k for k, v in run_entry.items() if v in cleared]:
                del run_entry[key]

    unsupported = unsupported_analysis_type(solver_settings, setup)
    if unsupported is not None:
        raise DeckGenerationError(
            f"analysis_type {unsupported!r} is not something this generator can "
            f"emit. Supported: {', '.join(supported_analysis_types())}. It used "
            "to fall through to a *STATIC step, so the package recorded the "
            "requested type while the deck solved a different problem."
        )

    analysis_type = normalize_analysis_type(solver_settings, setup)
    cycling = isinstance(solver_settings, dict) and "thermal_cycle" in solver_settings
    if cycling and analysis_type != "thermal_structural":
        raise DeckGenerationError("thermal_cycle requires a thermal_structural analysis.")

    if source_deck_text is None:
        missing.append("mesh_source_deck")
        warnings.append(
            "No source solver deck found. Import a complete CalculiX `.inp" "` containing mesh "
            "via `aieng import-cae-deck` before generating a solver input."
        )

    # A deck generated AFTER an edit is new, so `stale_deck` cannot fire — while
    # the MESH underneath it may still be the pre-edit one. Measured on the
    # reference beam: edit 10 -> 20 mm, fresh deck for run_002, skip the
    # re-mesh, solve. 2.480533 -> 2.480533 mm and 175.746 -> 175.746 MPa, i.e.
    # 0.0% change on a doubled thickness, with `geometry_changed: true`,
    # `binding_count_changed: false` and `warnings: []`. Every existing guard
    # passed and the answer was the old one. Same failure as #532, one layer
    # down, and found by reading the docs rather than the code: they guard the
    # deck and say nothing about the mesh.
    #
    # A mesh with no recorded revision cannot be checked, so it keeps the old
    # behaviour with a warning rather than refusing every existing package —
    # the `face_signatures` discipline.
    if mesh_revision is None:
        if source_deck_text is not None:
            warnings.append(
                "The mesh records no geometry revision, so whether it was built "
                "for the current geometry cannot be checked. Re-run "
                "cae.generate_mesh if the geometry has changed since it was made."
            )
    elif mesh_revision != geometry_revision:
        missing.append("current_mesh")
        warnings.append(
            f"The mesh was built for geometry revision {mesh_revision} but the "
            f"package is at revision {geometry_revision}. Solving this deck "
            "would report the OLD geometry's numbers as the new ones. Re-run "
            "cae.generate_mesh, then generate the deck again."
        )

    materials = _resolve_materials(setup, parsed_materials, cycling=cycling)
    if not materials:
        missing.append("materials")
    for material in materials:
        name = material.get("name", "unnamed")
        elastic = material.get("elastic")
        if elastic is None and analysis_type == "thermal":
            continue  # A conductivity-only material needs no structural constants.
        if not isinstance(elastic, dict) or elastic.get("youngs_modulus") is None:
            raise MissingSetupError(
                f"Material {name!r} is missing elastic.youngs_modulus. "
                "Supply the modulus in MPa before generating solver input."
            )
        if elastic.get("poisson_ratio") is None:
            elastic["poisson_ratio"] = material.get("poisson_ratio")
        if elastic.get("poisson_ratio") is None:
            elastic["poisson_ratio"] = DEFAULT_POISSON_RATIO
            warnings.append(
                f"Material property {name}.poisson_ratio assumed as "
                f"{DEFAULT_POISSON_RATIO} from generic-aluminium defaults. "
                "Supply poisson_ratio explicitly to avoid assumed material data."
            )
        for field in ("youngs_modulus", "poisson_ratio"):
            try:
                elastic[field] = float(elastic[field])
                valid = math.isfinite(elastic[field])
            except (TypeError, ValueError, OverflowError):
                valid = False
            if not valid:
                raise MissingSetupError(
                    f"Material {name!r} has invalid elastic.{field}. "
                    "Supply a finite numeric value before generating solver input."
                )

    bcs = _resolve_boundary_conditions(setup, parsed_bcs, cae_mapping, warnings)
    loads = _resolve_loads(setup, parsed_loads, cae_mapping, warnings)
    cooled = any(load.get("kind") == "convection" for load in loads)
    if not bcs and not (cooled and analysis_type == "thermal"):
        missing.append("boundary_conditions")
    elif analysis_type in ("thermal", "thermal_structural") and not cooled and not any(
        int(bc.get("dof_start") or 1) <= 11 <= int(bc.get("dof_end") or 3) for bc in bcs
    ):
        # CalculiX otherwise stops with "too many cutbacks".
        raise MissingSetupError(
            f"A {analysis_type} analysis needs a temperature or convection on at least one face. Add a boundary condition with "
            "dof_start 11, dof_end 11 and the temperature as value through cae.apply_setup_patch.",
            missing_items=["temperature_boundary_conditions"],
        )

    # Loads are required for static and buckling (the reference perturbation
    # load), but a modal (`*FREQUENCY`) analysis solves for natural frequencies
    # of the unloaded structure, and a steady-state `thermal` analysis is driven
    # by its temperature boundary conditions (a heat flux load is optional) — so
    # neither requires a load (a thermal-structural run is likewise driven by its
    # temperature field).
    if not loads and analysis_type not in ("modal", "thermal", "thermal_structural"):
        missing.append("loads")

    # Loads that exist but sum to zero force are worse than missing loads: the
    # deck assembles, CalculiX converges, and every field comes back 0.0 — a
    # silent wrong answer presented as a result. Say so loudly instead.
    if loads and analysis_type not in ("modal", "thermal", "thermal_structural"):
        total_magnitude = 0.0
        for load in loads:
            try:
                total_magnitude += abs(
                    float(load.get("pressure", load.get("value", 0.0)) or 0.0)
                )
            except (TypeError, ValueError):
                continue
        if total_magnitude <= 0.0:
            warnings.append(
                "Every applied load resolved to a magnitude of 0 N, so this deck "
                "describes an UNLOADED model: the solve will converge and report "
                "zero displacement and zero stress. Check that each load declares "
                "its total force (value_n) and a direction vector, or a pressure "
                "(pressure_mpa)."
            )

    if missing:
        raise MissingSetupError(
            f"Cannot generate solver input: missing required setup: {', '.join(missing)}",
            missing_items=missing,
        )

    # --- deck assembly -------------------------------------------------------
    deck_text = _assemble_deck(
        manifest=manifest,
        run_id=run_id,
        source_deck_text=source_deck_text,
        materials=materials,
        boundary_conditions=bcs,
        loads=loads,
        solver_settings=solver_settings,
        analysis_type=analysis_type,
        warnings=warnings,
        part_boxes=part_boxes,
    )

    # --- write back into package ---------------------------------------------
    # Only the mapping entries this deck APPLIED: the mapping file keeps entries
    # a re-authored setup no longer uses, and recording those would claim the
    # run held faces it never touched.
    applied_mapping = _applied_mapping(cae_mapping, bcs, loads)
    provenance = {
        "schema_version": "0.1",
        "run_id": run_id,
        "geometry_revision": geometry_revision,
        "setup_sha256": setup_sha256,
        # WHICH faces this deck held and loaded, keyed by the setup entity it
        # serves. The geometry revision alone cannot tell two runs apart when
        # the SETUP moved: measured on a thin-wall housing, an edit retired the
        # load face, deck-time re-resolution honestly moved the load from
        # face_011 (3996 mm²) to face_013 (3264 mm²), and the before/after then
        # reported +100% displacement for two DIFFERENT load applications with
        # no indication. A delta across different setups is not a comparison of
        # a design change, so each deck records what it actually solved.
        "setup_bindings": _setup_bindings(applied_mapping),
        # ...and which NSET of THIS deck served which entity. The mapping file
        # is rewritten as the setup moves on, so reading an earlier run's NSETs
        # through the current mapping could attribute its results to a target
        # the run never had.
        "setup_nsets": _setup_nsets(applied_mapping, bcs),
        # What a later judgement of this run's results needs and the package
        # will not keep: each restraint's DOF range as solved, and the element
        # size of the mesh it was solved on (a remesh replaces the metadata).
        "restraint_dofs": {
            str(bc.get("id")): [int(bc.get("dof_start") or 1), int(bc.get("dof_end") or 3)]
            for bc in bcs
            if bc.get("dof_start") != 0  # held along a slanted direction, no whole DOF
        },
        "element_size_mm": element_size_mm,
        # Stress rises without limit where a force acts on a point.
        "point_loads_mm": [load["point"] for load in loads if load.get("kind") == "point_force"],
        "generated_at_utc": datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
        "solver_input": out_path_in_zip,
    }
    if analysis_type in ("static", "modal") and mesh_revision == geometry_revision:
        link = _geometry_link({info.filename: data for info, data in members}, deck_text)
        if link:
            provenance["geometry_link"] = link
    _rewrite_package(
        package_file, members, manifest, out_path_in_zip, deck_text,
        provenance_path=DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=run_id),
        provenance=provenance,
    )

    return {
        "ok": True,
        "out_path": out_path_in_zip,
        "missing_items": [],
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Setup artifact resolution
# ---------------------------------------------------------------------------


def _resolve_materials(
    setup: dict[str, Any] | None,
    parsed_materials: dict[str, Any] | None,
    *,
    cycling: bool = False,
) -> list[dict[str, Any]]:
    """Return a list of material dicts, preferring setup.yaml over parsed JSON."""
    if isinstance(setup, dict):
        setup_mats = setup.get("materials")
        if isinstance(setup_mats, dict) and setup_mats:
            result: list[dict[str, Any]] = []
            for name, props in setup_mats.items():
                if not isinstance(props, dict):
                    continue
                entry: dict[str, Any] = {"name": name}
                e = props.get("youngs_modulus_mpa")
                nu = props.get("poisson_ratio")
                if e is not None or nu is not None:
                    entry["elastic"] = {"youngs_modulus": e, "poisson_ratio": nu}
                if cycling:
                    entry.update(_cycle_material(props))
                    result.append(entry)
                    continue
                rho = props.get("density_kg_m3")
                if rho is not None:
                    entry["density"] = _density_kg_m3_to_tonne_mm3(rho)
                k = (
                    props.get("thermal_conductivity_w_mk")
                    or props.get("conductivity")
                    or props.get("thermal_conductivity")
                )
                if k is not None:
                    entry["conductivity"] = k
                a = (
                    props.get("thermal_expansion_per_k")
                    or props.get("expansion")
                    or props.get("thermal_expansion")
                )
                if a is not None:
                    entry["expansion"] = a
                result.append(entry)
            return result

    if isinstance(parsed_materials, dict):
        mats = parsed_materials.get("materials")
        if isinstance(mats, list):
            result = []
            for material in mats:
                if not isinstance(material, dict):
                    continue
                entry = dict(material)
                elastic = entry.get("elastic")
                if elastic is None or isinstance(elastic, dict):
                    elastic = dict(elastic or {})
                    if elastic.get("youngs_modulus") is None:
                        modulus = entry.get("youngs_modulus_mpa")
                        if modulus is None and entry.get("youngs_modulus_pa") is not None:
                            try:
                                modulus = float(entry["youngs_modulus_pa"]) / 1e6
                            except (TypeError, ValueError, OverflowError) as exc:
                                raise MissingSetupError(
                                    f"Material {entry.get('name')!r} has invalid youngs_modulus_pa. "
                                    "Supply a finite numeric value in Pa."
                                ) from exc
                        if modulus is not None:
                            elastic["youngs_modulus"] = modulus
                    if elastic:
                        entry["elastic"] = elastic
                if cycling:
                    entry.update(_cycle_material(material, parsed_density=material.get("density")))
                elif entry.get("density") is None and entry.get("density_kg_m3") is not None:
                    entry["density"] = _density_kg_m3_to_tonne_mm3(entry["density_kg_m3"])
                result.append(entry)
            return result

    return []


def _density_kg_m3_to_tonne_mm3(value: Any) -> float:
    """Convert SI density to the mm-N-MPa-tonne system used by CalculiX decks."""
    return float(f"{float(value) * 1e-12:.8g}")


def _cycle_number(value: Any, field: str) -> float:
    if type(value) not in (int, float) or not abs(value) <= sys.float_info.max:
        raise DeckGenerationError(f"thermal_cycle requires a finite number for {field}.")
    return float(value)


def _cycle_material(props: dict[str, Any], *, parsed_density: Any = None) -> dict[str, float]:
    """Convert heat storage to the deck's mm, N, tonne, second system."""
    def positive(field: str, raw: Any, scale: float = 1) -> float:
        value = _cycle_number(raw, field) * scale
        if not math.isfinite(value) or value <= 0:
            raise DeckGenerationError(f"thermal_cycle requires positive finite {field}.")
        return value

    return {
        "density": (
            positive("density", parsed_density)
            if "density_kg_m3" not in props and parsed_density is not None
            else positive("density_kg_m3", props.get("density_kg_m3"), 1e-12)
        ),
        # 1 J/kg = 1000 N mm / 0.001 tonne.
        "specific_heat": positive("specific_heat_j_kg_k", props.get("specific_heat_j_kg_k"), 1e6),
        "conductivity": positive(
            "thermal_conductivity_w_mk",
            props.get("thermal_conductivity_w_mk", props.get("conductivity", props.get("thermal_conductivity"))),
        ),
        "expansion": _cycle_number(
            props.get("thermal_expansion_per_k", props.get("expansion", props.get("thermal_expansion"))),
            "thermal_expansion_per_k",
        ),
    }


def _resolve_boundary_conditions(
    setup: dict[str, Any] | None,
    parsed_bcs: dict[str, Any] | None,
    cae_mapping: dict[str, Any] | None,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Return BC dicts. Prefers setup.yaml when feature-to-nset mapping exists."""
    if isinstance(setup, dict):
        setup_bcs = setup.get("boundary_conditions")
        if isinstance(setup_bcs, list) and setup_bcs:
            mapped_bcs: list[dict[str, Any]] = []
            for bc in setup_bcs:
                if not isinstance(bc, dict):
                    continue
                target_feature = bc.get("target_feature")
                nset = _feature_to_nset(target_feature, cae_mapping)
                if nset is None:
                    warnings.append(
                        f"BC '{bc.get('id', 'unknown')}' target_feature '{target_feature}' "
                        f"has no CAE mapping; falling back to parsed boundary conditions."
                    )
                    continue
                mapped_bcs.append(
                    {
                        "id": bc.get("id", "unknown"),
                        "target": nset,
                        # A stated DOF range (roller / symmetry) wins over the
                        # type-derived default.
                        "dof_start": bc.get("dof_start", _bc_dof_start(bc.get("type", "fixed"))),
                        "dof_end": bc.get("dof_end", 3),
                        "value": bc.get("value", 0.0),
                        **{k: bc[k] for k in ("type", "surface") if "surface" in bc},
                    }
                )
            if mapped_bcs:
                return mapped_bcs

    if isinstance(parsed_bcs, dict):
        bcs = parsed_bcs.get("boundary_conditions")
        if isinstance(bcs, list):
            return [b for b in bcs if isinstance(b, dict)]

    return []


def _resolve_loads(
    setup: dict[str, Any] | None,
    parsed_loads: dict[str, Any] | None,
    cae_mapping: dict[str, Any] | None,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Return load dicts. Prefers setup.yaml when feature-to-nset mapping exists."""
    if isinstance(setup, dict):
        setup_loads = setup.get("loads")
        if isinstance(setup_loads, list) and setup_loads:
            mapped_loads: list[dict[str, Any]] = []
            for load in setup_loads:
                if not isinstance(load, dict):
                    continue
                target_feature = load.get("target_feature")
                nset = (WHOLE_PART if target_feature == WHOLE_PART
                        else _feature_to_nset(target_feature, cae_mapping))
                if nset is None:
                    warnings.append(
                        f"Load '{load.get('id', 'unknown')}' target_feature '{target_feature}' "
                        f"has no CAE mapping; falling back to parsed loads."
                    )
                    continue
                if _is_pressure(load):
                    mapped_loads.append({**_pressure_entry(load), "target": nset})
                    continue
                _refuse_unsupported_loads([load])
                if load.get("type") in HEAT_LOADS:
                    mapped_loads.append({**_heat_entry(load), "target": nset})
                    continue
                if load.get("type") in BODY_AND_RESULTANT_LOADS:
                    mapped_loads.append({**_resultant_entry(load), "target": nset})
                    continue
                direction = load.get("direction", [0, -1, 0])
                value = float(load.get("value_n", 0.0) or 0.0)
                components = _load_components(direction, value)
                for dof, component in components:
                    mapped_loads.append(
                        {
                            "id": f"{load.get('id', 'unknown')}_dof{dof}",
                            "target": nset,
                            "dof": dof,
                            "value": component,
                        }
                    )
            if mapped_loads:
                return mapped_loads

    if isinstance(parsed_loads, dict):
        loads = parsed_loads.get("loads")
        if isinstance(loads, list):
            return _normalize_parsed_loads(loads)

    return []


def _feature_to_nset(
    feature_id: str | None,
    cae_mapping: dict[str, Any] | None,
) -> str | None:
    """Look up a feature_id in cae_mapping and return the corresponding CAE entity (nset)."""
    if not feature_id or not isinstance(cae_mapping, dict):
        return None
    for mapping in cae_mapping.get("mappings", []):
        if not isinstance(mapping, dict):
            continue
        maps_to = mapping.get("maps_to")
        if not isinstance(maps_to, dict):
            continue
        if maps_to.get("feature_id") == feature_id:
            return mapping.get("cae_entity")
    return None


def _bc_dof_start(bc_type: str) -> int:
    """Map BC type to starting DOF for CalculiX *BOUNDARY."""
    t = str(bc_type).lower().strip()
    if t in {"fixed", "clamp", "encastre"}:
        return 1
    if t in {"pinned", "hinge"}:
        return 1
    if t == "rollers":
        return 2
    return 1


def _primary_dof_from_direction(direction: Any) -> int:
    """Return the dominant DOF (1=x, 2=y, 3=z) from a direction vector."""
    if isinstance(direction, list) and len(direction) >= 3:
        abs_vals = [abs(direction[0]), abs(direction[1]), abs(direction[2])]
        return int(abs_vals.index(max(abs_vals))) + 1
    return 2  # default to y


def _normalize_parsed_loads(loads: list[Any]) -> list[dict[str, Any]]:
    """Translate authoring-shape parsed loads into the emitter's per-DOF shape.

    ``simulation/cae_imports/parsed_loads.json`` is what an agent writes through
    ``cae.apply_setup_patch``: a TOTAL force ``value_n`` plus a ``direction``
    vector, targeting an NSET. The deck emitter consumes the per-DOF shape
    ``{target, dof, value}`` that the setup.yaml branch above produces.

    Returning the authoring shape verbatim made the emitter read ``value``
    (absent → 0.0) and ``dof`` (absent → 2), so a 500 N −Z load was written as
    ``LOAD_001, 2, 0.000000``: CalculiX solved a completely unloaded model and
    reported 0 mm / 0 MPa as a successful result (measured 2026-08-11 on the
    documented agent path). Entries already carrying ``dof`` are passed through
    unchanged, so packages authored in the emitter shape keep working.
    """
    out: list[dict[str, Any]] = []
    for load in loads:
        if not isinstance(load, dict):
            continue
        if _is_pressure(load):
            out.append(_pressure_entry(load))
            continue
        _refuse_unsupported_loads([load])
        if load.get("type") in HEAT_LOADS:
            out.append(_heat_entry(load))
            continue
        if load.get("type") in BODY_AND_RESULTANT_LOADS:
            out.append(_resultant_entry(load))
            continue
        if "dof" in load:
            out.append(load)
            continue
        raw_magnitude = load.get("value_n")
        if raw_magnitude is None:
            raw_magnitude = load.get("magnitude_n")
        if raw_magnitude is None:
            raw_magnitude = load.get("magnitude")
        if raw_magnitude is None:
            raw_magnitude = load.get("value")
        try:
            magnitude = float(raw_magnitude or 0.0)
        except (TypeError, ValueError):
            magnitude = 0.0
        direction = load.get("direction", [0, 0, -1])
        for dof, component in _load_components(direction, magnitude):
            out.append(
                {
                    "id": f"{load.get('id', 'unknown')}_dof{dof}",
                    "target": load.get("target"),
                    "dof": dof,
                    "value": component,
                }
            )
    return out


#: A load with no type is a force; a heat flux is a load on DOF 11.
_LOAD_TYPES = ("force", "pressure", "heat_flux", *HEAT_LOADS, *BODY_AND_RESULTANT_LOADS)


def _heat_entry(load: dict[str, Any]) -> dict[str, Any]:
    """Heat (W) or convection (W/(m²·K) to a fluid in °C) in the deck's mm-tonne-s units, where power is in mW."""
    name = load.get("id", "unknown")
    keys = ("power_w",) if load["type"] == "heat" else ("film_w_m2k", "ambient_c")
    try:
        values = [float(load[key]) for key in keys]
    except (KeyError, TypeError, ValueError):
        values = [math.nan]
    if not all(map(math.isfinite, values)) or not values[0] or (len(values) > 1 and values[0] < 0):
        raise MissingSetupError(f"{load['type']} load '{name}' needs {' and '.join(keys)}.")
    entry = {"id": name, "target": load.get("target"), "kind": load["type"], "group": load.get("load_group") or name}
    if load["type"] == "heat":
        return {**entry, "value": values[0] * 1000}
    return {**entry, "film": values[0] / 1000, "ambient": values[1]}


def _resultant_entry(load: dict[str, Any]) -> dict[str, Any]:
    """A gravity, torque, remote-force, point-force or bearing load in the emitter's shape.

    ``vector`` is the acceleration (mm/s²), moment (N·mm) or force (N). Entries
    sharing ``group`` are the faces of ONE load, so each states the whole of it.
    """
    kind = load["type"]
    if kind == "mass":
        try:
            size, point = float(load["mass_kg"]), [float(c) for c in load["point_mm"]]
        except (KeyError, TypeError, ValueError):
            size, point = math.nan, []
        if not (math.isfinite(size) and size > 0 and len(point) == 3 and all(map(math.isfinite, point))):
            raise MissingSetupError(f"mass load '{load.get('id', 'unknown')}' needs a positive mass_kg and point_mm as three numbers.")
        return {"id": load.get("id", "unknown"), "target": load.get("target"), "kind": kind, "value": size / 1000,
                "point": point, "group": load.get("load_group") or load.get("id", "unknown")}
    field, scale = {
        "gravity": ("acceleration_mm_s2", 1.0),
        "torque": ("torque_n_m", 1000.0),
    }.get(kind, ("total_force_n", 1.0))
    name = load.get("id", "unknown")

    def vector_of(key: str) -> list[float]:
        try:
            values = [float(c) for c in load[key]]
        except (KeyError, TypeError, ValueError):
            values = []
        if len(values) != 3 or not all(map(math.isfinite, values)):
            raise MissingSetupError(f"{kind} load '{name}' needs {key} as three numbers.")
        return values

    direction = vector_of("direction")
    length = math.hypot(*direction)
    try:
        magnitude = float(load[field]) * scale
    except (KeyError, TypeError, ValueError):
        magnitude = 0.0
    if not (math.isfinite(magnitude) and magnitude and length):
        raise MissingSetupError(f"{kind} load '{name}' needs a nonzero {field} and direction.")
    entry = {
        "id": name, "target": load.get("target"), "kind": kind, "value": magnitude,
        "vector": [magnitude * c / length for c in direction],
        "group": load.get("load_group") or name,
    }
    if kind in ("remote_force", "point_force"):
        entry["point"] = vector_of("point_mm")
    return entry


_MASS_SECTION = ("** --- Added masses ---", "** --- End of added masses ---")


def without_added_masses(deck: str) -> str:
    """The deck with the nodes and elements of the part only."""
    before, start, rest = deck.partition(_MASS_SECTION[0])
    return before + rest.partition(_MASS_SECTION[1])[2] if start else deck


def _masses(
    loads: list[dict[str, Any]], analysis_type: str, surfaces: _LoadSurfaces,
) -> tuple[list[dict[str, Any]], list[str]]:
    """``loads`` without the added masses, and the model cards that stand for them.

    In a modal analysis a mass vibrates with the part. Otherwise it acts through its weight, which is a remote force.
    """
    masses = [ld for ld in loads if ld.get("kind") == "mass"]
    rest = [ld for ld in loads if ld.get("kind") != "mass"]
    if not masses:
        return loads, []
    if analysis_type != "modal":
        gravity = [ld for ld in rest if ld.get("kind") == "gravity"]
        if not gravity:
            raise MissingSetupError("An added mass acts through its weight here. Add a gravity load, or use analysis_type modal.")
        pull = [sum(ld["vector"][i] for ld in gravity) for i in range(3)]
        return rest + [{**m, "kind": "remote_force", "vector": [m["value"] * c for c in pull]} for m in masses], []
    from aieng.simulation.surface_loads import added_mass_cards

    groups: dict[str, list[dict[str, Any]]] = {}
    for mass in masses:
        groups.setdefault(mass["group"], []).append(mass)
    node, element = max(surfaces.nodes, default=0) + 1, surfaces.last_element + 1
    cards = [_MASS_SECTION[0]]
    for number, members in enumerate(groups.values(), start=1):
        facets = list(dict.fromkeys(f for m in members for f in surfaces.facets(str(m["target"]))))
        try:
            cards += added_mass_cards(facets, surfaces.nodes, members[0]["value"], members[0]["point"],
                                      f"ADDED_MASS_{number}", node, element)
        except ValueError as exc:
            raise DeckGenerationError(f"mass load '{members[0]['group']}': {exc}") from exc
        node, element = node + 4, element + 1
    return rest, [*cards, _MASS_SECTION[1], ""]


def _refuse_unsupported_loads(loads: list[dict[str, Any]]) -> None:
    """A load type with no card here was read as a force, usually of 0 N."""
    for load in loads:
        kind = str(load.get("type") or "force").strip().lower()
        if kind not in _LOAD_TYPES:
            raise MissingSetupError(
                f"Load '{load.get('id', 'unknown')}' has type {load['type']!r}, which this "
                f"generator cannot emit. Supported: {', '.join(_LOAD_TYPES)}. Remove it, or "
                "state it as an equivalent force or pressure."
            )


def _is_pressure(load: dict[str, Any]) -> bool:
    return str(load.get("type") or "").strip().lower() == "pressure"


def _pressure_entry(load: dict[str, Any]) -> dict[str, Any]:
    """A pressure load in the emitter's shape: ``{id, target, pressure}`` (MPa).

    Positive pressure pushes INTO the face (against its outward normal) — the
    CalculiX/Abaqus ``P`` convention — so a tensile edge load is negative.

    A missing, non-numeric or non-finite magnitude is refused: defaulting it to
    0 MPa emits a `*DLOAD` that loads nothing, and the all-loads-zero warning
    cannot see it when any other load is non-zero.
    """
    import math

    raw = load.get("pressure_mpa", load.get("value"))
    try:
        pressure = float(raw) if not isinstance(raw, bool) else float("nan")
    except (TypeError, ValueError):
        pressure = float("nan")
    if not math.isfinite(pressure):
        raise DeckGenerationError(
            f"Pressure load '{load.get('id', 'unknown')}' has no finite pressure_mpa "
            f"(got {raw!r}); refusing to emit it as 0 MPa."
        )
    return {"id": load.get("id", "unknown"), "target": load.get("target"), "pressure": pressure}


def _load_components(direction: Any, magnitude: float) -> list[tuple[int, float]]:
    """Return signed load components for CalculiX DOFs 1..3.

    Setup loads express ``value_n`` as a total force magnitude plus a direction
    vector. Preserve the sign and every non-zero component; dropping everything
    except the dominant axis would silently rotate diagonal or negative loads.
    """
    if isinstance(direction, list) and len(direction) >= 3:
        components: list[tuple[int, float]] = []
        for dof, raw in enumerate(direction[:3], start=1):
            try:
                component = float(raw)
            except (TypeError, ValueError):
                component = 0.0
            if abs(component) > 1e-9:
                components.append((dof, magnitude * component))
        if components:
            return components

    dof = _primary_dof_from_direction(direction)
    return [(dof, magnitude)]


# ---------------------------------------------------------------------------
# Deck assembly
# ---------------------------------------------------------------------------


def _count_nset_nodes(source_deck_text: str) -> dict[str, int]:
    """Count the nodes in each ``*NSET`` defined in the (source) deck.

    A concentrated ``*CLOAD`` applied to an NSET is applied by CalculiX to EVERY
    node in that set, so to represent a *total* force on a face the per-node value
    must be ``total / n_nodes``. These counts let the step builder do that
    division. Tolerant of comma- or space-attached headers (``*NSET, NSET=X`` and
    ``*NSET,NSET=X``).
    """
    counts: dict[str, int] = {}
    current: str | None = None
    for raw in source_deck_text.splitlines():
        stripped = raw.strip()
        upper = stripped.upper()
        if upper.startswith("*"):
            current = None
            if upper.split(",")[0].split()[0] == "*NSET":
                for token in stripped.replace(" ", "").split(","):
                    if token.upper().startswith("NSET="):
                        current = token.split("=", 1)[1]
                        counts.setdefault(current, 0)
            continue
        if current and stripped and not stripped.startswith("**"):
            counts[current] += sum(1 for p in stripped.split(",") if p.strip())
    return counts


def _last_element(deck: str) -> int:
    """The highest element number of a deck, whatever the element type."""
    last, reading, goes_on = 0, False, False
    for line in deck.splitlines():
        if line.startswith("*"):
            if not line.startswith("**"):
                reading, goes_on = _keyword_head(line) == "*ELEMENT", False
        elif reading and line.strip():
            if not goes_on:
                last = max(last, int(line.split(",")[0]))
            goes_on = line.rstrip().endswith(",")
    return last


class _LoadSurfaces:
    """How a load on a node set reaches the nodes: by the faces that set covers.

    Built once per deck from the source deck's mesh. ``nodal_shares(target)``
    returns ``{node: share}`` summing to 1 — the traction-consistent split over
    the set's free element faces (see :mod:`aieng.simulation.surface_loads`) —
    or ``None`` when the set covers no element face (a point or line load, or a
    non-tetrahedral mesh), in which case the caller keeps CalculiX's per-node
    ``*CLOAD`` semantics and divides the total equally, and says so.
    """

    def __init__(self, source_deck_text: str) -> None:
        from aieng.simulation import surface_loads as _sl

        self._sl = _sl
        self.node_counts = _count_nset_nodes(source_deck_text)
        try:
            self.nodes, elements, self.nsets = _sl.parse_mesh(source_deck_text)
            self.free = _sl.free_facets(elements)
        except Exception:  # noqa: BLE001 - an unparseable mesh keeps the old split
            self.nodes, self.nsets, self.free, elements = {}, {}, [], []
        # Only a mesh read completely can say which bodies are connected.
        solids = {_element_type(line) for line in source_deck_text.splitlines() if _keyword_head(line) == "*ELEMENT"}
        others = {kind for kind in solids if kind.startswith("C3D")} - {"C3D4", "C3D10"}
        self.elements: list[Any] = [] if others else elements
        self.last_element = _last_element(source_deck_text)
        self._facets: dict[str, list[Any]] = {}

    def facets(self, target: str) -> list[Any]:
        if target not in self._facets:
            members = self.nsets.get(target)
            self._facets[target] = (
                self._sl.facets_within(self.free, members) if members else []
            )
        return self._facets[target]

    def nodal_shares(self, target: str) -> dict[int, float] | None:
        shares = self._sl.consistent_weights(self.facets(target), self.nodes)
        return shares or None


def _distributed_lines(
    loads: list[dict[str, Any]],
    surfaces: _LoadSurfaces,
    warnings: list[str],
    *,
    dof_of: Any,
    kind: str,
) -> list[str]:
    """Data lines distributing each load's TOTAL value over its target set.

    ``dof_of(load)`` gives the DOF column (1-3 for force, 11 for heat flux).
    A set that covers element faces gets the traction-consistent nodal split;
    one that does not (a point/line set) gets ``total / n_nodes`` per node,
    with a warning when that is more than one node, because the equal split is
    then a statement about the load the setup did not make.
    """
    out: list[str] = []
    for load in loads:
        target = str(load.get("target", "unknown"))
        total = float(load.get("value", 0.0) or 0.0)
        dof = dof_of(load)
        shares = surfaces.nodal_shares(target)
        if shares:
            for node in sorted(shares):
                out.append(f"{node}, {dof}, {total * shares[node]:.8g}")
            continue
        n_nodes = surfaces.node_counts.get(target, 0)
        if n_nodes > 0:
            per_node = total / n_nodes
            if n_nodes > 1 and total:
                warnings.append(
                    f"{kind} on '{target}': the node set covers no tetrahedral "
                    f"element face, so the total is split equally over its "
                    f"{n_nodes} nodes (a concentrated/line load), not distributed "
                    "as a surface traction."
                )
        else:
            per_node = total
            if total:
                warnings.append(
                    f"{kind} on '{target}': node count unknown, applying the value "
                    f"per node (CalculiX semantics) instead of distributing "
                    f"a total — verify the resulting magnitude."
                )
        out.append(f"{target}, {dof}, {per_node:.6f}")
    return out


def _resultant_lines(loads: list[dict[str, Any]], surfaces: _LoadSurfaces) -> list[str]:
    """``*CLOAD`` lines of torque, remote-force, point-force and bearing loads.

    The faces of one load are taken together: a torque on a bolt pattern turns
    the pattern, not each hole about itself.
    """
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for load in loads:
        groups.setdefault((load["kind"], load["group"]), []).append(load)
    out: list[str] = []
    for (kind, group), members in groups.items():
        facets = list(dict.fromkeys(
            f for member in members for f in surfaces.facets(str(member["target"]))
        ))
        load = members[0]
        try:
            if kind == "bearing":
                forces = bearing_forces(facets, surfaces.nodes, load["vector"])
            elif kind == "torque":
                forces = resultant_forces(facets, surfaces.nodes, (0, 0, 0), load["vector"])
            elif kind == "point_force":
                forces = point_forces(facets, surfaces.nodes, load["vector"], load["point"])
            else:
                forces = resultant_forces(
                    facets, surfaces.nodes, load["vector"], (0, 0, 0), load["point"])
        except ValueError as exc:
            raise DeckGenerationError(f"{kind} load '{group}': {exc}") from exc
        peak = max(abs(c) for force in forces.values() for c in force)
        for node in sorted(forces):
            out += [f"{node}, {dof}, {component:.8g}"
                    for dof, component in enumerate(forces[node], start=1)
                    if abs(component) > 1e-12 * peak]
    return out


def _pressure_lines(
    loads: list[dict[str, Any]], surfaces: _LoadSurfaces
) -> list[str]:
    """``*DLOAD`` face pressures, one line per covered element face.

    A pressure cannot fall back to a nodal split — its direction is the surface
    normal, which a node set does not carry — so a target that covers no
    element face is refused rather than dropped.
    """
    out: list[str] = []
    for load in loads:
        target = str(load.get("target", "unknown"))
        facets = surfaces.facets(target)
        if not facets:
            raise DeckGenerationError(
                f"Pressure load '{load.get('id', 'unknown')}' on '{target}': the "
                "node set covers no tetrahedral element face, so there is no "
                "surface to apply a pressure to. Re-bind it to a face of the "
                "current mesh."
            )
        value = _fmt_card_number(float(load.get("pressure", 0.0)))
        for facet in sorted(facets, key=lambda f: (f.element_id, f.face_number)):
            out.append(f"{facet.element_id}, P{facet.face_number}, {value}")
    return out


def _heat_lines(loads: list[dict[str, Any]], held: set[str], surfaces: _LoadSurfaces) -> list[str]:
    """``*CFLUX`` and ``*FILM`` of the heat put in and the convection that takes it out.

    Convection on the whole part acts on every free face that has no heat, temperature or convection of its own."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for load in loads:
        groups.setdefault((load["kind"], load["group"]), []).append(load)
    taken = {facet for target in {str(load["target"]) for load in loads} - {WHOLE_PART} | held
             for facet in surfaces.facets(target)}
    flux: dict[int, float] = {}
    film: list[str] = []
    for (kind, group), members in groups.items():
        targets = {str(member["target"]) for member in members}
        facets = ([f for f in surfaces.free if f not in taken] if WHOLE_PART in targets
                  else list(dict.fromkeys(f for target in sorted(targets) for f in surfaces.facets(target))))
        if not facets:
            raise DeckGenerationError(f"{kind} load '{group}' covers no face of the mesh.")
        if kind == "heat":
            for node, share in surfaces._sl.consistent_weights(facets, surfaces.nodes).items():
                flux[node] = flux.get(node, 0.0) + share * members[0]["value"]
        else:
            tail = f"{_fmt_card_number(members[0]['ambient'])}, {_fmt_card_number(members[0]['film'])}"
            film += [f"{f.element_id}, F{f.face_number}, {tail}" for f in facets]
    return ((["*CFLUX"] + [f"{node}, 11, {flux[node]:.8g}" for node in sorted(flux)] if flux else [])
            + (["*FILM"] + film if film else []))


def _extract_solid_section_materials(source_deck_text: str) -> set[str]:
    """Extract material names referenced by *SOLID SECTION in the source deck."""
    materials: set[str] = set()
    for line in source_deck_text.splitlines():
        stripped = line.strip().upper()
        if stripped.startswith("*SOLID SECTION"):
            for part in stripped.split(","):
                p = part.strip()
                if p.startswith("MATERIAL="):
                    materials.add(p.split("=", 1)[1].strip())
    return materials


def _fmt_card_number(value: Any) -> str:
    """Format a numeric value for a CalculiX card field.

    CalculiX reads card fields with a fixed maximum width; an 18-digit float repr
    (e.g. ``2.6999999999999998e-09`` produced by a unit conversion) overflows it
    and aborts with ``*ERROR reading ...``. Clamp numbers to 8 significant figures
    (ample engineering precision). Non-numeric values pass through as ``str``.
    """
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return f"{value:.8g}"
    return str(value)


def _cycle_cards(
    cycle: Any, reference: float, bcs: list[dict[str, Any]], surfaces: _LoadSurfaces,
) -> tuple[list[str], list[str]]:
    """Build model amplitudes and the transient procedure with its in-step BCs."""
    if not isinstance(cycle, dict) or set(cycle) != {"time_step_s", "temperatures_c"}:
        raise DeckGenerationError("thermal_cycle requires exactly time_step_s and temperatures_c.")
    dt = _cycle_number(cycle["time_step_s"], "time_step_s")
    if dt <= 0:
        raise DeckGenerationError("thermal_cycle time_step_s must be positive.")
    curves = cycle["temperatures_c"]
    if not isinstance(curves, dict) or not curves:
        raise DeckGenerationError("thermal_cycle temperatures_c requires at least one NSET curve.")

    nsets = {name.upper(): nodes for name, nodes in surfaces.nsets.items()}
    if not surfaces.nodes or set(nsets.get("NALL", [])) != surfaces.nodes.keys():
        raise DeckGenerationError("thermal_cycle requires NALL covering all nodes for initial temperature.")
    thermal = {}
    for bc in bcs:
        start, end = bc.get("dof_start", 1), bc.get("dof_end", 3)
        if type(start) is not int or type(end) is not int:
            raise DeckGenerationError("thermal_cycle requires integer boundary DOFs.")
        if start < 11 and end < 11:
            continue
        if not isinstance(bc.get("target"), str):
            raise DeckGenerationError("thermal_cycle requires a named NSET for DOF 11.")
        name = bc["target"].upper()
        if start != 11 or end != 11 or name in thermal or not nsets.get(name):
            raise DeckGenerationError(f"thermal_cycle requires one DOF 11 BC per temperature NSET: {name}.")
        if any(node not in surfaces.nodes for node in nsets[name]):
            raise DeckGenerationError(f"thermal_cycle NSET {name} has unknown nodes.")
        if _cycle_number(bc.get("value"), name) != reference:
            raise DeckGenerationError(f"DOF 11 BC on {name} must equal reference_temperature.")
        thermal[name] = bc

    amplitudes = []
    boundaries = []
    varied = set()
    total = None
    for i, (target, pairs) in enumerate(curves.items(), 1):
        name = target.upper()
        if name not in thermal or name in varied:
            raise DeckGenerationError(f"thermal_cycle needs a unique DOF 11 BC for {target}.")
        varied.add(name)
        if not isinstance(pairs, list) or not 2 <= len(pairs) <= 101:
            raise DeckGenerationError(f"{target} requires 2 to 101 thermal_cycle knots.")
        amp = f"CYCLE_{i}"
        amplitudes.append(f"*AMPLITUDE, NAME={amp}")
        previous = -1
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise DeckGenerationError(f"{target} needs [time_s, absolute_temp_C] knots.")
            time = _cycle_number(pair[0], "time_s")
            temperature = _cycle_number(pair[1], "absolute_temp_C")
            if previous == -1 and (time != 0 or temperature != reference):
                raise DeckGenerationError(f"{target} must start at [0, reference_temperature].")
            ratio = time / dt
            if not 0 <= ratio < 101 or not math.isclose(ratio, round(ratio), rel_tol=1e-12):
                raise DeckGenerationError(f"{target} must align to time_step_s within 100 increments.")
            if not previous < round(ratio) <= 100:
                raise DeckGenerationError(f"{target} times must strictly increase within 100 increments.")
            previous = round(ratio)
            amplitudes.append(f"{time:.12g}, {_fmt_card_number(temperature)}")
        if total is not None and not math.isclose(total, time, rel_tol=1e-12):
            raise DeckGenerationError("thermal_cycle curves must have the same end time.")
        total = time
        boundaries += [f"*BOUNDARY, AMPLITUDE={amp}", f"{thermal[name]['target']}, 11, 11, 1"]

    varying_nodes = set()
    for name in varied:
        if varying_nodes.intersection(nsets[name]):
            raise DeckGenerationError(f"Overlapping thermal_cycle NSETs at {name}.")
        varying_nodes.update(nsets[name])
    for name in thermal.keys() - varied:
        if varying_nodes.intersection(nsets[name]):
            raise DeckGenerationError(f"Fixed temperature {name} overlaps a thermal_cycle NSET.")
    return amplitudes, ["*UNCOUPLED TEMPERATURE-DISPLACEMENT, DIRECT", f"{dt:.12g}, {total:.12g}", *boundaries]


def _assemble_deck(
    manifest: dict[str, Any],
    run_id: str,
    source_deck_text: str | None,
    materials: list[dict[str, Any]],
    boundary_conditions: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    solver_settings: dict[str, Any] | None,
    warnings: list[str],
    analysis_type: str = "static",
    part_boxes: dict[str, Any] | None = None,
) -> str:
    """Assemble the complete CalculiX deck text."""
    model_id = manifest.get("model_id", "unknown_model")
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    # Strain-free reference temperature for thermal expansion (thermal-structural).
    _ss = solver_settings if isinstance(solver_settings, dict) else {}
    surfaces = _LoadSurfaces(source_deck_text or "")
    cycle_step = None
    if "thermal_cycle" in _ss:
        _ref_temp = _cycle_number(_ss.get("reference_temperature"), "reference_temperature")
        amplitudes, cycle_step = _cycle_cards(_ss["thermal_cycle"], _ref_temp, boundary_conditions, surfaces)
        varying = {target.upper() for target in _ss["thermal_cycle"]["temperatures_c"]}
        boundary_conditions = [
            bc for bc in boundary_conditions
            if bc.get("dof_start") != 11 or bc["target"].upper() not in varying
        ]
    else:
        try:
            _ref_temp = float(_ss.get("reference_temperature", _ss.get("ref_temperature", 0.0)) or 0.0)
        except (TypeError, ValueError):
            _ref_temp = 0.0

    lines: list[str] = []

    # CalculiX echoes only 66 bytes per FRD 1U record. Keep the run suffix
    # intact; the manifest already identifies the model.
    title = f"AIENG generated solver input - model_id={model_id} run_id={run_id}"
    if not title.isascii() or len(title) > 66:
        title = f"AIENG run_id={run_id}"
        if not title.isascii() or len(title) > 66:
            warnings.append(
                "The full run_id cannot fit the 66-byte ASCII FRD heading. "
                "Use a shorter ASCII run_id for verifiable set displacements."
            )
    lines += [
        "*HEADING",
        title,
        f"Generated at: {now}",
        "**",
        "** This deck was assembled by aieng.simulation.deck_generator.",
        "** Mesh and element/node sets are preserved from the source solver deck.",
        "** Material definitions reflect the current simulation/setup.yaml state.",
        "**",
    ]

    # ---- Mesh section (preserved from source deck) ----
    mesh_section = _extract_mesh_section(source_deck_text) if source_deck_text else None
    if mesh_section:
        lines.append("** --- Mesh section (from source_solver_deck.inp) ---")
        lines.append(mesh_section)
        lines.append("")
    else:
        # Should not reach here because readiness check catches missing mesh,
        # but keep defensive.
        lines.append("** ERROR: No mesh section available.")

    # ---- Material name reconciliation ----
    # If the source deck's *SOLID SECTION references a material name that does
    # not match setup.yaml, align the setup material name so the deck stays
    # runnable.  This is the honest path: generator does not edit mesh-to-
    # material mapping, only the material property values.
    solid_mats = _extract_solid_section_materials(source_deck_text or "")
    if len(materials) == 1 and len(solid_mats) == 1:
        setup_name = materials[0].get("name", "")
        solid_name = list(solid_mats)[0]
        if setup_name != solid_name:
            warnings.append(
                f"Renaming setup material '{setup_name}' to '{solid_name}' "
                f"so it matches the *SOLID SECTION reference in the source deck."
            )
            materials[0]["name"] = solid_name
    elif solid_mats:
        setup_names = {str(m.get("name", "")).upper() for m in materials}
        for sm in solid_mats:
            if sm not in setup_names:
                warnings.append(
                    f"*SOLID SECTION references material '{sm}' which is not defined "
                    f"in simulation/setup.yaml. The solver may fail."
                )

    # ---- Material definitions ----
    if materials:
        lines.append("** --- Material definitions ---")
        for mat in materials:
            name = mat.get("name", "unnamed")
            elastic = mat.get("elastic")
            density = mat.get("density")
            conductivity = mat.get("conductivity")
            expansion = mat.get("expansion")
            lines.append(f"*MATERIAL, NAME={name}")
            if isinstance(elastic, dict):
                e = _fmt_card_number(elastic.get("youngs_modulus", ""))
                nu = _fmt_card_number(elastic.get("poisson_ratio", ""))
                lines += ["*ELASTIC", f"{e}, {nu}"]
            if density is not None:
                lines += ["*DENSITY", f"{_fmt_card_number(density)}"]
            if cycle_step:
                lines += ["*SPECIFIC HEAT", _fmt_card_number(mat["specific_heat"])]
            # Thermal conductivity (*CONDUCTIVITY) — required for a heat-transfer
            # analysis; harmless extra material data for a structural one.
            if conductivity is not None:
                lines += ["*CONDUCTIVITY", f"{_fmt_card_number(conductivity)}"]
            # Thermal expansion (*EXPANSION) — drives thermal stress in a
            # thermal-structural run. ZERO sets the strain-free reference temperature.
            if expansion is not None:
                lines += [
                    f"*EXPANSION, ZERO={_fmt_card_number(_ref_temp)}",
                    f"{_fmt_card_number(expansion)}",
                ]
            lines.append("")
    else:
        lines.append("** WARNING: No material definitions available.")

    loads, mass_cards = _masses(loads, analysis_type, surfaces)
    lines += mass_cards

    # ---- Boundary conditions ----
    if cycle_step:
        lines += amplitudes
    if boundary_conditions:
        lines.append("** --- Boundary conditions ---")
        whole_dofs = [bc for bc in boundary_conditions if bc.get("dof_start") != 0]
        if whole_dofs:
            lines.append("*BOUNDARY")
        for bc in whole_dofs:
            target = bc.get("target", "unknown")
            dof_start = bc.get("dof_start", 1)
            dof_end = bc.get("dof_end", 3)
            value = bc.get("value", 0.0)
            if cycle_step and dof_start == 11:
                value = _fmt_card_number(_ref_temp)
            lines.append(f"{target}, {dof_start}, {dof_end}, {value}")
        try:
            lines += constraint_lines(
                boundary_conditions, surfaces.nodes, surfaces.nsets,
                require_held=analysis_type in ("static", "buckling", "thermal_structural"),
                elements=surfaces.elements,
                part_boxes=part_boxes,
            )
        except ValueError as exc:
            raise DeckGenerationError(str(exc)) from exc
        lines.append("")

    if any(ld.get("kind") == "gravity" for ld in loads) and analysis_type != "modal":
        no_density = [str(m.get("name")) for m in materials if m.get("density") is None]
        if no_density:
            raise MissingSetupError(
                f"A gravity load needs the density of every material; missing for {', '.join(no_density)}."
            )

    # ---- Initial temperature (thermal-structural) ----
    # *EXPANSION strain is computed relative to this strain-free reference; set
    # every node to the reference temperature so the *UNCOUPLED step's computed
    # temperature field produces the correct (T - T_ref) thermal strain. Uses the
    # NALL node set emitted by the source-deck builder.
    if analysis_type == "thermal_structural":
        lines.append("** --- Initial temperature (strain-free reference) ---")
        lines += ["*INITIAL CONDITIONS, TYPE=TEMPERATURE", f"NALL, {_fmt_card_number(_ref_temp)}"]
        lines.append("")
        if not any(m.get("expansion") is not None for m in materials):
            warnings.append(
                "Thermal-structural analysis needs a material *EXPANSION coefficient "
                "to produce thermal stress; none was found — the displacement field "
                "will be zero."
            )

    # A modal (*FREQUENCY) analysis needs *DENSITY to form the mass matrix.
    if analysis_type == "modal" and not any(
        m.get("density") is not None for m in materials
    ):
        warnings.append(
            "Modal analysis requires material density (*DENSITY) to build the mass "
            "matrix; none was found — eigenfrequencies cannot be computed."
        )

    # ---- Step (analysis-type-specific; CalculiX *CLOAD is step-dependent, so
    #      loads are emitted inside the step here, not before it) ----
    lines.append(f"** --- Step ({analysis_type}) ---")
    lines += _step_block(analysis_type, solver_settings, loads, warnings, surfaces, cycle_step,
                         {str(bc.get("target")) for bc in boundary_conditions if bc.get("dof_start") == 11})

    return "\n".join(lines) + "\n"


def _keyword_head(line: str) -> str:
    """Bare keyword of a CalculiX card line, handling a comma-attached first
    parameter (gmsh emits `*ELSET,ELSET=EALL` with no space)."""
    tokens = line.upper().strip().split()
    return tokens[0].split(",")[0] if tokens else ""


def _element_type(header: str) -> str:
    """Parse the TYPE= value from an *ELEMENT header (case-insensitive)."""
    for part in header.upper().replace(" ", "").split(","):
        if part.startswith("TYPE="):
            return part[len("TYPE=") :]
    return ""


def _extract_mesh_section(source_deck_text: str) -> str:
    """Extract the SOLID mesh section from a CalculiX deck.

    Preserves *NODE, 3D-solid *ELEMENT (``C3D*``) blocks, *NSET, *SOLID/*SHELL/
    *BEAM SECTION and *SURFACE, plus *ELSET blocks filtered to the surviving
    solid element ids. 2D/plane/shell element blocks (``CPS*``, ``CPE*``,
    ``CAX*``, ``S3``/``S4``…, ``B*``…) are dropped — ccx's ``gen3delem`` aborts
    on plane-stress/strain/axisymmetric elements in a 3D model — along with any
    *ELSET that referenced only those elements (e.g. gmsh's ``Surface*`` sets).
    Stops at non-mesh keywords (e.g. *MATERIAL, *BOUNDARY, *STEP). Mirrors the
    solid-only synthesis path so imported raw-gmsh source decks are solvable.
    """

    def _is_mesh_keyword(line: str) -> bool:
        upper = line.upper().strip()
        tokens = upper.split()
        if not tokens:
            return False
        head = tokens[0].split(",")[0]
        if head == "*NODE":
            second = tokens[1].split(",")[0] if len(tokens) > 1 else ""
            return second not in {"FILE", "PRINT", "OUTPUT"}
        return head in _MESH_KEYWORDS

    lines = source_deck_text.splitlines()

    # Pass 1: collect the ids of elements in kept (3D solid) *ELEMENT blocks.
    solid_ids: set[str] = set()
    in_solid_elem = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("**"):
            continue
        if stripped.startswith("*"):
            in_solid_elem = (
                _keyword_head(stripped) == "*ELEMENT"
                and _element_type(stripped).startswith("C3D")
            )
            continue
        if in_solid_elem:
            first = stripped.split(",")[0].strip()
            if first:
                solid_ids.add(first)

    # Pass 2: emit the solid mesh section, filtering *ELSET id lists.
    out: list[str] = []
    block: str | None = None  # "keep" | "skip" | "elset" | None
    elset_header: str | None = None
    elset_generate = False
    elset_ids: list[str] = []

    def _flush_elset() -> None:
        nonlocal elset_header, elset_ids, elset_generate
        if elset_header is not None:
            if elset_generate:
                # Cannot membership-filter a GENERATE range; keep verbatim.
                out.append(elset_header)
                out.extend(elset_ids)
            else:
                kept = [i for i in elset_ids if i in solid_ids]
                if kept:
                    out.append(elset_header)
                    for k in range(0, len(kept), 16):
                        out.append(", ".join(kept[k : k + 16]))
        elset_header = None
        elset_ids = []
        elset_generate = False

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("**"):
            if block == "keep":
                out.append(line)
            continue

        if stripped.startswith("*"):
            _flush_elset()
            head = _keyword_head(stripped)
            if head == "*ELEMENT":
                if _element_type(stripped).startswith("C3D"):
                    block = "keep"
                    out.append(line)
                else:
                    block = "skip"
            elif head == "*ELSET":
                block = "elset"
                elset_header = line
                elset_ids = []
                elset_generate = "GENERATE" in stripped.upper()
            elif _is_mesh_keyword(stripped):
                block = "keep"
                out.append(line)
            else:
                block = None
            continue

        if block == "keep":
            out.append(line)
        elif block == "elset":
            if elset_generate:
                elset_ids.append(line)
            else:
                elset_ids.extend(t.strip() for t in stripped.split(",") if t.strip())

    _flush_elset()
    return "\n".join(out)


def _resolve_step_name(solver_settings: dict[str, Any] | None) -> str:
    """Derive a step name from solver settings, if available."""
    if isinstance(solver_settings, dict):
        name = solver_settings.get("step_name") or solver_settings.get("analysis_type")
        if isinstance(name, str) and name:
            return name.replace(" ", "_")
    return "LoadStep"


# Supported CalculiX analysis types. Modal/buckling are linear eigenvalue
# analyses CalculiX solves natively (`*FREQUENCY` / `*BUCKLE`); static is the
# default. Aliases map common spellings to the canonical key.
#: The enumeration IS the contract, now that an unlisted value is refused rather
#: than aliased to `static`. That trade is deliberate: an unlisted spelling of
#: something supported costs one clear error naming the supported set, while an
#: unsupported PHYSICS used to cost a silently wrong answer wearing the
#: requested label. Failing closed also finds the gaps cheaply — turning the
#: refusal on immediately surfaced `static_structural`, used 10 times in this
#: repo and as common here as `linear_static`, which was already listed.
_ANALYSIS_TYPE_ALIASES: dict[str, str] = {
    "": "static",
    "static": "static",
    "linear_static": "static",
    "static_structural": "static",
    "modal": "modal",
    "frequency": "modal",
    "eigenfrequency": "modal",
    "eigen": "modal",
    "natural_frequency": "modal",
    "buckling": "buckling",
    "buckle": "buckling",
    "linear_buckling": "buckling",
    "thermal": "thermal",
    "heat_transfer": "thermal",
    "heat": "thermal",
    "steady_state_thermal": "thermal",
    "thermal_steady_state": "thermal",
    "conduction": "thermal",
    "thermal_structural": "thermal_structural",
    "thermal_stress": "thermal_structural",
    "thermomechanical": "thermal_structural",
    "coupled_temperature_displacement": "thermal_structural",
    "uncoupled_temperature_displacement": "thermal_structural",
    "thermal_expansion": "thermal_structural",
}


def _raw_analysis_type(
    solver_settings: dict[str, Any] | None, setup: dict[str, Any] | None
) -> str | None:
    """The `analysis_type` as authored, before aliasing. `None` when absent."""
    raw: Any = None
    if isinstance(solver_settings, dict):
        raw = solver_settings.get("analysis_type") or solver_settings.get("step_type")
    if not raw and isinstance(setup, dict):
        raw = setup.get("analysis_type")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def unsupported_analysis_type(
    solver_settings: dict[str, Any] | None, setup: dict[str, Any] | None = None
) -> str | None:
    """The authored `analysis_type` if this generator cannot emit it, else None.

    ABSENT and UNRECOGNIZED are different facts and used to share an answer.
    `analysis_type` is a free-text string on `cae.setup_static` and is written
    verbatim by `cae.apply_setup_patch`, so `analysis_type: "fatigue"` was
    accepted, aliased to `static` by the `.get(key, "static")` fallback, emitted
    as a `*STATIC` step, solved, and returned stamped `executed_solver_result`
    — while `solver_settings.json` still said `fatigue`. A request for physics
    this tool does not have became a static answer wearing the requested label.

    Absent still means `static`: that is the documented default for a setup that
    never named one. A present-but-unrecognized value is a refusal.
    """
    raw = _raw_analysis_type(solver_settings, setup)
    if raw is None:
        return None
    key = raw.lower().replace("-", "_").replace(" ", "_")
    return None if key in _ANALYSIS_TYPE_ALIASES else raw


def supported_analysis_types() -> list[str]:
    """The canonical analysis types this generator can emit."""
    return sorted({v for v in _ANALYSIS_TYPE_ALIASES.values()})


def normalize_analysis_type(
    solver_settings: dict[str, Any] | None, setup: dict[str, Any] | None = None
) -> str:
    """Return the canonical analysis type — ``static`` / ``modal`` / ``buckling`` / ...

    Reads ``analysis_type`` (or ``step_type``) from ``solver_settings`` first,
    then ``setup``; an ABSENT value is ``static``. An unrecognized value also
    maps here for backward compatibility, but callers that generate a deck must
    call :func:`unsupported_analysis_type` first and refuse — see its docstring.
    """
    raw = _raw_analysis_type(solver_settings, setup)
    key = (raw or "static").lower().replace("-", "_").replace(" ", "_")
    return _ANALYSIS_TYPE_ALIASES.get(key, "static")


def _step_block(
    analysis_type: str,
    solver_settings: dict[str, Any] | None,
    loads: list[dict[str, Any]],
    warnings: list[str],
    surfaces: _LoadSurfaces | None = None,
    cycle_step: list[str] | None = None,
    held_temperatures: set[str] = frozenset(),
) -> list[str]:
    """Build the analysis-type-specific *STEP block.

    CalculiX `*CLOAD` is step-dependent, so loads are emitted INSIDE the step
    (homogeneous `*BOUNDARY` stays in the model definition before the step).
    - static: `*STATIC` + loads + U/S output.
    - modal:  `*FREQUENCY` + N eigenvalues + mode-shape (U) output; loads ignored.
    - buckling: `*BUCKLE` + N factors + the reference load + U output.

    A force (or heat-flux) load's ``value`` is the intended TOTAL on its target
    node set, distributed by :func:`_distributed_lines` — traction-consistent
    over the element faces the set covers. A pressure load (``pressure``)
    becomes ``*DLOAD`` face pressures. Neither is ever silently dropped.
    """
    ss = solver_settings if isinstance(solver_settings, dict) else {}
    step_name = _resolve_step_name(solver_settings)
    surfaces = surfaces or _LoadSurfaces("")
    heat_loads = [ld for ld in loads if ld.get("kind") in HEAT_LOADS]
    if heat_loads and analysis_type not in ("thermal", "thermal_structural"):
        raise DeckGenerationError(
            f"Heat and convection act in a thermal or thermal_structural analysis, not in a {analysis_type} one.")
    heat_cards = _heat_lines(heat_loads, held_temperatures, surfaces) if heat_loads else []
    loads = [ld for ld in loads if ld not in heat_loads]
    gravity_loads = [ld for ld in loads if ld.get("kind") == "gravity"]
    resultant_loads = [ld for ld in loads if "kind" in ld and ld not in gravity_loads]
    force_loads = [ld for ld in loads if "pressure" not in ld and "kind" not in ld]
    pressure_loads = [ld for ld in loads if "pressure" in ld]

    def _mechanical_lines(forces: list[dict[str, Any]]) -> list[str]:
        out: list[str] = []
        if forces or resultant_loads:
            out.append("*CLOAD")
            out += _distributed_lines(
                forces, surfaces, warnings,
                dof_of=lambda load: load.get("dof", 2), kind="Load",
            )
            out += _resultant_lines(resultant_loads, surfaces)
        if pressure_loads or gravity_loads:
            out.append("*DLOAD")
            out += _pressure_lines(pressure_loads, surfaces)
            for load in gravity_loads:
                size = math.hypot(*load["vector"])
                out.append(", ".join([WHOLE_PART, "GRAV", _fmt_card_number(size)]
                                     + [_fmt_card_number(c / size) for c in load["vector"]]))
        return out

    def _cflux_lines() -> list[str]:
        if pressure_loads or gravity_loads or resultant_loads:
            raise DeckGenerationError(
                "A mechanical load (pressure, gravity, torque, remote force, point force or bearing) was "
                "given for a heat-transfer analysis; a thermal step takes heat flux (a total "
                "on a face)."
            )
        if not force_loads:
            return []
        return ["*CFLUX"] + _distributed_lines(
            force_loads, surfaces, warnings, dof_of=lambda _load: 11, kind="Heat flux",
        )

    def _int_setting(*keys: str, default: int, lo: int, hi: int) -> int:
        for k in keys:
            if k in ss:
                try:
                    return max(lo, min(int(ss[k]), hi))
                except (TypeError, ValueError):
                    break
        return default

    if analysis_type == "modal":
        n = _int_setting("num_modes", "num_eigenvalues", default=10, lo=1, hi=100)
        return [
            f"*STEP, NAME={step_name}",
            "*FREQUENCY, STORAGE=YES",
            f"{n}",
            "*NODE FILE",
            "U",
            "*END STEP",
        ]

    if analysis_type == "buckling":
        n = _int_setting("num_factors", "num_modes", default=5, lo=1, hi=50)
        if not loads:
            warnings.append(
                "Buckling analysis has no reference load (*CLOAD); buckling factors "
                "are meaningless without one — add a reference load."
            )
        block = [f"*STEP, NAME={step_name}", "*BUCKLE", f"{n}"]
        if loads:
            block += _mechanical_lines(force_loads)
        block += ["*NODE FILE", "U", "*END STEP"]
        return block

    if analysis_type == "thermal":
        # Steady-state heat conduction. Temperature boundary conditions
        # (`*BOUNDARY` on DOF 11) live in the model definition before the step and
        # drive the field; a heat flux (`*CFLUX` on DOF 11, a TOTAL over the face
        # distributed like a force) is an optional in-step driver. NT = nodal
        # temperature output.
        block = [f"*STEP, NAME={step_name}", "*HEAT TRANSFER, STEADY STATE"]
        block += _cflux_lines() + heat_cards
        block += ["*NODE FILE", "NT", "*END STEP"]
        return block

    if analysis_type == "thermal_structural":
        # Sequential thermal stress in one *UNCOUPLED step: solve the temperature
        # field, then the displacement field it induces. Only varying temperature
        # BCs move into the step; material *EXPANSION + the reference *INITIAL
        # CONDITIONS turn (T - T_ref) into thermal strain → stress. Outputs the
        # temperature (NT), displacement (U) and stress (S) fields.
        #
        # Both kinds of load are meaningful here, so they are told apart by DOF
        # (AGENTS.md: a heat flux is a load on DOF 11) rather than all being
        # read as heat: a DOF-11 load is a *CFLUX, a DOF 1-3 force a *CLOAD,
        # and a pressure a *DLOAD. Every force used to become a heat flux.
        block = [f"*STEP, NAME={step_name}"]
        block += cycle_step or ["*UNCOUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE"]
        heat = [ld for ld in force_loads if ld.get("dof") == 11]
        mechanical = [ld for ld in force_loads if ld.get("dof") != 11]
        if heat:
            block += ["*CFLUX"] + _distributed_lines(
                heat, surfaces, warnings, dof_of=lambda _load: 11, kind="Heat flux",
            )
        block += heat_cards + _mechanical_lines(mechanical)
        block += ["*NODE FILE", "NT, U", "*EL FILE", "S", "*END STEP"]
        return block

    # static (default)
    block = [f"*STEP, NAME={step_name}", "*STATIC", "1.0, 1.0"]
    if loads:
        block += _mechanical_lines(force_loads)
    block += ["*NODE FILE", "U, RF", "*EL FILE", "S", "*END STEP"]
    return block


# ---------------------------------------------------------------------------
# Package I/O helpers
# ---------------------------------------------------------------------------


def next_run_id(names: set[str]) -> str:
    """The first `run_NNN` not already in the package.

    Public because two surfaces must name the SAME free id: the refusal below
    ("pass a new run_id, e.g. ...") and `cae.prepare_solver_run`, whose whole
    job is to say what to call next. Two independent guesses would eventually
    disagree, and the one that guessed `run_001` would be recommending the
    baseline the caller is comparing against.
    """
    used = set()
    for name in names:
        parts = name.split("/")
        if len(parts) > 2 and parts[0] == "simulation" and parts[1] == "runs":
            used.add(parts[2])
    index = 1
    while f"run_{index:03d}" in used:
        index += 1
    return f"run_{index:03d}"


MESH_METADATA_PATH = "simulation/mesh/mesh_metadata.json"


def source_deck_input_hash(read: Callable[[str], bytes | None]) -> str:
    """Hash the inputs that determine the synthesized source deck's NSETs/section.

    The binding LOGIC is an input too. A deck synthesized by an older binder
    would otherwise be served as up to date for unchanged setup files — the
    `stale-artifact` pattern — so the binder version is hashed alongside them.
    """
    h = hashlib.sha256()
    h.update(_NSET_BINDER_VERSION.encode())
    for member in (
        "simulation/mesh/mesh.inp",
        "simulation/mesh.inp",
        CAE_MAPPING_PATH,
        PARSED_MATERIALS_PATH,
        PARSED_BCS_PATH,
        PARSED_LOADS_PATH,
        SETUP_PATH,
        "geometry/topology_map.json",
    ):
        data = read(member)
        if data:
            h.update(member.encode())
            h.update(data)
    return h.hexdigest()


def _geometry_link(files: dict[str, bytes], deck_text: str) -> dict[str, str] | None:
    """Verify both production steps against the exact package snapshot used for assembly."""
    try:
        metadata = json.loads(files[MESH_METADATA_PATH])
        marker = json.loads(files[SYNTH_MARKER_PATH])
        mesh = files["simulation/mesh/mesh.inp"]
        source = files[SOURCE_DECK_PATH]
    except (KeyError, ValueError):
        return None
    step = next((files[name] for name in GEOMETRY_STEP_MEMBERS if files.get(name)), None)
    if not step or not mesh or not source or not isinstance(metadata, dict) or not isinstance(marker, dict):
        return None
    step_hash = hashlib.sha256(step).hexdigest()
    mesh_hash = hashlib.sha256(mesh).hexdigest()
    if (
        metadata.get("generator") != "gmsh"
        or metadata.get("step_sha256") != step_hash
        or metadata.get("mesh_sha256") != mesh_hash
        or marker.get("auto") is not True
        or marker.get("mesh_sha256") != mesh_hash
        or marker.get("source_deck_sha256") != hashlib.sha256(source).hexdigest()
        or marker.get("input_hash") != source_deck_input_hash(files.get)
    ):
        return None
    return {
        "step_sha256": step_hash,
        "mesh_sha256": mesh_hash,
        "solver_input_sha256": hashlib.sha256(deck_text.encode()).hexdigest(),
    }


def _mesh_geometry_revision(zf: zipfile.ZipFile) -> int | None:
    """What geometry the package's mesh was built for, or None if unrecorded."""
    try:
        raw = zf.read(MESH_METADATA_PATH)
        revision = json.loads(raw.decode("utf-8")).get("geometry_revision")
    except Exception:  # noqa: BLE001 - no mesh metadata is not an error here
        return None
    return int(revision) if isinstance(revision, int) else None


def _mesh_element_size(zf: zipfile.ZipFile) -> float | None:
    """The target element size (mm) the package's mesh was built with, or None."""
    try:
        size = json.loads(zf.read(MESH_METADATA_PATH).decode("utf-8")).get("target_size_mm")
    except Exception:  # noqa: BLE001 - no mesh metadata is not an error here
        return None
    return float(size) if isinstance(size, (int, float)) and size > 0 else None


def _setup_bindings(cae_mapping: Any) -> dict[str, list[str]]:
    """`{setup entity id: sorted face ids}` for everything this deck binds.

    Keyed by the BC/load id rather than the NSET name, because the NSET name is
    generated and can change without the physics changing, while the entity id
    is what the setup itself calls the thing.
    """
    if not isinstance(cae_mapping, dict):
        return {}
    out: dict[str, list[str]] = {}
    for mapping in cae_mapping.get("mappings") or []:
        target = mapping_target_id(mapping)
        if not target:
            continue
        faces = sorted(str(f) for f in (mapping.get("face_ids") or []))
        if faces:
            out[target] = faces
    return out


def _applied_mapping(
    cae_mapping: Any, bcs: list[dict[str, Any]], loads: list[dict[str, Any]]
) -> dict[str, Any]:
    """`cae_mapping` reduced to the entries whose NSET a BC or load of this deck uses."""
    if not isinstance(cae_mapping, dict):
        return {}
    applied = {
        str(entry.get("target"))
        for entry in list(bcs or []) + list(loads or [])
        if isinstance(entry, dict) and entry.get("target")
    }
    return {
        **cae_mapping,
        "mappings": [
            m for m in (cae_mapping.get("mappings") or [])
            if isinstance(m, dict) and str(m.get("cae_entity")) in applied
        ],
    }


def _setup_nsets(cae_mapping: Any, bcs: list[dict[str, Any]]) -> dict[str, list[str]]:
    """`{NSET name: sorted setup entity ids}` for the sets this deck defines.

    Every restraint this deck applies to a mapped set is listed under it, not
    only the one id the mapping entry names: split restraints on one set
    (x, y, z as three BCs) are one clamp, and a missing contributor read as no
    clamp at all. BC ids are the setup's own (`restraint_dofs` uses them too);
    loads are not added, because the deck splits each into per-DOF entries
    (`load_001_dof3`) that are not setup ids.
    """
    if not isinstance(cae_mapping, dict):
        return {}
    out: dict[str, set[str]] = {}
    for mapping in cae_mapping.get("mappings") or []:
        entity = mapping.get("cae_entity") if isinstance(mapping, dict) else None
        target = mapping_target_id(mapping)
        if isinstance(entity, str) and entity and target:
            out.setdefault(entity, set()).add(target)
    for entry in bcs or []:
        if isinstance(entry, dict) and entry.get("id") and str(entry.get("target")) in out:
            out[str(entry["target"])].add(str(entry["id"]))
    return {name: sorted(targets) for name, targets in sorted(out.items())}


def _current_geometry_revision(zf: zipfile.ZipFile) -> int:
    """The geometry revision the package is currently at.

    A package with no `state/revalidation_status.json` has had no recorded
    geometry edit, which is revision 0 — the number `record_geometry_edit_status`
    counts up from, as the edit path itself shows: the first
    `cad.edit_parameter` reports `current_geometry_revision: 1` beside
    `last_validated_geometry_revision: 0`.

    Recording 0 rather than None matters. A baseline deck is generated BEFORE
    any edit, so with None it said "unknown" and the staleness check could never
    fire on the very sequence it exists for: baseline solve, edit, re-solve.
    """
    status = _read_optional_json(zf, REVALIDATION_STATUS_PATH)
    if not isinstance(status, dict):
        return 0
    revision = status.get("current_geometry_revision")
    return revision if isinstance(revision, int) else 0


def _read_optional_json(zf: zipfile.ZipFile, member: str) -> Any | None:
    if member not in set(zf.namelist()):
        return None
    try:
        return json.loads(zf.read(member))
    except Exception:
        return None


def _read_optional_yaml(zf: zipfile.ZipFile, member: str) -> Any | None:
    if member not in set(zf.namelist()):
        return None
    try:
        return yaml.safe_load(zf.read(member).decode("utf-8", errors="replace"))
    except Exception:
        return None


def _read_existing_members(
    zf: zipfile.ZipFile,
    skip_path: str,
    *extra_skips: str,
) -> list[tuple[zipfile.ZipInfo, bytes]]:
    """Everything to carry forward, minus what the caller is about to rewrite.

    `extra_skips` matters when overwriting a run: the old
    `deck_provenance.json` would otherwise be copied AND rewritten, leaving two
    entries with the same name. `zipfile` reads the first, so the staleness
    check would see the OLD geometry revision — the exact wrong answer this
    provenance exists to prevent.
    """
    skip = {"manifest.json", skip_path, *extra_skips}
    seen: set[str] = set()
    members: list[tuple[zipfile.ZipInfo, bytes]] = []
    for info in zf.infolist():
        if info.filename in skip or info.filename in seen:
            continue
        seen.add(info.filename)
        data = b"" if info.is_dir() else zf.read(info.filename)
        members.append((info, data))
    return members


def _rewrite_package(
    path: Path,
    members: list[tuple[zipfile.ZipInfo, bytes]],
    manifest: dict[str, Any],
    out_path_in_zip: str,
    deck_text: str,
    *,
    provenance_path: str | None = None,
    provenance: dict[str, Any] | None = None,
    source_path: Path | None = None,
) -> None:
    """Atomically rewrite the .aieng package with the new solver input deck.

    ``members`` were read from ``source_path``, which is ``path`` unless the caller
    writes a candidate beside the package.
    """
    resources = manifest.setdefault("resources", {})
    simulation_resources = resources.setdefault("simulation", {})
    if not isinstance(simulation_resources, dict):
        raise ValueError("manifest resources.simulation must be an object")

    runs = simulation_resources.setdefault("runs", {})
    if not isinstance(runs, dict):
        runs = {}
        simulation_resources["runs"] = runs
    run_entry = runs.setdefault(Path(out_path_in_zip).parent.name, {})
    if not isinstance(run_entry, dict):
        run_entry = {}
        runs[Path(out_path_in_zip).parent.name] = run_entry
    run_entry["solver_input"] = out_path_in_zip
    if provenance_path:
        run_entry["deck_provenance"] = provenance_path

    manifest_json = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    deck_bytes = deck_text.encode()

    # Ensure the parent directory entry exists in the ZIP
    dir_entry = str(Path(out_path_in_zip).parent) + "/"

    with tempfile.NamedTemporaryFile(delete=False, suffix=".aieng", dir=path.parent) as fh:
        temp_path = Path(fh.name)

    try:
        with (
            zipfile.ZipFile(source_path or path) as source,
            zipfile.ZipFile(temp_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=FAST_LEVEL) as zf,
        ):
            for info, _ in members:
                copy_member(zf, source.getinfo(info.filename), source)
            if dir_entry not in {m.filename for m, _ in members}:
                zf.writestr(dir_entry, b"")
            zf.writestr("manifest.json", manifest_json)
            zf.writestr(out_path_in_zip, deck_bytes)
            if provenance_path and provenance is not None:
                zf.writestr(
                    provenance_path,
                    (json.dumps(provenance, indent=2, sort_keys=True) + "\n").encode(),
                )
        replace_file(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
