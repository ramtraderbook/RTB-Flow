"""Fail-closed loader for the pinned Windows CPython 3.14 VP extension."""
from hashlib import sha256
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

PYD_PATH = Path(__file__).resolve().parent / "artifacts" / "83b1ca769f87927a" / "rtb_vp_actor.pyd"
PINNED_SHA256 = "83b1ca769f87927aff690e12e58e202c74e1a9ff8e81c249a6b079a70a2b1fb1"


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
