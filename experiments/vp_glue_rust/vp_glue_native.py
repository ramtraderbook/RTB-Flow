"""Experimental drop-in: VolumeProfileCalculator with native per-timeframe blocks.

Only the per-timeframe publication block of get_indicators and the weekly
boundary check run differently; naked VPOCs, taps state, closing logic and
pickling stay in the Python parent. Irregular inputs fall back to the parent's
exact code for that timeframe.
"""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import sys

from backend_nautilus.indicators.general import volume_profile as vpm

_NAME = 'vp_glue_native_ext'
_ARTIFACT = Path(__file__).resolve().parent / 'target/release/vp_glue_native_ext.dll'
WEEK_MS = 7 * 86_400_000
MONDAY_OFFSET_MS = 4 * 86_400_000  # 1970-01-05 (Monday) minus the epoch (Thursday)


def _load():
    if _NAME in sys.modules:
        return sys.modules[_NAME]
    loader = ExtensionFileLoader(_NAME, str(_ARTIFACT.resolve(strict=True)))
    module = module_from_spec(spec_from_loader(_NAME, loader))
    loader.exec_module(module)
    sys.modules[_NAME] = module
    return module


_native = _load()

_TRADE_KEYS = {tf: tuple(k.format(tf=tf) for k in (
    "vpoc_{tf}", "vah_{tf}", "val_{tf}", "price_vs_vpoc_{tf}_pct", "price_vs_vah_{tf}_pct",
    "hvn_nearest_{tf}", "lvn_nearest_{tf}", "vpoc_{tf}_position", "vah_{tf}_position",
    "val_{tf}_position", "value_area_state_{tf}", "profile_shape_{tf}", "profile_bias_{tf}",
    "vpoc_{tf}_tap", "vah_{tf}_tap", "val_{tf}_tap")) for tf in ("4h", "1D", "1W")}
_KLINE_KEYS = {tf: tuple(k.format(tf=tf) for k in (
    "vpoc_{tf}", "vah_{tf}", "val_{tf}", "price_vs_vpoc_{tf}_pct", "price_vs_vah_{tf}_pct",
    "hvn_nearest_{tf}", "lvn_nearest_{tf}", "vpoc_{tf}_position", "vah_{tf}_position",
    "val_{tf}_position", "value_area_state_{tf}",
    "vpoc_{tf}_tap", "vah_{tf}_tap", "val_{tf}_tap")) for tf in ("1M", "6M", "1Y")}
_TAP_KEYS = {tf: (f"vpoc_{tf}", f"vah_{tf}", f"val_{tf}") for tf in ("4h", "1D", "1W", "1M", "6M", "1Y")}


class NativeVolumeProfileCalculator(vpm.VolumeProfileCalculator):
    def _update_trade_tf(self, tf, ts_ms, price, qty, is_maker):
        # Weekly boundary without datetime: for a Monday-aligned start,
        # `_week_start_ms(ts) > start` <=> `ts >= start + WEEK_MS`.
        start = self._bar_starts.get(tf, 0)
        if (tf == "1W" and start and type(start) is int and type(ts_ms) is int
                and start % WEEK_MS == MONDAY_OFFSET_MS and ts_ms < start + WEEK_MS):
            self._trade_calcs[tf].add_trade(price, qty, is_maker)
            return None
        return super()._update_trade_tf(tf, ts_ms, price, qty, is_maker)

    def get_indicators(self) -> dict:
        result: dict = {}
        price = self._current_price
        now_s = self._current_ts_ms / 1000 if self._current_ts_ms else 0.0
        tap = self._tap
        for tf in ("4h", "1D", "1W"):
            vp, hvn, lvn, shape, bias = self._trade_calcs[tf].publish(price)
            if not _native.fill_block(result, _TRADE_KEYS[tf], _TAP_KEYS[tf], price, now_s, vp, hvn, lvn,
                                      shape, bias, True, tap._last_tap_time, tap._cooldowns):
                self._python_trade_block(result, tf, price, now_s, vp, hvn, lvn, shape, bias)
        for tf in ("1M", "6M", "1Y"):
            vp, hvn, lvn = self._kline_calcs[tf].publish(price)
            if not _native.fill_block(result, _KLINE_KEYS[tf], _TAP_KEYS[tf], price, now_s, vp, hvn, lvn,
                                      None, None, False, tap._last_tap_time, tap._cooldowns):
                self._python_kline_block(result, tf, price, now_s, vp, hvn, lvn)
        self._naked_block(result, price, now_s)
        return result

    # ── Python fallbacks: verbatim from VolumeProfileCalculator.get_indicators ──

    def _python_trade_block(self, result, tf, price, now_s, vp, hvn, lvn, shape, bias):
        if not vp:
            return
        result[f"vpoc_{tf}"] = round(vp["vpoc"], 2)
        result[f"vah_{tf}"] = round(vp["vah"], 2)
        result[f"val_{tf}"] = round(vp["val"], 2)
        result[f"price_vs_vpoc_{tf}_pct"] = vpm._pct_diff(price, vp["vpoc"])
        result[f"price_vs_vah_{tf}_pct"] = vpm._pct_diff(price, vp["vah"])
        result[f"hvn_nearest_{tf}"] = hvn
        result[f"lvn_nearest_{tf}"] = lvn
        result[f"vpoc_{tf}_position"] = self._position(price, vp["vpoc"])
        result[f"vah_{tf}_position"] = self._position(price, vp["vah"])
        result[f"val_{tf}_position"] = self._position(price, vp["val"])
        result[f"value_area_state_{tf}"] = self._value_area_state(price, vp["vah"], vp["val"])
        result[f"profile_shape_{tf}"] = shape
        result[f"profile_bias_{tf}"] = bias
        result[f"vpoc_{tf}_tap"] = self._tap.is_active(f"vpoc_{tf}", now_s)
        result[f"vah_{tf}_tap"] = self._tap.is_active(f"vah_{tf}", now_s)
        result[f"val_{tf}_tap"] = self._tap.is_active(f"val_{tf}", now_s)
        tol = vpm._TAP_TOLERANCE
        if abs(price - vp["vpoc"]) <= tol:
            self._tap.check_tap(f"vpoc_{tf}", price, vp["vpoc"], tol, now_s)
        if abs(price - vp["vah"]) <= tol:
            self._tap.check_tap(f"vah_{tf}", price, vp["vah"], tol, now_s)
        if abs(price - vp["val"]) <= tol:
            self._tap.check_tap(f"val_{tf}", price, vp["val"], tol, now_s)

    def _python_kline_block(self, result, tf, price, now_s, vp, hvn, lvn):
        if not vp:
            return
        result[f"vpoc_{tf}"] = round(vp["vpoc"], 2)
        result[f"vah_{tf}"] = round(vp["vah"], 2)
        result[f"val_{tf}"] = round(vp["val"], 2)
        result[f"price_vs_vpoc_{tf}_pct"] = vpm._pct_diff(price, vp["vpoc"])
        result[f"price_vs_vah_{tf}_pct"] = vpm._pct_diff(price, vp["vah"])
        result[f"hvn_nearest_{tf}"] = hvn
        result[f"lvn_nearest_{tf}"] = lvn
        result[f"vpoc_{tf}_position"] = self._position(price, vp["vpoc"])
        result[f"vah_{tf}_position"] = self._position(price, vp["vah"])
        result[f"val_{tf}_position"] = self._position(price, vp["val"])
        result[f"value_area_state_{tf}"] = self._value_area_state(price, vp["vah"], vp["val"])
        result[f"vpoc_{tf}_tap"] = self._tap.is_active(f"vpoc_{tf}", now_s)
        result[f"vah_{tf}_tap"] = self._tap.is_active(f"vah_{tf}", now_s)
        result[f"val_{tf}_tap"] = self._tap.is_active(f"val_{tf}", now_s)

    def _naked_block(self, result, price, now_s):
        naked_by_cat = self._naked.get_all_by_category()
        _daily_merged = sorted(
            naked_by_cat.get("daily", []) + naked_by_cat.get("4h", []),
            key=lambda v: v["date_formed"],
        )
        result["naked_vpocs_daily"] = [{**v, "age_days": self._calc_age_days(v["date_formed"])} for v in _daily_merged]
        result["naked_vpocs_weekly"] = [{**v, "age_days": self._calc_age_days(v["date_formed"])}
                                        for v in naked_by_cat.get("weekly", [])]
        result["naked_vpocs_monthly"] = [{**v, "age_days": self._calc_age_days(v["date_formed"])}
                                         for v in naked_by_cat.get("monthly", [])]
        result.update(self._naked.check_naked_vpoc_tap(price, now_s, self._tap))
        nearest_now_s = self._current_ts_ms / 1000.0 if self._current_ts_ms > 0 else None
        result["naked_vpoc_nearest"] = self._naked.get_nearest(price, now_ts_s=nearest_now_s)
