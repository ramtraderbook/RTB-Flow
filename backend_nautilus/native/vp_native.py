"""Fail-closed loader for the pinned Windows CPython 3.14 VP extension."""
import atexit
import os
import tempfile
from hashlib import sha256
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

PYD_PATH = Path(__file__).resolve().parent / "artifacts" / "eb9988b9eb816d16" / "rtb_vp_actor.pyd"
PINNED_SHA256 = "eb9988b9eb816d16d2836838b5922a111e38d402f95513341d455c6954834d28"


def _remove_copy(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # Windows keeps loaded extension DLLs locked until process exit.
        pass


def _sweep_stale_copies():
    """Bound temp growth (JD-B-R1-002): unlink copies left by dead processes.

    Copies still loaded by living processes stay locked on Windows and are
    skipped silently; the distinctive prefix guarantees the sweep can never
    match a foreign file.
    """
    # JD-B-R2-001: never touch a sibling's just-written copy that is not yet
    # locked by LoadLibrary — only copies old enough that no healthy start can
    # still be between write and load (10 minutes) are candidates.
    import time
    cutoff = time.time() - 600
    for stale in Path(tempfile.gettempdir()).glob('rtb_vp_actor_*.pyd'):
        try:
            if stale.stat().st_mtime < cutoff:
                stale.unlink()
        except OSError:
            pass


def load_native():
    """Verify the complete artifact before loading; never fall back to Python."""
    copy_path = None
    try:
        _sweep_stale_copies()
        data = PYD_PATH.read_bytes()
        fd, name = tempfile.mkstemp(prefix='rtb_vp_actor_', suffix='.pyd')
        copy_path = Path(name)
        with os.fdopen(fd, 'wb') as copy:
            copy.write(data)
        digest = sha256(copy_path.read_bytes()).hexdigest()
        if digest != PINNED_SHA256:
            raise ValueError(f"SHA-256 mismatch for {PYD_PATH}")
        loader = ExtensionFileLoader("rtb_vp_actor", str(copy_path))
        spec = spec_from_loader(loader.name, loader)
        if spec is None:
            raise ImportError("extension loader did not produce a module spec")
        module = module_from_spec(spec)
        loader.exec_module(module)
        for name in ("RustVPCalculator", "RustKlineVPCalculator", "RustNakedVPOCTracker"):
            getattr(module, name)
        atexit.register(_remove_copy, copy_path)
        return module
    except Exception as error:
        if copy_path is not None:
            _remove_copy(copy_path)
        raise ImportError(f"native VP extension unavailable or invalid: {error}") from error


_native = load_native()
RustVPCalculator = _native.RustVPCalculator
RustKlineVPCalculator = _native.RustKlineVPCalculator
RustNakedVPOCTracker = _native.RustNakedVPOCTracker


def fused_publish(calculator, price):
    """Invoke the selected calculator's whole-profile publication boundary."""
    return calculator.publish(price)
