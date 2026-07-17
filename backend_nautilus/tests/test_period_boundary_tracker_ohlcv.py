"""Fidelity fix: PeriodBoundaryTracker must emit REAL OHLCV + summed volume on
period rollover, not a synthetic FLAT bar (open=high=low=close=last_price,
volume=1.0).

Root cause (see Engram #2607 "emit_bars flat->real OHLCV: blast radius"):
`PeriodBoundaryTracker.emit_bars` (backend_nautilus/backtest/engine_runner.py)
only ever tracked `last_price` and stamped every emitted Bar with
open=high=low=close=last_price and volume=Quantity.from_str("1.00000000").
This corrupts every consumer that reads bar OHLCV/volume fields (VWAP,
VwapMultiperiod, GeneralAccumulators volume percentiles, TechnicalActor's
entire TA suite, PriceLevels breakouts, OISignals/Liquidations direction,
OHLCVActor's `ohlcv_close` strategy entry price).

The fix accumulates real per-TF OHLCV (open=first trade of period, high=max,
low=min, close=last trade of period, volume=sum of qty) in
PeriodBoundaryTracker and emits that instead. The fidelity anchor is
`catalog_helpers.bars_from_df` (the offline groupby truth): the streaming
accumulation must reproduce the SAME open/high/low/close/volume for the same
trade stream — this guarantees backtest-vs-live and seed-vs-replay parity.

IMPORTANT: the ts_event stamping formula (`self._period_start[tf] * 1_000_000`,
computed AFTER `feed()` mutates `_period_start[tf]` forward to the NEW
period) is INTENTIONALLY left unchanged — it is pinned by
test_vwap_multiperiod_parity.py:538 (B.7) and VwapMultiperiodActor's -1day
compensation depends on it. In the CONTIGUOUS (no-gap) case this is
numerically EQUAL to `bars_from_df`'s `period_start + dur_ms` convention (both
land on the closed period's end), NOT a categorical difference — they only
diverge across a multi-period gap (see `PeriodBoundaryTracker.feed()`
docstring and `test_empty_period_emits_zero_volume_fallback` below). This test
suite only asserts on OHLCV/volume fields, never on ts_event.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_period_boundary_tracker_ohlcv.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
import pytest

from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.engine_runner import PeriodBoundaryTracker
from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


class _BarCapture:
    """Fake actor: records every Bar it receives, keyed by bar_type spec."""

    def __init__(self) -> None:
        self.bars: list = []

    def on_bar(self, bar) -> None:
        self.bars.append(bar)


def _feed_all(tracker: PeriodBoundaryTracker, trades: list[tuple[int, float, float]]) -> None:
    """trades: list of (ts_ms, price, qty). Drives tracker.initialize/feed/emit_bars
    exactly like engine_runner.run_replay_loop's replay loop does."""
    initialized = False
    for ts_ms, price, qty in trades:
        if not initialized:
            tracker.initialize(ts_ms)
            initialized = True
        closed_tfs = tracker.feed(ts_ms, price, qty)
        if closed_tfs:
            tracker.emit_bars(closed_tfs, ts_ms)


def _spec_duration_ms(step: int, aggregation) -> int:
    """Duration in ms for a BarSpecification's (step, aggregation) pair —
    used only to independently re-derive the expected terminal-bar ts_event
    formula in `test_flush_open_bars_terminal_ts_event_and_ohlcv_match_bars_from_df`
    (H3), without importing engine_runner's private `_TF_MS`/TF-label maps."""
    from nautilus_trader.model.enums import BarAggregation

    if aggregation == BarAggregation.MINUTE:
        return step * 60_000
    if aggregation == BarAggregation.HOUR:
        return step * 3_600_000
    if aggregation == BarAggregation.DAY:
        return step * 86_400_000
    raise ValueError(f"unsupported aggregation for this helper: {aggregation}")


def _bars_by_tf(bars: list, tf_step_agg) -> dict:
    """Group captured Bar objects by (step, aggregation) -> ordered list."""
    from collections import defaultdict

    out = defaultdict(list)
    for bar in bars:
        spec = bar.bar_type.spec
        out[(spec.step, spec.aggregation)].append(bar)
    for k in out:
        out[k].sort(key=lambda b: b.ts_event)
    return out


class TestPeriodBoundaryTrackerRealOHLCV:
    def test_per_field_known_sequence(self) -> None:
        """A period with trades at prices [100, 105, 98, 102], qty [1,2,3,4] must
        emit open=100, high=105, low=98, close=102, volume=10 — NOT a flat
        open=high=low=close=last_price(102 or next-period-price), volume=1.0."""
        capture = _BarCapture()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([capture], INSTRUMENT_ID, last_price_ref)

        base_ms = 1_735_689_600_000  # exact 5m boundary (2025-01-01 00:00 UTC)
        five_min_ms = 300_000

        trades = [
            (base_ms + 0,      100.0, 1.0),
            (base_ms + 60_000, 105.0, 2.0),
            (base_ms + 120_000, 98.0, 3.0),
            (base_ms + 180_000, 102.0, 4.0),
            # boundary-crossing trade: starts the NEXT 5m period
            (base_ms + five_min_ms + 1_000, 110.0, 5.0),
        ]
        _feed_all(tracker, trades)

        by_tf = _bars_by_tf(capture.bars, None)
        # 5m spec: step=5, MINUTE aggregation
        from nautilus_trader.model.enums import BarAggregation

        five_m_bars = by_tf.get((5, BarAggregation.MINUTE), [])
        assert len(five_m_bars) == 1, f"expected exactly 1 closed 5m bar, got {len(five_m_bars)}"
        bar = five_m_bars[0]

        assert float(bar.open) == pytest.approx(100.0), "open must be FIRST trade price of period"
        assert float(bar.high) == pytest.approx(105.0), "high must be MAX trade price of period"
        assert float(bar.low) == pytest.approx(98.0), "low must be MIN trade price of period"
        assert float(bar.close) == pytest.approx(102.0), "close must be LAST trade price of the CLOSED period"
        assert float(bar.volume) == pytest.approx(10.0), "volume must be SUM of qty in the closed period"

    def test_boundary_trade_seeds_new_period_not_closed_one(self) -> None:
        """The trade that crosses the boundary must seed the NEW period's
        accumulator, not be folded into the just-closed bar (off-by-one check)."""
        capture = _BarCapture()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([capture], INSTRUMENT_ID, last_price_ref)

        base_ms = 1_735_689_600_000
        five_min_ms = 300_000

        trades = [
            (base_ms + 0, 100.0, 1.0),
            (base_ms + five_min_ms, 999.0, 999.0),       # boundary trade -> new period
            (base_ms + five_min_ms + 60_000, 999.0, 1.0),  # same period as above
            (base_ms + 2 * five_min_ms, 200.0, 2.0),       # 2nd boundary trade -> closes period 1
        ]
        _feed_all(tracker, trades)

        from nautilus_trader.model.enums import BarAggregation

        by_tf = _bars_by_tf(capture.bars, None)
        five_m_bars = by_tf.get((5, BarAggregation.MINUTE), [])
        # Two boundary crossings happened, so two bars close (period 0 at the
        # first boundary, period 1 at the second) — the assertion below only
        # cares about the FIRST one (period 0), which must NOT have been
        # contaminated by the boundary trade that opened period 1.
        assert len(five_m_bars) == 2, f"expected 2 closed 5m bars, got {len(five_m_bars)}"
        bar = five_m_bars[0]
        # Closed period (period 0) only ever saw price=100.0, qty=1.0 — the
        # boundary trade (999.0/999.0) must NOT leak into it.
        assert float(bar.open) == pytest.approx(100.0)
        assert float(bar.high) == pytest.approx(100.0)
        assert float(bar.low) == pytest.approx(100.0)
        assert float(bar.close) == pytest.approx(100.0)
        assert float(bar.volume) == pytest.approx(1.0)

    def test_multi_tf_independent_accumulation(self) -> None:
        """All TFs (5m/15m/1h/4h/1D) must accumulate independently — a 5m close
        must not corrupt the still-open 15m/1h/4h/1D accumulators, and vice
        versa."""
        capture = _BarCapture()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([capture], INSTRUMENT_ID, last_price_ref)

        base_ms = 1_735_689_600_000  # exact midnight UTC -> aligned for ALL TFs
        five_min_ms = 300_000

        trades = []
        # 4 trades inside the first 5m period with distinct O/H/L/C
        trades += [
            (base_ms + 0, 100.0, 1.0),
            (base_ms + 60_000, 110.0, 1.0),
            (base_ms + 120_000, 90.0, 1.0),
            (base_ms + 180_000, 105.0, 1.0),
        ]
        # crossing trade closes the 5m period (but not 15m/1h/4h/1D)
        trades.append((base_ms + five_min_ms, 106.0, 1.0))
        _feed_all(tracker, trades)

        from nautilus_trader.model.enums import BarAggregation

        by_tf = _bars_by_tf(capture.bars, None)
        five_m_bars = by_tf.get((5, BarAggregation.MINUTE), [])
        assert len(five_m_bars) == 1
        bar = five_m_bars[0]
        assert float(bar.open) == pytest.approx(100.0)
        assert float(bar.high) == pytest.approx(110.0)
        assert float(bar.low) == pytest.approx(90.0)
        assert float(bar.close) == pytest.approx(105.0)
        assert float(bar.volume) == pytest.approx(4.0)

        # No 15m/1h/4h/1D bar should have closed yet.
        assert not by_tf.get((15, BarAggregation.MINUTE))
        assert not by_tf.get((1, BarAggregation.HOUR))
        assert not by_tf.get((4, BarAggregation.HOUR))
        assert not by_tf.get((1, BarAggregation.DAY))

    def test_empty_period_raises_instead_of_fabricating_flat_bar(self) -> None:
        """B7 hardening: `emit_bars`'s defensive `acc is None` branch used to
        degrade to a flat bar (open=high=low=close=hard-coded fallback_price
        95000.0, volume=0.0) — silently fabricating a fake bar for every
        downstream consumer (VWAP, TechnicalActor, PriceLevels, ...) instead
        of surfacing the caller-misuse bug loudly. Per
        `PeriodBoundaryTracker.feed()`'s docstring this branch is UNREACHABLE
        through the normal feed()->emit_bars() flow (a boundary trade always
        re-seeds `_accum[tf]` before a close is reported) — it only fires if
        `emit_bars()` is called directly for a TF whose `_closed_accum` was
        never populated, exercised here directly to pin that it now raises
        instead of degrading.
        """
        capture = _BarCapture()
        last_price_ref = {"price": 12345.67}
        tracker = PeriodBoundaryTracker([capture], INSTRUMENT_ID, last_price_ref)

        base_ms = 1_735_689_600_000
        tracker.initialize(base_ms)
        # Bypass feed() entirely: call emit_bars() directly for a TF whose
        # _closed_accum was never populated (the only way to actually reach
        # the "acc is None" branch, since feed()'s own bookkeeping makes it
        # unreachable via the normal flow).
        with pytest.raises(RuntimeError, match="no closed accumulator"):
            tracker.emit_bars(["5m"], base_ms)

        assert capture.bars == [], "no fabricated bar should have been emitted"

    def test_parity_vs_bars_from_df_offline_groupby(self) -> None:
        """THE fidelity anchor: for a realistic synthetic trade stream, the
        OHLCV emitted by the streaming PeriodBoundaryTracker must match
        `catalog_helpers.bars_from_df`'s offline groupby(open=first,
        high=max, low=min, close=last, volume=sum) aggregation over the SAME
        trades within float tolerance (< 1e-9 for price fields, < 1e-6 for
        volume — NOT byte-identical, since volume is a running float sum and
        can accumulate tiny floating-point error over many trades), for
        every TF (5m/15m/1h/4h/1D — see the 4h/1D presence assertions below)
        and every FULLY CLOSED period. This guarantees seed-vs-replay and
        backtest-vs-live parity (streaming Nautilus bars vs offline catalog
        bars)."""
        import random

        random.seed(42)
        base_ms = 1_735_689_600_000  # exact midnight UTC boundary for all TFs
        n_trades = 5_000
        # tick every ~20s on average -> ~28h total span, so it crosses many
        # 5m/15m/1h/4h boundaries AND at least one full 1D boundary (needs a
        # trade to land in day 2 to close day 1's 1D period) — otherwise 4h
        # and (especially) 1D bars never close and this "fidelity anchor"
        # silently never actually compares them (see F3 finding: the old
        # ~3.94h span never reached either).
        ts_ms = base_ms
        rows = []
        price = 68_000.0
        for _ in range(n_trades):
            ts_ms += random.randint(15_000, 25_000)
            price += random.uniform(-15.0, 15.0)
            # Round to the instrument's actual tick size (0.1, price_precision=1)
            # up front — this matches real BTCUSDT-PERP data and avoids a
            # precision-truncation artifact: `bars_from_df` rounds through
            # `instrument.make_price()` (precision=1) while the streaming
            # tracker's Bar construction uses a fixed ":.2f" format (matching
            # how TradeTick prices are built in the production replay loop).
            # Pre-rounding to 1 decimal makes both representations of the
            # SAME price numerically identical, isolating the OHLCV
            # aggregation logic (the actual thing under test) from this
            # unrelated, pre-existing formatting-precision difference.
            price = round(price, 1)
            # Same reasoning as price: pre-round to the instrument's actual
            # size_precision (3, i.e. 0.001 BTC) so `instrument.make_qty()`
            # inside `bars_from_df` doesn't truncate a MORE precise raw sum
            # differently than the streaming tracker's raw-float sum.
            qty = round(random.uniform(0.001, 2.0), 3)
            rows.append((ts_ms, price, qty))

        df = pd.DataFrame(rows, columns=["timestamp", "price", "quantity"])
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

        # Offline truth.
        offline_bars = bars_from_df(df, instrument)
        offline_by_type: dict = {}
        for b in offline_bars:
            offline_by_type.setdefault(b.bar_type, []).append(b)
        for k in offline_by_type:
            offline_by_type[k].sort(key=lambda b: b.ts_event)

        # Streaming tracker over the identical trades.
        capture = _BarCapture()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([capture], instrument.id, last_price_ref)
        trades = list(df.itertuples(index=False, name=None))
        _feed_all(tracker, trades)

        stream_by_type: dict = {}
        for b in capture.bars:
            stream_by_type.setdefault(b.bar_type, []).append(b)
        for k in stream_by_type:
            stream_by_type[k].sort(key=lambda b: b.ts_event)

        assert stream_by_type, "streaming tracker produced no bars at all"

        from nautilus_trader.model.enums import BarAggregation as _BarAgg

        has_4h = any(
            bt.spec.step == 4 and bt.spec.aggregation == _BarAgg.HOUR
            for bt in stream_by_type
        )
        has_1d = any(
            bt.spec.step == 1 and bt.spec.aggregation == _BarAgg.DAY
            for bt in stream_by_type
        )
        assert has_4h, (
            "fixture never closed a 4h bar — the parity anchor silently "
            "skipped the 4h TF entirely (widen the fixture's time span)"
        )
        assert has_1d, (
            "fixture never closed a 1D bar — the parity anchor silently "
            "skipped the 1D TF entirely, which is exactly where float-"
            "accumulation drift matters most (widen the fixture's time span)"
        )

        compared_any = False
        for bar_type, stream_bars in stream_by_type.items():
            offline_bars_for_type = offline_by_type.get(bar_type, [])
            # bars_from_df includes the LAST (possibly partial) period too;
            # the streaming tracker only emits a bar once a period is fully
            # closed (i.e. a later trade crossed its boundary). Compare only
            # the streaming-closed bars against the corresponding offline
            # bars matched by open value + position (both sorted ascending
            # by ts, and both only contain FULLY populated periods that
            # precede the trailing partial one for the offline side).
            n = min(len(stream_bars), len(offline_bars_for_type))
            assert n > 0, f"no comparable bars for bar_type={bar_type}"
            for i in range(n):
                s = stream_bars[i]
                o = offline_bars_for_type[i]
                compared_any = True
                assert abs(float(s.open) - float(o.open)) < 1e-9, (
                    f"{bar_type} bar[{i}] open mismatch: stream={float(s.open)} "
                    f"offline={float(o.open)}"
                )
                assert abs(float(s.high) - float(o.high)) < 1e-9, (
                    f"{bar_type} bar[{i}] high mismatch: stream={float(s.high)} "
                    f"offline={float(o.high)}"
                )
                assert abs(float(s.low) - float(o.low)) < 1e-9, (
                    f"{bar_type} bar[{i}] low mismatch: stream={float(s.low)} "
                    f"offline={float(o.low)}"
                )
                assert abs(float(s.close) - float(o.close)) < 1e-9, (
                    f"{bar_type} bar[{i}] close mismatch: stream={float(s.close)} "
                    f"offline={float(o.close)}"
                )
                assert abs(float(s.volume) - float(o.volume)) < 1e-6, (
                    f"{bar_type} bar[{i}] volume mismatch: stream={float(s.volume)} "
                    f"offline={float(o.volume)}"
                )
        assert compared_any, "no bar_type had any comparable pair — test setup issue"

    def test_flush_open_bars_terminal_ts_event_and_ohlcv_match_bars_from_df(self) -> None:
        """H3 (Ronda-3 hardening): pin the exact `ts_event` AND OHLCV of the
        terminal bar emitted by `flush_open_bars()` against the offline
        `bars_from_df` truth for the SAME trades/period.

        Feeds a handful of trades that never cross any TF's period boundary
        (so `feed()`/`emit_bars()` never close anything — the ONLY bars that
        exist come from `flush_open_bars()`), then asserts:
          - ts_event == (open_period_start + dur_ms) * 1_000_000
          - OHLCV (open/high/low/close/volume) exactly matches
            `bars_from_df`'s offline groupby for the same trades

        This closes the gap the parity gates leave open: they compare two
        outputs of the SAME streaming code path (or use a ±1-bar tolerance),
        so a ts_event that was off by exactly one period would not be caught
        there — only an independent, non-streaming anchor (`bars_from_df`)
        can catch that.
        """
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)
        capture = _BarCapture()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([capture], instrument.id, last_price_ref)

        base_ms = 1_735_689_600_000  # exact midnight UTC -> aligned for ALL TFs
        # Trades pre-rounded to the instrument's actual precision (price 0.1,
        # qty 0.001) — same reasoning as the fidelity-anchor test above: this
        # isolates the OHLCV/ts_event logic under test from an unrelated
        # formatting-precision difference between `bars_from_df`
        # (`instrument.make_price`/`make_qty`) and the streaming tracker's
        # fixed ":.2f"/":.8f" Bar construction.
        trades = [
            (base_ms + 0,      round(68_000.0, 1), round(1.0, 3)),
            (base_ms + 30_000, round(68_050.5, 1), round(2.5, 3)),
            (base_ms + 60_000, round(67_980.2, 1), round(0.75, 3)),
            (base_ms + 90_000, round(68_010.3, 1), round(1.25, 3)),
        ]
        # None of these trades cross ANY TF boundary (all inside the first
        # 5m/15m/1h/4h/1D period starting at base_ms) — feed()/emit_bars()
        # never fire, so the only way any bar gets emitted is via
        # flush_open_bars() below.
        tracker.initialize(base_ms)
        for ts_ms, price, qty in trades:
            closed_tfs = tracker.feed(ts_ms, price, qty)
            assert not closed_tfs, "trades must NOT cross a boundary in this test"

        assert capture.bars == [], "no bar should have been emitted before the flush"

        tracker.flush_open_bars()

        assert len(capture.bars) == 5, (
            f"expected exactly one terminal bar per TF (5m/15m/1h/4h/1D), "
            f"got {len(capture.bars)}"
        )

        # Independent offline truth for the SAME trades — bars_from_df
        # produces exactly one (partial) period per TF here too, since none
        # of them ever closes within this trade window.
        df = pd.DataFrame(trades, columns=["timestamp", "price", "quantity"])
        offline_bars = bars_from_df(df, instrument)
        offline_by_type = {b.bar_type: b for b in offline_bars}

        assert len(offline_bars) == 5, (
            f"bars_from_df sanity check: expected 5 offline partial bars "
            f"(one per TF), got {len(offline_bars)}"
        )

        for bar in capture.bars:
            offline = offline_by_type.get(bar.bar_type)
            assert offline is not None, f"no offline bar for bar_type={bar.bar_type}"

            assert bar.ts_event == offline.ts_event, (
                f"{bar.bar_type} ts_event mismatch: "
                f"flush={bar.ts_event} offline={offline.ts_event}"
            )
            # Pin the formula explicitly too (not just equality vs offline),
            # per H3: ts_event == (open_period_start + dur_ms) * 1_000_000.
            spec = bar.bar_type.spec
            dur_ms = _spec_duration_ms(spec.step, spec.aggregation)
            assert bar.ts_event == int(base_ms + dur_ms) * 1_000_000

            assert float(bar.open) == pytest.approx(float(offline.open)), (
                f"{bar.bar_type} open mismatch"
            )
            assert float(bar.high) == pytest.approx(float(offline.high)), (
                f"{bar.bar_type} high mismatch"
            )
            assert float(bar.low) == pytest.approx(float(offline.low)), (
                f"{bar.bar_type} low mismatch"
            )
            assert float(bar.close) == pytest.approx(float(offline.close)), (
                f"{bar.bar_type} close mismatch"
            )
            assert float(bar.volume) == pytest.approx(float(offline.volume)), (
                f"{bar.bar_type} volume mismatch"
            )

    def test_raising_actor_on_bar_propagates_not_swallowed(self) -> None:
        """B1: a `except Exception: logger.debug(...)` swallow in
        `emit_bars`/`flush_open_bars` used to hide a raising actor's on_bar
        error — the run would "succeed" while that actor's bar-driven
        indicators (VWAP, VwapMultiperiod, ...) silently froze for the rest
        of the replay. `_dispatch_bar` must now re-raise (FAIL-LOUD) instead
        of swallowing, both from the boundary-close path (emit_bars) and the
        terminal-flush path (flush_open_bars) — and a healthy actor wired
        alongside the broken one must still get a chance to run first."""

        class _RaisingActor:
            def __init__(self) -> None:
                self.calls = 0

            def on_bar(self, bar) -> None:
                self.calls += 1
                raise ValueError("boom")

        healthy = _BarCapture()
        broken = _RaisingActor()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([healthy, broken], INSTRUMENT_ID, last_price_ref)

        base_ms = 1_735_689_600_000
        five_min_ms = 300_000
        tracker.initialize(base_ms)
        tracker.feed(base_ms, 100.0, 1.0)
        closed_tfs = tracker.feed(base_ms + five_min_ms, 105.0, 1.0)
        assert "5m" in closed_tfs

        with pytest.raises(RuntimeError, match="_RaisingActor"):
            tracker.emit_bars(closed_tfs, base_ms + five_min_ms)

        # The healthy actor still ran despite the broken one raising.
        assert len(healthy.bars) == 1
        assert broken.calls == 1

        # Same fail-loud contract applies to the terminal flush path.
        broken2 = _RaisingActor()
        healthy2 = _BarCapture()
        tracker2 = PeriodBoundaryTracker([healthy2, broken2], INSTRUMENT_ID, last_price_ref)
        tracker2.initialize(base_ms)
        tracker2.feed(base_ms, 100.0, 1.0)
        with pytest.raises(RuntimeError, match="_RaisingActor"):
            tracker2.flush_open_bars()
        # flush_open_bars aborts the WHOLE flush (across all TFs) as soon as
        # the first TF's dispatch raises — it does not swallow-and-continue
        # to the next TF. The healthy actor still got the first TF's bar
        # (proving dispatch-order-within-a-TF ran both actors) before the
        # abort propagated.
        assert len(healthy2.bars) == 1

    def test_feed_after_flush_raises(self) -> None:
        """H2 (Ronda-3 hardening): `flush_open_bars()` is a terminal operation.
        Any `feed()` call after it must raise, guarding against a hypothetical
        future misuse (e.g. a chunked-streaming caller that flushes per chunk
        instead of only on the final one, then keeps feeding trades into an
        already-nulled-out accumulator)."""
        capture = _BarCapture()
        last_price_ref = {"price": 95000.0}
        tracker = PeriodBoundaryTracker([capture], INSTRUMENT_ID, last_price_ref)

        base_ms = 1_735_689_600_000
        tracker.initialize(base_ms)
        tracker.feed(base_ms, 100.0, 1.0)
        tracker.flush_open_bars()

        with pytest.raises(RuntimeError, match="flush_open_bars"):
            tracker.feed(base_ms + 1_000, 101.0, 1.0)
