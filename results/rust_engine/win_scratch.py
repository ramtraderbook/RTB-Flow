"""Atomic Windows child-directory creation relative to an owned directory handle.

This primitive does not establish ownership or validate the parent handle's ancestry.
"""

import ctypes
import os
from contextlib import ExitStack, contextmanager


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
def open_scratch_root(path):
    """Hold an existing local directory chain; caller approves the root's use.

    This checks filesystem objects, not ACLs or exclusive ownership of contents.
    Only fixed, directly mapped Windows drive volumes are supported.
    """
    if not isinstance(path, str) or len(path) < 3 or not path[0].isascii() or not path[0].isalpha() or path[1:3] != ':\\':
        raise ValueError("expected an absolute local drive path")
    components = path[3:].split('\\')
    if not components or not all(components):
        raise ValueError("expected a directory below the volume root")
    for component in components:
        _validate_name(component)
    if os.name != "nt":
        raise OSError("Windows directory handles are required")

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    kernel.GetDriveTypeW.restype = ctypes.c_uint32
    kernel.QueryDosDeviceW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    kernel.QueryDosDeviceW.restype = ctypes.c_uint32
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                  ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    kernel.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                                 ctypes.c_uint32, ctypes.c_uint32]
    kernel.GetFinalPathNameByHandleW.restype = ctypes.c_uint32
    kernel.GetFileInformationByHandleEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                    ctypes.c_void_p, ctypes.c_uint32]
    kernel.GetFileInformationByHandleEx.restype = ctypes.c_int
    device = ctypes.create_unicode_buffer(32768)
    drive = path[:2]
    if kernel.GetDriveTypeW(drive + '\\') != 3:
        raise OSError("scratch root must be on a fixed local volume")
    if not kernel.QueryDosDeviceW(drive, device, len(device)):
        raise ctypes.WinError(ctypes.get_last_error())
    target = device.value
    prefix = r'\Device\HarddiskVolume'
    if not target.startswith(prefix) or not target[len(prefix):].isascii() or not target[len(prefix):].isdigit():
        raise OSError("unsupported drive mapping")

    class AttributeTag(ctypes.Structure):
        _fields_ = [("attributes", ctypes.c_uint32), ("tag", ctypes.c_uint32)]

    def close(handle):
        if not kernel.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def validate(handle):
        info = AttributeTag()
        if not kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not info.attributes & 0x10 or info.attributes & 0x400:
            raise OSError("scratch path contains a nonordinary directory")

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtCreateFile.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32,
        ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock), ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32]
    ntdll.NtCreateFile.restype = ctypes.c_int32
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_int32]
    ntdll.RtlNtStatusToDosError.restype = ctypes.c_uint32
    with ExitStack() as stack:
        handle = kernel.CreateFileW(drive + '\\', 0x00100081, 3, None, 3, 0x02200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        stack.callback(close, handle)
        validate(handle)
        final_path = ctypes.create_unicode_buffer(32768)
        count = kernel.GetFinalPathNameByHandleW(handle, final_path, len(final_path), 2)
        if not count:
            raise ctypes.WinError(ctypes.get_last_error())
        if count >= len(final_path) or final_path.value.rstrip('\\').casefold() != target.casefold():
            raise OSError("volume anchor does not match local drive mapping")
        for component in components:
            buf = ctypes.create_unicode_buffer(component)
            length = len(component.encode('utf-16-le'))
            string = _UnicodeString(length, length, ctypes.cast(buf, ctypes.c_void_p))
            attrs = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), handle,
                                      ctypes.pointer(string), 0x40, None, None)
            iosb = _IoStatusBlock()
            child = ctypes.c_void_p()
            status = ntdll.NtCreateFile(ctypes.byref(child), 0x00100081, ctypes.byref(attrs),
                                        ctypes.byref(iosb), None, 0, 3, 1, 0x200021, None, 0)
            if status < 0:
                raise ctypes.WinError(ntdll.RtlNtStatusToDosError(status))
            handle = child.value
            stack.callback(close, handle)
            validate(handle)
        yield handle


@contextmanager
def _open_relative(parent_handle, name, *, disposition, options, access, share):
    _validate_name(name)
    if os.name != 'nt':
        raise OSError('Windows directory handles are required')
    if not isinstance(parent_handle, int) or parent_handle in (0, -1, ctypes.c_void_p(-1).value):
        raise ValueError('invalid parent handle')
    ntdll = ctypes.WinDLL('ntdll')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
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
    size = len(name.encode('utf-16-le'))
    string = _UnicodeString(size, size, ctypes.cast(buf, ctypes.c_void_p))
    attrs = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent_handle,
                              ctypes.pointer(string), 0x40, None, None)
    iosb = _IoStatusBlock()
    handle = ctypes.c_void_p()
    status = ntdll.NtCreateFile(ctypes.byref(handle), access, ctypes.byref(attrs),
                                ctypes.byref(iosb), None, 0, share, disposition, options, None, 0)
    if status < 0:
        raise ctypes.WinError(ntdll.RtlNtStatusToDosError(status))
    try:
        yield handle.value
    finally:
        if not kernel.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def open_child_directory(parent_handle, name):
    """Open an existing ordinary directory without traversing reparse points."""
    with _open_relative(parent_handle, name, disposition=1, options=0x200021,
                        access=0x00100081, share=3) as handle:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetFileInformationByHandleEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                        ctypes.c_void_p, ctypes.c_uint32]
        kernel.GetFileInformationByHandleEx.restype = ctypes.c_int
        info = (ctypes.c_uint32 * 2)()
        if not kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not info[0] & 0x10 or info[0] & 0x400:
            raise ValueError('directory chain contains a link or reparse point')
        yield handle


@contextmanager
def create_child_file(parent_handle, name):
    """Exclusively create a non-directory file and retain its read/write handle."""
    # Permit readers, but never share write or delete while the handle is held.
    with _open_relative(parent_handle, name, disposition=2, options=0x200060,
                        access=0x00100183, share=1) as handle:
        import msvcrt
        # Duplicate only the handle, never the path; the underlying file stays held.
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.DuplicateHandle.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32,
                                          ctypes.c_int, ctypes.c_uint32]
        kernel.DuplicateHandle.restype = ctypes.c_int
        proc = kernel.GetCurrentProcess()
        duplicate = ctypes.c_void_p()
        if not kernel.DuplicateHandle(proc, handle, proc, ctypes.byref(duplicate), 0, 0, 2):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(duplicate.value, os.O_RDWR | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle(duplicate)
            raise
        try:
            stream = os.fdopen(fd, 'w+b')
        except BaseException:
            os.close(fd)
            raise
        with stream:
            yield stream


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
