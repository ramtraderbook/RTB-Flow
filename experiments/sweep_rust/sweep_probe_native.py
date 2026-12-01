"""Experimental drop-in: SweepDetector with native hot helpers.

Detection state, debounce, snapshots, follow-through and pickling stay in the
Python parent class. Only the per-tick window analysis and the per-publish
window/percentile statistics are native.
"""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import sys

from backend_nautilus.indicators.orderflow.sweep import SWEEP_DEBOUNCE_MS, SWEEP_WINDOW_MS, SweepDetector

_NAME = 'sweep_probe_native_ext'
_ARTIFACT = Path(__file__).resolve().parent / 'target/release/sweep_probe_native_ext.dll'
_WINDOWS = {"5m": "_window_5m", "15m": "_window_15m", "1h": "_window_1h"}


def _load():
    if _NAME in sys.modules:
        return sys.modules[_NAME]
    loader = ExtensionFileLoader(_NAME, str(_ARTIFACT.resolve(strict=True)))
    module = module_from_spec(spec_from_loader(_NAME, loader))
    loader.exec_module(module)
    sys.modules[_NAME] = module
    return module


_native = _load()


class NativeSweepDetector(SweepDetector):
    def add_trade(self, trade: dict) -> dict | None:
        # Same as the parent, but the native analysis reads the deque directly
        # instead of a per-tick list copy.
        ts_ms = trade["timestamp"]
        self._window100.append({
            "ts": ts_ms,
            "price": trade["price"],
            "qty": trade["quantity"],
            "side": "BUY" if not trade["is_buyer_maker"] else "SELL",
        })
        window_cutoff = ts_ms - SWEEP_WINDOW_MS
        while self._window100 and self._window100[0]["ts"] < window_cutoff:
            self._window100.popleft()
        self._clean_windows(ts_ms)
        sweep = _native.analyze_window(self._window100, ts_ms)
        if sweep:
            if ts_ms - self._last_sweep_ts >= SWEEP_DEBOUNCE_MS:
                self._register_sweep(sweep, ts_ms)
                return sweep
            return None
        return None

    def _analyze_window(self, window: list, ts_ms: float) -> dict | None:
        return _native.analyze_window(window, ts_ms)

    def _get_window_stats(self, window_attr: str, now_ms: float, seconds: int) -> dict:
        return _native.window_stats(getattr(self, window_attr))

    def _get_percentile_stats(self, window: str) -> dict:
        return _native.percentile_stats(self._snap_history[window], getattr(self, _WINDOWS[window]))
