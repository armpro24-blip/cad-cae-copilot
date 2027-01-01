"""One plain worksheet as an .xlsx file: numbers stay numbers, formulas calculate, and it prints on A4."""
from __future__ import annotations

import io
import zipfile
from typing import Any
from xml.sax.saxutils import escape

_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELATIONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_TYPES = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_BOXED, _BOXED_HEAD, _BOLD, _BOXED_CENTS, _BOXED_FINE = 1, 2, 3, 4, 5


class Formula(str):
    """A cell that Excel calculates, written without the leading equals sign. ``value`` is what it shows until then."""

    value: Any = None


class Heading(str):
    """A line of its own in bold."""


class Cents(float):
    """A number that is shown with two decimals, such as a price."""


def column(index: int) -> str:
    """The letter of a column, counted from 1."""
    name = ""
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def _cell(ref: str, value: Any, style: int) -> str:
    look = f' s="{style}"' if style else ""
    if isinstance(value, Formula):
        if isinstance(value.value, (int, float)) and not isinstance(value.value, bool):
            return f'<c r="{ref}"{look}><f>{escape(value)}</f><v>{value.value:.12g}</v></c>'
        return f'<c r="{ref}"{look} t="str"><f>{escape(value)}</f><v>{escape(str(value.value or ""))}</v></c>'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}"{look}><v>{value}</v></c>'
    text = str(value).lower() if isinstance(value, bool) else str(value or "")
    return f'<c r="{ref}"{look} t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'


def _look(value: Any, style: int) -> int:
    if isinstance(value, Heading):
        return _BOLD
    if style != _BOXED:
        return style
    shown = value.value if isinstance(value, Formula) else None
    if isinstance(value, Cents) or isinstance(shown, float) and abs(shown) >= 1 and shown != round(shown):
        return _BOXED_CENTS
    return _BOXED_FINE if isinstance(shown, float) and shown != round(shown) else style


def workbook(rows: list[list[Any]], name: str, widths: list[float] = (), *tables: tuple[int, int] | None) -> bytes:
    """``rows`` from the top. Each of ``tables`` gives its heading row and its last row, from 1: they get lines.
    The heading of a single table repeats on every printed page."""
    lines, tables = [], [table for table in tables if table]
    look = {row: _BOXED_HEAD if row == first else _BOXED for first, last in tables for row in range(first, last + 1)}
    for number, values in enumerate(rows, 1):
        style = look.get(number, 0)
        # An empty cell is left out, so that a long text before it can be read.
        cells = "".join(_cell(f"{column(i)}{number}", value, _look(value, style)) for i, value in enumerate(values, 1)
                        if style or value not in ("", None))
        lines.append(f'<row r="{number}">{cells}</row>')
    sized = "".join(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>' for i, width in enumerate(widths, 1))
    repeat = (f"<definedNames><definedName name=\"_xlnm.Print_Titles\" localSheetId=\"0\">'{name}'!${tables[0][0]}:${tables[0][0]}"
              "</definedName></definedNames>") if len(tables) == 1 else ""
    box = "".join(f'<{side} style="thin"/>' for side in ("left", "right", "top", "bottom"))
    wrap = '<alignment vertical="top" wrapText="1"/>'
    files = {
        "[Content_Types].xml": f'<Types xmlns="{_PACKAGE}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_TYPES}.sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{_TYPES}.styles+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_TYPES}.worksheet+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{_PACKAGE}/relationships">'
            f'<Relationship Id="rId1" Type="{_RELATIONS}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{_MAIN}" xmlns:r="{_RELATIONS}">'
            f'<sheets><sheet name="{name}" sheetId="1" r:id="rId1"/></sheets>{repeat}</workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{_PACKAGE}/relationships">'
            f'<Relationship Id="rId1" Type="{_RELATIONS}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{_RELATIONS}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": f'<styleSheet xmlns="{_MAIN}"><numFmts count="1"><numFmt numFmtId="164" formatCode="0.000"/></numFmts>'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
            f'<borders count="2"><border/><border>{box}</border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="6"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            f'<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">{wrap}</xf>'
            f'<xf numFmtId="0" fontId="1" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">{wrap}</xf>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            f'<xf numFmtId="2" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">{wrap}</xf>'
            f'<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">{wrap}</xf>'
            '</cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{_MAIN}"><sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
            f'{f"<cols>{sized}</cols>" if sized else ""}<sheetData>{"".join(lines)}</sheetData>'
            '<pageSetup paperSize="9" orientation="landscape" fitToHeight="0"/></worksheet>',
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            zf.writestr(path, _XML + content)
    return buffer.getvalue()
