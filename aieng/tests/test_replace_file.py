from __future__ import annotations

import os
import threading
import time
import zipfile
from pathlib import Path

import pytest

from aieng import replace_file as module
from aieng.replace_file import replace_file


def _package(path: Path, text: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a.txt", text)
    return path


def test_waits_for_a_reader_that_still_has_the_old_file_open(tmp_path: Path) -> None:
    target = _package(tmp_path / "p.aieng", "old")
    staged = _package(tmp_path / "staged", "new")
    seen: list[bytes] = []
    opened = threading.Event()

    def read() -> None:
        with zipfile.ZipFile(target) as archive:
            opened.set()
            time.sleep(0.3)
            seen.append(archive.read("a.txt"))

    reader = threading.Thread(target=read)
    reader.start()
    assert opened.wait(5)
    replace_file(staged, target)
    reader.join()

    assert seen == [b"old"]
    with zipfile.ZipFile(target) as archive:
        assert archive.read("a.txt") == b"new"
    assert not staged.exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to replace an open file")
def test_lasting_refusal_is_raised_and_keeps_both_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(module, "_WAIT_SECONDS", 0.05)
    target = _package(tmp_path / "p.aieng", "old")
    staged = _package(tmp_path / "staged", "new")
    with zipfile.ZipFile(target) as archive:
        with pytest.raises(PermissionError):
            replace_file(staged, target)
        assert archive.read("a.txt") == b"old"
    assert staged.exists()
