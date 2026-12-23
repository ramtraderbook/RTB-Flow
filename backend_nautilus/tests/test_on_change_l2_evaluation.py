"""Tests for on_change evaluation driven by L2 depth snapshots — S18..S22.

Real BacktestEngine runs with synthetic books/trades only. No real L2 files are
loaded, no cache is touched, and depth stays SCREENING-only.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarSpecification, BarType, CustomData, DataType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, BarAggregation, OmsType, PriceType
from nautilus_trader.model.identifiers import ClientId, InstrumentId, TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money, Quantity

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import BucketedDepthSnapshot, RawL2Snapshot
from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
from backend_nautilus.indicators.depth.exhaustion_actor import ExhaustionActor
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.indicators.depth.pulling_actor import PullingActor
from backend_nautilus.indicators.depth.wall_actor import WallActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)
from backend_nautilus.tests._venue_helpers import add_fidelity_venue

BASE_MS = 1_785_542_400_000
_ENGINE_STRATEGIES: dict[int, object] = {}


def _condition(indicator: str, operator: str = "==", value=True, module: str = "depth") -> dict:
    return {
        "module": module,
        "indicator": indicator,
        "operator": operator,
        "value": value,
        "description": f"watch {indicator}",
    }


def _write_yaml(
    tmp_path: Path,
    name: str,
    *,
    conditions=None,
    evaluation=None,
    extra=None,
) -> None:
    data = {
        "name": name,
        "version": "2.0",
        "description": "S18-S22 on_change L2 probe",
        "direction": "LONG",
        "enabled": True,
        "primary_timeframe": "5m",
        "cooldown_seconds": 0,
        "max_daily_trades": 10,
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": conditions if conditions is not None else [
            _condition("layering_signal", "==", "BULLISH"),
        ],
        "optional_conditions": {"min_required": 0, "conditions": []},
        "exit_conditions": [],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": {"sizing_mode": "convergence", "base_pct": 5.0, "max_pct": 10.0},
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
        "evaluation": evaluation if evaluation is not None else {"mode": "on_change"},
    }
    if extra:
        data.update(extra)
    (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _make_engine(
    tmp_path: Path,
    name: str,
    *,
    conditions=None,
    evaluation=None,
    extra=None,
    actor_factories=(),
    strategy_first: bool = False,
    ohlcv_close: float | None = None,
    load_all: bool = False,
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    _write_yaml(tmp_path, name, conditions=conditions, evaluation=evaluation, extra=extra)
    instrument = make_instrument()
    registry = RegistryAdapter()
    if ohlcv_close is not None:
        registry.set("ohlcv_close", ohlcv_close)
    config = BacktestConfig(
        strategy_file=str(tmp_path),
        strategy_name=name,
        execution_mode="nautilus_trade_fill",
        initial_capital=100_000.0,
        leverage=5,
        native_bracket_exits=True,
        liquidation_halt_enabled=False,
        funding_settlement_enabled=False,
    )
    strategy = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=registry,
        backtest_mode="precise",
        depth_active=True,
        backtest_config=config,
        strategy_name=None if load_all else name,
        execution_mode="nautilus_trade_fill",
    ))
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("T5-L2-PROBE-001"),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine,
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(100_000.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)
    actors = [factory(registry, instrument.id) for factory in actor_factories]
    if strategy_first:
        engine.add_strategy(strategy)
        for actor in actors:
            engine.add_actor(actor)
    else:
        for actor in actors:
            engine.add_actor(actor)
        engine.add_strategy(strategy)
    _ENGINE_STRATEGIES[id(engine)] = strategy
    return engine, strategy, registry, instrument


def _trade(instrument, ts_ms: int, price: float = 50000.0) -> TradeTick:
    ts_ns = (BASE_MS + ts_ms) * 1_000_000
    return TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(price),
        size=Quantity.from_str("0.001"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(ts_ms)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _raw_book(
    instrument,
    ts_ms: int,
    *,
    gap: bool = False,
    no_data: bool = False,
    reseed: bool = False,
    bids=None,
    asks=None,
) -> RawL2Snapshot:
    bids = bids if bids is not None else [(50000.0, 1.0)]
    asks = asks if asks is not None else [(50100.0, 1.0)]
    ts_ns = (BASE_MS + ts_ms) * 1_000_000
    return RawL2Snapshot(
        instrument_id=instrument.id,
        bid_prices=[p for p, _ in bids],
        bid_qtys=[q for _, q in bids],
        ask_prices=[p for p, _ in asks],
        ask_qtys=[q for _, q in asks],
        gap=gap,
        no_data=no_data,
        reseed=reseed,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _bucketed_book(instrument, ts_ms: int, *, mark_price: float = 70250.0) -> BucketedDepthSnapshot:
    ts_ns = (BASE_MS + ts_ms) * 1_000_000
    return BucketedDepthSnapshot(
        instrument_id=instrument.id,
        bid_prices=[70200.0, 70100.0, 70000.0, 69900.0, 69800.0],
        bid_qtys=[1.0, 1.1, 1.2, 1.3, 1.4],
        ask_prices=[70300.0, 70400.0, 70500.0, 70600.0, 70700.0],
        ask_qtys=[2.0, 2.1, 2.2, 2.3, 2.4],
        mark_price=mark_price,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _bucketed_depth_snapshot(
    instrument, ts_ms: int, *, bid_prices, bid_qtys, ask_prices, ask_qtys,
    mark_price: float = 70050.0,
) -> BucketedDepthSnapshot:
    ts_ns = (BASE_MS + ts_ms) * 1_000_000
    return BucketedDepthSnapshot(
        instrument_id=instrument.id,
        bid_prices=list(bid_prices),
        bid_qtys=list(bid_qtys),
        ask_prices=list(ask_prices),
        ask_qtys=list(ask_qtys),
        mark_price=mark_price,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _feed_events(engine, events) -> None:
    from scripts.run_backtest_nautilus import _add_replay_trade_batch

    client_id = ClientId("BINANCE")
    strategy = _ENGINE_STRATEGIES.get(id(engine))
    for kind, item in events:
        if kind == "trade":
            instrument = engine.cache.instrument(item.instrument_id)
            _add_replay_trade_batch(
                engine, instrument, [item],
                feed_bracket_quotes=True, intrabar_strategy=strategy,
            )
        elif kind == "raw":
            engine.add_data(
                [CustomData(DataType(RawL2Snapshot), item)],
                client_id=client_id,
                sort=False,
            )
        elif kind == "bucketed":
            engine.add_data(
                [CustomData(DataType(BucketedDepthSnapshot), item)],
                client_id=client_id,
                sort=False,
            )
        elif kind == "bar":
            engine.add_data([item], sort=False)
        else:
            raise AssertionError(f"unknown event kind: {kind}")
    engine.sort_data()
    engine.run(streaming=True)


class _TradePublisher(Actor):
    """Acts like a tick-driven publisher: updates registry on each trade."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId, *, updates):
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._updates = updates

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self._instrument_id)

    def on_trade_tick(self, tick: TradeTick) -> None:
        price = float(tick.price)
        ts_ms = int(tick.ts_event // 1_000_000) - BASE_MS
        for key, value in self._updates(price, ts_ms).items():
            self._registry.set(key, value)


class _SnapshotPublisher(Actor):
    """Publishes synthetic watched depth keys on snapshots (no real feeds)."""

    def __init__(self, registry: RegistryAdapter, instrument_id: InstrumentId, *, key: str,
                 value, cleared_value=None, data_cls=RawL2Snapshot):
        super().__init__()
        self._registry = registry
        self._instrument_id = instrument_id
        self._key = key
        self._value = value
        self._cleared_value = cleared_value
        self._data_cls = data_cls

    def on_start(self) -> None:
        self.subscribe_data(DataType(self._data_cls), instrument_id=self._instrument_id)

    def on_data(self, data) -> None:
        if not isinstance(data, self._data_cls):
            return
        value = self._cleared_value if (getattr(data, "gap", False)
                                        or getattr(data, "no_data", False)
                                        or getattr(data, "reseed", False)) else self._value
        self._registry.set(self._key, value)


def _spy_evaluate(strategy):
    calls = []
    original = strategy._evaluate

    def spy(now_ms, price_override=None):
        calls.append((now_ms, price_override))
        return original(now_ms, price_override=price_override)

    strategy._evaluate = spy
    return calls


def _order_events(engine):
    from nautilus_trader.model.events import OrderFilled

    return [
        event
        for order in engine.cache.orders()
        for event in order.events
        if isinstance(event, OrderFilled)
    ]


def _entry_orders(engine):
    return [
        order
        for order in engine.cache.orders()
        if any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
    ]


# ─────────────────────────────────────────────────────────────────────────────
# S19 — snapshot comparison runs only after every depth actor processed it
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("strategy_first", [False, True])
def test_s19_bucketed_depth_strategy_runs_after_every_depth_actor(tmp_path, strategy_first):
    conditions = [
        _condition("dom_mid_price", ">", 0),
        _condition("wall_dominant", "==", "NEUTRAL"),
        _condition("exhaustion_signal", "==", "NONE"),
    ]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s19_bucketed_order_probe",
        conditions=conditions,
        actor_factories=(
            lambda registry, iid: DepthSnapshotActor(registry=registry, instrument_id=iid),
            lambda registry, iid: WallActor(registry=registry, instrument_id=iid),
            lambda registry, iid: ExhaustionActor(registry=registry, instrument_id=iid),
        ),
        strategy_first=strategy_first,
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("bucketed", _bucketed_book(instrument, 2_000)),
        ])
        assert len(strategy.signals) == 1
        signal = strategy.signals[0]
        assert signal.type.value == "LONG"
        assert signal.timestamp == BASE_MS + 2_000
        assert signal.price == pytest.approx(50000.0)
    finally:
        engine.dispose()


@pytest.mark.parametrize("strategy_first", [False, True])
def test_s19_raw_l2_strategy_runs_after_every_depth_actor(tmp_path, strategy_first):
    bids = [(p, 10.0 if p in (50097.0, 50098.0, 50099.0) else 0.01)
            for p in range(50090, 50100)]
    asks = [(50100.0 + i, 1.0) for i in range(5)]
    conditions = [
        _condition("layering_signal", "==", "BULLISH"),
        _condition("pulling_dominant", "==", "NEUTRAL"),
    ]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s19_raw_order_probe",
        conditions=conditions,
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
            lambda registry, iid: PullingActor(registry=registry, instrument_id=iid),
        ),
        strategy_first=strategy_first,
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000, bids=bids, asks=asks)),
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=asks)),
        ])
        assert len(strategy.signals) == 1
        signal = strategy.signals[0]
        assert signal.type.value == "LONG"
        assert signal.timestamp == BASE_MS + 3_000
        assert signal.price == pytest.approx(50000.0)
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S18 — subscription follows watched depth keys only
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "indicators, expected",
    [
        (["layering_signal"], ["RawL2Snapshot"]),
        (["dom_mid_price"], ["BucketedDepthSnapshot"]),
        (["layering_signal", "dom_mid_price"], ["BucketedDepthSnapshot", "RawL2Snapshot"]),
    ],
)
def test_s18_subscribes_only_to_data_classes_feeding_watched_depth_keys(
    tmp_path, indicators, expected,
):
    conditions = [
        _condition(ind, ">" if ind == "dom_mid_price" else "==",
                   "BULLISH" if ind == "layering_signal" else 0)
        for ind in indicators
    ]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s18_subscription_probe",
        conditions=conditions,
        ohlcv_close=50000.0,
    )
    seen = []
    original_on_data = strategy.on_data

    def spy_on_data(data):
        seen.append(type(data).__name__)
        return original_on_data(data)

    strategy.on_data = spy_on_data
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
            ("bucketed", _bucketed_book(instrument, 3_000)),
        ])
        assert sorted(seen) == sorted(expected)
    finally:
        engine.dispose()


def test_s18_strategy_without_depth_keys_subscribes_to_nothing(tmp_path):
    conditions = [_condition("entry_ready", "==", True, module="general")]

    class _Publisher(Actor):
        def __init__(self, registry, instrument_id):
            super().__init__()
            self._registry = registry
            self._instrument_id = instrument_id

        def on_start(self):
            self.subscribe_trade_ticks(self._instrument_id)
            self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self._instrument_id)

        def on_trade_tick(self, tick):
            ts_ms = int(tick.ts_event // 1_000_000) - BASE_MS
            self._registry.set("ohlcv_close", float(tick.price))
            self._registry.set("entry_ready", ts_ms >= 3_000)

        def on_data(self, data):
            if isinstance(data, RawL2Snapshot):
                self._registry.set("entry_ready", True)

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s18_no_depth_subscription_probe",
        conditions=conditions,
        actor_factories=(_Publisher,),
    )
    seen = []
    original_on_data = strategy.on_data

    def spy_on_data(data):
        seen.append(type(data).__name__)
        return original_on_data(data)

    strategy.on_data = spy_on_data
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000, 50010.0)),
        ])
        assert seen == []
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 3_000
        assert strategy.signals[0].price == pytest.approx(50010.0)
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S18/S20 — snapshot-driven evaluation, time and price
# ─────────────────────────────────────────────────────────────────────────────


def test_s18_snapshot_evaluates_without_waiting_for_a_trade(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s18_no_wait_trade_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
        ])
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 2_000
    finally:
        engine.dispose()


def test_s20_snapshot_evaluation_uses_snapshot_time_and_last_trade_price(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s20_last_trade_price_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("trade", _trade(instrument, 1_500, 51000.0)),
            # Book prices are deliberately far from the last trade price.
            ("raw", _raw_book(instrument, 2_000, bids=[(99.0, 1.0)], asks=[(101.0, 1.0)])),
        ])
        assert len(strategy.signals) == 1
        signal = strategy.signals[0]
        assert signal.timestamp == BASE_MS + 2_000
        assert signal.price == pytest.approx(51000.0)
        assert signal.entry_price == pytest.approx(51000.0)
    finally:
        engine.dispose()


def test_s20_same_timestamp_trade_precedes_snapshot_and_fills_only_on_later_trade(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s20_same_ts_fill_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            # Same timestamp: trade precedes snapshot, so the last processed
            # trade price is 50500 when the snapshot evaluation runs.
            ("trade", _trade(instrument, 2_000, 50500.0)),
            ("raw", _raw_book(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000, 50200.0)),
        ])
        assert len(strategy.signals) == 1
        signal = strategy.signals[0]
        assert signal.timestamp == BASE_MS + 2_000
        assert signal.price == pytest.approx(50500.0)
        fills = _order_events(engine)
        buys = [event for event in fills if event.order_side.name == "BUY"]
        assert buys
        assert {event.ts_event for event in buys} == {(BASE_MS + 3_000) * 1_000_000}
        assert min(float(event.last_px) for event in buys) == pytest.approx(50200.0)
        assert max(float(event.last_px) for event in buys) <= 50200.1 + 1e-9
    finally:
        engine.dispose()


def test_s20_no_evaluation_before_first_trade_and_pending_retries_on_first_trade(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s20_before_first_trade_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000)),
            ("trade", _trade(instrument, 2_000, 50000.0)),
        ])
        # Only the first trade (armed by the pending snapshot change) evaluates.
        assert calls == [(BASE_MS + 2_000, 50000.0)]
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 2_000
        assert strategy.signals[0].price == pytest.approx(50000.0)
    finally:
        engine.dispose()


def test_s18_same_change_is_not_evaluated_twice_by_snapshot_and_next_trade(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s18_no_double_eval_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000, 50200.0)),
        ])
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 2_000, 50000.0),
        ]
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 2_000
    finally:
        engine.dispose()


def test_s18_pending_change_retries_on_a_snapshot_without_new_trade(tmp_path):
    engine, strategy, registry, instrument = _make_engine(
        tmp_path,
        "s18_pending_snapshot_retry_probe",
        actor_factories=(
            lambda r, iid: _TradePublisher(
                r, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "layering_signal": "BULLISH" if ts_ms == 1_000 else None,
                },
            ),
        ),
    )
    strategy.set_signal_start_ms(BASE_MS + 1_500)
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
        ])
        assert calls == [(BASE_MS + 2_000, 50000.0)]
        assert len(strategy.signals) == 1
        signal = strategy.signals[0]
        assert signal.timestamp == BASE_MS + 2_000
        assert signal.price == pytest.approx(50000.0)
        assert registry.get("layering_signal") == "BULLISH"
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S21 — gaps, no_data and reseed
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("flag", ["gap", "no_data", "reseed"])
def test_s21_flagged_snapshot_does_not_trigger_and_cleared_value_does_not_enter(tmp_path, flag):
    conditions = [
        _condition("layering_signal", "!=", "BULLISH"),
        _condition("gate_open", "==", True, module="general"),
    ]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        f"s21_{flag}_probe",
        conditions=conditions,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
                cleared_value="NONE",
            ),
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "gate_open": ts_ms >= 2_500,
                },
            ),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
            ("trade", _trade(instrument, 2_500, 50000.0)),
        ])
        calls_before = list(calls)
        engine.clear_data()
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 3_000, **{flag: True})),
            ("trade", _trade(instrument, 4_000, 50000.0)),
        ])
        assert calls == calls_before
        assert strategy.signals == []
    finally:
        engine.dispose()


def test_s21_pending_change_stays_pending_through_gap_snapshot(tmp_path):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_pending_through_gap_probe",
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    strategy.set_signal_start_ms(BASE_MS + 1_500)
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=clean)),
            ("trade", _trade(instrument, 1_200, 50000.0)),
            ("raw", _raw_book(instrument, 1_500, bids=bids, asks=walls)),
            ("raw", _raw_book(instrument, 2_200, gap=True)),
            ("trade", _trade(instrument, 2_300, 50000.0)),
            ("raw", _raw_book(instrument, 2_800, bids=bids, asks=clean)),
        ])
        # Pending change blocked by the signal window; during the gap the
        # trade must not clear or evaluate it with the cleared depth value.
        # The valid clean publication releases the held key and evaluates once.
        assert calls == [(BASE_MS + 2_800, 50000.0)]
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 2_800
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S20/S10 — entry-bar clipping still starts at the fill
# ─────────────────────────────────────────────────────────────────────────────


def _make_5m_bar_ohlc(ts_event_ns: int, *, open_: float, high: float, low: float, close: float,
                      instrument):
    spec = BarSpecification(1, BarAggregation.MINUTE, PriceType.LAST)
    # Build the exact 5-MINUTE-LAST-EXTERNAL bar type used by the engine runner.
    from backend_nautilus.signals.yaml_signal_strategy import _5M_AGG, _5M_STEP

    spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    return Bar(
        bar_type=BarType(instrument.id, spec),
        open=instrument.make_price(open_),
        high=instrument.make_price(high),
        low=instrument.make_price(low),
        close=instrument.make_price(close),
        volume=Quantity.from_str("10.0"),
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )


def _run_snapshot_clip(tmp_path, *, pre_wick: bool):
    from scripts.run_backtest_nautilus import _finish_replay

    conditions = [_condition("entry_ready", "==", True, module="general")]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s20_snapshot_clip_probe",
        conditions=conditions,
        extra={
            "cooldown_seconds": 300,
            "stop_loss": {"type": "fixed_pct", "value": 1.0},
            "take_profit": {"type": "rr_ratio", "value": 5.0},
            "position_size": {"sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0},
            "exit_config": {
                "trailing": {
                    "enabled": True, "type": "percentage",
                    "activation_rr": 0.25, "pct": 0.1,
                },
                "tp1_close_pct": 100,
                "context_invalidation": False,
                "max_hold_seconds": 0,
            },
        },
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {"ohlcv_close": price},
            ),
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="entry_ready", value=True,
            ),
        ),
    )
    bar_start_ms = BASE_MS
    entry_ms = 2_000
    bar_close_ms = BASE_MS + 300_000
    bar_close_ns = bar_close_ms * 1_000_000
    tick_specs = [
        (1_000, 68200.0 if pre_wick else 68000.0),
        # Snapshot at 2000 triggers the entry evaluation; the MARKET order
        # fills on the next trade at 3000 (68000), after any pre-fill wick.
        (3_000, 68000.0),
        (4_000, 68000.0),
        (5_000, 68000.0),
        (bar_close_ms - BASE_MS + 1, 68000.0),
    ]
    events = [
        ("trade", _trade(instrument, 1_000, tick_specs[0][1])),
        ("raw", _raw_book(instrument, 2_000)),
        ("trade", _trade(instrument, 3_000, 68000.0)),
        ("trade", _trade(instrument, 4_000, 68000.0)),
        ("trade", _trade(instrument, 5_000, 68000.0)),
        ("trade", _trade(instrument, bar_close_ms - BASE_MS + 1, 68000.0)),
    ]
    high = 68200.0 if pre_wick else 68000.0
    bar = _make_5m_bar_ohlc(
        bar_close_ns, open_=68000.0, high=high, low=68000.0, close=68000.0,
        instrument=instrument,
    )
    try:
        _feed_events(engine, events)
        engine.add_data([bar], sort=False)
        engine.sort_data()
        engine.run(streaming=True)
        _finish_replay(
            engine, strategy, instrument, 68000.0, bar_close_ns + 1_000_000,
            maker_enabled=False, latency_args=None,
        )
        closed = [trade for trade in strategy.native_trades_for_metrics()
                  if trade.get("status") == "CLOSED"]
        assert closed
        return closed[-1]
    finally:
        engine.dispose()


def test_s20_snapshot_entry_bar_clipping_starts_at_fill(tmp_path):
    control = _run_snapshot_clip(tmp_path / "control", pre_wick=False)
    with_wick = _run_snapshot_clip(tmp_path / "pre", pre_wick=True)
    assert with_wick["entry_time"] == control["entry_time"]
    assert with_wick["exit_reason"] == "end_of_data_force_close"
    assert control["exit_reason"] == "end_of_data_force_close"


# ─────────────────────────────────────────────────────────────────────────────
# S22 — determinism
# ─────────────────────────────────────────────────────────────────────────────


def _run_deterministic_snapshot_scenario(case_dir: Path):
    engine, strategy, _registry, instrument = _make_engine(
        case_dir,
        "s22_determinism_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000, 50000.0)),
            ("raw", _raw_book(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000, 50100.0)),
        ])
        signals = [
            (
                sig.type.value, sig.strategy_name, sig.timestamp, sig.price,
                sig.entry_price, sig.stop_loss, sig.take_profit,
            )
            for sig in strategy.signals
        ]
        trades = json.dumps(strategy.native_trades_for_metrics(), sort_keys=True, default=str)
        return signals, trades
    finally:
        engine.dispose()


def test_s22_two_identical_l2_on_change_runs_give_identical_results(tmp_path):
    a = _run_deterministic_snapshot_scenario(tmp_path / "run_a")
    b = _run_deterministic_snapshot_scenario(tmp_path / "run_b")
    assert a == b
    assert a[0], "determinism run emitted no signal"


# ─────────────────────────────────────────────────────────────────────────────
# Parent review follow-up: discontinuity must not swallow non-depth changes,
# and deferred entries must be revalidated/refunded across intervening events.
# ─────────────────────────────────────────────────────────────────────────────


def test_s21_gap_snapshot_does_not_swallow_bar_close_non_depth_change(tmp_path):
    from backend_nautilus.signals.yaml_signal_strategy import _5M_AGG, _5M_STEP

    conditions = [
        _condition("layering_signal", "!=", "BULLISH"),
        _condition("entry_ready", "==", True, module="general"),
    ]

    class _BarGatePublisher(Actor):
        def __init__(self, registry, instrument_id):
            super().__init__()
            self._registry = registry
            self._instrument_id = instrument_id

        def on_start(self):
            spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
            self.subscribe_bars(BarType(self._instrument_id, spec))

        def on_bar(self, bar):
            self._registry.set("entry_ready", True)

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_gap_non_depth_probe",
        conditions=conditions,
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
            _BarGatePublisher,
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        bar = _make_5m_bar_ohlc(
            (BASE_MS + 300_000) * 1_000_000,
            open_=50000.0, high=50000.0, low=50000.0, close=50000.0,
            instrument=instrument,
        )
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=[(50000.0, 1.0)], asks=[(50100.0, 1.0)])),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("bar", bar),
            ("raw", _raw_book(instrument, 400_000, gap=True)),
            ("trade", _trade(instrument, 700_000, 50000.0)),
            ("raw", _raw_book(instrument, 800_000, bids=[(50000.0, 1.0)], asks=[(50100.0, 1.0)])),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 800_000, 50000.0),
        ]
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 800_000
        assert strategy.signals[0].price == pytest.approx(50000.0)
    finally:
        engine.dispose()

def test_s20_deferred_entry_at_signal_end_submits_nothing_and_refunds(tmp_path):
    name = "s20_signal_end_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    strategy.set_signal_end_ms(BASE_MS + 2_000)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 500, 50000.0)),
            ("raw", _raw_book(instrument, 1_000)),
        ])
        assert len(strategy.signals) == 1
        assert strategy._deferred_native_entry is not None
        assert engine.cache.orders() == []
        engine.clear_data()
        _feed_events(engine, [
            ("trade", _trade(instrument, 3_000, 50000.0)),
        ])
        assert strategy.signals == []
        assert strategy._daily_count.get(name, 0) == 0
        assert name not in strategy._last_signal_time
        assert strategy._deferred_native_entry is None
        assert strategy._pending_native_entry is None
        assert strategy._native_open_trade is None
        assert strategy._current_position is None
        assert engine.cache.orders() == []
        assert _order_events(engine) == []
        assert name in strategy._on_change_pending
    finally:
        engine.dispose()


def test_s20_deferred_entry_bar_close_between_snapshot_and_trade_has_no_action(tmp_path):
    name = "s20_deferred_bar_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 500, 50000.0)),
            ("raw", _raw_book(instrument, 1_000)),
        ])
        assert len(strategy.signals) == 1
        assert strategy._deferred_native_entry is not None
        assert engine.cache.orders() == []
        engine.clear_data()
        bars = [
            _make_5m_bar_ohlc(
                (BASE_MS + 7 * 3_600_000) * 1_000_000,
                open_=50000.0, high=100000.0, low=1.0, close=50000.0,
                instrument=instrument,
            ),
            _make_5m_bar_ohlc(
                (BASE_MS + 8 * 3_600_000) * 1_000_000,
                open_=50000.0, high=100000.0, low=1.0, close=50000.0,
                instrument=instrument,
            ),
        ]
        _feed_events(engine, [("bar", bar) for bar in bars])
        assert engine.cache.orders() == []
        assert _order_events(engine) == []
        assert strategy.native_trades_for_metrics() == []
        assert len(strategy.signals) == 1
        assert strategy._native_open_trade is None
        assert strategy._native_current_equity == pytest.approx(100_000.0)
        assert getattr(strategy, "funding_total", 0.0) == pytest.approx(0.0)
        assert getattr(strategy, "funding_windows_charged", 0) == 0
        assert getattr(strategy, "_native_max_mtm_drawdown_abs", 0.0) == pytest.approx(0.0)
        assert getattr(strategy, "breach_but_escaped", 0) == 0
        engine.clear_data()
        _feed_events(engine, [
            ("trade", _trade(instrument, 8 * 3_600_000 + 1_000, 50000.0)),
        ])
        assert len(_entry_orders(engine)) == 1
    finally:
        engine.dispose()


def test_s20_deferred_entry_guard_active_before_flush_stays_pending(tmp_path):
    name = "s20_guard_flush_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 500, 50000.0)),
            ("raw", _raw_book(instrument, 1_000)),
        ])
        assert len(strategy.signals) == 1
        assert strategy._deferred_native_entry is not None
        engine.clear_data()
        strategy._liq_halt_fired_this_bar = True
        _feed_events(engine, [
            ("trade", _trade(instrument, 3_000, 50000.0)),
        ])
        assert strategy.signals == []
        assert strategy._daily_count.get(name, 0) == 0
        assert strategy._deferred_native_entry is None
        assert strategy._current_position is None
        assert strategy._pending_native_entry is None
        assert engine.cache.orders() == []
        assert _order_events(engine) == []
        assert name in strategy._on_change_pending
        engine.clear_data()
        strategy._liq_halt_fired_this_bar = False
        _feed_events(engine, [
            ("trade", _trade(instrument, 4_000, 50000.0)),
        ])
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 4_000
        assert strategy._deferred_native_entry is not None  # S24: later trade
        engine.clear_data()
        _feed_events(engine, [
            ("trade", _trade(instrument, 5_000, 50000.0)),
        ])
        assert len(_entry_orders(engine)) == 1
    finally:
        engine.dispose()


def test_s20_deferred_entry_crosses_utc_day_with_consistent_counts(tmp_path):
    def run_case(case_dir, *, refuse: bool):
        name = "s20_day_probe"
        engine, strategy, _registry, instrument = _make_engine(
            case_dir,
            name,
            actor_factories=(
                lambda registry, iid: _SnapshotPublisher(
                    registry, iid, key="layering_signal", value="BULLISH",
                ),
            ),
            ohlcv_close=50000.0,
        )
        if refuse:
            strategy.set_signal_end_ms(BASE_MS - 500)
        try:
            _feed_events(engine, [
                ("trade", _trade(instrument, -5_000, 50000.0)),
                ("raw", _raw_book(instrument, -1_000)),
            ])
            assert len(strategy.signals) == 1
            assert strategy._daily_count.get(name, 0) == 1
            engine.clear_data()
            _feed_events(engine, [
                ("trade", _trade(instrument, 1_000, 50000.0)),
            ])
            assert strategy._daily_count.get(name, 0) == (0 if refuse else 1)
            assert all(value >= 0 for value in strategy._daily_count.values())
            if refuse:
                assert strategy.signals == []
                assert name not in strategy._last_signal_time
                assert _entry_orders(engine) == []
                assert name in strategy._on_change_pending
            else:
                assert len(strategy.signals) == 1
                assert strategy.signals[0].timestamp == BASE_MS - 1_000
                assert len(_entry_orders(engine)) == 1
        finally:
            engine.dispose()

    run_case(tmp_path / "success", refuse=False)
    run_case(tmp_path / "refused", refuse=True)


def test_s20_snapshot_after_utc_midnight_resets_daily_limit_before_evaluation(tmp_path):
    name = "s20_midnight_snapshot_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        extra={"max_daily_trades": 1},
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        # Previous day: establish trade memory and a consumed daily slot.
        _feed_events(engine, [
            ("trade", _trade(instrument, -5_000, 50000.0)),
        ])
        assert strategy._daily_count.get(name, 0) == 0
        strategy._daily_count[name] = 1
        engine.clear_data()
        # New UTC day snapshot arrives before any trade of the new day.
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000)),
        ])
        assert strategy._daily_count.get(name, 0) == 1
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 1_000
    finally:
        engine.dispose()


def test_s20_deferred_entry_blocks_other_strategy_and_keeps_it_pending(tmp_path):
    _write_yaml(
        tmp_path,
        "s20_second_probe",
        conditions=[_condition("layering_signal", "==", "BULLISH")],
    )
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s20_first_probe",
        conditions=[_condition("layering_signal", "==", "BULLISH")],
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
        load_all=True,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 500, 50000.0)),
            ("raw", _raw_book(instrument, 1_000)),
        ])
        assert len(strategy.signals) == 1
        winner = strategy.signals[0].strategy_name
        blocked = (set(strategy._strategies) - {winner}).pop()
        assert blocked in strategy._on_change_pending
        assert strategy._deferred_native_entry is not None
        assert engine.cache.orders() == []
        engine.clear_data()
        _feed_events(engine, [
            ("trade", _trade(instrument, 2_000, 50000.0)),
        ])
        assert [sig.strategy_name for sig in strategy.signals] == [winner]
        assert blocked in strategy._on_change_pending
        assert len(_entry_orders(engine)) == 1
    finally:
        engine.dispose()


def test_s20_on_stop_with_deferred_entry_has_no_phantom_results(tmp_path):
    name = "s20_on_stop_deferred_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 500, 50000.0)),
            ("raw", _raw_book(instrument, 1_000)),
        ])
        assert len(strategy.signals) == 1
        assert strategy._deferred_native_entry is not None
        engine.end()
        assert strategy.signals == []
        assert strategy.native_trades_for_metrics() == []
        assert strategy._native_open_trade is None
        assert strategy._current_position is None
        assert strategy._pending_native_entry is None
        assert strategy._deferred_native_entry is None
        assert engine.cache.orders() == []
        assert engine.cache.positions_open() == []
        assert float(engine.portfolio.net_position(instrument.id)) == 0.0
        assert strategy._native_current_equity == pytest.approx(100_000.0)
        assert strategy._daily_count.get(name, 0) == 0
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# L14 S21 (extended): hold depth keys across flagged snapshots until valid
# actor publication; compare against pre-gap remembered values.
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("flag", [None, "gap", "no_data", "reseed"])
def test_s14_s21_change_across_flagged_snapshot_is_evaluated_on_next_valid_book(tmp_path, flag):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_change_across_flag_probe",
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    events = [
        ("raw", _raw_book(instrument, 1_000, bids=bids, asks=walls)),
        ("trade", _trade(instrument, 1_050)),
    ]
    if flag:
        events.append(("raw", _raw_book(instrument, 3_000, **{flag: True})))
    events += [
        ("raw", _raw_book(instrument, 3_600, bids=bids, asks=clean)),
        ("trade", _trade(instrument, 3_650)),
    ]
    try:
        _feed_events(engine, events)
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [3_600]
    finally:
        engine.dispose()


@pytest.mark.parametrize("flag", ["gap", "no_data", "reseed"])
def test_s21_same_depth_value_across_flagged_snapshot_does_not_evaluate(tmp_path, flag):
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        f"s21_same_value_{flag}_probe",
        conditions=[_condition("layering_static_ask", "==", True)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=clean)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=clean, **{flag: True})),
            ("raw", _raw_book(instrument, 3_600, bids=bids, asks=clean)),
        ])
        assert calls == [(BASE_MS + 1_050, 50000.0)]
        assert strategy.signals == []
    finally:
        engine.dispose()


@pytest.mark.parametrize("flag", ["gap", "no_data", "reseed"])
def test_s21_trade_during_gap_does_not_evaluate_from_cleared_depth_value(tmp_path, flag):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        f"s21_trade_gap_{flag}_probe",
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=walls)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=walls, **{flag: True})),
            ("trade", _trade(instrument, 3_050, 50000.0)),
            ("raw", _raw_book(instrument, 3_600, bids=bids, asks=clean)),
            ("trade", _trade(instrument, 3_650, 50000.0)),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 3_600, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [3_600]
    finally:
        engine.dispose()


def test_s21_consecutive_flagged_snapshots_keep_pre_gap_value_until_valid_publish(tmp_path):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_consecutive_flags_probe",
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=walls)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=walls, gap=True)),
            ("raw", _raw_book(instrument, 3_100, bids=bids, asks=walls, no_data=True)),
            ("raw", _raw_book(instrument, 3_400, bids=bids, asks=clean)),
            ("raw", _raw_book(instrument, 3_600, bids=bids, asks=clean)),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 3_600, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [3_600]
    finally:
        engine.dispose()


def test_s21_valid_snapshot_within_throttle_after_gap_does_not_release_hold(tmp_path):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_throttle_gap_probe",
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=walls)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=walls, gap=True)),
            ("raw", _raw_book(instrument, 3_400, bids=bids, asks=clean)),
            ("raw", _raw_book(instrument, 3_600, bids=bids, asks=clean)),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 3_600, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [3_600]
    finally:
        engine.dispose()


@pytest.mark.parametrize("flag", ["gap", "no_data", "reseed"])
def test_s21_first_ever_snapshot_flagged_waits_for_valid_publication(tmp_path, flag):
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        f"s21_first_flagged_{flag}_probe",
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=clean, **{flag: True})),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 1_600, bids=bids, asks=clean)),
        ])
        assert calls == [(BASE_MS + 1_600, 50000.0)]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [1_600]
    finally:
        engine.dispose()


def test_s21_unthrottled_actor_releases_hold_only_on_ready_valid_publication(tmp_path):
    bids1 = [(50000.0, 10.0), (49900.0, 10.0)]
    bids2 = [(50000.0, 5.0), (49900.0, 10.0)]
    asks = [(50100.0, 10.0), (50200.0, 10.0)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_unthrottled_probe",
        conditions=[_condition("pulling_dominant", "==", "NEUTRAL")],
        actor_factories=(
            lambda registry, iid: PullingActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids1, asks=asks)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 1_100, bids=bids2, asks=asks)),
            ("raw", _raw_book(instrument, 2_000, bids=bids2, asks=asks, gap=True)),
            ("raw", _raw_book(instrument, 2_100, bids=bids2, asks=asks)),
            ("raw", _raw_book(instrument, 2_200, bids=bids2, asks=asks)),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 1_100, 50000.0),
            (BASE_MS + 2_200, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [2_200]
    finally:
        engine.dispose()


def test_s21_raw_gap_does_not_hold_bucketed_keys(tmp_path):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_raw_gap_bucket_compare_probe",
        conditions=[
            _condition("layering_static_ask", "==", True),
            _condition("dom_pressure", "==", "STRONG_BID"),
        ],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
            lambda registry, iid: DepthSnapshotActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=walls)),
            ("bucketed", _bucketed_depth_snapshot(
                instrument, 1_000, bid_prices=[70000.0, 69900.0], bid_qtys=[1.0, 1.0],
                ask_prices=[70100.0, 70200.0], ask_qtys=[1.0, 1.0],
            )),
            ("trade", _trade(instrument, 1_050, 50000.0)),
        ])
        assert calls == [(BASE_MS + 1_050, 50000.0)]
        engine.clear_data()
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=walls, gap=True)),
            ("bucketed", _bucketed_depth_snapshot(
                instrument, 3_600, bid_prices=[70000.0, 69900.0], bid_qtys=[10.0, 10.0],
                ask_prices=[70100.0, 70200.0], ask_qtys=[1.0, 1.0],
            )),
        ])
        # The bucketed key change is still compared/recorded as pending, but
        # the strategy is not evaluated while its raw depth key is held.
        assert calls == [(BASE_MS + 1_050, 50000.0)]
        assert "s21_raw_gap_bucket_compare_probe" in strategy._on_change_pending
        engine.clear_data()
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 4_200, bids=bids, asks=clean)),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 4_200, 50000.0),
        ]
    finally:
        engine.dispose()

def test_s20_deferred_snapshot_entry_logs_deferred_then_submitted(tmp_path, caplog):
    import logging

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s20_deferred_log_probe",
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        with caplog.at_level(logging.INFO, logger="signals.yaml_signal_strategy"):
            _feed_events(engine, [
                ("trade", _trade(instrument, 500, 50000.0)),
                ("raw", _raw_book(instrument, 1_000)),
            ])
            snapshot_msgs = [record.getMessage() for record in caplog.records]
            assert any("native entry deferred" in msg for msg in snapshot_msgs)
            assert not any("native entry submitted" in msg for msg in snapshot_msgs)
            engine.clear_data()
            _feed_events(engine, [
                ("trade", _trade(instrument, 2_000, 50000.0)),
            ])
            all_msgs = [record.getMessage() for record in caplog.records]
            assert any("native entry submitted" in msg for msg in all_msgs)
    finally:
        engine.dispose()


def test_s21_non_depth_change_during_gap_does_not_enter_on_cleared_book(tmp_path):
    from backend_nautilus.signals.yaml_signal_strategy import _5M_AGG, _5M_STEP

    clean = [(50100.0 + i, 1.0) for i in range(10)]
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]

    class _BarGatePublisher(Actor):
        def __init__(self, registry, instrument_id):
            super().__init__()
            self._registry = registry
            self._instrument_id = instrument_id

        def on_start(self):
            spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
            self.subscribe_bars(BarType(self._instrument_id, spec))

        def on_bar(self, bar):
            self._registry.set("gate_open", True)

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_invalid_book_gate_probe",
        conditions=[
            _condition("layering_static_ask", "==", False),
            _condition("gate_open", "==", True, module="general"),
        ],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
            _BarGatePublisher,
        ),
        ohlcv_close=50000.0,
    )
    calls = _spy_evaluate(strategy)
    try:
        bar = _make_5m_bar_ohlc(
            (BASE_MS + 4_000) * 1_000_000,
            open_=50000.0, high=50000.0, low=50000.0, close=50000.0,
            instrument=instrument,
        )
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=clean)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=clean, gap=True)),
            ("bar", bar),
            ("trade", _trade(instrument, 5_000, 50000.0)),
            ("raw", _raw_book(instrument, 6_000, bids=bids, asks=walls)),
            ("raw", _raw_book(instrument, 6_600, bids=bids, asks=clean)),
        ])
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS + 6_000, 50000.0),
            (BASE_MS + 6_600, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [6_600]
    finally:
        engine.dispose()


def test_s21_gap_holds_only_depth_watching_strategy_while_other_evaluates(tmp_path):
    from backend_nautilus.signals.yaml_signal_strategy import _5M_AGG, _5M_STEP

    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]

    _write_yaml(
        tmp_path,
        "s21_gate_only_probe",
        conditions=[_condition("gate_open", "==", True, module="general")],
    )

    class _BarGatePublisher(Actor):
        def __init__(self, registry, instrument_id):
            super().__init__()
            self._registry = registry
            self._instrument_id = instrument_id

        def on_start(self):
            spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
            self.subscribe_bars(BarType(self._instrument_id, spec))

        def on_bar(self, bar):
            self._registry.set("gate_open", True)

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s21_depth_gate_probe",
        conditions=[
            _condition("layering_static_ask", "==", False),
            _condition("gate_open", "==", True, module="general"),
        ],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
            _BarGatePublisher,
        ),
        ohlcv_close=50000.0,
        load_all=True,
    )
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=clean)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
        ])
        engine.clear_data()
        evaluated = []
        original = strategy._trigger_evaluator.evaluate_strategy

        def spy(strategy_obj, context, now_ms):
            evaluated.append(strategy_obj.name)
            return original(strategy_obj, context, now_ms)

        strategy._trigger_evaluator.evaluate_strategy = spy
        bar = _make_5m_bar_ohlc(
            (BASE_MS + 4_000) * 1_000_000,
            open_=50000.0, high=50000.0, low=50000.0, close=50000.0,
            instrument=instrument,
        )
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=clean, gap=True)),
            ("bar", bar),
            ("trade", _trade(instrument, 5_000, 50000.0)),
        ])
        assert "s21_depth_gate_probe" not in evaluated
        assert "s21_gate_only_probe" in evaluated
        assert "s21_depth_gate_probe" in strategy._on_change_pending
        assert [sig.strategy_name for sig in strategy.signals] == ["s21_gate_only_probe"]
    finally:
        engine.dispose()



# ─────────────────────────────────────────────────────────────────────────────
# Judgment Day round 1 — S25 depth hold on deferred entry; S26 deferred
# snapshot stop when the next trade jumps below the decision-time stop.
# ─────────────────────────────────────────────────────────────────────────────

def _trade_with_side(instrument, ts_ms: int, price: float, side) -> TradeTick:
    ts_ns = (BASE_MS + ts_ms) * 1_000_000
    return TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(price),
        size=Quantity.from_str("0.001"),
        aggressor_side=side,
        trade_id=TradeId(f"{ts_ms}-{price}"),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def test_s25_deferred_entry_refused_while_depth_key_held_and_change_stays_pending(tmp_path):
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]
    name = "s25_deferred_depth_hold_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        conditions=[_condition("layering_static_ask", "==", False)],
        actor_factories=(
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
        ohlcv_close=50000.0,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 500, 50000.0)),
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=clean)),
            ("raw", _raw_book(instrument, 1_500, bids=bids, asks=clean, gap=True)),
        ])
        assert len(strategy.signals) == 1
        assert strategy._deferred_native_entry is not None
        assert strategy._on_change_depth_holds
        engine.clear_data()
        _feed_events(engine, [
            ("trade", _trade(instrument, 2_000, 50000.0)),
        ])
        assert strategy.signals == []
        assert strategy._deferred_native_entry is None
        assert strategy._native_open_trade is None
        assert _entry_orders(engine) == []
        assert strategy._daily_count.get(name, 0) == 0
        assert name in strategy._on_change_pending

        engine.clear_data()
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 3_000, bids=bids, asks=clean)),
            ("trade", _trade(instrument, 4_000, 50000.0)),
        ])
        assert len(strategy.signals) == 1
        assert len(_entry_orders(engine)) == 1
        assert name not in strategy._on_change_pending
    finally:
        engine.dispose()


def test_s26_deferred_snapshot_entry_past_stop_closes_at_market_next_trade(tmp_path):
    from nautilus_trader.model.data import CustomData, DataType
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import ClientId

    from backend_nautilus.data.depth_data import RawL2Snapshot

    name = "s26_snapshot_stop_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50000.0,
    )
    try:
        ticks = [
            _trade_with_side(instrument, 500, 50000.0, AggressorSide.BUYER),
            _trade_with_side(instrument, 1_000, 50500.0, AggressorSide.BUYER),
            _trade_with_side(instrument, 2_000, 50200.0, AggressorSide.SELLER),
            _trade_with_side(instrument, 3_000, 50100.0, AggressorSide.SELLER),
        ]
        _feed_events(engine, [
            ("trade", ticks[0]),
            ("trade", ticks[1]),
            ("raw", _raw_book(instrument, 1_000)),
            ("trade", ticks[2]),
            ("trade", ticks[3]),
        ])
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 1_000
        closed = [
            trade for trade in strategy.native_trade_history
            if trade.get("status") == "CLOSED"
        ]
        assert closed, strategy.native_trade_history
        assert len(closed) == 1
        assert closed[0]["exit_reason"] == "stop_loss"
        assert int(closed[0]["exit_time"] // 1_000_000) == BASE_MS + 3_000
        assert all(t.get("status") != "OPEN" for t in strategy.native_trade_history)
        rejected = [
            o for o in engine.cache.orders()
            if o.tags and any(str(tag) == "RTB-LEG:stop_loss" for tag in o.tags)
            and o.status.name == "REJECTED"
        ]
        assert rejected == []
    finally:
        engine.dispose()


def test_s26_cli_batch_snapshot_decision_protects_or_closes(tmp_path):
    from scripts.run_backtest_nautilus import _add_replay_trade_batch

    name = "s26_snapshot_cli_batch_probe"
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        actor_factories=(
            lambda registry, iid: _SnapshotPublisher(
                registry, iid, key="layering_signal", value="BULLISH",
            ),
        ),
        ohlcv_close=50_500.0,
    )
    try:
        from nautilus_trader.model.enums import AggressorSide
        from nautilus_trader.model.events import OrderFilled

        ticks = [
            _trade_with_side(instrument, 0, 50_500.0, AggressorSide.BUYER),
            _trade_with_side(instrument, 1_000, 50_200.0, AggressorSide.SELLER),
            _trade_with_side(instrument, 1_000, 50_100.0, AggressorSide.SELLER),
        ]
        _add_replay_trade_batch(
            engine, instrument, ticks,
            feed_bracket_quotes=True, intrabar_strategy=strategy,
        )
        engine.add_data(
            [CustomData(DataType(RawL2Snapshot), _raw_book(instrument, 500))],
            client_id=ClientId("BINANCE"),
            sort=False,
        )
        engine.sort_data()
        engine.run(streaming=True)

        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 500
        closed = [
            trade for trade in strategy.native_trade_history
            if trade.get("status") == "CLOSED"
        ]
        assert len(closed) == 1, strategy.native_trade_history
        assert closed[0]["exit_reason"] == "stop_loss"
        assert float(closed[0]["exit_price"]) == pytest.approx(50_100.0, abs=2.0)
        assert all(t.get("status") != "OPEN" for t in strategy.native_trade_history)
        rejected = [
            order for order in engine.cache.orders()
            if order.tags and any(str(tag) == "RTB-LEG:stop_loss" for tag in order.tags)
            and order.status.name == "REJECTED"
        ]
        assert rejected == []
        entry_ids = {
            order.client_order_id for order in engine.cache.orders()
            if order.tags and any(str(tag) == "RTB-LEG:entry" for tag in order.tags)
        }
        entry_fills = [
            ev for order in engine.cache.orders()
            if order.client_order_id in entry_ids
            for ev in order.events if isinstance(ev, OrderFilled)
        ]
        assert len(entry_fills) >= 1
    finally:
        engine.dispose()


def test_jd2_s33_intrabar_rejects_unpaired_replay_feed(tmp_path):
    from backend_nautilus.signals.models import IntrabarEvaluationUnsupportedError

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path, "jd2_s33_unpaired_feed_probe",
        actor_factories=(),
        ohlcv_close=50_000.0,
    )
    try:
        engine.add_data([_trade(instrument, 1_000, 50_000.0)], sort=False)
        engine.sort_data()
        with pytest.raises(
            IntrabarEvaluationUnsupportedError,
            match="paired Replay quote feed",
        ):
            engine.run(streaming=True)
    finally:
        engine.dispose()


def test_jd2_s33_paired_feed_order_survives_bars_l2_and_batch_boundaries(tmp_path):
    from nautilus_trader.model.data import QuoteTick, TradeTick

    from backend_nautilus.tests.test_intrabar_evaluation import _make_5m_bar_ohlc
    from scripts.run_backtest_nautilus import _add_replay_trade_batch

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path, "jd2_s33_order_probe", actor_factories=(), ohlcv_close=50_000.0,
    )
    try:
        t1 = _trade(instrument, 1_000, 50_000.0)
        t2 = _trade(instrument, 1_000, 50_001.0)
        bar = _make_5m_bar_ohlc(
            (BASE_MS + 1_000) * 1_000_000,
            open_=50_000.0, high=50_001.0, low=50_000.0, close=50_001.0,
            instrument=instrument,
        )
        _add_replay_trade_batch(
            engine, instrument, [t1],
            feed_bracket_quotes=True, intrabar_strategy=strategy,
        )
        engine.add_data([bar], sort=False)
        engine.add_data(
            [CustomData(DataType(RawL2Snapshot), _raw_book(instrument, 1_000))],
            client_id=ClientId("BINANCE"), sort=False,
        )
        _add_replay_trade_batch(
            engine, instrument, [t2],
            feed_bracket_quotes=True, intrabar_strategy=strategy,
        )
        engine.sort_data()
        data = list(engine.data)
        bar_idx = next(i for i, item in enumerate(data) if type(item).__name__ == "Bar")
        raw_idx = next(
            i for i, item in enumerate(data)
            if type(item).__name__ == "CustomData"
        )
        quote_idxs = [i for i, item in enumerate(data) if type(item).__name__ == "QuoteTick"]
        trade_idxs = [i for i, item in enumerate(data) if type(item).__name__ == "TradeTick"]
        assert len(quote_idxs) == len(trade_idxs) == 2
        assert quote_idxs[0] + 1 == trade_idxs[0], (quote_idxs, trade_idxs)
        assert quote_idxs[1] + 1 == trade_idxs[1], (quote_idxs, trade_idxs)
        assert data[trade_idxs[0]] is t1 and data[trade_idxs[1]] is t2
        assert bar_idx < raw_idx
        assert len({
            data[quote_idxs[0]].ts_init, data[trade_idxs[0]].ts_init,
            data[quote_idxs[1]].ts_init, data[trade_idxs[1]].ts_init,
            data[bar_idx].ts_init, data[raw_idx].ts_init,
        }) == 1
    finally:
        engine.dispose()
