"""Files for another CAD/CAE program, through the tool and the download."""
import math
import os
import re
import subprocess
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

pytest.importorskip("build123d")
pytest.importorskip("gmsh")

from fastapi.testclient import TestClient

from app import runtime, software_handoff
from app.app_factory import create_app
from app.config import Settings
from app.project_io import get_project, resolve_project_path

_CODE = """from build123d import *
THICKNESS = 6.0
plate = Box(60, 30, THICKNESS) - Pos(20, 0, 0) * Cylinder(4, THICKNESS)
plate.label = "base_plate"
result = Compound(children=[plate])
"""


def _runner():
    from app.simulation_runner import _find_ccx, _subprocess_env

    try:
        command = _find_ccx()
    except Exception:  # noqa: BLE001
        command = None
    if not command:
        pytest.skip("CalculiX is not runnable here")
    return [command] if isinstance(command, str) else list(command), _subprocess_env()


@pytest.fixture(scope="module")
def bracket(tmp_path_factory):
    """A plate with a hole and one written, unsolved analysis."""
    root = tmp_path_factory.mktemp("handoff")
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(root)
        patch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
        settings = Settings(platform_root=root / "platform", workspace_root=root, data_root=root / "data",
                            aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=root / "none.step")
        client = TestClient(create_app(settings))
        pid = runtime.invoke_tool("aieng.create_project", {"name": "plate"})["id"]
        built = runtime.invoke_tool("cad.execute_build123d", {"project_id": pid, "code": _CODE, "thumbnail": False})
        assert built["status"] == "ok", built
        for tool, inp in (
            ("cae.setup_static", {"material": "Al6061-T6", "fix": "left",
                                  "load": {"at": "right", "force_n": 200, "direction": "-Z"}}),
            ("cae.generate_mesh", {"mesh_size_mm": 5}),
            ("cae.generate_solver_input", {"run_id": "run_001"}),
        ):
            result = runtime.invoke_tool(tool, {"project_id": pid, **inp})
            assert result.get("status") != "error", result
        yield settings, client, pid
        runtime.set_after_write(None)


def _export(pid, target, **options):
    return runtime.invoke_tool("aieng.export_handoff", {"project_id": pid, "target": target, **options})


def _source_deck(settings, pid) -> str:
    package = resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
    with zipfile.ZipFile(package) as archive:
        return archive.read("simulation/runs/run_001/solver_input.inp").decode()


def test_cad_handoff_measures_the_part_and_keeps_its_name(bracket):
    _, _, pid = bracket
    first, second = _export(pid, "cad"), _export(pid, "cad")

    assert first["status"] == "completed", first
    geometry = first["geometry"]
    assert geometry["size_mm"] == pytest.approx([60, 30, 6], abs=1e-6)
    assert geometry["volume_mm3"] == pytest.approx(60 * 30 * 6 - 3.141592653589793 * 16 * 6)
    assert (geometry["solids"], geometry["faces"], geometry["valid"]) == (1, 7, True)
    assert "base_plate" in geometry["part_names"]
    assert first["warnings"] == [] and first["opened_in_target"] is False
    folder = Path(first["path"])
    assert sorted(p.name for p in folder.iterdir()) == ["README.md", "model.step"]
    assert "Not opened in your CAD program yet" in (folder / "README.md").read_text("utf-8")
    assert second["path"] != first["path"]  # never replaces what was already sent


@pytest.mark.parametrize("target, name", [("abaqus", "analysis.inp"), ("nastran", "analysis.bdf")])
def test_another_reader_finds_the_same_mesh(bracket, target, name):
    meshio = pytest.importorskip("meshio")
    from aieng.simulation.surface_loads import parse_mesh

    settings, _, pid = bracket
    result = _export(pid, target)
    assert result["status"] == "completed", result
    nodes, elements, _ = parse_mesh(_source_deck(settings, pid))

    mesh = meshio.read(Path(result["path"]) / name)
    assert [block.type for block in mesh.cells] == ["tetra10"]
    assert mesh.points == pytest.approx(__import__("numpy").array(list(nodes.values())), abs=1e-6)
    order = {node: i for i, node in enumerate(nodes)}
    assert mesh.cells[0].data.tolist() == [[order[n] for n in ids] for _, _, ids in elements]


def test_abaqus_file_has_no_calculix_only_cards(bracket):
    _, _, pid = bracket
    text = (Path(_export(pid, "ansys")["path"]) / "analysis.inp").read_text()
    assert not re.search(r"^\*(NODE|EL) (FILE|PRINT)", text, re.M)
    notes = (Path(_export(pid, "ansys")["path"]) / "README.md").read_text("utf-8")
    assert "| Support BC_001 | holds X, Y, Z |" in notes and "| Total load (X, Y, Z) | 0, 0, -200 N |" in notes
    assert "E 69000 MPa" in notes
    assert text.rstrip().endswith("*OUTPUT, FIELD, VARIABLE=PRESELECT\n*END STEP")


def test_exported_files_solve_to_the_same_displacement(bracket, tmp_path):
    """Material, supports and loads survive: solve each file and compare with the original."""
    from aieng.simulation.frd_result_extractor import extract_computed_metrics

    settings, _, pid = bracket
    command, env = _runner()
    source = _source_deck(settings, pid)
    abaqus = (Path(_export(pid, "abaqus")["path"]) / "analysis.inp").read_text()
    bulk = (Path(_export(pid, "nastran")["path"]) / "analysis.bdf").read_text()

    back = software_handoff._read_nastran(bulk)
    modulus, poisson = (float(re.search(r"^MAT1\*.{%d}(.{16})" % skip, bulk, re.M)[1]) for skip in (19, 51))
    rows = ["*NODE", *(f"{n}, {x!r}, {y!r}, {z!r}" for n, (x, y, z) in back["nodes"].items()),
            "*ELEMENT, TYPE=C3D10, ELSET=E", *(", ".join(map(str, [e, *ids])) for e, ids in back["elements"].items()),
            "*MATERIAL, NAME=M", "*ELASTIC", f"{modulus}, {poisson}", "*SOLID SECTION, ELSET=E, MATERIAL=M",
            "*BOUNDARY", *(f"{n}, {i}, {i}" for n, bits in back["held"].items() for i in (1, 2, 3) if bits >> i - 1 & 1),
            "*STEP", "*STATIC", "*CLOAD",
            *(f"{n}, {i}, {v!r}" for n, force in back["forces"].items() for i, v in enumerate(force, 1)),
            "*NODE FILE", "U", "*EL FILE", "S", "*END STEP", ""]

    def solve(name, deck):
        (tmp_path / f"{name}.inp").write_text(deck)
        subprocess.run([*command, name], cwd=tmp_path, env=env, capture_output=True, timeout=120, check=True)
        metrics = extract_computed_metrics(tmp_path / f"{name}.frd")["load_cases"][0]["metrics"]
        return metrics["max_displacement"]["value"], metrics["max_von_mises_stress"]["value"]

    expected = solve("source", source)
    assert expected[0] > 0.01
    output = "*NODE FILE\nU\n*EL FILE\nS"
    assert solve("abaqus", abaqus.replace("*OUTPUT, FIELD, VARIABLE=PRESELECT", output)) == pytest.approx(expected, rel=1e-5)
    assert solve("nastran", "\n".join(rows)) == pytest.approx(expected, rel=1e-4)


def _tilted(deck: str) -> str:
    """The same step with the loaded face held along (0.3, 0.6, 1): one equation of three terms per node."""
    from aieng.simulation.surface_loads import parse_mesh

    nodes, _, _ = parse_mesh(deck)
    face = [n for n, xyz in nodes.items() if abs(xyz[0] - 30) < 1e-6 and xyz[2] < -2.9]
    rows = "".join(f"*EQUATION\n3\n{n}, 3, 1.0, {n}, 2, 0.6, {n}, 1, 0.3\n" for n in face)
    return deck.replace("*STEP", rows + "*STEP", 1)


def _modal(deck: str) -> str:
    return deck[:deck.index("*STEP")] + "*STEP\n*FREQUENCY\n4\n*NODE FILE\nU\n*END STEP\n"


def _solve_ccx(folder, deck):
    from aieng.simulation.frd_result_extractor import extract_computed_metrics

    command, env = _runner()
    (folder / "ccx.inp").write_text(deck)
    subprocess.run([*command, "ccx"], cwd=folder, env=env, capture_output=True, timeout=120, check=True)
    kind = "modal" if "*FREQUENCY" in deck else "static"
    return extract_computed_metrics(folder / "ccx.frd", analysis_type=kind)["load_cases"][0]["metrics"]


@pytest.mark.parametrize("change", [str, _tilted, _modal, lambda deck: _modal(_tilted(deck))],
                         ids=["static", "slanted", "modal", "slanted-modal"])
def test_nastran_solver_agrees_with_calculix(bracket, tmp_path, change):
    """MYSTRAN reads Nastran files and shares no code with CalculiX."""
    mystran = os.environ.get("AIENG_MYSTRAN_CMD")
    if not mystran:
        pytest.skip("Set AIENG_MYSTRAN_CMD to a MYSTRAN executable")
    settings, _, pid = bracket
    deck = change(_source_deck(settings, pid))
    head, bulk = software_handoff._nastran_deck(software_handoff._model(deck)).split("BEGIN BULK", 1)
    (tmp_path / "a.bdf").write_text(head.replace("(PLOT)", "(PRINT)") + "BEGIN BULK" + bulk)
    run = subprocess.run([mystran, "a.bdf"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    text = (tmp_path / "a.F06").read_text(errors="replace")
    expected = _solve_ccx(tmp_path, deck)

    if "*FREQUENCY" in deck:
        found = [float(row[1]) for row in re.finditer(r"^\s+\d+\s+\d+(?:\s+\S+E\S+){2}\s+(\S+E\S+)", text, re.M)][:4]
        assert found == pytest.approx(expected["natural_frequencies_hz"]["value"], rel=1e-4), run.stdout[-500:]
    else:
        table = text.split("D I S P L A C E M E N T S", 1)[1].split("S P C   F O R C E S", 1)[0]
        rows = re.findall(r"^\s+\d+\s+0((?:\s+\S+){6})\s*$", table, re.M)
        largest = max(math.hypot(*map(float, row.split()[:3])) for row in rows)
        assert largest == pytest.approx(expected["max_displacement"]["value"], rel=1e-4)


@pytest.mark.parametrize("change", [_tilted, _modal])
def test_slanted_supports_and_modes_are_read_back(bracket, change):
    settings, _, pid = bracket
    deck = change(_source_deck(settings, pid))
    bounds = [[-30, -15, -3], [30, 15, 3]]
    model = software_handoff._model(deck)
    text = software_handoff._nastran_deck(model)
    checks = {c["check"]: c["value"] for c in software_handoff._check_analysis(deck, text, "nastran", bounds)}
    assert checks.get("modes requested", 0) == (4 if change is _modal else 0)
    assert checks.get("slanted support equations", 0) == len(model["ties"])
    assert bool(model["ties"]) != bool(model["modes"])
    broken = text.replace("EIGRL", "EIGRX") if change is _modal else text.replace("6.000000000E-01", "6.100000000E-01", 1)
    assert broken != text
    with pytest.raises(software_handoff.HandoffError):
        software_handoff._check_analysis(deck, broken, "nastran", bounds)


def test_a_changed_file_is_not_exported(bracket, monkeypatch):
    settings, _, pid = bracket
    exports = resolve_project_path(settings, pid, "exports")
    before = sorted(exports.glob("*")) if exports.exists() else []
    write = software_handoff._nastran_deck
    monkeypatch.setattr(software_handoff, "_nastran_deck", lambda model: re.sub(r"\nFORCE\*.*\n\*.*", "", write(model), count=1))
    assert _export(pid, "nastran")["code"] == "handoff_check_failed"
    assert (sorted(exports.glob("*")) if exports.exists() else []) == before


def test_download_and_refusals(bracket):
    _, client, pid = bracket
    response = client.get(f"/api/projects/{pid}/handoff-abaqus.zip")
    assert response.status_code == 200, response.text
    assert sorted(zipfile.ZipFile(BytesIO(response.content)).namelist()) == ["README.md", "analysis.inp", "model.step"]
    assert client.get(f"/api/projects/{pid}/handoff-other.zip").status_code == 422
    assert _export(pid, "abaqus", run_id="run_009")["code"] == "run_not_found"


@pytest.mark.parametrize("card", ["*BUCKLE", "*UNCOUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE"])
def test_cards_that_differ_in_abaqus_are_refused(card):
    with pytest.raises(software_handoff.HandoffError) as error:
        software_handoff._abaqus_deck(f"*STEP\n{card}\n5\n*END STEP\n")
    assert error.value.code == "unsupported_analysis"


def test_edits_make_the_old_analysis_unusable(bracket):
    """Last: this changes the shared project."""
    _, _, pid = bracket
    changed = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "fix": "left", "load": {"at": "right", "force_n": 300, "direction": "-Z"}})
    assert changed["status"] == "ok", changed
    assert _export(pid, "abaqus")["code"] == "setup_changed"
    built = runtime.invoke_tool("cad.execute_build123d", {
        "project_id": pid, "code": _CODE.replace("= 6.0", "= 9.0"), "thumbnail": False})
    assert built["status"] == "ok", built
    assert _export(pid, "nastran")["code"] == "stale_run"
    assert _export(pid, "cad")["geometry"]["size_mm"][2] == pytest.approx(9)
