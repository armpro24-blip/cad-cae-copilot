"""Set or check the one release version that all three packages share.

    python scripts/set_version.py --check
    python scripts/set_version.py 0.1.0a9
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# File -> how often it names the version.
PLACES = {
    "aieng/pyproject.toml": 1,
    "aieng/src/aieng/__init__.py": 1,
    "aieng-ui/backend/pyproject.toml": 2,
    "aieng-ui/backend/aieng_workbench_mcp/__init__.py": 1,
    "packaging/cad-cae-copilot/pyproject.toml": 2,
    "packaging/cad-cae-copilot/server.json": 2,
}


def current_version(repo: Path = REPO) -> str:
    """Return the shared version, or raise when a file disagrees."""
    version = tomllib.loads((repo / "aieng/pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    for name, expected in PLACES.items():
        found = len(re.findall(rf"(?<![\w.]){re.escape(version)}(?![\w.])", (repo / name).read_text(encoding="utf-8")))
        if found != expected:
            raise ValueError(f"{name} names version {version} {found} time(s), expected {expected}")
    return version


def set_version(new: str, repo: Path = REPO) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", new):
        raise ValueError(f"not a release version: {new!r}")
    old = current_version(repo)
    for name in PLACES:
        path = repo / name
        # Bytes keep each file's own line endings.
        path.write_bytes(path.read_bytes().replace(old.encode(), new.encode()))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        if sys.argv[1] != "--check":
            set_version(sys.argv[1])
        print(current_version())
    except ValueError as exc:
        sys.exit(str(exc))
