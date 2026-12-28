from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import Path

import pytest

from aieng.zip_copy import copy_member


class _Unseekable(io.RawIOBase):
    """Makes ``zipfile`` put the sizes after the data, as streamed archives do."""

    def __init__(self, target: io.BytesIO) -> None:
        self.target = target

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        return self.target.write(data)


def _fill(archive: zipfile.ZipFile) -> None:
    archive.writestr("results/", b"")
    archive.writestr("results/größe.txt", "wert " * 5000)
    archive.writestr("empty.txt", b"")
    archive.writestr("stored.bin", bytes(range(256)) * 20, zipfile.ZIP_STORED)
    with_extra = zipfile.ZipInfo("extra.txt", date_time=(2026, 1, 2, 3, 4, 6))
    with_extra.extra = b"\x99\x99\x04\x00abcd"
    with_extra.comment = b"note"
    with_extra.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(with_extra, b"payload " * 100)


@pytest.mark.parametrize("streamed", [False, True])
def test_copy_keeps_every_member_and_allows_later_writes(tmp_path: Path, streamed: bool) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(_Unseekable(buffer) if streamed else buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        _fill(archive)
    out = tmp_path / "out.zip"
    with zipfile.ZipFile(buffer) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr("before.txt", b"before")
        for info in source.infolist():
            copy_member(target, info, source)
        target.writestr("after.txt", b"after " * 1000)
        assert {n: source.read(n) for n in source.namelist()}["extra.txt"] == b"payload " * 100
    with zipfile.ZipFile(out, "a") as target:
        target.writestr("appended.txt", b"appended")

    with zipfile.ZipFile(buffer) as source, zipfile.ZipFile(out) as copied:
        assert copied.testzip() is None
        assert copied.namelist() == ["before.txt", *source.namelist(), "after.txt", "appended.txt"]
        for info in source.infolist():
            twin = copied.getinfo(info.filename)
            assert copied.read(twin) == source.read(info)
            assert (twin.date_time, twin.compress_type, twin.comment, twin.is_dir()) == (
                info.date_time, info.compress_type, info.comment, info.is_dir())


def test_damaged_member_is_still_detected_after_a_copy(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.txt", b"original")
    damaged = io.BytesIO(buffer.getvalue().replace(b"original", b"0riginal", 1))
    out = tmp_path / "out.zip"
    with zipfile.ZipFile(damaged) as source, zipfile.ZipFile(out, "w") as target:
        copy_member(target, source.infolist()[0], source)
    with zipfile.ZipFile(out) as copied, pytest.raises((zipfile.BadZipFile, zlib.error)):
        copied.read("a.txt")


def test_truncated_source_is_refused(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", b"original")
    with zipfile.ZipFile(buffer) as source, zipfile.ZipFile(tmp_path / "out.zip", "w") as target:
        info = source.infolist()[0]
        info.compress_size = 10_000
        with pytest.raises(zipfile.BadZipFile):
            copy_member(target, info, source)
        assert target.namelist() == []
