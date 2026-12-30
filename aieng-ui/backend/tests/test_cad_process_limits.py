"""CAD callers keep OS memory evidence distinct from a child's exit cause."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import brep_geometry_checks as brep
from app import cad_generation as cad
from app import process_limits as limits


def test_posix_wrapper_preserves_subprocess_run(monkeypatch: pytest.MonkeyPatch) -> None:
    # Simulate the platform selection even in the Windows regression lane.
    monkeypatch.setattr(limits, "os", SimpleNamespace(name="posix"))
    done = subprocess.CompletedProcess(["runner"], 3, "stdout", "stderr")
    run = Mock(return_value=done)
    monkeypatch.setattr(limits.subprocess, "run", run)
    env = dict(os.environ)
    assert limits.run_limited(
        ["runner"], timeout=7, memory_mb=128, label="probe", capture_output=True,
        text=True, env=env, stdin=subprocess.DEVNULL,
    ) is done
    run.assert_called_once_with(
        ["runner"], timeout=7, capture_output=True, text=True, env=env,
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.parametrize("executor,label", [
    (cad._execute_build123d_code, "build123d execution"),
    (cad._execute_sdf_code, "SDF execution"),
    (cad._execute_manifold_code, "Manifold execution"),
])
def test_cad_callers_forward_memory_and_launch_isolation(
    monkeypatch: pytest.MonkeyPatch, executor, label: str,
) -> None:
    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "321")
    monkeypatch.setenv("AIENG_CAD_TEST_ENV", "snapshot")

    def deny(cmd, **kwargs):
        assert kwargs["memory_mb"] == 321
        assert kwargs["label"] == label
        assert kwargs["timeout"] == 11
        assert kwargs["env"] is not os.environ
        assert kwargs["env"]["AIENG_CAD_TEST_ENV"] == "snapshot"
        assert kwargs["stdin"] == subprocess.DEVNULL
        raise limits.MemoryCapExceeded("observed violation; independent exit")

    monkeypatch.setattr(cad, "run_limited", deny)
    with pytest.raises(limits.MemoryCapExceeded, match="observed violation; independent exit"):
        executor("result = None", timeout=11)


def test_brep_memory_failure_marks_targets_unknown(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    step = tmp_path / "fixture.step"
    step.write_text("fixture", encoding="utf-8")
    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "321")
    message = limits.memory_cap_message("B-Rep checks", 321, returncode=7, stderr="independent exit")

    def deny(cmd, **kwargs):
        assert kwargs["memory_mb"] == 321
        assert kwargs["label"] == "B-Rep checks"
        assert kwargs["env"] == dict(os.environ)
        assert kwargs["env"] is not os.environ
        assert kwargs["stdin"] == subprocess.DEVNULL
        raise limits.MemoryCapExceeded(message)

    monkeypatch.setattr(brep, "run_limited", deny)
    report = brep.run_brep_checks(step, [
        {"id": "pair", "kind": "no_interference", "part_a": 0, "part_b": 1},
        {"id": "other", "kind": "clearance_within", "part_a": 0, "part_b": 1},
    ])
    assert report["error"] == message
    assert set(report["results"]) == {"pair", "other"}
    for result in report["results"].values():
        assert result == {"status": "unknown", "detail": message, "measured": None, "expected": None}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object integration")
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("outcome", ["denied", "ordinary", "recovered", "recovered_failure"])
def test_cad_real_child_diagnostics(
    monkeypatch: pytest.MonkeyPatch, streaming: bool, outcome: str,
) -> None:
    # Keep the actual CAD spawn, containment and response paths; replace only
    # geometry generation so the cap check needs no large CAD dependency load.
    code = "import sys, time\ntime.sleep(0.1)\nprint('before allocation', flush=True)\n"
    if outcome == "ordinary":
        code += "x = bytearray(112 * 1024 * 1024)\nraise SystemExit('ordinary exit')\n"
    elif outcome == "denied":
        code += "x = bytearray(256 * 1024 * 1024)\n"
    else:
        code += (
            "try:\n    x = bytearray(256 * 1024 * 1024)\n"
            "except MemoryError:\n    print('allocation recovered', flush=True)\n"
        )
        if outcome == "recovered_failure":
            code += "print('independent exit', file=sys.stderr)\nraise SystemExit(7)\n"
    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "128")
    monkeypatch.setattr(cad, "_build_build123d_runner_script", lambda *_: code)
    if streaming:
        events = list(cad._execute_build123d_code_streaming("unused", timeout=15, heartbeat_interval_s=0.01))
        assert events[0] == {"kind": "heartbeat", "elapsed_s": 0}
        terminal = [event for event in events if event["kind"] != "heartbeat"]
        assert len(terminal) == 1
        if outcome == "recovered":
            assert terminal[0]["kind"] == "result"
            return
        assert terminal[0]["kind"] == "error"
        error = terminal[0]["error"]
    else:
        if outcome == "recovered":
            assert cad._execute_build123d_code("unused", timeout=15) == (b"", b"", b"", {}, None)
            return
        with pytest.raises(RuntimeError) as caught:
            cad._execute_build123d_code("unused", timeout=15)
        error = str(caught.value)
    if outcome == "ordinary":
        assert "ordinary exit" in error
        assert "memory cap" not in error
    else:
        assert "128 MB memory cap" in error
        assert "before allocation" in error
        assert "does not establish why the child exited" in error
        assert "MemoryError" in error if outcome == "denied" else "independent exit" in error
        assert "Child exit code: 1" in error if outcome == "denied" else "Child exit code: 7" in error


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object integration")
@pytest.mark.parametrize("cancel", [False, True])
def test_streaming_timeout_and_early_close_reap_child_and_descendant(
    tmp_path, monkeypatch: pytest.MonkeyPatch, cancel: bool,
) -> None:
    import time

    psutil = pytest.importorskip("psutil")
    pid_file = tmp_path / "pids"
    code = (
        "import os, subprocess, sys, time\ntime.sleep(0.1)\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
        "env=dict(os.environ), stdin=subprocess.DEVNULL)\n"
        f"with open({str(pid_file)!r}, 'w') as f: f.write(str(os.getpid()) + ' ' + str(g.pid))\n"
        "time.sleep(120)\n"
    )
    monkeypatch.setattr(cad, "_build_build123d_runner_script", lambda *_: code)
    monkeypatch.setenv("AIENG_CAD_MAX_MEMORY_MB", "128")
    stream = cad._execute_build123d_code_streaming("unused", timeout=3, heartbeat_interval_s=0.01)
    try:
        if cancel:
            assert next(stream)["kind"] == "heartbeat"
            deadline = time.monotonic() + 10
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert pid_file.exists()
        else:
            events = list(stream)
            assert events[-1] == {"kind": "error", "error": "build123d execution timed out after 3s"}
    finally:
        stream.close()
    pids = [int(pid) for pid in pid_file.read_text().split()]
    deadline = time.monotonic() + 5
    while any(psutil.pid_exists(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not any(psutil.pid_exists(pid) for pid in pids)


@pytest.mark.skipif(sys.platform != "win32", reason="priority classes are a Windows feature")
def test_solver_behind_a_launcher_yields_to_the_users_programs(tmp_path, monkeypatch) -> None:
    from app import simulation_runner as sr

    report = tmp_path / "solver.py"
    report.write_text("import ctypes as c\nk = c.windll.kernel32\nk.GetCurrentProcess.restype = c.c_void_p\n"
                      "print('priority', k.GetPriorityClass(c.c_void_p(k.GetCurrentProcess())))\n")
    launcher = tmp_path / "ccx.cmd"
    launcher.write_text(f'@"{sys.executable}" "{report}"\n')
    monkeypatch.setattr(sr, "_find_ccx", lambda: [str(launcher)])

    (tmp_path / "deck.inp").write_text("*NODE\n")
    code, log, _ = sr._run_calculix(tmp_path / "deck.inp", tmp_path)

    assert code == 0 and f"priority {subprocess.BELOW_NORMAL_PRIORITY_CLASS}" in log
