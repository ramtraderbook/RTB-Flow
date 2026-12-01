"""Fail-closed loader for the pinned Windows CPython 3.14 VP extension."""
import os
from contextlib import contextmanager
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

PYD_PATH = Path(__file__).resolve().parent / "artifacts" / "eb9988b9eb816d16" / "rtb_vp_actor.pyd"
PINNED_SHA256 = "eb9988b9eb816d16d2836838b5922a111e38d402f95513341d455c6954834d28"


@contextmanager
def _open_locked_artifact(path):
    """Share reads, but deny writers and replacement while loading the artifact."""
    if os.name != 'nt':
        raise OSError('the pinned VP extension requires Windows')

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    generic_read, file_share_read = 0x80000000, 0x00000001
    open_existing, file_attribute_normal = 3, 0x00000080
    handle = create(str(path), generic_read, file_share_read, None,
                    open_existing, file_attribute_normal, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    # The descriptor owns the Win32 handle after open_osfhandle succeeds.
    try:
        with os.fdopen(fd, 'rb', closefd=False) as artifact:
            yield artifact
    finally:
        os.close(fd)


def load_native():
    """Hash the locked artifact and load it in place, without a fallback."""
    try:
        path = PYD_PATH.resolve(strict=True)
        with _open_locked_artifact(path) as artifact:
            if file_digest(artifact, 'sha256').hexdigest() != PINNED_SHA256:
                raise ValueError(f"SHA-256 mismatch for {PYD_PATH}")
            loader = ExtensionFileLoader('rtb_vp_actor', str(path))
            spec = spec_from_loader(loader.name, loader)
            if spec is None:
                raise ImportError('extension loader did not produce a module spec')
            # Native initialization can run in either of these import steps.
            module = module_from_spec(spec)
            loader.exec_module(module)
            for name in ('RustVPCalculator', 'RustKlineVPCalculator', 'RustNakedVPOCTracker'):
                getattr(module, name)
        return module
    except Exception as error:
        raise ImportError(f"native VP extension unavailable or invalid: {error}") from error


_native = load_native()
RustVPCalculator = _native.RustVPCalculator
RustKlineVPCalculator = _native.RustKlineVPCalculator
RustNakedVPOCTracker = _native.RustNakedVPOCTracker


def fused_publish(calculator, price):
    """Invoke the selected calculator's whole-profile publication boundary."""
    return calculator.publish(price)
