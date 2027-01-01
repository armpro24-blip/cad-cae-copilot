"""Compare two revisions of a part and say what changed. Used by the page and by ``aieng.compare_files``."""

from __future__ import annotations

import html
import json
import re
import shutil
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


def _document(said: dict[str, Any], pictures: str = "") -> str:
    """The answer for an agent as one page to forward."""
    esc = lambda value: html.escape(str(value))  # noqa: E731
    point = lambda values: ", ".join(number(v) for v in values)  # noqa: E731
    rows = "".join(
        f"<tr><td>{n}</td><td>{esc(c['what'])}</td><td>{point(c['by_mm']) if 'by_mm' in c else ''}</td>"
        f"<td>{' to '.join(map(point, c['box_mm'])) if 'box_mm' in c else ''}</td></tr>"
        for n, c in enumerate(said["changes"], 1))
    table = ("<table><tr><th>No.</th><th>Change</th><th>Shift in x, y, z (mm)</th><th>Where: lowest to highest x, y, z (mm)</th></tr>"
             f"{rows}</table>") if rows else "<p>No change of shape was found.</p>"
    if not rows and not said["same_shape"]:
        table = "<p>The shape difference could not be located.</p>"
    lines = [*said["overall"], *said["cautions"]]
    if said.get("changes_not_listed"):
        lines.append(f"{said['changes_not_listed']} more changes are not listed.")
    if said.get("placed_first"):
        lines.append(said["placed_first"]["meaning"])
    from .engineering_report import _STYLE

    title = f"Changes from {esc(said['old']['name'])} to {esc(said['new']['name'])}"
    fit = _fit_section(said) if "fit" in said else ""
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{title}</title><style>{_STYLE}'
        'main{overflow-wrap:anywhere;max-width:860px}table{font-variant-numeric:tabular-nums;font-size:14px}'
        'th,td{border-width:0 0 1px}tr{break-inside:avoid}.muted{font-size:13px}.section{break-inside:auto}'
        '@media(max-width:540px){h1{font-size:21px}.section{padding:12px}th,td{padding:6px 3px}'
        'table{font-size:12px}.overlaps{grid-template-columns:1fr}th:first-child{min-width:2em}}'
        '@media print{figure img{max-height:174px}.overlaps img{max-height:128px}figure{margin-top:5px}}'
        f'</style><main><header><h1>{title}</h1></header>{fit}'
        f'<section class="section"><h2>Geometry changes</h2>{table}'
        f"<ul>{''.join(f'<li>{esc(line)}</li>' for line in lines)}</ul>"
        f'<p class="muted">Positions use the coordinates of {esc(said["old"]["name"])}. {esc(said["compared"])}</p>'
        f'</section>{pictures}</main></html>')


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
    said = _summary(answer, paths)
    said["comparison"] = _keep(store, answer)
    said["show"] = "Offer the coloured 3D view: aieng.open_workbench with this comparison id. It is kept for a day."
    return {**said, **_save(said, wanted)} if wanted else said


def _summary(answer: dict[str, Any], paths: list[Path]) -> dict[str, Any]:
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
    }
    if len(changes) > LISTED:
        said["changes_not_listed"] = len(changes) - LISTED
    if answer["placed"]:
        by = ", ".join(number(round(v, 3)) for v in answer["placed"]["shift_mm"])
        said["placed_first"] = {**answer["placed"], "meaning": (
            "The new file has another orientation and was turned onto the old one" if answer["placed"]["turned"] else
            f"Everything in the new file lies {by} mm (x, y, z) from the old place and was moved back"
        ) + " before the comparison. The shifts of single changes are measured after that, not in the coordinates of the new file."}
    return said


def _fit_section(said: dict[str, Any]) -> str:
    rows, findings = [], []
    for side in ("old", "new"):
        fit = said["fit"][side]
        label = side.title() + ": " + html.escape(said[side]["name"])
        rows.append(f"<tr><td>{label}</td><td>{fit['pairs']}</td><td>{fit['clear']}</td>"
                    f"<td>{len(fit['overlaps'])}</td><td>{fit['unknown']}</td></tr>")
        for item in fit["overlaps"]:
            findings.append(f"<li>{label} · solids {html.escape(item['pair'])}: "
                            f"{number(item['volume_mm3'], 8)} mm³ overlap</li>")
        findings.extend(f"<li>{label} · {html.escape(note)}</li>" for note in fit["notes"])
    return (
        f'<section class="section summary"><p class="answer">{html.escape(said["recommendation"])}</p>'
        "<h2>Static interference</h2><table><tr><th>File</th><th>Pairs</th><th>No overlap</th>"
        f"<th>Overlap</th><th>Unknown</th></tr>{''.join(rows)}</table><ul>{''.join(findings)}</ul>"
        '<p class="muted">Solid numbers start at 1 in each STEP file. No overlap includes contact and common volume '
        'up to 0.000001 mm³. Check motion, tolerances and intended press fits separately.</p></section>'
    )


def _revision_pictures(step: Path, count: int, overlaps: list[dict]) -> str:
    """Reuse the report illustrator for the new revision. Numbers remain authoritative."""
    from .drawings import DrawingError, _drawn
    from .engineering_report import MAX_OVERLAPS, _overlaps_html

    if not overlaps or len(overlaps) > MAX_OVERLAPS:
        return ""
    info, result = step.with_suffix(".json"), step.with_suffix(".pictures")
    indices = [list(map(int, item["pair"].split("/"))) for item in overlaps]
    try:
        info.write_text(json.dumps({"count": count, "indices": indices}), "utf-8")
        _drawn("model_pictures.py", [step, info, result], timeout=60)
        pictures = json.loads(result.read_text("utf-8"))
    except (DrawingError, OSError, ValueError):
        return ""
    labels = [{"parts": "New: solids " + item["pair"], "volume": None} for item in overlaps]
    return _overlaps_html(labels, pictures)


def review_step(old: str, new: str, output: str) -> dict[str, Any]:
    """Check two STEP snapshots locally and write one self-contained handoff."""
    from .step_fit import check_step_fit

    paths = [Path(old), Path(new)]
    try:
        if any(p.as_posix().startswith("//") for p in [*paths, Path(output)]):
            raise ValueError("Use local files, not network paths.")
        wanted = wanted_file(Path(output).absolute(), (".html",))
        if any(p.suffix.lower() not in (".step", ".stp") or not p.is_file() for p in paths):
            raise ValueError("Provide two existing STEP files (.step or .stp).")
        with tempfile.TemporaryDirectory(prefix="step-review-") as folder:
            copies = [Path(folder) / name for name in ("old.step", "new.step")]
            for source, copy in zip(paths, copies):
                shutil.copyfile(source, copy)
            answer = compare_files(*copies)
            if answer["status"] != "completed":
                return answer
            said = _summary(answer, paths)
            fit = {side: check_step_fit(copy, said[side]["solids"])
                   for side, copy in zip(("old", "new"), copies)}
            pictures = _revision_pictures(copies[1], said["new"]["solids"], fit["new"]["overlaps"])
        if fit["new"]["overlaps"]:
            action = "Hold the revision. Resolve or confirm the reported overlaps before acceptance."
        elif any(r["unknown"] or not r["pairs"] for r in fit.values()):
            action = "Fit not fully verified. Check unresolved pairs or supply the mating parts."
        else:
            action = "No overlap detected in the revision. Review the changes before acceptance."
        said.update(fit=fit, recommendation=action)
        written = place(_document(said, pictures).encode("utf-8"), wanted)
        if not written.get("user_files"):
            raise ValueError(written.get("user_files_not_written") or "Report was not written.")
        return {**said, **written}
    except (OSError, ValueError) as exc:
        return {"status": "error", "message": str(exc)}
