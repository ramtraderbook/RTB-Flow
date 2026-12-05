"""Synthetic feasibility probe; not a replacement for raw-identity parity."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import yaml
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import ClientId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, PlannerMode, plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor, NATIVE_ACTOR_SLOTS
from backend_nautilus.indicators.depth.depth_actor import DepthSnapshotActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.tests._venue_helpers import add_fidelity_venue
from results.rust_engine.test_squeeze_input_tape import make_squeeze_tape


def test_depth_causality_feasibility(tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', '')
    root = Path(__file__).resolve().parents[2]
    source = root / 'backend/signals/strategies/trapped_squeeze_long.yaml'
    original = source.read_text(encoding='utf-8')
    assert original.count('enabled: false') == 1
    copied = original.replace('enabled: false', 'enabled: true', 1)
    before, after = yaml.safe_load(original), yaml.safe_load(copied)
    assert before.pop('enabled') is False and after.pop('enabled') is True
    assert before == after
    stage = tmp_path / 'strategies'
    stage.mkdir()
    (stage / source.name).write_text(copied, encoding='utf-8')
    loaded = load_strategies(str(stage), strategy_name='trapped_squeeze_long', strict=True)
    plan = plan_for_strategies(loaded.values(), mode='precise', include_context=True, planner_mode=PlannerMode.WARN)
    expanded = deepcopy(plan)
    expanded.actors = list(FULL_ACTOR_ORDER) + ['DepthSnapshotActor']
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    config = BacktestConfig(strategy_file=str(stage / source.name), strategy_name='trapped_squeeze_long', date_from='2026-08-01', date_to='2026-08-05', mode='precise')
    evaluations = []
    evaluate = TriggerEvaluator.evaluate_strategy

    def observe(self, strategy, context, now_ms):
        conditions = list(strategy.required_conditions) + list(strategy.optional_conditions.conditions)
        values = {}
        for cond in conditions:
            base, _, subfield = cond.indicator.partition('.')
            key = f'{base}_{cond.timeframe}' if cond.timeframe else base
            value = deepcopy(self.registry.get(cond.module, key))
            values[key] = value.get(subfield) if subfield and isinstance(value, dict) else value
        for key in ('vwap_session', 'ohlcv_close'):
            values[key] = deepcopy(self.registry.get('general', key))
        result = evaluate(self, strategy, context, now_ms)
        evaluations.append((now_ms, result, values))
        return result

    monkeypatch.setattr(TriggerEvaluator, 'evaluate_strategy', observe)
    def run(selected, quantities, slots=frozenset()):
        monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(slots)))
        evaluations.clear()
        tape = make_squeeze_tape(tmp_path, instrument, decision_variant=True, depth_quantities=quantities)
        registry = RegistryAdapter()
        actors, strategy = build_raw_actors_and_strategy(registry, tmp_path, instrument.id, tape['start_ns'] // 10**6, str(stage), config, actor_plan=selected)
        hosts = [actor for actor in actors if isinstance(actor, NativeEngineActor)]
        actual = [actor._native_slot for actor in hosts]
        assert len(actual) == len(slots) and set(actual) == slots, (actual, slots)
        assert len({id(actor._engine) for actor in hosts}) == (1 if slots else 0)
        assert sum(type(actor) is DepthSnapshotActor for actor in actors) == 1
        print('HOSTS', sorted(slots), len(hosts))
        engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('DEPTH-CAUSALITY-001'), logging=LoggingConfig(bypass_logging=True)))
        add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_strategy(strategy)
        try:
            engine.add_data(tape['ticks'])
            engine.add_data(tape['bars'])
            engine.add_data(tape['depths'], client_id=ClientId('BINANCE'))
            engine.run()
            return list(evaluations), deepcopy(strategy.signals), engine.trader.generate_order_fills_report().copy()
        finally:
            engine.dispose()

    runs = {(name, side): run(selected, quantities)
            for name, selected in [('reduced', plan), ('expanded', expanded)]
            for side, quantities in [('positive', (4.0, 1.0)), ('negative', (1.0, 4.0))]}
    target = 1785888300000
    # Establish the registered values in every lane before comparing causality.
    for lane, (rows, signals, fills) in runs.items():
        row = next(row for row in rows if row[0] == target)
        print(lane, 'registered VWAP/close/flag', row[2]['vwap_session'], row[2]['ohlcv_close'], row[2]['price_above_vwap_session'])
        print(lane, 'signals (timestamp, type)', [(s.timestamp, s.type) for s in signals], 'fills', fills.to_string())
    for lane, (rows, _, _) in runs.items():
        values = next(row[2] for row in rows if row[0] == target)
        assert values['vwap_session'] == 67991.33, (lane, values)
        assert values['ohlcv_close'] == 67988.0, (lane, values)
        assert values['price_above_vwap_session'] is False, (lane, values)
    for name in ('reduced', 'expanded'):
        positive, negative = runs[name, 'positive'], runs[name, 'negative']
        p = next(row for row in positive[0] if row[0] == target)
        n = next(row for row in negative[0] if row[0] == target)
        print(name, 'target positive', p, 'negative', n)
        assert [row for row in positive[0] if row[0] < target] == [row for row in negative[0] if row[0] < target]
        assert {k: v for k, v in p[2].items() if not k.startswith('dom_')} == {k: v for k, v in n[2].items() if not k.startswith('dom_')}
        assert len(p[1].required_met) == len(n[1].required_met) == 5
        assert all(p[1].required_met.values()) and all(n[1].required_met.values())
        assert p[2]['price_above_vwap_session'] is False
        assert n[2]['price_above_vwap_session'] is False
        assert p[2]['dom_imbalance_pct'] == 60 and n[2]['dom_imbalance_pct'] == -60
        assert (p[1].signal, n[1].signal) == ('LONG', 'HOLD')
    assert runs['reduced', 'positive'][0] == runs['expanded', 'positive'][0]
    assert runs['reduced', 'negative'][0] == runs['expanded', 'negative'][0]
    for side in ('positive', 'negative'):
        assert runs['reduced', side][1] == runs['expanded', side][1]
        # Nautilus generates a fresh init UUID per run; compare every other field.
        assert runs['reduced', side][2].drop(columns=['init_id']).equals(
            runs['expanded', side][2].drop(columns=['init_id'])
        )
    for name in ('reduced', 'expanded'):
        positive, negative = runs[name, 'positive'], runs[name, 'negative']
        assert positive[1][0].timestamp == target
        assert negative[1][0].timestamp == target + 300_000
        assert len(positive[2]) == len(negative[2]) == 8
        assert positive[2].iloc[0]['avg_px'] == 67988.0
        assert negative[2].iloc[0]['avg_px'] == 68010.0
        assert (negative[2].iloc[0]['ts_last'] - positive[2].iloc[0]['ts_last']).total_seconds() == 300

    # Opt in only the slots actually present in each plan; the depth actor stays Python.
    expected_slots = {
        'reduced': frozenset({'bar_stats', 'cvd', 'delta', 'liquidation', 'ohlcv',
                              'oi_signals', 'trapped', 'volume_profile', 'vwap'}),
        'expanded': frozenset({'absorption', 'aggressive', 'bar_stats', 'changepoint',
            'cvd', 'delta', 'extras', 'flow_confluence', 'flow_ema', 'footprint',
            'funding', 'general_accumulators', 'imbalance', 'level_rejection', 'liquidation',
            'net_positions', 'ohlcv', 'oi_signals', 'oi_tracker', 'price_levels', 'sweep',
            'technical', 'trapped', 'velocity', 'volume_profile', 'vwap', 'vwap_multiperiod'}),
    }
    for name, selected in [('reduced', plan), ('expanded', expanded)]:
        slots = expected_slots[name]
        assert slots == {slot for slot, actor_name in NATIVE_ACTOR_SLOTS.items()
                         if actor_name in selected.actors}
        for side, quantities in [('positive', (4.0, 1.0)), ('negative', (1.0, 4.0))]:
            native = run(selected, quantities, slots)
            baseline = runs[name, side]
            print('NATIVE LANE', name, side, 'slots', sorted(slots), 'hosts', len(slots))
            assert native[0] == baseline[0], (name, side, 'evaluations')
            assert [list(row[2].items()) for row in native[0]] == [list(row[2].items()) for row in baseline[0]], (name, side, 'ordered inputs')
            assert native[1] == baseline[1], (name, side, 'signals')
            assert native[2].drop(columns=['init_id']).equals(baseline[2].drop(columns=['init_id'])), (name, side, 'fills')
