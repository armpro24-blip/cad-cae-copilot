"""BRep launch isolation, independent of whether OCP is installed."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app import brep_geometry_checks as brep


@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_brep_launch_copies_environment_and_isolates_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    key = "AIENG_BREP_TEST_ENV"
    monkeypatch.setenv(key, "python_snapshot")
    step = tmp_path / "fixture.step"
    step.write_text("fixture", encoding="utf-8")
    result = {"status": "pass", "measured": 0.0, "expected": 0.0}

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        assert isinstance(env, dict), "BRep must pass an explicit environment snapshot"
        assert env is not os.environ
        assert env[key] == "python_snapshot"
        assert kwargs["stdin"] == subprocess.DEVNULL
        env[key] = "child_only"
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"pair": result}), "")

    monkeypatch.setattr(brep.subprocess, "run", fake_run)
    report = brep.run_brep_checks(
        step, [{"id": "pair", "kind": "no_interference", "part_a": 0, "part_b": 1}],
        timeout=17,
    )

    assert os.environ[key] == "python_snapshot"
    if outcome == "success":
        assert report == {"results": {"pair": result}}
    else:
        assert report == {
            "error": "B-Rep checks timed out after 17s",
            "results": {"pair": {
                "status": "unknown", "detail": "B-Rep check timed out after 17s",
                "measured": None, "expected": None,
            }},
        }


@pytest.mark.skipif(sys.platform != "win32", reason="Native environment divergence is Windows-specific")
def test_brep_child_uses_python_environment_when_native_environment_diverges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "AIENG_BREP_TEST_ENV"
    monkeypatch.setenv(key, "python_snapshot")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.SetEnvironmentVariableW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
    kernel.SetEnvironmentVariableW.restype = ctypes.c_int
    step = tmp_path / "fixture.step"
    step.write_text("fixture", encoding="utf-8")
    # Exercise the real child launch without requiring OCP or a STEP fixture.
    monkeypatch.setattr(brep, "_BREP_RUNNER_TEMPLATE", (
        "import json, os\n"
        f"print(json.dumps({{'pair': {{'measured': os.environ.get({key!r})}}}}))\n"
    ))

    assert kernel.SetEnvironmentVariableW(key, "native_poison")
    try:
        report = brep.run_brep_checks(
            step, [{"id": "pair", "kind": "no_interference", "part_a": 0, "part_b": 1}],
            timeout=30,
        )
    finally:
        assert kernel.SetEnvironmentVariableW(key, "python_snapshot")

    assert report == {"results": {"pair": {"measured": "python_snapshot"}}}
