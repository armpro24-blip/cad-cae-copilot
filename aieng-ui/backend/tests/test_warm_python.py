"""The spare CAD process must be a faster route to the same run, nothing else."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import cad_generation as cad
from app import warm_python
from app.process_limits import MemoryCapExceeded, run_limited

SCRIPT = """
import build123d, json, os, sys
print(json.dumps({"pid": os.getpid(), "argv": sys.argv[1:], "stdin": sys.stdin.read(),
                  "path0": sys.path[0], "name": __name__, "marked": hasattr(build123d, "marked")}))
build123d.marked = True
"""


def test_linux_cad_threads_respect_the_operator(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    assert cad._runner_subprocess_env()["OPENBLAS_NUM_THREADS"] == "1"
    assert "OPENBLAS_NUM_THREADS" not in os.environ
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "3")
    assert cad._runner_subprocess_env()["OPENBLAS_NUM_THREADS"] == "3"


@pytest.fixture
def env(tmp_path: Path):
    """An environment whose build123d is an empty stub, so no CAD stack is needed."""
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "build123d.py").write_text("", encoding="utf-8")
    (tmp_path / "script.py").write_text(SCRIPT, encoding="utf-8")
    warm_python.builds.discard()
    yield {**os.environ, "PYTHONPATH": str(stub)}
    warm_python.builds.discard()


def _run(tmp_path: Path, env: dict[str, str], memory_mb: int = 0) -> dict:
    import json

    done = run_limited(
        [sys.executable, str(tmp_path / "script.py"), "a b", "ü"], timeout=30, memory_mb=memory_mb,
        label="probe", capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
        popen=warm_python.builds.popen)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_spare_runs_the_script_like_a_new_process_and_only_once(tmp_path: Path, env) -> None:
    cold = _run(tmp_path, env)
    warm_python.builds.prepare(env)
    spare_pid = warm_python.builds._spare.pid
    warm = _run(tmp_path, env)
    warm_python.builds.prepare(env)
    again = _run(tmp_path, env)

    assert warm["pid"] == spare_pid
    assert len({cold["pid"], warm["pid"], again["pid"]}) == 3
    for run in (cold, warm, again):
        run.pop("pid")
        assert run == {"argv": ["a b", "ü"], "stdin": "", "path0": str(tmp_path),
                       "name": "__main__", "marked": False}


def test_changed_environment_does_not_use_the_spare(tmp_path: Path, env) -> None:
    warm_python.builds.prepare(env)
    spare = warm_python.builds._spare
    assert _run(tmp_path, {**env, "AIENG_PROBE": "1"})["pid"] != spare.pid
    assert spare.poll() is not None


def test_dead_spare_falls_back_to_a_new_process(tmp_path: Path, env) -> None:
    warm_python.builds.prepare(env)
    spare = warm_python.builds._spare
    spare.kill()
    spare.wait()
    assert _run(tmp_path, env)["pid"] != spare.pid


def test_failed_import_in_the_spare_does_not_lose_the_script(tmp_path: Path, env) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "build123d.py").write_text("raise ImportError('broken install')", encoding="utf-8")
    env = {**env, "PYTHONPATH": str(broken)}
    (tmp_path / "script.py").write_text("print('\"ran\"')", encoding="utf-8")
    warm_python.builds.prepare(env)
    assert _run(tmp_path, env) == "ran"


def test_spare_exits_when_its_owner_does(tmp_path: Path, env) -> None:
    code = "import os; from app.warm_python import builds as w; w.prepare(dict(os.environ)); print(w._spare.pid, flush=True); os._exit(0)"
    backend = str(Path(cad.__file__).parents[1])
    owner_env = {**env, "PYTHONPATH": os.pathsep.join([backend, env["PYTHONPATH"]])}
    # Reading to the end waits for the spare too if it inherited this pipe.
    out = subprocess.run([sys.executable, "-c", code], env=owner_env, capture_output=True, text=True,
                         timeout=30, stdin=subprocess.DEVNULL)
    pid = int(out.stdout)
    psutil = pytest.importorskip("psutil")
    deadline = time.monotonic() + 10
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not psutil.pid_exists(pid)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object integration")
def test_memory_cap_applies_to_the_spare(tmp_path: Path, env) -> None:
    (tmp_path / "script.py").write_text("x = bytearray(256 * 1024 * 1024)", encoding="utf-8")
    warm_python.builds.prepare(env)
    with pytest.raises(MemoryCapExceeded):
        _run(tmp_path, env, memory_mb=128)


def test_streaming_build_returns_when_done_and_survives_long_output(monkeypatch) -> None:
    monkeypatch.setattr(cad, "_build_build123d_runner_script", lambda *_: "print('x' * 300_000)")
    started = time.monotonic()
    events = list(cad._execute_build123d_code_streaming("unused", timeout=20, heartbeat_interval_s=15))
    warm_python.builds.discard()
    assert events[-1]["kind"] == "result"
    assert time.monotonic() - started < 10


def test_creating_a_project_prepares_its_first_build(tmp_path: Path, env, monkeypatch) -> None:
    from _api_support import _make_patch_settings
    from app import runtime
    from app.app_factory import create_app
    from app.cad_generation import _runner_subprocess_env

    monkeypatch.setenv("PYTHONPATH", env["PYTHONPATH"])
    create_app(_make_patch_settings(tmp_path))
    assert runtime.invoke_tool("aieng.create_project", {"name": "first"})["status"] == "empty"
    spare_pid = warm_python.builds._spare.pid

    assert _run(tmp_path, _runner_subprocess_env())["pid"] == spare_pid


def test_only_an_edited_assembly_prepares_the_interference_check() -> None:
    warm_python.checks.discard()
    try:
        cad._expect_assembly_feedback({"named_parts": ["plate"]})
        assert warm_python.checks._spare is None
        cad._expect_assembly_feedback({"named_parts": ["plate", "rib"]})
        assert warm_python.checks._spare is not None
    finally:
        warm_python.checks.discard()


def test_interference_check_answers_the_same_on_the_spare(tmp_path: Path) -> None:
    b3d = pytest.importorskip("build123d")
    from app.brep_geometry_checks import run_brep_checks

    step = tmp_path / "overlap.step"
    boxes = [b3d.Box(10, 10, 10), b3d.Pos(5, 0, 0) * b3d.Box(10, 10, 10)]
    b3d.export_step(b3d.Compound(children=boxes), str(step))
    topology = {"entities": [
        {"id": "solid_001", "type": "solid", "name": "left", "bounding_box": [-5, -5, -5, 5, 5, 5]},
        {"id": "solid_002", "type": "solid", "name": "right", "bounding_box": [0, -5, -5, 10, 5, 5]},
    ]}
    warm_python.checks.discard()
    cold = run_brep_checks(step, [], topology, assembly_pair_limit=10)
    warm_python.checks.prepare(dict(os.environ))
    spare = warm_python.checks._spare
    warm = run_brep_checks(step, [], topology, assembly_pair_limit=10)

    assert spare.returncode == 0  # The check ran on it.
    assert [r["status"] for r in cold["results"].values()] == ["fail"]
    assert warm == cold
