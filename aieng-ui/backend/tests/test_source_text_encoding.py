"""Messages reach users as written: no UTF-8 text that was once decoded as cp1252."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_APP = Path(__file__).resolve().parents[1] / "app"


def _garbled(text: str) -> list[str]:
    found = []
    for run in re.findall(r"[^\x00-\x7f]+", text):
        try:
            run.encode("cp1252").decode("utf-8")
        except UnicodeError:
            continue
        found.append(run)
    return found


@pytest.mark.parametrize("symbol", ["\u2014", "\u00b1", "\u2026"])
def test_the_check_tells_a_garbled_symbol_from_a_correct_one(symbol: str) -> None:
    assert _garbled(symbol) == []
    assert _garbled(symbol.encode("utf-8").decode("cp1252"))


def test_backend_source_has_no_garbled_symbols() -> None:
    bad = {str(p.relative_to(_APP)): runs for p in _APP.rglob("*.py")
           if (runs := _garbled(p.read_text(encoding="utf-8")))}
    assert bad == {}
