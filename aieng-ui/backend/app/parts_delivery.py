"""Deliver a STEP assembly as local definitions and world placements."""

from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from . import cad_convert as cad
from .cad_convert import CadConvertError


def _strings(items: list) -> bool:
    return isinstance(items, list) and all(isinstance(item, str) for item in items)


def _validate(receipt: dict) -> None:
    if "problems" in receipt:
        if not _strings(receipt["problems"]):
            raise ValueError
        cad._require_usable(receipt)
    parts, placements = receipt["parts"], receipt["placements"]
    if not (_strings(receipt["warnings"]) and isinstance(parts, list) and isinstance(placements, list)
            and 1 <= len(parts) <= 64 and len(placements) <= 512):
        raise CadConvertError("not_converted", "Expected warnings and 1–64 STEP definitions with at most 512 placements.")
    counts = Counter()
    paths = set()
    for item in placements:
        path = item["path"]
        if not _strings(path) or not path or not all(path) or tuple(path) in paths:
            raise ValueError
        paths.add(tuple(path))
        counts[item["part"]] += 1
        matrix = np.asarray(item["matrix"])
        if matrix.shape != (3, 4) or matrix.dtype.kind not in "ifu" or not np.isfinite(matrix).all():
            raise ValueError
        rotation = matrix[:, :3].astype(float)
        if not (np.allclose(rotation.T @ rotation, np.eye(3), rtol=0, atol=1e-8)
                and np.linalg.det(rotation) > 0):
            raise ValueError
    for number, part in enumerate(parts, 1):
        key = f"P{number:03}"
        if (part["id"] != key or part["file"] != key + ".step" or not isinstance(part["name"], str)
                or type(part["quantity"]) is not int or part["quantity"] != counts.pop(key, None)):
            raise ValueError
    if counts:
        raise ValueError


def _draw(step: Path, projection: str, warnings: list[str]) -> list[Path]:
    info, result = step.with_suffix(".info"), step.with_suffix(".json")
    dxf, pdf = step.with_suffix(".dxf"), step.with_suffix(".pdf")
    info.write_text(json.dumps({"title": f"{step.stem} - DRAFT, NOT FOR RELEASE", "projection": projection}), "utf-8")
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


def _archive(folder: Path, receipt: dict, projection: str | None, warnings: list[str]) -> bytes:
    table = io.StringIO(newline="")
    writer = csv.writer(table)
    writer.writerow(["id", "name", "file", "quantity"])
    buffer = io.BytesIO()
    remaining = 64 << 20
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        def add(path: Path) -> None:
            nonlocal remaining
            if not path.is_file() or not (size := cad._regular(path).st_size):
                raise CadConvertError("not_converted", f"Missing or empty {path.name}. No package written.")
            remaining -= size
            if remaining < 0:
                raise CadConvertError("not_converted", "STEP and drawing files exceed 64 MiB total.")
            archive.write(path, path.name)

        for part in receipt["parts"]:
            name = part["name"]
            if name.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) or any(c in name for c in "\t\r\n\ufeff"):
                name = "'" + name
            writer.writerow([part["id"], name, part["file"], part["quantity"]])
            step = folder / part["file"]
            add(step)
            if projection:
                for drawing in _draw(step, projection, warnings):
                    add(drawing)
        archive.writestr("parts.csv", table.getvalue().encode("utf-8-sig"))
        archive.writestr("placements.json", json.dumps({"units": "mm", "parts": receipt["parts"],
                         "placements": receipt["placements"]}, allow_nan=False, indent=2))
    return buffer.getvalue()


def package(source: Path, projection: str | None) -> tuple[bytes, dict[str, Any]]:
    """Build the whole package before the caller creates a delivery folder."""
    if not source.is_absolute() or source.suffix.lower() not in (".step", ".stp") or not source.is_file():
        raise CadConvertError("bad_input", "For parts, give the absolute path of a .step or .stp assembly.")
    cad._regular(source)
    with tempfile.TemporaryDirectory(prefix="aieng-parts-") as tmp:
        step, folder = Path(tmp) / "assembly.step", Path(tmp) / "parts"
        folder.mkdir()
        with source.open("rb") as stream:
            data = stream.read(cad._BUNDLE_BYTES + 1)
        if not data or len(data) > cad._BUNDLE_BYTES:
            raise CadConvertError("bad_input", "Supply a nonempty STEP assembly of at most 16 MiB.")
        step.write_bytes(data)
        try:
            receipt = cad._checked([sys.executable, "-I", str(Path(__file__).with_name("step_check.py")),
                                    "--split", str(step), str(folder)])
            _validate(receipt)
            warnings = ["For review only, not for release. Verify geometry, counts and placement against the original.",
                        *receipt["warnings"]]
            if projection:
                if len(receipt["parts"]) > 8:
                    raise CadConvertError("bad_input", "Drawings support at most 8 definitions. No package written.")
                warnings.append(f"Draft PDF/DXF ({projection}): dimensions may be incomplete. DXF is not a cutting file.")
            data = _archive(folder, receipt, projection, warnings)
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise CadConvertError("not_converted", "Invalid STEP split or drawing report. No package written.") from exc
    return data, {"target": "parts", "source": {"name": source.name, "program": "STEP", "read_by": "OpenCASCADE"},
                  "parts": receipt["parts"], "placement_count": len(receipt["placements"]),
                  "parts_projection": projection, "warnings": warnings,
                  "not_carried": ["assembly mates, constraints and colours", "editable history and PMI",
                                  "materials, tolerances, finishes, supplier numbers and original drawings"]}


def page(name: str, record: dict) -> str:
    """Explain how to match the delivered STEP files to occurrences."""
    return "\n".join([f"# {name} — STEP assembly parts", "",
                      "One local STEP per definition. IDs are local to this ZIP, not supplier numbers.",
                      "parts.csv gives total quantities. Formula-like names are prefixed with an apostrophe.",
                      "placements.json preserves names. Match placement.part to parts[].id; path identifies the occurrence.",
                      "Each 3×4 world matrix maps local [x, y, z, 1]ᵀ to assembly XYZ in mm. Do not compose again.",
                      "", "Not carried: " + "; ".join(record["not_carried"]) + ".", "",
                      *(f"- {line}" for line in record["warnings"]), ""])
