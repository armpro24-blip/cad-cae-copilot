"""Windows job memory evidence and process-tree cleanup regressions."""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from app.process_limits import MemoryCapExceeded, contain, run_limited

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects are Windows-only")

DENIED_ALLOCATION = (
    "import time; time.sleep(0.1); print('before allocation', flush=True); "
    "x = bytearray(256 * 1024 * 1024)"
)
RECOVERED_ALLOCATION = (
    "import sys, time\ntime.sleep(0.1)\n"
    "try:\n    x = bytearray(256 * 1024 * 1024)\n"
    "except MemoryError:\n    print('allocation recovered')\n"
)


@pytest.mark.parametrize("text", [False, True])
def test_a_denied_allocation_keeps_diagnostics_without_claiming_exit_cause(text: bool) -> None:
    cmd = [sys.executable, "-c", DENIED_ALLOCATION]
    with pytest.raises(MemoryCapExceeded, match="128 MB memory cap") as caught:
        run_limited(cmd, timeout=15, memory_mb=128, label="probe", capture_output=True,
                    text=text, env=dict(os.environ), stdin=subprocess.DEVNULL)
    exc = caught.value
    assert exc.cmd == cmd
    assert exc.returncode == 1
    assert exc.stdout == ("before allocation\n" if text else b"before allocation\r\n")
    assert exc.output == exc.stdout
    assert ("MemoryError" if text else b"MemoryError") in exc.stderr
    assert "MemoryError" in str(exc)
    assert "before allocation" in str(exc)
    assert "Child exit code: 1" in str(exc)
    assert "does not establish why the child exited" in str(exc)
    assert "was stopped" not in str(exc)


@pytest.mark.parametrize("memory_mb", [0, 256])
def test_a_child_within_the_cap_runs_normally(memory_mb: int) -> None:
    code = "x = bytearray(64 * 1024 * 1024); print('allocated')"
    done = run_limited([sys.executable, "-c", code], timeout=15, memory_mb=memory_mb,
                       label="probe", capture_output=True, text=True,
                       env=dict(os.environ), stdin=subprocess.DEVNULL)
    assert done.returncode == 0
    assert done.stdout.strip() == "allocated"
    assert done.stderr == ""


def test_memory_limit_is_aggregate_across_descendants() -> None:
    # Each 64 MB allocation fits separately; together with both interpreters
    # they exceed this job's 128 MB commit limit.
    child = "x = bytearray(64 * 1024 * 1024)"
    code = (
        "import os, subprocess, sys, time\ntime.sleep(0.1)\n"
        "x = bytearray(64 * 1024 * 1024)\n"
        f"p = subprocess.run([sys.executable, '-c', {child!r}], "
        "env=dict(os.environ), stdin=subprocess.DEVNULL, capture_output=True, text=True)\n"
        "print(p.stderr, file=sys.stderr)\nsys.exit(p.returncode)\n"
    )
    with pytest.raises(MemoryCapExceeded) as caught:
        run_limited([sys.executable, "-c", code], timeout=15, memory_mb=128,
                    label="aggregate probe", capture_output=True, text=True,
                    env=dict(os.environ), stdin=subprocess.DEVNULL)
    assert caught.value.returncode == 1
    assert "MemoryError" in caught.value.stderr


def test_an_ordinary_failure_is_not_blamed_on_the_cap() -> None:
    done = run_limited([sys.executable, "-c", "raise SystemExit(3)"], timeout=15, memory_mb=128,
                       label="probe", capture_output=True, text=True,
                       env=dict(os.environ), stdin=subprocess.DEVNULL)
    assert done.returncode == 3


def test_assignment_failure_kills_and_reaps_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import process_limits

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                            env=dict(os.environ), stdin=subprocess.DEVNULL)

    def fail_assignment(*args):
        raise OSError("job assignment failed")

    monkeypatch.setattr(process_limits._win, "create_job", fail_assignment)
    try:
        with pytest.raises(OSError, match="job assignment failed"):
            contain(proc, 128)
        assert proc.returncode is not None
    finally:
        proc.kill()
        proc.wait(timeout=5)


@pytest.mark.parametrize("memory_mb", [0, 128])
def test_a_timeout_kills_the_grandchildren_too(tmp_path, memory_mb: int) -> None:
    psutil = pytest.importorskip("psutil")
    pid_file = tmp_path / "grandchild.pid"
    spawner = (
        "import os, subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
        "env=dict(os.environ), stdin=subprocess.DEVNULL)\n"
        f"with open({str(pid_file)!r}, 'w') as f: f.write(str(g.pid))\n"
        "print('before timeout', flush=True)\n"
        "print('timeout stderr', file=sys.stderr, flush=True)\n"
        "time.sleep(120)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        run_limited([sys.executable, "-c", spawner], timeout=3, memory_mb=memory_mb, label="probe",
                    capture_output=True, text=True,
                    env=dict(os.environ), stdin=subprocess.DEVNULL)
    assert caught.value.stdout.strip() == "before timeout"
    assert caught.value.stderr.strip() == "timeout stderr"
    grandchild = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while psutil.pid_exists(grandchild) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not psutil.pid_exists(grandchild)


@pytest.mark.parametrize("exit_code", [0, 3])
def test_ordinary_near_cap_exit_keeps_its_diagnostics(exit_code: int) -> None:
    code = (
        "import sys, time; time.sleep(0.1); "
        "x = bytearray(112 * 1024 * 1024); "
        "print('ordinary stdout'); print('ordinary stderr', file=sys.stderr); "
        f"sys.exit({exit_code})"
    )
    done = run_limited([sys.executable, "-c", code], timeout=15, memory_mb=128,
                       label="probe", capture_output=True, text=True,
                       env=dict(os.environ), stdin=subprocess.DEVNULL)
    assert done.returncode == exit_code
    assert done.stdout.strip() == "ordinary stdout"
    assert done.stderr.strip() == "ordinary stderr"


@pytest.mark.parametrize("exit_code", [0, 7])
def test_recovered_denial_does_not_establish_a_later_exit_cause(exit_code: int) -> None:
    code = RECOVERED_ALLOCATION + (
        "print('independent exit marker', file=sys.stderr)\n"
        f"sys.exit({exit_code})"
    )
    kwargs = dict(timeout=15, memory_mb=128, label="probe", capture_output=True,
                  text=True, env=dict(os.environ), stdin=subprocess.DEVNULL)
    if exit_code == 0:
        done = run_limited([sys.executable, "-c", code], **kwargs)
        assert done.returncode == 0
        assert done.stdout.strip() == "allocation recovered"
        assert done.stderr.strip() == "independent exit marker"
    else:
        with pytest.raises(MemoryCapExceeded) as caught:
            run_limited([sys.executable, "-c", code], **kwargs)
        assert caught.value.returncode == 7
        assert caught.value.stdout.strip() == "allocation recovered"
        assert caught.value.stderr.strip() == "independent exit marker"
        assert "independent exit marker" in str(caught.value)
        assert "does not establish why the child exited" in str(caught.value)


@pytest.mark.parametrize("denied", [False, True])
def test_streaming_containment_interface_uses_latched_os_evidence(denied: bool) -> None:
    code = RECOVERED_ALLOCATION if denied else (
        "import time; time.sleep(0.1); x = bytearray(112 * 1024 * 1024); raise SystemExit(3)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            env=dict(os.environ), stdin=subprocess.DEVNULL)
    job = contain(proc, 128)
    try:
        assert job.active
        stdout, _ = proc.communicate(timeout=15)
        peak = job.peak_mb()
        assert peak is not None
        if denied:
            assert stdout.strip() == "allocation recovered"  # actual MemoryError, not peak inference
            assert proc.returncode == 0  # cap evidence need not mean failure
        else:
            assert 0.9 * 128 < peak < 128  # former false-positive region
            assert proc.returncode == 3
        assert job.cap_hit() is denied
        assert job.cap_hit() is denied  # draining the port must not lose evidence
    finally:
        job.close()
        job.close()  # cleanup remains idempotent
        proc.communicate(timeout=5)
    assert not job.active
    assert job.peak_mb() is None
