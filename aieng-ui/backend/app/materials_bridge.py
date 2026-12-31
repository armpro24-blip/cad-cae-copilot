"""Bridge to the aieng materials library for MCP tool handlers.

Provides material query, comparison, and project-binding utilities.
"""
from __future__ import annotations

import re
from typing import Any

from aieng.context.materials import (
    MATERIALS,
    MATERIAL_CATEGORIES,
    MATERIAL_DESCRIPTIONS,
    MATERIAL_PROPERTIES,
    get_material_properties,
    list_materials_by_category,
    search_materials,
)


def list_materials(category: str | None = None, query: str | None = None) -> dict[str, Any]:
    """List available materials, optionally filtered by category or search query."""
    if category and query:
        # Intersection: search within category
        category_names = set(list_materials_by_category().get(category, []))
        search_names = set(search_materials(query))
        names = sorted(category_names & search_names)
    elif category:
        names = list_materials_by_category().get(category, [])
    elif query:
        names = search_materials(query)
    else:
        names = sorted(MATERIALS.keys())

    results: list[dict[str, Any]] = []
    for name in names:
        props = MATERIALS.get(name, {})
        results.append(
            {
                "name": name,
                "category": MATERIAL_CATEGORIES.get(name, "Unknown"),
                "description": MATERIAL_DESCRIPTIONS.get(name, ""),
                "youngs_modulus_mpa": props.get("youngs_modulus_mpa"),
                "poisson_ratio": props.get("poisson_ratio"),
                "density_kg_m3": props.get("density_kg_m3"),
                "yield_strength_mpa": props.get("yield_strength_mpa"),
            }
        )

    categories = sorted(set(MATERIAL_CATEGORIES.values()))
    return {
        "status": "ok",
        "count": len(results),
        "categories": categories,
        "materials": results,
    }


_FAMILIES = (  # first match wins, so "stainless steel" is not read as plain steel
    (r"stainless|不锈钢", r"Stainless|AISI-304"),
    (r"cast[ -]?iron|铸铁", r"Cast-Iron"),
    (r"steel|钢", r"Steel"),
    (r"alumini?um|\balu?\b|铝", r"Aluminum Alloy"),
    (r"titanium|钛", r"Titanium"),
    (r"magnesium|镁", r"Magnesium"),
    (r"nickel|镍", r"Nickel"),
    (r"brass|黄铜", r"brass"),
    (r"bronze|青铜", r"bronze"),
    (r"copper|铜", r"Copper"),
    (r"carbon fib|cfrp|碳纤维", r"CFRP"),
    (r"glass fib|gfrp|玻璃纤维", r"GFRP"),
    (r"nylon|尼龙", r"Nylon"),
    (r"plastic|polymer|塑料", r"Plastic"),
)


def _designation(text: str) -> str:
    """``Al6061-T6`` / ``aluminium 6061 T6`` / ``6061-T6`` -> ``6061t6``: family words and spelling dropped."""
    text = re.sub(r"alumini?um|\balloy\b|steel|\baisi\b|铝合金|铝|钢", " ", text.lower())
    text = re.sub(r"\b(s235|s355) ?(jr|j0|j2|k2)(\+\w+)?", r"\1", text)  # the impact class; the strength is the same
    return re.sub(r"^al(?=\d)|[^a-z0-9]", "", text.strip())


def library_name(text: str) -> str | None:
    """The library material that ``text`` writes out in full, or None.

    Only the spelling may differ. ``6061`` is not ``Al6061-T6``: the temper sets the strength.
    """
    if text in MATERIALS:
        return text
    wanted = _designation(text)
    same = [name for name in MATERIALS if wanted and _designation(name) == wanted]
    return same[0] if len(same) == 1 else None


def material_refusal(text: str) -> str:
    """Why ``text`` is refused, with the library materials closest by grade number or family."""
    grades = re.findall(r"\d{3,}", text)
    close = [name for name in MATERIALS if any(grade in name for grade in grades)]
    family = next((names for words, names in _FAMILIES if re.search(words, text, re.IGNORECASE)), None)
    if not close and family:
        close = [name for name in MATERIALS if re.search(
            family, f"{name} {MATERIAL_CATEGORIES.get(name, '')} {MATERIAL_DESCRIPTIONS.get(name, '')}")]
    if close:
        listed = ", ".join(f"{name} (yield {MATERIALS[name]['yield_strength_mpa']:g} MPa)" for name in sorted(close))
        hint = f"The library has {listed}. Use one only if it is the user's material; otherwise pass"
    else:
        hint = "Call list_materials for the names, or pass"
    return (f"Material {text!r} is not in the library. {hint} "
            "{name, youngs_modulus_mpa, poisson_ratio, density_kg_m3, yield_strength_mpa}.")


def get_material_details(material_name: str) -> dict[str, Any]:
    """Return full properties for a specific material."""
    try:
        props = get_material_properties(material_name)
    except ValueError:
        return {
            "status": "error",
            "code": "material_not_found",
            "message": material_refusal(material_name),
        }

    return {
        "status": "ok",
        "name": material_name,
        "category": MATERIAL_CATEGORIES.get(material_name, "Unknown"),
        "description": MATERIAL_DESCRIPTIONS.get(material_name, ""),
        "properties": {
            "youngs_modulus_mpa": props.get("youngs_modulus_mpa"),
            "poisson_ratio": props.get("poisson_ratio"),
            "density_kg_m3": props.get("density_kg_m3"),
            "yield_strength_mpa": props.get("yield_strength_mpa"),
            "ultimate_strength_mpa": props.get("ultimate_strength_mpa"),
            "thermal_expansion_um_mK": props.get("thermal_expansion_um_mK"),
        },
    }


def compare_materials(material_names: list[str]) -> dict[str, Any]:
    """Compare properties of two or more materials side by side."""
    not_found: list[str] = []
    materials: list[dict[str, Any]] = []
    for name in material_names:
        try:
            props = get_material_properties(name)
        except ValueError:
            not_found.append(name)
            continue
        materials.append(
            {
                "name": name,
                "category": MATERIAL_CATEGORIES.get(name, "Unknown"),
                "description": MATERIAL_DESCRIPTIONS.get(name, ""),
                "youngs_modulus_mpa": props.get("youngs_modulus_mpa"),
                "poisson_ratio": props.get("poisson_ratio"),
                "density_kg_m3": props.get("density_kg_m3"),
                "yield_strength_mpa": props.get("yield_strength_mpa"),
                "ultimate_strength_mpa": props.get("ultimate_strength_mpa"),
                "thermal_expansion_um_mK": props.get("thermal_expansion_um_mK"),
            }
        )

    if not_found:
        return {
            "status": "error",
            "code": "material_not_found",
            "message": f"Unknown material(s): {', '.join(not_found)}",
            "known_materials": sorted(MATERIALS.keys()),
        }

    if len(materials) < 2:
        return {
            "status": "error",
            "code": "insufficient_materials",
            "message": "At least 2 materials are required for comparison.",
        }

    # Build a comparison table with normalized scores (best = 1.0)
    keys = [
        ("youngs_modulus_mpa", "higher_is_better"),
        ("density_kg_m3", "lower_is_better"),
        ("yield_strength_mpa", "higher_is_better"),
        ("ultimate_strength_mpa", "higher_is_better"),
    ]
    comparison: dict[str, Any] = {}
    for key, direction in keys:
        values = [m["properties"][key] for m in materials if m["properties"].get(key) is not None]
        if not values:
            continue
        best = max(values) if direction == "higher_is_better" else min(values)
        worst = min(values) if direction == "higher_is_better" else max(values)
        span = best - worst if best != worst else 1.0
        comparison[key] = {
            "direction": direction,
            "best_material": next(m["name"] for m in materials if m["properties"].get(key) == best),
            "values": {m["name"]: m["properties"].get(key) for m in materials},
            "normalized": {
                m["name"]: round((m["properties"][key] - worst) / span, 3) if m["properties"].get(key) is not None else None
                for m in materials
            }
            if direction == "higher_is_better"
            else {
                m["name"]: round((best - m["properties"][key]) / span, 3) if m["properties"].get(key) is not None else None
                for m in materials
            },
        }

    return {
        "status": "ok",
        "count": len(materials),
        "materials": materials,
        "comparison": comparison,
    }
