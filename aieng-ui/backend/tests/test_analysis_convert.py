"""A converted analysis file states the same model, and solvers get the same answer from it."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pytest

from app import analysis_convert, runtime
from app.analysis_convert import convert
from app.analysis_import import _EDGES, AnalysisImportError, read_file
from app.app_factory import create_app
from app.config import Settings

STEEL = "*MATERIAL, NAME=STEEL\n*ELASTIC\n210000., 0.3\n*DENSITY\n7.85E-9\n"
STATIC = "*STATIC\n*CLOAD\nEDGE, 3, -5.\n"


def _mesh(kind: str):
    """A 60 x 20 x 10 mm block, 6 x 2 x 2 bricks or twice as many wedges, made without the workbench's writers."""
    at = lambda i, j, k: 1 + i + 7 * (j + 3 * k)  # noqa: E731
    nodes = {at(i, j, k): (10.0 * i, 10.0 * j, 5.0 * k) for i in range(7) for j in range(3) for k in range(3)}
    cells = []
    for k, j, i in np.ndindex(2, 2, 6):
        low = [at(i, j, k), at(i + 1, j, k), at(i + 1, j + 1, k), at(i, j + 1, k)]
        rings = [low] if kind in ("C3D8", "C3D20R") else [low[:3], [low[0], low[2], low[3]]]
        cells += [ring + [n + 21 for n in ring] for ring in rings]
    if kind in ("C3D20R", "C3D15"):
        middle: dict[frozenset, int] = {}
        for cell in cells:
            corners = list(cell)
            for a, b in _EDGES[len(corners)]:
                key = frozenset((corners[a], corners[b]))
                if key not in middle:
                    middle[key] = 1000 + len(middle)
                    nodes[middle[key]] = tuple((np.array(nodes[corners[a]]) + nodes[corners[b]]) / 2)
                cell.append(middle[key])
    return nodes, dict(enumerate(cells, 1))


def _source(tmp_path: Path, kind: str = "C3D20R", step: str = STATIC, material: str = STEEL,
            sections: str = "*SOLID SECTION, ELSET=ALL, MATERIAL=STEEL\n") -> Path:
    nodes, cells = _mesh(kind)

    def picked(test) -> str:
        return "\n".join(f"{n}," for n, p in nodes.items() if test(p))

    path = tmp_path / "beam.inp"
    path.write_text(
        "*NODE\n" + "\n".join(f"{n}, {x}, {y}, {z}" for n, (x, y, z) in nodes.items()) + f"\n*ELEMENT, TYPE={kind}, ELSET=ALL\n"
        + "\n".join(f"{e}, " + ", ".join(map(str, c[:10])) + "".join(",\n" + ", ".join(map(str, c[10:])) for _ in c[10:11])
                    for e, c in cells.items())
        + f"\n*NSET, NSET=ROOT\n{picked(lambda p: p[0] == 0)}\n*NSET, NSET=EDGE\n{picked(lambda p: p[0] == 60 and p[2] == 10)}"
        + "\n*ELSET, ELSET=TOP, GENERATE\n"
        + f"{len(cells) // 2 + 1}, {len(cells)}, 1\n*ELSET, ELSET=LOW, GENERATE\n1, {len(cells) // 2}, 1\n"
        + f"{material}{sections}*STEP\n*BOUNDARY\nROOT, 1, 3\n{step}*NODE FILE\nU\n*END STEP\n")
    return path


def _calculix(folder: Path, text: str) -> dict[int, np.ndarray]:
    from app.simulation_runner import _find_ccx, _subprocess_env

    command = _find_ccx()
    if not command:
        pytest.skip("CalculiX is not installed")
    folder.mkdir()
    (folder / "a.inp").write_text(text)
    for _ in range(2):  # CalculiX 2.23 on Windows sometimes ends without a result and without an error
        subprocess.run([*([command] if isinstance(command, str) else command), "a"], cwd=folder, env=_subprocess_env(),
                       capture_output=True, timeout=120)
        if (folder / "a.frd").exists() and "DISP" in (folder / "a.frd").read_text():
            break
    block = (folder / "a.frd").read_text().split("DISP", 1)[1].split("\n -3", 1)[0]
    return {int(row[3:13]): np.array([float(row[13 + 12 * i:25 + 12 * i]) for i in range(3)])
            for row in block.splitlines() if row.startswith(" -1")}


def _mystran(folder: Path, command: str, text: str) -> dict[int, np.ndarray]:
    (folder / "a.bdf").write_text(text.replace("(PLOT)", "(PRINT)"))
    subprocess.run([command, "a.bdf"], cwd=folder, capture_output=True, timeout=120)
    text = (folder / "a.F06").read_text(errors="replace")
    table = text.split("D I S P L A C E M E N T S", 1)[1].split("S P C   F O R C E S", 1)[0]
    return {int(row[1]): np.array([float(v) for v in row[2].split()[:3]])
            for row in re.finditer(r"^\s+(\d+)\s+0((?:\s+\S+){6})\s*$", table, re.M)}


def _gap(a: dict, b: dict) -> float:
    assert a.keys() == b.keys()
    return max(np.abs(a[n] - b[n]).max() for n in a) / max(np.abs(v).max() for v in a.values())


LOADS = {
    "forces on an edge": STATIC,
    "pressure on the top": "*STATIC\n*DLOAD\nTOP, P2, 2.\n",
    "gravity": "*STATIC\n*DLOAD\nALL, GRAV, 9810., 0., 0., -1.\n",
}


@pytest.mark.parametrize("load", LOADS)
@pytest.mark.parametrize("kind", ["C3D8", "C3D20R", "C3D6", "C3D15"])
def test_calculix_moves_the_original_and_the_converted_part_equally(tmp_path, kind, load):
    source = _source(tmp_path, kind, LOADS[load])
    _, text, record = convert(source, "calculix")
    assert record["not_read"] == []
    assert _gap(_calculix(tmp_path / "a", source.read_text()), _calculix(tmp_path / "b", text)) < 1e-5


def test_two_materials_stay_on_their_own_elements(tmp_path):
    source = _source(tmp_path, material=STEEL + "*MATERIAL, NAME=ALU\n*ELASTIC\n70000., 0.33\n",
                     sections="*SOLID SECTION, ELSET=TOP, MATERIAL=ALU\n*SOLID SECTION, ELSET=LOW, MATERIAL=STEEL\n")
    _, text, _ = convert(source, "calculix")
    assert _gap(_calculix(tmp_path / "a", source.read_text()), _calculix(tmp_path / "b", text)) < 1e-5


@pytest.mark.parametrize("target", ["abaqus", "ansys", "nastran"])
@pytest.mark.parametrize("load", LOADS)
@pytest.mark.parametrize("kind", ["C3D8", "C3D20R", "C3D6", "C3D15"])
def test_there_and_back_gives_the_same_displacements(tmp_path, kind, load, target):
    source = _source(tmp_path, kind, LOADS[load])
    name, text, _ = convert(source, target)
    there = tmp_path / f"there{Path(name).suffix}"
    there.write_text(text)
    original = source.read_text()
    if target == "nastran":  # Nastran names no formulation, so its bricks come back as the bending ones
        original = re.sub(r"C3D8\b", "C3D8I", original)
    assert _gap(_calculix(tmp_path / "a", original), _calculix(tmp_path / "b", convert(there, "calculix")[1])) < 1e-5


@pytest.mark.parametrize("load", ["forces on an edge", "gravity"])
@pytest.mark.parametrize("kind", ["C3D20R", "C3D15"])
def test_a_nastran_solver_gets_the_same_answer(tmp_path, kind, load):
    """MYSTRAN shares no code with CalculiX. Element formulations differ, so a small gap remains.

    On the 15-node wedges it is 0.5 % with MYSTRAN 20 and 3 % with version 18, which CI has to use.
    """
    mystran = os.environ.get("AIENG_MYSTRAN_CMD")
    if not mystran:
        pytest.skip("Set AIENG_MYSTRAN_CMD to a MYSTRAN executable")
    source = _source(tmp_path, kind, LOADS[load])
    found = _mystran(tmp_path, mystran, convert(source, "nastran")[1])
    assert _gap(_calculix(tmp_path / "ccx", source.read_text()), found) < (0.04 if kind == "C3D15" else 0.02)


def test_frequencies_are_asked_for_again(tmp_path):
    source = _source(tmp_path, step="*FREQUENCY\n4\n")
    for target in ("abaqus", "nastran"):
        name, text, record = convert(source, target)
        there = tmp_path / f"there{Path(name).suffix}"
        there.write_text(text)
        assert read_file(there)[0].modes == 4
        assert {"check": "frequencies asked for", "value": 4} in record["checks"]


@pytest.mark.parametrize("target", ["calculix", "nastran"])
def test_prescribed_translations_keep_values_and_zero_supports(tmp_path, target):
    source = _source(tmp_path, "C3D8", "*STATIC\n*BOUNDARY\nEDGE, 1, 2, -0.025\n7, 3,, 1.25e-6\n")
    name, text, record = convert(source, target)
    there = tmp_path / ("converted-" + name)
    there.write_text(text)
    back, _ = read_file(there)

    def node(n):
        return ("", n) if target == "calculix" else n

    assert back.moving == {(node(n), axis): -0.025 for n in (49, 56, 63) for axis in (0, 1)} | {(node(7), 2): 1.25e-6}
    assert back.held == {(node(n), axis) for n in range(1, 64, 7) for axis in range(3)}
    assert {"check": "prescribed displacements", "value": 7} in record["checks"]
    assert "The source has no load." not in record["notes"]
    assert "LOAD = 2" not in text


@pytest.mark.parametrize(("step", "reason"), [
    ("*STATIC\n*BOUNDARY\n1, 1, 1, 1.", "Conflicting"),
    ("*STATIC\n*BOUNDARY\n7, 1, 4, 1.", "axes 1 to 3"),
    ("*STATIC\n*BOUNDARY\n7, 1, 1, NaN", "finite"),
    ("*NSET, NSET=MIXED\n7, UNKNOWN\n*STATIC\n*BOUNDARY\nMIXED, 1, 1, 1.", "unresolved"),
    ("*STATIC\n*BOUNDARY, AMPLITUDE=RAMP\n7, 1, 1, 1.", "plain numeric"),
    ("*FREQUENCY\n4\n*BOUNDARY\n7, 1, 1, 1.", "STATIC"),
    ("*STATIC\n*BOUNDARY\n7, 1, 1, 1.\n*EQUATION\n2\n6, 1, 1., 7, 1, -1.", "equation"),
])
def test_unsupported_prescribed_displacement_is_refused(tmp_path, step, reason):
    source = _source(tmp_path, "C3D8", step + "\n")
    result = analysis_convert.convert_file({"source_path": str(source), "target": "nastran"})
    assert result["code"] == "not_converted" and reason in result["message"]


def test_readback_catches_a_wrong_small_displacement(tmp_path, monkeypatch):
    write = analysis_convert._inp
    monkeypatch.setattr(analysis_convert, "_inp", lambda model, target: write(model, target).replace("1E-10", "2E-10"))
    with pytest.raises(AnalysisImportError, match="prescribed displacements"):
        convert(_source(tmp_path, step="*STATIC\n*BOUNDARY\n7, 1, 1, 1.\n7, 2, 2, 1e-10\n"), "calculix")


def test_a_written_file_that_says_something_else_is_not_delivered(tmp_path, monkeypatch):
    write = analysis_convert._inp
    monkeypatch.setattr(analysis_convert, "_inp", lambda model, target: write(model, target).replace(", 3, -5", ", 3, -6", 1))
    with pytest.raises(AnalysisImportError, match="forces on nodes"):
        convert(_source(tmp_path), "abaqus")


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    create_app(Settings(platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
                        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "none.step"))
    yield lambda **arguments: runtime.invoke_tool("aieng.convert_file", arguments)
    runtime.set_after_write(None)


def test_the_tool_writes_beside_the_source_and_overwrites_nothing(tmp_path, tool):
    source = _source(tmp_path)
    before = source.read_bytes()
    first, second = (tool(source_path=str(source), target="nastran") for _ in range(2))
    assert first["status"] == second["status"] == "completed", first
    assert first["path"] == str(tmp_path / "beam-for-nastran") != second["path"]
    assert first["opened_in_target"] is False
    page = (Path(first["path"]) / "README.md").read_text(encoding="utf-8")
    assert "has not been opened in Nastran" in page
    assert (Path(first["path"]) / "beam.bdf").exists() and source.read_bytes() == before


def test_content_that_cannot_be_carried_needs_the_users_agreement(tmp_path, tool):
    source = _source(tmp_path, material=STEEL + "*PLASTIC\n250., 0.\n300., 0.1\n")
    refused = tool(source_path=str(source), target="abaqus")
    assert (refused["status"], refused["code"]) == ("needs_user_input", "not_read")
    assert refused["not_read"] == ["the plastic curve of material STEEL"]
    assert not (tmp_path / "beam-for-abaqus").exists()
    done = tool(source_path=str(source), target="abaqus", accept_not_read=refused["not_read"])
    assert done["status"] == "completed", done
    assert "plastic curve" in (Path(done["path"]) / "README.md").read_text(encoding="utf-8")


def test_mesh_only_needs_confirmation_and_checks_sets_loads_and_links(tmp_path, tool):
    source = _source(tmp_path, kind="C3D8", material="", sections="*EQUATION\n2\n2,1,1.,3,1,-1.\n")
    args = {"source_path": str(source), "target": "calculix"}
    asked = tool(**args)
    assert asked["status"] == "needs_user_input" and "?" in asked["message"] and "mesh_only=true" in asked["message"]
    assert not (tmp_path / "beam-for-calculix").exists()
    done = tool(**args, mesh_only=True)
    assert done["status"] == "completed" and done["mesh_only"] is True, done
    checks = {row["check"]: row["value"] for row in done["checks"]}
    assert (checks["nodes"], checks["elements"], checks["named sets"]) == (63, 24, 5)
    assert checks["held nodes"] == 9 and checks["equations between nodes"] == 1
    assert checks["total of the forces on nodes"] == [0, 0, -15]
    folder = Path(done["path"])
    text = (folder / "beam.inp").read_text()
    assert "*MATERIAL" not in text and "*SOLID SECTION" not in text and "*ELASTIC" not in text
    assert "cannot be solved directly" in (folder / "README.md").read_text()
    back, _ = read_file(folder / "beam.inp")
    assert back.sets["ELSET", "TOP"] == {("", n) for n in range(13, 25)}
    assert back.sets["NSET", "EDGE"] == {("", n) for n in (49, 56, 63)}


@pytest.mark.parametrize(("material", "reason"), [
    (STEEL, "existing material data"), ("*MATERIAL,NAME=M\n*DENSITY\n1.\n", "existing material data"),
    ("*MATERIAL,NAME=M\n*USER MATERIAL, CONSTANTS=1\n3.\n", "*USER MATERIAL"),
])
def test_mesh_only_does_not_discard_material_or_accept_unsupported_cards(tmp_path, material, reason):
    source = _source(tmp_path, material=material)
    answer = analysis_convert.convert_file({"source_path": str(source), "target": "abaqus", "mesh_only": True,
                                            "accept_not_read": ["*USER MATERIAL"]})
    assert answer["status"] == "error" and reason in answer["message"]
    assert not (tmp_path / "beam-for-abaqus").exists()


def test_mesh_only_rejects_lost_sets_and_non_boolean_consent(tmp_path, monkeypatch):
    source = _source(tmp_path, material="", sections="")
    args = {"source_path": str(source), "target": "abaqus"}
    assert analysis_convert.convert_file({**args, "mesh_only": "true"})["status"] == "error"
    refused = analysis_convert.convert_file({**args, "target": "nastran", "mesh_only": True})
    assert "NSET ROOT" in refused["not_read"]
    write = analysis_convert._inp
    monkeypatch.setattr(analysis_convert, "_inp", lambda model, target: write(model, target).replace("ELSET=TOP", "ELSET=OTHER"))
    failed = analysis_convert.convert_file({**args, "mesh_only": True})
    assert failed["status"] == "error" and "named sets" in failed["message"]
    assert not (tmp_path / "beam-for-abaqus").exists()


def test_mesh_only_refuses_unresolved_restraints(tmp_path):
    source = tmp_path / "mesh.bdf"
    source.write_text("GRID,1,,0,0,0\nGRID,2,,1,0,0\nGRID,3,,0,1,0\nGRID,4,,0,0,1\nCTETRA,1,,1,2,3,4\nSPC1,1,123,5\n")
    answer = analysis_convert.convert_file({"source_path": str(source), "target": "abaqus", "mesh_only": True})
    assert answer["status"] == "error" and "missing node" in answer["message"]


def test_mesh_only_keeps_unattached_nodes_without_nastran_properties(tmp_path):
    source = tmp_path / "mesh.inp"
    source.write_text("*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n4,0,0,1\n5,2,2,2\n*ELEMENT,TYPE=C3D4\n1,1,2,3,4\n")
    _, text, record = convert(source, "nastran", mesh_only=True)
    assert {"check": "nodes", "value": 5} in record["checks"]
    assert "MAT1" not in text and "PSOLID" not in text and "CTETRA" in text


def test_gravity_without_a_density_is_refused(tmp_path, tool):
    source = _source(tmp_path, step=LOADS["gravity"], material=STEEL.split("*DENSITY")[0])
    answer = tool(source_path=str(source), target="ansys")
    assert (answer["status"], answer["code"]) == ("error", "not_converted")
    assert "no density" in answer["message"]


def test_a_nastran_material_may_end_after_its_ratio(tmp_path):
    """Wide cards often stop at the last filled field. The reader once needed the empty density field."""
    text = convert(_source(tmp_path, material=STEEL.split("*DENSITY")[0]), "nastran")[1]
    (tmp_path / "short.bdf").write_text(text)
    assert next(iter(read_file(tmp_path / "short.bdf")[0].materials.values())).keys() == {"modulus", "poisson"}


def _two_blocks(tmp_path: Path, shared: bool) -> Path:
    """Two bricks on top of each other. They look the same whether or not they share the nodes between them."""
    square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    nodes = {4 * k + i + 1: (*p, 10 * z) for k, z in enumerate([0, 1, 1, 2]) for i, p in enumerate(square)}
    upper = [5, 6, 7, 8] if shared else [9, 10, 11, 12]
    path = tmp_path / "stack.inp"
    path.write_text("*NODE\n" + "\n".join(f"{n}, {x}, {y}, {z}" for n, (x, y, z) in nodes.items())
                    + "\n*ELEMENT, TYPE=C3D8, ELSET=ALL\n1, 1, 2, 3, 4, 5, 6, 7, 8\n2, "
                    + ", ".join(map(str, upper)) + ", 13, 14, 15, 16\n" + STEEL + "*SOLID SECTION, ELSET=ALL, MATERIAL=STEEL\n"
                    "*STEP\n*STATIC\n*BOUNDARY\n1, 1, 3\n2, 1, 3\n3, 1, 3\n4, 1, 3\n*CLOAD\n13, 3, 5.\n*END STEP\n")
    return path


@pytest.mark.parametrize("target", ["abaqus", "nastran"])
def test_parts_that_only_look_connected_are_named(tmp_path, target):
    record = convert(_two_blocks(tmp_path, shared=False), target)[2]
    text = " ".join(record["warnings"])
    assert "2 separate pieces" in text and "4 pairs of nodes" in text
    assert "1 of the pieces have no support of their own, centred at [5.0, 5.0, 15.0]" in text
    assert {"check": "connected pieces of mesh", "value": 2} in record["checks"]


def test_a_connected_mesh_gives_no_warning(tmp_path):
    record = convert(_two_blocks(tmp_path, shared=True), "abaqus")[2]
    assert record["warnings"] == []
    assert {"check": "connected pieces of mesh", "value": 1} in record["checks"]


@pytest.mark.parametrize("kind", ["C3D8", "C3D15", "C3D20R"])
def test_surface_checklist_names_whole_sides_in_source_units(tmp_path, kind):
    path = _source(tmp_path, kind, LOADS["pressure on the top"])
    result = analysis_convert.convert_file({"source_path": str(path), "target": "nastran"})
    page = (Path(result["path"]) / "README.md").read_text(encoding="utf-8")
    held, pressure = sorted(result["surface_checks"])
    assert held.startswith("Held XYZ:") and "X=0, Y=0 to 20, Z=0 to 10; area approximately 200." in held
    assert pressure.startswith("Pressure (normal along Z)") and "Z=10; area approximately 1200." in pressure
    assert held in page and pressure in page and "squared source length units" in page
    assert "source names no unit" in page and "has not been opened in Nastran" in page


def test_partial_support_and_nodal_forces_are_not_whole_sides(tmp_path):
    path = _source(tmp_path, "C3D20R", "*STATIC\n*CLOAD\nROOT, 3, 5.\n1003, 3, 5.\n")
    # Omit the restraint on one midside node of one end face, not the force.
    path.write_text(path.read_text().replace("ROOT, 1, 3", "ROOT, 1, 1\n1, 2, 2")
                    .replace("\n1003,\n", "\n"))
    lines = convert(path, "calculix")[2]["surface_checks"]
    assert any("Held X: 3 mesh sides" in line and "area approximately 150." in line for line in lines)
    for prefix in ("Held X:", "Held Y:", "Nodal force Z: 21 nodes"):
        assert any(line.startswith(prefix) and "not verifiable" in line for line in lines)


def test_disjoint_pressure_and_curved_area(tmp_path):
    path = _source(tmp_path, "C3D20R", "*STATIC\n*DLOAD\n13, P2, 2.\n18, P2, 2.\n")
    text = path.read_text()
    for y in (0, 10):
        text = text.replace(f", 5.0, {y}.0, 10.0\n", f", 5.0, {y}.0, 11.0\n")
    path.write_text(text)
    pressure = [line for line in convert(path, "calculix")[2]["surface_checks"] if line.startswith("Pressure")]
    assert len(pressure) == 2
    # z = 10 + 4t(1-t), t=x/10: integrate sqrt(1 + (0.4 - 0.8t)^2).
    curved = next(line for line in pressure if "Z=10 to 11" in line)
    assert "along Z" not in curved and "area approximately 102.606" in curved
    assert any("X=50 to 60" in line and "area approximately 100." in line for line in pressure)


# ── Parts that are bonded together ──────────────────────────────────────────

def _layer(counts: tuple[int, int, int], bottom: float, height: float, first: int, quadratic: bool):
    """A 60 x 20 mm layer of bricks: its nodes, and its cells with the number of their row from below."""
    nx, ny, nz = counts
    at = lambda i, j, k: first + i + (nx + 1) * (j + (ny + 1) * k)  # noqa: E731
    nodes = {at(i, j, k): (60 * i / nx, 20 * j / ny, bottom + height * k / nz)
             for i in range(nx + 1) for j in range(ny + 1) for k in range(nz + 1)}
    cells, middle = [], {}
    for k, j, i in np.ndindex(nz, ny, nx):
        low = [at(i, j, k), at(i + 1, j, k), at(i + 1, j + 1, k), at(i, j + 1, k)]
        cell = low + [n + (nx + 1) * (ny + 1) for n in low]
        for a, b in _EDGES[8] if quadratic else ():
            key = frozenset((cell[a], cell[b]))
            if key not in middle:
                middle[key] = first + 5000 + len(middle)
                nodes[middle[key]] = tuple((np.array(nodes[cell[a]]) + nodes[cell[b]]) / 2)
            cell.append(middle[key])
        cells.append((cell, k))
    return nodes, cells


def _glued(tmp_path: Path, quadratic: bool = False, held: str = "ROOT", link: str = "*TIE, NAME=GLUE\nUNDER, OVER\n",
           gap: float = 0.0) -> Path:
    """Two layers with different meshes. The lower one is held at one end, the upper one pulled at the other."""
    low_nodes, low = _layer((6, 2, 2), 0, 6, 1, quadratic)
    top_nodes, top = _layer((9, 3, 1), 6 + gap, 4, 20001, quadratic)
    nodes = {**low_nodes, **top_nodes}
    column = lambda ids: "".join(f"{n},\n" for n in ids)  # noqa: E731
    text = "*NODE\n" + "".join(f"{n}, {x}, {y}, {z}\n" for n, (x, y, z) in nodes.items())
    for name, cells, start in (("LOW", low, 1), ("TOP", top, 1001)):
        text += f"*ELEMENT, TYPE={'C3D20R' if quadratic else 'C3D8I'}, ELSET={name}\n" + "".join(
            f"{e}, " + ", ".join(map(str, c[:10])) + (",\n" + ", ".join(map(str, c[10:])) if quadratic else "") + "\n"
            for e, (c, _) in enumerate(cells, start))
    text += "*ELSET, ELSET=UPPER_ROW\n" + column(e for e, (_, k) in enumerate(low, 1) if k == 1)
    text += "*NSET, NSET=ROOT\n" + column(n for n, p in low_nodes.items() if p[0] == 0)
    text += "*NSET, NSET=BOTH\n" + column(n for n, p in nodes.items() if p[0] == 0)
    text += "*NSET, NSET=END\n" + column(n for n, p in top_nodes.items() if p[0] == 60)
    path = tmp_path / "glued.inp"
    path.write_text(text + "*SURFACE, NAME=OVER\nUPPER_ROW, S2\n*SURFACE, NAME=UNDER\nTOP, S1\n" + link + STEEL
                    + "*SOLID SECTION, ELSET=LOW, MATERIAL=STEEL\n*SOLID SECTION, ELSET=TOP, MATERIAL=STEEL\n"
                    f"*STEP\n*STATIC\n*BOUNDARY\n{held}, 1, 3\n*CLOAD\nEND, 3, -1.\n*NODE FILE\nU\n*END STEP\n")
    return path


@pytest.mark.parametrize("target", ["calculix", "abaqus", "ansys", "nastran"])
@pytest.mark.parametrize("held", ["ROOT", "BOTH"])  # BOTH also holds nodes of the bonded surface
@pytest.mark.parametrize("quadratic", [False, True])
def test_bonded_parts_stay_bonded(tmp_path, quadratic, held, target):
    """CalculiX bonds the source itself. The converted file has equations, also after another program's format."""
    source = _glued(tmp_path, quadratic, held)
    name, text, record = convert(source, target)
    assert record["warnings"] == record["not_read"] == []
    assert {"check": "connected pieces of mesh", "value": 1} in record["checks"]
    there = tmp_path / f"there{Path(name).suffix}"
    there.write_text(text)
    assert _gap(_calculix(tmp_path / "a", source.read_text()), _calculix(tmp_path / "b", convert(there, "calculix")[1])) < 1e-6


def test_a_nastran_solver_keeps_bonded_parts_together(tmp_path):
    mystran = os.environ.get("AIENG_MYSTRAN_CMD")
    if not mystran:
        pytest.skip("Set AIENG_MYSTRAN_CMD to a MYSTRAN executable")
    source = _glued(tmp_path)
    assert _gap(_calculix(tmp_path / "ccx", source.read_text()), _mystran(tmp_path, mystran, convert(source, "nastran")[1])) < 0.02


def test_a_bond_across_a_wide_gap_is_not_invented(tmp_path):
    record = convert(_glued(tmp_path, gap=5.0), "nastran")[2]
    assert len(record["not_read"]) == 1 and "do not touch" in record["not_read"][0]


def test_contact_and_couplings_that_cannot_be_carried_are_named(tmp_path):
    link = "*SURFACE INTERACTION, NAME=I\n*CONTACT PAIR, INTERACTION=I\nUNDER, OVER\n"
    assert "*CONTACT PAIR" in convert(_glued(tmp_path, link=link), "nastran")[2]["not_read"]


def test_equations_of_the_source_are_kept(tmp_path):
    """Two rows that share a node, one of them on a support: solvers refuse this unless it is sorted out first."""
    link = "*EQUATION\n2\n20001, 3, 1., 20002, 3, -1.\n2\n20002, 3, 2., 1, 3, -2.\n*TIE, NAME=GLUE\nUNDER, OVER\n"
    source = _glued(tmp_path, link=link)
    moved = _calculix(tmp_path / "a", convert(source, "calculix")[1])
    assert abs(moved[20001][2]) < 1e-12 and abs(moved[20002][2]) < 1e-12
    assert max(abs(v).max() for v in moved.values()) > 1e-4


def _ansys_glued(tmp_path: Path, behaviour: str) -> Path:
    """The two layers of ``_glued`` as Workbench writes them, with a contact pair between them."""
    low_nodes, low = _layer((6, 2, 2), 0, 6, 1, False)
    top_nodes, top = _layer((9, 3, 1), 6, 4, 20001, False)
    nodes = {**low_nodes, **top_nodes}
    row = lambda *values: "".join(f"{v:9d}" for v in values)  # noqa: E731
    lines = ["/units,MPA", "/prep7", "et,1,185", "keyo,1,2,2", f"nblock,3,,{len(nodes)}", "(1i9,3e20.9e3)"]
    lines += [f"{n:9d}" + "".join(f"{v:20.9E}" for v in p) for n, p in nodes.items()] + ["-1"]
    lines += [f"eblock,19,solid,,{len(low) + len(top)}", "(19i9)"]
    lines += [row(1, 1, 1, 1, 0, 0, 0, 0, 8, 0, e, *c) for e, (c, _) in enumerate([*low, *top], 1)] + ["-1"]
    lines += ["mp,ex,1,210000", "mp,nuxy,1,0.3", "*set,tid,3", "*set,cid,2", "et,tid,170", "et,cid,174",
              f"keyo,cid,12,{behaviour}", "keyo,cid,2,0"]
    contact = [c[:4] for c, _ in top]
    target = [c[4:8] for c, k in low if k == 1]
    lines += [f"eblock,10,,,{len(contact) + len(target)}", "(15i9)"]
    lines += [row(501 + i, 2, 2, 2, 0, *c) for i, c in enumerate(contact)]
    lines += [row(701 + i, 3, 2, 2, 0, *c) for i, c in enumerate(target)] + ["-1", "rmod,cid,6,0."]
    lines += ["/solu", "antype,0"] + [f"d,{n},all,0" for n, p in low_nodes.items() if p[0] == 0]
    lines += [f"f,{n},fz,-1" for n, p in top_nodes.items() if p[0] == 60] + ["solve"]
    path = tmp_path / "ds.dat"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_bonded_contact_from_ansys_moves_like_the_same_bond_from_abaqus(tmp_path):
    first, second = convert(_ansys_glued(tmp_path, "5"), "calculix"), convert(_glued(tmp_path), "calculix")
    assert first[2]["not_read"] == first[2]["warnings"] == []
    assert _gap(_calculix(tmp_path / "a", first[1]), _calculix(tmp_path / "b", second[1])) < 1e-6


def test_contact_from_ansys_that_can_open_is_named(tmp_path):
    assert convert(_ansys_glued(tmp_path, "0"), "abaqus")[2]["not_read"] == ["contact that can open or slide"]


_COUPLING = "*SURFACE,TYPE=NODE,NAME=S\nFACE,1.\n*COUPLING,CONSTRAINT NAME=C,REF NODE=7,SURFACE=S\n"
_SPRING = "et,2,14\nkeyopt,2,2,3\ntype,2\nreal,2\nr,2,200.\nen,4,6,8\nd,8,all"
_PILOT = ("et,2,174\net,3,170\nkeyo,3,2,1\nkeyo,3,4,111111\nkeyo,2,12,5\nkeyo,2,2,2\nkeyo,2,4,2\n"
          "eblock,10,,,1\n(15i9)\n" + "".join(f"{v:9d}" for v in (10, 2, 2, 2, 0, 4, 5, 6, 6))
          + "\n-1\ntype,3\nreal,2\ntshape,pilo\nen,11,7\ntshape")


def _connection(folder, suffix, card):
    """Three tetrahedra, held at the base. Node 7 is the centroid of the opposite face."""
    xyz = ("0,0,0", "3,0,0", "0,3,0", "0,0,3", "3,0,3", "0,3,3", "1,1,3", "0,3,6")
    cells = ((1, 2, 3, 4), (2, 5, 3, 4), (3, 5, 6, 4))
    if suffix == "bdf":
        rows = [*(f"GRID,{i},,{p}" for i, p in enumerate(xyz, 1)),
                *(f"CTETRA,{i},1," + ",".join(map(str, c)) for i, c in enumerate(cells, 1)),
                "PSOLID,1,1", "MAT1,1,1000.,,0.25", "SPC1,1,123,1,2,3", card, "FORCE,2,7,,12.,0.,0.,-1."]
    elif suffix == "inp":
        rows = ["*NODE", *(f"{i},{p}" for i, p in enumerate(xyz, 1)), "*ELEMENT,TYPE=C3D4,ELSET=M",
                *(f"{i}," + ",".join(map(str, c)) for i, c in enumerate(cells, 1)), "*MATERIAL,NAME=M", "*ELASTIC",
                "1000.,0.25", "*SOLID SECTION,ELSET=M,MATERIAL=M", "*NSET,NSET=FACE", "4,5,6", card,
                "*BOUNDARY", "1,1,3", "2,1,3", "3,1,3", "*STEP", "*STATIC", "*CLOAD", "7,3,-12.", "*END STEP"]
    else:
        rows = ["/prep7", "et,1,285", *(f"n,{i},{p}" for i, p in enumerate(xyz, 1)), "eblock,19,solid,,3", "(19i9)",
                *("".join(f"{v:9d}" for v in (1, 1, 1, 1, 0, 0, 0, 0, 4, 0, i, *c)) for i, c in enumerate(cells, 1)),
                "-1", "mp,ex,1,1000", "mp,nuxy,1,0.25", card, "d,1,all", "d,2,all", "d,3,all",
                "f,6,fz,-12" if "en,4,6,8" in card else "f,7,fz,-12", "solve"]
    path = folder / f"part.{suffix}"
    path.write_text("\n".join(rows) + "\n")
    return path


@pytest.mark.parametrize(("suffix", "card"), [
    ("bdf", "RBE2,10,7,123,4,5,6"), ("inp", _COUPLING + "*KINEMATIC\n1,3"),
    ("inp", "*RIGID BODY,REF NODE=7,PIN NSET=FACE"), ("cdb", _PILOT),
    ("cdb", "cerig,7,4,uxyz\ncerig,7,5,uxyz\ncerig,7,6,uxyz"),
])
def test_rigid_connection_keeps_pilot_and_face(tmp_path, suffix, card):
    _, text, record = convert(_connection(tmp_path, suffix, card), "calculix")
    assert "4, 5, 6\n*RIGID BODY, NSET=RIGID_7, REF NODE=7" in text
    assert "7, 3, -12" in text and {"check": "rigid bodies", "value": 1} in record["checks"]


@pytest.mark.parametrize(("suffix", "card"), [
    ("bdf", "RBE3,10,,7,123,1.,123,4,5\n+,6"), ("inp", _COUPLING + "*DISTRIBUTING\n1,3"),
    ("cdb", "*dim,cloud,array,3\ncloud(1)=4,5,6\nrbe3,7,all,cloud(1)"),
])
def test_distributed_connection_means_translation(tmp_path, suffix, card):
    name, text, _ = convert(_connection(tmp_path, suffix, card), "calculix")
    written = tmp_path / ("converted-" + name)
    written.write_text(text)
    back, _ = read_file(written)
    assert len(back.links) == 3 and "7, 3, -12" in text
    for i, row in enumerate(back.links):
        assert row == pytest.approx({(("", n), i): 1 if n == 7 else -1 / 3 for n in (4, 5, 6, 7)})


def test_grounded_connection_checks_stiffness(tmp_path, monkeypatch):
    source = _connection(tmp_path, "cdb", _SPRING)
    _, text, record = convert(source, "calculix")
    assert "SPRING1" in text and "4, 6\n*SPRING, ELSET=GROUND_4\n3\n2.000000000000E+02" in text
    assert {"check": "grounded springs", "value": 1} in record["checks"]
    monkeypatch.setattr(analysis_convert, "_inp", lambda *_: text.replace("2.000000000000E+02", "1."))
    with pytest.raises(AnalysisImportError, match="grounded springs"):
        convert(source, "calculix")


@pytest.mark.parametrize(("suffix", "card", "reason"), [
    ("cdb", _SPRING.replace("d,8,all", "d,8,ux"), "fixed"),
    ("cdb", _SPRING.replace("200.", "200.,0.2"), "COMBIN14"),
    ("cdb", "cerig,7,4,all", "CERIG"), ("cdb", "rbe3,7,all,unknown", "RBE3"),
    ("bdf", "RBE2,10,7,12,4,5,6", "123"), ("bdf", "RBE3,10,,7,123,1.,123,4,5\n+,3", "centroid"),
    ("inp", _COUPLING.replace("1.", "2.") + "*DISTRIBUTING", "unit weights"),
    ("inp", _COUPLING + "*KINEMATIC\n1,2", "all translations"),
    ("inp", "*RIGID BODY,REF NODE=7,ELSET=M", "PIN NSET"),
])
def test_unsupported_connection_is_refused(tmp_path, suffix, card, reason):
    source = _connection(tmp_path, suffix, card)
    result = analysis_convert.convert_file({"source_path": str(source), "target": "calculix"})
    assert result["code"] == "not_converted" and reason in result["message"]


def test_deformable_remote_connection_is_named(tmp_path):
    source = _connection(tmp_path, "cdb", _PILOT.replace("keyo,2,4,2", "keyo,2,4,1"))
    _, text, record = convert(source, "calculix")
    assert not text and any("remote pilot 7" in item for item in record["not_read"])


def _plate(tmp_path, count=4):
    path = tmp_path / "plate.inp"
    nodes = [(0, 0), (1, 0), (1, 1), (0, 1), (.5, 0), (1, .5), (.5, 1), (0, .5)]
    path.write_text("\n".join([
        "*NODE", *(f"{i}, {x}, {y}, 0" for i, (x, y) in enumerate(nodes[:count], 1)),
        f"*ELEMENT, TYPE=S{count}, ELSET=PLATE", "7, " + ", ".join(map(str, range(1, count + 1))),
        STEEL, "*SHELL SECTION, ELSET=PLATE, MATERIAL=STEEL, OFFSET=SPOS", ".2",
        "*BOUNDARY", "1, 1, 6", "*STEP", "*STATIC", "*DLOAD", "PLATE, P, -12",
        "*CLOAD", "2, 1, 45", "*END STEP", "",
    ]))
    return path


@pytest.mark.parametrize("count", [3, 4, 8])
def test_shell_normal_offset_and_restraints(tmp_path, count):
    name, data, _ = convert(_plate(tmp_path, count), "ansys")
    assert name.endswith(".cdb") and "SECOFFSET,TOP" in data and "SFE,7,1,PRES,1,-12.0" in data
    assert "D,1,ROTZ,0" in data and "F,2,FX,45.0" in data
    source = tmp_path / name
    source.write_text(data.replace("SFE,7,1,PRES,1,-12.0", "SFE,7,2,PRES,1,12.0"))
    _, inp, _ = convert(source, "calculix")
    assert f"TYPE=S{count}," in inp and "OFFSET=0.5\n0.2" in inp and "7, P, -12.0" in inp
    assert "7, " + ", ".join(map(str, range(1, count + 1))) in inp
    assert all(f"1, {i}, {i}" in inp for i in range(1, 7))
    if count == 8:
        with pytest.raises(AnalysisImportError, match="midside"):
            convert(source, "nastran")
        with pytest.raises(AnalysisImportError, match="S8R"):
            convert(source, "abaqus")
        return
    name, bdf, _ = convert(source, "nastran")
    assert ("CTRIA3*" if count == 3 else "CQUAD4*") in bdf
    assert "-1.000000000E-01" in bdf and "SPC1,1,6,1" in bdf
    source = tmp_path / name
    source.write_text(bdf)
    _, abaqus, _ = convert(source, "abaqus")
    assert "OFFSET=0.5\n0.2" in abaqus and "7, P, -12.0" in abaqus and "2, 1, 45.0" in abaqus


@pytest.mark.parametrize("old,new,issue", [
    ("TYPE=S4", "TYPE=S4R", "S4R"),
    ("*STEP", "*STEP, NLGEOM=YES", "NLGEOM"),
    ("*DLOAD", "*INCLUDE, INPUT=extra.inp\n*DLOAD", "INCLUDE"),
    ("PLATE, P,", "PLATE, P1,", "pressure"),
    ("1, 1, 6", "1, 1, 7", "DOFs"),
])
def test_unsupported_shell_is_not_dropped(tmp_path, old, new, issue):
    source = _plate(tmp_path)
    source.write_text(source.read_text().replace(old, new))
    result = analysis_convert.convert_file({"source_path": str(source), "target": "nastran"})
    assert result["code"] == "not_converted" and issue in result["message"]
    assert list(tmp_path.iterdir()) == [source]


def test_shell_requires_selected_load_set(tmp_path):
    name, data, _ = convert(_plate(tmp_path), "nastran")
    source = tmp_path / name
    source.write_text(data.replace("LOAD = 2", ""))
    with pytest.raises(AnalysisImportError, match="Select one shell LOAD"):
        convert(source, "calculix")


def test_shell_initial_empty_reset_and_material_order(tmp_path):
    source = _plate(tmp_path)
    data = source.read_text().replace(STEEL, "*MATERIAL, NAME=STEEL\n*DENSITY\n7.85E-9\n*ELASTIC\n210000., .3\n")
    data = data.replace("*STATIC", "*STATIC, SOLVER=PARDISO\n*CLOAD, OP=NEW")
    source.write_text(data)
    _, bdf, _ = convert(source, "nastran")
    assert "7.850000000E-09" in bdf and "FORCE*" in bdf
    source.write_text(data.replace("*END STEP", "*CLOAD, OP=NEW\n*END STEP"))
    with pytest.raises(AnalysisImportError, match="OP"):
        convert(source, "nastran")


_SHELL_CASES = """SOL 101
CEND
SPC = 8
SUBCASE 4
LABEL = TIP
LOAD = 1
SUBCASE 7
LABEL = PRESSURE
LOAD = 2
BEGIN BULK
GRID,1,,0.,0.,0.
GRID,2,,1.,0.,0.
GRID,3,,1.,1.,0.
CTRIA3,11,9,1,2,3
MAT1,5,1000.,400.,.25,.1
+,200.,200.,200.
PSHELL,9,5,.1,5,,5,,.3
SPC1,8,123456,1,2
FORCE,1,3,,3.,0.,0.,1.
PLOAD2,2,4.,11
ENDDATA
"""


def test_shell_case_and_exact_loss_consent(tmp_path):
    source = tmp_path / "cases.bdf"
    source.write_text(_SHELL_CASES)
    options = dict(source_path=str(source), target="calculix")
    tool = analysis_convert.convert_file
    for case in (None, 1):
        result = tool(dict(options, file_case=case))
        assert result["code"] == "choose_case"
        assert result["cases"] == [{"id": 4, "title": "TIP"}, {"id": 7, "title": "PRESSURE"}]
    losses = ["MAT1 5 stress allowables (ST, SC, SS)", "PSHELL 9 nonstructural mass per area (NSM=.3)"]
    for consent in (None, losses[:1], losses + ["extra"]):
        result = tool(dict(options, file_case=7, accept_not_read=consent))
        assert result["code"] == "not_read" and result["not_read"] == losses
    assert list(tmp_path.iterdir()) == [source]
    result = tool(dict(options, file_case=7, accept_not_read=losses))
    assert result["status"] == "completed" and result["file_case"] == 7
    output = Path(result["path"])
    data = (output / "cases.inp").read_text()
    assert "11, P, 4.0" in data and "*CLOAD" not in data and "2, 6, 6" in data
    assert all(loss in (output / "README.md").read_text(encoding="utf-8") for loss in losses)
    _, tip, _ = convert(source, "calculix", 4, losses)
    assert "*DLOAD" not in tip and "3, 3, 3.0" in tip


@pytest.mark.parametrize("old,new,issue", [
    ("SOL 101", "SOL 103", "SOL 103"),
    ("SOL 101", "", "explicit static"),
    ("ENDDATA", "GRAV,2,,1.,0.,0.,-1.\nENDDATA", "GRAV"),
    ("400.", "500.", "shear modulus"),
])
def test_shell_consent_cannot_remove_physics(tmp_path, old, new, issue):
    source = tmp_path / "cases.bdf"
    source.write_text(_SHELL_CASES)
    losses = convert(source, "calculix", 7)[2]["not_read"]
    source.write_text(_SHELL_CASES.replace(old, new))
    with pytest.raises(AnalysisImportError, match=issue):
        convert(source, "calculix", 7, losses)


def test_shell_thermal_properties_are_named_but_temperature_loads_refused(tmp_path):
    source = _plate(tmp_path)
    data = source.read_text().replace(STEEL, STEEL + "*EXPANSION\n1.e-5\n*CONDUCTIVITY\n14.\n")
    source.write_text(data)
    _, result, record = convert(source, "nastran")
    assert not result and record["not_read"] == ["*CONDUCTIVITY of material STEEL", "*EXPANSION of material STEEL"]
    source.write_text(data.replace("*STATIC", "*STATIC\n*TEMPERATURE\n1, 200"))
    with pytest.raises(AnalysisImportError, match="TEMPERATURE"):
        convert(source, "nastran", accept=record["not_read"])


_THIN = """*NODE
1, 0, 0, 0
2, 1, 0, 0
3, 1, 1, 0
4, 0, 1, 0
*ELEMENT, TYPE=S3, ELSET=P
7, 1, 2, 3
8, 1, 3, 4
*MATERIAL, NAME=M
*ELASTIC
200000, .3
*SHELL SECTION, ELSET=P, MATERIAL=M
.05
*BOUNDARY
1, 1, 6
2, 1, 6
*STEP
*STATIC
*DLOAD
7, P, -12
8, P, -12
*END STEP
"""


def _paired_response():
    return {"probe_node": 4, "applied": -12, "displacement_delta": -1,
            "s3": {"probe_displacement": -1, "reaction": 12},
            "s6": {"probe_displacement": -2, "reaction": 12}}


def test_shell_upgrade_requires_exact_approval_and_compares_shared_midpoints(tmp_path, monkeypatch, tool):
    source = tmp_path / "plate.inp"
    source.write_text(_THIN)
    options = dict(source_path=str(source), target="calculix")
    calls = []

    def compare(s3, s6, **kwargs):
        calls.append((s3, s6, kwargs))
        return _paired_response()

    monkeypatch.setattr("app.shell_compare.compare", compare)
    first = tool(**options)
    assert first["files"] == ["plate.inp", "README.md"] and not first["opened_in_target"]
    proposal = first["s6_proposal"]
    assert "fully clamped" in proposal["question"] and "4 vs 9 nodes" in proposal["question"]
    token = proposal["digest"]
    for changed in [dict(confirm_s6="yes"), dict(confirm_s6=token, file_case=1),
                    dict(confirm_s6=token, mesh_only=True), dict(confirm_s6=token, target="abaqus")]:
        assert tool(**(options | changed))["code"] == "not_converted"
    source.write_text("** new revision\n" + _THIN)
    assert tool(**options, confirm_s6=token)["code"] == "not_converted"
    assert not calls and list(tmp_path.glob("plate-for-*")) == [Path(first["path"])]
    source.write_text(_THIN)
    done = tool(**options, confirm_s6=token)
    assert done["opened_in_target"] and done["comparison"]["probe_node"] == 4
    folder = Path(done["path"])
    [(linear, quadratic, args)] = calls
    assert linear == (Path(first["path"]) / "plate.inp").read_text() == (folder / "plate.inp").read_text()
    assert quadratic == (folder / "plate-S6.inp").read_text()
    page = (folder / "README.md").read_text(encoding="utf-8")
    assert "original node 4" in page and "| S6 | -2 | 12 | -12 |" in page
    assert "7, 1, 2, 3, 5, 8, 6\n8, 1, 3, 4, 6, 9, 7" in quadratic
    assert "6, 0.5, 0.5, 0.0" in quadratic and "5, 6, 6" in quadratic
    assert args == dict(node_ids=[1, 2, 3, 4], normal=(0, 0, 1), clamped=[1, 2, 5],
                        applied=-12, held_s3=-6, held_s6=-2)


@pytest.mark.parametrize("old,new,issue", [
    (".05", ".051", "width"),
    ("*STATIC", "", "STATIC"),
    ("*STATIC", "*STATIC\n*STATIC", "STATIC"),
    ("*END STEP", "", "STATIC"),
    ("*STEP\n*STATIC", "*STATIC\n*STEP", "STATIC"),
    ("8, P, -12", "8, P, -11", "uniform"),
    ("*END STEP", "*CLOAD\n3, 3, 1\n*END STEP", "nodal"),
    ("MATERIAL=M", "MATERIAL=M, OFFSET=.1", "offset"),
    ("2, 1, 6", "3, 1, 6", "clamp"),
    ("1, 1, 6", "1, 1, 3", "clamp"),
    ("4, 0, 1, 0", "4, 0, 1, .1", "planar"),
    ("8, 1, 3, 4", "8, 1, 4, 3", "normals"),
    ("8, 1, 3, 4", "8, 1, 2, 4", "conforming"),
    ("8, ", "4097, ", "4096"),
])
def test_shell_no_unsafe_upgrade(tmp_path, old, new, issue):
    source = tmp_path / "plate.inp"
    source.write_text(_THIN.replace(old, new))
    _, linear, record = convert(source, "calculix")
    assert "TYPE=S3," in linear and "s6_proposal" not in record
    assert any("No S6" in note and issue in note for note in record["notes"])


@pytest.mark.parametrize("width", [2, 6])  # rounded onto a corner, or distinct but off-center
def test_shell_recenter_before_offering_s6(tmp_path, width):
    source = tmp_path / "plate.inp"
    for origin in (10**16, 0):
        nodes = [f"{i}, {origin + x}, {y}, 0" for i, (x, y) in enumerate(
            [(0, 0), (width, 0), (width, 1), (0, 1)], 1)]
        source.write_text("*NODE\n" + "\n".join(nodes) + "\n*ELEMENT" + _THIN.split("*ELEMENT")[1])
        _, linear, record = convert(source, "calculix")
        assert "TYPE=S3," in linear
        if origin:
            assert "s6_proposal" not in record and any("Recenter" in note for note in record["notes"])
        else:
            assert "s6_proposal" in record


def test_shell_quoted_sets_cannot_merge_supports(tmp_path):
    source = tmp_path / "plate.inp"
    sets = '*NSET,NSET="Fix"\n1,2\n*NSET,NSET="FIX"\n3\n*BOUNDARY\n"Fix",1,6'
    source.write_text(_THIN.replace("*BOUNDARY\n1, 1, 6\n2, 1, 6", sets))
    with pytest.raises(AnalysisImportError, match="unquoted"):
        convert(source, "calculix")


def test_shell_enddata_allows_comments_not_trailing_loads(tmp_path):
    source = tmp_path / "plate.bdf"
    data = analysis_convert._write_shell_bdf(analysis_convert._shell_inp(_THIN)) + "  $ comment\n\n"
    source.write_text(data)
    _, linear, record = convert(source, "calculix")
    assert "*CLOAD" not in linear and "s6_proposal" in record
    source.write_text(data.replace("SOL 101", ""))
    assert "s6_proposal" not in convert(source, "calculix")[2]
    source.write_text(data + "FORCE,2,4,,100.,0.,0.,1.\n")
    with pytest.raises(AnalysisImportError, match="ENDDATA"):
        convert(source, "calculix")


def test_shell_eblock_rejects_deactivated_elements(tmp_path):
    source = tmp_path / "plate.cdb"
    data = analysis_convert._write_shell_cdb(analysis_convert._shell_inp(_THIN))
    source.write_text(data)
    assert "s6_proposal" not in convert(source, "calculix")[2]
    lines = (data + "ANTYPE,STATIC\n").splitlines()
    source.write_text("\n".join(lines))
    assert "s6_proposal" in convert(source, "calculix")[2]
    row = lines.index("(19i10)") + 1
    lines[row] = lines[row][:50] + f"{1:10}" + lines[row][60:]
    source.write_text("\n".join(lines))
    with pytest.raises(AnalysisImportError, match="EBLOCK flags.*element 7"):
        convert(source, "calculix")


def test_shell_upgrade_failure_delivers_nothing(tmp_path, monkeypatch):
    source = tmp_path / "plate.inp"
    source.write_text(_THIN)
    options = dict(source_path=str(source), target="calculix")
    assert analysis_convert.convert_file(dict(options, mesh_only=True))["code"] == "not_converted"
    token = convert(source, "calculix")[2]["s6_proposal"]["digest"]

    def fail(*args, **kwargs):
        raise ValueError("solver unavailable")

    monkeypatch.setattr("app.shell_compare.compare", fail)
    result = analysis_convert.convert_file(dict(options, confirm_s6=token))
    assert result["code"] == "not_converted" and "solver unavailable" in result["message"]
    source.write_text('*ELEMENT, ELSET=P,\n TYPE="S6"\n1, 1, 2, 3, 4, 5, 6\n')
    result = analysis_convert.convert_file(options)
    assert result["code"] == "not_converted" and "S6" in result["message"]
    assert list(tmp_path.iterdir()) == [source]


def test_shell_upgrade_cleans_up_if_second_deck_cannot_be_written(tmp_path, monkeypatch):
    source = tmp_path / "plate.inp"
    source.write_text(_THIN)
    token = convert(source, "calculix")[2]["s6_proposal"]["digest"]
    write = Path.write_bytes

    def fail_second(path, data):
        if path.name == "plate-S6.inp":
            raise OSError("disk full")
        return write(path, data)

    monkeypatch.setattr("app.shell_compare.compare", lambda *a, **kw: _paired_response())
    monkeypatch.setattr(Path, "write_bytes", fail_second)
    result = analysis_convert.convert_file(dict(source_path=str(source), target="calculix", confirm_s6=token))
    assert result["code"] == "not_written" and "disk full" in result["message"]
    assert list(tmp_path.iterdir()) == [source]
