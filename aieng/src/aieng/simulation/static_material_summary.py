"""Material card evidence for generated linear static CalculiX decks."""

import math
import re

# The caller checks the analysis and mesh. Ignore unrelated generated cards,
# not arbitrary keywords that could introduce another material law or domain.
_OTHER = {
    "*HEADING", "*NODE", "*NSET", "*ELSET", "*BOUNDARY", "*EQUATION",
    "*STEP", "*STATIC", "*CLOAD", "*DLOAD", "*NODEFILE", "*ELFILE",
    "*NODEPRINT", "*ELPRINT", "*ENDSTEP",
}


def _properties(deck: str, analysis_type: str) -> tuple[float, float, float | None]:
    headers = {}
    rows = {}
    key = ""
    in_step = False
    has_elements = False
    for raw in deck.splitlines():
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            keyword, *params = line.upper().split(",")
            key = keyword.replace(" ", "")
            if key in _OTHER or (analysis_type == "modal" and key == "*FREQUENCY"):
                in_step |= key == "*STEP"
                continue
            if (in_step or key in headers or key not in
                    {"*ELEMENT", "*SOLIDSECTION", "*MATERIAL", "*ELASTIC", "*DENSITY"}):
                raise ValueError
            options = {}
            for param in params:
                name, value = (part.strip() for part in param.split("=", 1))
                if name in options or not re.fullmatch(r"[A-Z0-9_.-]+", value):
                    raise ValueError
                options[name] = value
            headers[key] = options
            if key in {"*ELASTIC", "*DENSITY"} and "*MATERIAL" not in headers:
                raise ValueError
        elif key == "*ELEMENT":
            has_elements = True
        elif key in {"*ELASTIC", "*DENSITY"}:
            if key in rows or "_" in line or not line.isascii():
                raise ValueError
            rows[key] = tuple(map(float, line.split(",")))
        elif key == "*MATERIAL":
            raise ValueError

    # Only a direct whole-block assignment, not a possibly partial ELSET list.
    element = headers["*ELEMENT"]
    material = headers["*MATERIAL"]
    if (not has_elements or element.keys() != {"TYPE", "ELSET"}
            or element["TYPE"] not in {"C3D4", "C3D10"}
            or material.keys() != {"NAME"}
            or headers["*SOLIDSECTION"] != {"ELSET": element["ELSET"], "MATERIAL": material["NAME"]}
            or headers["*ELASTIC"] not in ({}, {"TYPE": "ISO"})
            or headers.get("*DENSITY")):
        raise ValueError
    young, poisson = rows["*ELASTIC"]
    if not (0 < young < math.inf and -1 < poisson < 0.5):
        raise ValueError
    if "*DENSITY" not in headers:
        return young, poisson, None
    density, = rows["*DENSITY"]
    if not 0 < density < math.inf:
        raise ValueError
    return young, poisson, density


def material_evidence(deck: str, *, analysis_type: str = "static") -> dict[str, dict[str, str | float]]:
    """Keep elastic-only evidence separate from the complete material summary."""
    unknown = {"status": "unknown", "reason": "Incomplete or unsupported solid material cards"}
    try:
        young, poisson, density = _properties(deck, analysis_type)
    except (ValueError, KeyError):
        return {"material": unknown}
    elastic = {
        "status": "reported",
        "unit_convention": "N-mm-s",
        "youngs_modulus_mpa": young,
        "poisson_ratio": poisson,
    }
    if density is None:
        return {"material": unknown, "elasticity": {**elastic, "density_status": "unavailable"}}
    return {"material": {**elastic, "density_tonne_per_mm3": density}}


def material_summary(deck: str) -> dict[str, str | float]:
    """Report one isotropic solid's deck values under N-mm-s, not manifest mass."""
    return material_evidence(deck)["material"]
