"""Download or export the same current STEP used by drawings and simulation."""
from __future__ import annotations

import json
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .config import Settings
from .project_io import compute_topology_hash, get_project, project_dir, resolve_project_path
from .simulation_runner import GEOMETRY_STEP_MEMBERS


class NoGeometry(ValueError):
    """The project has no packaged STEP model."""


def current_step(settings: Settings, project_id: str) -> tuple[bytes, str | None]:
    """Read STEP and topology from one package snapshot, never the loose import."""
    project = get_project(settings, project_id)
    package = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package and package.is_file():
        with zipfile.ZipFile(package) as zf:
            names = set(zf.namelist())
            for member in GEOMETRY_STEP_MEMBERS:
                if member in names and zf.getinfo(member).file_size:
                    key = "geometry/topology_map.json"
                    topology = json.loads(zf.read(key)) if key in names else None
                    return zf.read(member), compute_topology_hash(topology)
    raise NoGeometry("The project has no STEP geometry to export.")


def _destination(settings: Settings, pid: str, output: str) -> Path:
    base = project_dir(settings, pid)
    folder = base / "exports"
    path = Path(output)
    if (path.suffix.lower() not in (".step", ".stp") or path.is_reserved()
            or any(c in path.name for c in ":/\\\0")
            or not (output == path.name or (path.is_absolute() and path.parent == folder))):
        raise ValueError("Use a .step or .stp filename directly in the project's exports folder.")
    target = folder / path.name
    for entry in (base, folder, target):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("STEP export cannot use links or junctions.")
        if entry == target and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("STEP export needs a regular file without hard links.")
    project = get_project(settings, pid)
    if any(path.name.casefold() == name.casefold() for name in project.get("imported_exports", [])):
        raise ValueError("Cannot replace a previously imported STEP.")
    source = resolve_project_path(settings, pid, project.get("source_step"))
    if source and (source == target.resolve() or (source.exists() and target.exists() and source.samefile(target))):
        raise ValueError("Cannot replace the project's source STEP.")
    return target


def export_step(settings: Settings, inp: dict[str, Any]) -> dict[str, Any]:
    """Publish a STEP copy without modifying the project package or source."""
    pid = str(inp.get("project_id") or "")
    try:
        target = _destination(settings, pid, str(inp.get("output_path") or ""))
        content, geometry_id = current_step(settings, pid)
        target.parent.mkdir(exist_ok=True)
        if inp.get("overwrite") is True:
            # Replace the directory entry atomically; never truncate through a link.
            with tempfile.TemporaryDirectory(dir=target.parent) as work:
                staged = Path(work) / "model.step"
                staged.write_bytes(content)
                staged.replace(target)
        else:
            with target.open("xb") as stream:
                stream.write(content)
    except FileExistsError:
        return {"status": "error", "code": "file_exists", "message": "Choose a new filename or authorize overwrite."}
    except NoGeometry as exc:
        return {"status": "error", "code": "no_geometry", "message": str(exc)}
    except ValueError as exc:
        return {"status": "error", "code": "invalid_output_path", "message": str(exc)}
    except (OSError, zipfile.BadZipFile) as exc:
        return {"status": "error", "code": "export_failed", "message": str(exc)}
    return {"status": "completed", "path": str(target), "geometry_id": geometry_id, "bytes": len(content)}
