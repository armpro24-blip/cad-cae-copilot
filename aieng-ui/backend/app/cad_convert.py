"""CAD parts and flat assemblies to STEP, checked by OpenCASCADE."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path, PureWindowsPath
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


def _checked(checker: list[str]) -> dict:
    ran = _run(checker, "Checking the STEP file")
    try:
        if ran.returncode:
            raise ValueError
        check = json.loads(ran.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise CadConvertError("not_converted", "The STEP file could not be checked, because OpenCASCADE stopped on it. "
                                               f"It was not delivered. {ran.stderr.strip()[-200:]}") from exc
    return check


def _require_usable(check: dict) -> None:
    if check["problems"]:
        raise CadConvertError("not_usable", (
            "The conversion was not delivered, because other programs could not rely on it: "
            f"{' '.join(check['problems'])} Ask the user for a STEP file saved by the CAD program itself."),
            problems=check["problems"])


_REBUILD = """
import json
import math
from pathlib import Path
import FreeCAD as App
import Part

def bores(shape, box):
    planes = 0
    areas = {}
    axis = 2  # Default for uncut stock.
    for face in shape.Faces:
        surface = face.Surface
        if isinstance(surface, Part.Plane):
            planes += 1
        elif isinstance(surface, Part.Cylinder):
            direction = tuple(abs(v) for v in surface.Axis).index(1)
            if areas and direction != axis:
                raise ValueError("Mixed bore axes")
            axis = direction
            center = tuple(v for i, v in enumerate(surface.Center) if i != axis)
            key = (*center, 2 * surface.Radius)
            areas[key] = areas.get(key, 0) + face.Area
        else:
            raise ValueError("Unsupported face")
    if planes != 6 or len(areas) > 32:
        raise ValueError("Unsupported stock")
    # STEP may split a bore into several faces. Exclude open notches and intersecting cuts.
    height = (box.XLength, box.YLength, box.ZLength)[axis]
    for (_, _, diameter), area in areas.items():
        if not math.isclose(area, math.pi * diameter * height):
            raise ValueError("Incomplete bore")
    return axis, sorted(areas)

root = Path.cwd()
source = Part.read(str(root / "solid.brep"))
box = source.optimalBoundingBox(False, False)
doc = App.newDocument()
stock = doc.addObject("Part::Box", "Stock")
stock.Length, stock.Width, stock.Height = box.XLength, box.YLength, box.ZLength
stock.Placement = App.Placement(App.Vector(box.XMin, box.YMin, box.ZMin), App.Rotation())
tip = stock
axis, holes = bores(source, box)
normal = (App.Vector(1, 0, 0), App.Vector(0, 1, 0), App.Vector(0, 0, 1))[axis]
rotation = App.Rotation(App.Vector(0, 0, 1), normal)
dimension = ("Length", "Width", "Height")[axis]
for u, v, diameter in holes:
    tool = doc.addObject("Part::Cylinder", "Hole")
    tool.Radius = diameter / 2
    base = [u, v]
    base.insert(axis, (box.XMin, box.YMin, box.ZMin)[axis])
    tool.Placement = App.Placement(App.Vector(*base), rotation)
    tool.setExpression("Height", "Stock." + dimension)
    cut = doc.addObject("Part::Cut", "Cut")
    cut.Base, cut.Tool = tip, tool
    tip.Visibility = tool.Visibility = False
    tip = cut
doc.recompute()
path = str(root / "part.FCStd")
name = tip.Name
doc.saveAs(path)
App.closeDocument(doc.Name)
doc = App.openDocument(path)
doc.recompute()
shape = doc.getObject(name).Shape
bounds = shape.optimalBoundingBox(False, False)
if (not shape.isValid() or len(shape.Solids) != 1
        or any(abs(getattr(box, k) - getattr(bounds, k)) > 1e-6
               for k in ("XMin", "YMin", "ZMin", "XLength", "YLength", "ZLength"))
        or abs(shape.Volume - source.Volume) > source.Volume * 1e-9
        or source.cut(shape).Solids or shape.cut(source).Solids):
    raise ValueError("Shape mismatch")
measured_axis, measured = bores(shape, bounds)
if (measured_axis != axis or len(measured) != len(holes)
        or any(math.dist(a, b) > 1e-6 for a, b in zip(measured, holes))):
    raise ValueError("Bore mismatch")
version = ".".join(App.Version()[:3])
(root / "checked.json").write_text(json.dumps([axis, shape.Volume, version, measured], allow_nan=False))
"""


def _program_files() -> Path:
    """System Program Files, not a caller-supplied environment path."""
    import ctypes

    path = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x26, None, 0, path) != 0:
        raise OSError("Program Files unavailable")
    root = Path(path.value)
    if not root.is_absolute() or root.drive.startswith("\\"):
        raise OSError("Program Files is not local")
    return root


def _standard_freecad() -> list[Path]:
    if os.name == "nt":
        return [p / "bin" / "FreeCADCmd.exe" for p in _program_files().iterdir()
                if re.fullmatch(r"FreeCAD(?: [0-9]+(?:\.[0-9]+)*)?", p.name, re.I)]
    if sys.platform == "darwin":
        return [Path("/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd")]
    return [Path("/usr/bin/freecadcmd"), Path("/usr/local/bin/freecadcmd")]


def _installed(path: Path) -> bool:
    """Missing is fine; an uncertain candidate must block automatic selection."""
    try:
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or os.name != "nt" and (info.st_uid or info.st_mode & 0o022)):
                raise OSError("Untrusted installation path")
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.access(path, os.X_OK):
        raise OSError("Not an executable")
    return True


def _freecad_command() -> tuple[Path | None, str]:
    ask = "Which trusted FreeCADCmd executable should I use? Provide its absolute path for FREECAD_CMD."
    if "FREECAD_CMD" in os.environ:
        path = Path(os.environ["FREECAD_CMD"])
        if (path.is_absolute() and not path.drive.startswith("\\")
                and path.name.lower() == ("freecadcmd.exe" if os.name == "nt" else "freecadcmd")
                and path.is_file() and os.access(path, os.X_OK)):
            return path, ""
        return None, f"Invalid FREECAD_CMD. {ask}"

    try:
        found = [p for p in _standard_freecad() if _installed(p)]
    except OSError:
        return None, f"Could not verify a standard FreeCADCmd installation. {ask}"
    if len(found) == 1:
        return found[0], ""
    reason = "Multiple standard FreeCADCmd installations found." if found else "No standard FreeCADCmd installation found."
    return None, f"{reason} {ask}"


def _freecad(command: Path, folder: Path, script: str) -> None:
    """Only fixed local code and scratch data, never a user document or macro."""
    path = folder / "rebuild.py"
    path.write_text(script, encoding="utf-8")
    args, options = _freecad_launch(command, folder, path)
    subprocess.run(args, **options, capture_output=True, timeout=_SECONDS, check=True)


def _freecad_launch(command: Path, folder: Path, path: Path):
    """Use a private profile and fixed script for either FreeCAD executable."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "FREECAD"))}
    for key in ("FREECAD_USER_HOME", "FREECAD_USER_DATA", "FREECAD_USER_TEMP", "HOME", "USERPROFILE",
                "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "TEMP", "TMP", "TMPDIR"):
        env[key] = str(folder)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS if os.name == "nt" else 0
    # Safe mode alone still loads system Mod/*/Init.py, including third-party bridges.
    modules = command.parent.parent / "Mod"
    disabled = []
    if modules.is_dir():
        for module in modules.iterdir():
            if module.name != "Part" and module.is_dir():
                disabled.extend(["--disable-addon", module.name])
    args = [str(command), "--safe-mode", *disabled, "-u", str(folder / "user.cfg"),
            "-s", str(folder / "system.cfg"), str(path)]
    return args, dict(cwd=folder, env=env, stdin=subprocess.DEVNULL, creationflags=flags)


def _bore_checks(holes, label, axis=2):
    values = {}
    u, v = "XYZ".replace("XYZ"[axis], "")
    for i, hole in enumerate(holes, 1):
        for dimension, value in zip((f"centre {u}", f"centre {v}", "diameter"), hole):
            values[f"bore {i} {dimension}"] = value
    if len(holes) == 2:
        values["bore pitch"] = math.dist(holes[0][:2], holes[1][:2])
    return [{"check": f"{label} {key} (mm)", "value": value} for key, value in values.items()]


def _rectangular_patterns(sites):
    """Report unambiguous groups of four complete cylindrical walls, not thread sizes."""
    groups = {}
    for axis, diameter, low, high, center in sites:
        groups.setdefault((axis, diameter, low, high), set()).add(center)
    for (axis, diameter, low, high), centers in sorted(groups.items()):
        if len(centers) != 4:
            continue
        u, v = (sorted(set(coords)) for coords in zip(*centers))
        if len(u) != 2 or len(v) != 2:
            continue
        normal = "XYZ"[axis]
        a, b = "XYZ".replace(normal, "")
        label = f"STEP four bore walls {normal}={low:g}..{high:g}, diameter {diameter:g} mm"
        for direction, (start, end) in ((a, u), (b, v)):
            yield {"check": f"{label} centre {direction} (mm)", "value": (start + end) / 2}
            yield {"check": f"{label} pitch {direction} (mm)", "value": end - start}


def _local_bores(solid: Path, record: dict) -> None:
    """Keep through-stock Z checks separate from patterns of possibly blind walls."""
    from .step_bore import _sites, solid_faces
    from .step_check import _integrated_volume

    shape = cad_import._read_brep(solid)
    record["part"]["volume_mm3"] = round(_integrated_volume(shape), 6)
    faces = solid_faces([shape])
    sites = _sites(faces)
    record["checks"].extend(_rectangular_patterns(sites))
    holes = sorted((*xy, diameter) for axis, diameter, low, high, xy in sites
                   if axis == 2 and abs(high - low - record["part"]["size_mm"][2]) <= 1e-4)
    if 0 < len(holes) <= 32:
        record["checks"].extend(_bore_checks(holes, "STEP"))


def to_freecad(source: Path) -> tuple[bytes, dict[str, Any]]:
    """Rebuild STEP stock, or return the unchanged checked STEP with a reason."""
    if not source.is_absolute() or source.suffix.lower() not in {".step", ".stp"} or not source.is_file():
        raise CadConvertError("bad_input", "For freecad, source_path must be the absolute path of an existing .step or .stp file.")
    with tempfile.TemporaryDirectory(prefix="aieng-stock-") as name:
        folder = Path(name)
        step, solid = folder / "part.step", folder / "solid.brep"
        shutil.copyfile(source, step)
        check = _checked([sys.executable, "-I", str(Path(__file__).with_name("step_check.py")), "--stock", str(step), str(solid)])
        _require_usable(check)
        record = _record(source, check, [], source.suffix, {"format": "STEP", "notes": []})
        with step.open("rb") as stream:
            record["checks"].append({"check": "STEP SHA-256", "value": hashlib.file_digest(stream, "sha256").hexdigest()})
        command, reason = _freecad_command()
        if not solid.is_file():
            reason = f"Rebuilding requires one solid without loose geometry. {reason}".rstrip()
        elif command is not None:
            try:
                _freecad(command, folder, _REBUILD)
                axis, volume, version, measured = json.loads((folder / "checked.json").read_text())
                data = (folder / "part.FCStd").read_bytes()
            except (OSError, ValueError, subprocess.SubprocessError):
                reason = "FreeCAD could not verify an axis-aligned box with optional through holes parallel to one axis."
            else:
                record["target"] = "freecad"
                record["part"]["volume_mm3"] = volume
                record["checks"].extend([
                    {"check": "FreeCAD version", "value": version},
                    {"check": "Reopened in FreeCAD: size, placement and volume match; no solids in either difference",
                     "value": "passed"},
                    {"check": "Editable Stock box; through cuts (edit Hole radius or placement)", "value": len(measured)}])
                record["checks"].extend(_bore_checks(measured, "Reopened", axis))
                record["not_carried"][0] = "original sketches, feature history and design constraints"
                record["warnings"] = ["These are new features, not recovered design intent. Hole positions are absolute."]
                return data, record
        if solid.is_file():
            try:
                _local_bores(solid, record)
            except Exception:
                record["warnings"].append("Local bore measurement unavailable. Check dimensions in the STEP file.")
        record["warnings"].insert(0, f"STEP only; no editable FreeCAD file. {reason}")
        return step.read_bytes(), record


_ASSEMBLIES = {".catproduct": ".catpart", ".sldasm": ".sldprt"}
_BUNDLE_BYTES = 16 << 20


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise CadConvertError("bad_input", f"Not a regular, unlinked assembly file: {path.name}.")
    return info


def _validate_envelope(report: dict) -> None:
    if not isinstance(report, dict):
        raise ValueError
    for key in ("problems",) if "problems" in report else ("warnings", "retained"):
        items = report[key]
        if not isinstance(items, list) or not all(isinstance(s, str) and s.strip() for s in items):
            raise ValueError
    if "problems" in report:
        if not report["problems"]:
            raise ValueError
        raise CadConvertError("not_usable", "No envelope delivered. " + " ".join(report["problems"]),
                              problems=report["problems"])
    counts = ("input_solids", "output_solids", "filled_shells")
    if set(report) != {*counts, "bounds_mm", "retained", "warnings"} or any(type(report[k]) is not int for k in counts):
        raise ValueError
    before, after, filled = (report[k] for k in counts)
    if not 1 <= after <= before or filled < 0 or (before == after and not filled):
        raise ValueError
    bounds = report["bounds_mm"]
    if (not isinstance(bounds, list) or len(bounds) != 6
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in bounds)
            or any(bounds[i] >= bounds[i + 3] for i in range(3))):
        raise ValueError


def to_envelope(source: Path) -> tuple[bytes, dict[str, Any]]:
    """Return only a checked, simplified STEP exterior and its delivery record."""
    if not source.is_absolute() or source.suffix.lower() not in {".step", ".stp"} or not source.is_file():
        raise CadConvertError("bad_input", "For envelope, give the absolute path of an existing .step or .stp file.")
    info = _regular(source)
    with source.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise CadConvertError("bad_input", "STEP file changed while opening.")
        data = stream.read(_BUNDLE_BYTES + 1)
    if not 0 < len(data) <= _BUNDLE_BYTES:
        raise CadConvertError("bad_input", "Supply a nonempty STEP file of at most 16 MiB.")
    with tempfile.TemporaryDirectory(prefix="aieng-envelope-") as tmp:
        step, output = Path(tmp) / "source.step", Path(tmp) / "envelope.step"
        step.write_bytes(data)
        try:
            report = _checked([sys.executable, "-I", str(Path(__file__).with_name("step_check.py")),
                               "--envelope", str(step), str(output)])
            _validate_envelope(report)
            if not output.is_file() or not 0 < _regular(output).st_size <= _BUNDLE_BYTES:
                raise ValueError
            result = output.read_bytes()
            if (result == data or not result.startswith(b"ISO-10303-21;")
                    or not result.rstrip().endswith(b"END-ISO-10303-21;")):
                raise ValueError
        except (KeyError, ValueError, RecursionError, OverflowError) as exc:
            raise CadConvertError("not_converted", "Missing or invalid envelope report or STEP output (16 MiB limit).") from exc
    report["warnings"].extend([
        "Open details such as bores and mounting faces remain. This is not automatic IP removal. Review before sharing.",
        "For exterior reference only, not for FEA or mass calculations."])
    return result, {"target": "envelope", "source": {"name": source.name, "program": "STEP", "read_by": "OpenCASCADE"},
                    "not_carried": ["assembly metadata, mates, materials and colours"], **report}


def _bundle(source: Path, folder: Path) -> tuple[Path, list[Path]]:
    """Copy only flat, bounded native inputs. Never extract paths or use paths from CAD records."""
    paths = {}
    remaining = _BUNDLE_BYTES

    def copy(name, stream):
        nonlocal remaining
        if (not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_. ()-]{0,119}", name)
                or Path(name).suffix.lower() not in _ASSEMBLIES.keys() | _DRAWN or PureWindowsPath(name).is_reserved()):
            raise CadConvertError("bad_input", f"Use only flat native assembly and part filenames; unsupported entry: {name[:120]!r}.")
        if name.lower() in paths:
            raise CadConvertError("bad_input", f"Ambiguous duplicate assembly input: {name}.")
        data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0 or len(paths) >= 17:
            raise CadConvertError("bad_input", "Use at most 17 files and 16 MiB total in the assembly.")
        dest = folder / name
        dest.write_bytes(data)
        paths[name.lower()] = dest

    if (source.name in ("", "..") or source.is_symlink()
            or getattr(source.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise CadConvertError("bad_input", "Use a real directory or ZIP, not a link.")
    if source.is_dir():
        with os.scandir(source) as entries:
            for entry in entries:
                path = Path(entry.path)
                info = _regular(path)
                with path.open("rb") as stream:
                    if not os.path.samestat(info, os.fstat(stream.fileno())):
                        raise CadConvertError("bad_input", "Assembly file changed while opening.")
                    copy(path.name, stream)
    else:
        info = _regular(source)
        if info.st_size > _BUNDLE_BYTES:
            raise CadConvertError("bad_input", "Assembly ZIP exceeds 16 MiB.")
        try:
            with source.open("rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise CadConvertError("bad_input", "Assembly ZIP changed while opening.")
                # Bound central-directory allocation before ZipFile builds its entry list.
                stream.seek(max(0, info.st_size - 42))
                tail = stream.read(42)
                if (tail[-22:-18] != b"PK\x05\x06" or tail[-2:] != b"\0\0" or tail[:4] == b"PK\x06\x07"
                        or int.from_bytes(tail[-10:-6], "little") > 65536):
                    raise CadConvertError("bad_input", "Use a small, ordinary ZIP without archive comments or ZIP64.")
                _zip_bundle(stream, copy)
        except (zipfile.BadZipFile, NotImplementedError, ValueError, EOFError, zlib.error) as exc:
            raise CadConvertError("bad_input", "Cannot read the assembly ZIP.") from exc
    return _assembly_files(paths)


def _zip_bundle(stream, copy) -> None:
    with zipfile.ZipFile(stream) as archive:
        for entry in archive.infolist():
            if (entry.orig_filename != entry.filename or entry.flag_bits & 1
                    or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)):
                raise CadConvertError("bad_input", "Use only ordinary, unencrypted stored or deflated files in the ZIP.")
            with archive.open(entry) as member:
                copy(entry.filename, member)


def _assembly_files(paths: dict[str, Path]) -> tuple[Path, list[Path]]:
    roots = [p for p in paths.values() if p.suffix.lower() in _ASSEMBLIES]
    if len(roots) != 1:
        raise CadConvertError("bad_input", "Supply exactly one flat assembly, without subassemblies. Found: "
                              + (", ".join(p.name for p in roots) or "none"))
    root = roots[0]
    parts = [p for p in paths.values() if p != root]
    if any(p.suffix.lower() != _ASSEMBLIES[root.suffix.lower()] for p in parts):
        raise CadConvertError("bad_input", "The assembly and all parts must be from the same CAD program.")
    return root, parts


def _assembly_dump(command: str, path: Path) -> dict:
    drawn = path.parent / "native.json"
    drawn.unlink(missing_ok=True)
    drawn.with_suffix(".fidelity.json").unlink(missing_ok=True)
    ran = _run([command, "dump", str(path), "--limits", "service", "-o", str(drawn)], "Reading assembly records")
    if ran.returncode or not drawn.is_file() or drawn.stat().st_size > 32 << 20:
        raise CadConvertError("not_converted", f"Cannot decode {path.name} within the assembly limits.")
    return json.loads(drawn.read_bytes())


def _flat(model: dict) -> tuple[dict, list, list]:
    definitions, instances = model["product_definitions"], model["occurrences"]
    roots = [d for d in definitions if d.get("kind") == "assembly"]
    if len(roots) != 1 or not 1 <= len(instances) <= 64:
        raise CadConvertError("bad_input", "Only one flat assembly with 1 to 64 instances is supported.")
    root = roots[0]
    parts = [d for d in definitions if d is not root]
    if (root["storage"]["kind"] != "file" or any(d["bodies"] or d["instance_bodies"] for d in definitions)
            or any(d["storage"]["kind"] != "external" or d["occurrences"] for d in parts)
            or sorted(root["occurrences"]) != sorted(x["id"] for x in instances)
            or len(set(root["occurrences"])) != len(instances)
            or {x["prototype"] for x in instances} != {d["id"] for d in parts}
            or len({d["id"] for d in parts}) != len(parts)):
        raise CadConvertError("bad_input", "Incomplete, embedded or nested assembly references are not supported.")
    names = [x.get("name", "") for x in instances]
    if len(set(names)) != len(names) or not all(re.fullmatch(r"[A-Za-z0-9_. ()-]{1,120}", n) for n in names):
        raise CadConvertError("bad_input", "The assembly needs unique, simple instance names.")
    if any(x.get("suppressed") or x.get("visible") is False or x.get("excluded_from_bom") or x["overrides"]
           for x in instances):
        raise CadConvertError("bad_input", "Hidden, suppressed, excluded or overridden instances are not supported.")
    return root, parts, instances


def _catia_parts(parts: list[Path], definitions: list) -> dict[str, Path]:
    files = {path: path.read_bytes() for path in parts}
    matched, problems = {}, []
    for definition in definitions:
        storage = definition["storage"]
        key = storage.get("document_id", "")
        label = definition.get("part_number", definition["id"])
        if storage.get("object") != "2" or not re.fullmatch("[0-9a-f]{32}-[0-9a-f]{8}", key):
            problems.append(f"Missing document identity for {label}")
            continue
        identity, stamp = key.split("-")
        choices = [p for p, data in files.items() if bytes.fromhex(identity) in data]
        if len(choices) != 1:
            problems.append(f"{'Missing' if not choices else 'Ambiguous'} CATPart for {label} ({key})")
            continue
        path = choices[0]
        # V5R20 stores the link stamp little-endian in the second CATIA timestamp record.
        stamps = re.findall(b"CATIA\x0c" + b"\x00" * 10 + b"\x04(.{4})", files[path], re.DOTALL)
        if len(stamps) != 2 or stamps[1] != bytes.fromhex(stamp)[::-1]:
            problems.append(f"Document stamp mismatch for {path.name}")
        matched[definition["id"]] = path
    if problems:
        raise CadConvertError("bad_input", "; ".join(problems))
    return matched


def _assembly_step(source: Path, folder: Path) -> tuple[bytes, dict]:
    root, parts = _bundle(source, folder)
    if root.suffix.lower() != ".catproduct":
        raise CadConvertError("bad_input", "Cannot verify SOLIDWORKS assembly revisions. Export STEP in SOLIDWORKS.")
    command = _command()
    data = _assembly_dump(command, root)
    assembly, definitions, instances = _flat(data["model"])
    version = data["source"]["attributes"]["last_save_version"]
    if (version != "V5R20 SP0 HF0" or data["units"]["length"] != "millimeter"
            or any(d.get("kind") != "part" for d in definitions)):
        raise CadConvertError("bad_input", "Only CATIA V5R20 SP0 HF0 assemblies in mm have been verified.")
    matched = _catia_parts(parts, definitions)
    if len(set(matched.values())) != len(definitions) or set(matched.values()) != set(parts):
        raise CadConvertError("bad_input", "The assembly has duplicate references or unreferenced part files.")
    plan = {"name": assembly["source_name"], "parts": [], "instances": [
        {"name": x["name"], "part": matched[x["prototype"]].stem, "transform": x["transform"]} for x in instances]}
    if not re.fullmatch(r"[a-zA-Z0-9_. ()-]{1,120}", plan["name"]):
        raise CadConvertError("bad_input", "The assembly needs a simple name.")
    checker = [sys.executable, "-I", str(Path(__file__).with_name("step_check.py"))]
    for i, part in enumerate(parts):
        native = _assembly_dump(command, part)
        if (native["source"]["attributes"]["last_save_version"] != version or native["model"]["occurrences"]
                or native["units"]["length"] != "millimeter"):
            raise CadConvertError("bad_input", f"CAD version or unit mismatch: {part.name}.")
        step = folder / f"{i}.step"
        ran = _run([command, "convert", str(part), "--limits", "service", "--reject-empty",
                    "--reject-errors", "--no-salvage", "-o", str(step)],
                   "Reading an assembly part")
        if ran.returncode or not step.is_file() or step.stat().st_size > _BUNDLE_BYTES:
            raise CadConvertError("not_converted", f"Cannot convert {part.name} within the assembly limits.")
        check = _checked([*checker, str(step), str(folder / "unused.step"), str(folder / "native.json")])
        _require_usable(check)
        if check["repaired"] or check["loose_faces"] or check["solids"] != 1 or "off_stored_mesh_mm" not in check:
            raise CadConvertError("not_usable", f"{part.name} must be one unrepaired solid matching its stored mesh.")
        plan["parts"].append({"name": part.stem, "step": step.name})
    (folder / "assembly.json").write_text(json.dumps(plan), encoding="utf-8")
    check = _checked([*checker, "--assembly", str(folder)])
    _require_usable(check)
    if check["repaired"] or check["loose_faces"] or check["solids"] != len(instances):
        raise CadConvertError("not_usable", "The assembly solid count or geometry changed.")
    record = _record(source, check, [], parts[0].suffix.lower(), None)
    record["source"]["program"] += " assembly"
    record["checks"].append({"check": "instance names, part links, placements and bounds read back", "value": len(instances)})
    record["warnings"][0] = "Individual parts were checked against their stored meshes. Verify assembly placement in the original."
    record["not_carried"].extend(["assembly mates and constraints", "colours"])
    return (folder / "assembly.step").read_bytes(), record


def to_step(source: Path) -> tuple[bytes, dict[str, Any]]:
    """The STEP file and its record. A result that other programs could not use raises ``CadConvertError``."""
    suffix = plain_name(source).suffix.lower()
    supported = PROGRAMS.keys() | cad_import.READABLE
    if source.is_absolute() and (source.is_dir() or (suffix == ".zip" and source.is_file())):
        with tempfile.TemporaryDirectory(prefix="aieng-assembly-") as name:
            try:
                return _assembly_step(source, Path(name))
            except (KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError) as exc:
                raise CadConvertError("not_converted", "Incomplete or unreadable assembly metadata.") from exc
    if not source.is_absolute() or suffix not in supported or not source.is_file():
        raise CadConvertError("bad_input", f"For the target step, source_path must be the absolute path of an existing part file: "
                                           f"{', '.join(sorted(supported))}. Supply a supported flat assembly with all parts as a ZIP or directory.")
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
        check = _checked(checker)
        if suffix in cad_import.READABLE and not check["problems"]:
            if check["loose_faces"] or check["repaired"]:
                check["problems"].append("The STEP file contains loose faces or needs repair.")
            if native and check["solids"] != native["solids"]:
                check["problems"].append("The number of solids changed during conversion.")
        _require_usable(check)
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


HANDOFFS = {
    "catia_edit": ("CATIA", "Check which faces can be edited directly. Rebuild sketches and constraints for parametric changes."),
    "catia_view": ("CATIA", "Compare orientation, visible details and body placement with the original before review."),
    "abaqus_geometry": ("Abaqus", "Run geometry diagnostics on imported parts. Inspect small edges and gaps before partitioning."),
    "abaqus_analysis": ("Abaqus", "Check geometry and interfaces, then confirm the inputs below before meshing. Review mesh quality and load paths before solving."),
}


def step_handoff(intent: str, record: dict[str, Any]) -> dict[str, Any]:
    """Describe the checked STEP delivery, not a conversion in the destination program."""
    application, action = HANDOFFS[intent]
    checks = [
        "Import the STEP file and compare units, dimensions and solid count with the local checks.",
        action,
    ]
    if record["source"]["program"] == PROGRAMS[".prt"]:
        checks.insert(0, "Confirm the source program: the .prt extension alone cannot distinguish NX from Creo.")
    missing = []
    if intent == "abaqus_analysis":
        missing = ["Analysis objective, procedure and requested outputs", "Consistent units, materials and section assignments",
                   "Loads and boundary conditions", "Contacts and constraints where applicable", "Element types and mesh sizing"]
    return {
        "intent": intent, "application": application,
        "delivered": f"STEP geometry (solid count: {record['part']['solids']})",
        "verified_locally": "OpenCASCADE checked solid validity and measured size and volume.",
        "target_run": False,
        "limitations": "No native feature history, analysis deck, mesh or simulation results.",
        "next_checks": checks, "missing_inputs": missing,
    }


def page(name: str, record: dict[str, Any]) -> str:
    if record["target"] == "envelope":
        return "\n".join([
            f"# {name} — STEP exterior", "",
            f"Solids: {record['input_solids']} input, {record['output_solids']} output. "
            f"Sealed shells filled: {record['filled_shells']}. Only fully enclosed solids can be removed.",
            f"Bounds (mm, min XYZ then max XYZ): {record['bounds_mm']}", "", "## Retained", "",
            "Exterior geometry and placement.", *(f"- {s}" for s in record["retained"]),
            "", "## Left out", "", *(f"- {s}" for s in record["not_carried"]),
            "", "## Limitations", "", *(f"- {s}" for s in record["warnings"]), ""])
    part, near = record["part"], record["neighbours"]
    size = " x ".join(f"{v:g}" for v in part["size_mm"])
    verified = ("Rebuilt and reopened in FreeCAD." if record["target"] == "freecad"
                else "It was not opened in another CAD program.")
    lines = [f"# {name}", "", f"Converted from `{record['source']['name']}` ({record['source']['program']}). "
             f"The file was checked with OpenCASCADE. {verified}", "",
             "| Part | |", "|---|---|", f"| Size (mm) | {size} |", f"| Volume (mm3) | {part['volume_mm3']:g} |",
             f"| Solids | {part['solids']} |", f"| Faces | {part['faces']} |",
             f"| Touching pairs of solids | {near['touching']} |", f"| Pairs with a small gap | {near['gaps']} |",
             f"| Overlapping pairs | {near['overlaps']} |", "", "## Checked", "",
             *(f"- {c['check']}: {c['value']}" for c in record["checks"]), "", "## Left out", "",
             *(f"- {v}" for v in record["not_carried"])]
    if record["warnings"]:
        lines += ["", "## Look at these", "", *(f"- {w}" for w in record["warnings"])]
    if handoff := record.get("handoff"):
        lines += ["", f"## Requested use: {handoff['intent']}", "",
                  f"Delivered: {handoff['delivered']}. {handoff['limitations']}",
                  f"{handoff['verified_locally']} {handoff['application']} was not run.", "",
                  *(f"- {item}" for item in handoff["next_checks"])]
        if handoff["missing_inputs"]:
            lines += ["", "### Missing analysis inputs", "", *(f"- {item}" for item in handoff["missing_inputs"])]
    return "\n".join(lines) + "\n"
