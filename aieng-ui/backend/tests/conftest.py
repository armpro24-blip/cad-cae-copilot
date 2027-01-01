from __future__ import annotations

import os
from pathlib import Path
import runpy
import tempfile

import pytest

# Parallel pytest-xdist workers import the app at once: one data folder each.
if "PYTEST_XDIST_WORKER" in os.environ:
    os.environ["AIENG_PLATFORM_DATA"] = tempfile.mkdtemp(prefix="aieng-tests-")


@pytest.fixture(scope="session")
def solver_archive(tmp_path_factory):
    script = Path(__file__).resolve().parents[3] / "scripts/restore_solver_archives.py"
    return runpy.run_path(str(script))["archive_lookup"](tmp_path_factory.mktemp("archives"))
