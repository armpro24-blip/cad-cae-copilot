"""Download current STEP or export current, original or one-undo geometry."""
from __future__ import annotations

import json
import re
import stat
import tempfile
import zipfile
from contextlib import ExitStack, contextmanager
from io import BytesIO
from pathlib import Path
from typing import Any

from .config import Settings
from .project_io import compute_topology_hash, get_project, project_dir, require_project_package, resolve_project_path
from .simulation_runner import GEOMETRY_STEP_MEMBERS


class NoGeometry(ValueError):
    """The project has no packaged STEP model."""


def _geometry_id(archive: zipfile.ZipFile) -> str | None:
    key = "geometry/topology_map.json"
    return compute_topology_hash(json.loads(archive.read(key)) if key in archive.namelist() else None)


def current_step(settings: Settings, project_id: str) -> tuple[bytes, str | None]:
    """Read STEP and topology from one package snapshot, never the loose import."""
    project = get_project(settings, project_id)
    package = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package and package.is_file():
        with zipfile.ZipFile(package) as zf:
            names = set(zf.namelist())
            for member in GEOMETRY_STEP_MEMBERS:
                if member in names and zf.getinfo(member).file_size:
                    return zf.read(member), _geometry_id(zf)
    raise NoGeometry("The project has no STEP geometry to export.")


@contextmanager
def _validated_snapshot(settings: Settings, pid: str):
    from .runtime_registry.aieng import _copy_valid_package

    with tempfile.TemporaryDirectory() as work:
        snapshot = Path(work) / "snapshot.aieng"
        _copy_valid_package(require_project_package(settings, pid), snapshot)
        with zipfile.ZipFile(snapshot) as archive:
            yield archive


def _verified_step(archive: zipfile.ZipFile, member: str) -> tuple[bytes, dict]:
    from .runtime_registry.step_pair import _read

    # Validate the solid(s), but publish original bytes, not a CAD round trip.
    _, identity = _read(archive, member, exclude_vertices=True, allow_multiple_roots=True)
    if count := identity.pop("excluded_vertex_count", 0):
        identity["preserved_vertex_count"] = count
    return archive.read(member), identity


def _measured_step(settings: Settings, pid: str) -> tuple[bytes, str | None, str]:
    from .step_change_list import render_changes

    with _validated_snapshot(settings, pid) as archive:
        source = zipfile.Path(archive, "geometry/source.step")
        generated = zipfile.Path(archive, "geometry/generated.step")
        report = render_changes(source, generated)
        return generated.read_bytes(), _geometry_id(archive), report


def measured_step_zip(settings: Settings, project_id: str) -> bytes:
    """Bundle the saved generated STEP and its measured changes in memory."""
    content, _, report = _measured_step(settings, project_id)
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("model.step", content)
        archive.writestr("model.changes.md", report)
    return buffer.getvalue()


def _destination(settings: Settings, pid: str, output: str) -> Path:
    base = project_dir(settings, pid)
    folder = base / "exports"
    path = Path(output)
    if (path.suffix.lower() not in (".step", ".stp") or path.is_reserved()
            or any(c in path.name for c in ":/\\\0")
            or not (output == path.name or (path.is_absolute() and path.parent == folder))):
        raise ValueError("Pass only a filename ending in .step or .stp. It is written to the project's exports folder, "
                         "and a copy is placed beside the file the user imported.")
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
    with ExitStack() as stack:
        return _export_step(settings, inp, stack)


def _export_step(settings: Settings, inp: dict[str, Any], stack: ExitStack) -> dict[str, Any]:
    pid = str(inp.get("project_id") or "")
    member = inp.get("step_member", "current")
    if member not in ("current", "source", "undo"):
        return {"status": "error", "code": "invalid_step_member", "message": "Use current, source or undo."}
    expected = inp.get("expected_revision_id")
    if member == "undo":
        if (not isinstance(inp.get("project_id"), str) or not isinstance(expected, str)
                or not re.fullmatch(r"0|[1-9][0-9]*", expected) or inp.get("overwrite", False) is not False
                or inp.keys() - {"project_id", "output_path", "step_member", "expected_revision_id",
                                 "include_changes", "overwrite"}):
            return {"status": "error", "code": "invalid_request",
                    "message": "Undo export requires canonical live expected_revision_id and a new filename only."}
    changes = inp.get("include_changes", False)
    overwrite = inp.get("overwrite") is True
    if not isinstance(changes, bool) or (changes and (member != "current" or overwrite)):
        return {"status": "error", "code": "invalid_include_changes",
                "message": "include_changes must be boolean; true requires current without overwrite."}
    try:
        target = _destination(settings, pid, str(inp.get("output_path") or ""))
        companion = target.with_suffix(".changes.md")
        try:
            companion.lstat()
        except FileNotFoundError:
            pass
        else:
            return {"status": "error", "code": "file_exists",
                    "message": "A .changes.md companion exists. Choose a new filename."}
        if changes:
            if target.exists():
                return {"status": "error", "code": "file_exists", "message": "Choose a new STEP filename."}
            try:
                content, geometry_id, report = _measured_step(settings, pid)
            except Exception as exc:
                return {"status": "error", "code": "changes_unavailable",
                        "message": f"Cannot compare geometry/source.step and geometry/generated.step: {exc}"}
            identity = {"geometry_id": geometry_id, "change_list_path": str(companion)}
        elif member == "undo":
            from .snapshots import undo_geometry

            try:
                archive, name, topology = stack.enter_context(undo_geometry(settings, pid, expected))
                content, identity = _verified_step(archive, name)
                identity.update(step_member="undo", live_revision_id=expected,
                                geometry_id=compute_topology_hash(topology))
            except Exception as exc:
                return {"status": "error", "code": "undo_unavailable", "message": f"Cannot export undo STEP: {exc}"}
        elif member == "source":
            try:
                with _validated_snapshot(settings, pid) as archive:
                    content, identity = _verified_step(archive, "geometry/source.step")
            except Exception as exc:
                return {"status": "error", "code": "source_unavailable",
                        "message": f"Cannot export geometry/source.step: {exc}"}
        else:
            content, geometry_id = current_step(settings, pid)
            identity = {"geometry_id": geometry_id}
        target.parent.mkdir(exist_ok=True)
        if overwrite:
            # Replace the directory entry atomically; never truncate through a link.
            with tempfile.TemporaryDirectory(dir=target.parent) as work:
                staged = Path(work) / "model.step"
                staged.write_bytes(content)
                staged.replace(target)
        elif changes or member == "undo":
            with ExitStack() as rollback:
                with target.open("xb") as stream:
                    rollback.callback(target.unlink, missing_ok=True)
                    stream.write(content)
                    if changes:
                        with companion.open("x", encoding="utf-8") as markdown:
                            rollback.callback(companion.unlink, missing_ok=True)
                            markdown.write(report)
                rollback.pop_all()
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
    return {"status": "completed", "path": str(target), **identity, "bytes": len(content)}
