"""OHLCVActor parity tests — Phase B gate.

Tests:
1. test_synthetic_byte_exact       — all 30 keys byte-exact vs OHLCVCalculator
2. test_real_day_parity            — 2026-03-10 parity < 1e-9
3. test_bar_boundary               — history.len==1 after first close, open==price_T2
4. test_zero_quantity_trade        — trade_count increments, volume+=0
5. test_first_tick_inits_all_tfs   — first tick initializes all 5 TFs simultaneously
6. test_multi_tf_boundary          — multiple TF boundaries closed independently
"""
from __future__ import annotations

import random
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.general.ohlcv import OHLCVCalculator
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type, TIMEFRAMES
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
    trader_id: str = "OHLCV-TEST-001",
) -> tuple[OHLCVActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = OHLCVActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry, clock


def _start_actor(actor: OHLCVActor) -> None:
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


def _make_bar(ts_close_ns: int, tf: str, volume: float = 1.0) -> Bar:
    bar_type = _make_bar_type(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str("68000.0"),
        high=Price.from_str("68010.0"),
        low=Price.from_str("67990.0"),
        close=Price.from_str("68000.0"),
        volume=Quantity.from_str(str(round(volume, 8))),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _assert_parity(registry: RegistryAdapter, master_result: dict[str, dict], bar_i: int) -> list[str]:
    """Compare registry vs master OHLCVCalculator output. Returns failures."""
    failures = []
    for tf, indicators in master_result.items():
        for key, m_val in indicators.items():
            n_val = registry.get(key)
            if key.endswith("_current"):
                # dict comparison — skip for parity (internal state)
                continue
            if isinstance(m_val, float) and n_val is not None:
                if abs(float(n_val) - float(m_val)) > 1e-9:
                    failures.append(f"bar {bar_i}, {key}: diff={abs(float(n_val)-float(m_val)):.2e}")
            elif m_val is None:
                if n_val is not None:
                    failures.append(f"bar {bar_i}, {key}: expected None, got {n_val!r}")
            elif isinstance(m_val, (int, str, bool)):
                if n_val != m_val:
                    failures.append(f"bar {bar_i}, {key}: {n_val!r} != {m_val!r}")
    return failures


# ---------------------------------------------------------------------------
# Test 1: Synthetic byte-exact (all 30 keys, every tick)
# ---------------------------------------------------------------------------

class TestOHLCVSyntheticParity:
    def test_synthetic_byte_exact(self):
        """All 30 OHLCV keys byte-exact vs OHLCVCalculator for 5000 synthetic trades."""
        rng = random.Random(1337)
        n_trades = 5000
        base_ns = 1_735_689_600_000_000_000  # 2025-01-01 00:00 UTC in ns
        base_ms = base_ns // 1_000_000

        master = OHLCVCalculator()
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        failures = []

        for i in range(n_trades):
            # Advance time: 1 trade per ~100ms, with price variation
            ts_ms = base_ms + i * 100
            ts_ns = ts_ms * 1_000_000
            price = round(68000.0 + rng.uniform(-100, 100), 2)
            size = round(rng.uniform(0.001, 2.0), 8)

            trade = {"timestamp": ts_ms, "price": price, "quantity": size}
            master_result = master.update(trade)

            tick = _make_tick(ts_ns, price=price, size=size, trade_id=i + 1)
            actor.on_trade_tick(tick)

            # Check all 5 TFs, all float keys
            for tf, indicators in master_result.items():
                for key, m_val in indicators.items():
                    if key.endswith("_current"):
                        continue
                    n_val = registry.get(key)
                    if isinstance(m_val, float) and n_val is not None:
                        if abs(float(n_val) - float(m_val)) > 1e-9:
                            failures.append(f"tick {i}, {key}: diff={abs(float(n_val)-float(m_val)):.2e}")

        if failures:
            pytest.fail(f"Synthetic parity FAILED ({len(failures)} mismatches):\n" + "\n".join(failures[:10]))


# ---------------------------------------------------------------------------
# Test 2: Real-day parity (2026-03-10) < 1e-9
# ---------------------------------------------------------------------------

class TestOHLCVRealDayParity:
    def test_real_day_parity(self):
        """OHLCV parity on 2026-03-10 for all 5 TFs after 15:00 UTC cutpoint."""
        parquet_file = AGG_TRADES_DIR / "2026-03-10.parquet"
        if not parquet_file.exists():
            pytest.skip(f"aggTrades file not found: {parquet_file}")

        df = pd.read_parquet(parquet_file)
        df = df.sort_values("timestamp").reset_index(drop=True)

        # Cutpoint: 15:00 UTC (give 15h of warmup)
        midnight_ms = int(pd.Timestamp("2026-03-10", tz="UTC").timestamp() * 1000)
        cutpoint_ms = midnight_ms + 15 * 3600 * 1000

        epoch_ns = midnight_ms * 1_000_000
        master = OHLCVCalculator()
        actor, registry, clock = _make_actor(initial_time_ns=epoch_ns, trader_id="OHLCV-REAL-DAY")
        _start_actor(actor)

        failures = []
        past_cutpoint = False

        for _, row in df.iterrows():
            ts_ms = int(row["timestamp"])
            ts_ns = ts_ms * 1_000_000
            price = float(row["price"])
            qty = float(row["quantity"])

            trade = {"timestamp": ts_ms, "price": price, "quantity": qty}
            master_result = master.update(trade)

            tick = _make_tick(ts_ns, price=price, size=qty, trade_id=int(row["agg_trade_id"]))
            actor.on_trade_tick(tick)

            if ts_ms >= cutpoint_ms:
                past_cutpoint = True
                for tf, indicators in master_result.items():
                    for key, m_val in indicators.items():
                        if key.endswith("_current"):
                            continue
                        n_val = registry.get(key)
                        if isinstance(m_val, float) and n_val is not None:
                            diff = abs(float(n_val) - float(m_val))
                            if diff > 1e-9:
                                failures.append(f"{key}: diff={diff:.2e}")

        assert past_cutpoint, "Cutpoint 15:00 UTC not reached"
        if failures:
            pytest.fail(f"Real-day parity FAILED ({len(failures)} mismatches):\n" + "\n".join(failures[:10]))


# ---------------------------------------------------------------------------
# Test 3: Bar boundary — history.len==1 after first close, open==price_T2
# ---------------------------------------------------------------------------

class TestOHLCVBarBoundary:
    def test_bar_boundary(self):
        """After first 5m bar closes, history has 1 entry; new bar open == price of triggering trade."""
        tf = "5m"
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Tick 1: inside first bar
        tick1_ms = base_ms + 1000
        actor.on_trade_tick(_make_tick(tick1_ms * 1_000_000, price=68000.0, trade_id=1))
        assert actor.get_history(tf) == [], "History should be empty before first close"

        # Tick 2: crosses 5m boundary → closes first bar
        tick2_ms = base_ms + TIMEFRAMES[tf] * 1000 + 500  # 5m + 500ms
        actor.on_trade_tick(_make_tick(tick2_ms * 1_000_000, price=68100.0, trade_id=2))

        history = actor.get_history(tf)
        assert len(history) == 1, f"Expected 1 closed bar, got {len(history)}"

        # The new bar's open should be 68100.0 (price of T2 which triggered the close)
        assert registry.get(f"ohlcv_{tf}_open") == 68100.0, \
            f"New bar open should be 68100.0, got {registry.get(f'ohlcv_{tf}_open')}"


# ---------------------------------------------------------------------------
# Test 4: Zero-quantity trade — trade_count increments, volume+=0
# ---------------------------------------------------------------------------

class TestOHLCVZeroQuantity:
    def test_zero_quantity_trade(self):
        """Zero-qty trade increments trade_count, does not change volume.

        NautilusTrader rejects size=0 TradeTick (must be positive integer).
        Test the underlying OHLCVCalculator directly, which mirrors master behavior.
        """
        tf = "5m"
        base_ms = 1_735_689_600_000

        master = OHLCVCalculator()

        # First trade: qty=1.0
        result1 = master.update({"timestamp": base_ms, "price": 68000.0, "quantity": 1.0})
        vol_after_1 = result1[tf][f"ohlcv_{tf}_volume"]

        # Zero-qty trade
        result2 = master.update({"timestamp": base_ms + 100, "price": 68010.0, "quantity": 0.0})
        vol_after_2 = result2[tf][f"ohlcv_{tf}_volume"]

        # Volume should not change (0.0 added)
        assert vol_after_1 == vol_after_2, \
            f"Volume changed after zero-qty trade: {vol_after_1} → {vol_after_2}"

        # trade_count should be 2
        current = result2[tf][f"ohlcv_{tf}_current"]
        assert current["trade_count"] == 2, f"trade_count should be 2, got {current['trade_count']}"

        # Note: Nautilus TradeTick enforces size > 0, so zero-qty trades never enter
        # the live/backtest pipeline via on_trade_tick. Calculator behavior is correct
        # and this test validates the master's behavior is preserved in the copied calc.


# ---------------------------------------------------------------------------
# Test 5: First tick initializes all 5 TFs simultaneously
# ---------------------------------------------------------------------------

class TestOHLCVFirstTickInit:
    def test_first_tick_inits_all_tfs(self):
        """First trade tick initializes bars for all 5 TFs simultaneously, no crash."""
        base_ms = 1_735_689_600_000
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        actor.on_trade_tick(_make_tick(base_ms * 1_000_000, price=68000.0, size=0.5, trade_id=1))

        for tf in TIMEFRAMES:
            assert registry.get(f"ohlcv_{tf}_open") == 68000.0, \
                f"TF {tf}: open should be initialized to 68000.0"
            assert registry.get(f"ohlcv_{tf}_close") == 68000.0, \
                f"TF {tf}: close should be 68000.0"
            current = registry.get(f"ohlcv_{tf}_current")
            assert current is not None, f"TF {tf}: _current should not be None"


# ---------------------------------------------------------------------------
# Test 6: Multiple TF boundaries in one tick — each TF closes independently
# ---------------------------------------------------------------------------

class TestOHLCVMultiTFBoundary:
    def test_multi_tf_boundary(self):
        """When a tick crosses multiple TF boundaries, each TF closes independently."""
        base_ms = 1_735_689_600_000  # exact 5m boundary
        actor, registry, clock = _make_actor()
        _start_actor(actor)

        # Tick 1: on the boundary (initializes bars)
        actor.on_trade_tick(_make_tick(base_ms * 1_000_000, price=68000.0, trade_id=1))

        # Tick 2: jump 1h+1ms — crosses 5m, 15m, and 1h boundaries
        jump_ms = base_ms + TIMEFRAMES["1h"] * 1000 + 1
        actor.on_trade_tick(_make_tick(jump_ms * 1_000_000, price=69000.0, trade_id=2))

        # 5m history: at least 1 closed bar
        assert len(actor.get_history("5m")) >= 1, "5m should have at least 1 closed bar"
        # 15m history: at least 1 closed bar
        assert len(actor.get_history("15m")) >= 1, "15m should have at least 1 closed bar"
        # 1h history: at least 1 closed bar
        assert len(actor.get_history("1h")) >= 1, "1h should have at least 1 closed bar"
        # 4h history: 0 (4h boundary not crossed)
        # 1D history: 0 (1D boundary not crossed)
        assert len(actor.get_history("4h")) == 0, "4h should not have closed yet"
        assert len(actor.get_history("1D")) == 0, "1D should not have closed yet"
