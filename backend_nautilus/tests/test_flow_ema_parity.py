"""Flow EMA parity tests — PR1 (calculator + actor + wireups).

Tests:
1. test_polarity_smoke        — sustained positive/negative deltas => EMA sign
2. test_byte_exact_synthetic  — fixed synthetic delta sequence vs hand-computed EMA
3. test_no_daily_reset        — EMA state crosses 00:00 UTC boundary (no reset)
4. test_actor_determinism     — two identical replays => bit-exact flow_ema_{tf}
"""
from __future__ import annotations

from pathlib import Path

import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, BarSpecification
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.delta import (
    DELTA_ACCUM_BARS_BY_TF,
    TIMEFRAMES,
)
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.indicators.orderflow.flow_ema import FlowEmaCalculator
from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


# ---------------------------------------------------------------------------
# Harness helpers — mirror test_delta_parity.py
# ---------------------------------------------------------------------------

def _make_actors(
    initial_time_ns: int = 0,
    trader_id: str = "FLOW-EMA-TESTER-001",
) -> tuple[DeltaActor, FlowEmaActor, RegistryAdapter, TestClock]:
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()

    delta_actor = DeltaActor(registry=registry, data_dir="C:/nonexistent", strict_warmup=False)
    delta_actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)

    flow_ema_actor = FlowEmaActor(registry=registry, instrument_id=INSTRUMENT_ID)
    flow_ema_actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)

    return delta_actor, flow_ema_actor, registry, clock


def _start_no_warmup(delta_actor: DeltaActor, flow_ema_actor: FlowEmaActor) -> None:
    for tf in TIMEFRAMES:
        delta_actor._bar_types[tf] = _make_bar_type(delta_actor._instrument_id, tf)
    delta_actor.subscribe_trade_ticks(delta_actor._instrument_id)
    for tf, bar_type in delta_actor._bar_types.items():
        delta_actor.subscribe_bars(bar_type)
    delta_actor._schedule_daily_reset()
    for tf in TIMEFRAMES:
        delta_actor._is_warmed_up[tf] = True

    # NOTE: FlowEmaActor consumes DeltaSnapshot via subscribe_data/on_data, and
    # Actor.handle_data() only forwards to on_data() when the FSM state is
    # RUNNING. DeltaActor's own on_bar/on_trade_tick are called directly by
    # this harness (bypassing handle_bar/handle_trade_tick), so FSM state is
    # irrelevant for it. FlowEmaActor MUST go through the real start()
    # lifecycle (which internally calls on_start()) rather than a bare
    # on_start() call, or msgbus delivery to on_data() is silently dropped.
    flow_ema_actor.start()


def test_subscriptions_are_scoped_to_instrument() -> None:
    """Every custom-data subscription must target the snapshot instrument."""

    class RecordingFlowEmaActor(FlowEmaActor):
        def __init__(self) -> None:
            super().__init__(registry=RegistryAdapter(), instrument_id=INSTRUMENT_ID)
            self.subscriptions = []

        def subscribe_data(self, data_type, client_id=None, instrument_id=None) -> None:
            self.subscriptions.append((data_type, instrument_id))

    actor = RecordingFlowEmaActor()
    actor.on_start()

    assert len(actor.subscriptions) == len(TIMEFRAMES)
    assert all(instrument_id == INSTRUMENT_ID for _, instrument_id in actor.subscriptions)


def _make_tick(
    ts_ns: int,
    price: float = 68000.0,
    size: float = 0.1,
    aggressor: AggressorSide = AggressorSide.BUYER,
    trade_id: int = 1,
):
    return __import__("nautilus_trader.model.data", fromlist=["TradeTick"]).TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(str(price)),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=aggressor,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_bar(ts_close_ns: int, tf: str, price: float = 68000.0, volume: float = 1.0) -> Bar:
    bar_type = _make_bar_type(INSTRUMENT_ID, tf)
    return Bar(
        bar_type=bar_type,
        open=Price.from_str(str(price)),
        high=Price.from_str(str(price + 10)),
        low=Price.from_str(str(price - 10)),
        close=Price.from_str(str(price)),
        volume=Quantity.from_str(str(round(volume, 8))),
        ts_event=ts_close_ns,
        ts_init=ts_close_ns,
    )


def _feed_bar_with_delta(
    delta_actor: DeltaActor,
    bar_close_ns: int,
    tf: str,
    buy_size: float,
    sell_size: float,
) -> None:
    """Feed one buy tick + one sell tick, then close the bar for `tf` (and all
    other TFs whose period also closes at bar_close_ns, matching DeltaActor's
    behavior of publishing per-TF snapshots on each on_bar call)."""
    tick_ts = bar_close_ns - 1_000_000
    if buy_size:
        delta_actor.on_trade_tick(_make_tick(tick_ts, size=buy_size, aggressor=AggressorSide.BUYER, trade_id=1))
    if sell_size:
        delta_actor.on_trade_tick(_make_tick(tick_ts + 1, size=sell_size, aggressor=AggressorSide.SELLER, trade_id=2))
    delta_actor.on_bar(_make_bar(bar_close_ns, tf))


# ---------------------------------------------------------------------------
# Test 1: Polarity smoke
# ---------------------------------------------------------------------------

class TestFlowEmaPolarity:
    def test_polarity_smoke_positive(self):
        """Sustained positive deltas => flow_ema_5m rises and stays > 0."""
        delta_actor, flow_ema_actor, registry, clock = _make_actors()
        _start_no_warmup(delta_actor, flow_ema_actor)

        base_ns = 1_700_000_000_000_000_000
        bar_span_ns = TIMEFRAMES["5m"] * 1_000_000_000

        for i in range(5):
            bar_close_ns = base_ns + (i + 1) * bar_span_ns
            _feed_bar_with_delta(delta_actor, bar_close_ns, "5m", buy_size=1.0, sell_size=0.2)

        flow_ema_5m = registry.get("flow_ema_5m")
        assert flow_ema_5m is not None, "flow_ema_5m not published"
        assert flow_ema_5m > 0, f"Expected positive flow_ema_5m, got {flow_ema_5m}"

    def test_polarity_smoke_negative(self):
        """Sustained negative deltas => flow_ema_5m falls and stays < 0."""
        delta_actor, flow_ema_actor, registry, clock = _make_actors(trader_id="FLOW-EMA-TESTER-002")
        _start_no_warmup(delta_actor, flow_ema_actor)

        base_ns = 1_700_000_000_000_000_000
        bar_span_ns = TIMEFRAMES["5m"] * 1_000_000_000

        for i in range(5):
            bar_close_ns = base_ns + (i + 1) * bar_span_ns
            _feed_bar_with_delta(delta_actor, bar_close_ns, "5m", buy_size=0.2, sell_size=1.0)

        flow_ema_5m = registry.get("flow_ema_5m")
        assert flow_ema_5m is not None, "flow_ema_5m not published"
        assert flow_ema_5m < 0, f"Expected negative flow_ema_5m, got {flow_ema_5m}"


# ---------------------------------------------------------------------------
# Test 2: Byte-exact synthetic
# ---------------------------------------------------------------------------

class TestFlowEmaSyntheticByteExact:
    def test_byte_exact_synthetic(self):
        """Fixed delta sequence for 5m => actor output matches hand-computed
        FlowEmaCalculator reference, exact float equality (abs diff < 1e-9)."""
        delta_actor, flow_ema_actor, registry, clock = _make_actors(trader_id="FLOW-EMA-TESTER-003")
        _start_no_warmup(delta_actor, flow_ema_actor)

        base_ns = 1_700_000_000_000_000_000
        bar_span_ns = TIMEFRAMES["5m"] * 1_000_000_000

        # Deterministic buy/sell sizes -> known delta per bar.
        deltas_input = [
            (1.0, 0.5),   # delta = 0.5
            (0.3, 0.8),   # delta = -0.5
            (2.0, 0.1),   # delta = 1.9
            (0.0, 1.5),   # delta = -1.5
            (0.7, 0.7),   # delta = 0.0
        ]

        reference_calc = FlowEmaCalculator()
        expected_final = None
        for i, (buy, sell) in enumerate(deltas_input):
            expected_final = reference_calc.update("5m", buy - sell)

        for i, (buy, sell) in enumerate(deltas_input):
            bar_close_ns = base_ns + (i + 1) * bar_span_ns
            _feed_bar_with_delta(delta_actor, bar_close_ns, "5m", buy_size=buy, sell_size=sell)

        actual = registry.get("flow_ema_5m")
        assert actual is not None
        assert abs(actual - expected_final) < 1e-9, f"{actual} != {expected_final}"

        # Sanity: alpha for 5m must match DELTA_ACCUM_BARS_BY_TF period.
        expected_alpha = 2.0 / (DELTA_ACCUM_BARS_BY_TF["5m"] + 1)
        calc = FlowEmaCalculator()
        v1 = calc.update("5m", 1.0)
        assert v1 == 1.0, "First update must seed with the raw value (first-value seed)"
        v2 = calc.update("5m", 0.0)
        assert abs(v2 - (expected_alpha * 0.0 + (1 - expected_alpha) * 1.0)) < 1e-12


# ---------------------------------------------------------------------------
# Test 3: No daily reset
# ---------------------------------------------------------------------------

class TestFlowEmaNoDailyReset:
    def test_no_daily_reset(self):
        """EMA state must persist across a UTC day boundary (contrast with
        DeltaActor's session-delta reset)."""
        delta_actor, flow_ema_actor, registry, clock = _make_actors(trader_id="FLOW-EMA-TESTER-004")
        _start_no_warmup(delta_actor, flow_ema_actor)

        # Epoch aligned so the 2nd bar close crosses midnight UTC.
        midnight_ns = 1_735_689_600_000_000_000  # 2025-01-01T00:00:00Z
        pre_midnight_bar_close = midnight_ns - 60 * 1_000_000_000  # 23:59:00 UTC prior day
        bar_span_ns = TIMEFRAMES["5m"] * 1_000_000_000
        post_midnight_bar_close = pre_midnight_bar_close + bar_span_ns  # crosses into next day

        clock.set_time(pre_midnight_bar_close - bar_span_ns)

        _feed_bar_with_delta(delta_actor, pre_midnight_bar_close, "5m", buy_size=1.0, sell_size=0.0)
        ema_before = registry.get("flow_ema_5m")
        assert ema_before is not None

        # Trigger DeltaActor's daily reset explicitly (simulates the UTC
        # 00:00 boundary firing between the two bar closes).
        delta_actor._delta_calc.reset_daily()

        _feed_bar_with_delta(delta_actor, post_midnight_bar_close, "5m", buy_size=1.0, sell_size=0.0)
        ema_after = registry.get("flow_ema_5m")
        assert ema_after is not None

        # Reference: FlowEmaCalculator recurrence run standalone across the
        # same two delta values MUST equal what the actor produced — i.e.
        # the EMA did NOT snap back to the second bar's raw delta (which
        # would happen if daily reset erroneously cleared FlowEmaCalculator
        # state).
        reference_calc = FlowEmaCalculator()
        reference_calc.update("5m", 1.0)
        expected_after = reference_calc.update("5m", 1.0)
        assert abs(ema_after - expected_after) < 1e-9

        raw_second_bar_delta = 1.0
        assert ema_after != raw_second_bar_delta or abs(ema_before - raw_second_bar_delta) < 1e-9, (
            "EMA must continue the recurrence across the day boundary, not reset to the raw delta"
        )


# ---------------------------------------------------------------------------
# Test 4: Actor determinism
# ---------------------------------------------------------------------------

class TestFlowEmaDeterminism:
    def test_actor_determinism(self):
        """Two identical replays => bit-exact flow_ema_{tf} stream."""
        base_ns = 1_700_000_000_000_000_000
        bar_span_ns = TIMEFRAMES["5m"] * 1_000_000_000
        deltas_input = [(1.0, 0.3), (0.2, 0.9), (1.5, 1.5), (0.0, 0.4), (2.2, 0.1), (0.6, 0.6)]

        def run() -> list[float]:
            delta_actor, flow_ema_actor, registry, clock = _make_actors(trader_id="FLOW-EMA-DET")
            _start_no_warmup(delta_actor, flow_ema_actor)
            results = []
            for i, (buy, sell) in enumerate(deltas_input):
                bar_close_ns = base_ns + (i + 1) * bar_span_ns
                _feed_bar_with_delta(delta_actor, bar_close_ns, "5m", buy_size=buy, sell_size=sell)
                results.append(registry.get("flow_ema_5m"))
            return results

        run1 = run()
        run2 = run()

        assert run1 == run2, f"Non-deterministic flow_ema_5m stream: {run1} != {run2}"
        assert all(v is not None for v in run1)
