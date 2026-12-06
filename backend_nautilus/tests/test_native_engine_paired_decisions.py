"""Synthetic Replay diagnostic, not profitability or production integration evidence."""
from decimal import Decimal
from fnmatch import fnmatchcase
import sys

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import ActorPlan
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests._venue_helpers import add_fidelity_venue
from backend_nautilus.tests.test_depth_strategy_replay_e2e import BASE_MS, _bar, _feed, _tick
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical


def _run(root, monkeypatch, paired):
    root.mkdir()
    (root / 'synthetic.yaml').write_text('''name: synthetic
version: "2.0"
description: Synthetic test fixture, no edge claim.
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
stop_loss: {type: fixed_pct, value: 0.5}
take_profit: {type: fixed_pct, value: 1.0}
position_size: {base_pct: 10, max_pct: 10, per_extra_optional: 0}
exit_config: {tp1_close_pct: 100, context_invalidation: true}
''', encoding='utf-8')
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'extras,velocity')
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors, strategy = build_raw_actors_and_strategy(
        registry, root, instrument.id, BASE_MS, str(root),
        BacktestConfig(strategy_file='', initial_capital=1000, leverage=5,
                       execution_mode='nautilus_trade_fill'),
        actor_plan=ActorPlan(actors=['OHLCVActor', 'AggTradeOrderFlowExtrasActor', 'TradeVelocityActor']))
    hosts = {a._native_slot: a for a in actors if isinstance(a, NativeEngineActor)}
    assert set(hosts) == {'extras', 'velocity'}
    extras, velocity = hosts['extras'], hosts['velocity']
    original_start, original_trade = NativeEngineActor.on_start, NativeEngineActor.on_trade_tick
    if paired:
        def start(self):
            if self is not velocity:
                return original_start(self)
        def trade(self, tick):
            original_trade(self, tick)
            if self is extras:
                velocity.handle_trade_tick(tick)
        monkeypatch.setattr(NativeEngineActor, 'on_start', start)
        monkeypatch.setattr(NativeEngineActor, 'on_trade_tick', trade)
    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId('PAIR-DECISION-001'), logging=LoggingConfig(bypass_logging=True)))
    add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                       account_type=AccountType.MARGIN, base_currency=USDT,
                       starting_balances=[Money(1000, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    decisions, subscriptions, entries, equity_curve = [], [], [], []
    bar_code = type(strategy).on_bar.__code__
    fill_code = type(strategy).on_order_filled.__code__
    old_profile = sys.getprofile()
    def profile(frame, event, arg):
        if event == 'return' and frame.f_code is bar_code:
            decisions.append(('bar_return', int(frame.f_locals['bar'].ts_event),
                              [(s.type.value, s.timestamp, s.price, s.market_mode) for s in strategy.signals]))
        elif event == 'return' and frame.f_code is fill_code:
            equity_curve.append((int(frame.f_locals['event'].ts_event),
                                 str(engine.cache.accounts()[0].balance_total(USDT))))
        if event != 'call':
            return
        if frame.f_code is original_trade.__code__:
            entries.append((frame.f_locals['self']._native_slot, str(frame.f_locals['tick'].trade_id)))
            if not subscriptions:
                for sub in extras.msgbus.subscriptions():
                    if fnmatchcase('data.trades.BINANCE.BTCUSDT-PERP', sub.topic):
                        owner = getattr(sub.handler, '__self__', None)
                        subscriptions.append((getattr(owner, '_native_slot', type(owner).__name__), sub.topic,
                                              getattr(sub.handler, '__name__', ''), sub.priority))
        elif frame.f_code is bar_code:
            bar = frame.f_locals['bar']
            decisions.append(('bar_entry', int(bar.ts_event), canonical(dict(registry._store))))
    try:
        sys.setprofile(profile)
        _feed(engine, instrument, trades=[_tick(instrument, 299950)])
        assert len(strategy._strategies) == 1
        _feed(engine, instrument, bars=[_bar(instrument, 300000)], trades=[
            _tick(instrument, 301000), _tick(instrument, 302000, price=50500),
            _tick(instrument, 303000, price=50500)])
        fills = sorted((e.ts_event, e.order_side.name, str(e.last_px), str(e.last_qty))
                       for order in engine.cache.orders() for e in order.events if isinstance(e, OrderFilled))
        trade_rows = strategy.native_trades_for_metrics()
        assert len(trade_rows) == 1 and trade_rows[0]['status'] == 'CLOSED'
        trades = canonical(trade_rows)
        signals = [(s.type.value, s.timestamp, s.price, s.market_mode) for s in strategy.signals]
        equity = (equity_curve, str(engine.cache.accounts()[0].balance_total(USDT)))
        return decisions, trades, signals, fills, equity, subscriptions, entries
    finally:
        sys.setprofile(old_profile)
        engine.end()
        engine.dispose()


def test_registered_replay_decisions_and_fills(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        baseline = _run(tmp_path / 'baseline', m, False)
    assert any(item[0] == 'bar_return' for item in baseline[0]), 'positive control: no strategy decision bars'
    assert baseline[2] and len(baseline[3]) >= 2, 'positive control: no signal and closed fills'
    assert len(baseline[4][0]) >= 2, 'positive control: no fill-time equity observations'
    with monkeypatch.context() as m:
        paired = _run(tmp_path / 'paired', m, True)
    left, right = baseline[5], paired[5]
    index = next(i for i, sub in enumerate(left) if sub[0] == 'velocity')
    assert left[index - 1][0] == 'extras'
    assert left[:index] + left[index + 1:] == right
    for result in (baseline, paired):
        assert sum(slot == 'extras' for slot, _ in result[6]) == 4
        assert sum(slot == 'velocity' for slot, _ in result[6]) == 4
    assert baseline[6] == paired[6]
    for name, a, b in zip(('decisions', 'trades', 'signals', 'fills', 'equity'), baseline[:5], paired[:5]):
        assert a == b, f'{name} differs: {a!r} != {b!r}'
    print('PAIR_DECISIONS', 'bars', sum(item[0] == 'bar_return' for item in baseline[0]), 'signals', len(baseline[2]),
          'fills', len(baseline[3]), 'subscriptions', len(left), len(right), 'equity', baseline[4])
