import json

import pytest

from aieng.simulation.static_material_summary import material_summary


DECK = """*ELEMENT, type=C3D4, ELSET=EALL
1, 1, 2, 3, 4
*SOLID SECTION, ELSET=EALL, MATERIAL=AIENG_MATERIAL
*Material, Name=aieng_material
*ELASTIC
** reported deck values
200000, 0.26
*DENSITY
7.85e-09
*STEP
*STATIC
*END STEP
"""


def test_reports_deck_density_without_converting_again_or_naming_alloy():
    assert material_summary(DECK) == {
        "status": "reported",
        "unit_convention": "N-mm-s",
        "youngs_modulus_mpa": 200000,
        "poisson_ratio": 0.26,
        "density_tonne_per_mm3": 7.85e-9,
    }


def test_isotropic_auxetic():
    deck = DECK.replace("*ELASTIC", "*ELASTIC, TYPE=ISO").replace("0.26", "-0.1")
    assert material_summary(deck)["poisson_ratio"] == -0.1


@pytest.mark.parametrize(("before", "after"), [
    ("*DENSITY\n7.85e-09", ""),
    ("*ELASTIC", ""),
    ("200000", "0"),
    ("200000", "1e500"),
    ("200000", "2_00000"),
    ("0.26", "-1"),
    ("0.26", "0.5"),
    ("0.26", "nan"),
    ("0.26", "0.26, 20"),
    ("0.26", "0.26\n100000, 0.3"),
    ("7.85e-09", "-1"),
    ("7.85e-09", "inf"),
    ("7.85e-09", "7.85e-09\n7.85e-09"),
    ("*DENSITY", "*DENSITY, DEPENDENCIES=1"),
    ("*ELASTIC", "*ELASTIC, TYPE=ORTHO"),
    ("*ELASTIC", "*ELASTIC\n*ELASTIC"),
    ("*ELASTIC", "*MATERIAL, NAME=OTHER\n*ELASTIC"),
    ("Name=aieng_material", "Name=OTHER"),
    ("*SOLID SECTION", "*SOLID SECTION, ELSET=SECOND, MATERIAL=OTHER\n*SOLID SECTION"),
    ("ELSET=EALL, MATERIAL", "ELSET=PART, MATERIAL"),
    ("C3D4", "S4"),
    ("*STEP", "*PLASTIC\n500, 0\n*STEP"),
    ("*STEP", "*INCLUDE, INPUT=OTHER\n*STEP"),
])
def test_unknown_without_partial_properties_or_deck_text(before, after):
    result = material_summary(DECK.replace(before, after))
    assert set(result) == {"status", "reason"}
    assert result["status"] == "unknown"
    assert result["reason"] and "OTHER" not in result["reason"]
    json.dumps(result, allow_nan=False)
