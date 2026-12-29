"""Read-only stress peak checks for archived static CalculiX results."""
import hashlib
import json
from zipfile import ZipFile

import pytest

from aieng.simulation.displacement_peak import archived_stress_peak


DECK = "*STEP\n*STATIC\n*END STEP"
PREFIX = "simulation/runs/test/"
HEADER = "  100CL  101 1.000000000          11                     0    1           1\n"


def _rows(*rest):
    return "".join(f" -1{n:10d}" + "".join(f"{v:12.5E}" for v in rest) + "\n"
                   for n in range(11, 0, -1))


MESH = "    2C                        11     1\n" + "".join(
    f" -1{n:10d}{n:12.5E}{0:12.5E}{0:12.5E}\n" for n in range(1, 12)
) + " -3\n"
FIELD = (HEADER + " -4  S           6    1\n -5  SXX\n -5  SYY\n -5  SZZ\n -5  SXY\n -5  SYZ\n -5  SXZ\n"
         + _rows(100, 0, 0, 0, 0, 0) + " -3\n")


def _archive(path, *, field=FIELD, deck=DECK, mesh=MESH, stress="MPa", analysis="static",
             digest=None, extra=False):
    link = {"mesh_sha256": "a" * 64, "step_sha256": "b" * 64,
            "solver_input_sha256": digest or hashlib.sha256(deck.encode()).hexdigest()}
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"units": {"length": "mm", "stress": stress, "force": "N"}}))
        archive.writestr(PREFIX + "solver_input.inp", deck)
        archive.writestr(PREFIX + "solver_run.json", json.dumps({
            "analysis_type": analysis, "state": "completed", "solved": True,
        }))
        archive.writestr(PREFIX + "outputs/result.frd", mesh + field)
        if extra:
            archive.writestr(PREFIX + "outputs/other.frd", mesh + field)
        archive.writestr(PREFIX + "deck_provenance.json", json.dumps({
            "geometry_link": link, "element_size_mm": 0.5,
        }))
        archive.writestr("simulation/mesh/mesh_metadata.json", json.dumps({
            "mesh_sha256": link["mesh_sha256"],
            "quality": {"jacobian": {"solver_points": {"folded_locations_mm": [[11, 0, 0]]}}},
        }))


def test_fold_at_omitted_tied_peak(tmp_path):
    path = tmp_path / "test.aieng"
    _archive(path)
    original = path.read_bytes()
    peak = archived_stress_peak(path, "test")
    assert peak["peak_node_count"] == peak["node_count"] == 11
    assert peak["max_von_mises_mpa"] == 100
    assert [row["node_id"] for row in peak["peak_nodes"]] == list(range(1, 11))
    assert any("folded element" in warning for warning in peak["warnings"])
    assert path.read_bytes() == original


@pytest.mark.parametrize("change", [
    dict(deck=DECK.replace("*STATIC", "*BUCKLE")), dict(analysis="modal"), dict(stress="Pa"),
    dict(digest="c" * 64), dict(extra=True), dict(field=""), dict(field=FIELD + FIELD),
    dict(field=FIELD.replace("0    1 ", "2    1 ")), dict(field=FIELD.replace("SXY", "SXX")),
    dict(field=FIELD.replace("1.00000E+02", "        NaN", 1)),
    dict(field=FIELD.replace("E+00\n", "E+0\n", 1)),
    dict(field=FIELD.replace("-1        11", "-1        10")),
    dict(mesh=MESH.replace("-1        11", "-1        12")),
])
def test_reject_invalid_archive(tmp_path, change):
    path = tmp_path / "test.aieng"
    _archive(path, **change)
    with pytest.raises(ValueError):
        archived_stress_peak(path, "test")
