"""Put finished files where the user keeps the part, as ``aieng.convert_file`` does.

A project lives inside the application's data folder, and nobody looks for a drawing there.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .config import Settings
from .project_io import get_project


def is_users_file(settings: Settings, path: Path) -> bool:
    """False for an upload or export that the workbench keeps itself."""
    return path.is_absolute() and not path.resolve().is_relative_to(settings.data_root.resolve())


def _same(a: Path, b: Path) -> bool:
    if a.is_dir():
        names = {p.name for p in a.iterdir()}
        return b.is_dir() and names == {p.name for p in b.iterdir()} and all(_same(a / n, b / n) for n in names)
    return b.is_file() and a.read_bytes() == b.read_bytes()


def _copy(made: Path, folder: Path, name: str) -> str:
    """Copy a file or a folder under the first free name. Nothing of the user's is replaced."""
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
    original = Path(original)
    try:
        return {"user_files": [
            _copy(Path(path), original.parent, f"{original.stem}-{Path(path).name}" if prefix else Path(path).name)
            for path in made]}
    except OSError as exc:  # The file itself is finished; a read-only folder only costs the copy.
        return {"user_files_not_written": f"{original.parent}: {exc.strerror or exc}"}
