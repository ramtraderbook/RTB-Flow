"""Private Windows containment; not a job store, lease, sandbox or approval."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import math
import subprocess
import sys
import threading
import time

_WINDOWS = sys.platform == "win32"
_WRAPPER = """import ctypes, subprocess, sys
if sys.stdin.buffer.read(1) != b'G':
    sys.exit(253)
rc = subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL)
exit_process = ctypes.WinDLL('kernel32').ExitProcess
exit_process.argtypes = [ctypes.c_uint32]
exit_process(rc)
"""


class _BasicLimits(C.Structure):
    _fields_ = [
        ("process_time", C.c_int64), ("job_time", C.c_int64),
        ("flags", W.DWORD), ("minimum_working_set", C.c_size_t),
        ("maximum_working_set", C.c_size_t), ("active_limit", W.DWORD),
        ("affinity", C.c_size_t), ("priority", W.DWORD), ("scheduling", W.DWORD),
    ]


class _ExtendedLimits(C.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io_counters", C.c_uint64 * 6),
        ("process_memory", C.c_size_t), ("job_memory", C.c_size_t),
        ("peak_process_memory", C.c_size_t), ("peak_job_memory", C.c_size_t),
    ]


class _Accounting(C.Structure):
    _fields_ = [
        ("times", C.c_int64 * 4), ("page_faults", W.DWORD),
        ("total", W.DWORD), ("active", W.DWORD), ("terminated", W.DWORD),
    ]


class _WindowsJob:
    def __init__(self) -> None:
        self.kernel = C.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([C.c_void_p, W.LPCWSTR], W.HANDLE),
            "SetInformationJobObject": ([W.HANDLE, C.c_int, C.c_void_p, W.DWORD], W.BOOL),
            "QueryInformationJobObject": ([W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.c_void_p], W.BOOL),
            "GetModuleFileNameW": ([W.HANDLE, W.LPWSTR, W.DWORD], W.DWORD),
            "OpenProcess": ([W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
            "AssignProcessToJobObject": ([W.HANDLE, W.HANDLE], W.BOOL),
            "TerminateJobObject": ([W.HANDLE, W.UINT], W.BOOL),
            "CloseHandle": ([W.HANDLE], W.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = args, result
        self.handle = self._check(self.kernel.CreateJobObjectW(None, None))
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            self._check(self.kernel.SetInformationJobObject(
                self.handle, 9, C.byref(limits), C.sizeof(limits)))
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _check(value):
        if not value:
            raise C.WinError(C.get_last_error())
        return value

    def interpreter(self) -> str:
        path = C.create_unicode_buffer(32768)
        count = self._check(self.kernel.GetModuleFileNameW(None, path, len(path)))
        if count >= len(path):
            raise OSError("current Python image path is truncated")
        return path.value

    def assign(self, pid: int) -> None:
        process = self._check(self.kernel.OpenProcess(0x0101, False, pid))
        try:  # PROCESS_SET_QUOTA | PROCESS_TERMINATE; only our waiting wrapper.
            self._check(self.kernel.AssignProcessToJobObject(self.handle, process))
        finally:
            self._check(self.kernel.CloseHandle(process))

    def active(self) -> int:
        info = _Accounting()
        self._check(self.kernel.QueryInformationJobObject(
            self.handle, 1, C.byref(info), C.sizeof(info), None))
        return info.active

    def terminate(self) -> None:
        self._check(self.kernel.TerminateJobObject(self.handle, 1))

    def close(self) -> None:
        if self.handle:
            self._check(self.kernel.CloseHandle(self.handle))
            self.handle = None


class ProcessCleanupError(OSError):
    """La terminación del grupo propio no pudo confirmarse."""


def _budget(value, name: str) -> float:
    try:
        valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be finite and positive")
    return float(value)


class WindowsJobProcess:
    """Proceso propio: wait aplica presupuesto; close cancela; sin watchdog."""

    def __init__(self, args, *, cwd, run_timeout_s, cleanup_timeout_s,
                 stdout=None, stderr=None, env=None) -> None:
        self.run_timeout_s = _budget(run_timeout_s, "run_timeout_s")
        self.cleanup_timeout_s = _budget(cleanup_timeout_s, "cleanup_timeout_s")
        if (not isinstance(args, (tuple, list)) or not args or not args[0]
                or any(not isinstance(arg, str) or "\x00" in arg for arg in args)):
            raise ValueError("args must be a nonempty sequence of strings without NUL")
        if stdout == subprocess.PIPE or stderr == subprocess.PIPE:
            raise ValueError("PIPE capture is unsupported; use caller-owned files")
        if not _WINDOWS:
            raise OSError("bounded process containment requires Windows")
        self.args = tuple(args)
        self._lock = threading.RLock()
        self._job = self._proc = self._broken = None
        self._assigned = False
        try:
            self._job = _WindowsJob()
            self._proc = subprocess.Popen(
                [self._job.interpreter(), "-I", "-S", "-B", "-c", _WRAPPER, *args],
                cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=stdout,
                stderr=stderr, close_fds=True,
            )
            self._job.assign(self._proc.pid)
            self._assigned = True
            self._deadline = time.monotonic() + self.run_timeout_s
            self._proc.stdin.write(b"G")
            self._proc.stdin.close()
        except BaseException:
            self.terminate()
            raise

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self):
        return self._proc.returncode

    def poll(self):
        with self._lock:
            if self._broken:
                raise self._broken
            code = self._proc.poll()
            return code if self._job is None or self._job.active() == 0 else None

    def wait(self, *, on_heartbeat=None, heartbeat_interval_s=20) -> int:
        try:
            next_heartbeat = (time.monotonic() + _budget(heartbeat_interval_s, "heartbeat_interval_s")
                              if on_heartbeat is not None else None)
            while True:
                with self._lock:
                    if self._broken:
                        raise self._broken
                    if self._job is None:
                        return self._proc.returncode
                    now = time.monotonic()
                    if now >= self._deadline:
                        raise subprocess.TimeoutExpired(self.args, self.run_timeout_s)
                    code = self.poll()
                    if code is not None:
                        self._job.close()
                        self._job = None
                        return code
                if next_heartbeat is not None and now >= next_heartbeat:
                    on_heartbeat()
                    next_heartbeat = time.monotonic() + heartbeat_interval_s
                time.sleep(0.01)
        except BaseException:
            self.terminate()
            raise

    def terminate(self) -> None:
        with self._lock:
            if self._broken:
                raise self._broken
            if self._job is None:
                return
            error = None
            try:
                deadline = time.monotonic() + self.cleanup_timeout_s
                if self._assigned:
                    self._job.terminate()
                    while self._job.active():
                        if time.monotonic() >= deadline:
                            raise TimeoutError("owned job is still active")
                        time.sleep(0.01)
                elif self._proc is not None:
                    self._proc.kill()  # unassigned wrapper cannot release payload
                if self._proc is not None:
                    self._proc.wait(timeout=max(0, deadline - time.monotonic()))
            except BaseException as exc:
                error = exc
            try:
                if self._proc is not None and self._proc.stdin is not None:
                    self._proc.stdin.close()
            except BaseException as exc:
                error = error or exc
            try:
                self._job.close()
                self._job = None
            except BaseException as exc:
                error = error or exc
            if error is not None:
                # str(TimeoutExpired) repeats the command line; name only what expired.
                detail = ("process did not exit within the cleanup budget"
                          if isinstance(error, subprocess.TimeoutExpired) else str(error))
                self._broken = ProcessCleanupError(f"owned process cleanup unconfirmed: {detail}")
                raise self._broken from error

    def close(self) -> None:
        self.terminate()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()
