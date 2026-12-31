"""Files made for the user land beside the part they brought, and never over anything there."""
from __future__ import annotations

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
