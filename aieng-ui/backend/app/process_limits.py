"""Memory cap and tree cleanup for child processes, on Windows via a Job Object.

POSIX CAD runners retain their setrlimit preamble and subprocess.run path.

``contain(proc, memory_mb)`` puts a started process in a Job Object that
  * limits the commit charge of the whole job (the process and descendants
    created after assignment) to ``memory_mb``: an allocation past it fails
    inside the child, which may handle the failure or exit; and
  * kills every process still in the job when the job is closed, so a timeout,
    or the death of the process holding the job, cleans up contained descendants.

PIRA: assignment occurs after process startup. A child spawned before assignment
is not contained. This is not a hostile-code boundary. Eliminating that race
requires suspended creation and resuming the main thread after assignment.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any


class MemoryCapExceeded(RuntimeError):
    """A child failed and Windows reported a job cap violation, not necessarily causal."""

    def __init__(self, message: str, *, cmd: list[str] | None = None,
                 returncode: int | None = None, stdout: str | bytes | None = None,
                 stderr: str | bytes | None = None) -> None:
        super().__init__(message)
        self.cmd, self.returncode = cmd, returncode
        self.stdout = self.output = stdout
        self.stderr = stderr


class Containment:
    """A Job Object holding one process tree; inert outside Windows."""

    def __init__(self, memory_mb: int) -> None:
        self.memory_mb = memory_mb
        self._job: Any = None
        self._port: Any = None
        self._cap_hit = False

    @property
    def active(self) -> bool:
        return self._job is not None

    def peak_mb(self) -> float | None:
        """Peak commit of the whole job so far, in MB; None when not contained."""
        if self._job is None:
            return None
        return _win.query_peak_bytes(self._job) / (1024 * 1024)

    def cap_hit(self) -> bool:
        """Whether Windows reported a job memory violation, not why a child exited.

        Notifications can be dropped by Windows; absence is not proof that no
        allocation was denied. Peak memory is diagnostic only, never evidence.
        """
        if self._job is not None and self.memory_mb > 0:
            self._cap_hit = self._cap_hit or _win.poll_memory_limit(self._port)
        return self._cap_hit

    def close(self) -> None:
        """Close the job, killing every process still in it."""
        if self._job is not None:
            job, self._job = self._job, None
            port, self._port = self._port, None
            _win.close(job, port)


def contain(proc: subprocess.Popen, memory_mb: int) -> Containment:
    """Put ``proc`` (just started) in a job capped at ``memory_mb`` MB; 0 disables the cap.

    The kill-on-close cleanup applies even when the cap is disabled. Outside
    Windows this returns an inert Containment.
    """
    containment = Containment(max(0, int(memory_mb)))
    if os.name == "nt":
        try:
            containment._job, containment._port = _win.create_job(proc.pid, containment.memory_mb)
        except BaseException:
            proc.kill()
            proc.communicate()  # reap a child whose assignment failed
            raise
    return containment


def run_limited(
    cmd: list[str], *, timeout: float, memory_mb: int, label: str, capture_output: bool = False,
    popen: Callable[..., subprocess.Popen] | None = None, **popen_kwargs: Any,
) -> subprocess.CompletedProcess:
    """``subprocess.run`` with the process tree contained (see ``contain``).

    Raises ``subprocess.TimeoutExpired`` like ``subprocess.run`` does, after
    killing the whole tree, and ``MemoryCapExceeded`` when the process failed
    and Windows reported a job memory violation. The violation alone does not
    establish why the child exited; the exception retains its exit code/output.
    ``popen`` replaces ``subprocess.Popen`` as the way to get the process.
    """
    if os.name != "nt" and popen is None:
        return subprocess.run(cmd, timeout=timeout, capture_output=capture_output, **popen_kwargs)
    if capture_output:
        popen_kwargs["stdout"] = popen_kwargs["stderr"] = subprocess.PIPE
    proc = (popen or subprocess.Popen)(cmd, **popen_kwargs)
    job = contain(proc, memory_mb)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            job.close()
            proc.kill()
            stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr) from None
        if proc.returncode != 0 and job.cap_hit():
            raise MemoryCapExceeded(
                memory_cap_message(label, memory_mb, returncode=proc.returncode,
                                   stdout=stdout, stderr=stderr),
                cmd=cmd, returncode=proc.returncode, stdout=stdout, stderr=stderr,
            )
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    finally:
        job.close()
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


def memory_cap_message(
    label: str, memory_mb: int, *, returncode: int | None = None,
    stdout: str | bytes | None = None, stderr: str | bytes | None = None,
) -> str:
    """Report observed cap evidence without claiming it caused the child's exit."""
    message = (
        f"Windows reported a violation of the {memory_mb} MB memory cap during {label} "
        "(AIENG_CAD_MAX_MEMORY_MB; 0 disables the cap). "
        "This does not establish why the child exited. "
        "For memory pressure, simplify the operation or raise the cap."
    )
    if returncode is not None:
        message += f"\nChild exit code: {returncode}."
    for name, output in (("stdout", stdout), ("stderr", stderr)):
        if output:
            if isinstance(output, bytes):
                output = output.decode(errors="replace")
            message += f"\n{name}:\n{output}"
    return message


class _Win:
    """ctypes binding for the few Job Object calls used here."""

    _EXTENDED_LIMIT_INFORMATION = 9
    _ASSOCIATE_COMPLETION_PORT_INFORMATION = 7
    _MSG_JOB_MEMORY_LIMIT = 10
    _WAIT_TIMEOUT = 258
    _LIMIT_JOB_MEMORY = 0x0200
    _LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x0400  # a crash exits instead of waiting on an error dialog
    _LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit), ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class AssociateCompletionPort(ctypes.Structure):
            _fields_ = [("CompletionKey", ctypes.c_void_p), ("CompletionPort", wintypes.HANDLE)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        for name in ("SetInformationJobObject", "QueryInformationJobObject"):
            getattr(k32, name).restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k32.QueryInformationJobObject.argtypes = (
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CreateIoCompletionPort.restype = wintypes.HANDLE
        k32.CreateIoCompletionPort.argtypes = (
            wintypes.HANDLE, wintypes.HANDLE, ctypes.c_size_t, wintypes.DWORD)
        k32.GetQueuedCompletionStatus.restype = wintypes.BOOL
        k32.GetQueuedCompletionStatus.argtypes = (
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD)
        self._ctypes, self._k32, self._ExtendedLimit = ctypes, k32, ExtendedLimit
        self._AssociateCompletionPort = AssociateCompletionPort

    def _check(self, ok: Any, what: str) -> None:
        if not ok:
            raise OSError(self._ctypes.get_last_error(), f"{what} failed")

    def create_job(self, pid: int, memory_mb: int) -> tuple[int, int]:
        ctypes, k32 = self._ctypes, self._k32
        job = k32.CreateJobObjectW(None, None)
        self._check(job, "CreateJobObjectW")
        port = None
        try:
            port = k32.CreateIoCompletionPort(ctypes.c_void_p(-1), None, 0, 1)
            self._check(port, "CreateIoCompletionPort")
            association = self._AssociateCompletionPort(None, port)
            # Associate before assignment to avoid missing early violation notifications.
            self._check(k32.SetInformationJobObject(
                job, self._ASSOCIATE_COMPLETION_PORT_INFORMATION,
                ctypes.byref(association), ctypes.sizeof(association)),
                "SetInformationJobObject(completion port)")
            info = self._ExtendedLimit()
            flags = self._LIMIT_KILL_ON_JOB_CLOSE | self._LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            if memory_mb > 0:
                flags |= self._LIMIT_JOB_MEMORY
                info.JobMemoryLimit = memory_mb * 1024 * 1024
            info.BasicLimitInformation.LimitFlags = flags
            self._check(k32.SetInformationJobObject(job, self._EXTENDED_LIMIT_INFORMATION,
                                                    ctypes.byref(info), ctypes.sizeof(info)),
                        "SetInformationJobObject")
            handle = k32.OpenProcess(self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE, False, pid)
            self._check(handle, "OpenProcess")
            try:
                self._check(k32.AssignProcessToJobObject(job, handle), "AssignProcessToJobObject")
            finally:
                k32.CloseHandle(handle)
        except BaseException:
            k32.CloseHandle(job)
            if port:
                k32.CloseHandle(port)
            raise
        return job, port

    def query_peak_bytes(self, job: int) -> int:
        info = self._ExtendedLimit()
        self._check(self._k32.QueryInformationJobObject(job, self._EXTENDED_LIMIT_INFORMATION,
                                                        self._ctypes.byref(info), self._ctypes.sizeof(info),
                                                        None), "QueryInformationJobObject")
        return int(info.PeakJobMemoryUsed)

    def poll_memory_limit(self, port: int) -> bool:
        """Drain this job's notifications; only a hard memory-limit message counts."""
        ctypes = self._ctypes
        message = ctypes.c_ulong()
        key = ctypes.c_size_t()
        overlapped = ctypes.c_void_p()
        hit = False
        while True:
            ok = self._k32.GetQueuedCompletionStatus(
                port, ctypes.byref(message), ctypes.byref(key), ctypes.byref(overlapped), 0)
            if not ok:
                if ctypes.get_last_error() == self._WAIT_TIMEOUT:
                    return hit
                self._check(ok, "GetQueuedCompletionStatus")
            if message.value == self._MSG_JOB_MEMORY_LIMIT:
                hit = True

    def close(self, job: int, port: int) -> None:
        self._k32.CloseHandle(job)
        self._k32.CloseHandle(port)


_win: Any = _Win() if sys.platform == "win32" else None
