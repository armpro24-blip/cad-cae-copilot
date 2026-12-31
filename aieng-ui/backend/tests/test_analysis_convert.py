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
    """MYSTRAN shares no code with CalculiX. Element formulations differ, so a small gap remains."""
    mystran = os.environ.get("AIENG_MYSTRAN_CMD")
    if not mystran:
        pytest.skip("Set AIENG_MYSTRAN_CMD to a MYSTRAN executable")
    source = _source(tmp_path, kind, LOADS[load])
    (tmp_path / "a.bdf").write_text(convert(source, "nastran")[1].replace("(PLOT)", "(PRINT)"))
    subprocess.run([mystran, "a.bdf"], cwd=tmp_path, capture_output=True, timeout=120)
    text = (tmp_path / "a.F06").read_text(errors="replace")
    table = text.split("D I S P L A C E M E N T S", 1)[1].split("S P C   F O R C E S", 1)[0]
    found = {int(row[1]): np.array([float(v) for v in row[2].split()[:3]])
             for row in re.finditer(r"^\s+(\d+)\s+0((?:\s+\S+){6})\s*$", table, re.M)}
    assert _gap(_calculix(tmp_path / "ccx", source.read_text()), found) < 0.02


def test_frequencies_are_asked_for_again(tmp_path):
    source = _source(tmp_path, step="*FREQUENCY\n4\n")
    for target in ("abaqus", "nastran"):
        name, text, record = convert(source, target)
        there = tmp_path / f"there{Path(name).suffix}"
        there.write_text(text)
        assert read_file(there)[0].modes == 4
        assert {"check": "frequencies asked for", "value": 4} in record["checks"]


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
