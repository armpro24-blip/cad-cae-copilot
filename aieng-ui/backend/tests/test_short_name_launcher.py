"""`uvx cad-cae-copilot` must not keep projects inside the replaceable uvx environment."""

from __future__ import annotations

import os
import runpy
from pathlib import Path

import pytest

from app import mcp_server

_LAUNCHER = Path(__file__).resolve().parents[3] / "packaging" / "cad-cae-copilot" / "cad_cae_copilot.py"


@pytest.mark.parametrize("chosen", [None, "D:/parts"])
def test_projects_go_to_the_home_folder_unless_told_otherwise(monkeypatch, chosen: str | None) -> None:
    monkeypatch.setenv("AIENG_PLATFORM_DATA", chosen or "unset")
    if chosen is None:
        monkeypatch.delenv("AIENG_PLATFORM_DATA")
    monkeypatch.setattr("sys.argv", ["cad-cae-copilot", "--doctor"])
    seen = {}
    monkeypatch.setattr(mcp_server, "main", lambda argv: seen.update(argv=argv, data=os.environ["AIENG_PLATFORM_DATA"]))

    runpy.run_path(str(_LAUNCHER))["main"]()

    assert seen["argv"] == ["--doctor"]
    assert Path(seen["data"]) == Path(chosen or Path.home() / ".aieng-workbench")
