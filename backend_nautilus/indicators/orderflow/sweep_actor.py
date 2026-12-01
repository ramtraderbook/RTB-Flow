"""SweepActor — NautilusTrader Actor for SweepDetector (wall-clock patched, fidelity critical).

Wall-clock discipline (2 wall-clock leaks):
- L-1 sweep:298 (CRITICAL): get_all_indicators() has `time.time() * 1000` fallback.
  Fixed: Actor calls get_all_indicators(now_ts_ms=tick.ts_event//1_000_000) from on_trade_tick.
- L-2 sweep:214: snapshot_window() has `time.time()` fallback.
  Fixed: Actor calls snapshot_window(now_ts_s=bar.ts_event/1e9) from on_bar.

Publish cadence (R-4, I-3):
- add_trade() called every tick (detection now runs on EVERY trade — the
  25ms internal analyze-gate was removed, see fix/sweep-analyze-every-trade;
  it was dropping ~21% of real sweeps that formed+dissolved between samples).
- get_all_indicators() called from on_trade_tick throttled at SWEEP_PUBLISH_THROTTLE_MS=250ms.
  This mirrors master module.py TRADE_PUBLISH_THROTTLE_S=0.25 gating _update_realtime_indicators.
  Old-path harness in test_sweep_parity MUST replicate this same 250ms gate (R-4).
- snapshot_window() called from on_bar for 5m/15m/1h closes (with sim-time).

30s decay (I-7):
- sweep_detected=True only if (now_ms - last_sweep_ts) < SWEEP_ACTIVE_WINDOW_MS=30_000.
- Boundary is exclusive: elapsed >= 30_000 → False.

Subscriptions:
- TradeTick: for add_trade + throttled get_all_indicators
- BarType 5m, 15m, 1h: for snapshot_window + publish (1D/4h NOT subscribed — no snap history)

Published keys (35 flat):
- sweep_detected, sweep_direction, sweep_volume, sweep_price_range
- sweep_levels, sweep_score, sweep_intensity
- sweep_recent_list
- sweep_count_5m, sweep_buy_5m, sweep_sell_5m, sweep_dominant_5m
- sweep_count_15m, sweep_buy_15m, sweep_sell_15m, sweep_dominant_15m
- sweep_count_1h, sweep_buy_1h, sweep_sell_1h, sweep_dominant_1h
- sweep_percentile_5m, sweep_percentile_15m, sweep_percentile_1h
  (each percentile is a dict: count_pct, score_pct, intensity, bars_history)
- sweep_follow_through_5m, sweep_follow_through_15m, sweep_follow_through_1h
  (ADR-0013: lagging follow-through, float | None, resolved via
  on_bar_close_ft() called from on_bar BEFORE get_all_indicators()/publish)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId

from backend_nautilus.indicators.orderflow.sweep import SWEEP_DEBOUNCE_MS, SWEEP_WINDOW_MS, SweepDetector
from backend_nautilus.native.sweep_native import load_native
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# Pinned native helpers. The digest lives in this Cribado-hashed file, so a
# different binary always yields a new cache identity. No Python fallback.
SWEEP_NATIVE_SHA256 = "cde3b7d85fc4ced476128cb17b6a05da54aaa72ea639a087e6b0409139f67774"
_native = load_native(SWEEP_NATIVE_SHA256)
_SWEEP_WINDOWS = {"5m": "_window_5m", "15m": "_window_15m", "1h": "_window_1h"}


class NativeSweepDetector(SweepDetector):
    """SweepDetector with the 100 ms window analysis and stats in Rust.

    Detection state, debounce, snapshots, follow-through and checkpoint
    pickling stay in the Python parent (the parity oracle).
    """

    def add_trade(self, trade: dict) -> dict | None:
        # Parent logic, but the native analysis reads the deque directly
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
        if sweep is NotImplemented:  # irregular row: the Python oracle decides
            sweep = super()._analyze_window(list(self._window100), ts_ms)
        if sweep:
            if ts_ms - self._last_sweep_ts >= SWEEP_DEBOUNCE_MS:
                self._register_sweep(sweep, ts_ms)
                return sweep
            return None
        return None

    def _analyze_window(self, window: list, ts_ms: float) -> dict | None:
        out = _native.analyze_window(window, ts_ms)
        return super()._analyze_window(list(window), ts_ms) if out is NotImplemented else out

    def _get_window_stats(self, window_attr: str, now_ms: float, seconds: int) -> dict:
        return _native.window_stats(getattr(self, window_attr))

    def _get_percentile_stats(self, window: str) -> dict:
        out = _native.percentile_stats(self._snap_history[window], getattr(self, _SWEEP_WINDOWS[window]))
        return super()._get_percentile_stats(window) if out is NotImplemented else out

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Matching master module.py TRADE_PUBLISH_THROTTLE_S = 0.25
SWEEP_PUBLISH_THROTTLE_MS: int = 250

# Snapshot TFs — must match SWEEP_SNAPSHOT_HISTORY keys in sweep.py
_SNAPSHOT_TFS = ("5m", "15m", "1h")

_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
}


def _make_bar_type_agg(instrument_id: InstrumentId, tf: str) -> BarType:
    step, agg = _BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    return BarType(instrument_id, spec)


def _bar_type_to_tf(bar_type: BarType) -> str | None:
    spec = bar_type.spec
    for tf, (step, agg) in _BAR_SPEC.items():
        if spec.step == step and spec.aggregation == agg:
            return tf
    return None


# ---------------------------------------------------------------------------
# SweepSnapshot
# ---------------------------------------------------------------------------

class SweepSnapshot(NautilusData):
    """Snapshot of SweepDetector state at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        ts_event: int,
        ts_init: int,
        indicators: dict,
        tf: str,
    ) -> "SweepSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.indicators = indicators
        instance.tf = tf
        return instance

    def __repr__(self) -> str:
        return f"SweepSnapshot(tf={self.tf}, ts_event={self.ts_event})"


# ---------------------------------------------------------------------------
# SweepActor
# ---------------------------------------------------------------------------

class SweepActor(Actor):
    """Thin glue between NautilusTrader and SweepDetector.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup,
    no daily reset. Tick-driven publish with 250ms sim-time throttle.

    Wall-clock discipline (FR-SW-1):
    - get_all_indicators(): always called with now_ts_ms=tick.ts_event//1_000_000.
      Fixes sweep:298 (time.time()*1000 fallback — dead code).
    - snapshot_window(): always called with now_ts_s=bar.ts_event/1e9.
      Fixes sweep:214 (time.time() fallback — dead code).
    - Both monkeypatched to raise in tests.

    Publish cadence (R-4):
    - add_trade() runs every tick (no throttle on detection).
    - get_all_indicators() + registry.set() only when:
        now_ts_ms - _last_publish_ts_ms >= SWEEP_PUBLISH_THROTTLE_MS (250ms)
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)

        self._calc = NativeSweepDetector()
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -SWEEP_PUBLISH_THROTTLE_MS  # allow first publish immediately

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _SNAPSHOT_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        self.subscribe_trade_ticks(self._instrument_id)

        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Sim-time injection (FR-SW-1)
        sim_ts_ms = tick.ts_event // 1_000_000   # ms — for add_trade timestamp + throttle gate

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
            "timestamp": sim_ts_ms,   # sim-time ms (NOT wall-clock) — used by sweep detection window
        }

        # Detection runs on every tick (no internal analyze-gate anymore)
        self._calc.add_trade(trade_dict)

        # Throttled publish at 250ms sim-time (mirrors master TRADE_PUBLISH_THROTTLE_S=0.25)
        if sim_ts_ms - self._last_publish_ts_ms >= SWEEP_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            # Pass sim-time ms to fix sweep:298 (time.time()*1000 fallback → dead code)
            all_ind = self._calc.get_all_indicators(now_ts_ms=sim_ts_ms)
            for key, val in all_ind.items():
                self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Sim-time injection for snapshot_window — fixes sweep:214 (time.time() fallback → dead code)
        sim_ts_s = bar.ts_event / 1e9

        # Snapshot window for percentile history at bar close
        self._calc.snapshot_window(tf, now_ts_s=sim_ts_s)

        # Follow-through resolve-then-enroll (ADR-0013 §2) — MUST run before
        # get_all_indicators()/publish below, so the value published for THIS
        # bar close reflects any pending sweep that just resolved (origin bar
        # <= this bar - K), never the sweep captured as candidate on this bar.
        self._calc.on_bar_close_ft(tf, float(bar.close), sim_ts_s)

        # Publish final state at bar close (sim-time ms at bar close)
        sim_ts_ms = bar.ts_event // 1_000_000
        all_ind = self._calc.get_all_indicators(now_ts_ms=sim_ts_ms)
        for key, val in all_ind.items():
            self._registry.set(key, val)

        # Also update last publish time to bar close to avoid immediate re-publish after bar
        self._last_publish_ts_ms = sim_ts_ms

        snapshot = SweepSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            indicators=all_ind,
            tf=tf,
        )

        data_type = DataType(SweepSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)
