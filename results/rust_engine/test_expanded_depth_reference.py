"""Synthetic depth-delivery reference, not a financial or nightly gate."""
from pathlib import Path

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.signals.strategy_loader import load_strategies


def test_unmodified_trapped_strategy_is_disabled():
    root = Path(__file__).resolve().parents[2]
    strategies = load_strategies(
        str(root / "backend" / "signals" / "strategies"),
        strategy_name="trapped_squeeze_long", strict=True,
    )
    strategy = strategies["trapped_squeeze_long"]
    assert strategy.enabled is False
    plan = plan_for_strategies(strategies.values(), mode="precise", include_context=True,
                               planner_mode=PlannerMode.WARN)
    assert "DepthSnapshotActor" in plan.actors


def test_original_disabled_composition_delivers_identical_depth(tmp_path, monkeypatch):
    import pickle
    from copy import deepcopy
    from decimal import Decimal

    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import Bar, BarType, CustomData, DataType, TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import ClientId, TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy, _canonical_actor_name
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    monkeypatch.setenv('RTB_NATIVE_ENGINE', '')
    root = Path(__file__).resolve().parents[2]
    stage = root / 'backend/signals/strategies'
    loaded = load_strategies(str(stage), strategy_name='trapped_squeeze_long', strict=True)
    assert loaded['trapped_squeeze_long'].enabled is False
    plan = plan_for_strategies(loaded.values(), mode='precise', include_context=True, planner_mode=PlannerMode.WARN)
    expanded = deepcopy(plan)
    expanded.actors = list(FULL_ACTOR_ORDER) + ['DepthSnapshotActor']
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    start = 1785542400000000000
    config = BacktestConfig(strategy_file=str(stage / 'trapped_squeeze_long.yaml'), strategy_name='trapped_squeeze_long', date_from='2026-08-01', date_to='2026-08-01', mode='precise')

    class Recorder(RegistryAdapter):
        def __init__(self):
            super().__init__()
            self.writes = []

        def set(self, key, value):
            super().set(key, value)
            if key.startswith('dom_'):
                self.writes.append((key, deepcopy(value)))

    def run(selected, quantities):
        registry = Recorder()
        actors, strategy = build_raw_actors_and_strategy(registry, tmp_path, instrument.id, start // 1000000, str(stage), config, actor_plan=selected)
        names = [_canonical_actor_name(actor) for actor in actors]
        engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('DEPTH-REFERENCE-001'), logging=LoggingConfig(bypass_logging=True)))
        add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_strategy(strategy)
        try:
            ticks = [TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1), AggressorSide.BUYER, TradeId(str(i)), start + i * 1000000000, start + i * 1000000000) for i in range(1, 5)]
            engine.add_data(ticks)
            price = instrument.make_price(68000)
            bars = [Bar(BarType.from_str(f'{instrument.id}-{spec}-LAST-EXTERNAL'), price, price, price, price, instrument.make_qty(10), start + 5000000000, start + 5000000000) for spec in ('5-MINUTE', '15-MINUTE', '1-HOUR', '4-HOUR', '1-DAY')]
            engine.add_data(bars)
            depths = [CustomData(DataType(BucketedDepthSnapshot), BucketedDepthSnapshot(instrument_id=instrument.id, bid_prices=[67900.0], bid_qtys=[bid], ask_prices=[68100.0], ask_qtys=[ask], mark_price=68000.0, ts_event=start + i * 1000000000, ts_init=start + i * 1000000000)) for i, (bid, ask) in enumerate(quantities, 1)]
            engine.add_data(depths, client_id=ClientId('BINANCE'))
            engine.run()
            assert strategy._strategies['trapped_squeeze_long'].enabled is False
            return names, registry.writes
        finally:
            engine.dispose()

    quantities = [(4.0, 1.0), (1.0, 3.0), (2.0, 2.0)]
    dep_names, dep_writes = run(plan, quantities)
    expanded_names, expanded_writes = run(expanded, quantities)
    assert set(dep_names) < set(expanded_names)
    assert set(expanded_names) == set(FULL_ACTOR_ORDER) | {'DepthSnapshotActor'}
    values = [value for key, value in dep_writes if key == 'dom_imbalance_pct']
    assert len(values) == 3 and len(set(values)) > 1
    assert pickle.dumps(dep_writes, protocol=4) == pickle.dumps(expanded_writes, protocol=4)
    _, changed = run(plan, [(1.0, 4.0), *quantities[1:]])
    assert pickle.dumps(changed, protocol=4) != pickle.dumps(dep_writes, protocol=4)


def test_expanded_composition_delivers_identical_depth(tmp_path, monkeypatch):
    import pickle
    from copy import deepcopy
    from decimal import Decimal

    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.data import Bar, BarType, CustomData, DataType, TradeTick
    from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
    from nautilus_trader.model.identifiers import ClientId, TradeId, TraderId, Venue
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy, _canonical_actor_name
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.data.depth_data import BucketedDepthSnapshot
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    monkeypatch.setenv('RTB_NATIVE_ENGINE', '')
    root = Path(__file__).resolve().parents[2]
    import yaml
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

    source = root / 'backend/signals/strategies/trapped_squeeze_long.yaml'
    original = source.read_text(encoding='utf-8')
    assert original.count('enabled: false') == 1
    stage = tmp_path / 'strategies'
    stage.mkdir()
    copied = original.replace('enabled: false', 'enabled: true', 1)
    (stage / source.name).write_text(copied, encoding='utf-8')
    before, after = yaml.safe_load(original), yaml.safe_load(copied)
    assert before['enabled'] is False and after.pop('enabled') is True
    before.pop('enabled')
    assert before == after
    loaded = load_strategies(str(stage), strategy_name='trapped_squeeze_long', strict=True)
    assert loaded['trapped_squeeze_long'].enabled is True
    evaluations = []
    chronology = []
    evaluate = TriggerEvaluator.evaluate_strategy

    def observe(self, strategy, context, now_ms):
        values = []
        for cond in list(strategy.required_conditions) + list(strategy.optional_conditions.conditions):
            base, _, subfield = cond.indicator.partition('.')
            key = f'{base}_{cond.timeframe}' if cond.timeframe else base
            value = deepcopy(self.registry.get(cond.module, key))
            if subfield and isinstance(value, dict):
                value = value.get(subfield)
            values.append((cond.description, cond.module, key, type(value).__name__, value))
        result = evaluate(self, strategy, context, now_ms)
        chronology.append(('eval', now_ms, next((v[-1] for v in values if v[2] == 'trapped_shorts_active_4h'), None), result.signal))
        evaluations.append((now_ms, result, values))
        return result

    monkeypatch.setattr(TriggerEvaluator, 'evaluate_strategy', observe)
    plan = plan_for_strategies(loaded.values(), mode='precise', include_context=True, planner_mode=PlannerMode.WARN)
    expanded = deepcopy(plan)
    expanded.actors = list(FULL_ACTOR_ORDER) + ['DepthSnapshotActor']
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    from datetime import datetime, timezone
    from results.rust_engine.test_squeeze_input_tape import make_squeeze_tape
    tape = make_squeeze_tape(tmp_path, instrument)
    start = tape['start_ns']
    date_from = datetime.fromtimestamp(start / 1e9, timezone.utc).date().isoformat()
    date_to = datetime.fromtimestamp(tape['end_ns'] / 1e9, timezone.utc).date().isoformat()
    config = BacktestConfig(strategy_file=str(stage / 'trapped_squeeze_long.yaml'), strategy_name='trapped_squeeze_long', date_from=date_from, date_to=date_to, mode='precise')

    class Recorder(RegistryAdapter):
        def __init__(self):
            super().__init__()
            self.writes = []

        def set(self, key, value):
            super().set(key, value)
            if key.startswith('dom_'):
                self.writes.append((key, deepcopy(value)))
            if key == 'trapped_shorts_active_4h':
                chronology.append(('write', key, deepcopy(value)))

    def run(selected, depths):
        evaluations.clear()
        chronology.clear()
        registry = Recorder()
        actors, strategy = build_raw_actors_and_strategy(registry, tmp_path, instrument.id, start // 1000000, str(stage), config, actor_plan=selected)
        names = [_canonical_actor_name(actor) for actor in actors]
        engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('DEPTH-REFERENCE-001'), logging=LoggingConfig(bypass_logging=True)))
        add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_strategy(strategy)
        try:
            engine.add_data(tape['ticks'])
            engine.add_data(tape['bars'])
            engine.add_data(depths, client_id=ClientId('BINANCE'))
            engine.run()
            assert strategy._strategies['trapped_squeeze_long'].enabled is True
            print('chronology around first true write:', next((chronology[max(0, i-2):i+4] for i, event in enumerate(chronology) if event == ('write', 'trapped_shorts_active_4h', True)), []))
            from nautilus_trader.model.events import OrderFilled, OrderInitialized
            report = engine.trader.generate_order_fills_report()
            orders = engine.cache.orders()
            events = [
                {'client_order_id': str(event.client_order_id),
                 'trade_id': str(event.trade_id), 'event_id': str(event.id),
                 'ts_event': event.ts_event, 'ts_init': event.ts_init,
                 'last_px': Decimal(str(event.last_px)), 'last_qty': Decimal(str(event.last_qty)),
                 'commission': str(event.commission)}
                for order in orders for event in order.events if isinstance(event, OrderFilled)
            ]
            initialized = [(str(event.client_order_id), str(event.id))
                           for order in orders for event in order.events
                           if isinstance(event, OrderInitialized)]
            return (names, registry.writes, list(evaluations), list(strategy.signals),
                    report.reset_index().to_dict('records'), events, initialized,
                    deepcopy(strategy.native_trades_for_metrics()), None)
        finally:
            engine.dispose()

    dep_names, dep_writes, dep_evals, dep_signals, dep_fills, dep_events, dep_init, dep_trades, dep_equity = run(plan, tape['depths'])
    _, _, aa_evals, aa_signals, aa_fills, aa_events, aa_init, aa_trades, aa_equity = run(plan, tape['depths'])
    expanded_names, expanded_writes, expanded_evals, expanded_signals, expanded_fills, expanded_events, expanded_init, expanded_trades, expanded_equity = run(expanded, tape['depths'])
    assert set(dep_names) < set(expanded_names)
    assert set(expanded_names) == set(FULL_ACTOR_ORDER) | {'DepthSnapshotActor'}
    assert pickle.dumps(dep_writes, protocol=4) == pickle.dumps(expanded_writes, protocol=4)
    original_depth = tape['depths'][0].data
    changed_depth = BucketedDepthSnapshot(instrument_id=instrument.id, bid_prices=[67900.0], bid_qtys=[1.0], ask_prices=[68100.0], ask_qtys=[4.0], mark_price=68000.0, ts_event=original_depth.ts_event, ts_init=original_depth.ts_init)
    _, changed, *_ = run(plan, [CustomData(DataType(BucketedDepthSnapshot), changed_depth)])
    assert pickle.dumps(changed, protocol=4) != pickle.dumps(dep_writes, protocol=4)
    assert dep_evals == expanded_evals
    assert dep_signals == expanded_signals
    def differences(left, right):
        return [{key: (a.get(key), b.get(key)) for key in a.keys() | b.keys()
                 if a.get(key) != b.get(key)} for a, b in zip(left, right)]

    for label, fills, events, initialized, trades, equity in (
        ('AA', aa_fills, aa_events, aa_init, aa_trades, aa_equity),
        ('AB', expanded_fills, expanded_events, expanded_init, expanded_trades, expanded_equity),
    ):
        print(label, 'report counts', len(dep_fills), len(fills),
              'report differences', differences(dep_fills, fills))
        print(label, 'actual event counts', len(dep_events), len(events),
              'actual event differences', differences(dep_events, events))
        print(label, 'order initialization events', dep_init[:2], initialized[:2],
              'report sample', dep_fills[:2], fills[:2],
              'actual event sample', dep_events[:2], events[:2])
        print(label, 'strategy trades/equity', dep_trades, trades, dep_equity, equity)
        assert all(row['init_id'] == dict(init)[row['client_order_id']]
                   for rows, init in ((dep_fills, dep_init), (fills, initialized)) for row in rows)
        assert dep_trades == trades
    print('signal times and first DOM ns:', [(ts, result.signal) for ts, result, _ in dep_evals if result.signal != 'HOLD'], tape['depths'][0].data.ts_event)
    assert dep_evals == aa_evals and dep_signals == aa_signals
    print('non-HOLD:', [(ts, result.signal, values) for ts, result, values in dep_evals if result.signal != 'HOLD'])
    assert dep_fills == expanded_fills
    closest = max(dep_evals, key=lambda row: row[1].conditions_passed) if dep_evals else None
    active = [(ts, result.signal, values) for ts, result, values in dep_evals if result.signal != 'HOLD']
    summary = f'evaluations={len(dep_evals)}, active={len(active)}, first_active={active[:1]!r}, signals={len(dep_signals)}, fills={len(dep_fills)}, closest={closest!r}'
    print(summary)
    assert dep_evals and any(result.signal != 'HOLD' for _, result, _ in dep_evals), summary
    assert dep_signals
