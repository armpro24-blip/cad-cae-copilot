"""Swap a finished file into place while other threads or programs may read the old one."""
from __future__ import annotations

import os
import time
from pathlib import Path

_WAIT_SECONDS = 2.0


def replace_file(staged: str | Path, target: str | Path) -> None:
    """Move ``staged`` onto ``target`` in one step; both must be on the same drive.

    Windows refuses this while anyone has ``target`` open. Package reads are
    short, so wait for them; a refusal that lasts is raised. ``shutil.move``
    copies onto an existing file there, and readers then see half of it.
    """
    deadline = time.monotonic() + _WAIT_SECONDS
    pause = 0.005
    while True:
        try:
            Path(staged).replace(target)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
        time.sleep(pause)
        pause = min(pause * 2, 0.1)
