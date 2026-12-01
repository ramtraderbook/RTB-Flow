"""Experimental drop-in: the Python FootprintCalculator with native profile building.

State, history, seeding, naked-VPOC tracking and pickling stay in the Python
parent class; only `_build_profile` and the live-scalar subset are native.
Empty or zero-volume buckets fall back to the unchanged Python code.
"""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import sys

from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator

_NAME = 'footprint_probe_native_ext'
_ARTIFACT = Path(__file__).resolve().parent / 'target/release/footprint_probe_native_ext.dll'


def _load():
    if _NAME in sys.modules:
        return sys.modules[_NAME]
    loader = ExtensionFileLoader(_NAME, str(_ARTIFACT.resolve(strict=True)))
    module = module_from_spec(spec_from_loader(_NAME, loader))
    loader.exec_module(module)
    sys.modules[_NAME] = module
    return module


_native = _load()


class NativeFootprintCalculator(FootprintCalculator):
    def _build_profile(self, fp: dict) -> dict:
        out = _native.build_profile(fp)
        return super()._build_profile(fp) if out is None else out

    def get_live_scalars(self, timeframe: str) -> dict:
        bar = self._active.get(timeframe)
        fp = dict(bar.fp) if bar and bar.fp else {}
        if len(fp) < 5:
            return super().get_live_scalars(timeframe)
        scalars = _native.build_scalars(fp)
        if scalars is None:
            return super().get_live_scalars(timeframe)
        vpoc, poc_delta, vah, val, singles, high, low = scalars
        return {
            f"footprint_vpoc_live_{timeframe}": vpoc,
            f"footprint_poc_delta_live_{timeframe}": poc_delta,
            f"footprint_vah_live_{timeframe}": vah,
            f"footprint_val_live_{timeframe}": val,
            f"footprint_single_prints_live_{timeframe}": singles,
            f"footprint_high_vol_nodes_live_{timeframe}": high,
            f"footprint_low_vol_nodes_live_{timeframe}": low,
        }
