"""Race-free signalling of a specifically identified recovered batch process."""
import os
import select
import signal

from backend.generator.storage import process_creation_time


def terminate_verified_process(pid: int, created: int) -> bool:
    """Signal only an identity-matching OS handle and wait at most ten seconds."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x0001 | 0x1000 | 0x00100000, False, pid)
        if not handle:
            return False
        try:
            start, end, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(start), ctypes.byref(end), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                return False
            if ((start.dwHighDateTime << 32) | start.dwLowDateTime) != created:
                return False
            if not kernel.TerminateProcess(handle, 1):
                return False
            return kernel.WaitForSingleObject(handle, 10_000) == 0
        finally:
            kernel.CloseHandle(handle)
    if not hasattr(os, 'pidfd_open') or not hasattr(signal, 'pidfd_send_signal'):
        return False
    fd = os.pidfd_open(pid)
    try:
        if process_creation_time(pid) != created:
            return False
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        return bool(poller.poll(10_000))
    finally:
        os.close(fd)
