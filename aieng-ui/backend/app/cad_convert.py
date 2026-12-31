"""CAD parts to STEP: OpenCASCADE checks both built-in and cadmpeg conversions."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import cad_import

PROGRAMS = {".sldprt": "SOLIDWORKS", ".ipt": "Inventor", ".prt": "NX or Creo", ".catpart": "CATIA V5", ".f3d": "Fusion",
            ".fcstd": "FreeCAD"}
VERSION = "0.7.19"
RELEASE = f"https://github.com/cadmpeg/cadmpeg/releases/tag/v{VERSION}"
_BUILDS = {("Windows", "x86_64"): "x86_64-pc-windows-msvc.zip", ("Linux", "x86_64"): "x86_64-unknown-linux-gnu.tar.xz",
           ("Linux", "aarch64"): "aarch64-unknown-linux-gnu.tar.xz", ("Darwin", "x86_64"): "x86_64-apple-darwin.tar.xz",
           ("Darwin", "aarch64"): "aarch64-apple-darwin.tar.xz"}
_DRAWN = {".sldprt", ".catpart"}  # files that hold the display mesh of their program
_SECONDS = 180


class CadConvertError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code, self.details = code, details


def plain_name(source: Path) -> Path:
    """The file name without the version that Creo adds, as in ``part.prt.5``."""
    return Path(re.sub(r"(?i)(\.prt)\.\d+$", r"\1", source.name))


def _programs() -> Path:
    """Where a user can unpack cadmpeg without setting anything."""
    return Path.home() / ".aieng" / "programs"


def _download() -> str:
    """The archive for this computer, or the release page if there is none."""
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    build = _BUILDS.get((platform.system(), machine))
    return f"{RELEASE.replace('/tag/', '/download/')}/cadmpeg-{build}" if build else RELEASE


def _command() -> str:
    name = "cadmpeg.exe" if os.name == "nt" else "cadmpeg"
    found = os.environ.get("AIENG_CADMPEG_CMD") or shutil.which("cadmpeg") or next(
        (str(path) for path in sorted(_programs().rglob(name)) if path.is_file()), None)
    if not found or not shutil.which(found):
        raise CadConvertError("cadmpeg_missing", (
            "Native CAD files are read by cadmpeg, a separate free program that is not installed. Ask the user before you "
            f"install it: version {VERSION} from {_download()} (about 70 to 160 MB). "
            f"Unpack it into {_programs()}, and then call this again. No restart is needed. "
            "A STEP file saved by the CAD program itself needs no cadmpeg."), version=VERSION, url=_download(), folder=str(_programs()))
    return found


def _run(command: list[str], what: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=_SECONDS,
                              stdin=subprocess.DEVNULL, cwd=Path(command[-1]).parent)
    except subprocess.TimeoutExpired as exc:
        raise CadConvertError("not_converted", f"{what} took longer than {_SECONDS} s and was stopped.") from exc


def _errors(report: Path) -> list[str]:
    """What cadmpeg itself reports as an error, wherever its report holds it."""
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("severity") in ("error", "blocking") and value.get("message"):
                found.append(str(value["message"])[:300])
            for part in value.values():
                walk(part)
        elif isinstance(value, list):
            for part in value:
                walk(part)

    try:
        walk(json.loads(report.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []
    return list(dict.fromkeys(found))


def to_step(source: Path) -> tuple[bytes, dict[str, Any]]:
    """The STEP file and its record. A result that other programs could not use raises ``CadConvertError``."""
    suffix = plain_name(source).suffix.lower()
    supported = PROGRAMS.keys() | cad_import.READABLE
    if not source.is_absolute() or suffix not in supported or not source.is_file():
        raise CadConvertError("bad_input", f"For the target step, source_path must be the absolute path of an existing part file: "
                                           f"{', '.join(sorted(supported))}. Assemblies are not read.")
    native = None
    errors = []
    with tempfile.TemporaryDirectory(prefix="aieng-cad-") as name:
        folder = Path(name)
        step, fixed, drawn, report = (folder / n for n in ("part.step", "fixed.step", "drawn.json", "report.json"))
        checker = [sys.executable, "-I", str(Path(__file__).with_name("step_check.py")), str(step), str(fixed)]
        if suffix in cad_import.READABLE:
            try:
                native = cad_import.convert_to_step(source, step, strict=True)
            except cad_import.CadImportError as exc:
                if suffix not in cad_import.FREECAD or not isinstance(exc, cad_import.CadReadError):
                    raise CadConvertError("not_converted", str(exc)) from exc
                step.unlink(missing_ok=True)
        if native is None:
            command = _command()
            ran = _run([command, "convert", str(source), "--reject-empty", "--report", str(report), "-o", str(step)], "Reading the file")
            errors = _errors(report)
            if ran.returncode or not step.is_file() or (suffix in cad_import.FREECAD and errors):
                reason = "; ".join(errors[:3]) or ran.stderr.strip()[-300:]
                raise CadConvertError("not_converted", f"cadmpeg could not turn this file into STEP: {reason}")
            if suffix in _DRAWN:
                _run([command, "dump", str(source), "-o", str(drawn)], "Reading the stored shape")
                if drawn.is_file():
                    checker.append(str(drawn))
        ran = _run(checker, "Checking the STEP file")
        try:
            if ran.returncode:
                raise ValueError
            check = json.loads(ran.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError) as exc:
            raise CadConvertError("not_converted", "The STEP file could not be checked, because OpenCASCADE stopped on it. "
                                                   f"It was not delivered. {ran.stderr.strip()[-200:]}") from exc
        if suffix in cad_import.READABLE and not check["problems"]:
            if check["loose_faces"] or check["repaired"]:
                check["problems"].append("The STEP file contains loose faces or needs repair.")
            if native and check["solids"] != native["solids"]:
                check["problems"].append("The number of solids changed during conversion.")
        if check["problems"]:
            raise CadConvertError("not_usable", (
                "The conversion was not delivered, because other programs could not rely on it: "
                f"{' '.join(check['problems'])} Ask the user for a STEP file saved by the CAD program itself."),
                problems=check["problems"])
        data = (fixed if check["repaired"] else step).read_bytes()
    return data, _record(source, check, errors, suffix, native)


def _record(source: Path, check: dict[str, Any], errors: list[str], suffix: str, native: dict | None) -> dict[str, Any]:
    near, warnings = check["neighbours"], list(native["notes"]) if native else []
    program = native["format"] if native else PROGRAMS[suffix]
    reader = "OpenCASCADE" if native else f"cadmpeg, tested with {VERSION}"
    checks = [{"check": "closed, valid solids without missing faces", "value": check["solids"]}]
    if "off_stored_mesh_mm" in check:
        checks.append({"check": "largest distance to the shape stored by the CAD program (mm)", "value": check["off_stored_mesh_mm"]})
    elif native:
        warnings.append("Check the size, volume and placement against the original. No independent mesh comparison was made.")
    else:
        warnings.append("This file holds no stored shape to compare with. Check the size, volume and look against the original.")
    if check["repaired"]:
        warnings.append("OpenCASCADE repaired the solids. Names and colours were lost.")
    if check["loose_faces"] > 0:
        warnings.append(f"{check['loose_faces']} faces belong to no solid.")
    for gap in near["gaps"][:20]:
        a, b = gap["solids"]
        warnings.append(f"Solids {a} and {b} are {gap['gap_mm']} mm apart near {gap['at']}. They will not be joined in an analysis.")
    for pair in near["overlaps"][:20]:
        a, b = pair["solids"]
        warnings.append(f"Solids {a} and {b} overlap by {pair['volume_mm3']} mm3.")
    unlisted = max(len(near["gaps"]) - 20, 0) + max(len(near["overlaps"]) - 20, 0)
    if unlisted:
        warnings.append(f"{unlisted} more pairs with a small gap or overlap are not listed.")
    if near["pairs_not_examined"]:
        warnings.append(f"{near['pairs_not_examined']} pairs of neighbouring solids were not examined for gaps and overlaps.")
    warnings += [f"cadmpeg reports: {e}" for e in errors[:5]]
    return {"target": "step", "source": {"name": source.name, "program": program, "read_by": reader},
            "part": {k: check[k] for k in ("solids", "faces", "size_mm", "volume_mm3")}, "checks": checks,
            "neighbours": {"touching": near["touching"], "gaps": len(near["gaps"]), "overlaps": len(near["overlaps"])},
            "not_carried": ["sketches, features and dimensions that can be edited", "materials", "drawings and tolerances"],
            "warnings": warnings}


def page(name: str, record: dict[str, Any]) -> str:
    part, near = record["part"], record["neighbours"]
    size = " x ".join(f"{v:g}" for v in part["size_mm"])
    lines = [f"# {name}", "", f"Converted from `{record['source']['name']}` ({record['source']['program']}). "
             "The file was checked with OpenCASCADE. It was not opened in another CAD program.", "",
             "| Part | |", "|---|---|", f"| Size (mm) | {size} |", f"| Volume (mm3) | {part['volume_mm3']:g} |",
             f"| Solids | {part['solids']} |", f"| Faces | {part['faces']} |",
             f"| Touching pairs of solids | {near['touching']} |", f"| Pairs with a small gap | {near['gaps']} |",
             f"| Overlapping pairs | {near['overlaps']} |", "", "## Checked", "",
             *(f"- {c['check']}: {c['value']}" for c in record["checks"]), "", "## Left out", "",
             *(f"- {v}" for v in record["not_carried"])]
    if record["warnings"]:
        lines += ["", "## Look at these", "", *(f"- {w}" for w in record["warnings"])]
    return "\n".join(lines) + "\n"
