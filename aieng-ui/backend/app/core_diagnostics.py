"""Observed core import origins; never change process-wide import selection."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


def record_core_source_mismatch(
    configured_source: Path,
    module_name: str,
    component: str,
    diagnostics: list[dict[str, Any]] | None,
) -> None:
    """Record a loaded module outside the configured source, when observable.

    With no configured source on disk (an installed package, as `INSTALL.md`
    produces) the installed `aieng` is the only core there is: nothing to mismatch.
    """
    if diagnostics is None or not configured_source.exists():
        return
    origin = getattr(sys.modules.get(module_name), "__file__", None)
    if not origin:
        return
    loaded_path = Path(origin).resolve()
    configured_source = configured_source.resolve()
    if not loaded_path.is_relative_to(configured_source):
        diagnostics.append({
            "code": "core_source_mismatch", "component": component,
        })
