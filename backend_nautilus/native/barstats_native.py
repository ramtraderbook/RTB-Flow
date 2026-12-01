"""Fail-closed loader for the pinned Windows CPython 3.14 BarStats extension.

The expected digest is owned by the caller (``bar_stats_actor.py``) so that the
selected binary is part of the Cribado code hash. There is no Python fallback.
"""
import os
from contextlib import contextmanager
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

ARTIFACTS = Path(__file__).resolve().parent / "artifacts"
PYD_PATH = ARTIFACTS / "04c4aa57a07278e0" / "rtb_barstats.pyd"
_loaded: dict[str, object] = {}


@contextmanager
def _open_locked_artifact(path):
    """Share reads, but deny writers and replacement while loading the artifact."""
    if os.name != 'nt':
        raise OSError('the pinned BarStats extension requires Windows')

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
    try:
        with os.fdopen(fd, 'rb', closefd=False) as artifact:
            yield artifact
    finally:
        os.close(fd)


def load_native(expected_sha256):
    """Verify the locked artifact against the caller's digest, then load it in place."""
    try:
        path = PYD_PATH.resolve(strict=True)
        with _open_locked_artifact(path) as artifact:
            if file_digest(artifact, 'sha256').hexdigest() != expected_sha256:
                raise ValueError(f"SHA-256 mismatch for {PYD_PATH}")
            if expected_sha256 in _loaded:
                # A PyO3 module initializes once per process; reuse it.
                return _loaded[expected_sha256]
            loader = ExtensionFileLoader('rtb_barstats', str(path))
            spec = spec_from_loader(loader.name, loader)
            if spec is None:
                raise ImportError('extension loader did not produce a module spec')
            module = module_from_spec(spec)
            loader.exec_module(module)
            module.BarStatsCalculator, module.round_probe
    except Exception as error:
        raise ImportError(f"native BarStats extension unavailable or invalid: {error}") from error
    # Pickled calculators resolve the class through this module's attribute.
    globals().update(BarStatsCalculator=module.BarStatsCalculator, round_probe=module.round_probe)
    _loaded[expected_sha256] = module
    return module


def __getattr__(name):
    """Unpickling in a fresh process: load via the actor's pinned digest."""
    if name in ('BarStatsCalculator', 'round_probe'):
        import backend_nautilus.indicators.general.bar_stats_actor  # noqa: F401 (binds the digest)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
