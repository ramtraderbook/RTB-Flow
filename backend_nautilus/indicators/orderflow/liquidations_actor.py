"""LiquidationActor — NautilusTrader Actor for LiquidationCalculator.

Thin glue between NautilusTrader and LiquidationCalculator. Follows the
actor-seam pattern established by SweepActor and other orderflow actors.

Data contract:
  - When no liquidation data is available for the backtest range (no Parquet
    under data/{symbol}/liquidations/), all liq_* keys publish None via
    get_none_snapshot().
  - When recorded forceOrder events exist, they are loaded ONCE in __init__
    as a globally-sorted, passive list (mirrors OITrackerActor/OILookup —
    LOAD is not FEED) and drained incrementally into the calculator via
    `_drain_up_to(sim_ts_ms)`, called at the top of `on_trade_tick` BEFORE
    every event whose `timestamp <= sim_ts_ms` reaches the calculator — no
    lookahead, no bulk seed at t=0.

Sim-time compliance:
  - All timestamps come from tick.ts_event (sim-time in backtest, wall-clock in live).
  - No wall-clock calls (time.time(), datetime.now(), time.monotonic()) in actor logic.
  - MissingSimTimeError guard is handled within the calculator (fail-loud).

Publish cadence:
  - get_all_indicators() called from on_trade_tick (throttled at 250ms sim-time).
  - close_period() called from on_bar for 5m/15m/1h closes.

Subscriptions:
  - TradeTick: for throttled get_all_indicators
  - BarType 5m, 15m, 1h: for period close + publish

Published keys (145 flat):
  Cascade (4): liq_cascade_active, liq_cascade_direction, liq_cascade_volume, liq_cascade_count
  Recent (1):  liq_recent_list
  Per-TF (28 × 5 TFs = 140): liq_long_volume_{tf}, liq_short_volume_{tf}, ...
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.indicators.orderflow.liquidations import LiquidationCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Publish throttle in sim-time ms (mirrors master TRADE_PUBLISH_THROTTLE_S=0.25)
_LIQ_PUBLISH_THROTTLE_MS: int = 250

# Bar-close TFs for period closure (OF2-A-001: was missing 4h/1D — mirrors
# aggtrade_extras_actor.py's full 5-TF set)
_BAR_TFS = ("5m", "15m", "1h", "4h", "1D")

_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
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
# LiquidationActor
# ---------------------------------------------------------------------------


class LiquidationActor(Actor):
    """Thin glue between NautilusTrader and LiquidationCalculator.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup
    seeding from klines. Tick-driven publish with 250ms sim-time throttle.

    Absent-data contract:
      - When no recorded liquidation Parquet exists for the symbol, the
        actor publishes None for all 145 liq_* keys.
      - When recorded events exist, they are loaded passively in __init__
        and drained incrementally by sim-time via `_drain_up_to()` — called
        from `on_trade_tick` before every publish. `seed_events()` remains
        for unit tests / live injection only; it is NOT the production
        backtest feed path (see `_drain_up_to`, `inject_liquidation_live`).

    Sim-time compliance:
      - All timestamps from tick.ts_event (sim-time in backtest).
      - No wall-clock calls in actor logic.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        symbol: str = "btcusdt",
        replay_start_ms: int | None = None,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._symbol = symbol
        self._replay_start_ms = replay_start_ms

        self._calc = LiquidationCalculator()
        self._has_data: bool = False
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -_LIQ_PUBLISH_THROTTLE_MS

        # ------------------------------------------------------------
        # Passive load — LOAD is not FEED (mirrors OITrackerActor/OILookup,
        # oi_tracker_actor.py). Reads the full recorded liquidation set into
        # a globally-sorted list ONCE, here in __init__, so this works in
        # BOTH build paths regardless of whether on_start() runs (the manual
        # build_registry_and_actors path never calls on_start). Nothing is
        # fed into the calculator here — self._events is a passive queue;
        # `_drain_up_to()` (called from on_trade_tick) is the only path that
        # ever reaches `self._calc.add_liquidation()` in production.
        # ------------------------------------------------------------
        self._events: list[dict[str, Any]] = []
        self._next_idx: int = 0
        self._load_recorded_events()

    def _load_recorded_events(self) -> None:
        """Load the recorded forceOrder liquidation set once, passively.

        Globs `data/{symbol}/liquidations/*.parquet`, takes the min/max
        available date, and loads the globally-sorted event list via
        `DataLoader.load_liquidations()` (same sort/concat path used by the
        rest of the backtest data layer). If no parquet files exist,
        `self._events` stays empty and all liq_* keys publish None
        (unchanged absent-data contract). Loading does NOT feed the
        calculator — see `_drain_up_to()`.

        Pre-replay-window filtering (fidelity fix): recorded liquidation
        Parquet covers the FULL available history, not just the backtest
        window. Without filtering, `_drain_up_to()` would dump the entire
        pre-window backlog into the calculator's period counters at the
        first tick (period counters are only reset on `close_period`, not
        window-pruned) — a false signal at the opening bar(s) that live
        never sees (live starts cold, with empty liq windows at session
        start). Dropping events with `timestamp < replay_start_ms` makes
        backtest match live's cold start. When `replay_start_ms` is None
        (fixture-gen path only), keep all events (current behavior).
        """
        liq_dir = self._data_dir / self._symbol.lower() / "liquidations"
        if not liq_dir.is_dir():
            return

        dates = sorted(p.stem for p in liq_dir.glob("*.parquet"))
        if not dates:
            return

        loader = DataLoader(str(self._data_dir))
        df = loader.load_liquidations(dates[0], dates[-1], self._symbol)
        if df is None or df.empty:
            return

        # Pin `timestamp` to int64 ms explicitly — `pd.read_parquet` dtype
        # is normally int64 already, but coercing defensively here keeps the
        # `>= replay_start_ms` comparison below dtype-stable (int64 vs
        # python int) regardless of how the Parquet was produced upstream.
        df = df.assign(timestamp=df["timestamp"].astype("int64"))

        events = df.to_dict("records")
        if self._replay_start_ms is not None:
            events = [ev for ev in events if ev["timestamp"] >= self._replay_start_ms]
        self._events = events

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        for tf in _BAR_TFS:
            self._bar_types[tf] = _make_bar_type_agg(self._instrument_id, tf)

        self.subscribe_trade_ticks(self._instrument_id)

        for tf, bar_type in self._bar_types.items():
            self.subscribe_bars(bar_type)

        # Publish None immediately when no data is loaded
        if not self._has_data:
            # D1 (cribado-r2-sibling-paths): one-shot INFO — on_start() runs
            # exactly once per build/session (never per-bar spam). Lets an
            # operator SEE why every liq_* key degrades to None instead of
            # silently wondering.
            logger.info(
                "LiquidationsActor: no forceOrder/liquidation reference data "
                "loaded — all liq_* keys will degrade to None for this run."
            )
            self._publish_none()

    # ------------------------------------------------------------------
    # Data seeding
    # ------------------------------------------------------------------

    def seed_events(self, events: list[dict[str, Any]]) -> None:
        """Bulk-seed liquidation events — UNIT TESTS ONLY, NOT the production feed path.

        This bypasses the sim-time cursor and feeds every event immediately,
        which is a lookahead violation if used during a real backtest replay
        (see `_drain_up_to()` for the actual as-of production feed). Kept for
        test convenience and standalone-parity assertions only.

        Args:
            events: List of forceOrder dicts with keys: timestamp (ms), price,
                    quantity, side (BUY/SELL).
        """
        if not events:
            self._has_data = False
            self._publish_none()
            return

        for ev in events:
            self._calc.add_liquidation(ev)
        self._has_data = True

        # Publish the current state after seeding
        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Sim-time injection — the ONLY time source used here (no wall-clock).
        sim_ts_ms = tick.ts_event // 1_000_000

        # Drain every recorded event whose timestamp has been reached BEFORE
        # any throttle/publish decision — this is the as-of, no-lookahead
        # feed. Must run every tick regardless of throttle state so events
        # aren't delayed past their sim-time.
        self._drain_up_to(sim_ts_ms)

        if not self._has_data:
            # No liquidation data — None values already published, nothing to update
            return

        # Throttled publish at 250ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= _LIQ_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            indicators = self._calc.get_all_indicators(now_ts_s=sim_ts_ms / 1000.0)
            for key, val in indicators.items():
                self._registry.set(key, val)

    def _drain_up_to(self, sim_ts_ms: int) -> None:
        """Feed the calculator every loaded event whose timestamp has been reached.

        Monotonic cursor (`self._next_idx`) over the globally-sorted,
        passively-loaded `self._events` list. Never re-scans from 0, never
        re-processes an already-drained event, never skips an event whose
        timestamp has been reached. This is the ONLY path that feeds
        recorded (non-live-injected) events into the calculator during a
        backtest — no bulk seed at t=0 (see module/class docstrings).
        """
        while (
            self._next_idx < len(self._events)
            and self._events[self._next_idx]["timestamp"] <= sim_ts_ms
        ):
            self._calc.add_liquidation(self._events[self._next_idx])
            self._has_data = True
            self._next_idx += 1

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Defensive drain — belt-and-suspenders so an event landing exactly on
        # a bar boundary can't be mis-bucketed into the wrong period. No-op if
        # on_trade_tick already drained up to this sim-time (the common case).
        sim_ts_ms = bar.ts_event // 1_000_000
        self._drain_up_to(sim_ts_ms)

        if not self._has_data:
            return

        # Close period with bar OHLC data
        kline_data = {
            "open": float(bar.open),
            "close": float(bar.close),
            "vwap": float(bar.close),  # approximate; full OHLC not available from Bar
        }
        self._calc.close_period(tf, kline_data)

        # Publish updated state at bar close using advancing exchange time.
        indicators = self._calc.get_all_indicators(now_ts_s=sim_ts_ms / 1000.0)
        for key, val in indicators.items():
            self._registry.set(key, val)

        self._last_publish_ts_ms = sim_ts_ms

    # ------------------------------------------------------------------
    # Live liquidation injection (WS forceOrder — live trading path)
    # ------------------------------------------------------------------

    def inject_liquidation_live(self, ev: dict[str, Any]) -> None:
        """Inject a single forceOrder liquidation event in live mode.

        Called externally from the live WS forceOrder handler. No lookahead
        risk by construction — live events only ever arrive at or after
        wall-clock "now", mirroring `inject_oi_live` (oi_tracker_actor.py:312).

        Args:
            ev: forceOrder dict with keys: timestamp (ms), price, quantity,
                side (BUY/SELL).
        """
        self._calc.add_liquidation(ev)
        self._has_data = True

        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Public API for external callers (tests, engine runner)
    # ------------------------------------------------------------------

    def _publish_none(self) -> None:
        """Publish None for all liq_* keys — absent-data contract."""
        none_snap = self._calc.get_none_snapshot()
        for key, val in none_snap.items():
            self._registry.set(key, val)

    def _get_current_indicators(self) -> dict[str, Any]:
        """Return current indicator snapshot from calculator.

        When no data is loaded, returns None snapshot.
        """
        if not self._has_data:
            return self._calc.get_none_snapshot()
        return self._calc.get_all_indicators()
