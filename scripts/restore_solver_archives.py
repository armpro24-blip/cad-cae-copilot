"""Verify solver archives and restore missing files offline, never replacing files."""

import argparse
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


ROOT = Path(__file__).absolute().parents[1]
COMMIT = "747f62234f737b713839fce2e3c0dc3395be15cb"
PATHS = {
    "scripts/bench/agent_ab/step_handover/window_plate/A-refined.zip",
    "scripts/bench/agent_ab/step_handover/window_plate/B-refined.zip",
    "scripts/bench/agent_ab/step_handover/window_plate/results.zip",
    "scripts/bench/agent_ab/transfer_fork/fork.aieng",
    "scripts/bench/agent_ab/transfer_fork/redistributed.aieng",
    "scripts/bench/agent_ab/transfer_fork/ribbed.aieng",
}


def regular(path: Path) -> bool:
    """Return False for missing files; reject links (including junctions) and devices."""
    if path.drive.startswith("\\\\"):
        raise ValueError(f"Not a local path: {path}")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Unsafe link: {part}")
        if part == path and not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Not a regular file: {path}")
    return True


def manifest() -> list[dict]:
    path = ROOT / "scripts/bench/solver_archives.json"
    if not regular(path):
        raise ValueError(f"Missing manifest: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data["archives"]
    if data["commit"] != COMMIT or len(entries) != len(PATHS) or {
        item["path"] for item in entries
    } != PATHS:
        raise ValueError("Unexpected archive paths or commit")
    for item in entries:
        if type(item["size"]) is not int or item["size"] <= 0 or not re.fullmatch(
            "[0-9a-f]{64}", item["sha256"]
        ):
            raise ValueError(f"Invalid archive metadata: {item['path']}")
    return entries


def source(relative: str, folder: Path | None) -> bytes:
    if folder is not None:
        path = folder.absolute() / Path(relative).name
        if not regular(path):
            raise ValueError(f"Missing source: {path}")
        return path.read_bytes()
    try:
        return subprocess.check_output(
            ["git", "--no-lazy-fetch", "--no-replace-objects", "cat-file", "blob",
             f"{COMMIT}:{relative}"],
            cwd=ROOT,
            env={**os.environ, "GIT_ALLOW_PROTOCOL": ""},
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(
            f"Cannot read {relative} from local Git history ({COMMIT}). "
            "For a shallow clone run 'git fetch --unshallow', or stage the release "
            "assets with 'python scripts/restore_solver_archives.py --from-dir DIRECTORY' "
            "(see scripts/bench/README.md)."
        ) from exc


def verify(item: dict, content: bytes) -> None:
    """Reject wrong archive bytes regardless of source."""
    if len(content) != item["size"] or hashlib.sha256(content).hexdigest() != item["sha256"]:
        raise ValueError(f"Size or SHA-256 mismatch: {item['path']}")


def archive_lookup(directory: Path):
    """Resolve requested archives once per test session, outside the checkout if missing."""
    entries = {Path(item["path"]).name: item for item in manifest()}

    @cache
    def resolve(name: str) -> Path:
        item = entries[name]
        path = ROOT / item["path"]
        if regular(path):
            verify(item, path.read_bytes())
            return path
        content = source(item["path"], None)
        verify(item, content)
        path = directory / name
        with path.open("xb") as output:
            output.write(content)
        return path

    return resolve


def main() -> None:
    """Check all six files before creating any missing destinations."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify only, without writing")
    mode.add_argument("--from-dir", type=Path, help="flat local folder instead of Git")
    args = parser.parse_args()
    pending = {}
    try:
        for item in manifest():
            relative = item["path"]
            path = ROOT / relative
            if regular(path):
                content = path.read_bytes()
            elif args.check:
                raise ValueError(f"Missing archive: {relative}")
            else:
                content = source(relative, args.from_dir)
                pending[path] = content
            verify(item, content)

        for path, content in pending.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(content)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(f"Verified {len(PATHS)} solver archives; restored {len(pending)}.")


if __name__ == "__main__":
    main()
