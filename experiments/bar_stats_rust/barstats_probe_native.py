"""Load only the locally compiled experimental BarStats extension."""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import sys


_NAME = 'barstats_probe_native_ext'
_ARTIFACT = Path(__file__).resolve().parent / 'target/release/barstats_probe_native_ext.dll'


def _load():
    if _NAME in sys.modules:
        return sys.modules[_NAME]
    path = _ARTIFACT.resolve(strict=True)
    loader = ExtensionFileLoader(_NAME, str(path))
    spec = spec_from_loader(_NAME, loader)
    if spec is None:
        raise ImportError(f'no loader specification for {path}')
    module = module_from_spec(spec)
    loader.exec_module(module)
    sys.modules[_NAME] = module  # Used by pickle after this adapter is imported.
    return module


_native = _load()
BarStatsCalculator = _native.BarStatsCalculator
round_probe = _native.round_probe
