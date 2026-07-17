"""Aggressive parity tests — Phase C.

Tests:
1. test_threshold_boundary     — qty==0.1 → whale, qty==0.01 → large, qty==0.009 → ignored
2. test_synthetic_parity       — 5000 trades seed=1337, scalar keys byte-exact vs master
3. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
4. test_wall_clock_leak        — HARD GATE: time.time monkeypatched to raise, ≥36h slice
5. test_recent_list_parity     — aggressive_recent_list element-wise
6. test_whale_ratio_zero_passive        — forensic audit T1: 0.0 guard, finite
7. test_percentile_cross_engine_parity  — forensic audit T2: dict keys byte-exact legacy vs Nautilus
8. test_buffer_cap_pinned               — forensic audit T3: pins current 5000 cap (documented drift)
"""
from __future__ import annotations

import math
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
    WHALE_PURE_SIDE_RATIO,
)
from backend_nautilus.indicators.orderflow.aggressive_actor import (
    AggressiveOrderTrackerActor,
    _make_bar_type_agg,
    _SNAPSHOT_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter
from backend.indicators.orderflow.aggressive import (
    AggressiveOrderTracker as LegacyAggressiveOrderTracker,
)

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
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


# ---------------------------------------------------------------------------
# Test 6: whale_ratio zero-passive guard (forensic audit T1)
# ---------------------------------------------------------------------------

class TestAggressiveWhaleRatioZeroPassive:
    def test_whale_ratio_zero_passive(self):
        """Only whale BUYs, zero whale SELLs → whale_ratio == WHALE_PURE_SIDE_RATIO, finite.

        PASS 2 fix: the old guard collapsed a pure-BUY-side tape (the
        strongest possible bullish read) onto the exact same 0.0 as "no
        whale activity at all" — see `WHALE_PURE_SIDE_RATIO`'s docstring in
        aggressive.py. This test now pins the CORRECTED contract: a
        pure-buy-side tape must be finite (no ZeroDivisionError/inf/inf-JSON
        crash) AND distinguishable from the true-neutral zero-activity case.
        """
        tracker = AggressiveOrderTracker()
        now_s = 1_000_000.0

        rng = random.Random(55)
        n_whale_buys = 12
        for i in range(n_whale_buys):
            qty = round(rng.uniform(WHALE_THRESHOLD, WHALE_THRESHOLD + 0.4), 4)
            tracker.add_trade({
                "price": 68000.0 + i,
                "quantity": qty,
                "is_buyer_maker": False,  # BUY, whale-sized
                "timestamp": 1000 + i * 1000,
            })

        snap = tracker.get_all_indicators(now_ts_s=now_s)

        assert snap["aggressive_whale_buy_count"] == n_whale_buys, (
            "non-vacuity guard: whale-buy count must be > 0"
        )
        assert snap["aggressive_whale_sell_count"] == 0, "test setup: zero whale sells expected"
        assert snap["aggressive_whale_sell_volume"] == 0.0

        whale_ratio = snap["aggressive_whale_ratio"]
        assert whale_ratio == WHALE_PURE_SIDE_RATIO, (
            f"whale_ratio with zero passive side must be the finite pure-side "
            f"sentinel WHALE_PURE_SIDE_RATIO={WHALE_PURE_SIDE_RATIO}, got {whale_ratio}"
        )
        assert whale_ratio != 0.0, (
            "whale_ratio must NOT collapse to 0.0 — that value is reserved for "
            "genuine pure-sell activity (see test_pure_sell_whale_activity)"
        )
        assert math.isfinite(whale_ratio), f"whale_ratio must be finite, got {whale_ratio}"

    def test_true_neutral_no_whale_activity(self):
        """No whale trades at all → whale_ratio is None (no data, not a ratio).

        FIX 3 (re-judgment): the old contract fabricated 0.0 here, which was
        indistinguishable from genuine pure-sell activity (buy==0, sell>0 →
        buy/sell == 0.0). None unambiguously means "no data"; 0.0 is now
        reserved for pure-sell, WHALE_PURE_SIDE_RATIO for pure-buy.
        """
        tracker = AggressiveOrderTracker()
        snap = tracker.get_all_indicators(now_ts_s=1_000_000.0)
        assert snap["aggressive_whale_buy_count"] == 0
        assert snap["aggressive_whale_sell_count"] == 0
        assert snap["aggressive_whale_ratio"] is None

    def test_pure_sell_whale_activity(self):
        """Only whale SELLs, zero whale BUYs → whale_ratio == 0.0, unambiguous.

        FIX 3 (re-judgment): before this fix, pure-sell (buy==0, sell>0)
        computed buy/sell == 0.0, identical to the true-neutral no-activity
        case. Now that true-neutral emits None, 0.0 here is unambiguous.
        """
        tracker = AggressiveOrderTracker()
        now_s = 1_000_000.0
        rng = random.Random(77)
        n_whale_sells = 9
        for i in range(n_whale_sells):
            qty = round(rng.uniform(WHALE_THRESHOLD, WHALE_THRESHOLD + 0.4), 4)
            tracker.add_trade({
                "price": 68000.0 + i,
                "quantity": qty,
                "is_buyer_maker": True,  # SELL, whale-sized
                "timestamp": 1000 + i * 1000,
            })

        snap = tracker.get_all_indicators(now_ts_s=now_s)
        assert snap["aggressive_whale_buy_count"] == 0
        assert snap["aggressive_whale_sell_count"] == n_whale_sells
        assert snap["aggressive_whale_buy_volume"] == 0.0
        assert snap["aggressive_whale_ratio"] == 0.0


# ---------------------------------------------------------------------------
# Test 7: cross-engine percentile parity (forensic audit T2 — INVIOLABLE gap)
# ---------------------------------------------------------------------------

class TestAggressivePercentileCrossEngineParity:
    def test_percentile_cross_engine_parity(self):
        """aggressive_percentile_{5m,15m,1h} byte-exact legacy vs Nautilus.

        The synthetic/real-day parity harnesses above explicitly SKIP
        dict-valued keys (see `if isinstance(m_val, dict): continue`), so
        `aggressive_percentile_*` is NEVER diffed between the legacy
        (`backend.indicators.orderflow.aggressive`) and Nautilus
        (`backend_nautilus.indicators.orderflow.aggressive`) calculators.
        Both classes are structurally near-identical, but this closes the
        real coverage gap by feeding an IDENTICAL trade sequence to both
        with EXPLICIT sim-time (avoiding the legacy wall-clock fallback and
        the Nautilus MissingSimTimeError path) and comparing the resulting
        percentile dicts key-for-key.
        """
        rng = random.Random(4242)

        legacy = LegacyAggressiveOrderTracker()
        nautilus = AggressiveOrderTracker()

        epoch_s = 1_735_689_600.0  # 2025-01-01 00:00:00 UTC
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        # 8 hours of sim-time, one trade every 5s → 5760 trades.
        # 8h gives >=5 bar closes for 5m (96), 15m (32) and 1h (8) — enough
        # history for get_percentile_stats() to leave the n_hist<5 branch
        # for ALL three timeframes (1h needs >=5 closes = 5h minimum).
        total_span_s = 8 * 3600
        trade_interval_s = 5
        n_trades = total_span_s // trade_interval_s

        next_bar_close = {tf: epoch_s + secs for tf, secs in tf_seconds.items()}

        last_legacy_snap: dict = {}
        last_nautilus_snap: dict = {}

        for i in range(n_trades):
            ts_s = epoch_s + i * trade_interval_s
            ts_ms = ts_s * 1000

            # Vary quantity distribution across time so per-bar whale/large
            # counts differ (avoids a vacuous constant-percentile history) —
            # every 7th trade is whale-sized, rest are large/ignored-sized.
            if i % 7 == 0:
                qty = round(rng.uniform(WHALE_THRESHOLD, WHALE_THRESHOLD + 0.5), 4)
            else:
                qty = round(rng.uniform(0.001, 0.09), 4)
            is_buyer_maker = rng.random() > 0.5
            price = 68000.0 + rng.uniform(-50, 50)

            trade = {
                "price": price,
                "quantity": qty,
                "is_buyer_maker": is_buyer_maker,
                "timestamp": ts_ms,
            }
            legacy.add_trade(dict(trade))
            nautilus.add_trade(dict(trade))

            for tf, secs in tf_seconds.items():
                while ts_s >= next_bar_close[tf]:
                    bar_close_s = next_bar_close[tf]
                    legacy.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    nautilus.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    next_bar_close[tf] += secs

        final_ts_s = epoch_s + (n_trades - 1) * trade_interval_s
        last_legacy_snap = legacy.get_all_indicators(now_ts_s=final_ts_s)
        last_nautilus_snap = nautilus.get_all_indicators(now_ts_s=final_ts_s)

        percentile_keys = (
            "aggressive_percentile_5m",
            "aggressive_percentile_15m",
            "aggressive_percentile_1h",
        )

        # Non-vacuity guard: history must actually be populated (n_hist>=5)
        # and at least one pct value must be non-zero/non-default — comparing
        # two empty/all-zero dicts would be a vacuous pass (a prior judge
        # caught exactly this class of bug in a percentile-parity test).
        populated = {}
        any_nonzero_pct = False
        for key in percentile_keys:
            legacy_dict = last_legacy_snap[key]
            assert legacy_dict, f"{key} unexpectedly empty in legacy snapshot"
            bars_history = legacy_dict.get("bars_history", 0)
            assert bars_history >= 5, (
                f"{key}: bars_history={bars_history} < 5 — non-vacuity guard failed "
                f"(test did not run long enough to populate percentile history)"
            )
            populated[key] = bars_history
            for pct_key in ("whale_buy_pct", "whale_sell_pct", "large_buy_pct", "large_sell_pct",
                            "total_whale_pct", "total_large_pct", "vol_buy_pct", "vol_sell_pct"):
                val = legacy_dict.get(pct_key)
                if val is not None and val > 0.0:
                    any_nonzero_pct = True

        assert any_nonzero_pct, (
            "non-vacuity guard: all percentile pct values are 0.0/None across all "
            "timeframes — history is degenerate (constant), test would be comparing "
            "two default dicts"
        )

        failures = []
        for key in percentile_keys:
            legacy_dict = last_legacy_snap[key]
            nautilus_dict = last_nautilus_snap[key]

            legacy_keys = set(legacy_dict.keys())
            nautilus_keys = set(nautilus_dict.keys())
            if legacy_keys != nautilus_keys:
                failures.append(
                    f"{key}: key sets differ — legacy_only={legacy_keys - nautilus_keys}, "
                    f"nautilus_only={nautilus_keys - legacy_keys}"
                )
                continue

            for field, l_val in legacy_dict.items():
                n_val = nautilus_dict.get(field)
                if isinstance(l_val, float):
                    if l_val is None or n_val is None:
                        failures.append(f"{key}.{field}: one is None ({l_val}, {n_val})")
                    elif not isinstance(n_val, (int, float)):
                        failures.append(
                            f"percentile key {key}.{field}: type/None mismatch "
                            f"legacy={l_val!r} nautilus={n_val!r}"
                        )
                    elif abs(l_val - n_val) > 1e-9:
                        failures.append(f"{key}.{field}: {l_val!r} != {n_val!r}")
                elif isinstance(l_val, (int, bool)):
                    if l_val != n_val:
                        failures.append(f"{key}.{field}: {l_val!r} != {n_val!r}")
                else:
                    # str, None
                    if l_val != n_val:
                        failures.append(f"{key}.{field}: {l_val!r} != {n_val!r}")

        if failures:
            summary = "\n".join(failures[:20])
            pytest.fail(
                f"Cross-engine percentile parity DIVERGED ({len(failures)} mismatches) "
                f"— real fidelity bug, engines should be identical for identical input:\n{summary}"
            )


# ---------------------------------------------------------------------------
# Test 8: buffer-cap behavior (forensic audit T3 — pins CURRENT 5000, not 500)
# ---------------------------------------------------------------------------

class TestAggressiveBufferCapPinned:
    def test_buffer_cap_pinned(self):
        """Pins the CURRENT hardcoded 5000-item cap on the whale_buy bucket.

        `_whale_buy` (and its sibling buckets) are trimmed at a HARDCODED
        `max_keep=5000` in `_trim_whale_buy`/`_trim_old`, independent of the
        DOCUMENTED `MAX_AGGRESSIVE_ORDERS=500` constant in
        `backend/config.py` / manual. This is a KNOWN, pending product
        decision — NOT asserted here as "correct". This test only locks the
        CURRENT behavior (5000) so it cannot silently drift without a test
        failure forcing a conscious update.
        """
        tracker = AggressiveOrderTracker()
        qty = WHALE_THRESHOLD + 0.05  # fixed whale-sized qty for all-but-first trade

        # The FIRST (oldest) trade gets a distinct, clearly-identifiable qty so
        # the test can prove WHICH end of the buffer gets evicted. If eviction
        # were newest-first (`pop`) instead of oldest-first (`popleft`), this
        # distinct oldest qty would still be present in the retained sum and
        # the expected_vol assertion below would fail.
        first_qty = WHALE_THRESHOLD + 0.4  # distinct from `qty`, still whale-sized

        n_trades = 5001  # one more than the cap, to force exactly one eviction
        for i in range(n_trades):
            tracker.add_trade({
                "price": 68000.0,
                "quantity": first_qty if i == 0 else qty,
                "is_buyer_maker": False,  # BUY, whale-sized
                "timestamp": 1_000 + i,  # 1ms apart — irrelevant to the total-count bucket
            })

        snap = tracker.get_all_indicators(now_ts_s=(1_000 + n_trades) / 1000.0)

        whale_buy_count = snap["aggressive_whale_buy_count"]
        assert whale_buy_count == 5000, (
            f"expected CURRENT cap of 5000 (pending decision vs documented "
            f"MAX_AGGRESSIVE_ORDERS=500), got {whale_buy_count}"
        )

        # Running sum stays synced with the retained (post-trim) orders: the
        # oldest trade (index 0, qty=first_qty) must have been evicted, so the
        # sum must reflect exactly the 5000 NEWEST trades (i=1..5000, each
        # qty=`qty`) and must NOT include first_qty. This proves oldest-first
        # (FIFO/popleft) eviction — a mutant that evicted newest-first (`pop`)
        # instead would retain first_qty and drop the last trade, producing a
        # different (and wrong) sum that fails this assertion.
        whale_buy_vol = snap["aggressive_whale_buy_volume"]
        expected_vol = round(5000 * qty, 4)
        assert abs(whale_buy_vol - expected_vol) < 1e-6, (
            f"running whale_buy_qty out of sync with retained orders after trim "
            f"(expected oldest-first/FIFO eviction to exclude first_qty={first_qty}): "
            f"{whale_buy_vol} != {expected_vol}"
        )


# ---------------------------------------------------------------------------
# Test 9: intra-bar burst resolution (finding #7 — behavior change)
# ---------------------------------------------------------------------------

class TestAggressiveIntrabarBurst:
    def test_burst_detected_intrabar_via_throttled_publish(self):
        """A whale burst delivered mid-bar becomes visible in the registry
        WITHOUT waiting for a bar close.

        Finding #7: previously `AggressiveOrderTrackerActor.on_trade_tick`
        only called `add_trade`; ALL 17 aggressive keys published exclusively
        at bar close (`on_bar`). `aggressive_burst_detected` (60s window) was
        therefore never observed intra-bar — a Legacy-parity + degraded key
        gap (Legacy publishes on a 250ms sim-time throttle).

        After the fix (250ms sim-time throttled publish in `on_trade_tick`,
        mirroring SweepActor), a 6-whale-BUY burst spaced 300ms apart — with
        NO bar close in between — must leave `aggressive_burst_detected=True`
        and `aggressive_burst_direction="BUY"` in the registry.

        RED (pre-fix): on_trade_tick never publishes, so the key is None
        until an unrelated bar close → assertion fails.
        """
        epoch_ns = 1_735_689_600_000_000_000  # 2025-01-01 00:00:00 UTC
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="AGG-BURST-001")
        _start_actor(actor)

        # 6 whale BUYs spaced 300ms apart (>250ms throttle so each publishes),
        # all inside the 60s burst window, all within the first 5m bar → NO
        # bar close occurs. BURST_MIN_COUNT=5, so by the 5th whale the burst
        # is active; the 6th publish confirms it.
        spacing_ns = 300_000_000  # 300ms
        for i in range(6):
            ts_ns = epoch_ns + i * spacing_ns
            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()
            tick = _make_tick(
                ts_ns=ts_ns,
                price=68000.0,
                size=WHALE_THRESHOLD + 0.05,  # whale-sized
                aggressor=AggressorSide.BUYER,  # BUY (not buyer_maker)
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

        assert registry.get("aggressive_burst_detected") is True, (
            "intra-bar whale burst must be visible in the registry via the "
            "250ms throttled tick publish (no bar close occurred) — "
            f"got {registry.get('aggressive_burst_detected')!r}"
        )
        assert registry.get("aggressive_burst_direction") == "BUY", (
            "burst direction should be BUY for a whale-BUY burst — got "
            f"{registry.get('aggressive_burst_direction')!r}"
        )


# ---------------------------------------------------------------------------
# Test 10: TRUE cross-engine scalar parity (finding #7 — INVIOLABLE guardrail)
# ---------------------------------------------------------------------------

class TestAggressiveScalarCrossEngineParity:
    def test_scalar_keys_byte_identical_legacy_vs_nautilus(self):
        """ALL scalar aggressive keys byte-identical: Legacy calc vs Nautilus calc.

        The synthetic/real-day harnesses compare the Nautilus ACTOR against the
        Nautilus CALC (same code path); Test 7 covers only the percentile dicts.
        This closes the remaining gap: feed an IDENTICAL trade sequence to the
        legacy `backend.indicators.orderflow.aggressive.AggressiveOrderTracker`
        AND the Nautilus `backend_nautilus...AggressiveOrderTracker` with
        EXPLICIT sim-time, and assert byte-equality (1e-9) of every scalar key
        (whale counts/volumes, whale_ratio, whale_dominance, burst_*).
        """
        rng = random.Random(9182)

        legacy = LegacyAggressiveOrderTracker()
        nautilus = AggressiveOrderTracker()

        epoch_s = 1_735_689_600.0  # 2025-01-01 00:00:00 UTC
        tf_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        total_span_s = 8 * 3600
        trade_interval_s = 5
        n_trades = total_span_s // trade_interval_s

        next_bar_close = {tf: epoch_s + secs for tf, secs in tf_seconds.items()}

        # Emit occasional same-direction whale clusters so burst_detected
        # actually flips True at some snapshots (non-vacuous burst coverage).
        for i in range(n_trades):
            ts_s = epoch_s + i * trade_interval_s
            ts_ms = ts_s * 1000

            if 100 <= i < 108:
                qty = round(rng.uniform(WHALE_THRESHOLD, WHALE_THRESHOLD + 0.5), 4)
                is_buyer_maker = False  # sustained whale BUYs → burst
            elif i % 7 == 0:
                qty = round(rng.uniform(WHALE_THRESHOLD, WHALE_THRESHOLD + 0.5), 4)
                is_buyer_maker = rng.random() > 0.5
            else:
                qty = round(rng.uniform(0.001, 0.09), 4)
                is_buyer_maker = rng.random() > 0.5
            price = 68000.0 + rng.uniform(-50, 50)

            trade = {
                "price": price,
                "quantity": qty,
                "is_buyer_maker": is_buyer_maker,
                "timestamp": ts_ms,
            }
            legacy.add_trade(dict(trade))
            nautilus.add_trade(dict(trade))

            for tf, secs in tf_seconds.items():
                while ts_s >= next_bar_close[tf]:
                    bar_close_s = next_bar_close[tf]
                    legacy.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    nautilus.snapshot_rolling_window(tf, now_ts_s=bar_close_s)
                    next_bar_close[tf] += secs

            if i == 107:
                # Mid-stream capture INSIDE the 60s BURST_WINDOW, right after the
                # sustained whale-BUY cluster (i in [100, 108)) finishes feeding.
                # The final snapshot below happens ~8h later, well past
                # BURST_WINDOW=60s, so it can only ever compare False==False for
                # burst_* (vacuous). This capture forces a real cross-engine
                # comparison of burst_detected/burst_direction while the burst
                # is actually live, so a `detect_burst` divergence between the
                # two calc copies would fail this test.
                midstream_legacy = legacy.get_all_indicators(now_ts_s=ts_s)
                midstream_nautilus = nautilus.get_all_indicators(now_ts_s=ts_s)

                assert midstream_legacy["aggressive_burst_detected"] is True, (
                    "non-vacuity guard: burst must actually be detected mid-stream "
                    f"right after the whale cluster, got {midstream_legacy['aggressive_burst_detected']!r}"
                )
                assert midstream_nautilus["aggressive_burst_detected"] is True, (
                    "non-vacuity guard: burst must actually be detected mid-stream "
                    f"(nautilus), got {midstream_nautilus['aggressive_burst_detected']!r}"
                )
                assert midstream_legacy["aggressive_burst_detected"] == midstream_nautilus["aggressive_burst_detected"], (
                    "mid-stream aggressive_burst_detected DIVERGED between legacy and "
                    f"nautilus: {midstream_legacy['aggressive_burst_detected']!r} != "
                    f"{midstream_nautilus['aggressive_burst_detected']!r}"
                )
                assert midstream_legacy["aggressive_burst_direction"] == midstream_nautilus["aggressive_burst_direction"], (
                    "mid-stream aggressive_burst_direction DIVERGED between legacy and "
                    f"nautilus: {midstream_legacy['aggressive_burst_direction']!r} != "
                    f"{midstream_nautilus['aggressive_burst_direction']!r}"
                )

        final_ts_s = epoch_s + (n_trades - 1) * trade_interval_s
        legacy_snap = legacy.get_all_indicators(now_ts_s=final_ts_s)
        nautilus_snap = nautilus.get_all_indicators(now_ts_s=final_ts_s)

        scalar_keys = (
            "aggressive_whale_buy_count",
            "aggressive_whale_sell_count",
            "aggressive_whale_buy_volume",
            "aggressive_whale_sell_volume",
            "aggressive_large_buy_count",
            "aggressive_large_sell_count",
            "aggressive_whale_ratio",
            "aggressive_whale_dominance",
            "aggressive_burst_detected",
            "aggressive_burst_direction",
        )

        # Non-vacuity: at least one whale count must be > 0 (data flowed).
        assert legacy_snap["aggressive_whale_buy_count"] > 0, (
            "non-vacuity guard: expected whale-buy activity in the sequence"
        )

        failures = []
        for key in scalar_keys:
            l_val = legacy_snap.get(key)
            n_val = nautilus_snap.get(key)
            if isinstance(l_val, float):
                if n_val is None or not isinstance(n_val, (int, float)):
                    failures.append(f"{key}: type/None mismatch legacy={l_val!r} nautilus={n_val!r}")
                elif abs(l_val - n_val) > 1e-9:
                    failures.append(f"{key}: {l_val!r} != {n_val!r}")
            else:
                # int, bool, str, None
                if l_val != n_val:
                    failures.append(f"{key}: {l_val!r} != {n_val!r}")

        if failures:
            summary = "\n".join(failures)
            pytest.fail(
                f"Cross-engine SCALAR parity DIVERGED ({len(failures)} mismatches) "
                f"— INVIOLABLE Legacy<->Nautilus byte-parity broken:\n{summary}"
            )


# ---------------------------------------------------------------------------
# Test 9: percentile self-exclusion (D2(b) audit fix — indicators-reaudit)
# ---------------------------------------------------------------------------

class TestAggressivePercentileSelfExclusion:
    """D2(b) fix lock-in: aggressive_percentile_{tf} must rank the just-closed
    bar's own activity against PRIOR history only (self-exclusion) — same
    convention as cvd.get_cvd_percentile (`hist[:-1]`) and the VPIN fix in
    aggtrade_extras.py.

    The actor's `on_bar()` used to call `snapshot_rolling_window()` (which
    appends this bar's own snapshot and rebuilds the sorted-array cache used
    for ranking) BEFORE `get_all_indicators()` (which ranks this bar's own
    live counts against that same cache) — so a bar always ranked against a
    history set that already contained an entry identical to itself,
    inflating the ranking denominator by one slot. The fix reorders the two
    calls: rank first (against prior-only history), then append/rebuild for
    future bars.
    """

    def test_5m_percentile_excludes_current_bar_from_denominator(self) -> None:
        epoch_ns = 1_735_689_600_000_000_000
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        tf = "5m"
        bar_close_s = 300

        # Bars 1-5: zero whale/large activity — five PRIOR closed windows,
        # all with whale_buy_count == 0.
        for i in range(5):
            ts_close_ns = epoch_ns + (i + 1) * bar_close_s * 1_000_000_000
            actor.on_bar(_make_bar(ts_close_ns, tf))

        # Bar 6: exactly one whale-buy trade, then close.
        ts_close_ns_6 = epoch_ns + 6 * bar_close_s * 1_000_000_000
        tick_ts_ns = ts_close_ns_6 - 1_000_000_000  # 1s before close
        actor.on_trade_tick(
            _make_tick(tick_ts_ns, size=WHALE_THRESHOLD, aggressor=AggressorSide.BUYER, trade_id=1)
        )
        actor.on_bar(_make_bar(ts_close_ns_6, tf))

        pct = registry.get("aggressive_percentile_5m")
        assert pct is not None, "percentile dict must be populated after 5 prior closes"
        assert pct["bars_history"] == 5, (
            f"prior-only history must be exactly 5 (bars 1-5, NOT including bar 6 "
            f"itself) — got {pct['bars_history']}. If this is 6, the self-exclusion "
            f"ordering fix regressed (bar 6 got appended before ranking)."
        )
        # Self-exclusion: rank vs 5 PRIOR zero-activity closes only ->
        # 5 zeros strictly-below the new whale_buy_count(=1) -> 5/5*100 == 100.0.
        # The old (self-included) ordering would have appended bar 6's own
        # count FIRST, making n=6 and whale_buy_pct == 5/6*100 ~= 83.3 instead.
        assert pct["whale_buy_pct"] == pytest.approx(100.0), (
            f"expected 100.0 (self-excluded, n=5) got {pct['whale_buy_pct']!r} — "
            "if this is ~83.3, self-inclusion regressed (D2(b))"
        )
