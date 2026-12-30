"""Which project the user has on screen, so an agent need not ask or be told an id."""

import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .config import Settings
from .project_io import get_project


def _path(settings: Settings) -> Path:
    # On disk, since the agent's MCP server may be another process than the workbench's.
    return settings.data_root / "viewing.json"


def save_viewing(settings: Settings, project_id: str) -> dict[str, Any]:
    """Record the project shown by the workbench window last opened, switched or returned to."""
    get_project(settings, project_id)  # 404 for an unknown project
    state = {"project_id": project_id, "viewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path = _path(settings)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        json.dump(state, tmp)
    Path(tmp.name).replace(path)
    return state


def last_viewed(settings: Settings) -> dict[str, Any] | None:
    """The recorded project, or None when nothing was viewed or it no longer exists."""
    try:
        state = json.loads(_path(settings).read_text(encoding="utf-8"))
        project = get_project(settings, state["project_id"])
        return {"project_id": state["project_id"], "name": project.get("name"), "viewed_at": state["viewed_at"]}
    except Exception:  # noqa: BLE001 - a missing or broken hint only means the agent has to ask
        return None
