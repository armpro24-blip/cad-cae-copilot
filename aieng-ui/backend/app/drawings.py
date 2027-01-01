"""A project's workshop drawing: made from the current geometry, remade when that changes."""
from __future__ import annotations

import csv
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import inspection_sheet
from .process_limits import run_limited
from .project_io import get_project, project_dir, resolve_project_path
from .tolerances import iso286

LOGGER = logging.getLogger(__name__)
OPTIONS = ("title", "drawing_number", "revision", "drawn_by", "general_tolerance", "material", "sheet", "projection", "units", "threads",
           "fits", "notes", "parts_list", "hole_table", "part", "inspection", "section", "k_factor", "welds", "size_table", "centre_of_gravity")
_TIMEOUT_S = 180


class DrawingError(RuntimeError):
    """The drawing cannot be made; the message says why."""


def _source(settings: Any, project_id: str, options: dict[str, Any]) -> tuple[Path, str, dict[str, Any]]:
    """Package, STEP member, and everything the sheet shows that can change under it."""
    from .engineering_report import _package_geometry_revision
    from .part_materials import assigned_materials
    from .simulation_runner import GEOMETRY_STEP_MEMBERS

    project = get_project(settings, project_id)
    package = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package is None or not package.exists():
        raise DrawingError("The project has no geometry yet.")
    with zipfile.ZipFile(package) as zf:
        names = set(zf.namelist())
        member = next((m for m in GEOMETRY_STEP_MEMBERS if m in names and zf.getinfo(m).file_size), None)
        if member is None:
            raise DrawingError("The project has no STEP geometry to draw.")

        def read(name: str) -> dict[str, Any]:
            return json.loads(zf.read(name)) if name in names else {}

        materials = {m["material"] for m in assigned_materials(read("graph/feature_graph.json")).values()}
        if not materials:
            setup = read("simulation/cae_imports/parsed_materials.json").get("materials") or []
            materials = {m["name"] for m in setup if isinstance(m, dict) and m.get("name")}
        crc = zf.getinfo(member).CRC
        topology = read("geometry/topology_map.json")
    shown = {
        "title": project.get("name") or project_id,
        "material": ", ".join(sorted(materials)) or None,
        **{k: v for k, v in options.items() if k in OPTIONS and v},
    }
    if options.get("inspection") and options.get("parts_list"):
        raise DrawingError("inspection is for one part. For a part of this assembly give part instead of parts_list.")
    if options.get("part"):
        if options.get("parts_list") or options.get("welds"):
            raise DrawingError("A drawing of one part has no parts list and no welds. Leave parts_list and welds, or part, out.")
        shown |= _one_part(_parts(settings, project_id, options.get("material"), topology), str(options["part"]), options)
    elif options.get("parts_list") or options.get("welds"):
        shown["parts"] = _parts(settings, project_id, options.get("material"), topology)
    if options.get("centre_of_gravity"):
        try:
            weighed = _parts(settings, project_id, options.get("material"), topology)
        except DrawingError:  # one unnamed body
            weighed = []
        shown["weights"] = [{"name": p["name"], "weight_kg": p["weight_kg"], "quantity": p["quantity"], "boxes": p["boxes"]} for p in weighed]
        if options.get("part"):
            box = shown["part"]["box"]
            shown["weights"] = [{**w, "quantity": 1, "boxes": [box]} for w in shown["weights"] if box in w["boxes"]]
    return package, member, {"geometry": f"{member}:{crc:08x}", "revision": _package_geometry_revision(package), **shown,
                             **({"revision": options["revision"], "issued": True} if options.get("revision") else {})}


def _parts(settings: Any, project_id: str, material: str | None, topology: dict[str, Any]) -> list[dict[str, Any]]:
    """The rows of ``generate_bom`` in its order, each with the boxes that tell its solids apart."""
    from .bar_cuts import saw_line
    from .standards_bridge import generate_bom

    listed = generate_bom(settings, project_id, None, material=material)
    if listed["status"] != "ok" and material:  # a material outside the library has no density
        listed = generate_bom(settings, project_id, None)
    solids = [e for e in topology.get("entities") or []
              if e.get("type") == "solid" and not e.get("assembly") and e.get("bounding_box")]
    parts = []
    # "6061 (frame, flange)" is the material of those two parts, not of the suction cups.
    meant = {item["part_name"] for item in listed.get("items") or [] if material and re.search(
        rf"(?<!\w){re.escape(item['part_name'])}(?!\w)", material, re.IGNORECASE)}
    for item in listed.get("items") or []:
        bodies = item.get("bodies") or [item["part_name"]]
        own = [e for e in solids if e.get("id") in bodies or e.get("name") in bodies]
        parts.append({"quantity": item["quantity"], "name": item["part_name"], "size_mm": item.get("size_mm") or [],
                      "round_mm": item.get("round_mm"),
                      "saw": saw_line(item["saw"]) if item.get("saw") else None,
                      "material": item.get("material") or (None if (item["part_name"] not in meant if meant else item["part_type"] == "standard_part")
                                                           else material), "weight_kg": item.get("unit_weight_kg"),
                      "boxes": [e["bounding_box"] for e in own], "body_ids": [[e.get("id"), e.get("name")] for e in own],
                      "bodies": bodies, "bought": item["part_type"] == "standard_part"})
    if not any(part["boxes"] for part in parts):
        raise DrawingError("The model names no separate parts. Leave parts_list and part out.")
    return parts


def _one_part(parts: list[dict[str, Any]], wanted: str, options: dict[str, Any]) -> dict[str, Any]:
    """What the sheet of one part shows; any name from the parts list or of one of its bodies finds it."""
    def names(part: dict[str, Any]) -> set[str]:
        return {n.strip().casefold() for n in (
            part["name"], *part["bodies"], *part["name"].split(", "), *(str(i) for ids in part["body_ids"] for i in ids if i))}

    found = [part for part in parts if part["boxes"] and wanted.strip().casefold() in names(part)]
    if len(found) != 1:
        listed = ", ".join(part["name"] for part in parts if part["boxes"])
        raise DrawingError(f"{'More than one part is' if found else 'No part is'} called {wanted}. Parts here: {listed}.")
    part = found[0]
    # body_003 or bolt_2 may be one of several equal parts. It is taken from its own place.
    same = [box for ids, box in zip(part["body_ids"], part["boxes"]) if wanted.strip().casefold() in [str(i).casefold() for i in ids]]
    return {"title": options.get("title") or wanted, "material": part["material"],
            "part": {"name": part["name"], "quantity": part["quantity"], "box": (same or part["boxes"])[0]}}


def part_step(settings: Any, project_id: str, wanted: str) -> bytes:
    """The STEP of one part of the assembly, where it sits there; ``DrawingError`` lists the parts if none has this name."""
    from build123d import Compound, Solid, export_step, import_step
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.TopLoc import TopLoc_Location

    from .drawing_sheet import _the_part

    package, member, _ = _source(settings, project_id, {})
    with zipfile.ZipFile(package) as zf:
        content = zf.read(member)
        topology = json.loads(zf.read("geometry/topology_map.json")) if "geometry/topology_map.json" in zf.namelist() else {}
    found = _one_part(_parts(settings, project_id, None, topology), wanted, {})["part"]
    with tempfile.TemporaryDirectory(prefix="aieng-part-") as work:
        step = Path(work) / "model.step"
        step.write_bytes(content)
        placed = _the_part(import_step(step), found["box"])
        kind, placed = Solid if isinstance(placed, Solid) else Compound, placed.wrapped
        # A solid that carries a placement is written as a nameless reference, so its geometry takes the place.
        solid = kind(BRepBuilderAPI_Transform(
            placed.Located(TopLoc_Location()), placed.Location().Transformation(), True).Shape())
        solid.label = "aieng_part_name"
        export_step(solid, step)
        # build123d garbles letters outside ASCII, so the name is put in afterwards, in the notation of ISO 10303-21.
        name = re.sub("[^\x00-\x7f]+", lambda run: f"\\X2\\{run[0].encode('utf-16-be').hex().upper()}\\X0\\",
                      wanted.replace("\\", "\\\\").replace("'", "''"))
        return step.read_bytes().replace(b"aieng_part_name", name.encode("ascii"))


def _drawn(script: str, files: list[Path], timeout: int | None = None) -> None:
    """Run a drawing script in its own process, with the limits of a CAD build."""
    from .cad_generation import _CAD_DEFAULT_MAX_MEMORY_MB, _cad_env_limit

    timeout = timeout or _TIMEOUT_S

    try:
        done = run_limited(
            [sys.executable, str(Path(__file__).with_name(script)), *map(str, files)],
            timeout=timeout, label="drawing", capture_output=True, stdin=subprocess.DEVNULL,
            memory_mb=_cad_env_limit("AIENG_CAD_MAX_MEMORY_MB", _CAD_DEFAULT_MAX_MEMORY_MB),
        )
    except subprocess.TimeoutExpired as exc:
        raise DrawingError(f"Drawing the part took longer than {timeout} s.") from exc
    if done.returncode:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise DrawingError(lines[-1].removeprefix("ValueError: ") if lines else "The drawing process failed.")


def assembly_guide(settings: Any, project_id: str, options: dict[str, Any]) -> dict[str, Any]:
    """Write drawings/assembly.pdf: the parts list, then a picture with its text for each of ``assembly_steps``.
    With ``exploded`` write drawings/exploded.pdf: one picture of all parts pulled apart, with item numbers and the parts list."""
    package, member, shown = _source(settings, project_id, {"title": options.get("title"), "parts_list": True,
                                                            "material": options.get("material")})
    with zipfile.ZipFile(package) as zf:
        content = zf.read(member)
        entities = json.loads(zf.read("geometry/topology_map.json")).get("entities") or []
    bodies = {name: e["bounding_box"] for e in entities if e.get("type") == "solid" and e.get("bounding_box")
              for name in (e.get("id"), e.get("name")) if name}
    parts = [{**part, "item": i} for i, part in enumerate(shown["parts"], 1)]
    left = {part["item"]: list(part["boxes"]) for part in parts}

    def taken(wanted: str, number: int) -> dict[str, Any]:
        name = wanted.strip().casefold()
        for part in parts:
            # "bolt_top" means bolt_top_1 .. bolt_top_4, also where the parts list counts them with other equal bolts.
            named = part["boxes"] if part["name"].casefold() == name else [
                bodies[b] for b in part["bodies"] if b in bodies
                and name in (b.casefold(), re.sub(r"[ _-]+\d+$", "", b.casefold()))]
            if named:
                free = [box for box in named if box in left[part["item"]]]
                if not free:
                    raise DrawingError(f"Step {number}: {wanted} is already fitted in an earlier step.")
                left[part["item"]] = [box for box in left[part["item"]] if box not in free]
                return {"item": part["item"], "name": part["name"] if len(free) == len(part["boxes"]) else wanted, "boxes": free}
        raise DrawingError(f"No part is called {wanted}. Parts here: {', '.join(p['name'] for p in parts)}.")

    steps = [{"text": str(one.get("text") or ""), "from": one.get("from"),
              "parts": [taken(str(name), i) for name in one.get("parts") or []]}
             for i, one in enumerate(options.get("assembly_steps") or [], 1)]
    if empty := [str(i) for i, one in enumerate(steps, 1) if not one["parts"]]:
        raise DrawingError(f"Step {', '.join(empty)} adds no part. Put its text into the step before.")
    if not steps and sum(part["quantity"] for part in parts) < 2:
        raise DrawingError("An exploded view needs at least two parts.")
    folder = _folder(settings, project_id)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aieng_guide_") as tmp:
        files = [Path(tmp) / name for name in ("model.step", "assembly.pdf", "info.json", "result.json")]
        files[0].write_bytes(content)
        files[2].write_text(json.dumps({"title": shown["title"], "date": date.today().isoformat(),
                                        "parts": parts, "steps": steps}), "utf-8")
        _drawn("assembly_guide.py", files)
        record = json.loads(files[3].read_text("utf-8"))
        pdf = folder / ("assembly.pdf" if steps else "exploded.pdf")
        try:
            pdf.write_bytes(files[1].read_bytes())
        except PermissionError as exc:
            raise DrawingError(f"{pdf.name} is open in another program; close it and try again.") from exc
    if steps and (missing := [part["name"] for part in parts if left[part["item"]]]):
        record["warnings"].append(f"In no step, so the worker never sees them fitted: {', '.join(missing)}.")
    return {**record, "pdf_path": str(pdf)}


def _fit_limits(shown: dict[str, Any]) -> list[str]:
    """The limits of each ISO 286 class in mm, as workshops look them up for the turner."""
    found = ((f, iso286(f["diameter_mm"], f.get("tolerance") or "")) for f in shown.get("fits") or [])
    texts = [f"{f['diameter_mm']:g} {f['tolerance']} = {at[1]:+.3f} / {at[0]:+.3f}" for f, at in found if at]
    return [f"Fits in mm: {'; '.join(texts)}"] if texts else []


def _only_in_notes(shown: dict[str, Any]) -> list[str]:
    """A length that a note gives with its tolerance, and the sheet without."""
    given = {round(f["diameter_mm"], 3) for f in shown.get("fits") or []}
    found = re.findall(r"(?<![\d.,+-])(\d+(?:[.,]\d+)?) ?(?:mm )?(± ?\d+(?:[.,]\d+)?)(?! ?[°%])", " ".join(shown.get("notes") or []))
    return [f"The notes give {size} {tolerance} as text. If it is a size or hole distance of this part, give it in fits "
            f"(diameter_mm {size}, tolerance {tolerance}); it then stands on the dimension."
            for size, tolerance in dict.fromkeys(found) if round(float(size.replace(",", ".")), 3) not in given]


def _stem(options: dict[str, Any]) -> str:
    """A part's drawing lies beside the drawing of the whole model."""
    part = re.sub(r"[^\w.-]+", "_", str(options.get("part") or "")).strip("._")
    return f"part-{part}" if part else "drawing"


def _folder(settings: Any, project_id: str) -> Path:
    return project_dir(settings, project_id) / "drawings"


def _saved(settings: Any, project_id: str) -> dict[str, Any] | None:
    try:
        return json.loads((_folder(settings, project_id) / "drawing.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None


def generate(settings: Any, project_id: str, options: dict[str, Any]) -> dict[str, Any]:
    """Write drawings/drawing.{pdf,dxf} from the current geometry and return what is on it."""
    options = {k: options[k] for k in OPTIONS if options.get(k)}
    package, member, shown = _source(settings, project_id, options)
    folder = _folder(settings, project_id)
    folder.mkdir(parents=True, exist_ok=True)
    stem = _stem(options)
    holes = folder / ("holes.csv" if stem == "drawing" else f"{stem}-holes.csv")
    test_sheet = folder / ("inspection.xlsx" if stem == "drawing" else f"{stem}-inspection.xlsx")
    with tempfile.TemporaryDirectory(prefix="aieng_drawing_") as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(package) as zf:
            (work / "model.step").write_bytes(zf.read(member))
        (work / "info.json").write_text(json.dumps({**shown, "notes": [*(shown.get("notes") or []), *_fit_limits(shown)], "date": date.today().isoformat()}), "utf-8")
        _drawn("drawing_sheet.py", [work / n for n in ("model.step", "drawing.dxf", "drawing.pdf", "info.json", "result.json")])
        record = {"options": options, "shown": shown, **json.loads((work / "result.json").read_text("utf-8"))}
        if rows := record.get("hole_table"):
            # Excel reads a CSV as UTF-8 only with the leading mark.
            with holes.open("w", encoding="utf-8-sig", newline="") as out:
                table = csv.DictWriter(out, fieldnames=list(rows[0]))
                table.writeheader()
                table.writerows(rows)
        record["warnings"] += _only_in_notes(shown)
        if options.get("inspection"):
            sizes = inspection_sheet.rows(record, shown.get("general_tolerance"))
            test_sheet.write_bytes(inspection_sheet.write(record, shown, sizes, pieces := int(options["inspection"])))
            record["inspection"] = {"rows": len(sizes), "pieces": pieces, "excel_works_out": "OK or NOT OK for every size and every whole piece"}
            if bare := [row["no"] for row in sizes if not row["limits"] and row.get("remark") != "Gauge"]:
                record["inspection"]["without_limits"] = bare
                if not shown.get("general_tolerance"):
                    record["warnings"].append("Most sizes have no limits: give general_tolerance, such as ISO 2768-m.")
            record.pop("numbered", None)
        (work / "drawing.json").write_text(json.dumps(record, indent=2), "utf-8")
        # The record goes last: until it is there, the old one still marks the files as out of date.
        for suffix in ("dxf", "pdf", "json"):
            name = f"{stem}.{suffix}"
            staged = folder / f".{name}.new"
            staged.write_bytes((work / f"drawing.{suffix}").read_bytes())
            try:
                os.replace(staged, folder / name)
            except PermissionError as exc:
                staged.unlink(missing_ok=True)
                raise DrawingError(f"{name} is open in another program; close it and try again.") from exc
    return {**record, "pdf_path": str(folder / f"{stem}.pdf"), "dxf_path": str(folder / f"{stem}.dxf"),
            **({"csv_path": str(holes)} if record.get("hole_table") else {}),
            **({"xlsx_path": str(test_sheet)} if record.get("inspection") else {})}


def current(settings: Any, project_id: str) -> dict[str, Any]:
    """The drawing of the geometry as it is now, remade only if something on it changed."""
    saved = _saved(settings, project_id)
    options = saved["options"] if saved else {}
    if saved and saved["shown"] == _source(settings, project_id, options)[2]:
        folder = _folder(settings, project_id)
        if all((folder / n).exists() for n in ("drawing.pdf", "drawing.dxf")):
            return {**saved, "pdf_path": str(folder / "drawing.pdf"), "dxf_path": str(folder / "drawing.dxf")}
    return generate(settings, project_id, options)


def follow_model(settings: Any, project_id: str) -> dict[str, Any] | None:
    """After a tool changed a project: bring its drawing along. None when nothing had to change."""
    try:
        saved = _saved(settings, project_id)
        sheets = {path.stem: json.loads(path.read_text("utf-8")) for path in sorted(_folder(settings, project_id).glob("part-*.json"))}
        now = _source(settings, project_id, {})[2]["geometry"] if sheets and not saved else None
        of_parts = [stem for stem, sheet in sheets.items() if sheet["shown"].get("geometry") != now]
    except DrawingError as exc:
        return {"status": "out_of_date", "message": f"The drawing still shows the model before this change: {exc}"}
    except HTTPException:  # not a project id; the tool itself has already said so
        return None
    if not saved:
        return {"status": "check_part_drawings", "message": "These drawings show the parts before this change. "
                f"Make those again whose part changed: {', '.join(of_parts)}."} if of_parts else None
    try:
        if saved["shown"] == _source(settings, project_id, saved["options"])[2]:
            return None
        made = generate(settings, project_id, saved["options"])
        return {"status": "updated", "pdf_path": made["pdf_path"], "not_dimensioned": made["not_dimensioned"]}
    except Exception as exc:  # noqa: BLE001 - the edit itself succeeded; say the drawing did not follow
        LOGGER.warning("drawing of %s not updated: %s", project_id, exc)
        return {"status": "out_of_date", "message": f"The drawing still shows the model before this change: {exc}"}
