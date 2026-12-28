"""Reuse a parsed mesh or result file within one analysis.

Each step of an analysis checks its own input, so the same text is parsed again
and again. Inside ``reuse_parsed_files`` an identical text is parsed once. The
key is the whole text, so a changed file is always parsed anew.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, TypeVar

T = TypeVar("T")

_kept: ContextVar[dict[Callable[[str], Any], Callable[[str], Any]] | None] = ContextVar(
    "kept_parsed_files", default=None)


@contextmanager
def reuse_parsed_files() -> Iterator[None]:
    """Keep the last two texts of each parser, this run and the one before, until exit."""
    token = _kept.set({})
    try:
        yield
    finally:
        _kept.reset(token)


def parse_once(parse: Callable[[str], T], text: str) -> T:
    """``parse(text)``. The caller must copy what it hands out to be changed."""
    kept = _kept.get()
    if kept is None:
        return parse(text)
    if parse not in kept:
        kept[parse] = lru_cache(maxsize=2)(parse)
    return kept[parse](text)
