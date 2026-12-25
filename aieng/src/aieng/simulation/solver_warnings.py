"""Bounded CalculiX diagnostics for new and archived solves."""

import re
import zipfile
import zlib
from collections.abc import Iterator


def _messages(stream: str) -> Iterator[str]:
    message = ""
    blanks = 0
    for line in stream.replace("\r\r\n", "\n").splitlines():
        content = line.lstrip()
        indent = len(line) - len(content)
        if not content and not blanks:
            # Some builds double-space even within a diagnostic.
            blanks = 1
            continue
        blanks = 0
        if re.match(r"\*WARNING\b", content, re.IGNORECASE):
            if message:
                yield message
            message = content.rstrip()
            header_indent = indent
        elif message and content and indent > header_indent and not content.upper().startswith("*ERROR"):
            message += " " + content.rstrip()
        elif message:
            yield message
            message = ""
        if len(message) > 512:
            yield message[:509] + "..."
            message = ""
    if message:
        yield message


def calculix_warnings(*streams: str) -> list[str]:
    """Return distinct marked warnings with their indented continuation lines."""
    messages = []
    for stream in streams:
        for message in _messages(stream):
            if message in messages:
                continue
            if len(messages) == 20:
                return messages + ["Additional CalculiX warnings omitted; see solver_log.txt."]
            messages.append(message)
    return messages


def run_warnings(package: zipfile.ZipFile, log_name: str, recorded: object) -> list:
    """Supplement recorded warnings from the optional sibling log only."""
    warnings = list(recorded) if isinstance(recorded, list) else []
    try:
        info = package.getinfo(log_name)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            return warnings
        with package.open(info) as log:
            data = log.read(256 * 1024)
    except (KeyError, OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error):
        return warnings
    messages = calculix_warnings(data.decode(errors="replace"))
    if info.file_size > len(data):
        messages.append("Partial warning scan: inspect the full solver_log.txt.")
    for message in messages:
        if message not in warnings:
            warnings.append(message)
    return warnings
