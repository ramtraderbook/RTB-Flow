"""YAML real → actores depth → señales → órdenes/fills nativos, con datos sintéticos.

No sustituye el evaluador, el registry ni el bootstrap de entradas. El plan mínimo
OHLCV+depth usa el contexto RANGE de arranque; no prueba contexto macro maduro,
fills L2 calibrados, operativa live, rentabilidad ni promoción.
"""
from decimal import Decimal

import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarType, CustomData, DataType, QuoteTick, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.identifiers import ClientId, TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import _canonical_actor_name, build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests._venue_helpers import add_fidelity_venue

BASE_MS = 1_785_542_400_000  # 2026-08-01 UTC.
CASES = (
    ('passive_absorption_active', 'PassiveAbsorptionActor'),
    ('pay_up_detected', 'PayMovementActor'),
)


def _build(tmp_path, indicator, actor_name):
    """Carga YAML y usa la fábrica real, sin modificar la estrategia retornada."""
    path = tmp_path / 'depth_e2e.yaml'
    path.write_text(f'''name: depth_e2e
version: "2.0"
description: Synthetic integration fixture; no trading edge claim.
direction: LONG
primary_timeframe: 5m
cooldown_seconds: 3600
max_daily_trades: 1
allowed_market_modes: [RANGE]
required_conditions:
  - module: general
    indicator: ohlcv_close
    operator: ">"
    value: 0
    description: Real closed-bar price
  - module: depth
    indicator: {indicator}
    operator: "=="
    value: true
    description: Real depth signal
stop_loss: {{type: fixed_pct, value: 0.5}}
take_profit: {{type: fixed_pct, value: 1.0}}
position_size: {{base_pct: 10, max_pct: 10, per_extra_optional: 0}}
exit_config: {{tp1_close_pct: 100, context_invalidation: true}}
''', encoding='utf-8')
    loaded = load_strategies(str(tmp_path), strategy_name='depth_e2e')
    assert list(loaded) == ['depth_e2e']
    assert loaded['depth_e2e'].macro_entry_gate_enabled is True
    plan = plan_for_strategies(loaded.values(), include_context=False)
    assert plan.validation_status == 'VALIDATED'  # Mapping, not trust/promotion.
    assert not plan.is_promotable
    assert set(plan.actors) == {'OHLCVActor', actor_name}
    registry = RegistryAdapter()
    instrument = make_instrument()
    actors, strategy = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, BASE_MS, str(tmp_path),
        BacktestConfig(strategy_file='', initial_capital=1000, leverage=5,
                       execution_mode='nautilus_trade_fill'),
        actor_plan=plan,
    )
    assert type(strategy) is YAMLSignalStrategy
    assert {_canonical_actor_name(actor) for actor in actors} == set(plan.actors)
    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId('DEPTH-STRATEGY-E2E-001'),
        logging=LoggingConfig(bypass_logging=True),
    ))
    add_fidelity_venue(
        engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN, base_currency=USDT,
        starting_balances=[Money(1000, USDT)], default_leverage=Decimal('5'),
    )
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    return engine, strategy, registry, instrument


def _book(instrument, ms, bids=None, *, gap=False, no_data=False):
    bids = bids if bids is not None else [(50000, 10)]
    return RawL2Snapshot(
        instrument_id=instrument.id, bid_prices=[p for p, _ in bids],
        bid_qtys=[q for _, q in bids], ask_prices=[50100], ask_qtys=[10],
        gap=gap, no_data=no_data, ts_event=(BASE_MS + ms) * 1_000_000,
        ts_init=(BASE_MS + ms) * 1_000_000,
    )


def _tick(instrument, ms, price=50000, qty=1, side=AggressorSide.BUYER):
    ns = (BASE_MS + ms) * 1_000_000
    return TradeTick(instrument.id, instrument.make_price(price),
                     instrument.make_qty(qty), side, TradeId(str(ms)), ns, ns)


def _bar(instrument, ms):
    ns = (BASE_MS + ms) * 1_000_000
    price = instrument.make_price(50000)
    return Bar(BarType.from_str(f'{instrument.id}-5-MINUTE-LAST-EXTERNAL'),
               price, price, price, price, instrument.make_qty(10), ns, ns)


def _qualified(instrument, indicator, evaluation_ms):
    """Secuencia calificante justo antes del cierre, sin publicación artificial."""
    t = evaluation_ms
    books = [_book(instrument, t - 600), _book(instrument, t - 500)]
    trades = []
    if indicator == 'passive_absorption_active':
        trades.append(_tick(instrument, t - 250, qty=0.5, side=AggressorSide.SELLER))
        books.append(_book(instrument, t - 200, [(50000, 10.1)]))
    else:
        books.extend([
            _book(instrument, t - 300, [(50000, 9)]),
            _book(instrument, t - 200, [(50010, 1), (50000, 9)]),
        ])
    trades.append(_tick(instrument, t - 50))
    return books, trades


def _feed(engine, instrument, *, books=(), trades=(), bars=()):
    """Publica por el bus real; quotes sólo modelan liquidez sintética de fills."""
    if books:
        engine.add_data([CustomData(DataType(RawL2Snapshot), book) for book in books],
                        client_id=ClientId('BINANCE'), sort=False)
    if trades:
        quotes = [QuoteTick(instrument.id, tick.price, tick.price,
                            instrument.make_qty(1), instrument.make_qty(1),
                            tick.ts_event, tick.ts_init) for tick in trades]
        engine.add_data(quotes, sort=False)
        engine.add_data(trades, sort=False)
    if bars:
        engine.add_data(list(bars), sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    engine.clear_data()


def _fills(engine):
    return [event for order in engine.cache.orders() for event in order.events
            if isinstance(event, OrderFilled)]


def _assert_closed_trade(engine, strategy, instrument, evaluation_ms):
    assert len(strategy.signals) == 1
    signal = strategy.signals[0]
    assert signal.type.value == 'LONG'
    assert signal.timestamp == BASE_MS + evaluation_ms
    assert signal.price == 50000
    assert signal.market_mode == 'RANGE'
    rows = strategy.native_trades_for_metrics()
    assert len(rows) == 1
    row = rows[0]
    assert (row['status'], row['direction'], row['exit_reason']) == (
        'CLOSED', 'LONG', 'take_profit_1')
    assert (row['entry_price'], row['exit_price']) == (50000, 50500)
    fills = sorted(_fills(engine), key=lambda event: event.ts_event)
    assert [(event.order_side.name, float(event.last_px), float(event.last_qty))
            for event in fills] == [('BUY', 50000, 0.01), ('SELL', 50500, 0.01)]
    assert all(event.ts_event >= (BASE_MS + evaluation_ms) * 1_000_000 for event in fills)
    assert len(engine.cache.orders()) == 3  # Entrada, SL cancelado, TP terminal ejecutado.
    assert not engine.cache.orders_open()
    assert not engine.cache.positions_open()
    assert len(engine.cache.positions_closed()) == 1
    assert float(engine.portfolio.net_position(instrument.id)) == 0
    assert strategy.native_orphan_fills == []


def _assert_no_entry(engine, strategy, registry, instrument, indicator):
    assert registry.get(indicator) is None
    assert registry.get('ohlcv_close') == 50000  # No startup-price veto vacuo.
    assert strategy.signals == []
    assert strategy.native_trades_for_metrics() == []
    assert engine.cache.orders() == []
    assert engine.cache.positions() == []
    assert _fills(engine) == []
    assert float(engine.portfolio.net_position(instrument.id)) == 0
    assert float(engine.cache.accounts()[0].balance_total(USDT)) == 1000


@pytest.mark.parametrize('indicator,actor_name', CASES)
@pytest.mark.parametrize('discontinuity', ['gap', 'no_data'])
def test_gap_and_seed_block_entry_until_valid_recovery(
    tmp_path, indicator, actor_name, discontinuity,
):
    engine, strategy, registry, instrument = _build(tmp_path, indicator, actor_name)
    try:
        books, trades = _qualified(instrument, indicator, 300000)
        _feed(engine, instrument, books=books, trades=trades)
        assert registry.get(indicator) is True  # Evidencia existente antes del gap.
        _feed(engine, instrument,
              books=[_book(instrument, 299975, **{discontinuity: True})],
              bars=[_bar(instrument, 300000)],
              trades=[_tick(instrument, 301000, price=50500)])
        _assert_no_entry(engine, strategy, registry, instrument, indicator)
        _feed(engine, instrument, books=[_book(instrument, 599900)],
              bars=[_bar(instrument, 600000)], trades=[_tick(instrument, 601000)])
        _assert_no_entry(engine, strategy, registry, instrument, indicator)
        # Misma fecha, <1h desde ambos rechazos: la entrada posterior prueba
        # públicamente que no se consumieron cooldown ni max_daily_trades=1.
        books, trades = _qualified(instrument, indicator, 900000)
        _feed(engine, instrument, books=books, trades=trades)
        assert registry.get(indicator) is True
        _feed(engine, instrument, bars=[_bar(instrument, 900000)], trades=[
            _tick(instrument, 901000), _tick(instrument, 902000, price=50500),
            _tick(instrument, 903000, price=50500),
        ])
        _assert_closed_trade(engine, strategy, instrument, 900000)
        engine.end()
        assert registry.get(indicator) is None
        _assert_closed_trade(engine, strategy, instrument, 900000)
    finally:
        engine.dispose()


@pytest.mark.parametrize('indicator,actor_name', CASES)
def test_real_yaml_depth_signal_native_entry_and_exit(tmp_path, indicator, actor_name):
    engine, strategy, registry, instrument = _build(tmp_path, indicator, actor_name)
    try:
        books, trades = _qualified(instrument, indicator, 300000)
        _feed(engine, instrument, books=books, trades=trades)
        assert registry.get(indicator) is True
        assert strategy.signals == []
        assert engine.cache.orders() == []
        _feed(engine, instrument, bars=[_bar(instrument, 300000)], trades=[
            _tick(instrument, 301000), _tick(instrument, 302000, price=50500),
            _tick(instrument, 303000, price=50500),
        ])
        _assert_closed_trade(engine, strategy, instrument, 300000)
        engine.end()
        assert registry.get(indicator) is None
        _assert_closed_trade(engine, strategy, instrument, 300000)
    finally:
        engine.dispose()
