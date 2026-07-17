"""Absorption parity tests — Phase B.

Tests:
1. test_synthetic_parity       — 5000 trades seed=1337, scalar keys byte-exact vs master
2. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
3. test_seed_no_double_count   — seed klines strictly before replay_start; first bar counted once
4. test_seed_under_min_bars    — seed < 5 bars → percentile is None (guard respected)
"""
from __future__ import annotations

import random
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

from backend_nautilus.indicators.orderflow.absorption import AbsorptionDetector
from backend_nautilus.indicators.orderflow.absorption_actor import (
    AbsorptionActor,
    _make_bar_type_agg,
    _ALL_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "ABS-TESTER-001",
) -> tuple[AbsorptionActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = AbsorptionActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: AbsorptionActor) -> None:
    for tf in _ALL_TFS:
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
        qty = round(rng.uniform(0.001, 0.5), 4)
        is_buyer_maker = rng.choice([True, False])
        trades.append({
            "price": round(price, 1),
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
        })
    return trades


def _compare_snapshots(tf: str, nautilus_snap: dict, master_snap: dict) -> list[str]:
    failures = []
    for key, m_val in master_snap.items():
        n_val = nautilus_snap.get(key)
        if isinstance(m_val, float):
            if n_val is None and m_val is None:
                continue
            if n_val is None or m_val is None:
                failures.append(f"{key}: one is None ({n_val}, {m_val})")
            elif abs(float(n_val) - float(m_val)) > 1e-9:
                failures.append(f"{key}: {float(n_val):.12f} != {float(m_val):.12f}")
        elif isinstance(m_val, bool):
            if n_val != m_val:
                failures.append(f"{key}: {n_val} != {m_val}")
        elif isinstance(m_val, int):
            if n_val != m_val:
                failures.append(f"{key}: {n_val} != {m_val}")
        elif isinstance(m_val, str) or m_val is None:
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")
    return failures


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity
# ---------------------------------------------------------------------------

class TestAbsorptionSyntheticParity:
    def test_synthetic_parity(self):
        """5000 trades seed=1337 — all scalar keys byte-exact vs master AbsorptionDetector."""
        rng = random.Random(1337)
        trades = _gen_trades(5000, rng)

        epoch_ns = 1_735_689_600_000_000_000
        total_span_s = 2 * 86400
        trade_interval_ns = int(total_span_s / 5000 * 1e9)

        master_calc = AbsorptionDetector()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
            for tf in _ALL_TFS
        }

        comparison_points: list[tuple[str, dict, dict]] = []

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns

            master_calc.add_trade(trade)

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

            for tf in _ALL_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]

                    master_calc.close_period(tf)
                    master_snap = master_calc.get_all_indicators(tf)

                    bar = _make_bar(bar_close_ns, tf, price=trade["price"])
                    actor.on_bar(bar)

                    nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                    comparison_points.append((tf, nautilus_snap, master_snap))
                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        assert comparison_points, "No bar closes — test vacuous"

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points:
            failures.extend(_compare_snapshots(tf, nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 2: Real-day parity
# ---------------------------------------------------------------------------

class TestAbsorptionRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades: all keys max_abs_diff < 1e-9 post-cutpoint."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000
        tf_cut_ms = 900 * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_cut_ms - 1) // tf_cut_ms) * tf_cut_ms

        epoch_ns = midnight_ms * 1_000_000

        master_calc = AbsorptionDetector()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="ABS-TESTER-002")
        _start_actor(actor)

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _ALL_TFS
        }

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])

            master_trade = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(master_trade)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            for tf in _ALL_TFS:
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000

                    master_calc.close_period(tf)
                    master_snap = master_calc.get_all_indicators(tf)

                    bar = _make_bar(bar_close_ns, tf, price=price)
                    actor.on_bar(bar)

                    if bar_close_ms_k >= cutpoint_bar_close_ms:
                        past_cutpoint = True
                        nautilus_snap = {key: registry.get(key) for key in master_snap.keys()}
                        comparison_points_after_cut.append((tf, nautilus_snap, master_snap))

                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        failures = []
        for tf, nautilus_snap, master_snap in comparison_points_after_cut:
            failures.extend(_compare_snapshots(tf, nautilus_snap, master_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Seed no double-count
# ---------------------------------------------------------------------------

class TestAbsorptionSeedNoDoubleCount:
    def test_seed_no_double_count(self):
        """Klines seeded strictly before replay_start must not double-count first bar.

        Scenario:
        - Seed 10 klines at T0..T9 (5m bars, each 300s)
        - replay_start_ms = T10 (start of 11th bar)
        - Feed replay trades for bar T10..T11
        - After bar close at T10+300s, history should have 11 entries (10 seed + 1 bar close)
        - The kline at T10 (replay bar) must NOT appear in seed — only 10 seed entries.
        """
        tf = "5m"
        bar_s = 300
        bar_ms = bar_s * 1000

        # Build 11 fake klines: T0=0..T10=3000000ms
        base_open_ms = 1_741_564_800_000  # 2026-03-10 00:00:00 UTC
        klines = []
        for i in range(11):
            open_ms = base_open_ms + i * bar_ms
            klines.append({
                "open_time_ms": open_ms,
                "volume": 10.0 + i,
                "taker_buy_base_vol": 5.0 + i * 0.1,
                "open": 84000.0 + i,
                "close": 84010.0 + i,
            })

        replay_start_ms = base_open_ms + 10 * bar_ms  # T10 — start of 11th bar

        # Detector seeded with ONLY bars 0..9 (10 bars, strictly before T10)
        master_calc = AbsorptionDetector()
        master_klines_seed = [
            {
                "volume": k["volume"],
                "taker_buy_base_vol": k["taker_buy_base_vol"],
                "open": k["open"],
                "close": k["close"],
            }
            for k in klines[:10]  # strictly before replay_start
        ]
        master_calc.seed_from_klines(tf, master_klines_seed)

        # Actor seeded via seed_history (should filter same 10 bars)
        actor, registry, clock = _make_actor(initial_time_ns=replay_start_ms * 1_000_000)
        actor.seed_history(tf, klines, replay_start_ms=replay_start_ms)

        assert len(actor._calc._history[tf]) == len(master_calc._history[tf]), (
            f"Seed count mismatch: actor={len(actor._calc._history[tf])}, "
            f"master={len(master_calc._history[tf])}"
        )

        # Also verify the 11th kline (at replay_start) was NOT seeded
        assert len(actor._calc._history[tf]) == 10, (
            f"Expected 10 seeded bars, got {len(actor._calc._history[tf])}"
        )

        # Feed one replay trade and close the bar at T10+300s
        _start_actor(actor)
        trade = {"price": 84011.0, "quantity": 0.1, "is_buyer_maker": False}
        master_calc.add_trade(trade)

        ts_ns = replay_start_ms * 1_000_000
        tick = _make_tick(ts_ns=ts_ns, price=84011.0, size=0.1, aggressor=AggressorSide.BUYER, trade_id=1)
        actor.on_trade_tick(tick)

        bar_close_ns = (replay_start_ms + bar_ms) * 1_000_000
        master_calc.close_period(tf)
        m_snap = master_calc.get_all_indicators(tf)

        bar = _make_bar(bar_close_ns, tf, price=84011.0)
        actor.on_bar(bar)

        n_snap = {key: registry.get(key) for key in m_snap.keys()}

        failures = _compare_snapshots(tf, n_snap, m_snap)
        if failures:
            pytest.fail("Seed no-double-count FAILED:\n" + "\n".join(failures[:10]))


# ---------------------------------------------------------------------------
# Test 4: Seed under min bars
# ---------------------------------------------------------------------------

class TestAbsorptionSeedUnderMinBars:
    def test_seed_under_min_bars(self):
        """Seeding < 5 bars → percentile is None (guard respected)."""
        master_calc = AbsorptionDetector()

        # Seed 3 bars only (below the 5-bar min guard)
        klines = [
            {"volume": 10.0, "taker_buy_base_vol": 5.0, "open": 84000.0, "close": 84010.0},
            {"volume": 12.0, "taker_buy_base_vol": 6.0, "open": 84010.0, "close": 84020.0},
            {"volume": 8.0,  "taker_buy_base_vol": 4.0, "open": 84020.0, "close": 84000.0},
        ]
        master_calc.seed_from_klines("5m", klines)

        # Add one trade and close bar
        master_calc.add_trade({"price": 84005.0, "quantity": 0.5, "is_buyer_maker": False})
        bar = master_calc.close_period("5m")

        # With 3 history entries before this bar, percentile should be None
        assert bar["percentile"] is None, (
            f"Expected percentile=None with < 5 seed bars, got {bar['percentile']}"
        )
        snap = master_calc.get_all_indicators("5m")
        assert snap.get("absorption_percentile_5m") is None, (
            f"Expected absorption_percentile_5m=None, got {snap.get('absorption_percentile_5m')}"
        )
