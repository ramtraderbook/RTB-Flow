"""Fail-closed loader for the pinned native indicator engine."""
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

from backend_nautilus.native.footprint_native import _open_locked_artifact

SOURCE_SHA256 = '15da22926cc3711825f2f4668c86d1b2a204e87750e6d8247567e12a9e9644a4'
PINNED_SHA256 = 'aa0335690b0722fe842f96ec232061eda790c1be5ce09ddabef27f2e79250e37'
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
