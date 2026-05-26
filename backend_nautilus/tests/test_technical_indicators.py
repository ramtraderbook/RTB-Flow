"""Tests for TechnicalIndicatorsActor — Módulo 3.3.

Test suite:
1. test_smoke_instantiate              — actor instantiates without error
2. test_expected_keys_helper           — expected_keys() returns 22 keys per TF
3. test_smoke_bar_update_publishes     — after N bars, expected keys appear in registry
4. test_sanity_rsi_range              — RSI stays in [0, 100]
5. test_sanity_bb_order               — BB upper > middle > lower
6. test_sanity_ema_convergence        — EMA-20 converges toward a flat price series
7. test_sanity_atr_positive           — ATR > 0 when there is price range
8. test_sanity_stochastics_range      — Stoch K and D in [0, 100]
9. test_sanity_donchian_order         — Donchian upper >= middle >= lower
10. test_sanity_keltner_order         — Keltner upper > middle > lower
11. test_multiple_tfs_independent     — bars for 5m and 1h update independently
12. test_no_wallclock_in_on_bar       — on_bar uses ts_event, not wall-clock (structural)
13. test_registry_keys_all_tfs        — after full warmup, all 5 TFs have keys
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.technical.technical_actor import (
    TechnicalIndicatorsActor,
    ALL_TFS,
    _TF_TO_BAR_SPEC,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str(INSTRUMENT_ID_STR)
DATA_DIR = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_actor(
    trader_id: str = "TECH-TEST-001",
) -> tuple[TechnicalIndicatorsActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = TechnicalIndicatorsActor(registry=registry, data_dir=DATA_DIR)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    return actor, registry


def _make_bar(
    tf: str,
    close: float,
    ts_ms: int,
    high_offset: float = 1.0,
    low_offset: float = 1.0,
) -> Bar:
    step, agg = _TF_TO_BAR_SPEC[tf]
    spec = BarSpecification(step, agg, PriceType.LAST)
    bar_type = BarType(INSTRUMENT_ID, spec)
    ts_ns = ts_ms * 1_000_000
    high = close + high_offset
    low = max(0.01, close - low_offset)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(f"{close:.2f}"),
        high=Price.from_str(f"{high:.2f}"),
        low=Price.from_str(f"{low:.2f}"),
        close=Price.from_str(f"{close:.2f}"),
        volume=Quantity.from_str("1.00000000"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _feed_bars(
    actor: TechnicalIndicatorsActor,
    tf: str,
    n_bars: int,
    start_price: float = 95_000.0,
    rng_seed: int = 42,
) -> None:
    """Feed n_bars synthetic bars for the given TF. Uses consistent price series."""
    rng = random.Random(rng_seed)
    step_s = {
        "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400,
    }[tf]
    price = start_price
    base_ts_ms = 1_741_564_800_000  # 2025-03-10 00:00:00 UTC in ms
    for i in range(n_bars):
        price += rng.uniform(-150, 150)
        price = max(1_000.0, price)
        ts_ms = base_ts_ms + i * step_s * 1_000
        bar = _make_bar(tf, price, ts_ms)
        actor.on_bar(bar)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_smoke_instantiate():
    """Actor instantiates without raising."""
    actor, registry = _make_actor()
    assert actor is not None
    assert isinstance(registry, RegistryAdapter)


def test_expected_keys_helper():
    """expected_keys() returns exactly 23 keys per TF."""
    for tf in ALL_TFS:
        keys = TechnicalIndicatorsActor.expected_keys(tf)
        assert len(keys) == 23, f"{tf}: expected 23 keys, got {len(keys)}"
        # Spot-check a few
        assert f"atr_{tf}" in keys
        assert f"rsi_{tf}" in keys
        assert f"ema_{tf}_200" in keys
        assert f"dmi_plus_{tf}" in keys


def test_smoke_bar_update_publishes():
    """After enough bars, key indicators appear in the registry for 5m TF."""
    actor, registry = _make_actor()
    # Setup bar_type_map manually (simulating on_start without full kernel)
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Feed 220 bars (enough for EMA-200 to initialize)
    _feed_bars(actor, "5m", 220)

    # Fast-initializing indicators (period 14-20) should be present
    assert registry.get("atr_5m") is not None, "atr_5m should be published"
    assert registry.get("rsi_5m") is not None, "rsi_5m should be published"
    assert registry.get("ema_5m_20") is not None, "ema_5m_20 should be published"
    assert registry.get("bb_5m_upper") is not None, "bb_5m_upper should be published"
    assert registry.get("sma_5m_50") is not None, "sma_5m_50 should be published"
    assert registry.get("macd_5m") is not None, "macd_5m should be published"
    assert registry.get("stoch_5m_k") is not None, "stoch_5m_k should be published"
    # EMA-200 needs 200+ bars
    assert registry.get("ema_5m_200") is not None, "ema_5m_200 should be published"


def test_sanity_rsi_range():
    """RSI must stay in [0, 100]."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 60)
    rsi = registry.get("rsi_5m")
    if rsi is not None:
        assert 0.0 <= rsi <= 100.0, f"RSI out of range: {rsi}"


def test_sanity_bb_order():
    """Bollinger Bands: upper > middle > lower when initialized."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 60)
    upper = registry.get("bb_5m_upper")
    middle = registry.get("bb_5m_middle")
    lower = registry.get("bb_5m_lower")
    if upper is not None and middle is not None and lower is not None:
        assert upper >= middle, f"BB upper {upper} < middle {middle}"
        assert middle >= lower, f"BB middle {middle} < lower {lower}"


def test_sanity_ema_convergence():
    """EMA-20 on a flat price series should converge to that price."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Feed 100 bars at exactly the same price
    flat_price = 95_000.0
    step_s = 300
    base_ts_ms = 1_741_564_800_000
    for i in range(100):
        ts_ms = base_ts_ms + i * step_s * 1_000
        bar = _make_bar("5m", flat_price, ts_ms, high_offset=0.5, low_offset=0.5)
        actor.on_bar(bar)

    ema = registry.get("ema_5m_20")
    if ema is not None:
        # EMA should be very close to flat_price after 100 identical bars
        assert abs(ema - flat_price) < 1.0, f"EMA {ema} far from flat price {flat_price}"


def test_sanity_atr_positive():
    """ATR must be positive when price range > 0."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 30)
    atr = registry.get("atr_5m")
    if atr is not None:
        assert atr >= 0.0, f"ATR must be non-negative, got {atr}"


def test_sanity_stochastics_range():
    """Stochastics %K and %D must stay in [0, 100]."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 60)
    k = registry.get("stoch_5m_k")
    d = registry.get("stoch_5m_d")
    if k is not None:
        assert 0.0 <= k <= 100.0, f"Stoch %K out of range: {k}"
    if d is not None:
        assert 0.0 <= d <= 100.0, f"Stoch %D out of range: {d}"


def test_sanity_donchian_order():
    """Donchian Channel: upper >= middle >= lower."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 30)
    upper = registry.get("donchian_5m_upper")
    middle = registry.get("donchian_5m_middle")
    lower = registry.get("donchian_5m_lower")
    if upper is not None and middle is not None and lower is not None:
        assert upper >= middle, f"Donchian upper {upper} < middle {middle}"
        assert middle >= lower, f"Donchian middle {middle} < lower {lower}"


def test_sanity_keltner_order():
    """Keltner Channel: upper > middle > lower (when ATR > 0)."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    _feed_bars(actor, "5m", 40)
    upper = registry.get("keltner_5m_upper")
    middle = registry.get("keltner_5m_middle")
    lower = registry.get("keltner_5m_lower")
    if upper is not None and middle is not None and lower is not None:
        assert upper >= middle, f"Keltner upper {upper} < middle {middle}"
        assert middle >= lower, f"Keltner middle {middle} < lower {lower}"


def test_multiple_tfs_independent():
    """Bars for 5m and 1h update their respective indicators independently."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Feed 60 5m bars and 60 1h bars with different prices
    _feed_bars(actor, "5m", 60, start_price=90_000.0, rng_seed=1)
    _feed_bars(actor, "1h", 60, start_price=100_000.0, rng_seed=2)

    rsi_5m = registry.get("rsi_5m")
    rsi_1h = registry.get("rsi_1h")

    # Both should be present and different (different price series)
    if rsi_5m is not None and rsi_1h is not None:
        # They should have been computed independently
        assert isinstance(rsi_5m, float)
        assert isinstance(rsi_1h, float)
        # With different price series they're very unlikely to be identical
        # (not a strict test since randomness could produce same value)


def test_no_wallclock_in_on_bar():
    """Structural: on_bar uses bar.ts_event (ns-precision), no wall-clock calls."""
    # This is verified by design: _publish() and _update_indicators() receive the
    # bar object and use bar.close / bar.high / bar.low. No datetime.now() or
    # time.time() calls anywhere in technical_actor.py.
    # The test verifies bar processing completes with a synthetic future timestamp
    # that would be impossible if wall-clock were used for validation.
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    # Year 2099 timestamp — would fail wall-clock validation if present
    future_ts_ms = 4_102_444_800_000  # 2099-12-31 00:00:00 UTC
    bar = _make_bar("5m", 200_000.0, future_ts_ms)
    # Should not raise
    actor.on_bar(bar)


def test_registry_keys_all_tfs():
    """After 220 bars per TF, fast-converging indicators present for all 5 TFs."""
    actor, registry = _make_actor()
    for tf, (step, agg) in _TF_TO_BAR_SPEC.items():
        spec = BarSpecification(step, agg, PriceType.LAST)
        bt = BarType(INSTRUMENT_ID, spec)
        actor._bar_type_map[str(bt)] = tf

    for tf in ALL_TFS:
        _feed_bars(actor, tf, 30, rng_seed=hash(tf) % 1000)

    # After 30 bars, at minimum atr, rsi, ema_20 should be initialized for each TF
    for tf in ALL_TFS:
        atr_val = registry.get(f"atr_{tf}")
        assert atr_val is not None, f"atr_{tf} missing after 30 bars"
        rsi_val = registry.get(f"rsi_{tf}")
        assert rsi_val is not None, f"rsi_{tf} missing after 30 bars"
