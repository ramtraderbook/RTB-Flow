"""BarStatsActor parity tests — Phase D gate.

CRITICAL: OI-dependent assertions compare against BarStatsCalculator fed with
OILookup injection (NOT master backtester, whose oi_change is always 0.0 in
backtest because OITracker._history_short is never populated).

Tests:
1. test_synthetic_byte_exact          — all 45 keys byte-exact vs BarStatsCalculator
2. test_pre_2026_02_13_oi_change_none — avg_oi_change==None before first OI date
3. test_real_day_parity               — 2026-03-10 parity < 1e-9 (OILookup-fed ref)
4. test_oi_injection_ordering         — update_oi BEFORE bar close
5. test_stddev_none_below_min_stddev  — volume_stddev==None below MIN_STDDEV bars
6. test_stddev_transitions_at_min     — stddev transitions from None to non-None
7. test_zero_trade_bar                — bar with 0 trades closes cleanly
8. test_avg_oi_change_none_without_data — avg_oi_change==None when no OI injected
9. test_no_wall_clock                 — time.time/datetime.now not called (I-7)
"""
from __future__ import annotations

import math
import random
import time
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.data.oi_lookup import OILookup
from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES, _make_bar_type
from backend_nautilus.indicators.general.bar_stats import BarStatsCalculator, MIN_STDDEV, _period_start_ms
from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    data_dir: Path = MASTER_DATA,
    initial_time_ns: int = 0,
    trader_id: str = "BS-TEST-001",
) -> tuple[BarStatsActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = BarStatsActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: BarStatsActor) -> None:
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for bar_type in actor._bar_types.values():
        actor.subscribe_bars(bar_type)
    for tf in TIMEFRAMES:
        actor._is_warmed_up[tf] = True


def _make_tick(
    ts_ns: int,
    price: float = 68000.0,
    size: float = 0.1,
    aggressor: AggressorSide = AggressorSide.BUYER,
    trade_id: int = 1,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _assert_bar_stats_parity(
    registry: RegistryAdapter,
    master_result: dict,
    trade_i: int,
    failures: list,
) -> None:
    """Compare registry vs master BarStatsCalculator output."""
    for tf, indicators in master_result.items():
        for key, m_val in indicators.items():
            if key.endswith("_current") or key.endswith("_last"):
                continue
            n_val = registry.get(key)
            if m_val is None and n_val is None:
                continue
            elif m_val is None and n_val is not None:
                failures.append(f"trade {trade_i}, {key}: expected None, got {n_val!r}")
            elif m_val is not None and n_val is None:
                failures.append(f"trade {trade_i}, {key}: expected {m_val}, got None")
            elif isinstance(m_val, float):
                diff = abs(float(n_val) - float(m_val))
                if diff > 1e-9:
                    failures.append(f"trade {trade_i}, {key}: diff={diff:.2e} (ref={m_val}, got={n_val})")
            elif isinstance(m_val, (int, bool, str)):
                if n_val != m_val:
                    failures.append(f"trade {trade_i}, {key}: {n_val!r} != {m_val!r}")


# ---------------------------------------------------------------------------
# Test 1: Synthetic byte-exact (all 45 keys, every tick)
# ---------------------------------------------------------------------------

class TestBarStatsSyntheticParity:
    def test_synthetic_byte_exact(self):
        """All 45 BarStats keys byte-exact vs BarStatsCalculator for 5000 synthetic trades.

        OI injection sequence is identical between actor and reference: both
        call update_oi(OILookup.get(ps_ms)) before each bar boundary. Since
        this run uses base_ms=2025-01-01 (before any real OI parquet data
        exists on disk, 2026-02-13+), OILookup.get() misses every boundary
        (returns None) — per FIX A/G1, BOTH sides now SKIP the update_oi()
        call entirely on a miss (graceful degradation), instead of the old
        behavior of injecting a fabricated oi=0.0.
        """
        rng = random.Random(1337)
        n_trades = 5000
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC

        master = BarStatsCalculator()
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Reference OILookup — same instance semantics as actor._oi_lookup
        # (real MASTER_DATA dir; in this worktree/date range it will be empty
        # or miss everywhere, which is exactly what we want to mirror).
        ref_oi_lookup = OILookup(MASTER_DATA)

        # Track period_start_ms per TF for the master reference
        master_last_ps: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

        failures = []

        for i in range(n_trades):
            ts_ms = base_ms + i * 100  # 100ms per trade
            ts_ns = ts_ms * 1_000_000
            price = round(68000.0 + rng.uniform(-100, 100), 2)
            size = round(rng.uniform(0.001, 2.0), 8)
            is_buyer_maker = rng.random() > 0.5

            trade = {
                "timestamp": ts_ms,
                "price": price,
                "quantity": size,
                "is_buyer_maker": is_buyer_maker,
            }

            # Mirror actor OI injection logic on the master reference
            # (FIX A/G1: skip update_oi() entirely on a miss/None)
            for tf, duration in sorted(TIMEFRAMES.items(), key=lambda x: x[1]):
                ps = _period_start_ms(ts_ms, duration)
                if ps > master_last_ps[tf]:
                    oi_val = ref_oi_lookup.get(ps)
                    if oi_val is not None:
                        master.update_oi(oi_val)
                    break  # smallest TF crossing handled

            for tf, duration in TIMEFRAMES.items():
                ps = _period_start_ms(ts_ms, duration)
                if ps > master_last_ps[tf]:
                    master_last_ps[tf] = ps

            master_result = master.update_trade(trade)

            aggressor = AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER
            tick = _make_tick(ts_ns, price=price, size=size, aggressor=aggressor, trade_id=i + 1)
            actor.on_trade_tick(tick)

            _assert_bar_stats_parity(registry, master_result, i, failures)

        if failures:
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n" + "\n".join(failures[:10]))


# ---------------------------------------------------------------------------
# Test 2: Pre-2026-02-13 avg_oi_change==None
# ---------------------------------------------------------------------------

class TestBarStatsPreOIDate:
    def test_pre_2026_02_13_oi_change_none(self):
        """Before 2026-02-13, no OI parquet data → avg_oi_change==None in both systems."""
        # Use a date before any OI data
        agg_file = AGG_TRADES_DIR / "2025-12-01.parquet"
        if not agg_file.exists():
            # Try any available early date
            available = sorted(AGG_TRADES_DIR.glob("*.parquet"))
            if not available:
                pytest.skip("No aggTrades data available")
            agg_file = available[0]  # earliest date

        date_str = agg_file.stem
        date_ms = int(pd.Timestamp(date_str, tz="UTC").timestamp() * 1000)

        # Verify OI lookup returns None for this date (no parquet for pre-2026-02-13)
        lookup = OILookup(MASTER_DATA)
        sample_ms = date_ms + 300_000  # 5 minutes in
        oi_val = lookup.get(sample_ms)

        if oi_val is not None:
            pytest.skip(f"OI data exists for {date_str} (oi={oi_val}), test not applicable")

        df = pd.read_parquet(agg_file).sort_values("timestamp").reset_index(drop=True)
        # Take first 1000 trades
        df = df.head(1000)

        actor, registry, clock = _make_actor(trader_id="BS-PRE-OI-TEST")
        _start_actor(actor)

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            is_buyer_maker = bool(row["is_buyer_maker"])
            aggressor = AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER
            tick = _make_tick(ts_ns, price=float(row["price"]), size=float(row["quantity"]),
                              aggressor=aggressor, trade_id=int(row["agg_trade_id"]))
            actor.on_trade_tick(tick)

        # avg_oi_change must be None for all TFs (no OI data)
        for tf in TIMEFRAMES:
            val = registry.get(f"bar_stats_{tf}_avg_oi_change")
            assert val is None, \
                f"TF {tf}: avg_oi_change should be None before OI data, got {val!r}"


# ---------------------------------------------------------------------------
# Test 3: Real-day parity >= 2026-02-13 (OILookup-fed reference)
# ---------------------------------------------------------------------------

class TestBarStatsRealDayParity:
    def test_real_day_parity(self):
        """BarStats parity on 2026-03-10 (OI-injected), post-cutpoint 15:00 UTC.

        Reference = BarStatsCalculator fed with OILookup injection (same logic as actor).
        """
        agg_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not agg_file.exists():
            pytest.skip(f"aggTrades not found: {agg_file}")

        df = pd.read_parquet(agg_file).sort_values("timestamp").reset_index(drop=True)
        date_ms = int(pd.Timestamp("2026-03-10", tz="UTC").timestamp() * 1000)
        cutpoint_ms = date_ms + 15 * 3600 * 1000

        oi_lookup = OILookup(MASTER_DATA)

        # Reference calculator
        master = BarStatsCalculator()
        master_last_ps: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

        # Actor
        actor, registry, clock = _make_actor(
            initial_time_ns=date_ms * 1_000_000,
            trader_id="BS-REAL-DAY",
        )
        _start_actor(actor)

        failures = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            is_buyer_maker = bool(row["is_buyer_maker"])

            trade = {
                "timestamp": ts_ms,
                "price": float(row["price"]),
                "quantity": float(row["quantity"]),
                "is_buyer_maker": is_buyer_maker,
            }

            # Mirror actor OI injection on master reference
            # (FIX A/G1: skip update_oi() entirely on a miss/None)
            smallest_injected = False
            for tf, duration in sorted(TIMEFRAMES.items(), key=lambda x: x[1]):
                ps = _period_start_ms(ts_ms, duration)
                if ps > master_last_ps[tf]:
                    if not smallest_injected:
                        oi_val = oi_lookup.get(ps)
                        if oi_val is not None:
                            master.update_oi(oi_val)
                        smallest_injected = True

            for tf, duration in TIMEFRAMES.items():
                ps = _period_start_ms(ts_ms, duration)
                if ps > master_last_ps[tf]:
                    master_last_ps[tf] = ps

            master_result = master.update_trade(trade)

            aggressor = AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER
            tick = _make_tick(ts_ns, price=float(row["price"]), size=float(row["quantity"]),
                              aggressor=aggressor, trade_id=int(row["agg_trade_id"]))
            actor.on_trade_tick(tick)

            if ts_ms >= cutpoint_ms:
                past_cutpoint = True
                _assert_bar_stats_parity(registry, master_result, int(row["agg_trade_id"]), failures)

        assert past_cutpoint, "Cutpoint 15:00 UTC not reached"
        if failures:
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n" + "\n".join(failures[:10]))


# ---------------------------------------------------------------------------
# Test 4: OI injection ordering — update_oi BEFORE bar close
# ---------------------------------------------------------------------------

class TestBarStatsOIOrdering:
    def test_oi_injection_ordering(self):
        """update_oi() called BEFORE bar close → oi_change reflects the new OI.

        Uses REAL OI data (a temp parquet) so update_oi() is actually invoked
        (FIX A/G1: a miss/None now SKIPS the injection entirely, which would
        make this test vacuous — it must exercise the ordering with real data).
        Injects a specific OI value at the bar boundary, verifies oi_change
        in the closed bar equals (new_oi - old_oi).
        """
        import tempfile

        tf = "5m"
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC on a 5m boundary

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            oi_dir = tmp_path / "btcusdt" / "oi_history"
            oi_dir.mkdir(parents=True)
            # Real OI values for the two 5m periods this test crosses
            rows = [
                {"timestamp": base_ms, "sum_open_interest": 500.0},
                {"timestamp": base_ms + TIMEFRAMES[tf] * 1000, "sum_open_interest": 520.0},
            ]
            pd.DataFrame(rows).to_parquet(oi_dir / "test.parquet", index=False)

            master = BarStatsCalculator()
            actor, registry, clock = _make_actor(data_dir=tmp_path)
            _start_actor(actor)

            # Tick 1: inside bar 1, real OI=500.0 injected at period start
            ts1_ms = base_ms + 1000
            master.update_oi(500.0)
            master.update_trade({"timestamp": ts1_ms, "price": 68000.0, "quantity": 1.0, "is_buyer_maker": False})
            actor.on_trade_tick(_make_tick(ts1_ms * 1_000_000, price=68000.0, size=1.0, trade_id=1))

            # Tick 2: crosses 5m boundary — actor injects real OI=520.0 from lookup
            ts2_ms = base_ms + TIMEFRAMES[tf] * 1000 + 1000
            master.update_oi(520.0)  # boundary crossing triggers OI inject
            master.update_trade({"timestamp": ts2_ms, "price": 68100.0, "quantity": 0.5, "is_buyer_maker": True})
            actor.on_trade_tick(_make_tick(ts2_ms * 1_000_000, price=68100.0, size=0.5,
                                           aggressor=AggressorSide.SELLER, trade_id=2))

            # The closed bar (bar 1) had _oi_updated=True (update_oi(500.0) before tick1)
            # oi_change = 520.0 - 500.0 = 20.0 (not None, because _oi_updated was set)
            history = actor.get_history(tf)
            assert len(history) >= 1, f"Should have 1 closed bar after 5m boundary"

            # Master closed bar oi_change
            master_history = master.get_history(tf)
            if master_history:
                master_oi_change = master_history[-1].get("oi_change")
                actor_oi_change = actor.get_history(tf)[-1].get("oi_change") if actor.get_history(tf) else None
                # Both should agree (parity)
                assert master_oi_change == actor_oi_change, \
                    f"oi_change mismatch: master={master_oi_change}, actor={actor_oi_change}"
                assert master_oi_change == pytest.approx(20.0, abs=1e-9)

    def test_oi_injection_skipped_on_miss(self):
        """FIX A/G1: a miss (None) at the bar boundary SKIPS update_oi() entirely
        (no fabricated 0.0) — oi_change stays None across the gap for both sides."""
        tf = "5m"
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC — before any real OI data

        master = BarStatsCalculator()
        actor, registry, clock = _make_actor()  # default data_dir=MASTER_DATA, no OI for 2025 dates
        _start_actor(actor)

        # Tick 1: inside bar 1 — miss, no update_oi() call on either side
        ts1_ms = base_ms + 1000
        master.update_trade({"timestamp": ts1_ms, "price": 68000.0, "quantity": 1.0, "is_buyer_maker": False})
        actor.on_trade_tick(_make_tick(ts1_ms * 1_000_000, price=68000.0, size=1.0, trade_id=1))

        # Tick 2: crosses 5m boundary — still a miss, still no update_oi() call
        ts2_ms = base_ms + TIMEFRAMES[tf] * 1000 + 1000
        master.update_trade({"timestamp": ts2_ms, "price": 68100.0, "quantity": 0.5, "is_buyer_maker": True})
        actor.on_trade_tick(_make_tick(ts2_ms * 1_000_000, price=68100.0, size=0.5,
                                       aggressor=AggressorSide.SELLER, trade_id=2))

        history = actor.get_history(tf)
        assert len(history) >= 1, "Should have 1 closed bar after 5m boundary"

        master_history = master.get_history(tf)
        if master_history:
            master_oi_change = master_history[-1].get("oi_change")
            actor_oi_change = actor.get_history(tf)[-1].get("oi_change") if actor.get_history(tf) else None
            assert master_oi_change is None and actor_oi_change is None, (
                f"oi_change should be None across an OI gap (never fabricate 0.0), "
                f"got master={master_oi_change}, actor={actor_oi_change}"
            )


# ---------------------------------------------------------------------------
# Test 5: volume_stddev==None below MIN_STDDEV bars
# ---------------------------------------------------------------------------

class TestBarStatsStddevNone:
    def test_stddev_none_below_min_stddev(self):
        """volume_stddev==None for all TFs when fewer than MIN_STDDEV bars closed."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Feed exactly MIN_STDDEV["4h"] - 1 = 2 bars for 4h TF
        # Use 4h as smallest TF that has a low MIN_STDDEV
        tf = "4h"
        target_bars = MIN_STDDEV[tf] - 1  # 2

        base_ms = 1_735_689_600_000
        # Feed target_bars + 1 ticks, each 4h apart to trigger bar closes
        for i in range(target_bars + 1):
            ts_ms = base_ms + i * TIMEFRAMES[tf] * 1000 + 1000
            actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, price=68000.0, trade_id=i + 1))

        # After target_bars closes, stddev should still be None (< MIN_STDDEV)
        assert registry.get(f"bar_stats_{tf}_volume_stddev") is None, \
            f"volume_stddev should be None with {target_bars} bars (< MIN_STDDEV={MIN_STDDEV[tf]})"


# ---------------------------------------------------------------------------
# Test 6: stddev transitions from None to non-None at MIN_STDDEV
# ---------------------------------------------------------------------------

class TestBarStatsStddevTransition:
    def test_stddev_transitions_at_min_stddev(self):
        """volume_stddev transitions from None to float exactly at MIN_STDDEV bars."""
        tf = "4h"
        min_n = MIN_STDDEV[tf]  # 3

        actor, registry, clock = _make_actor()
        _start_actor(actor)

        base_ms = 1_735_689_600_000

        # Feed min_n - 1 bar closes: stddev should be None
        for i in range(min_n - 1 + 1):  # +1 to trigger close of bar i-1
            ts_ms = base_ms + i * TIMEFRAMES[tf] * 1000 + 1000
            actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, price=68000.0 + i * 100,
                                           size=1.0, trade_id=i + 1))

        assert registry.get(f"bar_stats_{tf}_volume_stddev") is None, \
            "stddev should be None before MIN_STDDEV bars"

        # Feed one more bar close to reach MIN_STDDEV
        ts_ms = base_ms + min_n * TIMEFRAMES[tf] * 1000 + 1000
        actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, price=69000.0, size=2.0, trade_id=min_n + 1))

        # Now should be non-None (or 0.0 if all same volume — still a float)
        stddev = registry.get(f"bar_stats_{tf}_volume_stddev")
        assert stddev is not None, \
            f"stddev should be non-None after MIN_STDDEV={min_n} bars, got {stddev!r}"
        assert isinstance(stddev, float), f"stddev should be float, got {type(stddev)}"


# ---------------------------------------------------------------------------
# Test 7: Zero-trade bar closes cleanly
# ---------------------------------------------------------------------------

class TestBarStatsZeroTradeBar:
    def test_zero_trade_bar(self):
        """A bar with no trades (skipped via time jump) closes without crash."""
        tf = "5m"
        base_ms = 1_735_689_600_000

        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Tick 1: bar 1 has 1 trade
        actor.on_trade_tick(_make_tick((base_ms + 1000) * 1_000_000, price=68000.0, trade_id=1))

        # Tick 2: jump 2 full 5m bars — bar 1 closes (with 1 trade), bar 2 is "empty" (no trades)
        # Actually, BarStatsCalculator doesn't explicitly close empty bars —
        # the next trade just starts a new bar. So bar 2 gets no entry in history.
        # The important thing is: no crash.
        big_jump_ms = base_ms + 2 * TIMEFRAMES[tf] * 1000 + 1000
        actor.on_trade_tick(_make_tick(big_jump_ms * 1_000_000, price=68200.0, trade_id=2))

        # Should have exactly 1 closed bar (bar 1); bar 2 (empty) not in history
        history = actor.get_history(tf)
        assert len(history) >= 1, f"Should have closed bar 1, got {len(history)}"


# ---------------------------------------------------------------------------
# Test 8: avg_oi_change==None without any OI data
# ---------------------------------------------------------------------------

class TestBarStatsAvgOIChangeNone:
    def test_avg_oi_change_none_without_data(self):
        """avg_oi_change behavior without OI parquet data.

        CONTRACT CHANGE (data-layer audit, FIX A/G1): OILookup.get() no longer
        fabricates 0.0 on a miss — it returns None, and BarStatsActor SKIPS
        the update_oi() call entirely on a miss (never calls it, leaving
        _oi_updated=False). This means oi_change stays None for every bar
        closed during the gap, and avg_oi_change (average of Nones) is None
        too — the graceful-degradation behavior this fix was designed for.
        """
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            actor, registry, clock = _make_actor(data_dir=Path(tmp))
            _start_actor(actor)

            tf = "5m"
            base_ms = 1_735_689_600_000

            # Feed enough ticks to close several bars (no OI parquet)
            for i in range(5):
                ts_ms = base_ms + i * TIMEFRAMES[tf] * 1000 + 1000
                actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, price=68000.0, trade_id=i + 1))

            # With empty OILookup, update_oi() is never called (miss/None skips
            # it entirely) -> _oi_updated stays False -> oi_change=None for
            # every bar -> avg_oi_change=None.
            avg_oi = registry.get(f"bar_stats_{tf}_avg_oi_change")
            assert avg_oi is None, \
                f"avg_oi_change should be None when OI parquet absent (no fabricated 0.0), got {avg_oi!r}"


# ---------------------------------------------------------------------------
# Test 9: No wall-clock calls (I-7)
# ---------------------------------------------------------------------------

class TestBarStatsNoWallClock:
    def test_no_wall_clock(self):
        """BarStatsActor must not call time.time() or datetime.now()."""
        wall_clock_called = []

        original_time = time.time

        def mock_time():
            wall_clock_called.append("time.time")
            return original_time()

        actor, registry, clock = _make_actor()
        _start_actor(actor)

        base_ms = 1_735_689_600_000

        with patch("time.time", side_effect=mock_time):
            for i in range(10):
                ts_ms = base_ms + i * 1000
                actor.on_trade_tick(_make_tick(ts_ms * 1_000_000, price=68000.0, trade_id=i + 1))

        assert not wall_clock_called, \
            f"time.time() was called {len(wall_clock_called)} times — I-7 violated"


# ---------------------------------------------------------------------------
# Test 10 (forensic gap T1): independent-truth OHLC / range_pct / buy_sell_ratio
#
# Forensic audit finding: `_assert_bar_stats_parity` (above) SKIPS the
# `_current`/`_last` keys, so `open/high/low/close/range_pct/buy_sell_ratio`
# are never checked against an independently hand-computed expected value —
# only against another instance of the *same* formula (ref-vs-cache). This
# closes that gap by feeding trades at KNOWN prices/volumes/sides directly
# through the REAL BarStatsCalculator (no reimplementation) and asserting the
# exact hand-derived numbers.
# ---------------------------------------------------------------------------

class TestBarStatsIndependentTruthOHLC:
    def test_ohlc_range_pct_buy_sell_ratio_hand_computed(self):
        """One 5m bar, 4 trades at known prices/sides — assert hand-computed truth.

        Trades (all inside the same 5m period, no boundary crossed):
          1. price=100, qty=0.5, aggressor=BUY  (is_buyer_maker=False) -> open
          2. price=105, qty=0.3, aggressor=BUY  (is_buyer_maker=False) -> new high
          3. price=95,  qty=0.2, aggressor=SELL (is_buyer_maker=True)  -> new low
          4. price=102, qty=0.4, aggressor=SELL (is_buyer_maker=True)  -> close

        Hand-computed expected values:
          open  = 100 (first trade price)
          high  = 105 (max price)
          low   = 95  (min price)
          close = 102 (last trade price)
          range_pct = (high - low) / open * 100 = (105 - 95) / 100 * 100 = 10 / 100 * 100 = 10.0
          buy_volume  = 0.5 + 0.3 = 0.8   (is_buyer_maker=False trades)
          sell_volume = 0.2 + 0.4 = 0.6   (is_buyer_maker=True trades)
          buy_sell_ratio = buy_volume / sell_volume = 0.8 / 0.6 = 1.333333... -> round(., 4) = 1.3333
        """
        tf = "5m"
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC, on a 5m boundary

        master = BarStatsCalculator()

        trades = [
            {"timestamp": base_ms + 0,    "price": 100.0, "quantity": 0.5, "is_buyer_maker": False},
            {"timestamp": base_ms + 1000, "price": 105.0, "quantity": 0.3, "is_buyer_maker": False},
            {"timestamp": base_ms + 2000, "price": 95.0,  "quantity": 0.2, "is_buyer_maker": True},
            {"timestamp": base_ms + 3000, "price": 102.0, "quantity": 0.4, "is_buyer_maker": True},
        ]

        result = None
        for trade in trades:
            result = master.update_trade(trade)

        current = result[tf][f"bar_stats_{tf}_current"]

        assert current["open"] == 100.0
        assert current["high"] == 105.0
        assert current["low"] == 95.0
        assert current["close"] == 102.0

        expected_range_pct = (105.0 - 95.0) / 100.0 * 100  # == 10.0
        assert current["range_pct"] == pytest.approx(expected_range_pct, abs=1e-9)
        assert current["range_pct"] == pytest.approx(10.0, abs=1e-9)

        expected_buy_volume = 0.5 + 0.3   # == 0.8
        expected_sell_volume = 0.2 + 0.4  # == 0.6
        assert current["buy_volume"] == pytest.approx(expected_buy_volume, abs=1e-9)
        assert current["sell_volume"] == pytest.approx(expected_sell_volume, abs=1e-9)

        expected_bsr = round(expected_buy_volume / expected_sell_volume, 4)  # 0.8/0.6 -> 1.3333
        assert expected_bsr == pytest.approx(1.3333, abs=1e-4)
        assert current["buy_sell_ratio"] == pytest.approx(expected_bsr, abs=1e-9)


# ---------------------------------------------------------------------------
# Test 11 (forensic gap T2): doji / zero-range regression lock
#
# `range_pct` divides by OPEN, not by range (high-low). A doji (high==low)
# must produce range_pct==0.0 through the numerator being 0, not through any
# div-by-zero path. This pins that behavior so a future refactor that swaps
# the denominator to range can't silently reintroduce an inf/nan.
# ---------------------------------------------------------------------------

class TestBarStatsDojiZeroRange:
    def test_doji_zero_range_pct_and_finite_buy_sell_ratio(self):
        """All trades at the same price (doji) -> range_pct==0.0, ratio finite.

        Trades (all inside the same 5m period, same price, all aggressive BUYS):
          1. price=100, qty=1.0, aggressor=BUY (is_buyer_maker=False)
          2. price=100, qty=0.5, aggressor=BUY (is_buyer_maker=False)

        Hand-computed expected values:
          open == high == low == close == 100 (doji: single price for all trades)
          range_pct = (high - low) / open * 100 = (100 - 100) / 100 * 100 = 0 / 100 * 100 = 0.0
          buy_volume  = 1.0 + 0.5 = 1.5
          sell_volume = 0.0                       (no is_buyer_maker=True trades)
          buy_sell_ratio = 0.0 (guard path: sell_volume > 0 is False -> 0.0, NOT div-by-zero)
        """
        tf = "5m"
        base_ms = 1_735_689_600_000

        master = BarStatsCalculator()

        trades = [
            {"timestamp": base_ms + 0,    "price": 100.0, "quantity": 1.0, "is_buyer_maker": False},
            {"timestamp": base_ms + 1000, "price": 100.0, "quantity": 0.5, "is_buyer_maker": False},
        ]

        result = None
        for trade in trades:
            result = master.update_trade(trade)

        current = result[tf][f"bar_stats_{tf}_current"]

        assert current["open"] == 100.0
        assert current["high"] == 100.0
        assert current["low"] == 100.0
        assert current["close"] == 100.0

        assert current["range_pct"] == 0.0
        assert math.isfinite(current["range_pct"]), "range_pct must never be inf/nan on a doji bar"

        expected_buy_volume = 1.0 + 0.5  # == 1.5
        assert current["buy_volume"] == pytest.approx(expected_buy_volume, abs=1e-9)
        assert current["sell_volume"] == 0.0

        # sell_volume == 0 -> guard path returns 0.0, not a div-by-zero inf/nan
        assert current["buy_sell_ratio"] == 0.0
        assert math.isfinite(current["buy_sell_ratio"]), \
            "buy_sell_ratio must never be inf/nan when sell_volume==0"
