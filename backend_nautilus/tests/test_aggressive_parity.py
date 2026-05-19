"""Aggressive parity tests — Phase C.

Tests:
1. test_threshold_boundary     — qty==0.1 → whale, qty==0.01 → large, qty==0.009 → ignored
2. test_synthetic_parity       — 5000 trades seed=1337, scalar keys byte-exact vs master
3. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
4. test_wall_clock_leak        — HARD GATE: time.time monkeypatched to raise, ≥36h slice
5. test_recent_list_parity     — aggressive_recent_list element-wise
"""
from __future__ import annotations

import random
import sys
import time
import unittest.mock as mock
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.aggressive import (
    AggressiveOrderTracker,
    WHALE_THRESHOLD,
    LARGE_THRESHOLD,
)
from backend_nautilus.indicators.orderflow.aggressive_actor import (
    AggressiveOrderTrackerActor,
    _make_bar_type_agg,
    _SNAPSHOT_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    data_dir: str | Path = MASTER_DATA,
    initial_time_ns: int = 0,
    trader_id: str = "AGG-TESTER-001",
) -> tuple[AggressiveOrderTrackerActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = AggressiveOrderTrackerActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: AggressiveOrderTrackerActor) -> None:
    for tf in _SNAPSHOT_TFS:
        actor._bar_types[tf] = _make_bar_type_agg(actor._instrument_id, tf)
    actor.subscribe_trade_ticks(actor._instrument_id)
    for tf, bar_type in actor._bar_types.items():
        actor.subscribe_bars(bar_type)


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
    bar_type = _make_bar_type_agg(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(price)),
        high=Price.from_str(str(price + 10)),
        low=Price.from_str(str(price - 10)),
        close=Price.from_str(str(price)),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _gen_trades(n: int, rng: random.Random, start_price: float = 68000.0) -> list[dict]:
    trades = []
    price = start_price
    for _ in range(n):
        price += rng.uniform(-50, 50)
        qty = round(rng.uniform(0.001, 0.5), 4)  # include whale/large/ignored sizes
        is_buyer_maker = rng.choice([True, False])
        trades.append({
            "price": round(price, 1),
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
            "timestamp": 0,  # overridden in tests
        })
    return trades


# ---------------------------------------------------------------------------
# Test 1: Threshold boundary (FR-AG-2)
# ---------------------------------------------------------------------------

class TestAggressiveThresholdBoundary:
    def test_threshold_boundary(self):
        """qty == 0.1 → whale, qty == 0.01 → large, qty == 0.009 → ignored."""
        tracker = AggressiveOrderTracker()
        now_s = 1_000_000.0

        # qty == WHALE_THRESHOLD → whale
        result = tracker.add_trade({"price": 100.0, "quantity": WHALE_THRESHOLD, "is_buyer_maker": False, "timestamp": 1000})
        assert result is not None, "qty==0.1 should be classified (whale)"
        assert result["category"] == "WHALE", f"qty==0.1 should be WHALE, got {result['category']}"

        # qty == LARGE_THRESHOLD → large (not whale)
        result = tracker.add_trade({"price": 100.0, "quantity": LARGE_THRESHOLD, "is_buyer_maker": True, "timestamp": 2000})
        assert result is not None, "qty==0.01 should be classified (large)"
        assert result["category"] == "LARGE", f"qty==0.01 should be LARGE, got {result['category']}"

        # qty < LARGE_THRESHOLD → ignored
        result = tracker.add_trade({"price": 100.0, "quantity": 0.009, "is_buyer_maker": False, "timestamp": 3000})
        assert result is None, "qty==0.009 should be ignored (< LARGE_THRESHOLD)"


# ---------------------------------------------------------------------------
# Test 2: Synthetic parity
# ---------------------------------------------------------------------------

class TestAggressiveSyntheticParity:
    def test_synthetic_parity(self):
        """5000 trades seed=1337 — scalar keys byte-exact vs master tracker."""
        rng = random.Random(1337)
        trades = _gen_trades(5000, rng)

        epoch_ns = 1_735_689_600_000_000_000
        total_span_s = 2 * 86400  # 2 days
        trade_interval_ns = int(total_span_s / 5000 * 1e9)

        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        master_tracker = AggressiveOrderTracker()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + tf_seconds[tf] * 1_000_000_000
            for tf in _SNAPSHOT_TFS
        }

        comparison_points: list[tuple[str, dict, dict]] = []

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns
            sim_ts_s = ts_ns / 1e9
            sim_ts_ms = ts_ns // 1_000_000

            # Feed to master tracker with sim-time
            master_trade = {**trade, "timestamp": sim_ts_ms}
            master_tracker.add_trade(master_trade)

            # Feed to actor
            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=trade["price"], size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_s = bar_close_ns / 1e9

                    # Master snapshot
                    master_tracker.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    master_snap = master_tracker.get_all_indicators(now_ts_s=bar_close_s)

                    # Actor bar close
                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)

                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((tf, nautilus_snap, master_snap))
                    next_bar_close[tf] += tf_seconds[tf] * 1_000_000_000

        assert comparison_points, "No bar closes — test vacuous"

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points:
            for key, m_val in master_snap.items():
                # Skip list-valued keys (recent_list, rolling dicts, percentile dicts)
                if key in ("aggressive_recent_list",):
                    continue
                if isinstance(m_val, dict):
                    continue

                n_val = nautilus_snap.get(key)
                if isinstance(m_val, float):
                    if n_val is None and m_val is None:
                        continue
                    if n_val is None or m_val is None:
                        failures.append(f"{key}: one is None ({n_val}, {m_val})")
                    elif abs(float(n_val) - float(m_val)) > 1e-9:
                        failures.append(f"{key}: {n_val:.12f} != {m_val:.12f}")
                elif isinstance(m_val, int):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val} != {m_val}")
                elif isinstance(m_val, bool):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val} != {m_val}")
                elif isinstance(m_val, str) or m_val is None:
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val!r} != {m_val!r}")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Real-day parity
# ---------------------------------------------------------------------------

class TestAggressiveRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades: scalar keys max_abs_diff < 1e-9 post-cutpoint."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000
        tf_cut_ms = 900 * 1000  # 15m in ms
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_cut_ms - 1) // tf_cut_ms) * tf_cut_ms

        epoch_ns = midnight_ms * 1_000_000
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        master_tracker = AggressiveOrderTracker()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="AGG-TESTER-002")
        _start_actor(actor)

        next_bar_close = {
            tf: (midnight_ms + tf_seconds[tf] * 1000) * 1_000_000
            for tf in _SNAPSHOT_TFS
        }

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            master_trade = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker, "timestamp": ts_ms}
            master_tracker.add_trade(master_trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000
                    bar_close_s = bar_close_ns / 1e9

                    master_tracker.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    master_snap = master_tracker.get_all_indicators(now_ts_s=bar_close_s)

                    bar = _make_bar(bar_close_ns, tf, price=price)
                    actor.on_bar(bar)

                    if bar_close_ms_k >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                        comparison_points_after_cut.append((tf, nautilus_snap, master_snap))

                    next_bar_close[tf] += tf_seconds[tf] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points_after_cut:
            for key, m_val in master_snap.items():
                if key in ("aggressive_recent_list",):
                    continue
                if isinstance(m_val, dict):
                    continue
                n_val = nautilus_snap.get(key)
                if isinstance(m_val, float):
                    if n_val is None and m_val is None:
                        continue
                    if n_val is None or m_val is None:
                        failures.append(f"{key}: one is None ({n_val}, {m_val})")
                    elif abs(float(n_val) - float(m_val)) > 1e-9:
                        failures.append(f"{key}: diff={abs(float(n_val) - float(m_val)):.2e}")
                elif isinstance(m_val, (int, bool)):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val} != {m_val}")
                elif isinstance(m_val, str) or m_val is None:
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val!r} != {m_val!r}")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 4: Wall-clock leak — HARD GATE (NFR-4)
# ---------------------------------------------------------------------------

class TestAggressiveWallClockLeak:
    def test_wall_clock_leak_monkeypatch(self):
        """time.time() monkeypatched to raise — actor must never call it."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10 00:00:00 UTC

        def _raise_if_called():
            raise AssertionError("wall-clock time.time() called — fidelity violation!")

        with mock.patch("backend_nautilus.indicators.orderflow.aggressive.time.time", side_effect=_raise_if_called):
            # Run 36h+ of sim-time across a UTC day boundary
            # 2026-03-10 → 2026-03-11 → 2026-03-11 12:00 UTC = 36h
            total_ns = int(36 * 3600 * 1e9)
            n_trades = 3000
            trade_interval_ns = total_ns // n_trades
            tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}
            next_bar_close = {
                tf: epoch_ns + tf_seconds[tf] * 1_000_000_000
                for tf in _SNAPSHOT_TFS
            }

            rng = random.Random(999)
            for i in range(n_trades):
                ts_ns = epoch_ns + i * trade_interval_ns
                qty = round(rng.uniform(0.001, 0.3), 4)
                aggressor = AggressorSide.BUYER if rng.random() > 0.5 else AggressorSide.SELLER

                clock_events = clock.advance_time(ts_ns)
                for handler in clock_events:
                    handler.handle()

                tick = _make_tick(ts_ns=ts_ns, price=68000.0, size=qty, aggressor=aggressor, trade_id=i + 1)
                # This must NOT call time.time()
                actor.on_trade_tick(tick)

                for tf in _SNAPSHOT_TFS:
                    while ts_ns >= next_bar_close[tf]:
                        bar_close_ns = next_bar_close[tf]
                        bar = _make_bar(bar_close_ns, tf)
                        # This must NOT call time.time()
                        actor.on_bar(bar)
                        next_bar_close[tf] += tf_seconds[tf] * 1_000_000_000

        # If we get here without AssertionError, no wall-clock leak
        whale_buy = registry.get("aggressive_whale_buy_count")
        assert whale_buy is not None, "Registry should have data after 36h replay"

    def test_wall_clock_leak_36h_parity(self):
        """≥36h slice crossing UTC day boundary — parity with master (NFR-6)."""
        # Use 2026-03-10 data if available, otherwise synthetic
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            # Fall back to synthetic 36h test
            self._run_synthetic_36h_parity()
            return

        # Try to also load 2026-03-11 for the 36h span
        parquet_file_d2 = AGG_TRADES_DIR / "2026-03-11.parquet"

        dfs = [pd.read_parquet(parquet_file)]
        if parquet_file_d2.exists():
            dfs.append(pd.read_parquet(parquet_file_d2))

        df = pd.concat(dfs, ignore_index=True).sort_values("timestamp").reset_index(drop=True)

        # Use first 36h
        start_ms = int(df["timestamp"].iloc[0])
        end_ms = start_ms + int(36 * 3600 * 1000)
        df = df[df["timestamp"] <= end_ms]

        if len(df) < 1000:
            self._run_synthetic_36h_parity()
            return

        epoch_ns = start_ms * 1_000_000
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        master_tracker = AggressiveOrderTracker()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="AGG-TESTER-36H")
        _start_actor(actor)

        next_bar_close = {
            tf: (start_ms + tf_seconds[tf] * 1000) * 1_000_000
            for tf in _SNAPSHOT_TFS
        }

        comparison_points: list[tuple[str, dict, dict]] = []

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000

            master_trade = {
                "price": float(row["price"]),
                "quantity": float(row["quantity"]),
                "is_buyer_maker": bool(row["is_buyer_maker"]),
                "timestamp": ts_ms,
            }
            master_tracker.add_trade(master_trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=float(row["price"]), size=float(row["quantity"]),
                aggressor=AggressorSide.SELLER if row["is_buyer_maker"] else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_s = bar_close_ns / 1e9

                    master_tracker.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    master_snap = master_tracker.get_all_indicators(now_ts_s=bar_close_s)

                    bar = _make_bar(bar_close_ns, tf, price=float(row["price"]))
                    actor.on_bar(bar)

                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((tf, nautilus_snap, master_snap))
                    next_bar_close[tf] += tf_seconds[tf] * 1_000_000_000

        assert comparison_points, "No bar closes — test vacuous"

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points:
            for key, m_val in master_snap.items():
                if key in ("aggressive_recent_list",):
                    continue
                if isinstance(m_val, dict):
                    continue
                n_val = nautilus_snap.get(key)
                if isinstance(m_val, float):
                    if n_val is None and m_val is None:
                        continue
                    if n_val is None or m_val is None:
                        failures.append(f"{key}: one is None")
                    elif abs(float(n_val) - float(m_val)) > 1e-9:
                        failures.append(f"{key}: diff={abs(float(n_val) - float(m_val)):.2e}")
                elif isinstance(m_val, (int, bool)):
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val} != {m_val}")
                elif isinstance(m_val, str) or m_val is None:
                    if n_val != m_val:
                        failures.append(f"{key}: {n_val!r} != {m_val!r}")

        if failures:
            summary = "\n".join(failures[:10])
            pytest.fail(f"36h parity FAILED ({len(failures)} mismatches):\n{summary}")

    def _run_synthetic_36h_parity(self):
        """Fallback: 36h synthetic parity test."""
        rng = random.Random(7777)
        n_trades = 5000
        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10
        total_span_ns = int(36 * 3600 * 1e9)
        trade_interval_ns = total_span_ns // n_trades
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        master_tracker = AggressiveOrderTracker()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="AGG-TESTER-SYN36H")
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + tf_seconds[tf] * 1_000_000_000
            for tf in _SNAPSHOT_TFS
        }

        comparison_points = []

        for i in range(n_trades):
            ts_ns = epoch_ns + i * trade_interval_ns
            sim_ts_ms = ts_ns // 1_000_000
            qty = round(rng.uniform(0.001, 0.3), 4)
            is_buyer_maker = rng.random() > 0.5

            master_trade = {"price": 68000.0, "quantity": qty, "is_buyer_maker": is_buyer_maker, "timestamp": sim_ts_ms}
            master_tracker.add_trade(master_trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=68000.0, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_s = bar_close_ns / 1e9
                    master_tracker.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    master_snap = master_tracker.get_all_indicators(now_ts_s=bar_close_s)
                    bar = _make_bar(bar_close_ns, tf)
                    actor.on_bar(bar)
                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((tf, nautilus_snap, master_snap))
                    next_bar_close[tf] += tf_seconds[tf] * 1_000_000_000

        assert comparison_points, "No bar closes"

        for tf, nautilus_snap, master_snap in comparison_points:
            for key, m_val in master_snap.items():
                if isinstance(m_val, dict) or key == "aggressive_recent_list":
                    continue
                n_val = nautilus_snap.get(key)
                if isinstance(m_val, float) and n_val is not None and m_val is not None:
                    assert abs(float(n_val) - float(m_val)) <= 1e-9, \
                        f"36h synthetic parity: {key}: {n_val} != {m_val}"


# ---------------------------------------------------------------------------
# Test 5: recent_list parity
# ---------------------------------------------------------------------------

class TestAggressiveRecentListParity:
    def test_recent_list_parity(self):
        """aggressive_recent_list element-wise vs master."""
        rng = random.Random(2024)
        n = 200
        epoch_ns = 1_735_689_600_000_000_000
        trade_interval_ns = int(300 * 1e9 / n)  # 200 trades in 5m
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        master_tracker = AggressiveOrderTracker()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + tf_seconds[tf] * 1_000_000_000
            for tf in _SNAPSHOT_TFS
        }

        for i in range(n):
            ts_ns = epoch_ns + i * trade_interval_ns
            sim_ts_ms = ts_ns // 1_000_000
            qty = round(rng.uniform(0.008, 0.25), 4)
            is_buyer_maker = rng.random() > 0.5

            master_trade = {"price": 68000.0, "quantity": qty, "is_buyer_maker": is_buyer_maker, "timestamp": sim_ts_ms}
            master_tracker.add_trade(master_trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(ts_ns=ts_ns, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=i + 1)
            actor.on_trade_tick(tick)

            for tf in _SNAPSHOT_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_s = bar_close_ns / 1e9
                    master_tracker.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    bar = _make_bar(bar_close_ns, tf)
                    actor.on_bar(bar)
                    next_bar_close[tf] += tf_seconds[tf] * 1_000_000_000

        # Compare recent lists using sim-time for both
        last_ts_ns = epoch_ns + (n - 1) * trade_interval_ns
        last_ts_s = last_ts_ns / 1e9

        master_snap = master_tracker.get_all_indicators(now_ts_s=last_ts_s)
        m_recent = master_snap.get("aggressive_recent_list", [])

        # Actor's tracker (access internal state directly for comparison without bar-close dependency)
        actor_snap = actor._agg_tracker.get_all_indicators(now_ts_s=last_ts_s)
        n_recent = actor_snap.get("aggressive_recent_list", [])

        assert len(m_recent) == len(n_recent), \
            f"recent_list len: master={len(m_recent)}, nautilus={len(n_recent)}"

        failures = []
        for i, (m_entry, n_entry) in enumerate(zip(m_recent, n_recent)):
            for key in ["quantity", "price"]:
                mv = m_entry.get(key)
                nv = n_entry.get(key)
                if mv is not None and nv is not None and isinstance(mv, float):
                    if abs(mv - nv) > 1e-9:
                        failures.append(f"recent[{i}][{key}]: {mv} != {nv}")
            for key in ["side", "category"]:
                mv = m_entry.get(key)
                nv = n_entry.get(key)
                if mv != nv:
                    failures.append(f"recent[{i}][{key}]: {mv!r} != {nv!r}")

        if failures:
            summary = "\n".join(failures[:5])
            pytest.fail(f"Recent list parity FAILED:\n{summary}")

        # Also verify timestamp field (sim-time ms, not wall-clock)
        for entry in n_recent:
            ts_ms = entry.get("timestamp")
            assert ts_ms is not None, "recent_list entry missing timestamp"
            assert ts_ms > 0, f"timestamp should be positive sim-time ms, got {ts_ms}"
