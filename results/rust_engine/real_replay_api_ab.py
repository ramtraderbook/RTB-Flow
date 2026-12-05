"""Registered real-strategy Replay preflight; no ticks, timing or parity claim."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from results.rust_engine.real_cribado_parity import DAY, FILES, INPUT, digest

REVISION = 'faf29aa5e1b8a1a62611bc3a5748f37da7814f5d'
FINGERPRINT = '6a1754e86744d3e1413ed239da5f685278893ea59fc303db459f2a47691024f0'
STRATEGY = '05142026_test_generator_manual_vah_position_only'
YAML = 'backend/signals/strategies/' + STRATEGY + '.yaml'


CALLBACK_ORDER = ('vwap', 'ohlcv', 'bar_stats', 'general_accumulators',
                  'volume_profile', 'cvd', 'delta', 'oi_signals', 'strategy')


class CallbackOrder:
    """Streaming callback-entry observer; input IDs are supplied by the feed seam."""
    def __init__(self, input_ids):
        self.input_ids = iter(input_ids)
        self.expected_id = next(self.input_ids, None)
        self.current_id = None
        self.slots = []
        self.stack = []
        self.counts = {slot: 0 for slot in CALLBACK_ORDER}
        self.complete_ticks = 0
        self.mismatches = []
        self.missing = []
        self.duplicates = []
        self.boundary_errors = []
        self.hasher = hashlib.sha256()

    def finish_tick(self):
        if self.current_id is None:
            return
        counts = {slot: self.slots.count(slot) for slot in CALLBACK_ORDER}
        missing = [slot for slot, n in counts.items() if not n]
        duplicate = {slot: n for slot, n in counts.items() if n > 1}
        if missing:
            self.missing.append({'id': self.current_id, 'slots': missing})
        if duplicate:
            self.duplicates.append({'id': self.current_id, 'slots': duplicate})
        if not missing and not duplicate and len(self.slots) == len(CALLBACK_ORDER):
            self.complete_ticks += 1
        if self.current_id != self.expected_id:
            self.boundary_errors.append({'expected_id': self.expected_id, 'actual_id': self.current_id})
        self.expected_id = next(self.input_ids, None)

    def enter(self, trade_id, slot):
        if self.stack:
            self.boundary_errors.append({'id': trade_id, 'nested_in': self.stack[-1], 'slot': slot})
        self.stack.append({'id': trade_id, 'slot': slot})
        if trade_id != self.current_id:
            self.finish_tick()
            self.current_id, self.slots = trade_id, []
        index = len(self.slots)
        expected = CALLBACK_ORDER[index] if index < len(CALLBACK_ORDER) else None
        if slot != expected:
            self.mismatches.append({'id': trade_id, 'index': index, 'expected': expected, 'actual': slot})
        self.slots.append(slot)
        if slot in self.counts:
            self.counts[slot] += 1
        self.hasher.update((json.dumps([trade_id, slot], separators=(',', ':'), ensure_ascii=True) + '\n').encode('ascii'))

    def leave(self, trade_id, slot):
        if not self.stack or self.stack[-1] != {'id': trade_id, 'slot': slot}:
            self.boundary_errors.append({'id': trade_id, 'unbalanced_return': slot})
        else:
            self.stack.pop()

    def finish(self):
        self.finish_tick()
        self.current_id = None
        while self.expected_id is not None:
            self.missing.append({'id': self.expected_id, 'slots': list(CALLBACK_ORDER)})
            self.expected_id = next(self.input_ids, None)
        if self.stack:
            self.boundary_errors.append({'unclosed_callbacks': self.stack})
        return {'complete_ticks': self.complete_ticks, 'counts_per_slot': self.counts,
                'sequence_mismatches': self.mismatches, 'missing': self.missing,
                'duplicates': self.duplicates, 'boundary_errors': self.boundary_errors,
                'sha256': self.hasher.hexdigest()}


def pilot_fingerprint():
    hashes = {name: digest(INPUT / name) for name in FILES}
    if len(hashes) != 13:
        raise ValueError('pilot file list must contain exactly 13 distinct files')
    value = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    if value != FINGERPRINT:
        raise ValueError(f'pilot fingerprint mismatch: {value}')
    return value


def check_revision():
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if head != REVISION:
        raise ValueError(f'wrong revision: {head}')
    for args in (['diff', '--quiet'], ['diff', '--cached', '--quiet']):
        if subprocess.run(['git', *args], cwd=ROOT).returncode:
            raise ValueError('tracked worktree or index differs from frozen revision')


def register_lane(stage, lane, replay=False, observe=False):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.common.config import LoggingConfig
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, plan_for_strategies
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy, _canonical_actor_name
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.tests._venue_helpers import add_fidelity_venue

    os.environ['RTB_NATIVE_ENGINE'] = '' if lane == 'off' else ','.join(sorted(SUPPORTED_NATIVE_SLOTS))
    loaded = load_strategies(str(stage), strategy_name=STRATEGY, strict=True)
    if list(loaded) != [STRATEGY]:
        raise ValueError(f'unexpected strategy: {list(loaded)}')
    plan = plan_for_strategies(loaded.values(), mode='precise')
    print(json.dumps({'lane': lane, 'yaml_sha256': digest(stage / (STRATEGY + '.yaml')),
                      'strategy': list(loaded), 'plan': plan.actors,
                      'indicator_refs': [vars(ref) for ref in plan.indicator_refs],
                      'unsupported': [vars(ref) for ref in plan.unsupported]}, sort_keys=True), flush=True)
    if plan.unsupported:
        raise ValueError('unsupported indicators in plan')
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    config = BacktestConfig(strategy_file=str(stage / (STRATEGY + '.yaml')), strategy_name=STRATEGY,
                            date_from=DAY, date_to=DAY, mode='precise', initial_capital=500,
                            leverage=5, execution_mode='nautilus_trade_fill')
    start = int(datetime.fromisoformat(DAY).replace(tzinfo=timezone.utc).timestamp() * 1000)
    actors, strategy = build_raw_actors_and_strategy(RegistryAdapter(), INPUT.parent, instrument.id, start,
                                                      str(stage), config, actor_plan=plan)
    logical = [_canonical_actor_name(actor) for actor in actors]
    slots = [actor._native_slot for actor in actors if isinstance(actor, NativeEngineActor)]
    # The strategy loads its YAML in on_start, which preflight deliberately does not run.
    if (logical != plan.actors or strategy._config.strategy_name != STRATEGY
            or Path(strategy._config.strategies_dir) != stage):
        raise ValueError(f'constructed plan/strategy config mismatch: {logical}')
    expected = len(plan.actors) if lane == 'on' else 0
    if len(slots) != expected or len(set(slots)) != len(slots):
        raise ValueError(f'unexpected native hosts: {slots}, expected {expected}')
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('PREFLIGHT-001'), logging=LoggingConfig(bypass_logging=True)))
    try:
        add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                           account_type=AccountType.MARGIN, base_currency=USDT,
                           starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in actors:
            engine.add_actor(actor)
        engine.add_strategy(strategy)
        record = {'lane': lane, 'strategy': list(loaded), 'plan': plan.actors, 'logical': logical,
                  'slots': slots, 'host_count': len(slots), 'expected_host_count': expected,
                  'yaml_sha256': digest(stage / (STRATEGY + '.yaml')),
                  'day': DAY, 'capital': 500, 'leverage': 5, 'execution_mode': config.execution_mode}
        if replay:
            record.update(replay_day(engine, instrument, strategy, start, observe=observe))
        return record
    finally:
        engine.dispose()


def replay_day(engine, instrument, strategy, start, observe=False):
    """Use the shared feed seam; capture observations before and after finalization."""
    import pandas as pd
    import time
    from nautilus_trader.model.events import OrderFilled
    from backend_nautilus.backtest.cache_build_core import replay_one_day
    from backend_nautilus.backtest.metrics import BacktestMetrics
    from backend_nautilus.data.catalog_helpers import BarCarry, bars_from_df, trade_ticks_from_df
    from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
    from dataclasses import asdict

    df = pd.read_parquet(INPUT / 'aggTrades' / (DAY + '.parquet'))
    df = df.sort_values('timestamp', kind='mergesort').reset_index(drop=True)
    if len(df) != 399219 or not df['timestamp'].between(start, start + 86400000 - 1).all():
        raise ValueError(f'unexpected tick data: {len(df)}')
    counts = {}
    def bars(df, instrument, **kwargs):
        result = bars_from_df(df, instrument, **kwargs)
        for bar in result:
            name = str(bar.bar_type)
            if not name.endswith('-EXTERNAL'):
                raise ValueError(f'non-external bar: {name}')
            counts[name] = counts.get(name, 0) + 1
        if len(counts) != 5:
            raise ValueError(f'missing bar timeframe: {counts}')
        return result
    class Snapper:
        def clear(self):
            pass
    decisions, evaluations, equity = [], [], []
    starts = 0
    start_code, bar_code = type(strategy).on_start.__code__, type(strategy).on_bar.__code__
    evaluation_code = TriggerEvaluator.evaluate_strategy.__code__
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    trade_code = NativeEngineActor.on_trade_tick.__code__
    strategy_trade_code = type(strategy).on_trade_tick.__code__
    comparator = None
    if observe:
        # Exercise the same comparator with an actual order inversion before replay.
        negative = CallbackOrder(['negative'])
        swapped = list(CALLBACK_ORDER)
        swapped[0], swapped[1] = swapped[1], swapped[0]
        for slot in swapped:
            negative.enter('negative', slot)
            negative.leave('negative', slot)
        negative_result = negative.finish()
        if negative_result['complete_ticks'] != 1 or len(negative_result['sequence_mismatches']) != 2:
            raise ValueError('streaming comparator swapped-order negative control failed')
    final_ms = int(df.iloc[-1]['timestamp'])
    topology = {'first': None, 'last': None, 'observed_callbacks': 0}
    prev = sys.getprofile()
    def profile(frame, event, arg):
        nonlocal starts
        if observe and frame.f_code in (trade_code, strategy_trade_code) and event in ('call', 'return'):
            actor, tick = frame.f_locals['self'], frame.f_locals['tick']
            slot = actor._native_slot if frame.f_code is trade_code else 'strategy'
            if comparator is None:
                raise ValueError('trade callback before input IDs were captured')
            if event == 'call':
                comparator.enter(str(tick.trade_id), slot)
            else:
                comparator.leave(str(tick.trade_id), slot)
        if observe and frame.f_code is trade_code and event == 'call':
            actor, tick = frame.f_locals['self'], frame.f_locals['tick']
            topology['observed_callbacks'] += 1
            if topology['first'] is None or int(tick.ts_event) // 1000000 == final_ms:
                from fnmatch import fnmatchcase
                topic = f'data.trades.{instrument.id.venue}.{instrument.id.symbol}'
                entries = []
                for sub in actor.msgbus.subscriptions():
                    if fnmatchcase(topic, sub.topic):
                        handler = sub.handler
                        owner = getattr(handler, '__self__', None)
                        entries.append({'topic': sub.topic, 'priority': sub.priority,
                                        'owner_type': type(owner).__qualname__,
                                        'owner_id': id(owner), 'slot': getattr(owner, '_native_slot', None),
                                        'handler': getattr(handler, '__qualname__', repr(handler))})
                if not entries:
                    raise ValueError(f'no subscriptions match actual trade topic: {topic}')
                snapshot = {'timestamp_ns': int(tick.ts_event), 'trade_id': str(tick.trade_id),
                            'observer_slot': actor._native_slot, 'subscriptions': entries}
                if topology['first'] is None:
                    topology['first'] = snapshot
                topology['last'] = snapshot
            return
        if frame.f_code not in (start_code, evaluation_code, bar_code):
            return
        if frame.f_code is start_code and event == 'call':
            starts += 1
        if frame.f_code is evaluation_code and event == 'return' and arg is not None:
            evaluation = asdict(arg)
            evaluation['macro_entry_decision'] = evaluation['macro_entry_decision'].value
            evaluations.append(evaluation)
        if frame.f_code is bar_code and event == 'return':
            bar = frame.f_locals['bar']
            decisions.append({'timestamp_ns': int(bar.ts_event), 'bar_type': str(bar.bar_type),
                              'signals': len(strategy.signals)})
            balance = engine.cache.accounts()[0].balance_total(instrument.quote_currency)
            equity.append({'timestamp_ns': int(bar.ts_event), 'equity': float(balance.as_double())})
    def ticks_with_ids(frame, instrument):
        nonlocal comparator
        ticks = trade_ticks_from_df(frame, instrument)
        if observe:
            comparator = CallbackOrder(str(tick.trade_id) for tick in ticks)
        return ticks
    try:
        sys.setprofile(profile)
        timed_start = time.perf_counter()
        outcome = replay_one_day(engine=engine, snapper=Snapper(), instrument=instrument, df=df,
                                 trade_ticks_from_df=ticks_with_ids, bars_from_df=bars,
                                 bar_carry=BarCarry(), window_end_ms=start + 86400000)
        if not outcome.ok:
            raise RuntimeError(f'replay_one_day failed: {outcome.error}') from outcome.error
        if starts != 1 or list(strategy._strategies) != [STRATEGY]:
            raise ValueError(f'on_start/strategy mismatch: {starts}, {list(strategy._strategies)}')
        engine.end()
        replay_finalization_seconds = time.perf_counter() - timed_start
    finally:
        sys.setprofile(prev)
    if observe:
        if topology['first'] is None or topology['last']['timestamp_ns'] // 1000000 != final_ms:
            raise ValueError('first or final timestamp trade callback not observed')
        topology['comparison'] = ('stable' if topology['first']['subscriptions'] == topology['last']['subscriptions']
                                  else 'changed')
        topology['limit'] = 'Two snapshots do not prove an unchanged subscription epoch; list order is observed API order.'
        callback_order = comparator.finish()
        callback_order['scope'] = ('Python NativeEngineActor.on_trade_tick and strategy.on_trade_tick entries only; '
                                   'other Python and native listeners are uninstrumented. Not a future topology guarantee.')
        callback_order['negative_control'] = 'swapped first two slots detected'
        topology['callback_order'] = callback_order
        if (callback_order['complete_ticks'] != outcome.ticks or callback_order['sequence_mismatches']
                or callback_order['missing'] or callback_order['duplicates'] or callback_order['boundary_errors']):
            raise ValueError('callback order validation failed: ' + json.dumps(callback_order, sort_keys=True))
        return {'ticks': outcome.ticks, 'topology': topology}
    fills = []
    for order in engine.cache.orders():
        for event in order.events:
            if isinstance(event, OrderFilled):
                fills.append({'timestamp_ns': int(event.ts_event), 'side': event.order_side.name,
                              'price': str(event.last_px), 'quantity': str(event.last_qty),
                              'commission': str(event.commission)})
    fills.sort(key=lambda item: (item['timestamp_ns'], item['side'], item['price'], item['quantity']))
    trades = strategy.native_trades_for_metrics()
    signals = [{'type': s.type.value, 'timestamp': s.timestamp, 'price': s.price,
                'market_mode': s.market_mode} for s in strategy.signals]
    metrics = BacktestMetrics.calculate_from_event_ledger(trades, 500, equity)
    return {'replay_finalization_seconds': replay_finalization_seconds,
            'ticks': outcome.ticks, 'bar_counts': counts, 'on_start_count': starts,
            'decisions': decisions, 'evaluations': evaluations, 'signals': signals, 'fills': fills, 'trades': trades,
            'equity': equity, 'metrics': metrics,
            'feed': 'cold start; actor on_start seeds from pilot; stable timestamp sort; replay_one_day sort_data'}


def compare_day():
    check_revision()
    output = ROOT / 'results/rust_engine/engine_ab_runs' / ('real-replay-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    print('output:', output, flush=True)
    report = {'status': 'error', 'revision': REVISION}
    try:
        report['pilot_before'] = pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', REVISION + ':' + YAML], cwd=ROOT)
        with tempfile.TemporaryDirectory(prefix='real-replay-stage-') as tmp:
            stage = Path(tmp)
            (stage / (STRATEGY + '.yaml')).write_bytes(blob)
            results = []
            for lane in ('off', 'on'):
                proc = subprocess.run([sys.executable, '-B', str(Path(__file__)), '--replay-child', str(stage), lane],
                                      cwd=ROOT, text=True, capture_output=True)
                (output / (lane + '.stdout')).write_text(proc.stdout, encoding='utf-8')
                (output / (lane + '.stderr')).write_text(proc.stderr, encoding='utf-8')
                if proc.returncode:
                    raise RuntimeError(f'{lane} child exit {proc.returncode}; see {lane}.stderr')
                result = json.loads(proc.stdout.splitlines()[-1])
                (output / (lane + '.json')).write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False), encoding='utf-8')
                results.append(result)
                print(lane, 'ticks:', result['ticks'], 'decisions:', len(result['decisions']),
                      'evaluations:', len(result['evaluations']), 'signals:', len(result['signals']), 'fills:', len(result['fills']), 'trades:', len(result['trades']), flush=True)
        for key in ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'bar_counts', 'on_start_count',
                    'decisions', 'evaluations', 'signals', 'fills', 'trades', 'equity', 'metrics'):
            if json.dumps(results[0][key], sort_keys=True, allow_nan=False) != json.dumps(results[1][key], sort_keys=True, allow_nan=False):
                a, b = results[0][key], results[1][key]
                if isinstance(a, list) and isinstance(b, list):
                    index = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                    report['first_discrepancy'] = {'field': key, 'index': index,
                                                   'off': a[index] if index < len(a) else None,
                                                   'on': b[index] if index < len(b) else None}
                else:
                    report['first_discrepancy'] = {'field': key, 'off': a, 'on': b}
                raise ValueError(f'mismatch: {key}')
        if not results[0]['signals'] or not results[0]['fills'] or not results[0]['trades']:
            raise ValueError('vacuous output: no signals, fills or trades; inspect lane diagnostics')
        report['status'] = 'match'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    try:
        report['pilot_after'] = pilot_fingerprint()
        check_revision()
    except Exception as exc:
        report['status'] = 'error'
        report['postcheck_error'] = f'{type(exc).__name__}: {exc}'
    (output / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(report, indent=2, sort_keys=True))
    if report['status'] != 'match':
        raise RuntimeError('comparison incomplete; see report')


def preflight():
    check_revision()
    before = pilot_fingerprint()
    print('pilot_fingerprint_before:', before, flush=True)
    blob = subprocess.check_output(['git', 'show', REVISION + ':' + YAML], cwd=ROOT)
    with tempfile.TemporaryDirectory(prefix='real-replay-preflight-') as tmp:
        stage = Path(tmp)
        (stage / (STRATEGY + '.yaml')).write_bytes(blob)
        print('yaml_sha256:', hashlib.sha256(blob).hexdigest(), flush=True)
        lanes = []
        for lane in ('off', 'on'):
            proc = subprocess.run([sys.executable, '-B', str(Path(__file__)), '--child', str(stage), lane],
                                  cwd=ROOT, text=True, capture_output=True)
            if proc.stderr:
                print(proc.stderr, file=sys.stderr, end='')
            if proc.returncode:
                print(proc.stdout, end='')
                raise RuntimeError(f'{lane} child exit {proc.returncode}')
            lines = proc.stdout.splitlines()
            for line in lines[:-1]:
                print(line)
            lanes.append(json.loads(lines[-1]))
            print(json.dumps(lanes[-1], sort_keys=True), flush=True)
        if any(lanes[0][key] != lanes[1][key] for key in ('strategy', 'plan', 'logical', 'yaml_sha256')):
            raise ValueError('lane strategy, logical plan or YAML mismatch')
    after = pilot_fingerprint()
    if before != after:
        raise ValueError('pilot changed during preflight')
    check_revision()
    print('pilot_fingerprint_after:', after)
    print('preflight: registered both lanes; no replay or parity claim')


def observe_pilot_topology():
    """Observe native callbacks without changing dispatch or claiming financial parity."""
    output = ROOT / 'results/rust_engine/engine_ab_runs' / ('topology-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    print('output:', output, flush=True)
    report = {'status': 'error', 'yaml_revision': REVISION, 'day': DAY}
    try:
        report['pilot_before'] = pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', REVISION + ':' + YAML], cwd=ROOT)
        report['yaml_sha256'] = hashlib.sha256(blob).hexdigest()
        with tempfile.TemporaryDirectory(prefix='topology-stage-') as tmp:
            stage = Path(tmp)
            (stage / (STRATEGY + '.yaml')).write_bytes(blob)
            report['observation'] = register_lane(stage, 'on', replay=True, observe=True)
        report['status'] = 'observed'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    try:
        report['pilot_after'] = pilot_fingerprint()
        if report.get('pilot_before') != report['pilot_after']:
            raise ValueError('pilot changed during observation')
    except Exception as exc:
        report['status'] = 'error'
        report['postcheck_error'] = f'{type(exc).__name__}: {exc}'
    (output / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(report, indent=2, sort_keys=True), flush=True)
    if report['status'] != 'observed':
        raise RuntimeError('observation incomplete; see report')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observe-pilot-topology', action='store_true')
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--compare-day', action='store_true')
    parser.add_argument('--child', nargs=2, metavar=('STAGE', 'LANE'))
    parser.add_argument('--replay-child', nargs=2, metavar=('STAGE', 'LANE'))
    args = parser.parse_args()
    try:
        if args.observe_pilot_topology and not any((args.child, args.replay_child, args.preflight, args.compare_day)):
            observe_pilot_topology()
        elif args.observe_pilot_topology:
            parser.error('--observe-pilot-topology cannot be combined with other modes')
        elif args.child and not args.preflight and not args.compare_day and not args.replay_child and args.child[1] in ('off', 'on'):
            print(json.dumps(register_lane(Path(args.child[0]), args.child[1]), sort_keys=True))
        elif args.replay_child and not args.preflight and not args.compare_day and not args.child and args.replay_child[1] in ('off', 'on'):
            print(json.dumps(register_lane(Path(args.replay_child[0]), args.replay_child[1], replay=True), sort_keys=True))
        elif args.preflight and not args.child and not args.replay_child and not args.compare_day:
            preflight()
        elif args.compare_day and not args.child and not args.replay_child and not args.preflight:
            compare_day()
        else:
            parser.error('select --preflight')
    except Exception:
        traceback.print_exc()
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
