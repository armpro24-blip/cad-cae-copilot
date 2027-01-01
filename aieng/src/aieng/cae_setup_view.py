"""One way to read a package's CAE setup, whichever shape authored it.

Two authoring paths write the same physics in different shapes:

- ``ai_preprocessing`` (LLM-backed, needs an API key) writes
  ``simulation/setup.yaml`` — loads/BCs target a **feature id**
  (``target_feature``) and materials are a dict keyed by name in MPa;
- ``cae.setup_static`` / ``cae.apply_setup_patch`` — the documented, key-free
  agent path — write ``simulation/cae_imports/parsed_*.json``, where loads/BCs
  target an **NSET name** (``target``) and materials are a list with flat SI
  fields or canonical nested elastic constants in MPa (density in t/mm³).

Every consumer that reads only the first shape is dead on the path the docs tell
agents to use. That has now been found twice: the static solver behind
``opt.sizing_sweep`` (fixed 2026-08-11), and the topology-optimization
derivation, which was worse — it did not fail, it silently substituted a
textbook cantilever preset and reported ``status: ok``, so a real bracket would
have been optimized against a fictional load case and written back as its
geometry.

So the translation lives here, in the core library, and both callers use it.
Reading a package's physics is a package-format concern, not a backend one.
"""
from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from typing import Any

from aieng.simulation.cae_mapping_writer import mapping_target_id
from aieng.simulation.surface_loads import BODY_AND_RESULTANT_LOADS, HEAT_LOADS, WHOLE_PART

SETUP_YAML_PATH = "simulation/setup.yaml"
SETUP_JSON_PATHS = ("simulation/setup.json", "cae/setup.json")
CAE_MAPPING_PATH = "simulation/cae_mapping.json"
PARSED_MATERIALS_PATH = "simulation/cae_imports/parsed_materials.json"
PARSED_BCS_PATH = "simulation/cae_imports/parsed_boundary_conditions.json"
PARSED_LOADS_PATH = "simulation/cae_imports/parsed_loads.json"
SOLVER_SETTINGS_PATH = "simulation/solver_settings.json"
TOPOLOGY_MAP_PATH = "geometry/topology_map.json"

SYNTHESIZED_FROM = "simulation/cae_imports/parsed_*.json"
DEFAULT_POISSON_RATIO = 0.33


def _read_text(zf: zipfile.ZipFile, member: str) -> str | None:
    try:
        return zf.read(member).decode("utf-8")
    except KeyError:
        return None


def _read_json(zf: zipfile.ZipFile, member: str) -> dict[str, Any]:
    raw = _read_text(zf, member)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _as_float(value: Any) -> float | None:
    """A finite real number, or None — never text, NaN or infinity.

    The parsed artifacts are written by several authoring paths and may carry
    values as text. Passing those straight through produced a setup that looks
    complete and fails `aieng.validate` (or a solver) later. `float()` also
    accepts `"nan"` and `"inf"`, which would reach a stiffness matrix.
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_direction(value: Any) -> list[float]:
    """A 3-component numeric direction; default -Z when the input is unusable.

    A zero vector counts as unusable: it resolves to zero force, which the
    derivations then reject as "no usable load" — a confusing way to report a
    malformed direction.
    """
    if isinstance(value, (list, tuple)) and len(value) == 3:
        parts = [_as_float(v) for v in value]
        if all(p is not None for p in parts) and any(p for p in parts):
            return [float(p) for p in parts]  # type: ignore[arg-type]
    return [0.0, 0.0, -1.0]


def _parse_setup_document(raw: str) -> dict[str, Any]:
    if raw.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    try:
        import yaml  # lazy: only needed for YAML setups
    except ImportError:
        return {}
    try:
        parsed = yaml.safe_load(raw)
    except Exception:  # noqa: BLE001 - a malformed setup is "no setup", not a crash
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _topology_face_ids(zf: zipfile.ZipFile) -> set[str]:
    """Every FACE id the current geometry declares, or an empty set.

    Face ids specifically, not every entity: checking membership in all of them
    accepts `@face:solid_001`, which then fails downstream with nothing recorded
    — a pointer that is wrong in a different way than "stale", reported as
    neither.

    Empty means "nothing to check against", and the caller treats that as
    "cannot check" rather than "nothing exists" — refusing every pointer in a
    package with no topology map, or one that declares no face entities, would
    be worse than the bug being fixed.
    """
    document = _read_json(zf, TOPOLOGY_MAP_PATH)
    entities = document.get("entities") or document.get("topology") or []
    if not isinstance(entities, list):
        return set()
    return {
        str(entity["id"]) for entity in entities
        if isinstance(entity, dict) and entity.get("id")
        and str(entity.get("type") or "").lower() == "face"
    }


def synthesize_setup_from_parsed(zf: zipfile.ZipFile) -> dict[str, Any] | None:
    """Translate the ``parsed_*.json`` shape into the ``setup.yaml`` shape.

    Each NSET target is mapped back to the CAE entity it serves through
    ``cae_mapping.json`` (``maps_to.cae_target_id``, or the historical
    ``maps_to.feature_id`` — :func:`mapping_target_id` reads either). Returns ``None`` when there is nothing to synthesize
    from, so the caller can still report "no CAE setup" honestly rather than
    inventing one.
    """
    known_face_ids = _topology_face_ids(zf)
    entity_to_target: dict[str, str] = {}
    for mapping in _read_json(zf, CAE_MAPPING_PATH).get("mappings") or []:
        if not isinstance(mapping, dict):
            continue
        entity = mapping.get("cae_entity")
        target_id = mapping_target_id(mapping)
        if entity and target_id:
            entity_to_target[str(entity)] = target_id

    unresolved: list[str] = []

    def target_feature(item: dict[str, Any]) -> str | None:
        """What this boundary condition or load acts on, in any form it is written.

        Three forms exist in the wild and a reader that knows one drops the
        others silently:

        * ``target_feature`` — the ``setup.yaml`` shape;
        * ``target`` as an NSET name — resolved through ``cae_mapping.json``;
        * ``target`` as an ``@face:`` pointer — what ``cae.setup_static`` writes,
          and what the deck path already resolves (``normalize_cae_bindings``).
          Only `@face:` is stripped: a `@group:` id is not a face id and the
          face resolvers downstream would not know one, so it falls through and
          is reported. Knowing only the first two made the
          entire topology-optimization chain unreachable from the workbench's
          own one-call authoring path: every BC and load was dropped here, and
          the derivation then honestly reported "0 support(s) and 0 load(s)"
          without being able to say why.

        A pointer's id is returned bare, which is what the downstream face
        resolvers expect.
        """
        explicit = item.get("target_feature")
        if explicit:
            return str(explicit)
        target = item.get("target")
        if target is None:
            unresolved.append(f"{item.get('id') or '?'}: no target")
            return None
        text = str(target)
        if text.startswith("@face:"):
            face_id = text[len("@face:"):]
            # Only a face that the CURRENT geometry has. Returning the id
            # unchecked would turn a stale pointer into a target the derivation
            # then cannot resolve — the dropped-BC failure in a new shape, and
            # invisible for the same reason.
            if face_id and (not known_face_ids or face_id in known_face_ids):
                return face_id
            unresolved.append(
                f"{item.get('id') or '?'}: {text} names no face in the current geometry")
            return None
        resolved = entity_to_target.get(text)
        if resolved is None:
            # Say so rather than vanishing: a dropped load is a solved problem
            # that is not the one the user set up. A non-`@face:` pointer is
            # named as such — the face resolvers downstream do not know a group
            # id, so it is unsupported here rather than merely unmatched.
            unresolved.append(
                f"{item.get('id') or '?'}: unsupported pointer kind {text!r}"
                if text.startswith("@")
                else f"{item.get('id') or '?'}: target {text!r} matches no mapping"
            )
        return resolved

    materials: dict[str, Any] = {}
    material_name: str | None = None
    assumed: list[str] = []
    for entry in _read_json(zf, PARSED_MATERIALS_PATH).get("materials") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "AIENG_MATERIAL")
        modulus_mpa = _as_float(entry.get("youngs_modulus_mpa"))
        if modulus_mpa is None:
            pa = _as_float(entry.get("youngs_modulus_pa"))
            modulus_mpa = pa / 1e6 if pa is not None else None
        # Preserve flat-field precedence; the canonical writer uses nested MPa
        # elastic constants and density in t/mm³, not SI kg/m³.
        elastic = entry.get("elastic")
        if not isinstance(elastic, dict):
            elastic = {}
        if modulus_mpa is None:
            modulus_mpa = _as_float(elastic.get("youngs_modulus"))
        poisson = _as_float(entry.get("poisson_ratio"))
        if poisson is None:
            poisson = _as_float(elastic.get("poisson_ratio"))
        density = _as_float(entry.get("density_kg_m3"))
        if density is None:
            canonical_density = _as_float(entry.get("density"))
            if canonical_density is not None:
                density = _as_float(canonical_density * 1e12)
        # Fall back to generic-aluminium numbers only when the artifacts really
        # carry nothing, and SAY which values were assumed. A synthesized setup
        # feeds the static solver; a caller must be able to tell a declared
        # property from an invented one.
        for field, value in (("youngs_modulus_mpa", modulus_mpa),
                             ("poisson_ratio", poisson),
                             ("density_kg_m3", density)):
            if value is None:
                assumed.append(f"{name}.{field}")
        materials[name] = {
            "youngs_modulus_mpa": modulus_mpa if modulus_mpa is not None else 69000.0,
            "poisson_ratio": poisson if poisson is not None else DEFAULT_POISSON_RATIO,
            "density_kg_m3": density if density is not None else 2700.0,
        }
        if material_name is None:
            material_name = name

    boundary_conditions: list[dict[str, Any]] = []
    for bc in _read_json(zf, PARSED_BCS_PATH).get("boundary_conditions") or []:
        if not isinstance(bc, dict):
            continue
        feature_id = target_feature(bc)
        if feature_id:
            entry = {"target_feature": feature_id, "type": bc.get("type", "fixed")}
            # A roller/symmetry BC is its DOF range; dropping it made every BC
            # read as an all-DOF clamp (or, in the legacy deck, vanish).
            for key in ("dof_start", "dof_end", "value", "surface"):
                if key in bc:
                    entry[key] = bc[key]
            boundary_conditions.append(entry)

    loads: list[dict[str, Any]] = []
    for load in _read_json(zf, PARSED_LOADS_PATH).get("loads") or []:
        if not isinstance(load, dict):
            continue
        # Gravity, or convection all round, acts on the whole part, so it has no face to resolve.
        feature_id = WHOLE_PART if WHOLE_PART == load.get("target") or load.get("type") == "gravity" else target_feature(load)
        if not feature_id:
            continue
        if load.get("type") in (*BODY_AND_RESULTANT_LOADS, *HEAT_LOADS):
            # `value_n` 0 for the same reason as a pressure, just below.
            loads.append({
                **{k: load[k] for k in (
                    "type", "direction", "acceleration_mm_s2", "torque_n_m",
                    "total_force_n", "mass_kg", "point_mm", "load_group", "power_w", "film_w_m2k", "ambient_c") if k in load},
                "target_feature": feature_id, "value_n": 0.0,
            })
            continue
        if str(load.get("type") or "").lower() == "pressure":
            # A pressure has no force magnitude; reading it through `value_n`
            # turned it into a 0 N load. A pressure with no usable magnitude is
            # recorded as unresolved rather than defaulted to 0 MPa, which would
            # look complete and drop the load from the solve.
            pressure = _as_float(load.get("pressure_mpa"))
            if pressure is None:
                unresolved.append(
                    f"{load.get('id') or '?'}: pressure_mpa "
                    f"{load.get('pressure_mpa')!r} is not a finite number"
                )
                continue
            loads.append({
                "target_feature": feature_id,
                "type": "pressure",
                "pressure_mpa": pressure,
                # PIRA: readers that know only force loads see NO force here
                # (0, not absent: an absent magnitude defaults to a 1 N
                # reference load in the topology-optimization derivation).
                # Upgrade path: teach those readers the pressure form.
                "value_n": 0.0,
            })
            continue
        raw_value = load.get("value_n", load.get("magnitude_n", load.get("value", 0.0)))
        loads.append({
            "target_feature": feature_id,
            "value_n": _as_float(raw_value) or 0.0,
            "direction": _as_direction(load.get("direction")),
        })
        if str(load.get("type") or "force").lower() != "force":
            loads[-1]["type"] = load["type"]  # so the deck generator can refuse it

    if not (materials or boundary_conditions or loads or unresolved):
        return None
    # `unresolved` alone still counts. Returning None there would discard the
    # only record of WHY the setup is empty, and the caller would see the same
    # silent "no CAE setup" that this whole change exists to remove.

    setup: dict[str, Any] = {
        "materials": materials,
        "boundary_conditions": boundary_conditions,
        "loads": loads,
        "synthesized_from": SYNTHESIZED_FROM,
    }
    if material_name:
        setup["material_name"] = material_name
    if assumed:
        setup["assumed_properties"] = assumed
    if unresolved:
        setup["unresolved_targets"] = unresolved
    mesh_size = _read_json(zf, SOLVER_SETTINGS_PATH).get("mesh_size_mm")
    if mesh_size:
        setup["mesh"] = {"target_size_mm": mesh_size}
    return setup


def load_cae_setup(zf: zipfile.ZipFile) -> dict[str, Any]:
    """The package's CAE setup in ``setup.yaml`` shape, or ``{}`` if there is none.

    An explicit setup document always wins; the parsed artifacts are the
    fallback, so a package authored either way reads the same.
    """
    raw = _read_text(zf, SETUP_YAML_PATH)
    for member in SETUP_JSON_PATHS:
        if raw:
            break
        raw = _read_text(zf, member)
    if raw:
        parsed = _parse_setup_document(raw)
        if parsed:
            return parsed
    return synthesize_setup_from_parsed(zf) or {}


def load_cae_setup_from_package(package_path: str | Path) -> dict[str, Any]:
    """`load_cae_setup` for callers that hold a path rather than an open zip."""
    try:
        with zipfile.ZipFile(Path(package_path)) as zf:
            return load_cae_setup(zf)
    except (OSError, zipfile.BadZipFile):
        return {}
