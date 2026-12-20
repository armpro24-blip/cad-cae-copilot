"""Attempt tracing through the batch entry point, without CalculiX."""

import hashlib
import json
import subprocess
import tempfile
from unittest.mock import Mock

import pytest

from app import simulation_runner as sr


ERROR = "*ERROR in bounadd: increase nboun_"
SILENT = subprocess.CompletedProcess([], 4294967295, "estimates", "launcher")


@pytest.fixture
def deck(tmp_path, monkeypatch):
    monkeypatch.setenv("AIENG_CCX_TRACE", "1")
    monkeypatch.setenv("TRACE_TEST", "private-env")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sr, "_find_ccx", lambda: ["private-dir/conda.exe", "private-arg"])
    path = tmp_path / "job.inp"
    path.write_bytes(b"private-input\r\n")
    return path


def traces(deck):
    records = []
    for path in deck.parent.glob("aieng_ccx_*.json"):
        text = path.read_text(encoding="utf-8")
        assert "private-" not in text
        records.append(json.loads(text))
    return records


@pytest.mark.parametrize("second", ["success", "bounadd", "timeout"])
def test_trace_both_attempts(deck, monkeypatch, second):
    frd = deck.with_suffix(".frd")
    failure = subprocess.TimeoutExpired(["private-arg"], 1, output=b"partial", stderr=b"timeout")
    diagnostic = "x" * 3000 + ERROR + "y" * 3000

    def run(*args, **kwargs):
        if process.call_count == 1:
            return SILENT
        if second == "timeout":
            raise failure
        if second == "bounadd":
            return subprocess.CompletedProcess([], 201, "", diagnostic)
        frd.touch()
        return subprocess.CompletedProcess([], 0, "done", "")

    process = Mock(side_effect=run)
    monkeypatch.setattr(subprocess, "run", process)
    if second == "timeout":
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            sr._run_calculix_with_crash_retry(deck, deck.parent)
        assert caught.value is failure
    else:
        rc, log, out, retry = sr._run_calculix_with_crash_retry(deck, deck.parent)
        assert retry["succeeded"] is (second == "success")
        assert (rc, log, out) == ((0, "done\n", frd) if second == "success" else (201, "\n" + diagnostic, None))
    assert process.call_count == 2
    first, last = sorted(traces(deck), key=lambda r: r["stdout"] != "estimates")
    assert first["work_id"] == last["work_id"]
    digest = hashlib.sha256(deck.read_bytes()).hexdigest()
    for record in (first, last):
        assert record["launcher"] == "conda.exe"
        assert record["deck_sha256_before"] == record["deck_sha256_after"] == digest
    assert first["returncode"] == 4294967295 and not first["frd_present"]
    assert first["stdout"] == "estimates" and first["stderr"] == "launcher"
    assert last["frd_present"] is (second == "success")
    if second == "timeout":
        assert last["exception"] == "TimeoutExpired"
        assert (last["stdout"], last["stderr"]) == ("partial", "timeout")
    elif second == "bounadd":
        assert last["returncode"] == 201 and len(last["stderr"]) <= 2000
        assert ERROR in last["stderr_bounadd"] and len(last["stderr_bounadd"]) <= 2000
    else:
        assert last["returncode"] == 0


def test_reported_error_not_retried_and_deck_change_visible(deck, monkeypatch):
    original = deck.read_bytes()

    def run(*args, **kwargs):
        deck.write_bytes(b"changed")
        return subprocess.CompletedProcess([], 201, ERROR, "")

    monkeypatch.setattr(subprocess, "run", run)
    assert sr._run_calculix_with_crash_retry(deck, deck.parent) == (201, ERROR + "\n", None, None)
    record, = traces(deck)
    assert record["deck_sha256_before"] == hashlib.sha256(original).hexdigest()
    assert record["deck_sha256_after"] == hashlib.sha256(b"changed").hexdigest()


@pytest.mark.parametrize("mode", [None, "0", "1"])
def test_trace_off_or_unwritable_does_not_change_result(deck, monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("AIENG_CCX_TRACE")
    else:
        monkeypatch.setenv("AIENG_CCX_TRACE", mode)
    writer = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", writer)
    monkeypatch.setattr(subprocess, "run", Mock(return_value=SILENT))
    assert sr._run_calculix(deck, deck.parent) == (4294967295, "estimates\nlauncher", None)
    assert writer.call_count == int(mode == "1")
