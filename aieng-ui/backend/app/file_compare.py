"""Compare two revisions of a part and say what changed. Used by the page and by ``aieng.compare_files``."""

from __future__ import annotations

import html
import json
import re
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .beside_original import place, wanted_file
from .cad_convert import PROGRAMS, CadConvertError, plain_name, to_step
from .cad_import import READABLE
from .html_pdf import PdfUnavailable, html_to_pdf

SECONDS = 300
KEEP_SECONDS = 24 * 3600
LISTED = 60  # changes in an agent's answer
# Started as its own process and never imported here: it needs the CAD kernel, and the server also runs without one.
PROGRAM = Path(__file__).with_name("step_diff.py")

REFUSED = {
    "file_type": "This file type is not read. Save the part as STEP.",
    "not_step": "This is not a readable STEP file.",
    "empty": "This file holds no geometry.",
    "too_long": "The comparison took too long and was stopped. Compare single parts instead of the whole assembly.",
    "stopped": "The comparison stopped on damaged geometry. Save both files as STEP again.",
}


def number(value: float, digits: int = 5) -> str:
    text = f"{float(f'{value:.{digits}g}'):,.10f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _size(values: list[float], digits: int = 5) -> str:
    return " × ".join(number(v, digits) for v in values)


_WORDS = {
    "hole_size": "Hole Ø {0} → {1} mm", "hole_length": "Hole Ø {0}: depth {1} → {2} mm",
    "hole_moved": "Hole Ø {0} moved by {1} mm", "hole_added": "New hole Ø {0} mm", "hole_removed": "Hole Ø {0} mm removed",
    "pin_size": "Cylinder Ø {0} → {1} mm", "pin_length": "Cylinder Ø {0}: length {1} → {2} mm",
    "pin_moved": "Cylinder Ø {0} moved by {1} mm", "pin_added": "New cylinder Ø {0} mm",
    "pin_removed": "Cylinder Ø {0} mm removed", "rounding_size": "Rounding R {0} → {1} mm",
    "face_out": "Flat face {0} mm further out", "face_in": "Flat face {0} mm further in",
    "solid_moved": "Solid moved by {0} mm",
}
_AREAS = {"solid_added": "New solid", "solid_removed": "Solid removed", "shape": "Area reshaped"}


def sentence(kind: str, values: list[float]) -> str:
    """One change in the words that a drawing would use."""
    if kind in _AREAS:
        return f"{_AREAS[kind]}, {_size(values, 3)} mm"
    return _WORDS[kind].format(*map(number, values))


def _overall(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Overall figures, only where they differ."""
    lines = []
    sizes = _size(old["size_mm"]), _size(new["size_mm"])
    if sizes[0] != sizes[1]:
        lines.append(f"Size {sizes[0]} → {sizes[1]} mm")
    share = (new["volume_mm3"] / old["volume_mm3"] - 1) * 100 if old["volume_mm3"] else 0
    if abs(share) >= 0.005:
        lines.append(f"Volume {'+' if share > 0 else '−'}{number(abs(share), 2)} %")
    if old["solids"] != new["solids"]:
        lines.append(f"Solids {old['solids']} → {new['solids']}")
    return lines


def _cautions(answer: dict[str, Any]) -> list[str]:
    """What makes the list less certain."""
    if answer.get("scale"):
        return [f"The new part is {number(answer['scale'])} times as large in every direction. Check for inches and millimetres."]
    if answer.get("unexplained"):
        return ["The volumes differ, but no changed surface was found. Compare the two files in your CAD program."]
    if answer["kept"] < 0.05:
        return ["The two files have almost no surface in common. Check that they show the same part."]
    return []


def _as_step(source: Path, target: Path) -> dict[str, Any] | None:
    """Write the file as STEP, or say why it cannot be read."""
    suffix = plain_name(source).suffix.lower()
    if suffix in (".step", ".stp"):
        target.write_bytes(source.read_bytes())
        return None
    if suffix not in PROGRAMS.keys() | READABLE:
        return {"code": "file_type"}
    try:
        target.write_bytes(to_step(source)[0])
    except CadConvertError as exc:
        return {"code": exc.code, "message": str(exc), **exc.details}
    return None


def _measure(old: Path, new: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="aieng-compare-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        steps = {"old": folder / "old.step", "new": folder / "new.step"}
        with ThreadPoolExecutor(2) as pool:  # reading a native part can take half a minute
            problems = list(pool.map(_as_step, (old, new), steps.values()))
        for side, problem in zip(steps, problems):
            if problem:
                return {"status": "error", "side": side, **problem}
        answer = folder / "answer.json"
        try:
            ran = subprocess.run([sys.executable, "-I", str(PROGRAM), str(steps["old"]), str(steps["new"]), str(answer)],
                                 capture_output=True, stdin=subprocess.DEVNULL, timeout=SECONDS, cwd=folder)
        except subprocess.TimeoutExpired:
            return {"status": "error", "code": "too_long"}
        if ran.returncode or not answer.is_file():
            return {"status": "error", "code": "stopped"}
        return json.loads(answer.read_text(encoding="utf-8"))


def compare_files(old: Path, new: Path) -> dict[str, Any]:
    """The answer of ``step_diff.compare`` in words. It can hold several megabytes of triangles."""
    answer = {"names": [old.name, new.name], **_measure(old, new)}
    if answer["status"] != "completed":
        return {"message": REFUSED.get(answer.get("code", ""), "The files could not be compared."), **answer}
    for change in answer["changes"]:
        change["text"] = sentence(change["kind"], change["values"])
    return {**answer, "overall": _overall(answer["old"], answer["new"]), "cautions": _cautions(answer)}


def stored(store: Path, name: str) -> Path | None:
    path = store / f"{name}.json"
    return path if re.fullmatch(r"[0-9a-f]{32}", name) and path.is_file() else None


def _keep(store: Path, answer: dict[str, Any]) -> str:
    """Store the answer for the page, and drop answers older than a day."""
    store.mkdir(parents=True, exist_ok=True)
    for path in store.glob("*.json"):
        if path.stat().st_mtime < time.time() - KEEP_SECONDS:
            path.unlink(missing_ok=True)
    name = uuid.uuid4().hex
    (store / f"{name}.json").write_text(json.dumps(answer), encoding="utf-8")
    return name


def _document(said: dict[str, Any]) -> str:
    """The answer for an agent as one page to forward."""
    esc = lambda value: html.escape(str(value))  # noqa: E731
    point = lambda values: ", ".join(number(round(v, 1)) for v in values)  # noqa: E731
    rows = "".join(
        f"<tr><td>{n}</td><td>{esc(c['what'])}</td><td>{point(c['by_mm']) if 'by_mm' in c else ''}</td>"
        f"<td>{' to '.join(map(point, c['box_mm'])) if 'box_mm' in c else ''}</td></tr>"
        for n, c in enumerate(said["changes"], 1))
    table = ("<table><tr><th>No.</th><th>Change</th><th>Shift in x, y, z (mm)</th><th>Where: lowest to highest x, y, z (mm)</th></tr>"
             f"{rows}</table>") if rows else "<p>No change of shape was found.</p>"
    lines = [*said["overall"], *said["cautions"]]
    if said.get("changes_not_listed"):
        lines.append(f"{said['changes_not_listed']} more changes are not listed.")
    if said.get("placed_first"):
        lines.append(said["placed_first"]["meaning"])
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Changes</title><style>'
        "@page{size:A4;margin:18mm}body{font:11pt sans-serif;max-width:60em;margin:auto}"
        "table{border-collapse:collapse;width:100%}th,td{border:1px solid #999;padding:4px 7px;text-align:left}"
        "tr{break-inside:avoid}</style>"
        f"<h1>Changes from {esc(said['old']['name'])} to {esc(said['new']['name'])}</h1>{table}"
        f"<ul>{''.join(f'<li>{esc(line)}</li>' for line in lines)}</ul>"
        f"<p>Positions use the coordinates of {esc(said['old']['name'])}. {esc(said['compared'])}</p></html>")


def _save(said: dict[str, Any], wanted: Path) -> dict[str, Any]:
    page = _document(said)
    try:
        return place(html_to_pdf(page) if wanted.suffix.lower() == ".pdf" else page.encode("utf-8"), wanted)
    except PdfUnavailable as exc:
        return {"user_files_not_written": f"{exc} Use a path ending in .html."}


def tell_agent(store: Path, inp: dict[str, Any]) -> dict[str, Any]:
    """``aieng.compare_files``: the same answer without its triangles, and an id that shows them on the page."""
    paths = []
    for side in ("old", "new"):
        path = Path(str(inp.get(f"{side}_path") or ""))
        if not path.is_absolute() or not path.is_file():
            return {"status": "error", "code": "file_not_found", "side": side,
                    "message": f"{side}_path must be the absolute path of an existing file."}
        paths.append(path)
    try:
        wanted = wanted_file(inp["output_path"], (".pdf", ".html")) if inp.get("output_path") else None
    except ValueError as exc:
        return {"status": "error", "code": "invalid_output_path", "message": str(exc)}
    answer = compare_files(*paths)
    if answer["status"] != "completed":
        return answer
    changes = [{"what": (f"{c['count']} × " if c["count"] > 1 else "") + c["text"], **({"by_mm": c["by"]} if c.get("by") else {}),
                **({"box_mm": c["box"]} if c["box"] else {})}
               for c in answer["changes"]]
    said = {
        "status": "completed", "old": {"name": paths[0].name, **answer["old"]}, "new": {"name": paths[1].name, **answer["new"]},
        "changes": changes[:LISTED], "overall": answer["overall"], "cautions": answer["cautions"],
        "same_shape": not changes and not answer["unexplained"],
        "box_mm": "About where each change lies: its lowest and highest x, y, z, in the coordinates of the old file.",
        "compared": f"Shape only, down to {number(answer['tolerance_mm'])} mm. Names, colours, materials and drawing "
                    "tolerances were not compared.",
        "comparison": _keep(store, answer),
        "show": "Offer the coloured 3D view: aieng.open_workbench with this comparison id. It is kept for a day.",
    }
    if len(changes) > LISTED:
        said["changes_not_listed"] = len(changes) - LISTED
    if answer["placed"]:
        by = ", ".join(number(round(v, 3)) for v in answer["placed"]["shift_mm"])
        said["placed_first"] = {**answer["placed"], "meaning": (
            "The new file has another orientation and was turned onto the old one" if answer["placed"]["turned"] else
            f"Everything in the new file lies {by} mm (x, y, z) from the old place and was moved back"
        ) + " before the comparison. The shifts of single changes are measured after that, not in the coordinates of the new file."}
    return {**said, **_save(said, wanted)} if wanted else said
