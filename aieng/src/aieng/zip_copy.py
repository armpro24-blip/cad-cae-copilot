"""Carry unchanged members from one ZIP to another without recompressing them.

A solved package holds tens of megabytes of mesh and results. ``zipfile`` has no
raw copy, so every small write used to inflate and deflate all of it.
"""
from __future__ import annotations

import copy
import struct
import zipfile

# For writes that add a mesh, deck or result file. On a 29 MB package this took a
# third of the default level's time and made the package 6 % larger.
FAST_LEVEL = 4

_LOCAL_HEADER = 30
_SIZES_FOLLOW_DATA = 0x08


def read_raw(source: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """The member's bytes as stored. Its CRC is still checked when it is next read."""
    stream = source.fp
    if stream is None:
        raise ValueError("source archive is closed")
    stream.seek(info.header_offset)
    header = stream.read(_LOCAL_HEADER)
    if len(header) != _LOCAL_HEADER or header[:4] != b"PK\x03\x04":
        raise zipfile.BadZipFile(f"Bad local header for {info.filename!r}")
    name_length, extra_length = struct.unpack("<HH", header[26:30])
    stream.seek(name_length + extra_length, 1)
    raw = stream.read(info.compress_size)
    if len(raw) != info.compress_size:
        raise zipfile.BadZipFile(f"Truncated member {info.filename!r}")
    return raw


def write_raw(target: zipfile.ZipFile, info: zipfile.ZipInfo, raw: bytes) -> None:
    """Add a member from ``read_raw``; ``info`` is the source's and stays unchanged."""
    info = copy.copy(info)
    info.flag_bits &= ~_SIZES_FOLLOW_DATA  # The sizes are known, so they go in the header.
    with target._lock:
        target.fp.seek(target.start_dir)
        info.header_offset = target.fp.tell()
        target._writecheck(info)
        target._didModify = True
        target.fp.write(info.FileHeader())
        target.fp.write(raw)
        target.filelist.append(info)
        target.NameToInfo[info.filename] = info
        target.start_dir = target.fp.tell()


def copy_member(target: zipfile.ZipFile, info: zipfile.ZipInfo, source: zipfile.ZipFile) -> None:
    write_raw(target, info, read_raw(source, info))
