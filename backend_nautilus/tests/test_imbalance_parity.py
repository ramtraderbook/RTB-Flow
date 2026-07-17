"""Imbalance parity tests — Phase A.

Tests:
1. test_synthetic_parity       — 5000 trades seed=1337, scalar/list keys byte-exact vs master
2. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
3. test_zones_element_wise     — buy_zones/sell_zones element-wise sort-by-price + 1e-9 on floats
4. test_empty_zone_edge        — empty footprint produces empty zones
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

from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator
from backend_nautilus.indicators.orderflow.imbalance_actor import (
    ImbalanceActor,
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
    trader_id: str = "IMB-TESTER-001",
) -> tuple[ImbalanceActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = ImbalanceActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: ImbalanceActor) -> None:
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


def _assert_zones_equal(master_zones: list, nautilus_zones: list, key: str, tol: float = 1e-9) -> list[str]:
    """Compare zone lists: sort by price, then element-wise float comparison."""
    failures = []
    m_sorted = sorted(master_zones, key=lambda z: z["price"])
    n_sorted = sorted(nautilus_zones, key=lambda z: z["price"])
    if len(m_sorted) != len(n_sorted):
        failures.append(f"{key}: len master={len(m_sorted)} != nautilus={len(n_sorted)}")
        return failures
    for i, (mz, nz) in enumerate(zip(m_sorted, n_sorted)):
        for field in ["price", "ratio", "buy_vol", "sell_vol"]:
            mv = mz.get(field)
            nv = nz.get(field)
            if isinstance(mv, float) and isinstance(nv, float):
                if abs(mv - nv) > tol:
                    failures.append(f"{key}[{i}].{field}: {mv} != {nv}")
            elif mv != nv:
                failures.append(f"{key}[{i}].{field}: {mv!r} != {nv!r}")
    return failures


def _compare_snapshots(
    tf: str,
    nautilus_snap: dict,
    master_snap: dict,
) -> list[str]:
    """Compare two snapshots, returning list of failure strings."""
    failures = []
    zone_keys = {"buy_zones", "sell_zones"}
    list_keys = {"stacked_buy_zone", "stacked_sell_zone"}  # list[float] or None

    for key, m_val in master_snap.items():
        base_key = key.replace(f"_{tf}", "").replace("imbalance_", "")
        n_val = nautilus_snap.get(key)

        if base_key in zone_keys:
            # zone list — element-wise comparison
            m_zones = m_val if m_val else []
            n_zones = n_val if n_val else []
            failures.extend(_assert_zones_equal(m_zones, n_zones, key))

        elif base_key in list_keys:
            # stacked_zone: None or [float, float]
            if m_val is None and n_val is None:
                continue
            if m_val is None or n_val is None:
                failures.append(f"{key}: one is None (master={m_val}, nautilus={n_val})")
            elif len(m_val) != len(n_val):
                failures.append(f"{key}: len {len(m_val)} != {len(n_val)}")
            else:
                for i, (mv, nv) in enumerate(zip(m_val, n_val)):
                    if abs(float(mv) - float(nv)) > 1e-9:
                        failures.append(f"{key}[{i}]: {mv} != {nv}")

        elif isinstance(m_val, float):
            if n_val is None and m_val is None:
                continue
            if n_val is None or m_val is None:
                failures.append(f"{key}: one is None ({n_val}, {m_val})")
            elif abs(float(n_val) - float(m_val)) > 1e-9:
                failures.append(f"{key}: {float(n_val):.12f} != {float(m_val):.12f}")

        elif isinstance(m_val, int):
            if n_val != m_val:
                failures.append(f"{key}: {n_val} != {m_val}")

        elif isinstance(m_val, bool):
            if n_val != m_val:
                failures.append(f"{key}: {n_val} != {m_val}")

        elif isinstance(m_val, str) or m_val is None:
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")

    return failures


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity
# ---------------------------------------------------------------------------

class TestImbalanceSyntheticParity:
    def test_synthetic_parity(self):
        """5000 trades seed=1337 — all keys byte-exact vs master ImbalanceCalculator."""
        rng = random.Random(1337)
        trades = _gen_trades(5000, rng)

        epoch_ns = 1_735_689_600_000_000_000
        total_span_s = 2 * 86400  # 2 days
        trade_interval_ns = int(total_span_s / 5000 * 1e9)

        master_calc = ImbalanceCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        next_bar_close = {
            tf: epoch_ns + _TF_SECONDS[tf] * 1_000_000_000
            for tf in _ALL_TFS
        }

        comparison_points: list[tuple[str, dict, dict]] = []

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns

            # Feed to master
            master_calc.add_trade(trade)

            # Feed to actor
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

                    # Master close + indicators
                    master_calc.close_period(tf)
                    master_snap = master_calc.get_all_indicators(tf)

                    # Actor bar close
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

class TestImbalanceRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades: all keys max_abs_diff < 1e-9 post-cutpoint."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000  # 15h into the day

        epoch_ns = midnight_ms * 1_000_000

        master_calc = ImbalanceCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="IMB-TESTER-002")
        _start_actor(actor)

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _ALL_TFS
        }

        comparison_points_after_cut: list[tuple[str, dict, dict]] = []
        past_cutpoint = False
        tf_cut_ms = 900 * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + tf_cut_ms - 1) // tf_cut_ms) * tf_cut_ms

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
# Test 3: Zones element-wise
# ---------------------------------------------------------------------------

class TestImbalanceZonesElementWise:
    def test_zones_element_wise(self):
        """Verify buy_zones and sell_zones are element-wise equal sorted by price."""
        rng = random.Random(42)
        trades = _gen_trades(500, rng, start_price=84000.0)

        epoch_ns = 1_741_564_800_000_000_000
        trade_interval_ns = int(300 / 500 * 1e9)  # 500 trades in 5m

        master_calc = ImbalanceCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="IMB-ZONE-001")
        _start_actor(actor)

        next_5m_close = epoch_ns + 300 * 1_000_000_000

        for i, trade in enumerate(trades):
            ts_ns = epoch_ns + i * trade_interval_ns
            master_calc.add_trade(trade)
            clock_events = clock.advance_time(ts_ns)
            for h in clock_events:
                h.handle()
            tick = _make_tick(
                ts_ns=ts_ns, price=trade["price"], size=trade["quantity"],
                aggressor=AggressorSide.BUYER if not trade["is_buyer_maker"] else AggressorSide.SELLER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

        # Force 5m bar close
        master_calc.close_period("5m")
        master_snap = master_calc.get_all_indicators("5m")

        bar = _make_bar(next_5m_close, "5m", price=84000.0)
        actor.on_bar(bar)

        # Check buy_zones and sell_zones
        for zone_key in [f"imbalance_buy_zones_5m", f"imbalance_sell_zones_5m"]:
            m_zones = master_snap.get(zone_key, [])
            n_zones = registry.get(zone_key) or []
            failures = _assert_zones_equal(m_zones, n_zones, zone_key)
            if failures:
                pytest.fail(f"Zone parity FAILED:\n" + "\n".join(failures))


# ---------------------------------------------------------------------------
# Test 4: Empty zone edge
# ---------------------------------------------------------------------------

class TestImbalanceEmptyZoneEdge:
    def test_empty_zone_edge(self):
        """Empty footprint (no trades) produces empty zones."""
        master_calc = ImbalanceCalculator()

        # Close period without any trades
        master_calc.close_period("5m")
        snap = master_calc.get_all_indicators("5m")

        assert snap.get("imbalance_buy_zones_5m") == [], f"Expected empty buy_zones, got {snap.get('imbalance_buy_zones_5m')}"
        assert snap.get("imbalance_sell_zones_5m") == [], f"Expected empty sell_zones, got {snap.get('imbalance_sell_zones_5m')}"
        assert snap.get("imbalance_dominant_5m") == "NEUTRAL", f"Expected NEUTRAL dominant, got {snap.get('imbalance_dominant_5m')}"
        assert snap.get("imbalance_buy_count_5m") == 0
        assert snap.get("imbalance_sell_count_5m") == 0
