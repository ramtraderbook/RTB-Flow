"""Fail-closed loader for the pinned native indicator engine."""
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

from backend_nautilus.native.footprint_native import _open_locked_artifact

SOURCE_SHA256 = "08f6f1510bdf02d3e2d420410a2312e02dc3026118979363e2faa1659be22db5"
PINNED_SHA256 = "41aa97e0d1b56f9a6a0ba06c2459ae31f071aa645b59659ddaf659ef4a892c9e"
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
