"""Fail-closed process identity probes without optional dependencies."""
from __future__ import annotations

import ctypes
import errno
import os
from dataclasses import dataclass
from typing import Protocol


class ProbeError(RuntimeError):
    """Process identity could not be established."""


@dataclass(frozen=True)
class ProcessIdentity:
    alive: bool
    created_at: float | None


class ProcessProbe(Protocol):
    def identity(self, pid: int) -> ProcessIdentity: ...
    def current_identity(self) -> tuple[int, ProcessIdentity]: ...
    def processes_with_env_marker(self, marker: str) -> list[int]: ...


class SystemProcessProbe:
    def identity(self, pid: int) -> ProcessIdentity:
        if pid <= 0:
            raise ProbeError('invalid process id')
        if os.name == 'nt':
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME)]
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                code = ctypes.get_last_error()
                if code == 87:
                    return ProcessIdentity(False, None)
                if code == 5:
                    return ProcessIdentity(True, None)
                raise ProbeError(f'OpenProcess failed: {code}')
            try:
                exit_code = wintypes.DWORD()
                if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    raise ProbeError('GetExitCodeProcess failed')
                if exit_code.value != 259:
                    return ProcessIdentity(False, None)
                creation, exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
                if not kernel.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                    raise ProbeError('GetProcessTimes failed')
                ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                return ProcessIdentity(True, ticks / 10_000_000)
            finally:
                kernel.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return ProcessIdentity(False, None)
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                return ProcessIdentity(False, None)
            raise ProbeError('process probe failed') from exc
        try:
            with open(f'/proc/{pid}/stat', encoding='ascii') as stream:
                fields = stream.read().rsplit(')', 1)[1].split()
            if fields[0] == 'Z':
                return ProcessIdentity(False, None)
            return ProcessIdentity(True, float(fields[19]))
        except (OSError, ValueError, IndexError) as exc:
            raise ProbeError('process creation time unavailable') from exc

    def current_identity(self) -> tuple[int, ProcessIdentity]:
        pid = os.getpid()
        return pid, self.identity(pid)

    def processes_with_env_marker(self, marker: str) -> list[int]:
        raise ProbeError('process marker scan unavailable')
