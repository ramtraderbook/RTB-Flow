"""LevelRejection parity tests — Fase 2 Lote 5.

Tests:
1. test_synthetic_parity       — synthetic trades, 6 keys byte-exact vs master
2. test_real_day_parity        — 2026-03-10 real aggTrades, max_abs_diff < 1e-9
3. test_proximity_watching_ttl — proximity→watching→rejection→TTL expiry lifecycle
4. test_cross_read_ordering    — registry populated BEFORE actor reads → correct levels
5. test_wall_clock_leak        — HARD GATE: time.time monkeypatched to raise
"""
from __future__ import annotations

import random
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

from backend_nautilus.indicators.orderflow.level_rejection import LevelRejectionCalculator
from backend_nautilus.indicators.orderflow.level_rejection_actor import (
    LevelRejectionActor,
    LR_UPDATE_THROTTLE_S,
    _LEVEL_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}
_ALL_TFS = list(_TF_SECONDS.keys())

_LR_KEYS = [
    "level_rejection_long",
    "level_rejection_short",
    "level_rejection_level",
    "level_rejection_type",
    "level_rejection_watching",
    "level_rejection_watch_type",
]


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(
    initial_time_ns: int = 0,
    trader_id: str = "LR-TESTER-001",
) -> tuple[LevelRejectionActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = LevelRejectionActor(registry=registry)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: LevelRejectionActor) -> None:
    from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type
    actor._instrument_id = INSTRUMENT_ID
    for tf in _ALL_TFS:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
    for tf in _ALL_TFS:
        actor._is_warmed_up[tf] = True


def _make_tick(
    ts_ns: int,
    price: float = 90000.0,
    size: float = 0.1,
    aggressor: AggressorSide = AggressorSide.BUYER,
    trade_id: int = 1,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(round(price, 2))),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(ts_close_ns: int, tf: str, price: float = 90000.0) -> Bar:
    step_agg = {
        "5m":  (5,  BarAggregation.MINUTE),
        "15m": (15, BarAggregation.MINUTE),
        "1h":  (1,  BarAggregation.HOUR),
        "4h":  (4,  BarAggregation.HOUR),
        "1D":  (1,  BarAggregation.DAY),
    }
    step, agg = step_agg[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(round(price, 2))),
        high=Price.from_str(str(round(price + 10, 2))),
        low=Price.from_str(str(round(price - 10, 2))),
        close=Price.from_str(str(round(price, 2))),
        volume=Quantity.from_str("1.0"),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _compare_lr_snapshots(nautilus: dict, master: dict) -> list[str]:
    failures = []
    for key in _LR_KEYS:
        m_val = master.get(key)
        n_val = nautilus.get(key)
        if m_val is None and n_val is None:
            continue
        if isinstance(m_val, bool):
            if n_val != m_val:
                failures.append(f"{key}: nautilus={n_val!r} master={m_val!r}")
        elif isinstance(m_val, float):
            if n_val is None and m_val is None:
                continue
            if n_val is None or m_val is None:
                failures.append(f"{key}: one is None (n={n_val!r}, m={m_val!r})")
            elif abs(float(n_val) - float(m_val)) > 1e-9:
                failures.append(f"{key}: {float(n_val):.12f} != {float(m_val):.12f}")
        elif isinstance(m_val, (str, int)):
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")
        else:
            if n_val != m_val:
                failures.append(f"{key}: {n_val!r} != {m_val!r}")
    return failures


def _inject_levels(registry: RegistryAdapter, tf: str, vpoc: float, vah: float, val: float) -> None:
    """Populate registry with footprint levels for cross-read tests."""
    registry.set(f"footprint_vpoc_{tf}", vpoc)
    registry.set(f"footprint_vah_{tf}", vah)
    registry.set(f"footprint_val_{tf}", val)


# ---------------------------------------------------------------------------
# Test 1: Synthetic parity
# ---------------------------------------------------------------------------

class TestLevelRejectionSyntheticParity:
    def test_synthetic_parity(self):
        """Synthetic 5000 trades — 6 keys byte-exact vs master LevelRejectionCalculator.

        Harness mirrors the Actor's EXACT throttle logic:
        - Master fires update() whenever sim_ts_s - last_master_ts >= LR_UPDATE_THROTTLE_S
        - Initial last_ts is set to -(LR_UPDATE_THROTTLE_S) so first trade triggers immediately
        - After 1h bar: both master and actor also fire update() + reset last_ts
        - Compare immediately after each throttle pulse
        """
        rng = random.Random(1234)

        epoch_ns = 1_735_689_600_000_000_000
        base_price = 90000.0
        trade_interval_s = 0.5  # 0.5s per trade

        master_calc = LevelRejectionCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns)
        _start_actor(actor)

        # Set reference levels (same for both)
        vpoc = 90000.0
        vah  = 90500.0
        val  = 89500.0
        levels = [
            {"price": vpoc, "type": "VPOC"},
            {"price": vah,  "type": "VAH"},
            {"price": val,  "type": "VAL"},
        ]
        master_calc.set_reference_levels(levels)
        master_calc.set_vwap(90200.0)

        # Populate registry so actor can cross-read
        _inject_levels(registry, "1h", vpoc, vah, val)
        registry.set("vwap_session", 90200.0)

        # Fire a 1h bar — actor reads reference levels but skips update() since _last_price=0
        bar_1h_ns = epoch_ns
        bar_1h = _make_bar(bar_1h_ns, "1h", base_price)
        actor.on_bar(bar_1h)

        # Mirror master: same set_reference_levels + set_vwap already done above.
        # Actor._last_update_ts_s stays at -LR_UPDATE_THROTTLE_S (no update fired at bar close
        # because _last_price=0). Track master throttle state with same initial value.
        last_master_update_ts_s: float = -LR_UPDATE_THROTTLE_S

        n_trades = 5000
        comparison_points = []

        for i in range(n_trades):
            ts_ns = epoch_ns + int((i + 1) * trade_interval_s * 1e9)
            ts_s = ts_ns / 1e9
            price = base_price + rng.uniform(-200, 200)
            qty = round(rng.uniform(0.001, 0.5), 4)
            is_buyer_maker = rng.choice([True, False])

            trade_dict = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(trade_dict)

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=i + 1,
            )
            actor.on_trade_tick(tick)

            # Master: throttled update mirrors actor's exact condition
            # Actor fires update when sim_ts_s - _last_update_ts_s >= LR_UPDATE_THROTTLE_S
            if ts_s - last_master_update_ts_s >= LR_UPDATE_THROTTLE_S:
                last_master_update_ts_s = ts_s
                master_calc.update(price, ts_s, passive_absorbed=False)
                master_snap = master_calc.get_indicators()
                nautilus_snap = {key: registry.get(key) for key in _LR_KEYS}
                comparison_points.append((nautilus_snap, master_snap))

        assert comparison_points, "No comparison points — test vacuous"

        failures = []
        for n_snap, m_snap in comparison_points:
            failures.extend(_compare_lr_snapshots(n_snap, m_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 2: Real-day parity
# ---------------------------------------------------------------------------

class TestLevelRejectionRealDayParity:
    def test_real_day_parity(self):
        """2026-03-10 real aggTrades — 6 keys max_abs_diff < 1e-9 after cut-point."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"Real-day parquet not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        midnight_ms = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
        cutpoint_ms = midnight_ms + 12 * 3600 * 1000
        cutpoint_bar_close_ms = ((cutpoint_ms + 3600 * 1000 - 1) // (3600 * 1000)) * (3600 * 1000)

        epoch_ns = midnight_ms * 1_000_000

        master_calc = LevelRejectionCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="LR-TESTER-002")
        _start_actor(actor)

        # Synthetic reference levels (both sides see the same, no real footprint data)
        vpoc = 84000.0
        vah  = 85000.0
        val  = 83000.0
        levels = [{"price": vpoc, "type": "VPOC"}, {"price": vah, "type": "VAH"}, {"price": val, "type": "VAL"}]
        master_calc.set_reference_levels(levels)
        master_calc.set_vwap(84200.0)
        _inject_levels(registry, "1h", vpoc, vah, val)
        _inject_levels(registry, "4h", vpoc, vah, val)
        registry.set("vwap_session", 84200.0)

        # Prime actor reference levels via a 1h bar at epoch
        actor.on_bar(_make_bar(epoch_ns + _TF_SECONDS["1h"] * 1_000_000_000, "1h", vpoc))

        next_bar_close = {
            tf: (midnight_ms + _TF_SECONDS[tf] * 1000) * 1_000_000
            for tf in _ALL_TFS
        }

        comparison_points_after_cut: list[tuple[dict, dict]] = []
        past_cutpoint = False

        # Track master throttle state
        last_master_update_ts_s: float = -LR_UPDATE_THROTTLE_S
        last_price = vpoc

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            ts_s = ts_ms / 1000.0
            price = float(row["price"])
            qty = float(row["quantity"])
            is_buyer_maker = bool(row["is_buyer_maker"])
            last_price = price

            trade_dict = {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}
            master_calc.add_trade(trade_dict)

            tick = _make_tick(
                ts_ns=ts_ns, price=price, size=qty,
                aggressor=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
                trade_id=int(row["agg_trade_id"]),
            )
            actor.on_trade_tick(tick)

            # Master throttled update (mirrors actor's 5s throttle)
            if ts_s - last_master_update_ts_s >= LR_UPDATE_THROTTLE_S:
                last_master_update_ts_s = ts_s
                master_calc.update(price, ts_s, passive_absorbed=False)

            clock_events = clock.advance_time(ts_ns)
            for handler in clock_events:
                handler.handle()

            # Process bar closes (1h/4h only — actors rebuildlevels on these)
            for tf in ("1h", "4h"):
                while ts_ns >= next_bar_close[tf]:
                    bar_close_ns = next_bar_close[tf]
                    bar_close_ms_k = bar_close_ns // 1_000_000

                    bar = _make_bar(bar_close_ns, tf, last_price)
                    actor.on_bar(bar)

                    next_bar_close[tf] += _TF_SECONDS[tf] * 1_000_000_000

            # Collect after cut-point
            if ts_ms >= cutpoint_bar_close_ms:
                past_cutpoint = True
                master_snap = master_calc.get_indicators()
                nautilus_snap = {key: registry.get(key) for key in _LR_KEYS}
                comparison_points_after_cut.append((nautilus_snap, master_snap))

        if not past_cutpoint:
            pytest.fail("Cut-point not reached — test vacuous")

        # Sample 1000 comparison points (avoid huge assertion list)
        sample = comparison_points_after_cut[::max(1, len(comparison_points_after_cut) // 1000)]

        failures = []
        for n_snap, m_snap in sample:
            failures.extend(_compare_lr_snapshots(n_snap, m_snap))

        if failures:
            summary = "\n".join(failures[:15])
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n{summary}")


# ---------------------------------------------------------------------------
# Test 3: Proximity → watching → rejection → TTL lifecycle
# ---------------------------------------------------------------------------

class TestLevelRejectionLifecycle:
    def test_proximity_watching_ttl(self):
        """Price approaches VPOC → watching=True → delta confirms → long=True → TTL expires."""
        master_calc = LevelRejectionCalculator(
            proximity_pct=0.15,
            observation_window_s=45.0,
            min_delta_shift=30.0,
            result_ttl_s=120.0,
        )

        vpoc = 90000.0
        levels = [{"price": vpoc, "type": "VPOC"}]
        master_calc.set_reference_levels(levels)

        # t=0: price is far away
        master_calc.update(89000.0, 0.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_watching"] is False, "Should not be watching at distance"

        # t=5: price approaches within 0.15% of VPOC (90000 ± 135)
        master_calc.update(90050.0, 5.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_watching"] is True, "Should be watching after proximity"
        assert snap["level_rejection_watch_type"] == "VPOC", "Watch type should be VPOC"

        # Accumulate buyer delta ≥ 30 BTC (price from above → expect LONG)
        for _ in range(5):
            master_calc.add_trade({"price": 90050.0, "quantity": 7.0, "is_buyer_maker": False})

        # t=10: confirm rejection
        master_calc.update(90050.0, 10.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_long"] is True, "Should detect LONG rejection"
        assert snap["level_rejection_watching"] is False, "Window should close after confirmation"
        assert snap["level_rejection_type"] == "VPOC"

        # t=131: TTL expired (120s default)
        master_calc.update(90050.0, 131.0, passive_absorbed=False)
        snap = master_calc.get_indicators()
        assert snap["level_rejection_long"] is False, "Result should expire after TTL"


# ---------------------------------------------------------------------------
# Test 4: Cross-read ordering
# ---------------------------------------------------------------------------

class TestLevelRejectionCrossReadOrdering:
    def test_cross_read_ordering(self):
        """Registry populated by FootprintActor before LevelRejectionActor reads."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Step 1: populate registry (simulates FootprintActor + VWAPActor publishing first)
        vpoc = 85000.0
        vah  = 86000.0
        val  = 84000.0
        vwap = 85200.0
        _inject_levels(registry, "1h", vpoc, vah, val)
        _inject_levels(registry, "4h", vpoc + 100, vah + 100, val + 100)
        registry.set("vwap_session", vwap)

        # Step 2: fire 1h bar close → actor reads from registry
        epoch_ns = 1_735_689_600_000_000_000
        bar_1h_ns = epoch_ns + _TF_SECONDS["1h"] * 1_000_000_000
        actor.on_bar(_make_bar(bar_1h_ns, "1h", vpoc))

        # Step 3: send a trade near the VPOC level (within 0.15%)
        # VPOC = 85000 → proximity zone = 85000 ± 127.5
        near_vpoc = 85050.0
        tick_ns = bar_1h_ns + int(1 * 1e9)
        tick = _make_tick(ts_ns=tick_ns, price=near_vpoc, size=0.5, aggressor=AggressorSide.BUYER)
        actor.on_trade_tick(tick)

        # Step 4: fast-forward 5s to trigger throttled update
        tick_ns2 = bar_1h_ns + int(6 * 1e9)
        tick2 = _make_tick(ts_ns=tick_ns2, price=near_vpoc, size=0.5, aggressor=AggressorSide.BUYER, trade_id=2)
        actor.on_trade_tick(tick2)

        # After 5s throttle, actor should have called update() and published
        watching = registry.get("level_rejection_watching")
        watch_type = registry.get("level_rejection_watch_type")

        # The VPOC level was read from registry → actor is now watching this level
        assert watching is True, (
            f"Expected watching=True after price near VPOC={vpoc}, got {watching}. "
            "Check cross-read ordering: registry must be populated BEFORE bar close fires."
        )
        assert watch_type == "VPOC", f"Expected watch_type=VPOC, got {watch_type!r}"


# ---------------------------------------------------------------------------
# Test 5: Wall-clock leak
# ---------------------------------------------------------------------------

class TestLevelRejectionWallClockLeak:
    def test_wall_clock_leak(self):
        """time.time() monkeypatched to raise — actor must never call it."""
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        epoch_ns = 1_741_564_800_000_000_000  # 2026-03-10 00:00 UTC

        def _raise():
            raise AssertionError("wall-clock time.time() called — fidelity violation!")

        # Set up reference levels
        registry.set("footprint_vpoc_1h", 90000.0)
        registry.set("footprint_vah_1h",  90500.0)
        registry.set("footprint_val_1h",  89500.0)
        registry.set("vwap_session", 90200.0)

        with mock.patch("time.time", side_effect=_raise):
            rng = random.Random(42)
            price = 90000.0
            trade_interval_s = 0.5

            # Fire a 1h bar first
            bar_1h_ns = epoch_ns + _TF_SECONDS["1h"] * 1_000_000_000
            actor.on_bar(_make_bar(bar_1h_ns, "1h", price))

            n_trades = 5000
            for i in range(n_trades):
                ts_ns = epoch_ns + int((i + 1) * trade_interval_s * 1e9)
                price += rng.uniform(-100, 100)
                qty = round(rng.uniform(0.001, 0.3), 4)
                aggressor = AggressorSide.BUYER if rng.random() > 0.5 else AggressorSide.SELLER

                tick = _make_tick(ts_ns=ts_ns, price=round(price, 2), size=qty,
                                  aggressor=aggressor, trade_id=i + 1)
                actor.on_trade_tick(tick)

        # No AssertionError → no wall-clock leak
        watching = registry.get("level_rejection_watching")
        assert watching is not None, "Registry should have data after replay"
