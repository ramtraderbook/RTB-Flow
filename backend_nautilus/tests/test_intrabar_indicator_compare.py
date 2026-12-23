"""S38 — intrabar (interval/on_change) evaluation with indicator comparison.

Real ``BacktestEngine`` runs with synthetic trades/books only and replay
quotations supplied through ``_add_replay_trade_batch``. Covers right-hand
operand watched keys, right-hand depth subscriptions and gap holds, rejection
of 5m-lag/TF-close comparisons in intrabar modes, two strategies in one run,
and the unchanged default bar_close mode with PR #415 fields.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import (
    Bar,
    BarSpecification,
    BarType,
    CustomData,
    DataType,
    TradeTick,
)
from nautilus_trader.model.enums import (
    AccountType,
    AggressorSide,
    BarAggregation,
    OmsType,
    PriceType,
)
from nautilus_trader.model.identifiers import (
    ClientId,
    InstrumentId,
    TradeId,
    TraderId,
    Venue,
)
from nautilus_trader.model.objects import Money, Quantity

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import BucketedDepthSnapshot, RawL2Snapshot
from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import EvaluationConfig
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.strategy_validator import StrategyValidationError
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
    _5M_AGG,
    _5M_STEP,
)
from backend_nautilus.tests._venue_helpers import add_fidelity_venue

BASE_MS = 1_785_542_400_000  # epoch grid multiple of 5m and 1D
_ENGINE_STRATEGIES: dict[int, object] = {}


def _cond(
    indicator: str,
    operator: str = ">",
    *,
    value=None,
    value_indicator=None,
    module: str = "general",
    description: str = "probe condition",
    **extra,
) -> dict:
    cond = {
        "module": module,
        "indicator": indicator,
        "operator": operator,
        "description": description,
    }
    if value is not None:
        cond["value"] = value
    if value_indicator is not None:
        cond["value_indicator"] = value_indicator
    cond.update(extra)
    return cond


def _write_yaml(
    tmp_path: Path,
    name: str,
    *,
    conditions=None,
    evaluation=None,
    extra=None,
) -> Path:
    data = {
        "name": name,
        "version": "2.0",
        "description": "S38 intrabar indicator comparison probe",
        "direction": "LONG",
        "enabled": True,
        "primary_timeframe": "5m",
        "cooldown_seconds": 0,
        "max_daily_trades": 10,
        "allowed_market_modes": [
            "RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION",
        ],
        "required_conditions": conditions if conditions is not None else [
            _cond("left_key", ">", value_indicator="right_key"),
        ],
        "optional_conditions": {"min_required": 0, "conditions": []},
        "exit_conditions": [],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": {
            "sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0,
        },
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if evaluation is not None:
        data["evaluation"] = evaluation
    if extra:
        data.update(extra)
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _make_engine(
    tmp_path: Path,
    name: str,
    *,
    conditions=None,
    evaluation=None,
    extra=None,
    actor_factories=(),
    ohlcv_close: float | None = 50000.0,
    load_all: bool = False,
    preloaded_strategies=None,
    write_strategy: bool = True,
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    if preloaded_strategies is None and write_strategy:
        _write_yaml(
            tmp_path, name, conditions=conditions, evaluation=evaluation,
            extra=extra,
        )
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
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
        strategy_name=None if (load_all or preloaded_strategies is not None) else name,
        execution_mode="nautilus_trade_fill",
        preloaded_strategies=preloaded_strategies,
    ))
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("T11-S38-PROBE"),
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
    for factory in actor_factories:
        engine.add_actor(factory(registry, instrument.id))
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
    bids=None,
    asks=None,
    gap: bool = False,
    no_data: bool = False,
    reseed: bool = False,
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


def _bucketed_book(instrument, ts_ms: int, *, mark_price: float = 70250.0):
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
    """Publishes registry values on every trade tick, in actor order."""

    def __init__(self, registry, instrument_id, *, updates):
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


def _spy_evaluate(strategy):
    calls = []
    original = strategy._evaluate

    def spy(now_ms, price_override=None):
        calls.append((now_ms, price_override))
        return original(now_ms, price_override=price_override)

    strategy._evaluate = spy
    return calls


# ─────────────────────────────────────────────────────────────────────────────
# S38 — watched keys include the right-hand operand (real BacktestEngine)
# ─────────────────────────────────────────────────────────────────────────────


def test_on_change_evaluates_when_only_right_hand_key_changes(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_right_hand_change_probe",
        conditions=[_cond("left_key", ">", value_indicator="right_key")],
        evaluation={"mode": "on_change"},
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_key": 10.0,
                    "right_key": 100.0 if ts_ms < 2_000 else 5.0,
                },
            ),
        ),
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("trade", _trade(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000)),
        ])
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 2_000, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [2_000]
        assert strategy.signals[0].type.value == "LONG"
    finally:
        engine.dispose()


def test_on_change_right_hand_depth_key_subscribes_triggers_and_held_across_gap(tmp_path):
    walls = [(50100.0 + i, 10.0 if i in (1, 2, 3) else 0.01) for i in range(10)]
    clean = [(50100.0 + i, 1.0) for i in range(10)]
    bids = [(float(p), 1.0) for p in range(50090, 50100)]

    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_right_depth_probe",
        conditions=[
            _cond(
                "left_probe", "==", value_indicator="layering_static_ask",
                module="depth", description="left probe equals depth key",
            ),
        ],
        evaluation={"mode": "on_change"},
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_probe": False,
                },
            ),
            lambda registry, iid: LayeringActor(registry=registry, instrument_id=iid),
        ),
    )
    seen_data = []
    original_on_data = strategy.on_data

    def spy_on_data(data):
        seen_data.append(type(data).__name__)
        return original_on_data(data)

    strategy.on_data = spy_on_data
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("raw", _raw_book(instrument, 1_000, bids=bids, asks=walls)),
            ("trade", _trade(instrument, 1_050, 50000.0)),
            ("raw", _raw_book(instrument, 2_000, bids=bids, asks=clean, gap=True)),
            ("trade", _trade(instrument, 2_050, 50000.0)),
            ("raw", _raw_book(instrument, 2_800, bids=bids, asks=clean)),
        ])
        # The depth snapshot is subscribed because the right operand is a depth
        # key; it triggers nothing while held across the flagged gap, then the
        # first valid book publication releases the hold and evaluates once.
        assert "RawL2Snapshot" in seen_data
        assert calls == [
            (BASE_MS + 1_050, 50000.0),
            (BASE_MS +2_800, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [2_800]
        assert strategy.signals[0].price == pytest.approx(50000.0)
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S38 — lagged / TF-close comparisons rejected in interval & on_change
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "mode, evaluation",
    [
        ("interval", {"mode": "interval", "interval_seconds": 5}),
        ("on_change", {"mode": "on_change"}),
    ],
)
@pytest.mark.parametrize(
    "extra_field",
    [
        {"value_lag_evaluations": 1},
        {"only_at_close": "1D"},
    ],
    ids=["lagged", "only_at_close"],
)
def test_loader_rejects_lag_and_only_at_close_in_intrabar_modes(
    tmp_path, mode, evaluation, extra_field,
):
    name = f"s38_reject_{mode}_{next(iter(extra_field))}"
    _write_yaml(
        tmp_path,
        name,
        conditions=[_cond("ohlcv_close", ">", value_indicator="donchian_1D_upper", **extra_field)],
        evaluation=evaluation,
    )
    with pytest.raises(StrategyValidationError) as excinfo:
        load_strategies(str(tmp_path), strategy_name=name, strict=True)
    msg = str(excinfo.value)
    assert name in msg
    assert mode in msg
    field = next(iter(extra_field))
    assert field in msg
    assert "no soporta" in msg


@pytest.mark.parametrize(
    "mode, interval_seconds",
    [("interval", 5), ("on_change", None)],
)
@pytest.mark.parametrize(
    "extra_field",
    [
        {"value_lag_evaluations": 1},
        {"only_at_close": "1D"},
    ],
    ids=["lagged", "only_at_close"],
)
def test_strategy_rejects_lag_and_only_at_close_bypassing_loader(
    tmp_path, mode, interval_seconds, extra_field,
):
    name = f"s38_runtime_reject_{mode}_{next(iter(extra_field))}"
    # Valid bar_close YAML; mutate the parsed strategy to the intrabar mode to
    # bypass the loader/validator and prove the strategy runtime rejects too.
    _write_yaml(
        tmp_path,
        name,
        conditions=[_cond("ohlcv_close", ">", value_indicator="donchian_1D_upper", **extra_field)],
        evaluation={"mode": "bar_close"},
    )
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    loaded[name].evaluation = EvaluationConfig(mode=mode, interval_seconds=interval_seconds)
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        name,
        preloaded_strategies=loaded,
    )
    try:
        with pytest.raises(ValueError) as excinfo:
            _feed_events(engine, [("trade", _trade(instrument, 1_000, 50000.0))])
        msg = str(excinfo.value)
        assert name in msg
        assert mode in msg
        assert next(iter(extra_field)) in msg
        assert strategy.signals == []
    finally:
        engine.dispose()


def test_bar_close_reference_still_accepts_lag_and_only_at_close(tmp_path):
    name = "s38_bar_close_reference"
    _write_yaml(
        tmp_path,
        name,
        conditions=[_cond(
            "ohlcv_close", ">", value_indicator="donchian_1D_upper",
            value_lag_evaluations=1, only_at_close="1D",
        )],
        evaluation={"mode": "bar_close"},
    )
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    strategy = loaded[name]
    assert strategy.evaluation.mode == "bar_close"
    assert strategy.required_conditions[0].value_lag_evaluations == 1
    assert strategy.required_conditions[0].only_at_close == "1D"


# ─────────────────────────────────────────────────────────────────────────────
# S38 — two strategies in one run, one with a comparison
# ─────────────────────────────────────────────────────────────────────────────


def test_two_strategies_one_with_comparison_right_change_triggers_only_it(tmp_path):
    _write_yaml(
        tmp_path,
        "s38_two_cmp",
        conditions=[_cond("left_key", ">", value_indicator="right_key")],
        evaluation={"mode": "on_change"},
    )
    _write_yaml(
        tmp_path,
        "s38_a_plain",
        conditions=[_cond("plain_flag", "==", value=False, description="plain probe")],
        evaluation={"mode": "on_change"},
    )
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_two_cmp",
        load_all=True,
        write_strategy=False,
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_key": 10.0,
                    "right_key": 100.0 if ts_ms < 2_000 else 5.0,
                    "plain_flag": True,
                },
            ),
        ),
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("trade", _trade(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000)),
        ])
        assert set(strategy._strategies) == {"s38_two_cmp", "s38_a_plain"}
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 2_000, 50000.0),
        ]
        typed = [(sig.type.value, sig.timestamp - BASE_MS) for sig in strategy.signals]
        assert typed == [("LONG", 2_000)]
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S38 — default bar_close mode keeps PR #415 comparison behavior
# ─────────────────────────────────────────────────────────────────────────────


def test_default_bar_close_with_pr415_comparison_still_evaluates_at_close(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_default_compare",
        conditions=[_cond("left_key", ">", value_indicator="right_key")],
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_key": 10.0,
                    "right_key": 5.0,
                },
            ),
        ),
    )
    spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    bar_type = BarType(instrument.id, spec)
    bar_close_ns = (BASE_MS + 300_000) * 1_000_000
    bar = Bar(
        bar_type=bar_type,
        open=instrument.make_price(50000.0),
        high=instrument.make_price(50000.0),
        low=instrument.make_price(50000.0),
        close=instrument.make_price(50000.0),
        volume=Quantity.from_str("1.0"),
        ts_event=bar_close_ns,
        ts_init=bar_close_ns,
    )
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("bar", bar),
        ])
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [300_000]
        assert strategy.evaluation_result_metadata() == {}
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S38 — right operand resolution matches evaluation (timeframe, dot notation)
# ─────────────────────────────────────────────────────────────────────────────


def test_on_change_watches_right_operand_with_value_timeframe(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_right_timeframe_probe",
        conditions=[_cond(
            "left_key", ">", value_indicator="right_key", value_timeframe="1D",
        )],
        evaluation={"mode": "on_change"},
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_key": 10.0,
                    # Un-suffixed key is NOT what evaluation reads; changing it
                    # must not trigger. Only right_key_1D triggers at 3_000.
                    "right_key": 100.0 if ts_ms < 2_000 else 1.0,
                    "right_key_1D": 100.0 if ts_ms < 3_000 else 5.0,
                },
            ),
        ),
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("trade", _trade(instrument, 2_000)),
            ("trade", _trade(instrument, 3_000)),
        ])
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 3_000, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [3_000]
    finally:
        engine.dispose()


def test_on_change_watches_right_operand_dot_notation_base_key(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_right_dot_probe",
        conditions=[_cond("left_key", ">", value_indicator="payload.score")],
        evaluation={"mode": "on_change"},
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_key": 10.0,
                    "payload": {"score": 100.0 if ts_ms < 2_000 else 5.0},
                },
            ),
        ),
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("trade", _trade(instrument, 2_000)),
        ])
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 2_000, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [2_000]
    finally:
        engine.dispose()


def test_on_change_right_hand_bucketed_depth_key_subscribes_and_triggers(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_right_bucketed_depth_probe",
        conditions=[_cond(
            "left_probe", "<", value_indicator="dom_mid_price",
            module="depth", description="left probe below dom mid",
        )],
        evaluation={"mode": "on_change"},
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_probe": 0.0,
                },
            ),
            lambda registry, iid: DepthSnapshotActor(
                registry=registry, instrument_id=iid,
            ),
        ),
    )
    seen = []
    original_on_data = strategy.on_data

    def spy_on_data(data):
        seen.append(type(data).__name__)
        return original_on_data(data)

    strategy.on_data = spy_on_data
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("bucketed", _bucketed_book(instrument, 2_000)),
        ])
        assert "BucketedDepthSnapshot" in seen
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 2_000, 50000.0),
        ]
        assert len(strategy.signals) == 1
        assert strategy.signals[0].timestamp == BASE_MS + 2_000
        assert strategy.signals[0].price == pytest.approx(50000.0)
    finally:
        engine.dispose()


def test_interval_plain_indicator_compare_is_not_rejected_and_evaluates(tmp_path):
    engine, strategy, _registry, instrument = _make_engine(
        tmp_path,
        "s38_interval_plain_compare_probe",
        conditions=[_cond("left_key", ">", value_indicator="right_key")],
        evaluation={"mode": "interval", "interval_seconds": 1},
        actor_factories=(
            lambda registry, iid: _TradePublisher(
                registry, iid,
                updates=lambda price, ts_ms: {
                    "ohlcv_close": price,
                    "left_key": 10.0,
                    "right_key": 100.0 if ts_ms < 2_000 else 5.0,
                },
            ),
        ),
    )
    calls = _spy_evaluate(strategy)
    try:
        _feed_events(engine, [
            ("trade", _trade(instrument, 1_000)),
            ("trade", _trade(instrument, 2_000)),
        ])
        assert calls == [
            (BASE_MS + 1_000, 50000.0),
            (BASE_MS + 2_000, 50000.0),
        ]
        assert [sig.timestamp - BASE_MS for sig in strategy.signals] == [2_000]
    finally:
        engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# S38 — rejection at the other entry points that already validate evaluation
# ─────────────────────────────────────────────────────────────────────────────


def test_validator_rejects_lag_compare_when_evaluation_mutated_intrabar(tmp_path):
    from backend_nautilus.signals.models import EvaluationConfig
    from backend_nautilus.signals.strategy_validator import (
        validate_and_normalize_strategy,
    )

    name = "s38_validator_probe"
    _write_yaml(
        tmp_path,
        name,
        conditions=[_cond(
            "ohlcv_close", ">", value_indicator="donchian_1D_upper",
            value_lag_evaluations=1,
        )],
        evaluation={"mode": "bar_close"},
    )
    loaded = load_strategies(str(tmp_path), strategy_name=name, strict=True)
    strategy = loaded[name]
    strategy.evaluation = EvaluationConfig(mode="interval", interval_seconds=5)
    with pytest.raises(StrategyValidationError) as excinfo:
        validate_and_normalize_strategy(strategy, {}, source="s38-test")
    msg = str(excinfo.value)
    assert name in msg and "interval" in msg
    assert "value_lag_evaluations" in msg and "no soporta" in msg


def test_api_validate_yaml_rejects_intrabar_lag_compare(tmp_path):
    from backend_nautilus.api.backtest_routes import _validate_yaml_content_static

    name = "s38_api_validate_probe"
    path = _write_yaml(
        tmp_path,
        name,
        conditions=[_cond(
            "ohlcv_close", ">", value_indicator="donchian_1D_upper",
            only_at_close="1D",
        )],
        evaluation={"mode": "interval", "interval_seconds": 5},
    )
    result = _validate_yaml_content_static(path.read_text(encoding="utf-8"))
    assert result["valid"] is False, result
    joined = " ".join(result["errors"])
    assert name in joined and "interval" in joined
    assert "only_at_close" in joined and "no soporta" in joined


def test_generator_manual_validate_rejects_intrabar_lag_compare(tmp_path):
    from fastapi import HTTPException
    from backend.api.generator_routes import _validate_manual_yaml_or_raise

    name = "s38_generator_validate_probe"
    path = _write_yaml(
        tmp_path,
        name,
        conditions=[_cond(
            "ohlcv_close", ">", value_indicator="donchian_1D_upper",
            value_lag_evaluations=1,
        )],
        evaluation={"mode": "on_change"},
    )
    with pytest.raises(HTTPException) as excinfo:
        _validate_manual_yaml_or_raise(path.read_text(encoding="utf-8"))
    assert excinfo.value.status_code == 400
    detail = str(excinfo.value.detail)
    assert name in detail and "on_change" in detail
    assert "value_lag_evaluations" in detail and "no soporta" in detail
