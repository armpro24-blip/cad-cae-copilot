"""One command must move every place that names the release version."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("_set_version", _REPO / "scripts" / "set_version.py")
assert _SPEC and _SPEC.loader
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)


def test_all_packages_name_one_version_and_move_together(tmp_path: Path) -> None:
    script.current_version()
    for name in script.PLACES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO / name, tmp_path / name)

    script.set_version("9.8.7a6", tmp_path)
    assert script.current_version(tmp_path) == "9.8.7a6"

    with pytest.raises(ValueError, match="not a release version"):
        script.set_version("next", tmp_path)

    package = tmp_path / "packaging/cad-cae-copilot/pyproject.toml"
    package.write_text(package.read_text(encoding="utf-8").replace("==9.8.7a6", "==9.8.7a5"), encoding="utf-8")
    with pytest.raises(ValueError, match="packaging/cad-cae-copilot"):
        script.current_version(tmp_path)
