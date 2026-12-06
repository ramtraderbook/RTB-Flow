"""Fail-closed loader for the pinned native indicator engine."""
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

from backend_nautilus.native.footprint_native import _open_locked_artifact

SOURCE_SHA256 = "a02b4f77362c0fca3f6b8d0489197be4d339c7a63f61aed7acc313b244552a26"
PINNED_SHA256 = "7ea6e55980bce3d384100df0ff0a5f46148235485a9eb7d5cdc25b0e65e83677"
PYD_PATH = Path(__file__).resolve().parent / "artifacts" / PINNED_SHA256[:16] / "rtb_indicator_engine.pyd"
_loaded = None


def load_native(expected_sha256=PINNED_SHA256):
    """Verify the artifact under a deny-write lock and load it in place."""
    global _loaded
    try:
        path = PYD_PATH.resolve(strict=True)
        with _open_locked_artifact(path) as artifact:
            if file_digest(artifact, "sha256").hexdigest() != expected_sha256:
                raise ValueError(f"SHA-256 mismatch for {PYD_PATH}")
            if _loaded is None:
                loader = ExtensionFileLoader("rtb_indicator_engine", str(path))
                spec = spec_from_loader(loader.name, loader)
                if spec is None:
                    raise ImportError("extension loader did not produce a module spec")
                module = module_from_spec(spec)
                loader.exec_module(module)
                module.IndicatorEngine
                _loaded = module
            return _loaded
    except Exception as error:
        raise ImportError(f"native indicator engine unavailable or invalid: {error}") from error


IndicatorEngine = load_native().IndicatorEngine


def _restore_engine(state):
    engine = IndicatorEngine()
    engine.__setstate__(state)
    return engine
