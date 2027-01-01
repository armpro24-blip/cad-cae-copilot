"""The test sheet that belongs to a drawing: one row for every numbered size, with its limits and a blank for the reading."""
from __future__ import annotations

import math
import re
from typing import Any

from .tolerances import general, written
from .xlsx_file import Formula, column, workbook

_N = r"\d+(?:\.\d+)?"
_TOL = r"(?: (?P<tol>[A-Za-z]{1,2}\d{1,2}|[±+-][\d.±+/ -]*\d))?"
_COLUMNS = (("No.", 8), ("View", 8), ("Feature", 38), ("Nominal", 10), ("Unit", 7), ("Tolerance", 16), ("Lower limit", 12),
            ("Upper limit", 12), ("Measured", 14), ("Result", 11), ("Remark", 22))


def _sizes(segment: str) -> list[tuple[str, str, float, str, float]] | None:
    """What one piece of a callout gives to measure: name, kind, nominal, its own tolerance, shorter side of an angle."""
    if segment in ("FROM FAR SIDE", "DRILL TIP"):
        return []
    if m := re.fullmatch(rf"(?P<name>CBORE |CSK |GROOVE )?Ø(?P<d>{_N}){_TOL}(?P<how> THRU(?: (?:ONE|BOTH|ALL) WALLS?)?)?(?: x (?P<long>{_N})(?P<deg>°)?(?: DEEP(?: INTO CROSS HOLE)?)?)?"
                         rf"(?: ON Ø(?P<circle>{_N}) BOLT CIRCLE)?", segment):
        what = {"CBORE ": "Counterbore ", "CSK ": "Countersink "}.get(m["name"], "")
        found = [(f"{what}{'d' if what else 'D'}iameter", "length", float(m["d"]), m["tol"] or "", 0.0)]
        if m["long"]:
            found.append((f"{what}angle", "angle", float(m["long"]), "", float(m["d"]) / 2) if m["deg"] else
                         (f"{what}depth".capitalize(), "length", float(m["long"]), "", 0.0))
        if m["circle"]:
            found.append(("Bolt circle diameter", "length", float(m["circle"]), "", 0.0))
        return found
    if m := re.fullmatch(rf"CONE Ø({_N}) TO Ø({_N}) x ({_N})", segment):
        return [(name, "length", float(size), "", 0.0) for name, size in
                zip(("Cone, first diameter", "Cone, second diameter", "Cone length"), m.groups())]
    if m := re.fullmatch(rf"({_N}) x ({_N})°(?: BOTH ENDS)?", segment):
        return [("Chamfer length", "edge", float(m[1]), "", 0.0), ("Chamfer angle", "angle", float(m[2]), "", float(m[1]))]
    if m := re.fullmatch(rf"R({_N})", segment):
        return [("Radius", "edge", float(m[1]), "", 0.0)]
    if m := re.fullmatch(rf"SLOT (?P<w>{_N}){_TOL} x (?P<l>{_N})", segment):
        return [("Slot width", "length", float(m["w"]), m["tol"] or "", 0.0), ("Slot length", "length", float(m["l"]), "", 0.0)]
    if m := re.fullmatch(rf"KEYWAY (?P<w>{_N}){_TOL}", segment):
        return [("Keyway width", "length", float(m["w"]), m["tol"] or "", 0.0)]
    if m := re.fullmatch(rf"({_N}) OVER BORE", segment):
        return [("Keyway floor to far wall of bore", "length", float(m[1]), "", 0.0)]
    if m := re.fullmatch(rf"FIRST AT ({_N})°", segment):
        return [("Angle of the first hole", "angle", float(m[1]), "", math.inf)]
    return None


def _once(name: str) -> bool:
    """Given for the whole pattern, not for each hole of it."""
    return name in ("Bolt circle diameter", "Angle of the first hole")


def _measures(number: str, view: str, text: str, note: str | None) -> list[dict[str, Any]]:
    """The rows of one callout; its second size is 5b, and each of four equal holes gets its own rows."""
    repeated = re.match(r"(\d+)x (.*)", text)
    count, text = (int(repeated[1]), repeated[2]) if repeated else (1, text)
    rows: list[dict[str, Any]] = []
    if thread := re.match(r"([^Ø,]+), (DRILL|OUTSIDE) (.*)", text):
        text = thread[3]
        rows.append({"feature": "Thread", "nominal": thread[1], "unit": "", "tolerance": "", "limits": None, "remark": "Gauge"})
    for segment in re.sub(r"^FROM (THIS|FAR) SIDE: ", "", text).split(", "):
        sizes = _sizes(segment)
        if sizes is None:
            rows.append({"feature": segment, "nominal": "", "unit": "", "tolerance": "", "limits": None})
        for name, kind, size, own, side in sizes or []:
            limits = written(own, size) if own else general(kind, side, note) if kind == "angle" else general(kind, size, note)
            rows.append({"feature": name, "nominal": size, "unit": "°" if kind == "angle" else "mm", "tolerance": own, "limits": limits})
    if thread:
        for row in rows[1:2]:
            row["feature"] = "Tap drill diameter" if thread[2] == "DRILL" else "Thread, outside diameter"
    for i, row in enumerate(rows):
        row["no"] = f"{number}{chr(97 + i) if len(rows) < 27 else f'.{i + 1}'}" if len(rows) > 1 else number
    return [{**row, "view": view, "feature": row["feature"] + (f", {i} of {count}" if count > 1 and not _once(row["feature"]) else "")}
            for i in range(1, count + 1) for row in rows if i == 1 or not _once(row["feature"])]


def rows(sheet: dict[str, Any], note: str | None) -> list[dict[str, Any]]:
    """Every size on the sheet that ``drawing_sheet`` made with numbers, in their order."""
    found: list[dict[str, Any]] = []
    for item in sheet.get("numbered") or []:
        if "size" in item:
            own, size = item["tolerance"], item["size"]
            found += [{"no": str(item["no"]), "view": item["view"], "nominal": size, "unit": "mm", "tolerance": own,
                       "feature": item["what"] if item["count"] == 1 else f"{'Length' if i else item['what']}, {i + 1} of {item['count']}",
                       "limits": written(own, size) if own else general("length", size, note)} for i in range(item["count"])]
        else:
            found += _measures(str(item["no"]), item["view"], item["text"], note)
    for hole in sheet.get("hole_table") or []:
        for way in ("x", "y"):
            size = round(abs(hole[f"{way}_mm"]), 3)
            if size:
                found.append({"no": f"{hole['hole']}-{way.upper()}", "view": hole["view"], "feature": f"Hole position along {way.upper()}",
                              "nominal": size, "unit": "mm", "tolerance": "", "limits": general("length", size, note)})
        found += _measures(f"{hole['hole']}-", hole["view"], hole["size"], note)
    for row in found:
        row["no"] = row["no"].removesuffix("-")
    return found


def write(sheet: dict[str, Any], shown: dict[str, Any], measured: list[dict[str, Any]], pieces: int = 1) -> bytes:
    """The rows as an Excel file that calculates OK or NOT OK from the readings, for each size and for each piece."""
    note = shown.get("general_tolerance")
    at = [name for name, _ in _COLUMNS].index("Measured")
    columns = [*_COLUMNS[:at], *([_COLUMNS[at]] if pieces == 1 else [(f"Piece {i}", 10) for i in range(1, pieces + 1)]), *_COLUMNS[at + 1:]]
    head = [["Inspection sheet", "", shown.get("title") or ""], ["Drawing no.", "", shown.get("drawing_number") or "-"],
            ["Revision" if shown.get("issued") else "Model revision", "", shown.get("revision") or "-"], ["Material", "", shown.get("material") or "-"],
            ["General tolerance", "", note or "none given: fill in the limits"],
            ["Part / serial no." if pieces == 1 else "Order / batch no.", "", "", "", "", "Inspected by", "", "", "Date"], []]
    start = len(head) + 1
    last = start + len(measured)
    low, high, first, end = column(at - 1), column(at), column(at + 1), column(at + pieces)
    body = []
    for number, row in enumerate(measured, start + 1):
        limits = row["limits"]
        ends = [round(row["nominal"] + d, 4) for d in limits] if limits else ["", ""]
        tolerance = row["tolerance"] or (
            "" if not limits else f"±{limits[1]:g}" if row["unit"] == "mm" else
            f"±{limits[1]:g}°" if limits[1] >= 1 else f"±{limits[1] * 60:.0f}'")
        read, lo, hi = f"{first}{number}:{end}{number}", f"{low}{number}", f"{high}{number}"
        bad, good = f'COUNTIF({read},"NOT OK")', f'COUNTIF({read},"OK")'
        if row.get("remark") != "Gauge":
            bad = f'COUNTIF({read},"<"&{lo})+COUNTIF({read},">"&{hi})'
            good = f"COUNT({read})"
        check = f'IF({bad}>0,"NOT OK",IF({good}={pieces},"OK",""))'
        if row.get("remark") != "Gauge":
            check = f'IF(OR({lo}="",{hi}=""),"",{check})'
        body.append([row["no"], row["view"], row["feature"], row["nominal"], row["unit"], tolerance, *ends, *[""] * pieces, Formula(check),
                     row.get("remark", "")])
    verdicts = []
    for i in range(pieces):
        read, lo, hi = (f"{c}{start + 1}:{c}{last}" for c in (column(at + 1 + i), low, high))
        # A number with no limit beside it is not judged, and then neither is the piece.
        verdicts.append(Formula(f'IF(SUMPRODUCT(ISNUMBER({read})*ISNUMBER({lo})*(({read}<{lo})+({read}>{hi})))+COUNTIF({read},"NOT OK")>0,"NOT OK",'
                                f'IF(COUNTBLANK({read})+SUMPRODUCT(ISNUMBER({read})*(1-ISNUMBER({lo})))>0,"","OK"))'))
    whole = [["", "", "Whole piece", "", "", "", "", "", *verdicts, "", ""]] if measured else []
    tail = [[], ["The numbers are those on the drawing."]]
    if any(row.get("remark") == "Gauge" for row in measured):
        tail.append(["For a gauge write OK or NOT OK."])
    if left_out := sheet.get("not_dimensioned"):
        tail.append([f"Not on the drawing and so not here: {'; '.join(left_out)}."])
    return workbook([*head, [name for name, _ in columns], *body, *whole, *tail], "Inspection", [width for _, width in columns],
                    (start, last + len(whole)))
