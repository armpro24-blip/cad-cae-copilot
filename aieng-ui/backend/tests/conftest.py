from __future__ import annotations

import os
import tempfile

# Parallel pytest-xdist workers import the app at once: one data folder each.
if "PYTEST_XDIST_WORKER" in os.environ:
    os.environ["AIENG_PLATFORM_DATA"] = tempfile.mkdtemp(prefix="aieng-tests-")
