"""Regression: OHLCVActor.on_bar publishes ohlcv_close BEFORE the strategy reads it.

Root cause (fixed here): OHLCVActor never wrote `ohlcv_close` in `on_bar`. It only
republished it one tick later, inside `on_trade_tick`, by detecting history growth.
Since `on_bar` for ALL registered actors fires before `on_trade_tick` for the SAME
tick (and OHLCVActor is registered before YAMLSignalStrategy in every production
builder — engine_runner.py, nautilus_cache.py, cache_verify.py,
run_live_nautilus.py), the strategy's `on_bar` read the PREVIOUS bar's close
(one 5m bar stale) for both entry and exit price.

IMPORTANT — production bar feed is EXTERNAL, not internally aggregated:
`_make_bar_type` (base_accumulator_actor.py) builds plain `BarType(instrument_id,
spec)` with the default `AggregationSource.EXTERNAL`. Nautilus does NOT
synthesize these bars from ticks inside BacktestEngine — they are pre-built and
fed via a SEPARATE `engine.add_data(bars)` call (see
`backend_nautilus/data/catalog_helpers.py::bars_from_df` and
`scripts/run_backtest_nautilus.py` lines ~1454-1456). `bars_from_df` stamps each
bar's `ts_event` as the PERIOD-END boundary (`(period_start + dur_ms) * 1e6`),
which is later than every tick belonging to that period (the last in-period tick
is strictly < the boundary) and at/before the first tick of the next period.
`engine.sort_data()` then sorts all events (ticks + bars) by `ts_event`, so in
the real engine `on_bar` for period N is dispatched strictly AFTER every
`on_trade_tick` for period N has already fired — confirming the fix's premise
empirically, not just by docstring citation (see test_actor_order_c1.py).

This test drives a REAL Nautilus BacktestEngine (not the synthetic
PeriodBoundaryTracker harness in engine_runner.run_replay_loop), feeding BOTH
ticks and pre-built EXTERNAL bars exactly like production (`bars_from_df` +
`engine.add_data(ticks)` + `engine.add_data(bars)` + `engine.sort_data()`). A
probe actor registered AFTER OHLCVActor (mirroring the strategy's position)
reads `ohlcv_close` inside its own `on_bar` and the test asserts it equals the
just-closed bar's true close — not the previous bar's.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_ohlcv_close_source_fix.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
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

from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
from backend_nautilus.registry.adapter import RegistryAdapter

_FIVE_MIN_MS = 300_000


class _OnBarPriceProbe(Actor):
    """Mirrors the strategy's position in the actor list: registered AFTER
    OHLCVActor, reads ohlcv_close from the registry inside its own on_bar."""

    def __init__(self, registry: RegistryAdapter) -> None:
        super().__init__()
        self._registry = registry
        spec = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
        self._bar_type_5m = BarType(INSTRUMENT_ID, spec)
        self.observed_ohlcv_close_at_bar_close: list[float | None] = []
        self.observed_bar_close_price: list[float] = []

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type_5m)

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type != self._bar_type_5m:
            return
        self.observed_ohlcv_close_at_bar_close.append(self._registry.get("ohlcv_close"))
        self.observed_bar_close_price.append(float(bar.close))


def _build_5m_bars(ticks: list[TradeTick], instrument, bar_type: BarType) -> list[Bar]:
    """Mirror backend_nautilus/data/catalog_helpers.py::bars_from_df exactly:
    group ticks into period buckets and stamp ts_event at the PERIOD-END
    boundary — this is what makes on_bar sort strictly after every in-period
    on_trade_tick once engine.sort_data() runs."""
    buckets: dict[int, list[TradeTick]] = {}
    for tick in ticks:
        ts_ms = tick.ts_event // 1_000_000
        period_start = (ts_ms // _FIVE_MIN_MS) * _FIVE_MIN_MS
        buckets.setdefault(period_start, []).append(tick)

    # Drop the trailing bucket if it's not a FULL period (i.e. the last tick's
    # ts is before that bucket's own period-end boundary) — a real catalog day
    # only emits a bar for a period once it has fully elapsed; partial trailing
    # data without a next-period tick is not bar-closed yet in production.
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


def _build_engine(n_ticks: int, tick_interval_ms: int = 1_000) -> tuple[BacktestEngine, OHLCVActor, _OnBarPriceProbe, list[float]]:
    """Build a real BacktestEngine with OHLCVActor + price probe, fed enough
    ticks (+ matching EXTERNAL 5m bars, exactly like production) to cross
    multiple 5m boundaries with a deterministic price ramp."""
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("OHLCV-SRC-FIX-001"),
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
    ohlcv_actor = OHLCVActor(registry=registry, data_dir=Path(str(Path(__file__).resolve().parents[2] / "data")))
    probe = _OnBarPriceProbe(registry=registry)

    # Registration order matters: OHLCVActor MUST be added before the probe
    # (mirrors strategy position) for Nautilus to dispatch on_bar in that order.
    engine.add_actor(ohlcv_actor)
    engine.add_actor(probe)

    # 5m boundary at a clean UTC timestamp. Ticks ramp price by 1.0 each tick so
    # every bar's close is uniquely identifiable.
    ts_base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC (exact 5m boundary)
    ts_base_ns = ts_base_ms * 1_000_000

    prices: list[float] = []
    ticks = []
    for i in range(n_ticks):
        price = 68_000.0 + float(i)
        prices.append(price)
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
    return engine, ohlcv_actor, probe, prices


class TestOHLCVCloseSourceFix:
    def test_ohlcv_close_matches_just_closed_bar_not_previous_bar(self) -> None:
        """At each 5m bar close, ohlcv_close (read inside on_bar by a downstream
        actor registered after OHLCVActor) must equal the price of the LAST
        tick before the boundary crossing — the just-closed bar's true close —
        NOT the previous bar's close.

        300_000 ms per 5m bar / 1_000 ms per tick = 300 ticks per bar.
        Feed 3 full bars + a few extra ticks into the 4th to force 3 closes.
        """
        # Feed 3 full 5m periods PLUS one extra tick into a 4th period.
        # OHLCVCalculator only rolls a closed bar into `_history` lazily, on
        # the FIRST TICK of the FOLLOWING period (see ohlcv.py update()) — so
        # without at least one tick past the 3rd boundary, bar 3 would never
        # be pushed into history and on_period_close("5m") would legitimately
        # still return bar 2 (this is a real production behavior: any replay
        # window always has a next tick rolling the bar, so this extra tick
        # makes the synthetic feed match a real continuous backtest instead
        # of an artificial "data ends exactly on a boundary" edge case).
        # The 4th-period bar itself is dropped (see _build_engine: tail-end
        # partial-bucket bars are excluded) so it does not interfere.
        ticks_per_bar = 300  # 5m / 1s tick interval
        n_ticks = ticks_per_bar * 3 + 1
        engine, ohlcv_actor, probe, prices = _build_engine(n_ticks=n_ticks, tick_interval_ms=1_000)

        engine.run()
        engine.dispose()

        assert len(probe.observed_ohlcv_close_at_bar_close) >= 2, (
            f"Expected at least 2 bar closes, got "
            f"{len(probe.observed_ohlcv_close_at_bar_close)}"
        )

        # Each bar's own `bar.close` (captured by the probe at on_bar time,
        # from the EXTERNAL Bar object Nautilus just dispatched) IS the
        # just-closed price by definition. ohlcv_close, read from the
        # registry inside that SAME on_bar callback, must match it exactly —
        # any mismatch means OHLCVActor.on_bar did not publish in time
        # (one-bar-lag regression) or published the wrong bar's close.
        for i, (observed, bar_close) in enumerate(
            zip(probe.observed_ohlcv_close_at_bar_close, probe.observed_bar_close_price)
        ):
            assert observed is not None, (
                f"bar close #{i}: ohlcv_close was None inside on_bar — "
                "OHLCVActor.on_bar did not publish it before the downstream "
                "actor's on_bar fired"
            )
            assert abs(float(observed) - float(bar_close)) < 1e-9, (
                f"bar close #{i}: ohlcv_close={observed!r} at on_bar time, "
                f"expected {bar_close!r} (the just-closed bar's true close) — "
                f"got a STALE value (one-bar-lag regression)"
            )

    def test_ohlcv_close_matches_ohlcv_5m_close_as_of_the_closing_tick(self) -> None:
        """ohlcv_close (published in on_bar from the just-closed bar) must equal
        the ohlcv_5m_close value that was true AS OF the closing tick — i.e. the
        ground-truth tick-published close right before the boundary-crossing
        tick rolled ohlcv_5m_close forward onto the NEW bar. This proves the two
        keys describe the SAME just-closed bar and are not out of sync (no need
        for nautilus_cache_evaluator.py's old preference-flip workaround).

        Note: by the time on_bar fires for bar N, ohlcv_5m_close in the registry
        has ALREADY advanced to bar N+1 (it is tick-published, and the boundary
        tick that triggers bar N's on_bar dispatch also already started bar
        N+1's accumulation in OHLCVCalculator). So we capture ohlcv_5m_close
        from inside on_trade_tick, right after the LAST tick of each closing
        period — that is the correct apples-to-apples ground truth for bar N.
        """
        ticks_per_bar = 300
        n_ticks = ticks_per_bar * 2 + 1
        engine, ohlcv_actor, probe, prices = _build_engine(n_ticks=n_ticks, tick_interval_ms=1_000)

        registry = ohlcv_actor._registry
        ground_truth_5m_close_per_bar: list[float] = []
        orig_tick = ohlcv_actor.on_trade_tick
        prev_period_start: dict[str, int | None] = {"5m": None}

        def _spy_on_trade_tick(tick):
            orig_tick(tick)
            hist = ohlcv_actor._ohlcv_calc._history.get("5m")
            current_len = len(hist) if hist is not None else 0
            if current_len > len(ground_truth_5m_close_per_bar):
                # History just grew — the PREVIOUS tick's ohlcv_5m_close
                # (captured before this tick rolled the bar) is the
                # just-closed bar's true close. We can recover it because
                # OHLCVCalculator._bars["5m"] now holds the NEW bar, but the
                # just-appended history entry has the value we need directly.
                ground_truth_5m_close_per_bar.append(hist[-1]["close"])

        ohlcv_actor.on_trade_tick = _spy_on_trade_tick

        engine.run()
        engine.dispose()

        assert len(probe.observed_ohlcv_close_at_bar_close) >= 1
        assert len(ground_truth_5m_close_per_bar) == len(probe.observed_ohlcv_close_at_bar_close), (
            f"bar-close count mismatch: on_bar fired "
            f"{len(probe.observed_ohlcv_close_at_bar_close)} times, but "
            f"OHLCVCalculator history grew {len(ground_truth_5m_close_per_bar)} times"
        )

        for i, (observed_close, ground_truth_close) in enumerate(
            zip(probe.observed_ohlcv_close_at_bar_close, ground_truth_5m_close_per_bar)
        ):
            assert observed_close is not None
            assert abs(float(observed_close) - float(ground_truth_close)) < 1e-9, (
                f"bar close #{i}: ohlcv_close={observed_close!r} != "
                f"ground-truth ohlcv_5m_close={ground_truth_close!r} for the "
                f"same just-closed bar — bar-published and tick-published "
                f"keys disagree"
            )

    def test_ohlcv_close_non_boundary_aligned_ticks(self) -> None:
        """THE REALISTIC BUG CASE: ticks are NOT boundary-aligned.

        The existing tests use tick_interval_ms=1_000 (300 ticks/5m = 1 tick/s),
        which makes the first tick of period N+1 land EXACTLY at the period
        boundary. Nautilus sort_data() then places that tick before (or at the
        same ns as) the bar event, causing OHLCVCalculator._history to already
        contain bar N when on_bar fires — masking the bug for on_period_close.

        This test uses tick_interval_ms=61_000 (61s between ticks, no tick ever
        lands on the 300s/5m boundary). The bar event fires at 300s; the next
        tick arrives at 305s — strictly AFTER the bar event. At on_bar time,
        on_period_close("5m") returns None (first bar) or bar N-1 (stale). The
        old on_period_close code failed here. The fix uses bar.close directly.

        Layout with 61s ticks (period boundary = 300,000ms):
          bar 0: ticks at 0s, 61s, 122s, 183s, 244s (last before boundary)
          bar event 0: fires at 300s
          bar 1: ticks at 305s, 366s, 427s, 488s, 549s
          bar event 1: fires at 600s
          next tick at 610s (makes bar 1 full; triggers bar 2 start in calculator)
        """
        # 11 ticks: 0..610s with 61s spacing
        # period 0: ticks 0-4 (0s..244s)
        # period 1: ticks 5-9 (305s..549s)
        # period 2: tick 10 (610s) — forces bar 1 into _history via on_trade_tick
        n_ticks = 11
        engine, ohlcv_actor, probe, prices = _build_engine(
            n_ticks=n_ticks, tick_interval_ms=61_000
        )
        engine.run()
        engine.dispose()

        # We expect at least 1 closed bar (bar 0 close at 300s boundary).
        # Both bar 0 and bar 1 should close because tick 10 at 610s pushes
        # bar 1 to history, and bar 1's bar event fires at 600s (before 610s).
        assert len(probe.observed_ohlcv_close_at_bar_close) >= 1, (
            f"Expected at least 1 bar close with 61s ticks, got "
            f"{len(probe.observed_ohlcv_close_at_bar_close)}. "
            "Check that _build_5m_bars includes the partial bucket or that "
            "the non-boundary-aligned tick feed produced valid full periods."
        )

        for i, (observed, bar_close) in enumerate(
            zip(probe.observed_ohlcv_close_at_bar_close, probe.observed_bar_close_price)
        ):
            assert observed is not None, (
                f"bar close #{i} (non-boundary-aligned, 61s ticks): "
                "ohlcv_close was None inside on_bar — the fix did not publish "
                "from bar.close before the downstream actor's on_bar fired. "
                "This is the exact failure mode of the on_period_close approach "
                "(returns None at bar 0's first close since history is empty)."
            )
            assert abs(float(observed) - float(bar_close)) < 1e-9, (
                f"bar close #{i} (non-boundary-aligned, 61s ticks): "
                f"ohlcv_close={observed!r}, bar.close={bar_close!r}. "
                "Mismatch: the stale on_period_close value (previous bar or None) "
                "was used instead of bar.close. Regression in the bar-event fix."
            )
