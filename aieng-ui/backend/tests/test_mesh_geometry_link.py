"""Run-local geometry provenance through mesh persistence, synthesis and assembly."""
import json
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest

from aieng.simulation import deck_generator as dg
from app import simulation_runner as sr

STEP = "geometry/normalized.step"
MESH = sr.CANONICAL_MESH_INP_PATH


@pytest.fixture
def package(tmp_path: Path, monkeypatch) -> Path:
    def mesh(step_path, work, size, **kwargs):
        out = work / "mesh.inp"
        out.write_bytes(
            f"*Heading\r\n {out}\r\n".encode() + b"** " + step_path.read_bytes() +
            b"*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n*ELEMENT,TYPE=C3D4\n1,1,2,3,4\n"
        )
        return out

    monkeypatch.setattr(sr, "_gmsh_available", lambda: True)
    monkeypatch.setattr(sr, "_mesh_with_gmsh", mesh)
    pkg = tmp_path / "model.aieng"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("manifest.json", "{}")
        z.writestr(STEP, b"first\r\n")
        z.writestr("geometry/source.step", b"unselected")
        z.writestr(dg.PARSED_MATERIALS_PATH, json.dumps({"materials": [
            {"name": "steel", "elastic": {"youngs_modulus": 200000, "poisson_ratio": 0.3}}
        ]}))
        z.writestr(dg.PARSED_BCS_PATH, json.dumps({"boundary_conditions": [
            {"id": "bc", "target": "1", "dof_start": 1, "dof_end": 3, "value": 0}
        ]}))
        z.writestr(dg.PARSED_LOADS_PATH, json.dumps({"loads": [
            {"id": "tip", "target": "4", "dof": 3, "value": -50}
        ]}))
    _synthesize(pkg)
    return pkg


def _synthesize(pkg):
    assert sr.generate_mesh_for_package(pkg, mesh_size_mm=1)["status"] == "success"
    assert sr.ensure_source_deck_from_mesh(pkg)["created"]


@pytest.mark.parametrize("analysis", ["static", "modal"])
def test_link_survives_remesh(package, analysis):
    sr._write_members_to_package(package, {
        dg.SOLVER_SETTINGS_PATH: json.dumps({"analysis_type": analysis}).encode()
    })
    assert sr.ensure_source_deck_from_mesh(package)["reason"] == "up_to_date"
    for run, step in (("before", b"first\r\n"), ("after", b"second\n")):
        if run == "after":
            sr._write_members_to_package(package, {
                STEP: step, dg.REVALIDATION_STATUS_PATH: b'{"current_geometry_revision":1}'
            })
            _synthesize(package)
        dg.generate_solver_input_package(package, run_id=run)
        with zipfile.ZipFile(package) as z:
            provenance = z.read(dg.DECK_PROVENANCE_PATH_TEMPLATE.format(run_id=run))
            mesh = z.read(MESH)
            assert mesh.startswith(f"*Heading\r\n {MESH}\r\n** ".encode() + step)
            assert json.loads(provenance)["geometry_link"] == {
                "step_sha256": sha256(step).hexdigest(),
                "mesh_sha256": sha256(mesh).hexdigest(),
                "solver_input_sha256": sha256(z.read(f"simulation/runs/{run}/solver_input.inp")).hexdigest(),
            }
            if run == "before":
                original = provenance
            else:
                assert z.read("simulation/runs/before/deck_provenance.json") == original


@pytest.mark.parametrize("member", [
    STEP, MESH, dg.SOURCE_DECK_PATH, dg.SYNTH_MARKER_PATH, dg.MESH_METADATA_PATH,
    dg.PARSED_LOADS_PATH, dg.SOLVER_SETTINGS_PATH,
])
def test_unverified_or_unsupported_deck_has_no_link(package, member):
    replacement = {
        dg.SYNTH_MARKER_PATH: b"",
        dg.MESH_METADATA_PATH: b'{"geometry_revision":0,"generator":"gmsh"}',
        dg.SOLVER_SETTINGS_PATH: b'{"analysis_type":"buckling"}',
    }.get(member)
    if replacement is None:
        replacement = sr._read_member(package, member) + b" "
    sr._write_members_to_package(package, {member: replacement})
    if member in (MESH, dg.SOURCE_DECK_PATH, dg.SYNTH_MARKER_PATH):
        sr.ensure_source_deck_from_mesh(package)
    dg.generate_solver_input_package(package)
    with zipfile.ZipFile(package) as z:
        assert "geometry_link" not in json.loads(z.read("simulation/runs/run_001/deck_provenance.json"))
