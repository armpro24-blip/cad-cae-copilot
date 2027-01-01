"""Formulas of a table written as text: ``=[Price]*[@Qty]`` becomes ``=C4*D9`` with its value.

Whoever writes the table does not know the cells, so a formula names them: ``[row]`` is the first number of that row,
``[row][column]`` one cell, ``[@column]`` the cell of its own row, and ``[column]`` the numbers above it, for SUM.
Only arithmetic and the functions below are taken. Anything else that starts with an equals sign stays text.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .xlsx_file import Formula, column


class FormulaError(ValueError):
    """A formula that names nothing, names a text, or refers to itself."""


def _numbers(values: tuple) -> list[float]:
    flat = [v for value in values for v in (value if isinstance(value, list) else [value])]
    return [v for v in flat if isinstance(v, (int, float))]


def _rounded(way):
    def run(value: float, digits: float = 0.0) -> float:
        scale = 10.0 ** digits
        return math.copysign(way(round(abs(value) * scale, 9)) / scale, value)
    return run


FUNCTIONS = {
    "SUM": lambda *v: math.fsum(_numbers(v)), "MIN": lambda *v: min(_numbers(v)), "MAX": lambda *v: max(_numbers(v)),
    "AVERAGE": lambda *v: math.fsum(_numbers(v)) / len(_numbers(v)), "COUNT": lambda *v: float(len(_numbers(v))),
    "ROUND": _rounded(lambda x: math.floor(x + 0.5)), "ROUNDUP": _rounded(math.ceil), "ROUNDDOWN": _rounded(math.floor),
    "CEILING": lambda value, step: math.ceil(round(value / step, 9)) * step, "SQRT": math.sqrt, "ABS": abs, "PI": lambda: math.pi,
    "SIN": math.sin, "COS": math.cos, "TAN": math.tan, "RADIANS": math.radians,
    "IF": lambda test, yes, no: yes if test else no, "AND": lambda *v: all(v), "OR": lambda *v: any(v),
}
_TOKEN = re.compile(
    r'\s*(?:(?P<text>"[^"]*")|(?P<names>\[[^\[\]]+\](?:\[[^\[\]]+\])?)|(?P<cells>\$?[A-Z]{1,2}\$?\d+(?::\$?[A-Z]{1,2}\$?\d+)?)(?![\w(])'
    r'|(?P<function>[A-Za-z]+)(?=\()|(?P<number>\d+(?:\.\d+)?)|(?P<sign><>|<=|>=|[-+*/^(),;<>=%]))')


def _plain(text: Any) -> str:
    return " ".join(str(text).split()).casefold()


class _Sheet:
    def __init__(self, rows: list[list[Any]], tables: list[tuple[int, int]]) -> None:
        self.rows, self.tables, self.busy = rows, tables, set()
        self.code: dict[tuple[int, int], str] = {}
        self.values: dict[tuple[int, int], Any] = {}

    def table(self, row: int) -> tuple[int, int] | None:
        return next((t for t in self.tables if t[0] < row <= t[1]), None)

    def heads(self, row: int) -> list[str]:
        table = self.table(row)
        return [_plain(head) for head in self.rows[table[0] - 1]] if table else []

    def is_number(self, at: tuple[int, int]) -> bool:
        value = self.rows[at[0] - 1][at[1] - 1]
        return at in self.code or isinstance(value, (int, float))

    def labelled(self, name: str, own: int) -> list[int]:
        """Rows with this text, those of the same table first."""
        found = [r for first, last in self.tables for r in range(first + 1, last + 1) if r != own
                 and any(isinstance(cell, str) and (r, c) not in self.code and _plain(cell) == name for c, cell in enumerate(self.rows[r - 1], 1))]
        near = [r for r in found if self.table(r) == self.table(own)]
        return near or found

    def refer(self, names: list[str], own: tuple[int, int]) -> str:
        """The cell or cells that the names mean, as Excel writes them."""
        shown, first = "".join(f"[{n}]" for n in names), _plain(names[0])
        heads = self.heads(own[0])
        if first.startswith("@"):
            if (head := first[1:].strip()) in heads:
                return f"{column(heads.index(head) + 1)}{own[0]}"
            raise FormulaError(f"{shown}: this table has no column of that name. It has: {', '.join(self.rows[self.table(own[0])[0] - 1])}.")
        rows = self.labelled(first, own[0])
        if len(rows) > 1:
            raise FormulaError(f"{shown}: {len(rows)} rows have that name. Name the rows differently.")
        if rows and len(names) == 2:
            there = self.heads(rows[0])
            if _plain(names[1]) in there:
                return f"{column(there.index(_plain(names[1])) + 1)}{rows[0]}"
            raise FormulaError(f"{shown}: that row has no such column. It has: {', '.join(self.rows[self.table(rows[0])[0] - 1])}.")
        if rows:
            row, cells = rows[0], self.rows[rows[0] - 1]
            label = next(c for c, cell in enumerate(cells, 1) if isinstance(cell, str) and _plain(cell) == first)
            if at := next((c for c in range(label + 1, len(cells) + 1) if self.is_number((row, c))), None):
                return f"{column(at)}{row}"
            raise FormulaError(f"{shown}: that row holds no number. Write a number alone in its cell and its unit in the next one.")
        top = self.table(own[0])[0] + 1
        if len(names) == 1 and first in heads and top < own[0]:
            letter = column(heads.index(first) + 1)
            return f"{letter}{top}:{letter}{own[0] - 1}"
        raise FormulaError(f"{shown}: no row or column has that name.")

    def read(self, text: str, own: tuple[int, int]) -> bool:
        """Translate one formula. False if it is no formula but a text, such as ``= 200 x 9.81`` or ``= F/A [MPa]``."""
        body, at, parts = text[1:], 0, []
        while body[at:].strip():
            token = _TOKEN.match(body, at)
            if not token or token.lastgroup == "function" and token["function"].upper() not in FUNCTIONS:
                return False
            parts.append((token.lastgroup, token[token.lastgroup]))
            at = token.end()
        try:
            compile(" ".join("x" if kind in ("names", "cells") else self.python(kind, part) for kind, part in parts), "formula", "eval")
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return False
        parts = [("cells", self.refer(re.findall(r"\[([^\[\]]+)\]", part), own)) if kind == "names" else (kind, part) for kind, part in parts]
        self.code[own] = " ".join(self.python(kind, part) for kind, part in parts)
        self.rows[own[0] - 1][own[1] - 1] = Formula("".join(
            part.upper() if kind == "function" else "," if part == ";" else part for kind, part in parts))
        return True

    @staticmethod
    def python(kind: str, part: str) -> str:
        if kind == "cells":
            return f"cell({part.replace('$', '')!r})"
        if kind == "number":
            return repr(float(part))
        if kind == "sign":
            return {"^": "**", "=": "==", "<>": "!=", "%": "/100.0", ";": ","}.get(part, part)
        return part.upper() if kind == "function" else repr(part[1:-1])

    def cell(self, name: str, alone: bool = True) -> Any:
        if ":" in name:
            (c1, r1), (c2, r2) = (re.fullmatch(r"([A-Z]+)(\d+)", end).groups() for end in name.split(":"))
            letters = [column(i) for i in range(1, 703)]
            return [self.cell(f"{letters[c]}{r}", False) for r in range(int(r1), min(int(r2), len(self.rows)) + 1)
                    for c in range(letters.index(c1), letters.index(c2) + 1)]
        letter, row = re.fullmatch(r"([A-Z]+)(\d+)", name).groups()
        at = (int(row), next(i for i in range(1, 703) if column(i) == letter))
        value = self.value(at)
        if alone and not isinstance(value, (int, float)):
            raise FormulaError(f"{name} holds {f'the text {value!r}' if value else 'nothing'}, so nothing can be calculated from it. "
                               "Write a number alone in its cell and its unit in the next one.")
        return value

    def value(self, at: tuple[int, int]) -> Any:
        if at not in self.code:
            row = self.rows[at[0] - 1] if 0 < at[0] <= len(self.rows) else []
            value = row[at[1] - 1] if at[1] <= len(row) else ""
            return float(value) if isinstance(value, (int, float)) else value
        if at not in self.values:
            where = f"{column(at[1])}{at[0]} (={self.rows[at[0] - 1][at[1] - 1]})"
            if at in self.busy:
                raise FormulaError(f"{where} refers to itself.")
            self.busy.add(at)
            try:  # Only the tokens above are in the code.
                self.values[at] = eval(self.code[at], {"__builtins__": {}, "cell": self.cell, **FUNCTIONS})  # noqa: S307
            except FormulaError:
                raise
            except (ArithmeticError, TypeError, ValueError, RecursionError) as exc:
                raise FormulaError(f"{where} cannot be calculated: {exc}.") from None
            self.busy.discard(at)
        return self.values[at]


def calculate(rows: list[list[Any]], tables: list[tuple[int, int]]) -> tuple[dict[str, Any], list[str]]:
    """Turn the formulas of the tables into cells that calculate.

    Return their values by the first text of the row, and the cells with names in brackets that stayed text."""
    sheet = _Sheet(rows, tables)
    found = [(r, c) for first, last in tables for r in range(first + 1, last + 1) for c, cell in enumerate(rows[r - 1], 1)
             if isinstance(cell, str) and re.match(r"=\s*[^\s=]", cell) and len(cell) <= 1000]
    texts = {at: rows[at[0] - 1][at[1] - 1] for at in found}
    # Which cells calculate must be known before a name can mean the first number of a row.
    sheet.code = {at: "" for at in found}
    for at in found:
        if not sheet.read(texts[at], at):
            del sheet.code[at]
    left = [texts[at] for at in found if at not in sheet.code and re.search(r"[-+*/(,=]\s*\[", texts[at])]
    values: dict[str, Any] = {}
    for at in found:
        if not isinstance(cell := rows[at[0] - 1][at[1] - 1], Formula):
            continue
        cell.value = value = sheet.value(at)
        name = next((str(text) for text in rows[at[0] - 1] if isinstance(text, str) and text and not isinstance(text, Formula)), f"row {at[0]}")
        head = str(rows[sheet.table(at[0])[0] - 1][at[1] - 1])
        values[f"{name} / {head}" if head else name] = round(value, 4) if isinstance(value, float) else value
    return values, left
