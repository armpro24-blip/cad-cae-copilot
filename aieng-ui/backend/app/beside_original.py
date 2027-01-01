"""Put finished files where the user keeps the part, as ``aieng.convert_file`` does.

A project lives inside the application's data folder, and nobody looks for a drawing there.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from .config import Settings
from .project_io import get_project, project_dir, save_project
from .step_export import _destination, export_step, export_stl


def is_users_file(settings: Settings, path: Path) -> bool:
    """False for an upload or export that the workbench keeps itself."""
    return path.is_absolute() and not path.resolve().is_relative_to(settings.data_root.resolve())


def _same(a: Path, b: Path) -> bool:
    if a.is_dir():
        names = {p.name for p in a.iterdir()}
        return b.is_dir() and names == {p.name for p in b.iterdir()} and all(_same(a / n, b / n) for n in names)
    return b.is_file() and a.read_bytes() == b.read_bytes()


def _copy(made: Path, folder: Path, name: str, ours: bool = False) -> str:
    """Copy a file or a folder under the first free name. Only a file that is ``ours`` is replaced."""
    if ours:
        staged = folder / f".{name}.new"
        shutil.copyfile(made, staged)
        staged.replace(folder / name)
        return str(folder / name)
    stem, suffix = (name, "") if made.is_dir() else (Path(name).stem, Path(name).suffix)
    number = 1
    while True:
        target = folder / (name if number == 1 else f"{stem}-{number}{suffix}")
        try:
            if made.is_dir():
                shutil.copytree(made, target)
            else:
                with made.open("rb") as source, target.open("xb") as copy:
                    shutil.copyfileobj(source, copy)
            return str(target)
        except FileExistsError:
            if _same(made, target):
                return str(target)
            number += 1


def copies(settings: Settings, project_id: str, made: list[str], *, prefix: bool = False) -> dict[str, Any]:
    """``user_files``: copies of ``made`` beside the file the project came from. Empty if it came from none.

    ``prefix`` puts the part's name in front of a general name such as drawing.pdf.
    """
    original = get_project(settings, project_id).get("original_file")
    if not original or not Path(original).parent.is_dir():
        return {}
    return _place(made, Path(original), prefix)


def _copy_bytes(content: bytes, target: Path) -> str:
    staged = target.with_name(f".{target.name}.new")
    staged.write_bytes(content)
    staged.replace(target)
    return str(target)


def _place(made: list[str], original: Path, prefix: bool, ours: frozenset[str] = frozenset()) -> dict[str, Any]:
    try:
        original.parent.mkdir(exist_ok=True)
        return {"user_files": [
            _copy(Path(path), original.parent, f"{original.stem}-{Path(path).name}" if prefix else Path(path).name,
                  Path(path).name in ours)
            for path in made]}
    except OSError as exc:  # The file itself is finished; a read-only folder only costs the copy.
        return {"user_files_not_written": f"{original.parent}: {exc.strerror or exc}"}


def save(settings: Settings, project_id: str, output_path: str, content: bytes) -> dict[str, Any]:
    """Write a finished table to exports/ and place it where the user wants it, under a free name."""
    wanted = Path(output_path)
    if wanted.drive.startswith("\\\\"):
        raise ValueError("Use a folder on a drive with a letter.")
    named = is_users_file(settings, wanted)
    target = _destination(settings, project_id, f"{wanted.stem if named else output_path.removesuffix(wanted.suffix)}.step")
    target.parent.mkdir(exist_ok=True)
    made = [_copy_bytes(content, target.with_suffix(wanted.suffix))]
    return {"path": made[0], **(_place(made, wanted, prefix=False) if named else copies(settings, project_id, made))}


def wanted_file(output_path: Any, suffixes: tuple[str, ...]) -> Path:
    """The full path that the user gave for a finished document. ``ValueError`` says what is wrong with it."""
    wanted = Path(str(output_path or ""))
    if not wanted.is_absolute() or wanted.drive.startswith("\\\\") or wanted.suffix.lower() not in suffixes:
        raise ValueError(f"output_path must be a full path on a drive with a letter, ending in {' or '.join(suffixes)}.")
    return wanted


def place(content: bytes, wanted: Path) -> dict[str, Any]:
    """Write a finished document where the user wants it. A file that is already there stays: the next free name is used."""
    with tempfile.TemporaryDirectory(prefix="aieng-document-") as folder:
        made = Path(folder) / wanted.name
        made.write_bytes(content)
        return _place([str(made)], wanted, prefix=False)


def export(settings: Settings, inp: dict[str, Any]) -> dict[str, Any]:
    """``cad.export_step``: write the file in the project, then place it where the user wants it."""
    wanted = Path(str(inp.get("output_path") or ""))
    if wanted.drive.startswith("\\\\"):  # Opening one sends the user's Windows sign-in to that computer.
        return {"status": "error", "code": "invalid_output_path", "message": "Use a folder on a drive with a letter."}
    named = is_users_file(settings, wanted)
    ours: frozenset[str] = frozenset()
    if named:
        if inp.get("overwrite") is True:  # A copy from an earlier export that nobody changed since may go.
            exports = project_dir(settings, str(inp.get("project_id") or "")) / "exports"
            ours = frozenset(old.name for old in exports.glob("*.st*") if _same(old, wanted.parent / old.name))
        if wanted.is_file() and wanted.name not in ours:
            return {"status": "error", "code": "file_exists",
                    "message": "Choose a new filename. A file that this project did not write is never replaced."}
        inp = {**inp, "output_path": wanted.name}
    from .drawings import DrawingError

    try:
        result = (export_stl if wanted.suffix.lower() == ".stl" else export_step)(settings, inp)
    except DrawingError as exc:
        return {"status": "error", "code": "unknown_part", "message": str(exc)}
    if result["status"] != "completed":
        return result
    pid = inp["project_id"]
    made = result.get("paths") or [result[key] for key in ("path", "change_list_path") if result.get(key)]
    if not named:
        return {**result, **copies(settings, pid, made)}
    placed = _place(made, wanted, prefix=False, ours=ours)
    project = get_project(settings, pid)
    if "user_files" in placed and not project.get("original_file") and not inp.get("part"):
        # Built from scratch: from now on this folder is where the user keeps the part.
        save_project(settings, {**project, "original_file": str(wanted)})
        drawings = [project_dir(settings, pid) / "drawings" / name for name in ("drawing.pdf", "drawing.dxf")]
        if all(path.is_file() for path in drawings) and not any(
                _same(drawings[0], other) for other in wanted.parent.glob("*.pdf")):
            placed["user_files"] += copies(settings, pid, [str(path) for path in drawings], prefix=True).get("user_files", [])
    return {**result, **placed}
