"""Offline CLI checks in a disposable tree, independent of the real archives."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def tree(tmp_path):
    scripts = tmp_path / "scripts"
    (scripts / "bench").mkdir(parents=True)
    shutil.copy(SCRIPTS / "restore_solver_archives.py", scripts)
    manifest = Path("bench/solver_archives.json")
    data = json.loads((SCRIPTS / manifest).read_text())
    folder = tmp_path / "stage"
    folder.mkdir()
    paths = []
    for item in data["archives"]:
        path = tmp_path / item["path"]
        paths.append(path)
        content = path.name.encode()
        (folder / path.name).write_bytes(content)
        item.update(size=len(content), sha256=hashlib.sha256(content).hexdigest())
    (scripts / manifest).write_text(json.dumps(data))
    return paths, folder


def run(folder, *args):
    script = folder.parent / "scripts/restore_solver_archives.py"
    return subprocess.run([sys.executable, script, *args], cwd=folder, capture_output=True)


def test_restore_and_preserve_changes(tree):
    paths, folder = tree
    assert b"Missing archive" in run(folder, "--check").stderr
    assert not any(path.exists() for path in paths)
    assert run(folder, "--from-dir", folder).returncode == 0
    assert run(folder, "--check").returncode == 0
    paths[0].write_bytes(b"edited")
    assert b"mismatch" in run(folder, "--from-dir", folder).stderr
    assert paths[0].read_bytes() == b"edited"


def test_bad_source_writes_nothing(tree):
    paths, folder = tree
    (folder / paths[-1].name).write_bytes(b"x" * len(paths[-1].name))
    assert b"mismatch" in run(folder, "--from-dir", folder).stderr
    assert not any(path.exists() for path in paths)


def test_reject_linked_destination(tree):
    paths, folder = tree
    parent = paths[0].parent
    parent.parent.mkdir(parents=True)
    try:
        parent.symlink_to(folder, target_is_directory=True)
    except OSError as exc:
        pytest.skip(str(exc))
    assert b"Unsafe link" in run(folder, "--from-dir", folder).stderr
