"""Deliver a STEP assembly as local definitions and world placements."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from . import cad_convert as cad
from . import sheet_metal
from .cad_convert import CadConvertError

_PART_IDS = {f"P{i:03}" for i in range(1, 65)}


def _strings(items: list) -> bool:
    return isinstance(items, list) and all(isinstance(item, str) for item in items)


def _by_path(placements: list) -> dict:
    if not isinstance(placements, list) or len(placements) > 512:
        raise ValueError
    paths = {}
    for item in placements:
        path = item["path"]
        if (not _strings(path) or not path or not all(path) or tuple(path) in paths
                or item["part"] not in _PART_IDS):
            raise ValueError
        paths[tuple(path)] = item
        matrix = np.asarray(item["matrix"])
        if (matrix.shape != (3, 4) or matrix.dtype.kind not in "ifu" or not np.isfinite(matrix).all()
                or any(isinstance(x, bool) for row in item["matrix"] for x in row)):
            raise ValueError
        rotation = matrix[:, :3].astype(float)
        if not (np.allclose(rotation.T @ rotation, np.eye(3), rtol=0, atol=1e-8)
                and np.linalg.det(rotation) > 0):
            raise ValueError
    return paths


def _validate_changes(changes: list, parts: dict, placements: dict) -> None:
    if not isinstance(changes, list) or len(changes) > 128:
        raise ValueError
    names = {}
    ids = {"before": set(), "after": set()}
    paths = {"before": set(), "after": set()}
    for change in changes:
        name, kind = change["name"], change["kind"]
        if not isinstance(name, str) or kind not in ("added", "removed", "modified", "quantity", "placement", "unpaired"):
            raise ValueError
        if kind == "unpaired":
            if not (change["before"] or change["after"]) or names.get(name) not in (None, "unpaired"):
                raise ValueError
        elif not name.strip() or name in names:
            raise ValueError
        names[name] = kind
        for side, absent in (("before", "added"), ("after", "removed")):
            group = _by_path(change[side])
            change[side + "_count"] = len(group)
            if kind == "unpaired" and not group:
                continue
            if kind == absent:
                if group:
                    raise ValueError
                continue
            keys = {item["part"] for item in group.values()}
            if len(keys) != 1 or keys & ids[side] or paths[side].intersection(group):
                raise ValueError
            ids[side].update(keys)
            paths[side].update(group)
            if len(paths[side]) > 512:
                raise ValueError
            if side == "after" and kind == "modified":
                part = parts.pop(keys.pop())
                if part["name"] != name or part["quantity"] != len(group):
                    raise ValueError
                if any(placements[path] != item for path, item in group.items()):
                    raise ValueError
        same_count = change["before_count"] == change["after_count"]
        if (kind == "placement" and not same_count) or (kind == "quantity" and same_count):
            raise ValueError
    if parts:
        raise ValueError


def _validate(receipt: dict, delta: bool) -> None:
    if delta and len(json.dumps(receipt, allow_nan=False)) > 4 << 20:
        raise ValueError
    if "problems" in receipt:
        if not _strings(receipt["problems"]):
            raise ValueError
        cad._require_usable(receipt)
    parts = receipt["parts"]
    if not (_strings(receipt["warnings"]) and isinstance(parts, list) and len(parts) <= 64 and (parts or delta)
            and isinstance(receipt["placements"], list) and len(receipt["placements"]) <= 512):
        minimum = 0 if delta else 1
        raise CadConvertError("not_converted", f"Expected warnings and {minimum}–64 STEP definitions with at most 512 placements.")
    placements = _by_path(receipt["placements"])
    counts = Counter(item["part"] for item in placements.values())
    for number, part in enumerate(parts, 1):
        key = part["id"] if delta else f"P{number:03}"
        if (part["id"] != key or part["file"] != key + ".step" or not isinstance(part["name"], str)
                or type(part["quantity"]) is not int or part["quantity"] != counts.pop(key, None)):
            raise ValueError
    if counts:
        raise ValueError
    if delta:
        _validate_changes(receipt["changes"], {part["id"]: part for part in parts}, placements)


def _draw(step: Path, projection: str, warnings: list[str], revision: str | None) -> list[Path]:
    info, result = step.with_suffix(".info"), step.with_suffix(".json")
    dxf, pdf = step.with_suffix(".dxf"), step.with_suffix(".pdf")
    number = f"{step.stem}-{revision}" if revision else step.stem
    fields = {"title": f"{number} - DRAFT, NOT FOR RELEASE", "projection": projection}
    if revision:
        fields.update(drawing_number=number, revision=revision)
    info.write_text(json.dumps(fields), "utf-8")
    done = cad._run([sys.executable, "-I", str(Path(__file__).with_name("drawing_sheet.py")),
                     *map(str, (step, dxf, pdf, info, result))], f"Drawing {step.stem}")
    if done.returncode or not result.is_file():
        raise CadConvertError("not_converted", f"Could not draw {step.stem}. No package written.")
    report = json.loads(result.read_text("utf-8"))
    if report["projection"] != projection or not _strings(report["warnings"]) or not _strings(report["not_dimensioned"]):
        raise ValueError
    warnings.extend(f"{step.stem}: {line}" for line in report["warnings"])
    if report["not_dimensioned"]:
        warnings.append(f"{step.stem} not dimensioned: " + "; ".join(report["not_dimensioned"]))
    return [dxf, pdf]


def _mappings(parts: list[dict], requests: list[dict]) -> dict[str, dict]:
    counts = Counter(part["name"] for part in parts)
    mappings = {}
    stems = set()
    for index, item in enumerate(requests, 1):
        prefix = f"Supplier mapping {index}: "
        if not isinstance(item, dict) or item.keys() - {"name", "part_number", "revision", "pdf", "flat", "k_factor"}:
            raise CadConvertError("bad_input", prefix + "use name, part_number, revision and optionally pdf, flat, k_factor.")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or counts[name] != 1 or name in mappings:
            raise CadConvertError("bad_input", prefix + "use an exact, unique STEP definition name once. Check parts in a plain export.")
        for key in ("part_number", "revision"):
            label = item.get(key)
            if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", label):
                raise CadConvertError("bad_input", prefix + key + " must start with a letter or digit; use 1–48 ASCII letters, digits, _ or -.")
        stem = f"{item['part_number']}_rev-{item['revision']}"
        if stem.lower() in stems:
            raise CadConvertError("bad_input", prefix + "choose distinct part numbers and revisions to avoid filename collisions.")
        stems.add(stem.lower())
        if not isinstance(item.get("flat", False), bool) or ("k_factor" in item and not item.get("flat")):
            raise CadConvertError("bad_input", prefix + "flat must be boolean; k_factor requires flat=true.")
        if "pdf" in item:
            pdf = item["pdf"]
            if (not isinstance(pdf, dict) or pdf.keys() != {"path", "part_number", "revision", "sha256"}
                    or not all(isinstance(value, str) for value in pdf.values())
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", pdf["sha256"])):
                raise CadConvertError("bad_input", prefix + "provide pdf path, part_number, revision and 64 hex digits of sha256.")
        mappings[name] = dict(item, stem=stem)
    return mappings


def _original(item: dict) -> bytes:
    pdf = item["pdf"]
    if any(pdf[key] != item[key] for key in ("part_number", "revision")):
        raise ValueError("Check the original PDF part number and revision against the mapping.")
    path = Path(pdf["path"])
    if (not path.is_absolute() or path.suffix.lower() != ".pdf" or ":" in str(path)[len(path.drive):]
            or path.drive.startswith("\\\\") or "\x00" in pdf["path"]):
        raise ValueError("Supply the absolute local path of a regular .pdf file.")
    limit = 16 << 20
    try:
        if cad._regular(path).st_size > limit:
            raise ValueError("Supply a PDF of at most 16 MiB.")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except (OSError, CadConvertError) as exc:
        raise ValueError("Supply a readable, regular, unlinked PDF.") from exc
    if len(data) > limit or not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        raise ValueError("Supply a PDF with header and end marker, at most 16 MiB.")
    if hashlib.sha256(data).hexdigest() != pdf["sha256"].lower():
        raise ValueError("PDF SHA-256 mismatch. Confirm the selected revision and its trusted digest.")
    return data


def _archive(folder: Path, receipt: dict, projection: str | None, warnings: list[str],
             mappings: dict[str, dict], manifest: dict | None, revision: str | None) -> bytes:
    table = io.StringIO(newline="")
    writer = csv.writer(table)
    writer.writerow(["id", "name", "file", "quantity"])
    buffer = io.BytesIO()
    remaining = 64 << 20
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        def reserve(size: int) -> None:
            nonlocal remaining
            remaining -= size
            if remaining < 0:
                raise CadConvertError("not_converted", "STEP and drawing files exceed 64 MiB total.")

        def add(path: Path, filename: str) -> None:
            if not path.is_file() or not (size := cad._regular(path).st_size):
                raise CadConvertError("not_converted", f"Missing or empty {path.name}. No package written.")
            reserve(size)
            archive.write(path, filename)

        if revision:
            archive.writestr("changes.json", json.dumps({"units": "mm", "revision": revision,
                             "changes": receipt["changes"]}, allow_nan=False, indent=2))
        for part in receipt["parts"]:
            name = part["name"]
            step = folder / part["file"]
            item = mappings.get(name)
            stem = item["stem"] if item else part["id"]
            if revision:
                stem += "-" + revision
            part["file"] = stem + ".step"
            if name.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) or any(c in name for c in "\t\r\n\ufeff"):
                name = "'" + name
            writer.writerow([part["id"], name, part["file"], part["quantity"]])
            add(step, part["file"])
            entry = part.copy()
            if projection:
                entry["drafts"] = []
                for drawing in _draw(step, projection, warnings, revision):
                    filename = stem + "_draft" + drawing.suffix if manifest is not None else stem + drawing.suffix
                    add(drawing, filename)
                    entry["drafts"].append(filename)
            if manifest is None:
                continue
            manifest["parts"].append(entry)
            missing = manifest["missing"]
            if not item:
                missing.append(f"{stem}: supply part_number and revision using its unique STEP name.")
                continue
            entry.update(part_number=item["part_number"], revision=item["revision"])
            if "pdf" in item:
                try:
                    original = _original(item)
                except ValueError as exc:
                    missing.append(f"{stem} original PDF: {exc}")
                else:
                    reserve(len(original))
                    entry["original_pdf"] = stem + "_original.pdf"
                    entry["sha256"] = item["pdf"]["sha256"].lower()
                    archive.writestr(entry["original_pdf"], original)
            if item.get("flat"):
                if item.get("k_factor") is None:
                    missing.append(f"{stem} flat: supply the workshop k_factor from 0 to 1.")
                    continue
                try:
                    flat, report = sheet_metal.to_flat(step, item["k_factor"])
                except (CadConvertError, OSError) as exc:
                    missing.append(f"{stem} flat: {exc}")
                    continue
                if not flat:
                    missing.append(f"{stem} flat: empty DXF. Check the sheet geometry.")
                    continue
                reserve(len(flat))
                entry.update(flat=stem + "_flat.dxf", k_factor=item["k_factor"])
                archive.writestr(entry["flat"], flat)
                warnings.extend(f"{stem} flat: {line}" for line in report["warnings"])
                warnings.append(f"{stem} flat omits " + "; ".join(report["not_carried"]) + ".")
        if manifest is not None:
            if manifest["missing"]:
                warnings.append("Partial review package. Missing requirements (supplier.json):")
                warnings.extend(manifest["missing"])
            manifest["warnings"] = warnings
            archive.writestr("supplier.json", json.dumps(manifest, indent=2))
        if receipt["parts"]:
            archive.writestr("parts.csv", table.getvalue().encode("utf-8-sig"))
            archive.writestr("placements.json", json.dumps({"units": "mm", "parts": receipt["parts"],
                             "placements": receipt["placements"]}, allow_nan=False, indent=2))
    return buffer.getvalue()


def _copy(source: Path, step: Path) -> None:
    if not source.is_absolute() or source.suffix.lower() not in (".step", ".stp") or not source.is_file():
        raise CadConvertError("bad_input", "For parts, give the absolute path of a .step or .stp assembly.")
    cad._regular(source)
    with source.open("rb") as stream:
        data = stream.read(cad._BUNDLE_BYTES + 1)
    if not data or len(data) > cad._BUNDLE_BYTES:
        raise CadConvertError("bad_input", "Supply a nonempty STEP assembly of at most 16 MiB.")
    step.write_bytes(data)


def package(source: Path, projection: str | None, supplier_parts: list[dict] | None = None,
            *, previous_step: str | None = None, revision: str | None = None) -> tuple[bytes, dict[str, Any]]:
    """Build the whole package before the caller creates a delivery folder."""
    if previous_step is not None or revision is not None:
        if supplier_parts is not None:
            raise CadConvertError("bad_input", "Use supplier_parts separately from previous_step and revision.")
        if previous_step is None or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,15}", revision or ""):
            raise CadConvertError("bad_input", "Supply previous_step and a revision matching [A-Za-z0-9][A-Za-z0-9_-]{0,15}.")
    with tempfile.TemporaryDirectory(prefix="aieng-parts-") as tmp:
        step, folder = Path(tmp) / "assembly.step", Path(tmp) / "parts"
        folder.mkdir()
        _copy(source, step)
        mode = ["--split"]
        if previous_step is not None:
            old = Path(tmp) / "previous.step"
            _copy(Path(previous_step), old)
            mode = ["--changes", str(old)]
        try:
            receipt = cad._checked([sys.executable, "-I", str(Path(__file__).with_name("step_check.py")),
                                    *mode, str(step), str(folder)])
            _validate(receipt, revision is not None)
            if revision and {p.name for p in folder.iterdir()} != {p["file"] for p in receipt["parts"]}:
                raise ValueError
            warnings = ["For review only, not for release. Verify geometry, counts and placement against the original.",
                        *receipt["warnings"]]
            if projection and receipt["parts"]:
                if len(receipt["parts"]) > 8:
                    raise CadConvertError("bad_input", "Drawings support at most 8 definitions. No package written.")
                warnings.append(f"Draft PDF/DXF ({projection}): dimensions may be incomplete. DXF is not a cutting file.")
            extra = {}
            if revision:
                extra.update(revision=revision, changes=receipt["changes"])
                if any(change["kind"] == "unpaired" for change in receipt["changes"]):
                    warnings.append("Which unpaired definitions in changes.json correspond? Confirm before release; "
                                    "no files were exported for them.")
            mappings = {}
            if supplier_parts is not None:
                mappings = _mappings(receipt["parts"], supplier_parts)
                extra["supplier_manifest"] = {"parts": [], "missing": []}
                warnings.append("Check supplier.json against the order. PDF SHA-256 binds selected bytes only; "
                                "verify each original's title block, part number and revision yourself.")
            data = _archive(folder, receipt, projection, warnings, mappings, extra.get("supplier_manifest"), revision)
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise CadConvertError("not_converted", "Invalid STEP split or drawing report. No package written.") from exc
    return data, {"target": "parts", "source": {"name": source.name, "program": "STEP", "read_by": "OpenCASCADE"},
                  "parts": receipt["parts"], "placement_count": len(receipt["placements"]),
                  "parts_projection": projection, "warnings": warnings, **extra,
                  "not_carried": ["assembly mates, constraints and colours", "editable history and PMI",
                                  "materials, tolerances, finishes" if supplier_parts is not None else
                                  "materials, tolerances, finishes, supplier numbers and original drawings"]}


def page(name: str, record: dict) -> str:
    """Explain how to match the delivered STEP files to occurrences."""
    lines = [f"# {name} — STEP assembly parts", ""]
    if "revision" in record:
        lines.extend(["changes.json: before and after list all occurrences. IDs are local to each assembly.",
                      "Only existing definitions with modified geometry have files."
                      if record["parts"] else "Manifest only: no confirmed geometry changes to export."])
    if record["parts"]:
        lines.extend(["One local STEP per definition. IDs are local to this ZIP, not supplier numbers.",
                      "parts.csv gives total quantities. Formula-like names are prefixed with an apostrophe.",
                      "placements.json preserves names. Match placement.part to parts[].id; path identifies the occurrence."])
    return "\n".join([*lines,
                      "Each 3×4 world matrix maps local [x, y, z, 1]ᵀ to assembly XYZ in mm. Do not compose again.",
                      "", "Not carried: " + "; ".join(record["not_carried"]) + ".", "",
                      *(f"- {line}" for line in record["warnings"]), ""])
