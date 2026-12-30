"""Per-part materials: from ``set_part_material`` to one solid section per body.

An assignment lives on the named part in ``graph/feature_graph.json``.
``cae.setup_static`` copies it into ``parsed_materials.json`` (``part_materials``:
part label -> material name), and deck synthesis matches each meshed volume to its
part. An assignment the solve would not honour is refused, never ignored.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

FEATURE_GRAPH_PATH = "graph/feature_graph.json"
PARSED_MATERIALS_PATH = "simulation/cae_imports/parsed_materials.json"


class PartMaterialError(ValueError):
    """A part's declared material cannot be honoured by the solve."""


def assigned_materials(feature_graph: Any) -> dict[str, dict[str, Any]]:
    """``{part label: {material, material_properties}}`` as set_part_material wrote it."""
    features = feature_graph.get("features") if isinstance(feature_graph, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for feature in features or []:
        params = feature.get("parameters") if isinstance(feature, dict) else None
        if feature.get("name") and isinstance(params, dict) and params.get("material"):
            out[str(feature["name"])] = {
                k: params[k] for k in ("material", "material_properties") if params.get(k)
            }
    return out


def carry_assignments(prior_graph: Any, new_graph: dict[str, Any]) -> None:
    """Keep each part's material across a rebuild that regenerates the feature graph."""
    prior = assigned_materials(prior_graph)
    for feature in new_graph.get("features") or []:
        if feature.get("name") in prior:
            params = feature.get("parameters")
            feature["parameters"] = {**prior[feature["name"]], **(params if isinstance(params, dict) else {})}


def library_record(name: str) -> dict[str, Any] | None:
    """A library material in the authoring shape, or None when it is not listed."""
    from .materials_bridge import get_material_details, library_name

    details = get_material_details(library_name(name) or name)
    if details.get("status") != "ok":
        return None
    props = details.get("properties") or {}

    def pascals(key: str) -> float | None:
        return float(props[key]) * 1e6 if props.get(key) is not None else None

    record = {
        "name": details.get("name") or name,
        "density_kg_m3": props.get("density_kg_m3"),
        "youngs_modulus_pa": pascals("youngs_modulus_mpa"),
        "poisson_ratio": props.get("poisson_ratio"),
        "yield_strength_pa": pascals("yield_strength_mpa"),
    }
    return {k: v for k, v in record.items() if v is not None}


#: Properties the library does not hold, which a caller may add to a library name.
_THERMAL_KEYS = {"thermal_conductivity_w_mk", "thermal_expansion_per_k", "specific_heat_j_kg_k"}


def with_library_values(material: dict[str, Any]) -> dict[str, Any]:
    """A library name plus thermal properties, completed from the library; anything else unchanged."""
    name = material.get("name")
    if not isinstance(name, str) or material.keys() - _THERMAL_KEYS != {"name"}:
        return dict(material)
    return {**material, **(library_record(name.strip()) or {})}


def _part_record(label: str, assignment: dict[str, Any]) -> dict[str, Any]:
    """The canonical (mm-N-MPa-tonne) material of one assigned part."""
    from .simulation_runner import _canonical_material, _sanitize_name

    name = str(assignment["material"]).strip()
    overrides = assignment.get("material_properties")
    library = library_record(name)
    record: dict[str, Any] = _canonical_material(library) if library else {"name": name}
    if isinstance(overrides, dict):
        stated = _canonical_material({**overrides, "name": name})
        # Not the library material any more, so it must not share its card.
        record = {**record, **stated, "name": f"{record['name']}_{_sanitize_name(label)}",
                  "elastic": {**(record.get("elastic") or {}), **(stated.get("elastic") or {})}}
    if (record.get("elastic") or {}).get("youngs_modulus") is None:
        raise PartMaterialError(
            f"Part {label!r} is assigned material {name!r}, which is not in the library and "
            "states no Young's modulus. Use a name from list_materials, or call "
            "set_part_material with override_properties {youngs_modulus_mpa, poisson_ratio, "
            "density_kg_m3}."
        )
    return record


def impossible_value(material: dict[str, Any]) -> str | None:
    """Name a property of a canonical material that no solid has, which is usually a unit slip."""
    elastic = material.get("elastic") or {}

    def number(value: Any) -> float | None:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    modulus, ratio = number(elastic.get("youngs_modulus")), number(elastic.get("poisson_ratio"))
    density = number(material.get("density"))
    density = density * 1e12 if density is not None else None  # t/mm^3 -> kg/m^3
    if ratio is not None and not -1 < ratio < 0.5:
        return f"poisson_ratio is {ratio:g}; it must be below 0.5 (0.49 for a nearly incompressible material)"
    if density is not None and not 10 <= density <= 25000:
        return f"density is {density:g} kg/m³; steel is 7850 kg/m³ (7.85 g/cm³)"
    if modulus is not None and not 0 < modulus <= 1.3e6:
        return f"Young's modulus is {modulus:g} MPa; steel is 210000 MPa (210 GPa, 2.1e11 Pa)"
    if modulus is not None and modulus < 1000 and density is not None and density > 2500:
        return (f"Young's modulus is {modulus:g} MPa at a density of {density:g} kg/m³; "
                "steel is 210000 MPa (210 GPa, 2.1e11 Pa) at 7850 kg/m³")
    return None


def _solids(topology: Any) -> list[dict[str, Any]]:
    entities = topology.get("entities") if isinstance(topology, dict) else None
    return [e for e in entities or [] if isinstance(e, dict) and e.get("type") == "solid"]


def compose_setup(
    default: dict[str, Any], feature_graph: Any, topology: Any
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """``(materials, part_materials)`` for the setup: the default, overridden per part."""
    labels = [str(s.get("name") or "") for s in _solids(topology)]
    records = {
        label: _part_record(label, assignment)
        for label, assignment in assigned_materials(feature_graph).items() if label in labels
    }
    by_name = {}
    if any(label not in records for label in labels) or not records:
        by_name[default["name"].upper()] = default
    for label, record in records.items():
        clash = by_name.setdefault(record["name"].upper(), record)
        if clash.get("elastic") != record.get("elastic") or clash.get("density") != record.get("density"):
            raise PartMaterialError(
                f"Part {label!r} and the rest of the model use different properties under the one "
                f"material name {record['name']!r}. Give them different names."
            )
    return list(by_name.values()), {label: r["name"] for label, r in records.items()}


def solids_with_materials(package_path: Path, setup: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Each solid with the material it is solved with, or None for a one-material setup.

    Refuses when a part declares a material the setup does not carry: solving would
    report the part as made of something else.
    """
    from .simulation_runner import _read_member

    def read(member: str) -> dict[str, Any]:
        raw = _read_member(Path(package_path), member)
        doc = json.loads(raw) if raw else {}
        return doc if isinstance(doc, dict) else {}

    solids = _solids(read("geometry/topology_map.json"))
    labels = {str(s.get("name") or "") for s in solids}
    parsed = read(PARSED_MATERIALS_PATH)
    names = [str(m.get("name")) for m in parsed.get("materials") or [] if isinstance(m, dict)]
    # A setup.yaml written by AI preprocessing outranks the parsed setup.
    outranked = setup.get("materials") and not setup.get("synthesized_from")
    if outranked:
        names = [str(setup.get("material_name") or next(iter(setup["materials"])))]
    part_materials = {} if outranked else dict(parsed.get("part_materials") or {})
    default = names[0] if names else None

    for label, assignment in assigned_materials(read(FEATURE_GRAPH_PATH)).items():
        if label not in labels or default is None:
            continue
        record = _part_record(label, assignment)
        declared = record["name"]
        solved = part_materials.get(label, default)
        stored = next((m for m in parsed.get("materials") or [] if m.get("name") == solved), {})
        changed = assignment.get("material_properties") and any(
            stored.get(k) != record.get(k) for k in ("elastic", "density"))
        if changed or declared.upper() != str(solved).upper():
            raise PartMaterialError(
                f"Part {label!r} is assigned {declared}, but the CAE setup would solve it as "
                f"{solved}{' with its earlier properties' if changed else ''}. Re-run cae.setup_static to use the parts' own materials, or "
                "set_part_material to change the part."
            )
    if not part_materials:
        return None
    for solid in solids:
        solved = part_materials.get(str(solid.get("name") or ""), default)
        joined = {str(p.get("name") or p["id"]): part_materials.get(str(p.get("name") or ""), default)
                  for p in solid.get("joined_from") or []}
        if any(str(m).upper() != str(solved).upper() for m in joined.values()):
            raise PartMaterialError(
                f"An edit joined parts into {solid.get('name') or solid['id']!r}, which would be solved as "
                f"{solved} throughout. They were set up as "
                f"{', '.join(f'{part}: {material}' for part, material in sorted(joined.items()))}. Re-run "
                "cae.setup_static with the joined part's material, or keep the parts separate."
            )
    return [
        {"box": s.get("bounding_box"), "volume": s.get("volume"),
         "name": str(s.get("name") or ""),
         "material": part_materials.get(str(s.get("name") or ""), default)}
        for s in solids
    ]


def block_materials(
    node_lines: list[str], blocks: list[tuple[str, list[str]]], solids: list[dict[str, Any]]
) -> list[str]:
    """The material of each mesh element block (gmsh writes one block per volume).

    Matched on bounding box and volume. Bodies that overlap are cut into pieces that
    belong to no single part, so an unclear match is refused.
    """
    nodes = {}
    for line in node_lines:
        number, x, y, z = line.split(",")[:4]
        nodes[int(number)] = (float(x), float(y), float(z))
    materials = {str(s["material"]).upper(): str(s["material"]) for s in solids}
    if len(materials) == 1:
        return [next(iter(materials.values()))] * len(blocks)

    found = []
    for index, (element_type, lines) in enumerate(blocks, start=1):
        fields = [int(f) for f in " ".join(lines).replace(",", " ").split()]
        width = {"C3D4": 5, "C3D10": 11}.get(element_type.upper())
        if width is None or len(fields) % width:
            raise PartMaterialError(f"Cannot assign part materials to {element_type} elements.")
        elements = [fields[i + 1:i + width] for i in range(0, len(fields), width)]
        used = [nodes[n] for n in {n for e in elements for n in e}]
        box = [f(p[a] for p in used) for f in (min, max) for a in range(3)]
        volume = sum(_tet_volume(*(nodes[n] for n in e[:4])) for e in elements)
        diagonal = math.dist(box[:3], box[3:])
        near = sorted(
            (max(abs(a - b) for a, b in zip(box, s["box"])), str(s["material"]))
            for s in solids
            # Straight-edged tets under-fill a curved body, hence 10 %.
            if s.get("box") and s.get("volume") and abs(volume / s["volume"] - 1) <= 0.1
        )
        near = [hit for hit in near if hit[0] <= 0.02 * diagonal]
        rivals = [m for gap, m in near if gap <= 3 * near[0][0] + 1e-4 * diagonal]
        if len({m.upper() for m in rivals}) != 1:
            raise PartMaterialError(
                f"Mesh volume {index} does not match exactly one part, so its material is "
                "unknown. This happens when parts overlap: remove the overlap (cad.design_review "
                "names it), or give the parts the same material."
            )
        found.append(rivals[0])
    missing = set(materials) - {m.upper() for m in found}
    if missing:
        raise PartMaterialError(f"No mesh volume was matched to the part(s) made of {sorted(missing)}.")
    return found


def _tet_volume(a, b, c, d) -> float:
    u, v, w = ([p[i] - a[i] for i in range(3)] for p in (b, c, d))
    return abs(u[0] * (v[1] * w[2] - v[2] * w[1]) - u[1] * (v[0] * w[2] - v[2] * w[0])
               + u[2] * (v[0] * w[1] - v[1] * w[0])) / 6
