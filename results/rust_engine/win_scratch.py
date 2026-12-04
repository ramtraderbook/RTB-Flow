"""Atomic Windows child-directory creation relative to an owned directory handle.

This primitive does not establish ownership or validate the parent handle's ancestry.
"""

import ctypes
import os
from contextlib import contextmanager


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                ("Buffer", ctypes.c_void_p)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ulong), ("RootDirectory", ctypes.c_void_p),
                ("ObjectName", ctypes.POINTER(_UnicodeString)), ("Attributes", ctypes.c_ulong),
                ("SecurityDescriptor", ctypes.c_void_p), ("SecurityQualityOfService", ctypes.c_void_p)]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


def _validate_name(name):
    if not isinstance(name, str):
        raise ValueError("child name must be a string")
    if (not name or name in (".", "..") or name[-1] in " ."
            or any(c in name for c in '\\/:\x00<>"|?*')
            or any(ord(c) < 32 for c in name)):
        raise ValueError("invalid child component")
    try:
        encoded = name.encode("utf-16-le", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError("invalid child component") from exc
    if len(encoded) > 65534:
        raise ValueError("child component too long")


@contextmanager
def create_child_directory(parent_handle, name):
    """Create a new child and hold its non-delete-shared handle for the context."""
    _validate_name(name)
    if os.name != "nt":
        raise OSError("Windows directory handles are required")
    if not isinstance(parent_handle, int) or parent_handle in (0, -1, ctypes.c_void_p(-1).value):
        raise ValueError("invalid parent handle")

    ntdll = ctypes.WinDLL("ntdll")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll.NtCreateFile.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32,
        ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock), ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32]
    ntdll.NtCreateFile.restype = ctypes.c_int32
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_int32]
    ntdll.RtlNtStatusToDosError.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int

    buf = ctypes.create_unicode_buffer(name)
    byte_length = len(name.encode("utf-16-le"))
    string = _UnicodeString(byte_length, byte_length, ctypes.cast(buf, ctypes.c_void_p))
    attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent_handle,
                                   ctypes.pointer(string), 0x40, None, None)
    iosb = _IoStatusBlock()
    child = ctypes.c_void_p()
    # FILE_CREATE, FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT |
    # FILE_OPEN_REPARSE_POINT; omit FILE_SHARE_DELETE.
    status = ntdll.NtCreateFile(ctypes.byref(child), 0x00100081, ctypes.byref(attributes),
                                ctypes.byref(iosb), None, 0, 3, 2, 0x200021, None, 0)
    if status < 0:
        error = ntdll.RtlNtStatusToDosError(status)
        raise ctypes.WinError(error)
    try:
        yield child.value
    finally:
        if not kernel.CloseHandle(child):
            raise ctypes.WinError(ctypes.get_last_error())
