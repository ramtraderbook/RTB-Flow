"""NetPositionsActor — NautilusTrader Actor for NetPositionsCalculator.

Thin glue between NautilusTrader and NetPositionsCalculator. Follows the
liq-backtest-seeding actor-seam pattern (`LiquidationActor`,
`backend_nautilus/indicators/orderflow/liquidations_actor.py`): recorded
top-trader position-ratio rows are LOADED once, passively, in `__init__`
(LOAD is not FEED), then drained incrementally into the calculator via a
monotonic sim-time cursor (`_drain_up_to()`) called at the top of
`on_trade_tick` — no bulk-seed lookahead.

`NetPositionsCalculator.feed()` is a streaming append-to-deque calculator
(builds `_history_short`/`_history_week` rolling history per row) —
structurally identical to `LiquidationCalculator.add_liquidation()`. This is
why the actor mirrors `LiquidationActor`'s cursor pattern rather than
`OITrackerActor`/`OILookup`'s point-value lookup pattern (OI does not build
rolling history the same way).

Price injection (documented approximation): the topLongShortPositionRatio
endpoint has NO price field, but `NetPositionsCalculator.feed()` needs one
for `net_divergence`. This actor tracks `self._current_price` at the top of
`on_trade_tick` (current sim-tick price) and injects it into each drained
event before `feed()`. This mirrors the OI precedent
(`oi_tracker_actor.py:244` `update_price`, `:290`/`:335` price snapshot at
publish time) — using the current sim-tick price is a no-lookahead
approximation, matching how live polling attaches "now" price to a "now"
ratio sample.

Data contract:
  - When no net-position Parquet is available for the backtest range (no
    `data/{symbol}/net_positions/*.parquet`), all net_* keys publish None
    via get_none_snapshot().
  - When recorded topLongShortPositionRatio rows exist, they are drained
    in timestamp order via `_drain_up_to(sim_ts_ms)`, exactly once per row,
    never re-processed, never skipped, never bulk-fed at t=0.

Sim-time compliance:
  - All timestamps come from tick.ts_event / bar.ts_event (sim-time in
    backtest, wall-clock in live).
  - Zero wall-clock calls in actor logic (no direct time/datetime module
    access for anything that affects published values).

Publish cadence:
  - get_all_indicators() called from on_trade_tick (throttled at 500ms
    sim-time).
  - Defensive publish also on 1h bar close.

Subscriptions:
  - TradeTick: for throttled get_all_indicators
  - BarType 1h: for period-based publication

Published keys (8 flat):
  net_ls_ratio, net_long_pct, net_short_pct, net_trend_1h, net_trend_4h,
  net_percentile_7d, net_divergence, timestamp
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.indicators.general.net_positions import NetPositionsCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# Publish throttle in sim-time ms
_NET_PUBLISH_THROTTLE_MS: int = 500

# Bar-close TFs for period publication
_BAR_TFS = ("1h",)

_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "1h": (1, BarAggregation.HOUR),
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
# NetPositionsActor
# ---------------------------------------------------------------------------


class NetPositionsActor(Actor):
    """Thin glue between NautilusTrader and NetPositionsCalculator.

    Inherits directly from Actor (NOT BaseAccumulatorActor) — no warmup
    seeding from klines. Tick-driven publish with 500ms sim-time throttle.

    Absent-data contract:
      - When no recorded net-position Parquet exists for the symbol, the
        actor publishes None for all 8 net_* keys.
      - When recorded rows exist, they are loaded passively in __init__ and
        drained incrementally by sim-time via `_drain_up_to()` — called from
        `on_trade_tick` before every publish. `seed_events()` remains for
        unit tests / live injection only; it is NOT the production backtest
        feed path (see `_drain_up_to`, `inject_net_live`).

    Sim-time compliance:
      - All timestamps from tick.ts_event (sim-time in backtest).
      - No wall-clock calls in actor logic.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        symbol: str = "btcusdt",
        replay_start_ms: int | None = None,
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._symbol = symbol
        self._replay_start_ms = replay_start_ms

        self._calc = NetPositionsCalculator()
        self._has_data: bool = False
        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)
        self._bar_types: dict[str, BarType] = {}

        # Throttle state — last sim-time ms when we published to registry
        self._last_publish_ts_ms: int = -_NET_PUBLISH_THROTTLE_MS

        # Current sim-tick price — the endpoint has no price field, so the
        # calculator's divergence calc is fed the current sim-tick price at
        # drain time (approximation, documented in module docstring above).
        self._current_price: float = 0.0

        # ------------------------------------------------------------
        # Passive load — LOAD is not FEED (mirrors LiquidationActor,
        # liquidations_actor.py). Reads the full recorded net-position set
        # into a globally-sorted list ONCE, here in __init__, so this works
        # in BOTH build paths regardless of whether on_start() runs (the
        # manual build_registry_and_actors path never calls on_start).
        # Nothing is fed into the calculator here — self._events is a
        # passive queue; `_drain_up_to()` (called from on_trade_tick) is the
        # only path that ever reaches `self._calc.feed()` in production.
        # ------------------------------------------------------------
        self._events: list[dict[str, Any]] = []
        self._next_idx: int = 0
        self._load_recorded_events()

    def _load_recorded_events(self) -> None:
        """Load the recorded topLongShortPositionRatio set once, passively.

        Globs `data/{symbol}/net_positions/*.parquet`, takes the min/max
        available date, and loads the globally-sorted event list via
        `DataLoader.load_net_positions()` (same sort/concat path used by the
        rest of the backtest data layer). If no parquet files exist,
        `self._events` stays empty and all net_* keys publish None
        (unchanged absent-data contract). Loading does NOT feed the
        calculator — see `_drain_up_to()`.

        Pre-replay-window filtering (no-lookahead, mirrors the liq_
        CRITICAL fix): recorded net-position Parquet covers the FULL
        available history, not just the backtest window. Without filtering,
        `_drain_up_to()` would dump the entire pre-window backlog into the
        calculator's rolling deques at the first tick — a false-warm state
        that live never sees (live starts cold, with empty history at
        session start). Dropping rows with `timestamp < replay_start_ms`
        makes backtest match live's cold start. A row with
        `timestamp == replay_start_ms` is kept (inclusive boundary). When
        `replay_start_ms` is None (fixture-gen path only), keep all events
        (current behavior).
        """
        net_dir = self._data_dir / self._symbol.lower() / "net_positions"
        if not net_dir.is_dir():
            return

        dates = sorted(p.stem for p in net_dir.glob("*.parquet"))
        if not dates:
            return

        loader = DataLoader(str(self._data_dir))
        df = loader.load_net_positions(dates[0], dates[-1], self._symbol)
        if df is None or df.empty:
            return

        # Pin `timestamp` to int64 ms explicitly — `pd.read_parquet` dtype
        # is normally int64 already, but coercing defensively here keeps the
        # `>= replay_start_ms` comparison below dtype-stable (int64 vs
        # python int) regardless of how the Parquet was produced upstream
        # (mirrors the same coercion in LiquidationActor._load_recorded_events).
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

        # Publish None immediately when no data is loaded — absent-data contract
        if not self._has_data:
            # D1 (cribado-r2-sibling-paths): one-shot INFO — on_start() runs
            # exactly once per build/session (never per-bar spam). Lets an
            # operator SEE why every net_* key degrades to None instead of
            # silently wondering.
            logger.info(
                "NetPositionsActor: no net long/short reference table "
                "loaded — all net_* keys will degrade to None for this run."
            )
            self._publish_none()

    # ------------------------------------------------------------------
    # Data seeding
    # ------------------------------------------------------------------

    def seed_events(self, events: list[dict[str, Any]]) -> None:
        """Bulk-seed net-position events — UNIT TESTS ONLY, NOT the production feed path.

        This bypasses the sim-time cursor and feeds every event immediately,
        which is a lookahead violation if used during a real backtest replay
        (see `_drain_up_to()` for the actual as-of production feed). Kept for
        test convenience and standalone-parity assertions only.

        Args:
            events: List of topLongShortPositionRatio dicts with keys:
                    timestamp (ms), longAccount, shortAccount,
                    longShortRatio, price.
        """
        if not events:
            self._has_data = False
            self._publish_none()
            return

        for ev in events:
            self._calc.feed(ev)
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
        self._current_price = float(tick.price)

        # Drain every recorded event whose timestamp has been reached BEFORE
        # any throttle/publish decision — this is the as-of, no-lookahead
        # feed. Must run every tick regardless of throttle state so events
        # aren't delayed past their sim-time.
        self._drain_up_to(sim_ts_ms)

        if not self._has_data:
            # No net-position data — None values already published, nothing to update
            return

        # Throttled publish at 500ms sim-time
        if sim_ts_ms - self._last_publish_ts_ms >= _NET_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms = sim_ts_ms
            indicators = self._calc.get_all_indicators()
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

        PRICE-INJECTION: the endpoint has no price field, so each drained
        event is enriched with `price=self._current_price` (the current
        sim-tick price at drain time) before being fed to the calculator.
        This is a documented approximation, not a lookahead — the price is
        always the price known as-of the current sim-time.
        """
        while (
            self._next_idx < len(self._events)
            and self._events[self._next_idx]["timestamp"] <= sim_ts_ms
        ):
            ev = dict(self._events[self._next_idx])
            ev["price"] = self._current_price
            self._calc.feed(ev)
            self._has_data = True
            self._next_idx += 1

    # ------------------------------------------------------------------
    # Bar handler — publish on 1h bar close
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Defensive drain — belt-and-suspenders so a row landing exactly on
        # a bar boundary is not stalled between ticks. No-op if
        # on_trade_tick already drained up to this sim-time (the common
        # case).
        sim_ts_ms = bar.ts_event // 1_000_000
        self._drain_up_to(sim_ts_ms)

        if not self._has_data:
            return

        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)
        self._last_publish_ts_ms = sim_ts_ms

    # ------------------------------------------------------------------
    # Live net-position injection (REST polling — live trading path)
    # ------------------------------------------------------------------

    def inject_net_live(self, ev: dict[str, Any]) -> None:
        """Inject a single topLongShortPositionRatio event in live mode.

        Called externally from a live REST-polling task. No lookahead risk
        by construction — live events only ever arrive at or after
        wall-clock "now", mirroring `inject_liquidation_live`
        (liquidations_actor.py:308) and `inject_oi_live`
        (oi_tracker_actor.py:312).

        Args:
            ev: topLongShortPositionRatio dict with keys: timestamp (ms),
                longAccount, shortAccount, longShortRatio, price.
        """
        self._calc.feed(ev)
        self._has_data = True

        indicators = self._calc.get_all_indicators()
        for key, val in indicators.items():
            self._registry.set(key, val)

    # ------------------------------------------------------------------
    # Public API for external callers (tests, engine runner)
    # ------------------------------------------------------------------

    def _publish_none(self) -> None:
        """Publish None for all net_* keys — absent-data contract."""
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
