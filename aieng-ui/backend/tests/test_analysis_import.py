"""Setups read from Abaqus, Nastran and Ansys files bind the same faces, loads and material."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("build123d")
pytest.importorskip("gmsh")

from app import runtime
from app.analysis_import import AnalysisImportError, read_file
from app.app_factory import create_app
from app.config import Settings
from app.project_io import get_project, resolve_project_path

_CODE = """from build123d import *
LENGTH = 60.0
part = Pos(LENGTH / 2, 10, 5) * Box(LENGTH, 20, 10)
part.label = "beam"
result = Compound(children=[part])
"""
_BRICKS = (6, 2, 2)  # the block meshed by hand, independent of the workbench's mesher and writers


@pytest.fixture(scope="module")
def beam(tmp_path_factory):
    root = tmp_path_factory.mktemp("read")
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(root)
        patch.setenv("AIENG_MCP_REQUIRE_GUIDES", "0")
        settings = Settings(platform_root=root / "platform", workspace_root=root, data_root=root / "data",
                            aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=root / "none.step")
        create_app(settings)
        pid = runtime.invoke_tool("aieng.create_project", {"name": "beam"})["id"]
        built = runtime.invoke_tool("cad.execute_build123d", {"project_id": pid, "code": _CODE, "thumbnail": False})
        assert built["status"] == "ok", built
        yield pid, resolve_project_path(settings, pid, get_project(settings, pid)["aieng_file"])
        runtime.set_after_write(None)


def _bricks(scale: float = 1.0, shift: float = 0.0):
    """Nodes and eight-node bricks of the 60 x 20 x 10 mm block."""
    nx, ny, nz = _BRICKS
    at = lambda i, j, k: 1 + i + (nx + 1) * (j + (ny + 1) * k)  # noqa: E731
    nodes = {at(i, j, k): ((60 * i / nx + shift) * scale, 20 * j / ny * scale, 10 * k / nz * scale)
             for i in range(nx + 1) for j in range(ny + 1) for k in range(nz + 1)}
    cells = {}
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                low = [at(i, j, k), at(i + 1, j, k), at(i + 1, j + 1, k), at(i, j + 1, k)]
                cells[len(cells) + 1] = low + [n + (nx + 1) * (ny + 1) for n in low]
    return nodes, cells


def _pick(nodes, axis, value):
    return [n for n, p in nodes.items() if abs(p[axis] - value) < 1e-9]


def _rows(ids):
    return "\n".join(", ".join(map(str, ids[i:i + 12])) for i in range(0, len(ids), 12))


def _flat(tmp_path, support: str, load: str, extra: str = "", modulus: str = "210000., 0.3") -> Path:
    nodes, cells = _bricks()
    path = tmp_path / "flat.inp"
    path.write_text(
        "*NODE\n" + "\n".join(f"{n}, {x}, {y}, {z}" for n, (x, y, z) in nodes.items())
        + "\n*ELEMENT, TYPE=C3D8, ELSET=ALL\n" + "\n".join(f"{e}, " + ", ".join(map(str, c)) for e, c in cells.items())
        + f"\n*NSET, NSET=ROOT\n{_rows(_pick(nodes, 0, 0))}\n*NSET, NSET=TIP\n{_rows(_pick(nodes, 0, 60))}"
        + f"\n*NSET, NSET=EDGE\n{_rows([n for n in _pick(nodes, 0, 60) if n in _pick(nodes, 2, 10)])}"
        + f"\n*MATERIAL, NAME=STEEL\n*ELASTIC\n{modulus}\n*SOLID SECTION, ELSET=ALL, MATERIAL=STEEL\n{extra}"
        + f"*STEP\n*STATIC\n*BOUNDARY\n{support}\n{load}\n*END STEP\n")
    return path


def _read(pid, path):
    return runtime.invoke_tool("cae.setup_static", {"project_id": pid, "from_file": str(path)})


def _stored(package):
    with zipfile.ZipFile(package) as archive:
        return {k: json.loads(archive.read(f"simulation/cae_imports/parsed_{k}.json"))[k]
                for k in ("materials", "boundary_conditions", "loads")}


@pytest.mark.parametrize("target", ["3", "99"])
def test_abaqus_unresolved_pressure_target(tmp_path, target) -> None:
    path = tmp_path / "pressure.inp"
    path.write_text(f"*ELEMENT, TYPE=CPS8R\n3,1,2,3,4,5,6,7,8\n*DLOAD\n{target},P2,-100\n")
    with pytest.raises(AnalysisImportError) as exc:
        read_file(path)
    assert str(exc.value) == (
        f"Cannot resolve element ID {target}. Not read: CPS8R elements (only solid elements are read).")


@pytest.mark.parametrize("load, message", [
    ("*DLOAD\n99,P2,-100", "Cannot resolve element ID 99."),
    ("*CLOAD\n99,1,10", "Cannot resolve node ID 99."),
    ("*DLOAD\nMISSING,P2,-100", "The file uses the set MISSING but does not define it."),
])
def test_abaqus_missing_reference(tmp_path, load, message) -> None:
    with pytest.raises(AnalysisImportError) as exc:
        read_file(_flat(tmp_path, "1, 1", load))
    assert str(exc.value) == message


def test_flat_dotted_set_name(tmp_path) -> None:
    path = tmp_path / "flat.inp"
    path.write_text("*Node, nset=A.B.C\n1, 0, 0, 0\n*Boundary\nA.B.C, 1\n")
    file, _ = read_file(path)
    assert file.held == {(("", 1), 0)}


@pytest.mark.parametrize("prefix", ["", "Assem1.", "Wrong."])
@pytest.mark.parametrize("label", ["L1", "Side.L1"])
def test_abaqus_instance_set_reference(tmp_path, prefix, label) -> None:
    path = tmp_path / "instance.inp"
    path.write_text(f"""*Part, name=Part1
*End Part
*Assembly, name=Assem1
*Instance, name=Instnc1, part=Part1
*Node
1, 0, 0, 0
*Nset, nset={label}
1
*End Instance
*End Assembly
*Step
*Static
*Boundary
{prefix}INSTNC1.{label}, 1, 3
*End Step
""")
    if prefix:
        with pytest.raises(AnalysisImportError, match="Assembly-qualified references") as exc:
            read_file(path)
        assert prefix.upper() + f"INSTNC1.{label.upper()}" in str(exc.value)
    else:
        file, _ = read_file(path)
        assert file.held == {(("INSTNC1", 1), axis) for axis in range(3)}


def test_abaqus_cae_assembly_in_metres(beam, tmp_path) -> None:
    """Parts, a moved instance, generated sets, a surface and SI units, as Abaqus/CAE writes them."""
    pid, package = beam
    nodes, cells = _bricks(scale=0.001, shift=-100.0)
    top = [e for e, c in cells.items() if all(nodes[n][2] > 0.0099 for n in c[4:])]
    root = _pick(nodes, 0, -0.1)
    path = tmp_path / "job.inp"
    path.write_text(f"""*Heading
** Job name: job Model name: Model-1
*Preprint, echo=NO, model=NO, history=NO, contact=NO
*Part, name=Beam
*Node
{chr(10).join(f"{n:7d}, {x:.9f}, {y:.9f}, {z:.9f}" for n, (x, y, z) in nodes.items())}
*Element, type=C3D8R
{chr(10).join(f"{e}, " + ", ".join(map(str, c)) for e, c in cells.items())}
*Nset, nset=Set-1, generate
 1, {len(nodes)}, 1
*Elset, elset=Set-1, generate
 1, {len(cells)}, 1
** Section: Section-1
*Solid Section, elset=Set-1, material="Structural steel"
,
*End Part
*Assembly, name=Assembly
*Instance, name=Beam-1, part=Beam
 0.1, 0., 0.
*End Instance
*Nset, nset=Root, instance=Beam-1
{_rows(root)}
*Elset, elset=_Top_S2, internal, instance=Beam-1
{_rows(top)}
*Surface, type=ELEMENT, name=Top
_Top_S2, S2
*End Assembly
*Material, name="Structural steel"
*Density
7850.,
*Elastic
 2.1e+11, 0.3
*Step, name=Step-1, nlgeom=NO
*Static
1., 1., 1e-05, 1.
*Boundary
Root, ENCASTRE
*Dsload
Top, P, 250000.
*Dload
, GRAV, 9.81, 0., 0., -1.
*Restart, write, frequency=0
*Output, field, variable=PRESELECT
*End Step
""")
    result = _read(pid, path)
    assert result["status"] == "ok", result
    assert result["from_file"]["units"].startswith("m, N, Pa") and not result["from_file"]["notes"]
    stored = _stored(package)
    material = json.dumps(stored["materials"])
    assert "Structural steel".upper() in material
    kinds = {load["type"]: load for load in stored["loads"]}
    assert kinds.keys() == {"pressure", "gravity"}
    words = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "fix": "left", "load": [{"at": "top", "pressure_mpa": 0.25}, {
            "type": "gravity", "acceleration_g": 9.81 / 9.80665}],
        "material": {"name": "STRUCTURAL STEEL", "youngs_modulus_mpa": 210000, "poisson_ratio": 0.3, "density_kg_m3": 7850}})
    assert words["status"] == "ok", words
    said = _stored(package)
    for key, numbers in (("boundary_conditions", ()), ("loads", ("pressure_mpa", "acceleration_g"))):
        targets = [e.get("target") for e in stored[key]]
        assert any(targets) and targets == [e.get("target") for e in said[key]]
        for ours, theirs in zip(stored[key], said[key], strict=True):
            for number in numbers:
                assert (number in ours) == (number in theirs)
                if theirs.get(number) is not None:
                    assert ours[number] == pytest.approx(theirs[number], rel=1e-6)


def test_nastran_bricks_with_case_control(beam, tmp_path) -> None:
    """Free and fixed fields, a combined load, a pressure named by a diagonal and roller supports."""
    pid, package = beam
    nodes, cells = _bricks()
    top = [(e, c) for e, c in cells.items() if all(nodes[n][2] == 10 for n in c[4:])]
    path = tmp_path / "job.bdf"
    path.write_text("\n".join([
        "SOL 101", "CEND", "SPC = 5", "LOAD = 9", "BEGIN BULK", "PARAM,POST,-1",
        *(f"GRID    {n:<8d}        {x:<8.3f}{y:<8.3f}{z:<8.3f}" for n, (x, y, z) in nodes.items()),
        *(f"CHEXA,{e},1,{','.join(map(str, c[:6]))}\n+,{c[6]},{c[7]}" for e, c in cells.items()),
        "PSOLID,1,7", "MAT1,7,2.1+5,,.3,7.85-9",
        "SPCADD,5,1,2", *(f"SPC1,1,123456,{n}" for n in _pick(nodes, 0, 0)),
        "SPC1,2,3," + ",".join(map(str, _pick(nodes, 2, 0)[:6])),
        *(f"SPC1,2,3,{n}" for n in _pick(nodes, 2, 0)[6:]),
        "LOAD,9,1.,2.,3", *(f"PLOAD4,3,{e},.25,,,,{c[4]},{c[6]}" for e, c in top),
        "FORCE,4,1,0,1.,0.,0.,1.", "ENDDATA"]))
    result = _read(pid, path)
    assert result["status"] == "ok", result
    stored = _stored(package)
    assert [load["pressure_mpa"] for load in stored["loads"]] == [pytest.approx(0.5)]
    assert len({bc["target"] for bc in stored["boundary_conditions"]}) == 2

    # One brick whose property is missing: its material is unknown, not the others'.
    path.write_text(path.read_text().replace("CHEXA,1,1,", "CHEXA,1,8,"))
    result = _read(pid, path)
    assert result["status"] == "needs_user_input" and "the material" in result["message"], result


def test_force_on_a_node_set_keeps_its_total_and_moment(beam, tmp_path) -> None:
    """Equal shares per node are common in decks and are not an even load."""
    pid, package = beam
    result = _read(pid, _flat(tmp_path, "ROOT, 1, 3", "*CLOAD\nTIP, 3, -10."))
    assert result["status"] == "ok", result
    assert any("unevenly" in note for note in result["from_file"]["notes"])
    loads = _stored(package)["loads"]
    assert len(loads) == 1 and loads[0]["value_n"] == pytest.approx(90)  # nine nodes


def test_the_solver_gives_the_same_answer_for_the_file_and_the_project(beam, tmp_path) -> None:
    """The file's own bricks, solved as they are, against the setup read from it on the workbench's mesh."""
    import subprocess

    from aieng.simulation.frd_result_extractor import extract_computed_metrics

    from app.simulation_runner import _find_ccx, _subprocess_env

    command = _find_ccx()
    if not command:
        pytest.skip("CalculiX is not runnable here")
    pid, _ = beam
    nodes, cells = _bricks()
    top = [e for e, c in cells.items() if all(nodes[n][2] == 10 for n in c[4:])]
    path = _flat(tmp_path, "ROOT, 1, 3", "*DLOAD\n" + "\n".join(f"{e}, P2, 0.5" for e in top))
    # Incompatible modes: these bricks bend well even when there are few of them.
    path.write_text(path.read_text().replace("TYPE=C3D8,", "TYPE=C3D8I,").replace(
        "*END STEP", "*NODE FILE\nU\n*EL FILE\nS\n*END STEP"))
    command = [command] if isinstance(command, str) else list(command)
    subprocess.run([*command, path.stem], cwd=tmp_path, env=_subprocess_env(), capture_output=True, timeout=120, check=False)
    parsed = extract_computed_metrics(tmp_path / "flat.frd", analysis_type="static")
    metrics = parsed["load_cases"][0]["metrics"]
    assert "max_displacement" in metrics, parsed

    assert _read(pid, path)["status"] == "ok"
    solved = runtime.invoke_tool("cae.run_simulation_pipeline", {"project_id": pid, "mesh_size_mm": 4})
    ours = solved["metrics"]["load_case_001"]["max_displacement"]["value"]
    assert ours == pytest.approx(metrics["max_displacement"]["value"], rel=0.03)
    assert ours == pytest.approx(10 * 60**4 / (8 * 210000 * 20 * 10**3 / 12), rel=0.03)  # q L^4 / 8 E I


def test_habits_of_abaqus_cae_that_change_nothing_are_read(beam, tmp_path) -> None:
    """Zero forces, a datum that repeats the global axes, FOLLOWER in a linear step, and a soft material."""
    pid, package = beam
    nodes, cells = _bricks()
    top = [e for e, c in cells.items() if all(nodes[n][2] == 10 for n in c[4:])]
    path = _flat(tmp_path, "ROOT, 1, 3",
                 "*CLOAD\nEDGE, 1, 0.\nEDGE, 2, 0.\n*DSLOAD, FOLLOWER=NO\nTOP, TRVEC, 0.5, 0., 0., -1.",
                 "*TRANSFORM, NSET=ROOT\n1., 0., 0., 0., 1., 0.\n*ELSET, ELSET=UPPER\n" + _rows(top)
                 + "\n*SURFACE, NAME=TOP\nUPPER, S2\n", modulus="5., 0.45")
    result = _read(pid, path)
    assert result["status"] == "ok", result
    loads = _stored(package)["loads"]
    assert [load["value_n"] for load in loads] == [pytest.approx(0.5 * 60 * 20)]
    path.write_text(path.read_text().replace("1., 0., 0., 0., 1., 0.", "0., 1., 0., -1., 0., 0."))
    assert "*TRANSFORM" in _read(pid, path)["message"]


def test_forces_on_single_nodes_stay_where_they_are(beam, tmp_path) -> None:
    pid, package = beam
    result = _read(pid, _flat(tmp_path, "ROOT, 1, 3", "*CLOAD\nEDGE, 3, -10."))
    assert result["status"] == "ok", result
    loads = _stored(package)["loads"]
    assert {load["type"] for load in loads} == {"point_force"}
    assert sorted(load["point_mm"] for load in loads) == [pytest.approx(p) for p in ([60, 0, 10], [60, 10, 10], [60, 20, 10])]
    assert all(load["total_force_n"] == pytest.approx(10) and load["direction"] == [0, 0, -1] for load in loads)
    assert any("single nodes" in note for note in result["from_file"]["notes"])


def _origin(pid, package):
    """As the package stores it, and as an agent or a reader of the report meets it later."""
    with zipfile.ZipFile(package) as archive:
        member = "simulation/cae_imports/setup_origin.json"
        stored = json.loads(archive.read(member)) if member in archive.namelist() else None
    shown = runtime.invoke_tool("aieng.agent_context", {"project_id": pid})["cae"].get("setup_origin")
    assert shown == stored
    lines = runtime.invoke_tool("cae.prepare_solver_run", {"project_id": pid})["setup_description"]
    return stored, "\n".join(lines)


def test_the_package_remembers_which_file_the_setup_came_from(beam, tmp_path) -> None:
    pid, package = beam
    path = _flat(tmp_path, "ROOT, 1, 3", "*CLOAD\nEDGE, 3, -10.")
    assert _read(pid, path)["status"] == "ok"
    origin, text = _origin(pid, package)
    assert (origin["file"], origin["format"]) == ("flat.inp", "abaqus")
    assert origin["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert str(tmp_path) not in json.dumps(origin)  # no folder names
    assert "read from: flat.inp (Abaqus)" in text and "single nodes" in text and "edited" not in text
    report = runtime.invoke_tool("report.generate", {"project_id": pid, "include_html": True})
    assert "read from: flat.inp (Abaqus)" in report["html"]

    loads = {"loads": [{**load, "total_force_n": 20.0} for load in _stored(package)["loads"]]}
    patched = runtime.invoke_tool("cae.apply_setup_patch", {"project_id": pid, "patches": [
        {"action_type": "merge_object", "path": "simulation/cae_imports/parsed_loads.json", "value": loads}]})
    assert patched["status"] == "ok", patched
    origin, text = _origin(pid, package)
    assert origin["file"] == "flat.inp" and origin["edited_after_reading"] is True and "edited after" in text

    # A setup in words owes nothing to the file.
    by_words = {"project_id": pid, "material": "Al6061-T6", "fix": "left",
                "load": {"at": "top", "force_n": 5, "direction": "down"}}
    assert runtime.invoke_tool("cae.setup_static", by_words)["status"] == "ok"
    origin, text = _origin(pid, package)
    assert origin is None and "read from" not in text


def test_what_the_user_agreed_to_leave_out_stays_on_record(beam, tmp_path) -> None:
    pid, package = beam
    path = _flat(tmp_path, "ROOT, 1, 3", "*CLOAD\nTIP, 3, -10.", "*TIE, NAME=T\nA, B\n")
    not_read = _read(pid, path)["from_file"]["not_read"]
    call = {"project_id": pid, "from_file": str(path), "load": {"at": "top", "force_n": 7, "direction": "down"}}
    before = package.read_bytes()
    other = runtime.invoke_tool("cae.setup_static", {**call, "accept_not_read": ["something else"]})
    assert other["status"] == "needs_user_input" and package.read_bytes() == before

    result = runtime.invoke_tool("cae.setup_static", {**call, "accept_not_read": not_read})
    assert result["status"] == "ok", result
    stored = _stored(package)
    assert [load["value_n"] for load in stored["loads"]] == [7] and stored["boundary_conditions"]
    origin, text = _origin(pid, package)
    assert origin["not_read"] == not_read and origin["replaced_by_caller"] == ["load"]
    assert "in the file but not in this setup: " in text and "the bond T" in text and "not from the file" in text


def test_one_subcase_of_a_femap_file_is_chosen(beam, tmp_path) -> None:
    pid, package = beam
    nodes, cells = _bricks()
    root, tip = _pick(nodes, 0, min(p[0] for p in nodes.values())), _pick(nodes, 0, max(p[0] for p in nodes.values()))
    path = tmp_path / "femap.bdf"
    path.write_text("\n".join([
        "SOL SESTATIC", "CEND", "SPC = 1", "SUBCASE 1", "  SUBTITLE = Pull", "  LOAD = 1", "SUBCASE 2",
        "  SUBTITLE = Weight", "  LOAD = 2", "BEGIN BULK", "CORD2C,1,0,0.,0.,0.,0.,0.,1.", ",1.,0.,1.",
        *(f"GRID,{n},,{x},{y},{z}" for n, (x, y, z) in nodes.items()),
        *(f"CHEXA,{e},1,{','.join(map(str, c[:6]))}\n,{c[6]},{c[7]}" for e, c in cells.items()),
        "PSOLID,1,1", "MAT1,1,210000.,,0.3,7.85-9", *(f"SPC1,1,123456,{n}" for n in root),
        *(f"FORCE,1,{n},0,10.,1.,0.,0." for n in tip), "GRAV,2,0,9806.65,0.,0.,-1.", "ENDDATA"]))
    message = _read(pid, path)["message"]
    assert "1 (PULL), 2 (WEIGHT)" in message and "file_case" in message
    read = lambda case: runtime.invoke_tool(  # noqa: E731
        "cae.setup_static", {"project_id": pid, "from_file": str(path), "file_case": case})
    assert read(1)["status"] == "ok"
    assert [load["value_n"] for load in _stored(package)["loads"]] == [pytest.approx(10 * len(tip))]
    assert read(2)["status"] == "ok"
    assert [load["type"] for load in _stored(package)["loads"]] == ["gravity"]
    assert read(3)["status"] == "error"


@pytest.mark.parametrize(("support", "load", "extra", "reason"), [
    ("ROOT, 1, 3", "*CLOAD\nLINE, 3, -10.", "*NSET, NSET=LINE\n" + _rows([
        n for n, p in _bricks()[0].items() if p[2] == 10 and (p[1] in (0, 20) or p[0] == 0)]) + "\n", "acts on an edge"),
    ("EDGE, 1, 3", "*CLOAD\nTIP, 3, -10.", "", "they hold an edge"),
    ("ROOT, 1, 3, 0.5", "*CLOAD\nTIP, 3, -10.", "", "moves by a given distance"),
    ("ROOT, 1, 3", "*CLOAD\nTIP, 3, -10.", "*TIE, NAME=T\nA, B\n", "the bond T"),
])
def test_what_has_no_counterpart_is_named_and_nothing_is_stored(beam, tmp_path, support, load, extra, reason) -> None:
    pid, package = beam
    before = package.read_bytes()
    result = _read(pid, _flat(tmp_path, support, load, extra))
    assert result["status"] == "needs_user_input" and reason in result["message"], result
    assert result["read"]["material"]["youngs_modulus_mpa"] == 210000
    assert package.read_bytes() == before


def test_a_file_of_another_part_or_unit_is_refused(beam, tmp_path) -> None:
    pid, _ = beam
    path = _flat(tmp_path, "ROOT, 1, 3", "*CLOAD\nTIP, 3, -10.", modulus="2.1e11, 0.3")
    result = _read(pid, path)
    assert result["status"] == "error" and "units are unclear" in result["message"], result
    path.write_text(path.read_text().replace("60.0,", "75.0,"))
    result = _read(pid, path)
    assert result["status"] == "error" and "does not lie on this part" in result["message"], result
    two = _flat(tmp_path, "ROOT, 1, 3", "*CLOAD\nTIP, 3, -10.")
    two.write_text(two.read_text() + "*STEP\n*STATIC\n*END STEP\n")
    assert "these steps: 1, 2" in _read(pid, two)["message"]


def _fixed(ids, width, per_line):
    cells = [f"{i:{width}d}" for i in ids]
    return "\n".join("".join(cells[i:i + per_line]) for i in range(0, len(cells), per_line))


def _workbench(tmp_path, loads: str, tail: str = "solve\n", axes: str = "0.,0.,0.") -> Path:
    """The solver input Workbench keeps with a project: metres, surface elements for loads, a named support."""
    nodes, cells = _bricks(scale=0.001)
    root = _pick(nodes, 0, 0)
    top = [c[4:] for c in cells.values() if all(abs(nodes[n][2] - 0.01) < 1e-9 for n in c[4:])]
    tip = [[c[1], c[2], c[6], c[5]] for c in cells.values() if abs(nodes[c[1]][0] - 0.06) < 1e-9]
    turn = [list(reversed(side)) for side in top]  # their normals point into the part
    rows = lambda first, sides: "\n".join(  # noqa: E731
        _fixed([first + i, 2 if first < 2000 else 3, 2, 1, 12, *side], 9, 15) for i, side in enumerate(sides))
    path = tmp_path / "ds.dat"
    path.write_text(f"""/batch
/com,ANSYS RELEASE 2021 R1
/units,MKS
/prep7
nblock,3,,{len(nodes)}
(1i9,3e20.9e3)
{chr(10).join(f"{n:9d}{x:20.9E}{y:20.9E}{z:20.9E}" for n, (x, y, z) in nodes.items())}
-1
et,1,185
eblock,10,,,{len(cells)}
(15i9)
{chr(10).join(_fixed([e, 1, 1, 1, 0, *c], 9, 15) for e, c in cells.items())}
-1
MP,EX,1,210000000000,	! Pa
MP,NUXY,1,0.3,
MP,DENS,1,7850,	! kg m^-3
CMBLOCK,_FIXEDSU,NODE,{len(root)}
(8i10)
{_fixed(root, 10, 8)}
cmsel,s,_FIXEDSU
d,all,all
nsel,all
local,12,0,0.,0.,0.,{axes}
et,2,154
keyop,2,2,1
et,3,154
eblock,10,,,{len(tip) + len(turn)}
(15i9)
{rows(1001, tip)}
{rows(2001, turn)}
-1
{loads}
fini
/solu
antype,0
nsub,1,1,1
time,1.
{tail}fini
""")
    return path


_TIP = "esel,s,type,,2\nsfe,all,1,pres,1,0.\nsfe,all,3,pres,1,-1000000.\nesel,all\n"


def test_ansys_workbench_input_in_metres(beam, tmp_path) -> None:
    """A force as traction, a pressure on turned surface elements and standard earth gravity."""
    pid, package = beam
    result = _read(pid, _workbench(
        tmp_path, _TIP + "esel,s,type,,3\nnsle\nsf,all,pres,-250000.\nnsel,all\nesel,all\nacel,0.,0.,9.80665"))
    assert result["status"] == "ok", result
    assert result["from_file"]["units"].startswith("m, N, Pa") and not result["from_file"]["notes"]
    read = _stored(package)
    # 1 MPa on the 20 x 10 mm end is 200 N. Ansys accelerates the part, so +z acts as gravity towards -z.
    said = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "fix": "left", "load": [
            {"at": "top", "pressure_mpa": 0.25}, {"at": "right", "force_n": 200, "direction": "-Z"}, {"type": "gravity"}],
        "material": {"name": "material 1", "youngs_modulus_mpa": 210000, "poisson_ratio": 0.3, "density_kg_m3": 7850}})
    assert said["status"] == "ok", said
    words = _stored(package)
    assert [b["target"] for b in read["boundary_conditions"]] == [b["target"] for b in words["boundary_conditions"]]
    ours, theirs = ({load["type"]: load for load in s["loads"]} for s in (read, words))
    assert ours.keys() == theirs.keys() == {"force", "pressure", "gravity"}
    for kind, load in theirs.items():
        assert ours[kind].get("target") == load.get("target")
        for key in ("value_n", "pressure_mpa", "acceleration_g", "direction"):
            if load.get(key) is not None:
                assert ours[kind][key] == pytest.approx(load[key], rel=1e-6, abs=1e-9), key


_TET = """ET,1,285
MAT,4
N,1,0,0,0
N,2,1,0,0
N,3,0,1,0
N,4,0,0,1
EBLOCK,5,COMPACT,1,1
(5i2)
 1 1 2 3 4
-1
"""
_TEMP = "MPTEMP,R5.0, 1, 1, 0.00000000,\n"
_EX = _TEMP + "MPDATA,R5.0, 1,EX  , 4, 1, 2.10000000E+11,\n"
_NU = _TEMP + "MPDATA,R5.0, 1,PRXY, 4, 1, 0.30000000,\n"


@pytest.mark.parametrize("ratio", ["PRXY", "NUXY"])
def test_ansys_r5_material(ratio):
    from app.ansys_import import read_ansys

    data = _EX + _NU.replace("PRXY", ratio) + _TEMP + "MPDATA,R5.0,1,DENS,4,1,7850."
    archive = read_ansys(_TET + data)
    simple = read_ansys(_TET + "MP,EX,4,210000000000\nMP,PRXY,4,.3\nMP,DENS,4,7850")
    assert archive.used == {"4"}
    assert archive.materials == simple.materials == {"4": {"modulus": 2.1e11, "poisson": .3, "density": 7850}}
    assert not archive.mesh_issues and not archive.unread


@pytest.mark.parametrize("data", [
    _EX.removeprefix(_TEMP), _EX + _TEMP, _TEMP + _EX,
    _EX.replace("1, 1, 0.00000000", "2, 1, 0,200"),
    _EX.replace("0.00000000", "20"), _EX.replace("1,EX", "2,EX"),
    _EX.replace("4, 1,", "4, 2,"), _EX.replace("4, 1,", "0, 1,"),
    _EX + _NU + _TEMP + "MPDATA,R5.0,1,DENS,4,1,7850,7850",
    _EX + _NU + _TEMP + "MPDATA,R5.0,1,DENS,4,1,,7850",
    _EX + _NU + _TEMP + "MPDATA,R5.0,1,EY,4,1,2.1E11",
    _EX + _NU + _TEMP + "MPDATA,R5.0,1,ALPX,4,1,1E-5",
    _EX + _NU + _NU.replace("PRXY", "NUXY"), _EX + "MP,EX,4,1",
    _EX.replace("2.10000000E+11", "1E999"), _EX.replace("2.10000000E+11", "-1"),
    _NU.replace("0.30000000", ".5"), _NU.replace("0.30000000", "not_a_number"), _NU.replace("0.30000000", "1D-999"),
    _EX + _NU + _TEMP + "MPDATA,R5.0,1,DENS,4,1,0",
])
def test_ansys_r5_refuses_unsupported_data(tmp_path, data):
    from app.analysis_convert import convert_file

    source = tmp_path / "tet.cdb"
    source.write_text(_TET + data)
    result = convert_file({"source_path": str(source), "target": "abaqus"})
    assert result["status"] == "error" and result["code"] == "not_converted", result
    assert "R5.0" in result["message"]
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize(("number", "face"), [(3, "right"), (4, "back"), (6, "top")])
def test_ansys_archive_numbers_sides_as_documented(beam, tmp_path, number: int, face: str) -> None:
    """A .cdb archive with a pressure on numbered sides of the solid elements, no units and unblocked supports."""
    pid, package = beam
    nodes, cells = _bricks()
    axis, value = {"right": (0, 60), "back": (1, 20), "top": (2, 10)}[face]
    loaded = [e for e, c in cells.items() if sum(nodes[n][axis] == value for n in c) == 4]
    path = tmp_path / "part.cdb"
    path.write_text("\n".join([
        "/PREP7", "ET,        1,185", f"NBLOCK,6,SOLID,{len(nodes)},{len(nodes)}", "(3i9,6e21.13e3)",
        # Trailing zeros are left out.
        *(f"{n:9d}{0:9d}{0:9d}" + "".join(f"{v:21.13E}" for v in (p if p[2] else p[:2])) for n, p in nodes.items()),
        "N,UNBL,LOC,       -1,", f"EBLOCK,19,SOLID,{len(cells)},{len(cells)}", "(19i9)",
        *(_fixed([1, 1, 1, 1, 0, 0, 0, 0, 8, 0, e, *c], 9, 19) for e, c in cells.items()), "       -1",
        "MPTEMP,UNBL, 1, 1,  0.00000000    ,", "MPDATA,UNBL, 1,EX  ,       1, 1, 210000.000    ,",
        "MPDATA,UNBL, 1,PRXY,       1, 1, 0.300000000    ,",
        *(f"D,{n:7d},U{a}  ,  0.00000000    ,  0.00000000    " for n in _pick(nodes, 0, 0) for a in "XYZ"),
        *(row for e in loaded for row in (f"SFE,{e:9d},{number:4d},PRES,1,R5.0",
                                          "  2.50000000      2.50000000      2.50000000      2.50000000    ")),
        "/GO", "FINISH"]))
    result = _read(pid, path)
    assert result["status"] == "ok", result
    read = _stored(package)["loads"]
    runtime.invoke_tool("cae.setup_static", {"project_id": pid, "fix": "left", "load": {"at": face, "pressure_mpa": 2.5},
                                             "material": "Al6061-T6"})
    words = _stored(package)["loads"]
    assert [(load["target"], load["pressure_mpa"]) for load in read] == [(words[0]["target"], pytest.approx(2.5))]


@pytest.mark.parametrize(("change", "said"), [
    ({"loads": _TIP + "nlgeom,on"}, "large deflection"),
    ({"loads": _TIP, "axes": "30.,0.,0."}, "turned coordinate system"),
    ({"loads": _TIP + "et,9,174\neblock,10,,,1\n(15i9)\n     3001        9        1        1        0        1        2"
      "        9        8\n-1"}, "contact"),
    ({"loads": _TIP + "bfe,all,temp,1,80."}, "temperatures"),
    ({"loads": _TIP + "f,5,fz,%_mystery%"}, "varies"),
    ({"loads": _TIP, "tail": "solve\ntime,2.\nsolve\n"}, "load steps 1 to 2"),
])
def test_ansys_content_without_counterpart_is_named(beam, tmp_path, change: dict, said: str) -> None:
    result = _read(beam[0], _workbench(tmp_path, **change))
    assert result["status"] != "ok" and said in result["message"], result


def test_face_held_along_some_axes(beam, tmp_path) -> None:
    """Both directions along a face, one of them with the normal, and a plain roller."""
    pid, package = beam
    nodes, _ = _bricks()
    result = _read(pid, _flat(
        tmp_path, "ROOT, 1\nROOT, 3\nTIP, 2\nTOP, 3", "*DLOAD\nALL, GRAV, 9810., 0., -1., 0.",
        extra=f"*DENSITY\n7.85E-9\n*NSET, NSET=TOP\n{_rows(_pick(nodes, 2, 10))}\n"))
    assert result["status"] == "ok", result
    read = [(b["target"], b["type"], b.get("surface", {}).get("axes")) for b in _stored(package)["boundary_conditions"]]
    said = runtime.invoke_tool("cae.setup_static", {
        "project_id": pid, "material": "Al6061-T6", "load": {"type": "gravity"},
        "fix": [{"at": "left", "axes": "xz"}, {"at": "right", "axes": "y"}, {"at": "top", "type": "sliding"}]})
    assert said["status"] == "ok", said
    assert sorted(read, key=str) == sorted(
        ((b["target"], b["type"], b["surface"].get("axes")) for b in _stored(package)["boundary_conditions"]), key=str)


_STEPS = """*CLOAD
TIP, 3, -10.
*DLOAD
ALL, GRAV, 9810., 0., 0., -1.
*END STEP
*STEP, NAME=Heavier
*STATIC
{}
*END STEP
*STEP, NAME=Modes, PERTURBATION
*FREQUENCY
4
*END STEP
*STEP, NAME=Odd
*DYNAMIC
*CLOAD, AMPLITUDE=A
TIP, 1, 7."""


@pytest.mark.parametrize(("second", "case", "force", "gravity"), [
    ("*CLOAD\nTIP, 3, -30.", 1, -90, True),  # nine nodes at the tip
    ("*CLOAD\nTIP, 3, -30.", 2, -270, True),
    ("*CLOAD, OP=NEW\nTIP, 3, -30.", 2, -270, True),
    ("*DLOAD, OP=NEW", 2, -90, False),
])
def test_abaqus_step_keeps_replaces_and_drops_loads(beam, tmp_path, second, case, force, gravity) -> None:
    pid, package = beam
    path = _flat(tmp_path, "ROOT, ENCASTRE", _STEPS.format(second), extra="*DENSITY\n7.85E-9\n")
    asked = _read(pid, path)
    assert asked["status"] != "ok" and "2 (HEAVIER), 3 (MODES), 4 (ODD)" in asked["message"], asked
    result = runtime.invoke_tool("cae.setup_static", {"project_id": pid, "from_file": str(path), "file_case": case})
    assert result["status"] == "ok", result
    loads = _stored(package)["loads"]
    assert sum(load["value_n"] * load["direction"][2] for load in loads if load["type"] == "force") == pytest.approx(force)
    assert any(load["type"] == "gravity" for load in loads) == gravity


def test_abaqus_modal_step_keeps_supports_only(beam, tmp_path) -> None:
    path = _flat(tmp_path, "ROOT, ENCASTRE", _STEPS.format("*CLOAD\nTIP, 3, -30."), extra="*DENSITY\n7.85E-9\n")
    result = runtime.invoke_tool("cae.setup_static", {"project_id": beam[0], "from_file": str(path), "file_case": 3})
    assert result["status"] == "ok", result
    with zipfile.ZipFile(beam[1]) as archive:
        held = json.loads(archive.read("simulation/cae_imports/parsed_boundary_conditions.json"))
        assert len(held["boundary_conditions"]) == 1 and "simulation/cae_imports/parsed_loads.json" not in archive.namelist()
        assert json.loads(archive.read("simulation/solver_settings.json"))["analysis_type"] == "modal"
    refused = runtime.invoke_tool("cae.setup_static", {"project_id": beam[0], "from_file": str(path), "file_case": 4})
    path = _flat(tmp_path, "ROOT, ENCASTRE", _STEPS.format("*DLOAD\nALL, GRAV, 9810., 0., -1., 0."))
    turned = runtime.invoke_tool("cae.setup_static", {"project_id": beam[0], "from_file": str(path), "file_case": 2})
    assert "changes its direction" in turned["message"], turned
    assert "*DYNAMIC" in refused["message"] and "amplitude" in refused["message"]


@pytest.mark.parametrize(("case", "force"), [(1, 200), (2, 500), (3, 100)])
def test_ansys_load_step(beam, tmp_path, case: int, force: float) -> None:
    """A table over time, then a value that replaces it after everything was deleted."""
    pid, package = beam
    table = """*DIM,_loadvari9,TABLE,3,1,1,TIME,
*TAXIS,_loadvari9(1),1,0.,1.,2.
_loadvari9(1,1,1) = 0.
_loadvari9(2,1,1) = -1000000.
_loadvari9(3,1,1) = -2500000.
esel,s,type,,2
sfe,all,3,pres,1,%_loadvari9%
esel,all"""
    path = _workbench(tmp_path, table, tail="""solve
/post1
set,last
/solu
time,2.
solve
sfedele,all,all,all
esel,s,type,,2
sfe,all,3,pres,1,-500000.
esel,all
time,3.
solve
""")
    result = runtime.invoke_tool("cae.setup_static", {"project_id": pid, "from_file": str(path), "file_case": case})
    assert result["status"] == "ok", result
    load, = _stored(package)["loads"]
    assert load["value_n"] == pytest.approx(force) and load["direction"][2] == pytest.approx(-1)
    assert "1 to 3" in _read(pid, path)["message"]


def test_ansys_r5_reports_untransferred_component_and_solid_option(tmp_path):
    from app.analysis_convert import convert_file

    source = tmp_path / "archive.cdb"
    source.write_text(_TET.replace("MAT,4", "KEYOP,1,2,1\nMAT,4") + _EX + _NU
                      + "CMBLOCK,FIXED,NODE,1\n(8i10)\n         1\n", encoding="ascii")
    result = convert_file({"source_path": str(source), "target": "calculix"})
    assert result["status"] == "completed"
    notes = " ".join(result["notes"])
    assert "NSET FIXED" in notes and "KEYOPT(2)=1" in notes
    assert "Add supports" in notes
