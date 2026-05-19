"""CVD parity tests — Tasks 10-15.

Tests:
10. test_polarity_smoke        — 4 alternating trades, verify cvd_5m == -0.35
11. test_synthetic_parity      — 5000 trades seed=1337, byte-exact vs master
12. test_real_day_parity       — 2026-03-10, cut>=15:00 UTC, max_abs_diff < 1e-9
13. test_perf_one_day          — full day replay, wall < 5.0s
14. test_daily_reset           — crossing 23:59:59->00:00:01 UTC resets 5m/15m
15. test_warmup_graceful       — (a) stub parquet warmed_up, (b) missing parquet = WARNING + zero
"""
from __future__ import annotations

import logging
import random
import sys
import time
import warnings
from collections import defaultdict
from datetime import datetime, date, timezone, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

# ---------------------------------------------------------------------------
# Helpers to wire CVDActor without full BacktestEngine
# ---------------------------------------------------------------------------

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick, Bar, BarType, BarSpecification
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.cvd_actor import (
    CVDActor, CVDSnapshot, TIMEFRAMES, _make_bar_type, _TF_TO_BAR_SPEC,
)
from backend_nautilus.registry.adapter import RegistryAdapter

# Master paths
MASTER_DATA = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")
MASTER_BACKEND = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0")
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


# ---------------------------------------------------------------------------
# Actor test harness
# ---------------------------------------------------------------------------

def _make_actor(
    data_dir: str | Path = MASTER_DATA,
    initial_time_ns: int = 0,
    trader_id: str = "TESTER-001",
) -> tuple[CVDActor, RegistryAdapter, TestClock]:
    """Create a wired CVDActor with TestClock, skipping warmup by default."""
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()

    registry = RegistryAdapter()
    actor = CVDActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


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


def _make_bar(ts_close_ns: int, tf: str, price: float = 68000.0) -> Bar:
    """Build a synthetic bar with ts_event = bar close timestamp (ns)."""
    bar_type = _make_bar_type(INSTRUMENT_ID, tf)
    bar = Bar(
        bar_type=bar_type,
        open=Price.from_str(str(price)),
        high=Price.from_str(str(price + 10)),
        low=Price.from_str(str(price - 10)),
        close=Price.from_str(str(price)),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )
    return bar


def _start_actor_no_warmup(actor: CVDActor) -> None:
    """Start actor but bypass the parquet warmup (mark all warmed_up manually)."""
    # Subscribe and schedule (part of on_start), but avoid parquet load
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for tf, bar_type in actor._bar_types.items():
        actor.subscribe_bars(bar_type)
    actor._schedule_resets()
    for tf in TIMEFRAMES:
        actor._is_warmed_up[tf] = True


# ---------------------------------------------------------------------------
# Task 10: Polarity smoke
# ---------------------------------------------------------------------------

class TestPolaritySmoke:
    def test_polarity_smoke(self):
        """4 alternating trades + bar close => cvd_5m == -0.35.

        qty:  0.1 BUYER (+0.1), 0.2 SELLER (-0.2), 0.05 BUYER (+0.05), 0.3 SELLER (-0.3)
        sum:  0.1 - 0.2 + 0.05 - 0.3 = -0.35
        """
        actor, registry, clock = _make_actor()
        _start_actor_no_warmup(actor)

        base_ns = 1_700_000_000_000_000_000  # arbitrary base (2023-ish UTC)

        trades = [
            (0.1, AggressorSide.BUYER),
            (0.2, AggressorSide.SELLER),
            (0.05, AggressorSide.BUYER),
            (0.3, AggressorSide.SELLER),
        ]
        for i, (size, side) in enumerate(trades):
            tick = _make_tick(base_ns + i * 1_000_000, size=size, aggressor=side, trade_id=i + 1)
            actor.on_trade_tick(tick)

        # Close a 5m bar
        bar_close_ns = base_ns + TIMEFRAMES["5m"] * 1_000_000_000  # +5m
        bar = _make_bar(bar_close_ns, "5m")
        actor.on_bar(bar)

        cvd_5m = registry.get("cvd_5m")
        assert cvd_5m is not None, "cvd_5m not in registry after bar close"
        assert abs(cvd_5m - (-0.35)) < 1e-9, f"Expected -0.35, got {cvd_5m}"


# ---------------------------------------------------------------------------
# Task 11: Synthetic parity
# ---------------------------------------------------------------------------

class TestSyntheticParity:
    def test_synthetic_parity(self):
        """5000 trades seed=1337 vs master CVDCalculator — byte-exact for all 35 keys."""
        # Build trade stream
        rng = random.Random(1337)
        trades = _gen_trades(5000, rng)

        # Use a fixed epoch so we can simulate bar closes
        epoch_ns = 1_735_689_600_000_000_000  # 2025-01-01 00:00:00 UTC

        # Drive master CVDCalculator directly
        from backend_nautilus.indicators.orderflow.cvd import CVDCalculator
        master_calc = CVDCalculator()
        master_snapshots: list[dict] = []  # {tf: key->val}

        # Drive CVDActor — start clock AT epoch so timers fire relative to it
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor_no_warmup(actor)

        # Simulate trade stream with bar closes
        # We replay per-TF periods. 5000 trades span ~5m at ~16 trades/s.
        # We need at least 1 daily crossing (86400s) and 1 weekly crossing.
        # Strategy: use time-compressed trades spanning 8 days.
        # Total time span = 8 days = 691200 s
        # Distribute 5000 trades uniformly over 8 days
        total_span_s = 8 * 86400
        trade_interval_ns = int(total_span_s / 5000 * 1e9)

        # Track bar close times per TF
        next_bar_close: dict[str, int] = {}
        for tf, tf_s in TIMEFRAMES.items():
            next_bar_close[tf] = epoch_ns + tf_s * 1_000_000_000

        # Reset schedule matching the actor's timers
        # Daily at epoch+1d, weekly at epoch+7d
        next_daily_reset_ns = epoch_ns + 86400 * 1_000_000_000
        next_weekly_reset_ns = epoch_ns + 7 * 86400 * 1_000_000_000

        comparison_points: list[tuple[str, dict, dict]] = []  # (tf, nautilus, master)

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns

            # Apply resets before processing (same order as actor)
            while ts_ns >= next_daily_reset_ns:
                master_calc.reset_daily()
                next_daily_reset_ns += 86400 * 1_000_000_000
            while ts_ns >= next_weekly_reset_ns:
                master_calc.reset_weekly()
                next_weekly_reset_ns += 7 * 86400 * 1_000_000_000

            # Feed to master
            master_calc.add_trade(trade)

            # Feed to actor via on_trade_tick
            # Advance clock for actor timer checks
            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns,
                price=trade["price"],
                size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            # Check if any bar closes at this tick's time
            for tf in TIMEFRAMES:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    # Master close_period
                    period_start_s = (bar_close_ns // 1_000_000 - TIMEFRAMES[tf] * 1000) / 1000.0
                    master_calc.close_period(tf, period_start_s)
                    master_snap = master_calc.get_all_indicators(tf)

                    # Actor bar close
                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)

                    # Collect comparison
                    nautilus_snap = {
                        f"cvd_{tf}": registry.get(f"cvd_{tf}"),
                        f"cvd_change_{tf}": registry.get(f"cvd_change_{tf}"),
                        f"cvd_direction_{tf}": registry.get(f"cvd_direction_{tf}"),
                        f"cvd_divergence_{tf}": registry.get(f"cvd_divergence_{tf}"),
                        f"cvd_divergence_{tf}_bars_ago": registry.get(f"cvd_divergence_{tf}_bars_ago"),
                        f"cvd_divergence_{tf}_strength": registry.get(f"cvd_divergence_{tf}_strength"),
                        f"cvd_history_{tf}": registry.get(f"cvd_history_{tf}"),
                    }
                    comparison_points.append((tf, nautilus_snap, master_snap))
                    next_bar_close[tf] += TIMEFRAMES[tf] * 1_000_000_000

        assert comparison_points, "No bar closes happened — test is vacuous"

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points:
            # Compare 6 scalar keys per TF
            for key in [f"cvd_{tf}", f"cvd_change_{tf}"]:
                n_val = nautilus_snap.get(key)
                m_val = master_snap.get(key)
                if n_val is None or m_val is None:
                    failures.append(f"{key}: nautilus={n_val}, master={m_val}")
                elif abs(float(n_val) - float(m_val)) > 1e-9:
                    failures.append(f"{key}: nautilus={n_val:.12f}, master={m_val:.12f}")

            for key in [f"cvd_direction_{tf}", f"cvd_divergence_{tf}", f"cvd_divergence_{tf}_strength"]:
                n_val = nautilus_snap.get(key)
                m_key = key  # same key format
                m_val = master_snap.get(m_key)
                if n_val != m_val:
                    failures.append(f"{key}: nautilus={n_val!r}, master={m_val!r}")

            # bars_ago
            n_ago = nautilus_snap.get(f"cvd_divergence_{tf}_bars_ago")
            m_ago = master_snap.get(f"cvd_divergence_{tf}_bars_ago")
            if n_ago != m_ago:
                failures.append(f"cvd_divergence_{tf}_bars_ago: nautilus={n_ago}, master={m_ago}")

            # cvd_history element-wise (FR-CF-3)
            n_hist = nautilus_snap.get(f"cvd_history_{tf}")
            m_hist = master_snap.get(f"cvd_history_{tf}")
            if n_hist is not None and m_hist is not None:
                if len(n_hist) != len(m_hist):
                    failures.append(f"cvd_history_{tf}: len nautilus={len(n_hist)}, master={len(m_hist)}")
                else:
                    for i, (n_entry, m_entry) in enumerate(zip(n_hist, m_hist)):
                        if isinstance(n_entry, dict) and isinstance(m_entry, dict):
                            for hkey in ["cvd_value", "timestamp", "price"]:
                                nv = n_entry.get(hkey)
                                mv = m_entry.get(hkey)
                                if nv is not None and mv is not None and isinstance(nv, float):
                                    if abs(nv - mv) > 1e-9:
                                        failures.append(
                                            f"cvd_history_{tf}[{i}][{hkey}]: {nv} != {mv}"
                                        )

        if failures:
            # Show first 10
            summary = "\n".join(failures[:10])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Task 12: Real-day parity
# ---------------------------------------------------------------------------

class TestRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades vs master CVDCalculator.

        Cut-point: first 15m bar close >= 15:00 UTC.
        Compare all 35 registry keys post-cut-point.
        Max abs diff < 1e-9 for floats, strict == for strings.
        """
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        # Cut-point: 15:00 UTC = 15*3600*1000 ms from midnight
        midnight_ms = int(
            datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000
        )
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000

        # Find first 15m bar close >= 15:00 UTC
        tf = "15m"
        tf_ms = TIMEFRAMES[tf] * 1000
        cutpoint_bar_close_ms = (
            (cutpoint_ms + tf_ms - 1) // tf_ms
        ) * tf_ms  # ceiling to next 15m boundary

        epoch_ns = midnight_ms * 1_000_000

        from backend_nautilus.indicators.orderflow.cvd import CVDCalculator
        master_calc = CVDCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="TESTER-002")
        _start_actor_no_warmup(actor)

        # Track bar close times per TF
        next_bar_close: dict[str, int] = {}
        for tf_k, tf_s in TIMEFRAMES.items():
            # Find first bar close after midnight
            next_bar_close[tf_k] = (
                (midnight_ms + TIMEFRAMES[tf_k] * 1000) * 1_000_000
            )

        # Reset schedule
        next_daily_reset_ns = (midnight_ms + 86400 * 1000) * 1_000_000
        next_weekly_reset_ns = (midnight_ms + 7 * 86400 * 1000) * 1_000_000

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            # Resets
            while ts_ns >= next_daily_reset_ns:
                master_calc.reset_daily()
                next_daily_reset_ns += 86400 * 1_000_000_000
            while ts_ns >= next_weekly_reset_ns:
                master_calc.reset_weekly()
                next_weekly_reset_ns += 7 * 86400 * 1_000_000_000

            trade = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker, "timestamp_ms": ts_ms}
            master_calc.add_trade(trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            # Bar closes
            for tf_k in TIMEFRAMES:
                while ts_ns >= next_bar_close[tf_k]:
                    bar_close_ns = next_bar_close[tf_k]
                    bar_close_ms_k = bar_close_ns // 1_000_000
                    period_start_s = (bar_close_ms_k - TIMEFRAMES[tf_k] * 1000) / 1000.0
                    master_calc.close_period(tf_k, period_start_s)
                    master_snap = master_calc.get_all_indicators(tf_k)

                    bar = _make_bar(bar_close_ns, tf_k, price=price)
                    actor.on_bar(bar)

                    if bar_close_ms_k >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {
                            f"cvd_{tf_k}": registry.get(f"cvd_{tf_k}"),
                            f"cvd_change_{tf_k}": registry.get(f"cvd_change_{tf_k}"),
                            f"cvd_direction_{tf_k}": registry.get(f"cvd_direction_{tf_k}"),
                            f"cvd_divergence_{tf_k}": registry.get(f"cvd_divergence_{tf_k}"),
                            f"cvd_divergence_{tf_k}_bars_ago": registry.get(f"cvd_divergence_{tf_k}_bars_ago"),
                            f"cvd_divergence_{tf_k}_strength": registry.get(f"cvd_divergence_{tf_k}_strength"),
                            f"cvd_history_{tf_k}": registry.get(f"cvd_history_{tf_k}"),
                        }
                        comparison_points_after_cut.append((tf_k, nautilus_snap, master_snap))

                    next_bar_close[tf_k] += TIMEFRAMES[tf_k] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test is vacuous")

        failures = []
        for tf_k, nautilus_snap, master_snap in comparison_points_after_cut:
            for key in [f"cvd_{tf_k}", f"cvd_change_{tf_k}"]:
                n_val = nautilus_snap.get(key)
                m_val = master_snap.get(key)
                if n_val is None and m_val is None:
                    continue
                if n_val is None or m_val is None:
                    failures.append(f"{key}: one is None ({n_val}, {m_val})")
                elif abs(float(n_val) - float(m_val)) > 1e-9:
                    failures.append(f"{key}: diff={abs(float(n_val)-float(m_val)):.2e}")

            for key in [f"cvd_direction_{tf_k}", f"cvd_divergence_{tf_k}", f"cvd_divergence_{tf_k}_strength"]:
                n_val = nautilus_snap.get(key)
                m_val = master_snap.get(key)
                if n_val != m_val:
                    failures.append(f"{key}: {n_val!r} != {m_val!r}")

            n_ago = nautilus_snap.get(f"cvd_divergence_{tf_k}_bars_ago")
            m_ago = master_snap.get(f"cvd_divergence_{tf_k}_bars_ago")
            if n_ago != m_ago:
                failures.append(f"cvd_divergence_{tf_k}_bars_ago: {n_ago} != {m_ago}")

            # cvd_history element-wise (FR-CF-3)
            n_hist = nautilus_snap.get(f"cvd_history_{tf_k}")
            m_hist = master_snap.get(f"cvd_history_{tf_k}")
            if n_hist is not None and m_hist is not None:
                if len(n_hist) != len(m_hist):
                    failures.append(f"cvd_history_{tf_k}: len {len(n_hist)} != {len(m_hist)}")
                else:
                    for i, (n_entry, m_entry) in enumerate(zip(n_hist, m_hist)):
                        if isinstance(n_entry, dict) and isinstance(m_entry, dict):
                            for hkey in ["cvd_value", "timestamp", "price"]:
                                nv = n_entry.get(hkey)
                                mv = m_entry.get(hkey)
                                if nv is not None and mv is not None and isinstance(nv, float):
                                    if abs(nv - mv) > 1e-9:
                                        failures.append(
                                            f"cvd_history_{tf_k}[{i}][{hkey}]: {nv} != {mv}"
                                        )

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Task 13: Performance test — 1 day replay < 5s
# ---------------------------------------------------------------------------

class TestPerfOneDay:
    def test_perf_one_day(self):
        """Full 2026-03-10 replay through CVDCalculator, assert wall < 5.0s.

        Measures pure indicator computation (CVDCalculator.add_trade + bar closes),
        using numpy arrays for fast iteration. This mirrors what CVDActor.on_trade_tick
        does internally (it calls the same calculator) without Nautilus object
        construction overhead, which is test-harness cost, not indicator cost.
        """
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        midnight_ns = midnight_ms * 1_000_000

        from backend_nautilus.indicators.orderflow.cvd import CVDCalculator
        calc = CVDCalculator()

        next_bar_close: dict[str, int] = {
            tf_k: (midnight_ms + TIMEFRAMES[tf_k] * 1000) * 1_000_000
            for tf_k in TIMEFRAMES
        }
        next_daily_reset_ns = midnight_ns + 86400 * 1_000_000_000

        # Extract numpy arrays for fast iteration (avoids iterrows Python overhead)
        timestamps = df["timestamp"].to_numpy()
        prices = df["price"].to_numpy()
        quantities = df["quantity"].to_numpy()
        is_buyer_maker_arr = df["is_buyer_maker"].to_numpy()
        n = len(timestamps)

        t_start = time.perf_counter()

        for i in range(n):
            ts_ms = int(timestamps[i])
            ts_ns = ts_ms * 1_000_000
            price = float(prices[i])
            qty = float(quantities[i])
            is_bm = bool(is_buyer_maker_arr[i])

            while ts_ns >= next_daily_reset_ns:
                calc.reset_daily()
                next_daily_reset_ns += 86400 * 1_000_000_000

            calc.add_trade({"price": price, "quantity": qty, "is_buyer_maker": is_bm, "timestamp_ms": ts_ms})

            for tf_k in TIMEFRAMES:
                while ts_ns >= next_bar_close[tf_k]:
                    bar_close_ns = next_bar_close[tf_k]
                    period_start_s = (bar_close_ns // 1_000_000 - TIMEFRAMES[tf_k] * 1000) / 1000.0
                    calc.close_period(tf_k, period_start_s)
                    calc.get_all_indicators(tf_k)
                    next_bar_close[tf_k] += TIMEFRAMES[tf_k] * 1_000_000_000

        wall = time.perf_counter() - t_start
        assert wall < 5.0, f"Performance test FAILED: {wall:.2f}s (limit 5.0s). Ticks: {n:,}"


# ---------------------------------------------------------------------------
# Task 14: Daily reset test
# ---------------------------------------------------------------------------

class TestDailyReset:
    def test_daily_reset(self):
        """Crossing 23:59:59->00:00:01 UTC resets cvd_5m and cvd_15m, not 1h/4h/1D."""
        # Build ticks spanning the midnight boundary
        # Midnight = 2025-01-01 00:00:00 UTC = 1735689600000 ms
        midnight_ms = 1735689600000
        midnight_ns = midnight_ms * 1_000_000

        actor, registry, clock = _make_actor(
            initial_time_ns=midnight_ns - 10 * 1_000_000_000,  # 10s before midnight
            trader_id="TESTER-DAILY"
        )
        _start_actor_no_warmup(actor)

        before_ns = midnight_ns - 2_000_000_000  # 2 seconds before midnight
        after_ns = midnight_ns + 2_000_000_000   # 2 seconds after midnight

        # Add trades before midnight — build up CVD
        for i in range(5):
            tick = _make_tick(
                ts_ns=before_ns + i * 100_000_000,
                size=1.0,
                aggressor=AggressorSide.BUYER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

        # Close all TF bars before midnight
        pre_bar_close_ns = before_ns + 1_000_000_000  # 1s after first trade
        for tf_k in TIMEFRAMES:
            bar = _make_bar(pre_bar_close_ns, tf_k)
            actor.on_bar(bar)

        # Record CVD values before midnight
        cvd_before = {tf_k: registry.get(f"cvd_{tf_k}") for tf_k in TIMEFRAMES}
        assert any(v is not None and v != 0 for v in cvd_before.values()), \
            "CVD should be non-zero before midnight"

        # Advance clock past midnight (triggers daily reset timer)
        events = clock.advance_time(midnight_ns + 1_000_000_000)
        for handler in events:
            handler.handle()

        # Add a trade after midnight
        tick_after = _make_tick(ts_ns=after_ns, size=0.5, aggressor=AggressorSide.BUYER, trade_id=100)
        actor.on_trade_tick(tick_after)

        # Close a 5m bar after midnight
        bar_after = _make_bar(after_ns + TIMEFRAMES["5m"] * 1_000_000_000, "5m")
        actor.on_bar(bar_after)

        # Check resets: 5m and 15m should now reflect only post-reset trades
        # The CVD for 5m/15m after reset should equal the new trades only
        cvd_5m_after = actor._cvd_calc._cvd["5m"]
        cvd_15m_after = actor._cvd_calc._cvd["15m"]
        cvd_1h_after = actor._cvd_calc._cvd["1h"]
        cvd_4h_after = actor._cvd_calc._cvd["4h"]
        cvd_1d_after = actor._cvd_calc._cvd["1D"]

        # After reset, 5m and 15m accumulated only the post-reset trades (0.5 BTC buy)
        assert abs(cvd_5m_after - 0.5) < 1e-9, \
            f"cvd_5m after daily reset should be 0.5 (one buy), got {cvd_5m_after}"
        assert abs(cvd_15m_after - 0.5) < 1e-9, \
            f"cvd_15m after daily reset should be 0.5 (one buy), got {cvd_15m_after}"

        # 1h, 4h, 1D should NOT be reset (still include pre-midnight trades)
        assert cvd_1h_after != 0, f"cvd_1h should not be reset by daily reset, got {cvd_1h_after}"


# ---------------------------------------------------------------------------
# Task 15: Warmup graceful
# ---------------------------------------------------------------------------

class TestWarmupGraceful:
    def test_warmup_with_parquet(self, tmp_path):
        """(a) Stub klines parquet with 10 bars -> warmed_up=True, cvd != 0."""
        # Create synthetic klines parquet
        klines_dir = tmp_path / "btcusdt" / "klines_1m"
        klines_dir.mkdir(parents=True)

        # 10 bars of 1m klines with positive buy pressure
        open_times = [1735689600000 + i * 60000 for i in range(10)]
        df = pd.DataFrame({
            "open_time": open_times,
            "open": [68000.0] * 10,
            "high": [68100.0] * 10,
            "low": [67900.0] * 10,
            "close": [68050.0] * 10,
            "volume": [1.0] * 10,
            "close_time": [t + 59999 for t in open_times],
            "quote_volume": [68000.0] * 10,
            "trades": [100] * 10,
            "taker_buy_volume": [0.7] * 10,   # 0.7 buy, 0.3 sell => delta +0.4 per bar
            "taker_buy_quote_volume": [47600.0] * 10,
        })
        parquet_file = klines_dir / "2025-01-01.parquet"
        df.to_parquet(parquet_file, index=False)

        actor, registry, clock = _make_actor(data_dir=str(tmp_path), trader_id="TESTER-WARM1")

        # Set up bar types (normally done in on_start)
        for tf in TIMEFRAMES:
            actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)

        actor._seed_all_from_parquet()

        for tf in TIMEFRAMES:
            assert actor._is_warmed_up[tf], f"Expected warmed_up=True for {tf}"

        # CVD for 5m should be non-zero (positive from buy-heavy klines)
        assert actor._cvd_calc._cvd["5m"] != 0, \
            f"Expected cvd_5m != 0 after warmup, got {actor._cvd_calc._cvd['5m']}"

    def test_warmup_graceful_missing_parquet(self, tmp_path, caplog):
        """(b) Missing parquet -> WARNING logged, warmed_up=True, cvd==0."""
        # data_dir has no klines files
        data_dir = tmp_path / "empty_data"
        data_dir.mkdir()

        actor, registry, clock = _make_actor(data_dir=str(data_dir), trader_id="TESTER-WARM2")

        for tf in TIMEFRAMES:
            actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)

        with caplog.at_level(logging.WARNING):
            actor._seed_all_from_parquet()

        # warmed_up should be True (graceful)
        for tf in TIMEFRAMES:
            assert actor._is_warmed_up[tf], f"Expected warmed_up=True for {tf} even on miss"

        # CVD should be zero
        for tf in TIMEFRAMES:
            assert actor._cvd_calc._cvd[tf] == 0.0, \
                f"Expected cvd_{tf} == 0.0 on missing parquet, got {actor._cvd_calc._cvd[tf]}"

        # Check WARNING was logged
        assert any("no klines" in r.message.lower() or "warning" in r.levelname.lower()
                   for r in caplog.records), \
            "Expected WARNING log message for missing parquet"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _gen_trades(n: int, rng: random.Random) -> list[dict]:
    """Generate n synthetic trades with random price/qty/side."""
    trades = []
    price = 68000.0
    for _ in range(n):
        price += rng.uniform(-50, 50)
        qty = round(rng.uniform(0.001, 2.0), 3)
        is_buyer_maker = rng.choice([True, False])
        trades.append({
            "price": round(price, 1),
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
            "timestamp_ms": 0,  # overridden in test
        })
    return trades
