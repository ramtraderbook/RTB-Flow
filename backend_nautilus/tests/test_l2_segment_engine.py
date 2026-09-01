"""Synthetic L2 input driving the real Nautilus 1.227.0 matching engine.

These fixtures prove native-engine behavior only; they are not Binance FIFO truth.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType, OrderSide
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy, StrategyConfig

from backend_nautilus.backtest.l2_native import _require_native_l2_support, add_l2_venue, native_l2_batches, require_native_l2_support
from backend_nautilus.backtest.l2_replay import L2Delta
from backend_nautilus.data.catalog_helpers import make_instrument


_TS = 1_700_000_000_000_000_000
_REQUIRED_VENUE_PARAMETERS = {"book_type", "liquidity_consumption", "queue_position"}


class _Probe(Strategy):
    def __init__(self, instrument_id, kind: str, quantity: str) -> None:
        super().__init__(StrategyConfig(strategy_id=f"L2-{kind.upper()}-PROBE"))
        self.instrument_id = instrument_id
        self.kind = kind
        self.quantity = quantity
        self.submitted = False
        self.fills: list[tuple[float, float, int]] = []

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self.instrument_id)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if self.submitted:
            return
        self.submitted = True
        if self.kind == "market":
            order = self.order_factory.market(self.instrument_id, OrderSide.BUY, Quantity.from_str(self.quantity))
        else:
            order = self.order_factory.limit(self.instrument_id, OrderSide.BUY, Quantity.from_str(self.quantity), Price.from_str("100.0"))
        self.submit_order(order)

    def on_order_filled(self, event) -> None:
        self.fills.append((float(event.last_px), float(event.last_qty), int(event.ts_event)))


def _tick(instrument_id, sequence: int, size: str, aggressor: AggressorSide) -> TradeTick:
    ts = _TS + sequence * 1_000_000
    return TradeTick(instrument_id, Price.from_str("100.0"), Quantity.from_str(size), aggressor, TradeId(f"T{sequence}"), ts, ts)


def _engine(kind: str, quantity: str, events: list[L2Delta], ticks: list[TradeTick]):
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId(f"L2-{kind.upper()}-TEST"), logging=LoggingConfig(log_level="ERROR"),
    ))
    add_l2_venue(
        engine, venue=Venue("BINANCE"), oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN, base_currency=USDT,
        starting_balances=[Money(100_000, USDT)], default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    probe = _Probe(instrument.id, kind, quantity)
    engine.add_strategy(probe)
    engine.add_data([*native_l2_batches(instrument.id, events), *ticks], sort=False)
    engine.sort_data()
    engine.run()
    orders = [(order.status.name, float(order.filled_qty), float(order.leaves_qty)) for order in engine.cache.orders()]
    engine.dispose()
    return probe.fills, orders


def test_native_guard_and_delta_semantics_are_pinned() -> None:
    require_native_l2_support()
    instrument = make_instrument()
    events = [
        L2Delta("CLEAR", None, None, None, _TS),
        L2Delta("ADD", "ask", 100.0, 1.0, _TS),
        L2Delta("UPDATE", "ask", 100.0, 2.0, _TS + 1),
        L2Delta("DELETE", "ask", 100.0, 0.0, _TS + 1),
    ]
    batches = native_l2_batches(instrument.id, events)
    assert [[delta.action.name for delta in batch.deltas] for batch in batches] == [["CLEAR", "ADD"], ["UPDATE", "DELETE"]]
    assert [delta.sequence for batch in batches for delta in batch.deltas] == [1, 2, 3, 4]
    assert [delta.ts_event for batch in batches for delta in batch.deltas] == [_TS, _TS, _TS + 1, _TS + 1]
    assert [[delta.flags for delta in batch.deltas] for batch in batches] == [[0, 128], [0, 128]]


def test_native_guard_fails_closed_for_wrong_version() -> None:
    with pytest.raises(RuntimeError, match="requires NautilusTrader 1.227.0"):
        _require_native_l2_support("1.226.0", _REQUIRED_VENUE_PARAMETERS)


@pytest.mark.parametrize("missing", sorted(_REQUIRED_VENUE_PARAMETERS))
def test_native_guard_fails_closed_for_each_missing_venue_parameter(missing: str) -> None:
    with pytest.raises(RuntimeError, match=missing):
        _require_native_l2_support("1.227.0", _REQUIRED_VENUE_PARAMETERS - {missing})


def test_real_engine_consumes_multilevel_liquidity_and_leaves_partial_market_order() -> None:
    instrument = make_instrument()
    events = [L2Delta("CLEAR", None, None, None, _TS), L2Delta("ADD", "ask", 100, 1, _TS), L2Delta("ADD", "ask", 101, 2, _TS)]
    fills, orders = _engine("market", "4.000", events, [_tick(instrument.id, 1, "1.000", AggressorSide.BUYER), _tick(instrument.id, 2, "1.000", AggressorSide.BUYER)])
    assert [(price, quantity) for price, quantity, _ in fills] == [(100.0, 1.0), (101.0, 2.0)]
    assert [timestamp for _, _, timestamp in fills] == [_TS + 1_000_000, _TS + 1_000_000]
    assert orders == [("PARTIALLY_FILLED", 3.0, 1.0)]


def test_real_engine_uses_conservative_resting_limit_queue() -> None:
    instrument = make_instrument()
    events = [L2Delta("CLEAR", None, None, None, _TS), L2Delta("ADD", "bid", 100, 1, _TS), L2Delta("ADD", "ask", 101, 1, _TS)]
    fills, orders = _engine("limit", "1.000", events, [_tick(instrument.id, 1, "0.100", AggressorSide.SELLER), _tick(instrument.id, 2, "0.500", AggressorSide.SELLER), _tick(instrument.id, 3, "1.000", AggressorSide.SELLER), _tick(instrument.id, 4, "1.000", AggressorSide.SELLER)])
    assert [(price, quantity) for price, quantity, _ in fills] == [(100.0, 0.5), (100.0, 0.5)]
    assert [timestamp for _, _, timestamp in fills] == [_TS + 3_000_000, _TS + 4_000_000]
    assert orders == [("FILLED", 1.0, 0.0)]


def test_real_engine_keeps_resting_order_through_clear_and_genuine_reseed() -> None:
    """CLEAR removes book data, not a native resting order or its queue behavior."""
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("L2-QUEUE-CLEAR-TEST"), logging=LoggingConfig(log_level="ERROR"),
    ))
    add_l2_venue(engine, venue=Venue("BINANCE"), oms_type=OmsType.NETTING,
                 account_type=AccountType.MARGIN, base_currency=USDT,
                 starting_balances=[Money(100_000, USDT)], default_leverage=Decimal("5"))
    engine.add_instrument(instrument)
    probe = _Probe(instrument.id, "limit", "1.000")
    engine.add_strategy(probe)
    engine.add_data([
        *native_l2_batches(instrument.id, [L2Delta("CLEAR", None, None, None, _TS),
                                            L2Delta("ADD", "bid", 100, 1, _TS),
                                            L2Delta("ADD", "ask", 101, 1, _TS)]),
        _tick(instrument.id, 1, "0.100", AggressorSide.SELLER),
    ], sort=False)
    engine.sort_data(); engine.run(streaming=True); engine.clear_data()
    assert [(order.status.name, float(order.filled_qty)) for order in engine.cache.orders()] == [("ACCEPTED", 0.0)]
    reseed = _TS + 2_000_000
    engine.add_data([
        *native_l2_batches(instrument.id, [L2Delta("CLEAR", None, None, None, reseed),
                                            L2Delta("ADD", "bid", 100, 1, reseed),
                                            L2Delta("ADD", "ask", 101, 1, reseed)]),
        _tick(instrument.id, 3, "0.500", AggressorSide.SELLER),
        _tick(instrument.id, 4, "1.000", AggressorSide.SELLER),
        _tick(instrument.id, 5, "1.000", AggressorSide.SELLER),
    ], sort=False)
    engine.sort_data(); engine.run(streaming=True)
    assert [(price, quantity) for price, quantity, _ in probe.fills] == [(100.0, 0.5), (100.0, 0.5)]
    assert [(order.status.name, float(order.filled_qty)) for order in engine.cache.orders()] == [("FILLED", 1.0)]
    engine.end(); engine.dispose()


class _FixtureBoundaryStrategy:
    """Synthetic segment harness; it does not certify production fills."""

    def __init__(self, orders: int, positions: int) -> None:
        self.orders = orders
        self.positions = positions
        self.calls = 0

    def censor_l2_segment_boundary(self):
        self.calls += 1
        return {"censored_orders": self.orders, "censored_positions": self.positions}


def test_l2_segment_lifecycle_excludes_short_ranges_and_keeps_measured_reason() -> None:
    """Synthetic segments exercise lifecycle policy, not production raw-L2 evidence."""
    from backend_nautilus.backtest.l2_lifecycle import L2Segment, SegmentExecutionState, run_l2_segments

    made = []
    def make_state():
        engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
        made.append(engine)
        return SegmentExecutionState(engine, Venue("BINANCE"), [object()], _FixtureBoundaryStrategy(0, 0), object())

    results = run_l2_segments(
        [L2Segment("short", 0, 999), L2Segment("eligible", 1_000, 2_000)],
        warmup_ms=900,
        safety_margin_ms=100,
        make_state=make_state,
        replay=lambda state, segment: [],
    )
    assert [(item.segment_id, item.eligible, item.duration_ms, item.reason) for item in results] == [
        ("short", False, 999, "duration_below_warmup_plus_margin"),
        ("eligible", True, 1_000, None),
    ]
    assert len(made) == 1
    made[0].dispose()


def test_l2_segment_lifecycle_uses_fresh_real_engine_state_and_censors_boundary() -> None:
    """Synthetic segments drive real engines; no fixture claims exchange FIFO truth."""
    from backend_nautilus.backtest.l2_lifecycle import L2Segment, SegmentExecutionState, run_l2_segments

    made = []
    strategies = []
    def make_state():
        engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
        strategy = _FixtureBoundaryStrategy(2, 1)
        made.append((engine, Venue("BINANCE"), [object()], strategy, object()))
        strategies.append(strategy)
        return SegmentExecutionState(*made[-1])

    def replay(state, segment):
        return [
            {"status": "CLOSED", "entry_time": segment.start_ms + 1, "exit_time": segment.end_ms - 1, "pnl_net": 3.5},
            {"status": "CLOSED", "entry_time": segment.start_ms + 1, "exit_time": segment.end_ms + 1, "pnl_net": 99.0},
        ]

    results = run_l2_segments(
        [L2Segment("one", 0, 2_000), L2Segment("two", 3_000, 5_000)],
        warmup_ms=500,
        safety_margin_ms=100,
        make_state=make_state,
        replay=replay,
    )
    assert made[0][0] is not made[1][0]
    assert made[0][1] is not made[1][1]
    assert made[0][2] is not made[1][2]
    assert made[0][3] is not made[1][3]
    assert made[0][4] is not made[1][4]
    assert [(item.censored_orders, item.censored_positions, item.contained_trades, item.contained_pnl) for item in results] == [(2, 1, 1, 3.5), (2, 1, 1, 3.5)]
    assert [strategy.calls for strategy in strategies] == [1, 1]
    for engine, *_ in made:
        engine.dispose()


def test_l2_segment_lifecycle_rejects_reused_execution_state() -> None:
    """A factory reuse is a lifecycle violation, even with synthetic segment inputs."""
    from backend_nautilus.backtest.l2_lifecycle import L2Segment, SegmentExecutionState, run_l2_segments

    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    state = SegmentExecutionState(engine, Venue("BINANCE"), [object()], _FixtureBoundaryStrategy(0, 0), object())
    with pytest.raises(RuntimeError, match="reused"):
        run_l2_segments(
            [L2Segment("one", 0, 2_000), L2Segment("two", 3_000, 5_000)],
            warmup_ms=500,
            safety_margin_ms=100,
            make_state=lambda: state,
            replay=lambda state, segment: [],
        )


def test_l2_lifecycle_normalizes_native_nanosecond_ledger_times() -> None:
    """Synthetic ledger rows use the real Nautilus nanosecond timestamp shape."""
    from backend_nautilus.backtest.l2_lifecycle import L2Segment, SegmentExecutionState, run_l2_segments

    start_ms = 1_700_000_000_000
    segment = L2Segment("native", start_ms, start_ms + 2_000)
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    state = SegmentExecutionState(engine, Venue("BINANCE"), [object()], _FixtureBoundaryStrategy(0, 0), object())
    result = run_l2_segments(
        [segment], warmup_ms=1, safety_margin_ms=1, make_state=lambda: state,
        replay=lambda state, segment: [
            {"status": "CLOSED", "entry_ts": (start_ms + 1) * 1_000_000, "exit_ts": (start_ms + 1_999) * 1_000_000, "pnl_net": 4.5},
            {"status": "CLOSED", "entry_ts": (start_ms + 1) * 1_000_000, "exit_ts": (start_ms + 2_001) * 1_000_000, "pnl_net": 99.0},
        ],
    )[0]
    assert result.contained_trades == 1
    assert result.contained_pnl == 4.5


@pytest.mark.parametrize("failure", ("replay", "censor", "end"))
def test_l2_lifecycle_always_censors_ends_and_disposes_after_failures(failure: str) -> None:
    """Failure paths release real-engine ownership without inventing a close."""
    from backend_nautilus.backtest.l2_lifecycle import L2Segment, SegmentExecutionState, run_l2_segments

    calls: list[str] = []

    class Engine:
        def end(self):
            calls.append("end")
            if failure == "end":
                raise RuntimeError("end")

        def dispose(self):
            calls.append("dispose")

    class Strategy:
        def censor_l2_segment_boundary(self):
            calls.append("censor")
            if failure == "censor":
                raise RuntimeError("censor")
            return {"censored_orders": 0, "censored_positions": 0}

    def replay(_state, _segment):
        calls.append("replay")
        if failure == "replay":
            raise RuntimeError("replay")
        return []

    with pytest.raises(RuntimeError, match=failure):
        run_l2_segments(
            [L2Segment("eligible", 0, 10)], warmup_ms=1, safety_margin_ms=1,
            make_state=lambda: SegmentExecutionState(Engine(), object(), [], Strategy(), object()),
            replay=replay,
        )
    assert calls == ["replay", "censor", "end", "dispose"]


class _CancelProbe(Strategy):
    """Real native limit-order strategy for boundary-cancellation evidence."""

    def __init__(self, instrument_id) -> None:
        super().__init__(StrategyConfig(strategy_id="L2-BOUNDARY-CANCEL-PROBE"))
        self.instrument_id = instrument_id
        self.submitted = False
        self.censorship = None

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self.instrument_id)

    def on_trade_tick(self, tick: TradeTick) -> None:
        if not self.submitted:
            self.submitted = True
            self.submit_order(self.order_factory.limit(
                self.instrument_id, OrderSide.BUY, Quantity.from_str("1.000"), Price.from_str("90.0"),
            ))
        elif self.censorship is None:
            self.censorship = self.censor_l2_segment_boundary()

    def censor_l2_segment_boundary(self):
        from backend_nautilus.backtest.l2_lifecycle import censor_l2_segment_boundary
        return censor_l2_segment_boundary(self)


def test_l2_boundary_cancels_real_native_order_and_next_engine_cache_is_flat() -> None:
    """No custom matcher: a real native order must reach terminal CANCELED."""
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    add_l2_venue(engine, venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                 base_currency=USDT, starting_balances=[Money(100_000, USDT)], default_leverage=Decimal("5"))
    engine.add_instrument(instrument)
    probe = _CancelProbe(instrument.id)
    engine.add_strategy(probe)
    engine.add_data([
        *native_l2_batches(instrument.id, [L2Delta("CLEAR", None, None, None, _TS), L2Delta("ADD", "bid", 100, 1, _TS)]),
        _tick(instrument.id, 1, "1.000", AggressorSide.SELLER),
        _tick(instrument.id, 2, "1.000", AggressorSide.SELLER),
    ], sort=False)
    engine.sort_data()
    engine.run()
    assert probe.censorship == {"censored_orders": 1, "censored_positions": 0}
    assert engine.cache.orders()[0].status.name == "CANCELED"
    engine.end()
    engine.dispose()

    from backend_nautilus.backtest.event_ledger import NativeEventLedger
    next_engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    assert list(next_engine.cache.orders()) == []
    assert list(next_engine.cache.positions()) == []
    assert NativeEventLedger().native_trade_history == []
    next_engine.dispose()

