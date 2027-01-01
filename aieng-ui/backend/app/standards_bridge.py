"""Bridge to the aieng standards library for MCP tool handlers.

Provides standard-part query, Shape IR generation, package insertion,
material binding, and BOM generation.
"""
from __future__ import annotations

import base64
import copy
import csv
import io
import json
import math
import re
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .bar_cuts import end_angles
from .beside_original import place, save, wanted_file
from .folder_parts import folder_rows
from .materials_bridge import get_material_details, library_name
from .part_table import part_rows
from .xlsx_file import workbook
from aieng.standards import (
    DEEP_GROOVE_BALL_BEARING_PRESETS,
    METRIC_BOLT_PRESETS,
    METRIC_NUT_PRESETS,
    METRIC_SET_SCREW_PRESETS,
    METRIC_SOCKET_HEAD_PRESETS,
    METRIC_WASHER_PRESETS,
    THRUST_BALL_BEARING_PRESETS,
    angle_profile,
    blind_hole,
    channel_profile,
    counterbored_hole,
    countersunk_hole,
    deep_groove_ball_bearing,
    hex_bolt,
    hex_nut,
    i_beam_profile,
    rectangular_tube,
    round_tube,
    set_screw,
    socket_head_cap_screw,
    splined_shaft,
    stepped_shaft,
    tapped_hole,
    through_hole,
    thrust_ball_bearing,
    washer,
)
from aieng.converters import shape_ir_patch as _shape_ir_patch


_BOM_COLUMNS = (
    "line_no", "part_name", "part_type", "material", "quantity",
    "standard_part", "canonical_type", "designation", "source_library",
    "size_mm", "volume_mm3", "unit_weight_kg",
    "profile", "cut_length_mm", "end_angles_off_square", "short_side_mm",
)
# The same in the workbook, which a person reads: a column that says nothing there is left out.
_XLSX_COLUMNS = {
    "line_no": "Item", "part_name": "Part", "quantity": "Qty", "designation": "Designation", "material": "Material",
    "size_mm": "Size (mm)", "unit_weight_kg": "Weight each (kg)", "profile": "Profile", "cut_length_mm": "Cut length (mm)",
    "end_angles_off_square": "End angles off square", "short_side_mm": "Short side (mm)",
}


def _density(material: str) -> float | None:
    """kg/m3 of a library material, or of any other whose name carries it: ``NBR 1300 kg/m3``."""
    if given := re.search(r"(\d+(?:\.\d+)?) ?(kg/m|g/cm)", material):
        return float(given[1]) * (1000 if given[2] == "g/cm" else 1)
    return (get_material_details(library_name(material) or material).get("properties") or {}).get("density_kg_m3")


def _centre_of_mass(step: bytes, topology: dict[str, Any], items: list[dict[str, Any]]) -> list[float] | None:
    """Of the modelled parts, in model coordinates. None if a part has no weight, unless none has: then all count alike.

    Measured in the STEP. In the topology it would make every stored package differ from a fresh extraction."""
    from build123d import CenterOf, import_step

    named = [e for e in topology.get("entities") or []
             if isinstance(e, dict) and e.get("type") == "solid" and not e.get("assembly") and e.get("bounding_box")]
    made_of = {name: item["material"] for item in items for name in (item["part_name"], *(item.get("bodies") or []))}
    density = [_density(name) if (name := made_of.get(s["id"]) or made_of.get(s.get("name"))) else None for s in named]
    if not any(density):
        density = [1.0] * len(named)
    if not named or not all(density):
        return None
    moments, total = [0.0, 0.0, 0.0], 0.0
    with TemporaryDirectory() as folder:
        file = Path(folder) / "model.step"
        file.write_bytes(step)
        solids = import_step(file).solids()
    for solid in solids:
        volume, at, box = solid.volume, tuple(solid.center(CenterOf.MASS)), solid.bounding_box()
        # A part can hold several solids, so its box can be larger than the box of this one.
        inside = [(abs((e.get("volume") or 0) - volume), d) for e, d in zip(named, density)
                  if all(e["bounding_box"][i] - 0.1 <= tuple(box.min)[i] and tuple(box.max)[i] <= e["bounding_box"][i + 3] + 0.1
                         for i in range(3))]
        if not inside:
            return None
        weight = volume * min(inside)[1]
        total += weight
        moments = [m + weight * v for m, v in zip(moments, at)]
    return [round(m / total, 2) for m in moments] if total else None


def _bom_line_items(bom: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from .part_table import size_text

    rows: list[dict[str, Any]] = []
    for idx, item in enumerate(bom, start=1):
        saw = item.get("saw") or {}
        rows.append({
            "line_no": idx,
            "part_name": item.get("part_name", ""),
            "part_type": item.get("part_type", ""),
            "material": item.get("material", "") or "",
            "quantity": item.get("quantity", 1),
            "standard_part": bool(item.get("standard_part", False)),
            "canonical_type": item.get("canonical_type", "") or "",
            "designation": item.get("designation", "") or "",
            "source_library": item.get("source_library", "") or "",
            "size_mm": size_text(item),
            "volume_mm3": item.get("volume_mm3", ""),
            "unit_weight_kg": item.get("unit_weight_kg", ""),
            "profile": saw.get("profile", ""),
            "cut_length_mm": saw.get("length_mm", ""),
            "end_angles_off_square": end_angles(saw) if saw else "",
            "short_side_mm": saw.get("short_side_mm", ""),
        })
    return rows


def _bom_xlsx_bytes(
    rows: list[dict[str, Any]],
    *,
    total_parts: int,
    unique_parts: int,
    total_weight_kg: float | None = None,
) -> bytes:
    columns = [column for column in _XLSX_COLUMNS
               if column in ("line_no", "part_name", "quantity", "material") or any(row.get(column) not in ("", None) for row in rows)]
    wide = {"line_no": 8, "quantity": 8, "part_name": 32, "material": 22, "size_mm": 22}
    return workbook([
        [_XLSX_COLUMNS[column] for column in columns],
        *([row.get(column, "") for column in columns] for row in rows),
        [],
        ["", "Parts in all", total_parts],
        ["", "Different parts", unique_parts],
        ["", "Weight in all (kg)", "not known: a part has no material" if total_weight_kg is None else total_weight_kg],
        ["", "Made from the model. Check it before you order."],
    ], "BOM", [wide.get(column, 16) for column in columns], (1, len(rows) + 1))


# ── part type registry ────────────────────────────────────────────────────────

_PART_GENERATORS: dict[str, Any] = {
    "hex_bolt": hex_bolt,
    "hex_nut": hex_nut,
    "washer": washer,
    "socket_head_cap_screw": socket_head_cap_screw,
    "set_screw": set_screw,
    "deep_groove_ball_bearing": deep_groove_ball_bearing,
    "thrust_ball_bearing": thrust_ball_bearing,
    "stepped_shaft": stepped_shaft,
    "splined_shaft": splined_shaft,
    "angle_profile": angle_profile,
    "channel_profile": channel_profile,
    "i_beam_profile": i_beam_profile,
    "rectangular_tube": rectangular_tube,
    "round_tube": round_tube,
    "through_hole": through_hole,
    "blind_hole": blind_hole,
    "countersunk_hole": countersunk_hole,
    "counterbored_hole": counterbored_hole,
    "tapped_hole": tapped_hole,
}

_PART_CATEGORIES: dict[str, str] = {
    "hex_bolt": "fastener",
    "hex_nut": "fastener",
    "washer": "fastener",
    "socket_head_cap_screw": "fastener",
    "set_screw": "fastener",
    "deep_groove_ball_bearing": "bearing",
    "thrust_ball_bearing": "bearing",
    "stepped_shaft": "shaft",
    "splined_shaft": "shaft",
    "angle_profile": "structural_profile",
    "channel_profile": "structural_profile",
    "i_beam_profile": "structural_profile",
    "rectangular_tube": "structural_profile",
    "round_tube": "structural_profile",
    "through_hole": "hole",
    "blind_hole": "hole",
    "countersunk_hole": "hole",
    "counterbored_hole": "hole",
    "tapped_hole": "hole",
}

_PRESETS: dict[str, dict[str, dict[str, float]]] = {
    "hex_bolt": METRIC_BOLT_PRESETS,
    "hex_nut": METRIC_NUT_PRESETS,
    "washer": METRIC_WASHER_PRESETS,
    "socket_head_cap_screw": METRIC_SOCKET_HEAD_PRESETS,
    "set_screw": METRIC_SET_SCREW_PRESETS,
    "deep_groove_ball_bearing": DEEP_GROOVE_BALL_BEARING_PRESETS,
    "thrust_ball_bearing": THRUST_BALL_BEARING_PRESETS,
}


def list_standard_parts(category: str | None = None) -> dict[str, Any]:
    """List available standard part categories and types."""
    parts: list[dict[str, Any]] = []
    for part_type, cat in _PART_CATEGORIES.items():
        if category and cat != category:
            continue
        presets = sorted(_PRESETS.get(part_type, {}).keys())
        parts.append(
            {
                "part_type": part_type,
                "category": cat,
                "has_presets": bool(presets),
                "preset_names": presets,
            }
        )

    categories = sorted(set(_PART_CATEGORIES.values()))
    return {
        "status": "ok",
        "count": len(parts),
        "categories": categories,
        "parts": parts,
    }


def get_standard_part_specs(part_type: str, preset_name: str | None = None) -> dict[str, Any]:
    """Return Shape IR spec and available presets for a standard part type."""
    generator = _PART_GENERATORS.get(part_type)
    if generator is None:
        return {
            "status": "error",
            "code": "part_type_not_found",
            "message": f"Unknown part type: {part_type!r}. Supported: {sorted(_PART_GENERATORS)}",
        }

    presets = _PRESETS.get(part_type, {})
    # Generate a sample node to inspect the schema
    if preset_name and preset_name in presets:
        sample_node = generator(**presets[preset_name])
    else:
        sample_node = generator()

    editable = sample_node.get("metadata", {}).get("editable_parameters", [])
    return {
        "status": "ok",
        "part_type": part_type,
        "category": _PART_CATEGORIES.get(part_type, "unknown"),
        "standard_name": sample_node.get("metadata", {}).get("standard_name", ""),
        "standard_reference": sample_node.get("metadata", {}).get("standard_reference", ""),
        "editable_parameters": editable,
        "presets": presets,
        "sample_node": sample_node,
    }


def _resolve_package_path(active_settings: Any, project_id: str | None, package_path: str | None) -> Path | None:
    """Resolve a package path from project_id or explicit package_path."""
    from .project_io import get_project, resolve_project_path

    if package_path:
        p = Path(package_path)
        if p.exists():
            return p
        return None
    if project_id:
        proj = get_project(active_settings, project_id)
        pkg = resolve_project_path(active_settings, project_id, proj.get("aieng_file"))
        if pkg is not None and pkg.exists():
            return pkg
    return None


def _apply_transform(node: dict[str, Any], position: list[float] | None, orientation: list[float] | None) -> dict[str, Any]:
    """Apply position and orientation transforms to a Shape IR node."""
    node = copy.deepcopy(node)
    if position:
        # Update location on primitives or children
        loc = [float(v) for v in position]
        if "location" in node:
            node["location"] = loc
        for child in node.get("children", []):
            if isinstance(child, dict) and "location" in child:
                child["location"] = loc
    if orientation:
        rot = [float(v) for v in orientation]
        if "rotation" in node:
            node["rotation"] = rot
        for child in node.get("children", []):
            if isinstance(child, dict) and "rotation" in child:
                child["rotation"] = rot
    return node


def insert_standard_part(
    active_settings: Any,
    project_id: str | None,
    package_path: str | None,
    part_type: str,
    parameters: dict[str, Any],
    position: list[float] | None = None,
    orientation: list[float] | None = None,
    part_name: str | None = None,
    preset_name: str | None = None,
) -> dict[str, Any]:
    """Insert a standard part into the current project as Shape IR."""
    generator = _PART_GENERATORS.get(part_type)
    if generator is None:
        return {
            "status": "error",
            "code": "part_type_not_found",
            "message": f"Unknown part type: {part_type!r}. Supported: {sorted(_PART_GENERATORS)}",
        }

    pkg = _resolve_package_path(active_settings, project_id, package_path)
    if pkg is None:
        return {
            "status": "error",
            "code": "missing_package",
            "message": "No package found for the given project_id or package_path.",
        }

    # Build parameters: preset wins, then caller overrides
    params: dict[str, Any] = {}
    presets = _PRESETS.get(part_type, {})
    if preset_name and preset_name in presets:
        params.update(presets[preset_name])
    if isinstance(parameters, dict):
        params.update(parameters)

    try:
        node = generator(**params)
    except Exception as exc:
        return {
            "status": "error",
            "code": "generation_failed",
            "message": f"Failed to generate Shape IR for {part_type}: {type(exc).__name__}: {exc}",
        }

    # Rename if requested
    if part_name:
        node["name"] = part_name
        node["id"] = part_name.lower().replace(" ", "_").replace("-", "_")

    # Apply transform
    node = _apply_transform(node, position, orientation)

    # Read existing Shape IR
    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            if "geometry/shape_ir.json" not in zf.namelist():
                return {
                    "status": "error",
                    "code": "no_shape_ir",
                    "message": "This project has no geometry/shape_ir.json. If it was built with "
                    "cad.execute_build123d, add the part in that code, e.g. "
                    "fastener.SocketHeadCapScrew('M8-1.25', length=20, simple=True).",
                }
            payload = json.loads(zf.read("geometry/shape_ir.json").decode("utf-8"))
    except Exception as exc:
        return {
            "status": "error",
            "code": "package_read_error",
            "message": f"Failed to read package: {type(exc).__name__}: {exc}",
        }

    # Apply patch: add_node
    patch = {
        "format_version": "0.1",
        "operations": [{"op": "add_node", "node": node}],
    }
    result = _shape_ir_patch.apply_shape_ir_patch(payload, patch, dry_run=False)
    if not result["ok"]:
        return {
            "status": "error",
            "code": "patch_rejected",
            "message": "Shape IR patch was rejected.",
            "patch_report": _shape_ir_patch.build_patch_report(patch, result),
        }

    # Write back shape_ir.json
    new_payload = result["new_payload"]
    from .cad_generation import _replace_member, recompile_shape_ir_package

    try:
        _replace_member(
            pkg,
            "geometry/shape_ir.json",
            (json.dumps(new_payload, indent=2, sort_keys=True) + "\n").encode(),
        )
    except Exception as exc:
        return {
            "status": "error",
            "code": "write_failed",
            "message": f"Failed to write updated Shape IR: {type(exc).__name__}: {exc}",
        }

    # Recompile
    try:
        recompile = recompile_shape_ir_package(pkg, timeout=120)
    except Exception as exc:
        return {
            "status": "error",
            "code": "recompile_failed",
            "message": f"Shape IR updated but recompilation failed: {type(exc).__name__}: {exc}",
            "shape_ir_updated": True,
        }

    return {
        "status": "ok",
        "part_type": part_type,
        "part_name": node.get("name", part_type),
        "node_id": node.get("id", ""),
        "recompile": recompile,
    }


def batch_insert_standard_parts(
    active_settings: Any,
    project_id: str | None,
    package_path: str | None,
    parts: list[dict[str, Any]],
    *,
    max_workers: int = 4,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Batch-insert multiple standard parts into a project in parallel.

    Uses ``aieng.async_utils.async_insert_standard_parts`` for concurrent
    insertion, then performs a single incremental recompilation to avoid
    full rebuilds for every part.

    Args:
        active_settings: Backend settings object.
        project_id: Target project identifier.
        package_path: Alternative package path (overrides project_id resolution).
        parts: List of standard-part request dicts. Each dict should contain:
            ``part_type``, ``parameters``, optional ``position``,
            ``orientation``, ``part_name``, ``preset_name``.
        max_workers: Maximum concurrent insertion workers.
        use_cache: Whether to use the geometry cache for recompilation.

    Returns:
        A summary dict with ``status``, ``inserted``, ``errors``, and
        ``recompile_summary``.
    """
    if not parts:
        return {"status": "ok", "inserted": 0, "errors": 0, "items": []}

    # Resolve package once
    pkg = _resolve_package_path(active_settings, project_id, package_path)
    if pkg is None:
        return {
            "status": "error",
            "code": "missing_package",
            "message": "No package found for the given project_id or package_path.",
        }

    # Use async parallel insertion
    try:
        from aieng.async_utils import async_insert_standard_parts

        results = async_insert_standard_parts(
            project_id or str(pkg),
            parts,
            max_workers=max_workers,
            active_settings=active_settings,
        )
    except Exception as exc:
        # Fallback to sequential insertion if async utils fail
        results = []
        for i, req in enumerate(parts):
            try:
                result = insert_standard_part(
                    active_settings=active_settings,
                    project_id=project_id,
                    package_path=package_path,
                    part_type=req["part_type"],
                    parameters=req.get("parameters", {}),
                    position=req.get("position"),
                    orientation=req.get("orientation"),
                    part_name=req.get("part_name"),
                    preset_name=req.get("preset_name"),
                )
                results.append({"index": i, "status": "ok", "result": result})
            except Exception as inner_exc:
                results.append({"index": i, "status": "error", "error": f"{type(inner_exc).__name__}: {inner_exc}"})

    # Summarize results
    inserted: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for res in results:
        if res.get("status") == "ok":
            inserted.append(res.get("result", {}))
        else:
            errors.append({"index": res.get("index"), "error": res.get("error", "unknown")})

    # Single recompilation at the end using incremental compiler if available
    recompile_summary: dict[str, Any] = {"skipped": True}
    if inserted:
        try:
            from aieng.cache.geometry_cache import GeometryCache, compute_shape_ir_hash
            from aieng.incremental import IncrementalCompiler
            from .cad_generation import recompile_shape_ir_package

            # Read current payload
            with zipfile.ZipFile(pkg, "r") as zf:
                new_payload = json.loads(zf.read("geometry/shape_ir.json").decode("utf-8"))

            cache = GeometryCache()
            compiler = IncrementalCompiler(cache=cache)
            # We don't have the old payload easily, so do a full compile but with cache
            recompile_summary = recompile_shape_ir_package(pkg, timeout=120, use_cache=use_cache)
        except Exception as exc:
            recompile_summary = {"error": f"{type(exc).__name__}: {exc}"}

    return {
        "status": "ok" if not errors else "partial",
        "inserted": len(inserted),
        "errors": len(errors),
        "items": inserted,
        "error_details": errors,
        "recompile_summary": recompile_summary,
    }


def set_part_material(
    active_settings: Any,
    project_id: str | None,
    package_path: str | None,
    part_name: str,
    material_name: str,
    override_properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assign a material to a named part in the current project."""
    pkg = _resolve_package_path(active_settings, project_id, package_path)
    if pkg is None:
        return {
            "status": "error",
            "code": "missing_package",
            "message": "No package found for the given project_id or package_path.",
        }

    # Read feature graph
    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            if "graph/feature_graph.json" not in zf.namelist():
                return {
                    "status": "error",
                    "code": "no_feature_graph",
                    "message": "Package does not contain graph/feature_graph.json.",
                }
            fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
            topology = (json.loads(zf.read("geometry/topology_map.json"))
                        if "geometry/topology_map.json" in zf.namelist() else {})
    except Exception as exc:
        return {
            "status": "error",
            "code": "package_read_error",
            "message": f"Failed to read package: {type(exc).__name__}: {exc}",
        }

    from .cae_setup_intent import _body_names, _name_pattern

    features = fg.setdefault("features", [])
    bodies = _body_names(topology)
    # "Foot Plate" names Foot_Plate here as it does in cae.setup_static.
    spelled = {name for name in bodies.values() if _name_pattern(name).fullmatch(part_name)}
    if part_name not in {f.get("name") for f in features} | set(bodies.values()) and len(spelled) == 1:
        part_name = spelled.pop()
    # The feature graph of an imported STEP lists recognised shapes, not its parts.
    owned = [body_id for body_id, name in bodies.items() if name == part_name]
    if owned and part_name not in {f.get("name") for f in features}:
        features.append({
            "id": f"feat_{owned[0]}", "type": "named_part", "name": part_name, "parameters": {},
            "geometry_refs": {"body": owned[0], "faces": [
                str(e["id"]) for e in topology.get("entities") or []
                if isinstance(e, dict) and e.get("type") == "face" and str(e.get("body_id")) in owned]},
        })
    matched = False
    for feat in features:
        if feat.get("name") == part_name:
            matched = True
            feat.setdefault("parameters", {})
            if not isinstance(feat["parameters"], dict):
                feat["parameters"] = {}
            feat["parameters"]["material"] = material_name
            if override_properties and isinstance(override_properties, dict):
                feat["parameters"]["material_properties"] = override_properties
            # Also set intent role if not already standard_part
            if feat.get("type") not in ("standard_part",):
                feat["type"] = "named_part"
            break

    if not matched:
        return {
            "status": "error",
            "code": "part_not_found",
            "message": f"No part is named '{part_name}'. Named parts: "
                       f"{sorted(set(bodies.values())) or [f.get('name') for f in features if f.get('name')]}",
        }

    # Write back
    from .cad_generation import _replace_member

    try:
        _replace_member(
            pkg,
            "graph/feature_graph.json",
            (json.dumps(fg, indent=2, sort_keys=True) + "\n").encode(),
        )
    except Exception as exc:
        return {
            "status": "error",
            "code": "write_failed",
            "message": f"Failed to write updated feature graph: {type(exc).__name__}: {exc}",
        }

    return {
        "status": "ok",
        "part_name": part_name,
        "material": material_name,
        "override_properties": override_properties or {},
    }


def to_bom_frontend_payload(
    result: dict[str, Any],
    project_id: str | None,
    generated_at: str,
) -> dict[str, Any]:
    """Map a ``generate_bom`` result (snake_case) to the frontend ``BOMData`` shape.

    The React BOM panel (``types/bom.ts``) expects camelCase line items; this is
    the single mapping point so the panel and the structured tool output do not
    drift. Standard-part-only fields collapse to ``None`` for custom parts.
    """
    items_in = result.get("items") or []
    items: list[dict[str, Any]] = []
    for idx, item in enumerate(items_in, start=1):
        is_standard = bool(item.get("standard_part", False))
        items.append({
            "id": f"{item.get('part_type', 'part')}:{item.get('part_name', '')}:{idx}",
            "name": item.get("part_name", ""),
            "quantity": int(item.get("quantity", 1) or 1),
            "material": (item.get("material") or None),
            "isStandardPart": is_standard,
            "standardPartType": (item.get("canonical_type") or None) if is_standard else None,
            "standardPartPreset": (item.get("designation") or None) if is_standard else None,
            "parameters": None,
        })
    total = int(result.get("total_parts", sum(i["quantity"] for i in items)))
    standard_count = sum(i["quantity"] for i in items if i["isStandardPart"])
    return {
        "projectId": project_id or "",
        "items": items,
        "totalCount": total,
        "standardPartCount": standard_count,
        "customPartCount": max(0, total - standard_count),
        "generatedAt": generated_at,
    }


def _unnumbered(name: str) -> str:
    return re.sub(r"[ _-]+\d+$", "", name)


def _merge_numbered(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """List leg_1 .. leg_4 as four of one part when size, volume and material agree.

    Bars that the saw cuts alike, and bought parts alike in kind and size, are one line under any name.
    """
    from .part_table import _same

    rows: list[dict[str, Any]] = []
    for item in items:
        stem = re.fullmatch(r"(.*[^\W\d_])[ _-]*\d+", item["part_name"])
        bodies = item.get("bodies") or [item["part_name"]]
        unnamed = item["part_type"] == "body" and item["part_name"] in bodies
        saw = item.get("saw") or {}
        bought = item["part_type"] == "standard_part" and {"bought": (item.get("canonical_type"), item.get("designation"))}
        plain = _unnumbered(item["part_name"])  # dowel_6x16_1, whose size has digits too
        stem = stem[1] if stem else plain if saw or plain != item["part_name"] else None
        if bought:
            stem = plain  # not the 8 of bolt_M8
        if (item["part_type"] not in ("named_part", "body", "standard_part") or unnamed or not stem
                or not {"size_mm", "volume_mm3"} <= item.keys()):
            rows.append(item)
            continue
        size = sorted(item["size_mm"])
        alike = bought or (saw if not saw.get("left_and_right_differ") else None)
        twin = next((row for row in rows if row.get("_stem") and row["material"] == item["material"]
                     and (row["_alike"] == alike if bought else row["_stem"] == stem or (alike and row["_alike"] == alike))
                     and _same(row["volume_mm3"], item["volume_mm3"])
                     and all(abs(a - b) < 0.05 for a, b in zip(sorted(row["size_mm"]), size))), None)
        if twin:
            twin["quantity"] += item["quantity"]
            twin["bodies"] += bodies
            twin["_names"].append(item["part_name"])
            twin["_mixed"] = twin["_mixed"] or twin["_stem"] != stem
        else:
            rows.append({**item, "_stem": stem, "_alike": alike, "_mixed": False, "_names": [item["part_name"]], "bodies": bodies})
    stems = [row.pop("_stem", None) for row in rows]
    for row, stem_name in zip(rows, stems):
        names, mixed = row.pop("_names", []), row.pop("_mixed", False)
        row.pop("_alike", None)
        if stem_name and len(names) == 1:
            if row["part_type"] != "body":
                del row["bodies"]
        elif stem_name:
            # Where leg_5 is longer than the others, "leg" would not tell which are meant.
            alone = not mixed and stems.count(stem_name) == 1 and all(other["part_name"] != stem_name for other in rows)
            if mixed:  # bolt_top and bolt_bottom say enough for sixteen bolts, unless other parts share the name
                others = {_unnumbered(item["part_name"]) for item in items if item["part_name"] not in names}
                names = list(dict.fromkeys(name if _unnumbered(name) in others else _unnumbered(name) for name in names))
            row["part_name"] = stem_name if alone else ", ".join(names)
    return rows


_FEATURE_ONLY_BOM_TYPES = ("mounting_hole", "mounting_hole_pattern", "base_plate")


def _setup_material_names(zf: zipfile.ZipFile, names: set[str]) -> list[str]:
    """Distinct material names the CAE setup assigns (parsed_materials.json)."""
    member = "simulation/cae_imports/parsed_materials.json"
    if member not in names:
        return []
    try:
        doc = json.loads(zf.read(member).decode("utf-8"))
    except Exception:  # noqa: BLE001 - an unreadable setup assigns nothing
        return []
    materials = doc.get("materials") if isinstance(doc, dict) else None
    # `AIENG_MATERIAL` is the deck generator's placeholder for an unnamed material.
    found = {
        str(m.get("name")).strip()
        for m in (materials or [])
        if isinstance(m, dict)
        and str(m.get("name") or "").strip()
        and str(m.get("name")).strip() != "AIENG_MATERIAL"
    }
    return sorted(found)


def _folder_table(folder: str, output_path: str | None, material: str | None) -> dict[str, Any]:
    """Every STEP file of a folder as one row, without a project."""
    try:
        wanted = wanted_file(output_path, (".xlsx", ".csv")) if output_path else None
        where = Path(folder)
        if not where.is_absolute() or where.drive.startswith("\\\\") or not where.is_dir():
            raise ValueError("folder must be the full path of an existing folder on a drive with a letter.")
        if material and not _density(material):
            raise ValueError(f"No density for {material}. Give it with the name: {material} 7850 kg/m3.")
        rows, others = folder_rows(where)
    except ValueError as exc:
        return {"status": "error", "code": "invalid_input", "message": str(exc)}
    density = _density(material) if material else None
    table = [["File", "X mm", "Y mm", "Z mm", "Bodies", "Volume mm3", *([f"Weight kg ({material})"] if density else []),
              "Same shape as", "Note"]]
    for row in rows:
        if density and "volume_mm3" in row:
            row["weight_kg"] = round(row["volume_mm3"] * density * 1e-9, 4)
        table.append([row["file"], *(row.get("size_mm") or [""] * 3), row.get("bodies", ""), row.get("volume_mm3", ""),
                      *([row.get("weight_kg", "")] if density else []), row.get("same_as", ""), row.get("problem", "")])
    result: dict[str, Any] = {"status": "ok", "folder": str(where), "files": rows}
    warnings = []
    if any("same_as" in row for row in rows):
        warnings.append("Files marked as the same shape can be mirror images of each other. Check left and right-hand parts.")
    if others:
        warnings.append(f"Not read, because they are no STEP files: {', '.join(others[:20])}"
                        + (f" and {len(others) - 20} more." if len(others) > 20 else "."))
    result["warnings"] = warnings
    if wanted:
        if wanted.suffix.lower() == ".xlsx":
            content = workbook([*table, [], *([text] for text in warnings)], "Parts",
                               [34, 11, 11, 11, 9, 14, *([20] if density else []), 30, 30], (1, len(table)))
        else:
            buffer = io.StringIO()
            csv.writer(buffer, lineterminator="\n").writerows(table)
            content = buffer.getvalue().encode("utf-8-sig")
        try:
            result.update(place(content, wanted))
        except OSError as exc:
            return {"status": "error", "code": "export_failed", "message": str(exc)}
    return result


def generate_bom(
    active_settings: Any,
    project_id: str | None,
    package_path: str | None,
    fmt: str | None = None,
    extra_items: list[dict[str, Any]] | None = None,
    output_path: str | None = None,
    material: str | None = None,
    folder: str | None = None,
    centre_of_mass: bool = False,
) -> dict[str, Any]:
    """Generate a Bill of Materials from the current project parts, and save it when ``output_path`` is given.

    With ``folder`` it lists the STEP files of that folder instead and needs no project."""
    from .simulation_runner import GEOMETRY_STEP_MEMBERS

    if folder:
        return _folder_table(folder, output_path, material)
    if output_path is not None:
        fmt = Path(output_path).suffix.lower().lstrip(".")
        if fmt not in ("xlsx", "csv") or not project_id:
            return {"status": "error", "code": "invalid_output_path",
                    "message": "Give project_id and a filename or full path ending in .xlsx or .csv."}
    pkg = _resolve_package_path(active_settings, project_id, package_path)
    if pkg is None:
        return {
            "status": "error",
            "code": "missing_package",
            "message": "No package found for the given project_id or package_path.",
        }

    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            names = set(zf.namelist())
            fg = {}
            if "graph/feature_graph.json" in names:
                fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
            setup_materials = _setup_material_names(zf, names)
            topology = json.loads(zf.read("geometry/topology_map.json")) if "geometry/topology_map.json" in names else {}
            solids = part_rows(topology)
            step = next((zf.read(m) for m in GEOMETRY_STEP_MEMBERS if m in names and zf.getinfo(m).file_size), None) if centre_of_mass else None
    except Exception as exc:
        return {
            "status": "error",
            "code": "package_read_error",
            "message": f"Failed to read package: {type(exc).__name__}: {exc}",
        }

    features = fg.get("features", [])
    items: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    # A hole pattern or the plate's bottom face is a FEATURE of a part. They are
    # listed only when the model names no parts (imported geometry); beside
    # named parts they double-count — a bracket's BOM read "base_plate, rib_main,
    # Hole pattern r=5.0mm (4 holes), Base face".
    has_parts = any(
        f.get("type") in ("named_part", "standard_part") and f.get("name") for f in features
    )
    # The group that holds the parts is not one of them.
    groups = {e.get("name") for e in topology.get("entities") or [] if isinstance(e, dict) and e.get("assembly")}
    groups -= {row["name"] for row in solids}
    for feat in features:
        ftype = feat.get("type", "")
        name = feat.get("name", "")
        if not name or name in groups:
            continue
        if has_parts and ftype in _FEATURE_ONLY_BOM_TYPES:
            continue
        if not ftype:
            warnings.append(
                {
                    "kind": "skipped_missing_type",
                    "identifier": name,
                    "message": f"Feature '{name}' skipped because it has no type.",
                }
            )
            continue
        if ftype not in ("named_part", "standard_part", "mounting_hole", "mounting_hole_pattern", "base_plate"):
            continue
        if solids and ftype in _FEATURE_ONLY_BOM_TYPES:
            continue
        params = feat.get("parameters", {}) or {}
        own_material = params.get("material", "") or ""
        item: dict[str, Any] = {
            "part_name": name,
            "part_type": ftype,
            "material": own_material,
            "quantity": 1,
        }
        if not own_material and ftype == "named_part" and len(setup_materials) == 1:
            # The analysis assigned one material to the whole model. It is NOT
            # written into `material`: CSV/JSON/XLSX line items and the UI read
            # that column with no provenance, so it would read as the part's
            # specification. It travels separately, labelled by its source.
            item["analysis_material"] = setup_materials[0]
        # Standard part metadata
        if ftype == "standard_part":
            item["standard_part"] = True
            item["canonical_type"] = feat.get("canonical_type") or feat.get("intent", {}).get("canonical_type", "")
            item["designation"] = feat.get("designation", "")
            item["source_library"] = feat.get("source_library", "")
        items.append(item)

    # An imported model names no features after its parts: its bodies are the parts.
    measured = {row["name"]: row for row in solids if sum(other["name"] == row["name"] for other in solids) == 1}
    listed = {item["part_name"] for item in items}
    for item in items:
        if (row := measured.get(item["part_name"])) and row["quantity"] == 1:
            item.update({key: row[key] for key in ("size_mm", "round_mm", "volume_mm3", "saw") if key in row})
    for row in solids:
        if row["name"] not in listed and (not has_parts or row["name"] not in row["bodies"]):
            items.append({"part_name": row["name"], "part_type": "body", "material": "",
                          **{key: row[key] for key in ("quantity", "bodies", "size_mm", "round_mm", "volume_mm3", "saw") if key in row}})
    if not has_parts and any(row["quantity"] > 1 for row in solids):
        warnings.append({"kind": "equal_bodies", "message":
                         "Bodies with equal volume and area count as one part. Check left and right-hand parts."})
    unknown = set()
    for item in items:
        if material and not item["material"] and item["part_type"] != "standard_part":
            item["material"] = material
        if item["material"] and "volume_mm3" in item:
            if density := _density(item["material"]):
                item["unit_weight_kg"] = round(item["volume_mm3"] * density * 1e-9, 4)
            else:
                unknown.add(item["material"])
                if item["material"] == material:
                    details = get_material_details(library_name(material) or material)
                    return {**details, "message": f"{details.get('message', '')} Or give its density with the name: {material} 7850 kg/m3. Parts of another material: set_part_material first, then this for the rest."}
    for name in sorted(unknown):
        warnings.append({"kind": "no_weight", "message": f"No density for {name}, so no weight."})
    centre = _centre_of_mass(step, topology, items) if step else None

    # Deduplicate by (name, type, material)
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in items:
        key = (item["part_name"], item["part_type"], item.get("material", ""),
               item.get("volume_mm3") if item["part_type"] == "body" else None)
        if key in deduped:
            deduped[key]["quantity"] += 1
            warnings.append(
                {
                    "kind": "dedup_merge",
                    "part_name": item["part_name"],
                    "key": {
                        "name": item["part_name"],
                        "type": item["part_type"],
                        "material": item.get("material", ""),
                    },
                    "merged_quantity": deduped[key]["quantity"],
                    "message": (
                        f"Merged duplicate of '{item['part_name']}' "
                        f"({item['part_type']}, material={item.get('material') or 'none'}) "
                        f"into existing entry; quantity now {deduped[key]['quantity']}."
                    ),
                }
            )
        else:
            deduped[key] = dict(item)

    merged = _merge_numbered(list(deduped.values()))
    if len(merged) < len(deduped):
        warnings.append({"kind": "equal_parts", "message": "Equal bars and numbered parts of equal size and volume are one line. "
                         "Check left and right-hand parts."})
    # Bought parts that nobody modelled, such as the screws.
    bom = list(merged)
    for extra in extra_items or []:
        bought = {"part_type": "standard_part", "standard_part": True, "source_library": "added", **extra}
        if modelled := next((item for item in merged if extra["part_name"] in (item["part_name"], *item.get("bodies", ()))), None):
            if extra["quantity"] != modelled["quantity"]:
                warnings.append({"kind": "quantity_from_model", "message":
                                 f"The model has {modelled['quantity']} x {extra['part_name']}, not {extra['quantity']}. The list keeps the model's number."})
            # The weight came from the material given for the parts that are made.
            if extra.get("material", modelled["material"]) != modelled["material"]:
                modelled.pop("unit_weight_kg", None)
            modelled.update(bought, part_name=modelled["part_name"], quantity=modelled["quantity"])
        else:
            bom.append(bought)
    total_parts = sum(i["quantity"] for i in bom)

    result: dict[str, Any] = {
        "status": "ok",
        "project_id": project_id,
        "package_path": str(pkg),
        "total_parts": total_parts,
        "unique_parts": len(bom),
        "items": bom,
        "warnings": warnings,
        "limitations": "Best-effort semantic recognition; not a supplier BOM or validation claim.",
    }

    if bom and all("unit_weight_kg" in item for item in bom):
        result["total_weight_kg"] = round(sum(item["unit_weight_kg"] * item["quantity"] for item in bom), 4)

    if centre:
        result["centre_of_mass_mm"] = centre

    # Flat, ERP-style line items with a stable column schema, shared by the CSV,
    # JSON, and XLSX exports (#280). 1-based contiguous line numbers; standard-
    # part-only fields default to empty so the schema is uniform across part types.
    line_items = _bom_line_items(bom)

    if fmt == "markdown":
        lines = [
            "# Bill of Materials",
            "",
            "| Part Name | Type | Material | Qty |",
            "|-----------|------|----------|-----|",
        ]
        for item in bom:
            material = item.get("material") or "-"
            if item.get("analysis_material"):
                material += f" (CAE setup: {item['analysis_material']})"
            lines.append(
                f"| {item['part_name']} | {item['part_type']} | {material} | {item['quantity']} |"
            )
        result["markdown"] = "\n".join(lines)
    elif fmt == "csv":
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(_BOM_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for row in line_items:
            writer.writerow({**row, "standard_part": "true" if row["standard_part"] else "false"})
        result["csv"] = buffer.getvalue()
    elif fmt == "json":
        result["json"] = json.dumps(
            {
                "bill_of_materials": line_items,
                "total_parts": total_parts,
                "unique_parts": len(bom),
            },
            indent=2,
        )
    elif fmt == "xlsx":
        workbook = _bom_xlsx_bytes(
            line_items,
            total_parts=total_parts,
            unique_parts=len(bom),
            total_weight_kg=result.get("total_weight_kg"),
        )
        result["xlsx_base64"] = base64.b64encode(workbook).decode("ascii")
        result["xlsx_content_type"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    if output_path is not None:
        # Excel reads a CSV as UTF-8 only with the leading mark.
        content = result.pop("csv").encode("utf-8-sig") if fmt == "csv" else workbook
        for key in ("xlsx_base64", "xlsx_content_type"):
            result.pop(key, None)
        try:
            result.update(save(active_settings, project_id, output_path, content))
        except ValueError:
            return {"status": "error", "code": "invalid_output_path",
                    "message": "Use a filename, or a full path on a drive with a letter, ending in .xlsx or .csv."}
        except OSError as exc:
            return {"status": "error", "code": "export_failed", "message": str(exc)}
    return result
