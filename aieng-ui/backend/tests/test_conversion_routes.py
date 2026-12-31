"""One file in, one download out, over HTTP and without a project."""
from __future__ import annotations

import io
import json
import os
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import cad_convert
from app.app_factory import create_app
from app.config import Settings

DECK = """*NODE
1, 0,0,0
2, 1,0,0
3, 0,1,0
4, 0,0,1
*ELEMENT, TYPE=C3D4, ELSET=ALL
1, 1,2,3,4
*MATERIAL, NAME=STEEL
*ELASTIC
210000., 0.3
*SOLID SECTION, ELSET=ALL, MATERIAL=STEEL
*BOUNDARY
1, 1, 3
2, 2, 3
3, 3, 3
"""
STEP = "*STEP\n*STATIC\n*CLOAD\n4, 3, {}\n{}*END STEP\n"


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(Settings(platform_root=tmp_path / "platform", workspace_root=tmp_path, data_root=tmp_path / "data",
                                          aieng_root=tmp_path / "missing", sample_step=tmp_path / "missing.step")))


def _send(client, name: str, text: str, target: str, **fields) -> dict:
    said = client.post("/api/conversions", files={"file": (name, text.encode())}, data={"target": target, **fields})
    assert said.status_code == 200, said.text
    return said.json()


def test_the_result_is_downloaded_under_the_name_of_the_file(client, tmp_path):
    said = _send(client, "../Träger 支架.inp", DECK + STEP.format(5, ""), "nastran")
    assert said["status"] == "completed" and "path" not in said
    got = client.get(f"/api/conversions/{said['download']}.zip")
    assert "Tr%C3%A4ger%20%E6%94%AF%E6%9E%B6-for-nastran.zip" in got.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
        assert sorted(archive.namelist()) == sorted(said["files"])
        assert "CTETRA" in archive.read(next(n for n in said["files"] if n.endswith(".bdf"))).decode()
    assert not list(tmp_path.glob("data/projects/*"))


def test_content_that_is_left_out_and_load_cases_are_the_users_choice(client):
    text = DECK + STEP.format(5, "*TEMPERATURE\n4, 20.\n") + STEP.format(7, "")
    ask = _send(client, "a.inp", text, "abaqus")
    assert ask["code"] == "choose_case" and [c["id"] for c in ask["cases"]] == [1, 2]
    ask = _send(client, "a.inp", text, "abaqus", file_case=1)
    assert ask["code"] == "not_read" and ask["not_read"] and "download" not in ask
    done = _send(client, "a.inp", text, "abaqus", file_case=1, accept_not_read=json.dumps(ask["not_read"]))
    assert done["status"] == "completed" and done["not_read"] == ask["not_read"]


def test_old_results_go_and_other_files_cannot_be_fetched(client, tmp_path):
    first = _send(client, "a.inp", DECK + STEP.format(5, ""), "ansys")["download"]
    stored = tmp_path / "data" / "conversions" / f"{first}.zip"
    os.utime(stored, (time.time() - 90000,) * 2)
    second = _send(client, "a.inp", DECK + STEP.format(5, ""), "ansys")["download"]
    assert client.get(f"/api/conversions/{first}.zip").status_code == 404
    assert client.get(f"/api/conversions/{second}.zip").status_code == 200
    assert client.get("/api/conversions/..%5C..%5Csecret.zip").status_code == 404


def test_a_missing_reader_says_where_to_get_it(client, monkeypatch):
    monkeypatch.delenv("AIENG_CADMPEG_CMD", raising=False)
    monkeypatch.setattr(cad_convert.shutil, "which", lambda _: None)
    monkeypatch.setattr(cad_convert, "_programs", lambda: Path("nowhere"))
    said = _send(client, "part.sldprt", "x", "step")
    assert said["code"] == "cadmpeg_missing" and said["version"] in said["url"] and said["folder"] == "nowhere"


@pytest.mark.parametrize("name", ["", "..", "notes.txt"])
def test_a_file_of_another_kind_is_refused(client, name):
    said = client.post("/api/conversions", files={"file": (name or " ", b"x")}, data={"target": "abaqus"}).json()
    assert said["code"] == "not_converted"


def test_the_step_file_can_be_opened_without_the_archive(client, monkeypatch):
    from app import analysis_convert

    record = {"target": "step", "part": {"size_mm": [1, 1, 1], "volume_mm3": 1, "solids": 1, "faces": 6}, "checks": [], "warnings": [],
              "source": {"name": "a", "program": "NX or Creo"}, "neighbours": {"touching": 0, "gaps": 0, "overlaps": 0}, "not_carried": []}
    monkeypatch.setattr(analysis_convert, "to_step", lambda source: (b"ISO-10303-21;", record))
    made = _send(client, "gear.prt.3", "x", "step")["download"]
    assert client.get(f"/api/conversions/{made}/model.step").content == b"ISO-10303-21;"
    other = _send(client, "a.inp", DECK + STEP.format(5, ""), "ansys")["download"]
    assert client.get(f"/api/conversions/{other}/model.step").status_code == 404
