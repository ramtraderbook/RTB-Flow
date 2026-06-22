"""Regression: exit-price source (SL/TP check) must read the just-closed bar's
true OHLC, not the registry's per-tick ohlcv_5m_low/high/close.

Root cause (fixed here): OHLCVActor.on_trade_tick publishes ohlcv_5m_low/high/close
from OHLCVCalculator's IN-PROGRESS bar on every tick. On a boundary-aligned tick
(price lands exactly on the 5m boundary timestamp), that tick is the FIRST tick of
period N+1 — it rolls the calculator to a brand-new bar BEFORE the bar event for
period N is dispatched. At that point ohlcv_5m_low/high/close already hold N+1's
single-tick value, not bar N's true [low, high, close] — collapsing the exit
check's view of bar N's wick range.

This affects two paths with the SAME root cause:
  1. YAMLSignalStrategy.on_bar (live + fresh replay) — fixed by reading
     bar.low/high/close directly from the Bar event instead of the registry keys
     (backend_nautilus/signals/yaml_signal_strategy.py).
  2. BarSnapshotActor.on_bar (cache build) — fixed by overriding the persisted
     snapshot's ohlcv_5m_low/high/close with bar.low/high/close before storing
     (backend_nautilus/backtest/bar_snapshot_actor.py), consumed by
     nautilus_cache_evaluator.py::_feed_snapshot.

This test drives a REAL Nautilus BacktestEngine (mirrors
test_ohlcv_close_source_fix.py harness) with BOTH:
  - non-boundary-aligned ticks (61s spacing) — the common case, must already be
    consistent (sanity check, no regression).
  - boundary-aligned ticks (e.g. 1s spacing over a 300s period, where the 300th
    tick lands exactly at the next period's boundary) — the bug case: probes
    BarSnapshotActor's captured snapshot values directly.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_exit_price_bar_event_fix.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarSpecification, BarType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, BarAggregation, OmsType, PriceType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity

from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
from backend_nautilus.registry.adapter import RegistryAdapter

_FIVE_MIN_MS = 300_000


class _OnBarExitPriceProbe(Actor):
    """Mirrors the strategy's exit-loop read: registered AFTER OHLCVActor,
    reads bar.low/high/close (the fix) AND the raw registry ohlcv_5m_low/high/
    close (the old, buggy source) inside its own on_bar, so the test can
    compare both against ground truth."""

    def __init__(self, registry: RegistryAdapter) -> None:
        super().__init__()
        self._registry = registry
        spec = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
        self._bar_type_5m = BarType(INSTRUMENT_ID, spec)
        self.bar_ohlc: list[tuple[float, float, float]] = []  # (low, high, close) from bar event
        self.registry_ohlc: list[tuple[float | None, float | None, float | None]] = []  # raw ohlcv_5m_*

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type_5m)

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type != self._bar_type_5m:
            return
        self.bar_ohlc.append((float(bar.low), float(bar.high), float(bar.close)))
        self.registry_ohlc.append((
            self._registry.get("ohlcv_5m_low"),
            self._registry.get("ohlcv_5m_high"),
            self._registry.get("ohlcv_5m_close"),
        ))


def _build_5m_bars(ticks: list[TradeTick], instrument, bar_type: BarType) -> list[Bar]:
    """Mirror catalog_helpers.py::bars_from_df exactly: group ticks into period
    buckets (max/min/last semantics) and stamp ts_event at the PERIOD-END
    boundary."""
    buckets: dict[int, list[TradeTick]] = {}
    for tick in ticks:
        ts_ms = tick.ts_event // 1_000_000
        period_start = (ts_ms // _FIVE_MIN_MS) * _FIVE_MIN_MS
        buckets.setdefault(period_start, []).append(tick)

    last_ts_ms = ticks[-1].ts_event // 1_000_000 if ticks else 0
    full_period_starts = [
        ps for ps in buckets if ps + _FIVE_MIN_MS <= last_ts_ms + 1
    ]

    bars = []
    for period_start in sorted(full_period_starts):
        bucket = buckets[period_start]
        ts_ns = (period_start + _FIVE_MIN_MS) * 1_000_000
        opens = float(bucket[0].price)
        closes = float(bucket[-1].price)
        highs = max(float(t.price) for t in bucket)
        lows = min(float(t.price) for t in bucket)
        volume = sum(float(t.size) for t in bucket)
        bars.append(
            Bar(
                bar_type=bar_type,
                open=instrument.make_price(opens),
                high=instrument.make_price(highs),
                low=instrument.make_price(lows),
                close=instrument.make_price(closes),
                volume=instrument.make_qty(volume),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    return bars


def _build_engine(
    n_ticks: int,
    tick_interval_ms: int,
    price_fn,
) -> tuple[BacktestEngine, OHLCVActor, _OnBarExitPriceProbe, BarSnapshotActor]:
    """Build a real BacktestEngine with OHLCVActor + exit-price probe +
    BarSnapshotActor (the cache-build path), fed ticks with a custom price
    function so each bar's wick (high/low) is identifiable and distinct from
    its close."""
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("EXIT-PRICE-FIX-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(10_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)

    registry = RegistryAdapter()
    ohlcv_actor = OHLCVActor(registry=registry, data_dir=Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data"))
    probe = _OnBarExitPriceProbe(registry=registry)
    snapshot_actor = BarSnapshotActor(registry=registry, instrument_id=INSTRUMENT_ID)

    # Registration order matters: OHLCVActor first (mirrors production builders),
    # then the probe / snapshot actor (mirror strategy / cache-build position).
    engine.add_actor(ohlcv_actor)
    engine.add_actor(probe)
    engine.add_actor(snapshot_actor)

    ts_base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC (exact 5m boundary)
    ts_base_ns = ts_base_ms * 1_000_000

    ticks = []
    for i in range(n_ticks):
        price = price_fn(i)
        ts_ns = ts_base_ns + i * tick_interval_ms * 1_000_000
        ticks.append(
            TradeTick(
                instrument_id=INSTRUMENT_ID,
                price=Price.from_str(f"{price:.1f}"),
                size=Quantity.from_str("0.100"),
                aggressor_side=AggressorSide.BUYER,
                trade_id=TradeId(f"T-{i:06d}"),
                ts_event=ts_ns,
                ts_init=ts_ns,
            )
        )
    bars = _build_5m_bars(ticks, instrument, probe._bar_type_5m)
    engine.add_data(ticks, sort=False)
    engine.add_data(bars, sort=False)
    engine.sort_data()
    return engine, ohlcv_actor, probe, snapshot_actor


_TICKS_PER_PERIOD = 300  # 5m / 1s tick interval — must match tick_interval_ms=1_000


def _wick_price_fn(i: int) -> float:
    """Price pattern per 5m period (300 ticks/period at 1s spacing). Within
    each period: tick 0 = open, tick 1 = high (base+50), tick 2 = low
    (base-50), remaining ticks ramp toward a distinct close (base+10) on the
    LAST tick of the period. Makes low != high != close, so a desync onto a
    different bar's single-tick value is detectable (a single point can't
    simultaneously equal a wider [low, high] AND differ from close)."""
    period_idx = i // _TICKS_PER_PERIOD
    pos_in_period = i % _TICKS_PER_PERIOD
    base = 68_000.0 + period_idx * 1_000.0
    last_idx = _TICKS_PER_PERIOD - 1
    if pos_in_period == 0:
        return base  # open
    if pos_in_period == 1:
        return base + 50.0  # high
    if pos_in_period == 2:
        return base - 50.0  # low
    if pos_in_period == last_idx:
        return base + 10.0  # close (last tick of the period)
    return base + 5.0  # filler ticks, inside [low, high], != close


class TestExitPriceBarEventFix:
    def test_non_boundary_aligned_ticks_already_consistent(self) -> None:
        """SANITY: with non-boundary-aligned ticks (61s spacing — no tick ever
        lands exactly on a 5m boundary), the OLD registry-key source
        (ohlcv_5m_low/high/close) and the NEW bar-event source must already
        agree, since the calculator hasn't rolled to N+1 yet when on_bar(N)
        fires. This is the common case (0/N desync expected)."""
        n_ticks = 11  # mirrors test_ohlcv_close_source_fix layout: 2 bar closes
        engine, ohlcv_actor, probe, snapshot_actor = _build_engine(
            n_ticks=n_ticks, tick_interval_ms=61_000, price_fn=lambda i: 68_000.0 + float(i)
        )
        engine.run()
        engine.dispose()

        assert len(probe.bar_ohlc) >= 1, "Expected at least 1 bar close with 61s ticks"

        for i, (bar_vals, reg_vals) in enumerate(zip(probe.bar_ohlc, probe.registry_ohlc)):
            bar_low, bar_high, bar_close = bar_vals
            reg_low, reg_high, reg_close = reg_vals
            assert reg_close is not None, f"bar #{i}: registry ohlcv_5m_close was None"
            assert abs(reg_close - bar_close) < 1e-9, (
                f"bar #{i} (non-boundary-aligned): registry ohlcv_5m_close={reg_close!r} "
                f"!= bar.close={bar_close!r} — unexpected desync in the common case"
            )
            assert abs(reg_low - bar_low) < 1e-9 and abs(reg_high - bar_high) < 1e-9, (
                f"bar #{i} (non-boundary-aligned): registry low/high={reg_low,reg_high} "
                f"!= bar low/high={bar_low,bar_high}"
            )

    def test_boundary_aligned_ticks_registry_desyncs_but_bar_event_is_correct(self) -> None:
        """THE BUG CASE: ticks land exactly on the 5m boundary (1s spacing, 300
        ticks/period — the 300th tick of period 0 IS the first tick of period
        1, landing at ts=300_000ms exactly). This rolls OHLCVCalculator to
        period 1 inside on_trade_tick BEFORE period 0's bar event fires.

        Assert:
          1. The registry's ohlcv_5m_low/high/close at on_bar(0) time do NOT
             match bar 0's true low/high/close (proves the bug exists at the
             registry-key source — this is what the OLD strategy code read).
          2. bar.low/high/close (read directly from the Bar event — the FIX)
             DOES match the true wick values for every bar (proves the fix is
             correct and timing-independent).
        """
        ticks_per_bar = 300
        n_ticks = ticks_per_bar * 2 + 1  # 2 full periods + 1 tick to roll the 2nd
        engine, ohlcv_actor, probe, snapshot_actor = _build_engine(
            n_ticks=n_ticks, tick_interval_ms=1_000, price_fn=_wick_price_fn
        )
        engine.run()
        engine.dispose()

        assert len(probe.bar_ohlc) >= 2, f"Expected >=2 bar closes, got {len(probe.bar_ohlc)}"

        # Compute ground truth directly from the price function per period.
        def _ground_truth(period_idx: int) -> tuple[float, float, float]:
            base = 68_000.0 + period_idx * 1_000.0
            # offsets = [open, high, low, mid, close] -> low=base-50, high=base+50, close=base+10
            return (base - 50.0, base + 50.0, base + 10.0)

        registry_desync_found = False
        for i, (bar_vals, reg_vals) in enumerate(zip(probe.bar_ohlc, probe.registry_ohlc)):
            bar_low, bar_high, bar_close = bar_vals
            reg_low, reg_high, reg_close = reg_vals
            true_low, true_high, true_close = _ground_truth(i)

            # FIX assertion: bar event values are ALWAYS correct.
            assert abs(bar_low - true_low) < 1e-6, (
                f"bar #{i}: bar.low={bar_low!r} != true_low={true_low!r} — "
                "the fix's source (bar event) is wrong"
            )
            assert abs(bar_high - true_high) < 1e-6, (
                f"bar #{i}: bar.high={bar_high!r} != true_high={true_high!r} — "
                "the fix's source (bar event) is wrong"
            )
            assert abs(bar_close - true_close) < 1e-6, (
                f"bar #{i}: bar.close={bar_close!r} != true_close={true_close!r} — "
                "the fix's source (bar event) is wrong"
            )

            # BUG documentation: the raw registry keys desync on boundary-aligned
            # ticks. We don't hard-require desync on every bar (only the ticks
            # that exactly hit the boundary trigger it), but we expect it on at
            # least one bar in this boundary-aligned feed, and we flag it.
            if reg_close is not None and abs(reg_close - true_close) > 1e-6:
                registry_desync_found = True
            if reg_low is not None and abs(reg_low - true_low) > 1e-6:
                registry_desync_found = True
            if reg_high is not None and abs(reg_high - true_high) > 1e-6:
                registry_desync_found = True

        assert registry_desync_found, (
            "Expected at least one bar where the raw registry ohlcv_5m_low/high/"
            "close desyncs from the true bar OHLC on boundary-aligned ticks — "
            "if this assertion fails, the synthetic feed did not reproduce the "
            "bug scenario (check tick_interval_ms / period alignment)"
        )

    def test_bar_snapshot_actor_persists_corrected_ohlc_on_boundary_aligned_ticks(self) -> None:
        """Cache-build path: BarSnapshotActor.on_bar must override the
        persisted snapshot's ohlcv_5m_low/high/close with bar.low/high/close —
        NOT the raw (potentially desynced) registry values — on the SAME
        boundary-aligned feed that desyncs the live registry above."""
        ticks_per_bar = 300
        n_ticks = ticks_per_bar * 2 + 1
        engine, ohlcv_actor, probe, snapshot_actor = _build_engine(
            n_ticks=n_ticks, tick_interval_ms=1_000, price_fn=_wick_price_fn
        )
        engine.run()
        engine.dispose()

        assert len(snapshot_actor.snapshots) >= 2

        def _ground_truth(period_idx: int) -> tuple[float, float, float]:
            base = 68_000.0 + period_idx * 1_000.0
            return (base - 50.0, base + 50.0, base + 10.0)

        for i, snap in enumerate(snapshot_actor.snapshots):
            true_low, true_high, true_close = _ground_truth(i)
            values = snap["values"]
            assert abs(values["ohlcv_5m_low"] - true_low) < 1e-6, (
                f"snapshot #{i}: cached ohlcv_5m_low={values['ohlcv_5m_low']!r} "
                f"!= true_low={true_low!r} — cache-build path did not apply the fix"
            )
            assert abs(values["ohlcv_5m_high"] - true_high) < 1e-6, (
                f"snapshot #{i}: cached ohlcv_5m_high={values['ohlcv_5m_high']!r} "
                f"!= true_high={true_high!r} — cache-build path did not apply the fix"
            )
            assert abs(values["ohlcv_5m_close"] - true_close) < 1e-6, (
                f"snapshot #{i}: cached ohlcv_5m_close={values['ohlcv_5m_close']!r} "
                f"!= true_close={true_close!r} — cache-build path did not apply the fix"
            )
