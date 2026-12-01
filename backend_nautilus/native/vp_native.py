"""Fail-closed loader for the pinned Windows CPython 3.14 VP extension."""
from hashlib import sha256
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

PYD_PATH = Path(__file__).resolve().parent / "artifacts" / "eb9988b9eb816d16" / "rtb_vp_actor.pyd"
PINNED_SHA256 = "eb9988b9eb816d16d2836838b5922a111e38d402f95513341d455c6954834d28"


def load_native():
    """Verify the complete artifact before loading; never fall back to Python."""
    try:
        digest = sha256(PYD_PATH.read_bytes()).hexdigest()
        if digest != PINNED_SHA256:
            raise ValueError(f"SHA-256 mismatch for {PYD_PATH}")
        loader = ExtensionFileLoader("rtb_vp_actor", str(PYD_PATH))
        spec = spec_from_loader(loader.name, loader)
        if spec is None:
            raise ImportError("extension loader did not produce a module spec")
        module = module_from_spec(spec)
        loader.exec_module(module)
        for name in ("RustVPCalculator", "RustKlineVPCalculator", "RustNakedVPOCTracker"):
            getattr(module, name)
        return module
    except Exception as error:
        raise RuntimeError(f"native VP extension unavailable or invalid: {error}") from error


_native = load_native()
RustVPCalculator = _native.RustVPCalculator
RustKlineVPCalculator = _native.RustKlineVPCalculator
RustNakedVPOCTracker = _native.RustNakedVPOCTracker


def fused_publish(calculator, price):
    """Invoke the selected calculator's whole-profile publication boundary."""
    return calculator.publish(price)
