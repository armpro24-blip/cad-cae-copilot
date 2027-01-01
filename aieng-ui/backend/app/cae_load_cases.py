"""Load cases as a requirement: the physics written in engineering language.

`cad.author_brief` lets an engineer state geometric intent before building.
This is its physics counterpart: state, in the same ordinary words, **how the
part is loaded and what it must survive** — before any mesh or solver exists.

Why this belongs in the requirement rather than in tool arguments: the load case
is the thing a reviewer argues about ("is the bottom really fully clamped?"),
the thing that gets reused across design iterations, and the thing that must be
attached to a result for the result to mean anything. Today it evaporates into
one tool call.

Two properties make a recorded load case worth more than a sentence in a Word
document:

- it is **checked when written** — every phrase is resolved against the current
  geometry at authoring time, so "底面" is confirmed to denote exactly one face
  before anyone spends a solver run on it;
- it is **executable** — `cae.apply_load_case` materialises it into the CAE
  setup, so the requirement and what was actually solved cannot drift apart.

Acceptance criteria are written into the package's existing
`task/design_targets.yaml`, so the comparison machinery that already reports
pass/fail against computed metrics picks them up unchanged. This module invents
no parallel verdict system, and records no claim: a target is an acceptance
criterion, not evidence that the part meets it.
"""
from __future__ import annotations

import json
import math
import zipfile
from datetime import datetime, timezone
from typing import Any

from .cae_setup_intent import load_specs, parse_load, parse_supports

__all__ = [
    "LOAD_CASES_FILENAME",
    "PACKAGE_MEMBER",
    "read_package_load_cases",
    "normalize_load_case",
    "acceptance_to_design_targets",
]

LOAD_CASES_FILENAME = "cae_load_cases.json"
PACKAGE_MEMBER = f"task/{LOAD_CASES_FILENAME}"
FORMAT_VERSION = "0.1"
_NODAL_LIMIT = "loaded_face_nodal_displacement"
NODAL_METRICS = {
    component: f"each_loaded_face_max_abs_global_nodal_{component.lower()}"
    for component in ("Ux", "Uy", "Uz")
}

# acceptance key -> (design-target metric, operator, unit)
_ACCEPTANCE_METRICS: dict[str, tuple[str, str, str | None]] = {
    "min_safety_factor": ("minimum_safety_factor", ">=", None),
    "max_stress_mpa": ("max_von_mises_stress", "<=", "MPa"),
    "max_displacement_mm": ("max_displacement", "<=", "mm"),
    "max_mass_kg": ("total_mass", "<=", "kg"),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_load_case(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate + normalize one authored load case (no geometry resolution here).

    Raises ``ValueError`` with a message aimed at the person writing the
    requirement, not at a schema.
    """
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("give the load case a name (e.g. \"motor_thrust\") so results can cite it")

    material = payload.get("material")
    if not material:
        raise ValueError("state the material — a library name like \"Al6061-T6\", or explicit properties")

    fix = payload.get("fix")
    if fix in (None, "", []):
        raise ValueError(
            "state where the part is held (`fix`) — e.g. \"底面\", \"bolt holes\", "
            "\"base_plate bottom\", or an @face: pointer"
        )

    # Same rules as `cae.setup_static`, checked now rather than when it is applied.
    parse_supports(fix)
    loads = load_specs(payload.get("load"))
    for spec in loads:
        if parse_load(spec)["kind"] not in ("gravity", "convection") and spec.get("at") in (None, "", []):
            raise ValueError("state where the load acts (`load.at`)")

    acceptance_in = payload.get("acceptance", {})
    if not isinstance(acceptance_in, dict):
        raise ValueError("`acceptance` must be an object of criteria, e.g. {min_safety_factor: 2}")
    acceptance: dict[str, Any] = {}
    for key, value in acceptance_in.items():
        if key == _NODAL_LIMIT:
            if not any("at" in spec for spec in loads):
                raise ValueError(f"acceptance.{key} requires at least one face load (load.at)")
            if (not isinstance(value, dict) or set(value) != {"component", "max_abs_mm"}
                    or not isinstance(value["component"], str) or value["component"] not in NODAL_METRICS):
                raise ValueError(f"acceptance.{key} requires component (Ux, Uy or Uz) and max_abs_mm")
            limit = value["max_abs_mm"]
            if type(limit) not in (int, float) or not 0 < limit < math.inf:
                raise ValueError(f"acceptance.{key}.max_abs_mm must be a finite positive number")
            acceptance[key] = value.copy()
            continue
        if key not in _ACCEPTANCE_METRICS:
            raise ValueError(
                f"unknown acceptance criterion {key!r}. Supported: "
                + ", ".join(sorted([*_ACCEPTANCE_METRICS, _NODAL_LIMIT]))
            )
        try:
            acceptance[key] = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"acceptance.{key} must be a number") from None

    case: dict[str, Any] = {
        "name": name,
        "material": material,
        "fix": fix,
        "analysis_type": str(payload.get("analysis_type") or "static"),
        "acceptance": acceptance,
        "authored_at": _now(),
    }
    if loads:
        case["load"] = payload["load"]
    if payload.get("description"):
        case["description"] = str(payload["description"])
    if payload.get("mesh_size_mm"):
        case["mesh_size_mm"] = payload["mesh_size_mm"]
    return case


def target_source(name: str) -> str:
    """Identify targets owned by this exact case, not cases sharing its prefix."""
    return f"load case {name!r} (cae.author_load_case)"


def acceptance_to_design_targets(
    case: dict[str, Any], existing: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Fold a load case's acceptance criteria into a `task/design_targets.yaml` doc.

    Returns ``None`` when there are no criteria to write.

    Targets from the same load case are replaced on re-authoring; targets from
    other load cases and hand-written ones are preserved.
    """
    acceptance = case.get("acceptance") or {}
    if not acceptance:
        return None
    name = case["name"]
    source = target_source(name)
    if existing is not None and not isinstance(existing, dict):
        raise ValueError("Expected a design targets document")
    doc = dict(existing or {})
    targets = doc.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise ValueError("Expected a list of design targets")
    kept = [t for t in targets if t.get("source") != source]

    doc["format_version"] = doc.get("format_version") or "0.1.1"
    doc["claim_policy"] = {
        **doc.get("claim_policy", {}),
        "targets_are_acceptance_criteria": True,
        "compliance_requires_evidence": True,
        "physical_correctness_not_claimed": True,
    }

    for key, value in sorted(acceptance.items()):
        if key == _NODAL_LIMIT:
            component = value["component"]
            metric = NODAL_METRICS[component]
            operator, unit, value = "<=", "mm", value["max_abs_mm"]
        else:
            metric, operator, unit = _ACCEPTANCE_METRICS[key]
        target_id = f"{name}__{metric}"
        if any((t.get("target_id") or t.get("id")) == target_id for t in kept):
            raise ValueError(f"Design target {target_id!r} already belongs to another source")
        target: dict[str, Any] = {
            "id": target_id,
            "metric": metric,
            "operator": operator,
            "value": value,
            "source": source,
            "notes": (
                "Acceptance criterion recorded with the load case. Comparison "
                "requires computed metrics from an executed solver run; the target "
                "itself asserts nothing about the part."
            ),
        }
        if key == _NODAL_LIMIT:
            target.update(
                description=f"Maximum absolute global nodal {component} on each loaded face",
                scope=f"Nodes on each loaded face separately for load case {name!r}; not a continuous whole-face bound",
                notes="Requirement only. Global displacement magnitude cannot verify this nodal limit.",
            )
        if unit:
            target["unit"] = unit
        kept.append(target)

    doc["targets"] = kept
    return doc


def read_package_load_cases(zf: zipfile.ZipFile) -> dict[str, Any] | None:
    """Validate delivered requirements without replacing their authoring metadata."""
    count = zf.namelist().count(PACKAGE_MEMBER)
    if not count:
        return None
    if count != 1:
        raise ValueError(f"Duplicate {PACKAGE_MEMBER}")
    doc = json.loads(zf.read(PACKAGE_MEMBER))
    if (not isinstance(doc, dict) or doc.get("format_version") != FORMAT_VERSION
            or not isinstance(doc.get("load_cases"), list)):
        raise ValueError(f"Invalid or unsupported {PACKAGE_MEMBER}")
    names = set()
    for case in doc["load_cases"]:
        if not isinstance(case, dict):
            raise ValueError("Expected a load case object")
        name = normalize_load_case(case)["name"]
        if name != case["name"] or name in names:
            raise ValueError(f"Invalid or duplicate load case name {name!r}")
        names.add(name)
    return doc


def read_load_cases(raw: str | bytes | None) -> dict[str, Any]:
    """Parse the sidecar, tolerating absence and corruption."""
    if not raw:
        return {"format_version": FORMAT_VERSION, "load_cases": []}
    try:
        doc = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {"format_version": FORMAT_VERSION, "load_cases": []}
    if not isinstance(doc, dict) or not isinstance(doc.get("load_cases"), list):
        return {"format_version": FORMAT_VERSION, "load_cases": []}
    doc.setdefault("format_version", FORMAT_VERSION)
    return doc


def upsert_load_case(doc: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """Replace a same-named case, else append. Requirements get revised."""
    cases = [c for c in (doc.get("load_cases") or [])
             if isinstance(c, dict) and c.get("name") != case["name"]]
    cases.append(case)
    return {"format_version": doc.get("format_version") or FORMAT_VERSION, "load_cases": cases}
