"""Footprint parity tests — Phase D.

Tests:
D.1  test_open_period_required   — add_trade without open_period logs error (I-B)
D.2  test_synthetic_parity       — 5000 trades seed=1337, byte-exact VPOC/VAH/VAL + profile element-wise
D.3  test_vpoc_vah_val_byte_exact — byte-exact on $10 grid, zero tolerance
D.4  test_profile_element_wise   — sort-by-price element-wise comparison, floats <1e-9
D.5  test_seed_live_bar_idempotent — seed_live_bar_from_klines is idempotent
D.6  test_real_day_parity        — 2026-03-10 real data, VPOC/VAH/VAL < 1e-9
D.7  test_perf                   — 250k trades replay < 5.0s (calculator direct)
"""
from __future__ import annotations

import math
import random
import time
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator, TIMEFRAMES
from backend_nautilus.indicators.orderflow.footprint_actor import (
    FootprintActor,
    _make_bar_type_agg,
    _period_start_ms,
    _ALL_TFS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES_DIR = MASTER_DATA / "btcusdt" / "aggTrades"
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

TICK_SIZE = 10.0  # $10 grid


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_actor(
    registry: RegistryAdapter,
    replay_start_ms: int = 0,
    data_dir: Path = MASTER_DATA,
) -> FootprintActor:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId("FP-TESTER-001"), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    actor = FootprintActor(registry=registry, data_dir=data_dir, replay_start_ms=replay_start_ms)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    actor.on_start()
    return actor


def _make_trade_tick(price: float, qty: float, is_buyer_maker: bool, ts_ns: int) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(f"{price:.8f}"),
        size=Quantity.from_str(f"{qty:.8f}"),
        aggressor_side=AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER,
        trade_id=TradeId("T1"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(tf: str, close_p: float, ts_ns: int, open_p: float = 0.0, high_p: float = 0.0, low_p: float = 0.0, volume: float = 1.0) -> Bar:
    """Create a bar where ts_event = bar close time."""
    bar_type = _make_bar_type_agg(INSTRUMENT_ID, tf)
    open_p = open_p or close_p
    high_p = high_p or close_p
    low_p = low_p or close_p
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(f"{open_p:.2f}"),
        high=Price.from_str(f"{high_p:.2f}"),
        low=Price.from_str(f"{low_p:.2f}"),
        close=Price.from_str(f"{close_p:.2f}"),
        volume=Quantity.from_str(f"{volume:.8f}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _assert_profile_equal(master_profile: list, actor_profile: list) -> None:
    """Element-wise comparison sorted by price. Floats < 1e-9, int/str/bool exact."""
    assert len(master_profile) == len(actor_profile), (
        f"Profile length mismatch: master={len(master_profile)} actor={len(actor_profile)}"
    )
    m_sorted = sorted(master_profile, key=lambda x: x["price"])
    a_sorted = sorted(actor_profile, key=lambda x: x["price"])
    for i, (me, ae) in enumerate(zip(m_sorted, a_sorted)):
        assert abs(me["price"] - ae["price"]) < 1e-9, f"[{i}] price: {me['price']} != {ae['price']}"
        for key in ("buy_vol", "sell_vol", "total_vol", "delta", "buy_pct", "sell_pct", "share_pct"):
            mv = me.get(key, 0.0)
            av = ae.get(key, 0.0)
            assert abs(mv - av) < 1e-9, f"[{i}] {key}: master={mv} actor={av}"
        for key in ("trade_count",):
            assert me.get(key) == ae.get(key), f"[{i}] {key}: master={me.get(key)} actor={ae.get(key)}"
        for key in ("dominant_side", "is_vpoc"):
            assert me.get(key) == ae.get(key), f"[{i}] {key}: master={me.get(key)} actor={ae.get(key)}"


# ---------------------------------------------------------------------------
# D.1 — I-B: add_trade without open_period logs error (calculator-level test)
# ---------------------------------------------------------------------------

def test_open_period_required(caplog) -> None:
    """FootprintCalculator logs error if add_trade called without open_period (I-B)."""
    import logging
    calc = FootprintCalculator()

    # No open_period called — add_trade should log error
    with caplog.at_level(logging.ERROR, logger="backend_nautilus.indicators.orderflow.footprint"):
        calc.add_trade({"timestamp": 1_773_100_800_000, "price": 68000.0, "quantity": 0.1, "is_buyer_maker": False})

    # Should have logged an error about no active period
    error_msgs = [r.message for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("periodo" in m.lower() or "period" in m.lower() for m in error_msgs), (
        f"Expected error about open period, got: {error_msgs}"
    )


def test_replay_start_zero_opens_periods_on_first_trade() -> None:
    registry = RegistryAdapter()
    actor = _make_actor(registry, replay_start_ms=0)
    ts_ms = 1_773_100_800_000
    actor.on_trade_tick(_make_trade_tick(68000.0, 0.1, False, ts_ms * 1_000_000))
    assert actor._calc._active["5m"] is not None
    assert actor._calc._active["5m"].period_start_ms == _period_start_ms(ts_ms, "5m")


# ---------------------------------------------------------------------------
# D.2 — Synthetic parity: byte-exact VPOC/VAH/VAL + profile
# ---------------------------------------------------------------------------

def test_synthetic_parity() -> None:
    """5000 trades seed=1337: both calc and Actor agree on closed 5m VPOC/VAH/VAL + profile."""
    rng = random.Random(1337)

    # Replay start: 2026-03-10 06:00:00 UTC = 1773124800000 ms
    replay_start_ms = 1_773_124_800_000
    # 5m period starts at replay_start_ms
    period_5m_start_ms = _period_start_ms(replay_start_ms, "5m")
    # 5m period end = start + 300_000 ms
    period_5m_end_ms = period_5m_start_ms + 300_000

    trades = []
    for i in range(5000):
        price_raw = 68000.0 + rng.uniform(-500, 500)
        qty_raw = rng.uniform(0.001, 2.0)
        is_buyer_maker = rng.random() < 0.5
        ts_ms = period_5m_start_ms + i * 50   # 50ms spacing within 5m (5000 * 50 = 250s = within period)
        if ts_ms >= period_5m_end_ms:
            break
        # Quantize price/qty through Price/Quantity objects to match what Actor sees
        # (Price.from_str with .8f rounds to 8 decimal places)
        price = float(Price.from_str(f"{price_raw:.8f}"))
        qty = float(Quantity.from_str(f"{qty_raw:.8f}"))
        trades.append({"timestamp": ts_ms, "price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker})

    # --- Master calc (no Actor, pure calculator) ---
    master = FootprintCalculator()
    master.open_period("5m", period_5m_start_ms)
    for t in trades:
        master.add_trade(t)
    # Close 5m period
    master_closed = master.close_period("5m", float(period_5m_start_ms))
    master_vpoc = master_closed.get("vpoc", 0.0)
    master_vah = master_closed.get("vah", 0.0)
    master_val = master_closed.get("val", 0.0)
    master_profile = master_closed.get("profile", [])

    # --- Actor (replay_start_ms=0 to skip kline seeding, matching master calc's clean state) ---
    # Using replay_start_ms=period_5m_start_ms with empty tmp_path ensures Actor starts clean
    import tempfile
    with tempfile.TemporaryDirectory() as tmp_dir:
        registry = RegistryAdapter()
        actor = _make_actor(registry, replay_start_ms=period_5m_start_ms, data_dir=Path(tmp_dir))

        # Feed trades
        for t in trades:
            ts_ns = int(t["timestamp"] * 1_000_000)
            tick = _make_trade_tick(t["price"], t["quantity"], t["is_buyer_maker"], ts_ns)
            actor.on_trade_tick(tick)

        # Close the 5m bar via on_bar: ts_event = period_5m_end_ms (bar close time)
        bar_close_ns = period_5m_end_ms * 1_000_000
        bar = _make_bar("5m", 68000.0, bar_close_ns)
        actor.on_bar(bar)

        # Get from registry (inside with block, before tmp_dir cleanup)
        actor_vpoc = registry.get("footprint_vpoc_5m") or 0.0
        actor_vah = registry.get("footprint_vah_5m") or 0.0
        actor_val = registry.get("footprint_val_5m") or 0.0
        actor_profile = registry.get("footprint_profile_5m") or []

    # VPOC/VAH/VAL: byte-exact ($10 grid, no tolerance per I-C)
    assert master_vpoc == actor_vpoc, f"VPOC mismatch: master={master_vpoc} actor={actor_vpoc}"
    assert master_vah == actor_vah, f"VAH mismatch: master={master_vah} actor={actor_vah}"
    assert master_val == actor_val, f"VAL mismatch: master={master_val} actor={actor_val}"

    # Profile element-wise (sort by price, floats <1e-9)
    _assert_profile_equal(master_profile, actor_profile)


# ---------------------------------------------------------------------------
# D.3 — VPOC/VAH/VAL byte-exact on $10 grid
# ---------------------------------------------------------------------------

def test_vpoc_vah_val_byte_exact() -> None:
    """VPOC/VAH/VAL must be exact multiples of $10 (grid discrete)."""
    rng = random.Random(42)

    period_start_ms = 1_773_100_800_000
    period_end_ms = period_start_ms + 300_000

    calc = FootprintCalculator()
    calc.open_period("5m", period_start_ms)

    # 200 trades in the period
    for i in range(200):
        price = 68000.0 + rng.uniform(-300, 300)
        calc.add_trade({
            "timestamp": period_start_ms + i * 1000,
            "price": price,
            "quantity": rng.uniform(0.01, 1.0),
            "is_buyer_maker": rng.random() < 0.5,
        })

    closed = calc.close_period("5m", float(period_start_ms))
    vpoc = closed.get("vpoc", 0.0)
    vah = closed.get("vah", 0.0)
    val = closed.get("val", 0.0)

    # Must be exact multiples of TICK_SIZE ($10)
    if vpoc > 0:
        assert vpoc % TICK_SIZE == 0.0, f"VPOC {vpoc} is not multiple of {TICK_SIZE}"
    if vah > 0:
        assert vah % TICK_SIZE == 0.0, f"VAH {vah} is not multiple of {TICK_SIZE}"
    if val > 0:
        assert val % TICK_SIZE == 0.0, f"VAL {val} is not multiple of {TICK_SIZE}"

    # VPOC must be within VAH-VAL range
    if vpoc > 0 and vah > 0 and val > 0:
        assert val <= vpoc <= vah, f"VPOC={vpoc} outside VAH={vah}/VAL={val}"


# ---------------------------------------------------------------------------
# D.4 — Profile element-wise comparison helper test
# ---------------------------------------------------------------------------

def test_profile_element_wise() -> None:
    """Profile list[dict] elements match byte-exact on $10 price grid."""
    period_start_ms = 1_773_100_800_000

    # Two calcs with identical input
    for seed in [100, 200]:
        rng = random.Random(seed)
        c1 = FootprintCalculator()
        c2 = FootprintCalculator()
        c1.open_period("5m", period_start_ms)
        c2.open_period("5m", period_start_ms)

        for i in range(500):
            t = {
                "timestamp": period_start_ms + i * 500,
                "price": 68000.0 + rng.uniform(-200, 200),
                "quantity": rng.uniform(0.01, 1.0),
                "is_buyer_maker": rng.random() < 0.5,
            }
            # Reset rng state: recreate for c2 with same random values
            c1.add_trade(t)
            c2.add_trade(t)  # same dict

        cl1 = c1.close_period("5m", float(period_start_ms))
        cl2 = c2.close_period("5m", float(period_start_ms))

        _assert_profile_equal(cl1.get("profile", []), cl2.get("profile", []))
        assert cl1["vpoc"] == cl2["vpoc"]
        assert cl1["vah"] == cl2["vah"]
        assert cl1["val"] == cl2["val"]


# ---------------------------------------------------------------------------
# D.5 — seed_live_bar_from_klines is idempotent (I-D)
# ---------------------------------------------------------------------------

def test_seed_live_bar_idempotent() -> None:
    """seed_live_bar_from_klines: second call is no-op (returns 0)."""
    calc = FootprintCalculator()
    calc.open_period("5m", 1_773_100_800_000)

    klines_1m = [
        {"low": 67900.0, "high": 68100.0, "volume": 10.0, "taker_buy_base_vol": 5.0},
        {"low": 68000.0, "high": 68200.0, "volume": 8.0,  "taker_buy_base_vol": 4.0},
    ]
    applied1 = calc.seed_live_bar_from_klines("5m", klines_1m)
    applied2 = calc.seed_live_bar_from_klines("5m", klines_1m)

    assert applied1 == 2, f"First seed should apply 2 klines, got {applied1}"
    assert applied2 == 0, f"Second seed (idempotent) should return 0, got {applied2}"


# ---------------------------------------------------------------------------
# D.6 — Real day parity: 2026-03-10 5m bar, VPOC/VAH/VAL < 1e-9
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not (AGG_TRADES_DIR / "2026-03-10.parquet").exists(), reason="aggTrades not available")
def test_real_day_parity() -> None:
    """Real 2026-03-10: 5m footprint VPOC/VAH/VAL agree between Actor and master calc."""
    df = pd.read_parquet(AGG_TRADES_DIR / "2026-03-10.parquet")
    df = df.sort_values("timestamp").reset_index(drop=True)

    # Use first 5m bar of the day
    day_start_ms = 1_773_100_800_000  # 2026-03-10 00:00:00 UTC
    period_start_ms = day_start_ms
    period_end_ms = period_start_ms + 300_000

    mask = (df["timestamp"] >= period_start_ms) & (df["timestamp"] < period_end_ms)
    df_5m = df[mask].copy()

    if df_5m.empty:
        pytest.skip("No trades in first 5m bar")

    trades = [
        {
            "timestamp": int(row.timestamp),
            "price": float(row.price),
            "quantity": float(row.quantity),
            "is_buyer_maker": bool(row.is_buyer_maker),
        }
        for row in df_5m.itertuples(index=False)
    ]

    # --- Master calc ---
    master = FootprintCalculator()
    master.open_period("5m", period_start_ms)
    for t in trades:
        master.add_trade(t)
    master_closed = master.close_period("5m", float(period_start_ms))

    # --- Actor ---
    registry = RegistryAdapter()
    actor = _make_actor(registry, replay_start_ms=period_start_ms)

    for t in trades:
        ts_ns = int(t["timestamp"] * 1_000_000)
        tick = _make_trade_tick(t["price"], t["quantity"], t["is_buyer_maker"], ts_ns)
        actor.on_trade_tick(tick)

    bar_close_ns = period_end_ms * 1_000_000
    bar = _make_bar("5m", float(df_5m["price"].iloc[-1]), bar_close_ns)
    actor.on_bar(bar)

    actor_vpoc = registry.get("footprint_vpoc_5m") or 0.0
    actor_vah = registry.get("footprint_vah_5m") or 0.0
    actor_val = registry.get("footprint_val_5m") or 0.0

    assert master_closed["vpoc"] == actor_vpoc, f"VPOC: master={master_closed['vpoc']} actor={actor_vpoc}"
    assert master_closed["vah"] == actor_vah, f"VAH: master={master_closed['vah']} actor={actor_vah}"
    assert master_closed["val"] == actor_val, f"VAL: master={master_closed['val']} actor={actor_val}"


# ---------------------------------------------------------------------------
# D.7 — Performance: 250k trades < 5.0s (calculator direct)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not (AGG_TRADES_DIR / "2026-03-10.parquet").exists(), reason="aggTrades not available")
def test_perf() -> None:
    """250k trades through FootprintCalculator (single TF) < 5.0s."""
    df = pd.read_parquet(AGG_TRADES_DIR / "2026-03-10.parquet")
    df = df.head(250_000).sort_values("timestamp").reset_index(drop=True)

    day_start_ms = 1_773_100_800_000
    calc = FootprintCalculator()

    # Open all TF periods at day start
    for tf in ("5m", "15m", "1h", "4h", "1D"):
        ps = (day_start_ms // (TIMEFRAMES[tf] * 1000)) * (TIMEFRAMES[tf] * 1000)
        calc.open_period(tf, ps)

    # Track next bar close per TF
    next_close: dict[str, int] = {}
    for tf in ("5m", "15m", "1h", "4h", "1D"):
        ps = (day_start_ms // (TIMEFRAMES[tf] * 1000)) * (TIMEFRAMES[tf] * 1000)
        next_close[tf] = ps + TIMEFRAMES[tf] * 1000

    timestamps = df["timestamp"].to_numpy()
    prices = df["price"].to_numpy()
    quantities = df["quantity"].to_numpy()
    is_bm = df["is_buyer_maker"].to_numpy()
    n = len(timestamps)

    start = time.perf_counter()
    for i in range(n):
        ts_ms = int(timestamps[i])
        # Close and reopen periods that have expired
        for tf in ("5m", "15m", "1h", "4h", "1D"):
            while ts_ms >= next_close[tf]:
                period_start = next_close[tf] - TIMEFRAMES[tf] * 1000
                calc.close_period(tf, float(period_start))
                calc.open_period(tf, next_close[tf])
                next_close[tf] += TIMEFRAMES[tf] * 1000
        calc.add_trade({
            "timestamp": ts_ms,
            "price": float(prices[i]),
            "quantity": float(quantities[i]),
            "is_buyer_maker": bool(is_bm[i]),
        })
    elapsed = time.perf_counter() - start

    assert elapsed < 5.0, f"FootprintCalculator 250k trades took {elapsed:.2f}s (limit 5.0s)"
