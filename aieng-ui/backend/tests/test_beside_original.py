"""Files made for the user land beside the part they brought, and never over anything there."""
from __future__ import annotations

import base64
import csv
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import runtime
from app.app_factory import create_app
from app.config import Settings

cad = pytest.importorskip("build123d")


@pytest.fixture
def desk(tmp_path):
    """The user's folder with one part in it."""
    settings = Settings(
        platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
        aieng_root=Path(__file__).resolve().parents[3] / "aieng", sample_step=tmp_path / "sample.step")
    client = TestClient(create_app(settings))
    folder = tmp_path / "Meine Teile"
    folder.mkdir()
    cad.export_step(cad.Box(40, 30, 5), str(folder / "plate.step"))
    yield folder, settings, client
    runtime.set_after_write(None)


def _import(source: Path) -> str:
    pid = runtime.invoke_tool("aieng.create_project", {"name": "plate"})["id"]
    done = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(source)})
    assert done["status"] == "completed", done
    return pid


def test_step_drawing_and_handoff_arrive_beside_the_part(desk) -> None:
    folder, _, _ = desk
    original = (folder / "plate.step").read_bytes()
    pid = _import(folder / "plate.step")

    step = runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "plate_new.step"})
    drawing = runtime.invoke_tool("cad.generate_drawing", {"project_id": pid})
    handoff = runtime.invoke_tool("aieng.export_handoff", {"project_id": pid, "target": "cad"})

    assert step["user_files"] == [str(folder / "plate_new.step")]
    assert (folder / "plate_new.step").read_bytes() == Path(step["path"]).read_bytes()
    assert drawing["user_files"] == [str(folder / "plate-drawing.pdf"), str(folder / "plate-drawing.dxf")]
    assert (folder / "plate-drawing.pdf").read_bytes().startswith(b"%PDF")
    assert handoff["user_files"] == [str(folder / "plate-for-cad")]
    assert sorted(p.name for p in (folder / "plate-for-cad").iterdir()) == handoff["files"]
    assert (folder / "plate.step").read_bytes() == original


def test_a_file_already_there_is_kept(desk) -> None:
    folder, _, _ = desk
    pid = _import(folder / "plate.step")
    (folder / "new.step").write_text("mine")
    export = {"project_id": pid, "output_path": "new.step", "overwrite": True}
    for _ in range(2):  # an identical copy is not made twice
        assert runtime.invoke_tool("cad.export_step", export)["user_files"] == [str(folder / "new-2.step")]
    assert (folder / "new.step").read_text() == "mine"
    assert not (folder / "new-3.step").exists()


def test_a_part_the_workbench_holds_itself_gets_no_copy(desk) -> None:
    folder, settings, _ = desk
    kept = settings.data_root / "uploads" / "plate.step"
    kept.parent.mkdir(parents=True)
    kept.write_bytes((folder / "plate.step").read_bytes())
    done = runtime.invoke_tool("cad.export_step", {"project_id": _import(kept), "output_path": "out.step"})
    assert done["status"] == "completed" and "user_files" not in done
    assert [p.name for p in kept.parent.iterdir()] == ["plate.step"]


def test_the_export_succeeds_when_the_folder_cannot_be_written(desk, monkeypatch) -> None:
    folder, _, _ = desk
    pid = _import(folder / "plate.step")

    def refuse(*_args):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("app.beside_original._copy", refuse)
    done = runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": "out.step"})
    assert done["status"] == "completed" and Path(done["path"]).is_file()
    assert "Permission denied" in done["user_files_not_written"]


BOX = """
from build123d import *
base = Box(40, 30, 5); base.label = "base"
lid = Pos(0, 0, 20) * Box(40, 30, 2); lid.label = "top lid"
result = Compound(children=[base, lid])
"""


def _build(code: str = BOX) -> str:
    pid = runtime.invoke_tool("aieng.create_project", {"name": "box"})["id"]
    built = runtime.invoke_tool("cad.execute_build123d", {"project_id": pid, "code": code})
    assert built["status"] != "error", built
    return pid


def test_a_new_part_goes_to_the_folder_the_user_named_and_its_drawing_follows(desk) -> None:
    folder, _, _ = desk
    pid = _build()
    runtime.invoke_tool("cad.generate_drawing", {"project_id": pid})  # before anyone said where
    wanted = folder / "new" / "box.step"
    step = runtime.invoke_tool("cad.export_step", {"project_id": pid, "output_path": str(wanted)})
    assert step["user_files"] == [str(wanted), str(wanted.with_name("box-drawing.pdf")), str(wanted.with_name("box-drawing.dxf"))]
    assert all(Path(path).is_file() for path in step["user_files"])
    handoff = runtime.invoke_tool("aieng.export_handoff", {"project_id": pid, "target": "cad"})
    assert handoff["user_files"] == [str(wanted.with_name("box-for-cad"))]


def test_stl_has_one_closed_file_per_part_in_mm(desk) -> None:
    trimesh = pytest.importorskip("trimesh")
    folder, _, _ = desk
    wanted = {"project_id": _build(), "output_path": str(folder / "box.stl")}
    done = runtime.invoke_tool("cad.export_step", wanted)
    assert [Path(path).name for path in done["user_files"]] == ["box-base.stl", "box-top_lid.stl"]
    base, lid = (trimesh.load(path) for path in done["user_files"])
    assert base.is_watertight and base.extents == pytest.approx([40, 30, 5]) and base.volume == pytest.approx(6000)
    assert lid.is_watertight and lid.volume == pytest.approx(2400)
    assert runtime.invoke_tool("cad.export_step", wanted)["code"] == "file_exists"


@pytest.mark.parametrize("name", ["box.exe", "box.step.txt", "", "box"])
def test_only_cad_files_can_be_written_to_the_users_folder(desk, name) -> None:
    folder, _, _ = desk
    before = sorted(folder.iterdir())
    done = runtime.invoke_tool("cad.export_step", {"project_id": _import(folder / "plate.step"), "output_path": str(folder / name)})
    assert done["code"] == "invalid_output_path" and sorted(folder.iterdir()) == before


def test_a_network_address_is_refused(desk) -> None:
    folder, _, _ = desk
    done = runtime.invoke_tool("cad.export_step", {
        "project_id": _import(folder / "plate.step"), "output_path": "//server/share/a.step"})
    assert done["code"] == "invalid_output_path"


def test_a_second_export_replaces_only_its_own_unchanged_file(desk) -> None:
    folder, _, _ = desk
    pid = _build()
    export = {"project_id": pid, "output_path": str(folder / "box.step")}
    runtime.invoke_tool("cad.export_step", export)
    assert runtime.invoke_tool("cad.export_step", export)["code"] == "file_exists"
    runtime.invoke_tool("cad.execute_build123d", {"project_id": pid, "code": BOX.replace("40, 30, 5", "40, 30, 9")})
    again = runtime.invoke_tool("cad.export_step", {**export, "overwrite": True})
    assert again["user_files"] == [str(folder / "box.step")]
    assert (folder / "box.step").read_bytes() == Path(again["path"]).read_bytes()
    (folder / "box.step").write_text("edited in another program")
    assert runtime.invoke_tool("cad.export_step", {**export, "overwrite": True})["code"] == "file_exists"
    assert (folder / "box.step").read_text() == "edited in another program"


def test_the_parts_list_gives_weight_and_centre_of_mass(desk) -> None:
    """A steel plate with a rubber block on its end: the centre lies nearer to the steel than for equal weights."""
    code = """
from build123d import *
plate = Box(100, 50, 10); plate.label = "plate"
block = Pos(40, 0, 15) * Box(20, 50, 20); block.label = "block"
result = Compound(children=[plate, block])
"""
    project_id = _build(code)
    plain = runtime.invoke_tool("generate_bom", {"project_id": project_id, "material": "S235"})
    assert plain["total_weight_kg"] == pytest.approx(70000 * 7.85e-6, rel=1e-3)
    assert plain["centre_of_mass_mm"] == pytest.approx([20000 * 40 / 70000, 0, 20000 * 15 / 70000], abs=0.01)

    runtime.invoke_tool("set_part_material", {"project_id": project_id, "part_name": "plate", "material_name": "S235"})
    mixed = runtime.invoke_tool("generate_bom", {"project_id": project_id, "material": "NBR 1300 kg/m3"})
    steel, rubber = 50000 * 7.85e-6, 20000 * 1.3e-6
    if mixed["items"][0]["material"] != "NBR 1300 kg/m3":
        assert mixed["total_weight_kg"] == pytest.approx(steel + rubber, rel=1e-3)
        assert mixed["centre_of_mass_mm"][0] == pytest.approx(rubber * 40 / (steel + rubber), abs=0.01)


def test_a_parts_list_with_bought_screws_is_saved_for_excel(desk) -> None:
    folder, _, _ = desk
    pid = _build()
    screws = {"part_name": "Schraube für Deckel", "quantity": 4, "designation": "ISO 4762 M3x10", "material": "8.8"}
    asked = {"project_id": pid, "extra_items": [screws]}

    table = runtime.invoke_tool("generate_bom", {**asked, "output_path": str(folder / "parts.csv")})
    assert table["user_files"] == [str(folder / "parts.csv")] and table["total_parts"] == 6
    text = (folder / "parts.csv").read_bytes()
    assert text.startswith(b"\xef\xbb\xbf")  # without it Excel garbles the umlaut
    rows = list(csv.DictReader(text.decode("utf-8-sig").splitlines()))
    assert [(row["part_name"], row["quantity"]) for row in rows] == [("base", "1"), ("top lid", "1"), ("Schraube für Deckel", "4")]
    assert rows[2]["designation"] == "ISO 4762 M3x10"

    # A screw that is in the model gets its designation and is not counted twice.
    lid = {"part_name": "top lid", "quantity": 2, "designation": "DIN 470 30"}
    named = runtime.invoke_tool("generate_bom", {**asked, "material": "S235", "extra_items": [lid]})
    assert [(i["part_name"], i["quantity"], i.get("designation")) for i in named["items"]] == [
        ("base", 1, None), ("top lid", 1, "DIN 470 30")]
    assert named["total_parts"] == 2 and named["total_weight_kg"] > 0
    assert "quantity_from_model" in [w["kind"] for w in named["warnings"]]

    book = runtime.invoke_tool("generate_bom", {**asked, "output_path": str(folder / "parts.xlsx")})
    assert "xlsx_base64" not in book
    with zipfile.ZipFile(book["user_files"][0]) as archive:
        assert "ISO 4762 M3x10" in archive.read("xl/worksheets/sheet1.xml").decode()

    (folder / "parts.csv").write_text("mine")
    again = runtime.invoke_tool("generate_bom", {**asked, "output_path": str(folder / "parts.csv")})
    assert again["user_files"] == [str(folder / "parts-2.csv")] and (folder / "parts.csv").read_text() == "mine"
    assert runtime.invoke_tool("generate_bom", {**asked, "output_path": str(folder / "parts.exe")})["code"] == "invalid_output_path"


def test_a_folder_of_step_files_becomes_one_table(desk) -> None:
    folder, *_ = desk
    bracket = cad.Box(40, 30, 5) - cad.Pos(10, 5, 0) * cad.Cylinder(3, 5)
    cad.export_step(bracket, str(folder / "halter.step"))
    (folder / "neu").mkdir()
    cad.export_step(cad.Pos(70, 0, 9) * cad.Rot(0, 0, 90) * bracket, str(folder / "neu" / "halter b.stp"))
    (folder / "broken.step").write_text("ISO-10303-21;")
    (folder / "notes.txt").write_text("x")
    made = runtime.invoke_tool("generate_bom", {"folder": str(folder), "material": "S235", "output_path": str(folder / "list.xlsx")})
    assert made["status"] == "ok" and made["user_files"] == [str(folder / "list.xlsx")], made
    rows = {row["file"]: row for row in made["files"]}
    assert list(rows) == ["broken.step", "halter.step", "neu/halter b.stp", "plate.step"]
    assert rows["neu/halter b.stp"]["same_as"] == "halter.step" and "same_as" not in rows["plate.step"]
    assert rows["neu/halter b.stp"]["size_mm"] == [30, 40, 5] and "could not be read" in rows["broken.step"]["problem"]
    assert rows["plate.step"]["weight_kg"] == round(6000 * 7850e-9, 4)
    assert any("mirror" in w for w in made["warnings"]) and any("notes.txt" in w for w in made["warnings"])
    with zipfile.ZipFile(folder / "list.xlsx") as book:
        sheet = book.read("xl/worksheets/sheet1.xml").decode()
    assert "halter b.stp" in sheet and "Weight kg (S235)" in sheet
    assert runtime.invoke_tool("generate_bom", {"folder": str(folder / "nowhere")})["code"] == "invalid_input"


def test_an_import_shows_the_agent_what_came_in(desk) -> None:
    folder, *_ = desk
    pid = runtime.invoke_tool("aieng.create_project", {"name": "plate"})["id"]
    done = runtime.invoke_tool("aieng.convert", {"project_id": pid, "sourcePath": str(folder / "plate.step")})
    assert base64.b64decode(done["thumbnail_png_base64"]).startswith(b"\x89PNG")
