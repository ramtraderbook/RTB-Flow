"""Isolated real-day CVD/Delta dispatch experiment; never an operational switch."""
import argparse
import hashlib
import importlib.util
from importlib.machinery import ExtensionFileLoader
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import uuid
from fnmatch import fnmatchcase
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from results.rust_engine import real_replay_api_ab as api

PYD = Path('C:/Users/Administrator/AppData/Local/Temp/2/gpVJeB6a/shared-engine-cvd-delta-jo_w3ib9/rtb_indicator_engine.pyd')
SHA = 'a35fb397a750ef159b2e96d93da8216b457f571a1858941caf2abaeed313b538'
TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'
ORDER = api.CALLBACK_ORDER


def lane(stage, fused, plain=False, day=None):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor, _calendar_day_ms
    from nautilus_trader.model.enums import AggressorSide
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    if hashlib.sha256(PYD.read_bytes()).hexdigest() != SHA:
        raise ValueError('scratch engine hash mismatch')
    loader = ExtensionFileLoader('rtb_indicator_engine', str(PYD))
    spec = importlib.util.spec_from_file_location(loader.name, PYD, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    if not hasattr(module.IndicatorEngine, 'experimental_cvd_delta_dispatch'):
        raise ValueError('scratch engine lacks experimental dispatch')
    original_start = NativeEngineActor.on_start
    hosts = {}
    shared = None
    calls = 0
    current = None
    sequence = []
    complete = 0
    topology = None
    profile_before = sys.getprofile()
    real_setprofile = sys.setprofile

    def extract(tick, slot):
        if str(tick.trade_id).startswith('NATIVE-CLOSE-'):
            return None
        return (_calendar_day_ms(tick.ts_event), float(tick.price), float(tick.size),
                tick.aggressor_side == AggressorSide.SELLER)

    def deliver(slot, effects):
        if slot != 'delta':
            raise ValueError('unexpected fused delivery')
        for key, value in effects:
            hosts['delta']._registry.set(key, value)

    def receive(tick):
        nonlocal calls
        calls += 1
        shared.experimental_cvd_delta_dispatch(tick, extract, deliver)

    def start(self):
        nonlocal shared
        original_start(self)
        hosts[self._native_slot] = self
        if self._native_slot in ('cvd', 'delta'):
            if shared is None:
                shared = self._engine
            if self._engine is not shared:
                raise ValueError('CVD and Delta do not share the same engine')
            if fused:
                subs = [s for s in self.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic)
                        and getattr(s.handler, '__self__', None) is self
                        and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
                if len(subs) != 1 or subs[0].topic != TOPIC or subs[0].priority != 0:
                    raise ValueError('unsupported host trade subscription')
                self.msgbus.unsubscribe(subs[0].topic, subs[0].handler)
                if self._native_slot == 'cvd':
                    self.msgbus.subscribe(TOPIC, receive, priority=0)

    def subscriptions(bus):
        entries = []
        for sub in bus.subscriptions():
            if not fnmatchcase(TOPIC, sub.topic):
                continue
            handler = sub.handler
            owner = getattr(handler, '__self__', None)
            if handler is receive:
                label = 'pair'
            elif isinstance(owner, NativeEngineActor):
                label = owner._native_slot
                if getattr(handler, '__name__', '') != 'handle_trade_tick':
                    raise ValueError('unsupported native handler')
            elif isinstance(owner, YAMLSignalStrategy):
                label = 'strategy'
                if getattr(handler, '__name__', '') != 'handle_trade_tick':
                    raise ValueError('unsupported strategy handler')
            else:
                raise ValueError('unsupported trade subscriber')
            entries.append((sub.topic, sub.priority, label, id(owner) if owner is not None else id(handler)))
        labels = list(ORDER)
        if fused:
            labels[labels.index('cvd'):labels.index('delta') + 1] = ['pair']
        if [(e[0], e[1], e[2]) for e in entries] != [(TOPIC, 0, label) for label in labels]:
            raise ValueError('unexpected subscription topology: ' + repr(entries))
        return entries

    def trace(frame, event, arg):
        nonlocal current, sequence, complete, topology
        if event != 'call':
            return
        if frame.f_code is NativeEngineActor.on_trade_tick.__code__:
            obj = frame.f_locals['self']
            label = obj._native_slot
            tick = frame.f_locals['tick']
        elif frame.f_code is YAMLSignalStrategy.on_trade_tick.__code__:
            obj = frame.f_locals['self']
            label = 'strategy'
            tick = frame.f_locals['tick']
        elif frame.f_code is receive.__code__:
            obj = hosts['cvd']
            label = 'pair'
            tick = frame.f_locals['tick']
        else:
            return
        trade_id = str(tick.trade_id)
        if trade_id != current:
            if current is not None:
                if sequence != expected:
                    raise ValueError('unexpected callback order: ' + repr((current, sequence)))
                complete += 1
            current, sequence = trade_id, []
            actual = subscriptions(obj.msgbus)
            if topology is None:
                topology = actual
            elif actual != topology:
                raise ValueError('trade subscription identities changed')
        sequence.append(label)
        if len(sequence) > len(expected) or sequence[-1] != expected[len(sequence) - 1]:
            raise ValueError('interposed or out-of-order callback: ' + repr(sequence))

    expected = list(ORDER)
    if fused:
        expected[expected.index('cvd'):expected.index('delta') + 1] = ['pair']

    def setprofile(callback):
        if callback is None or callback is profile_before:
            real_setprofile(callback)
            return
        def combined(frame, event, arg):
            trace(frame, event, arg)
            callback(frame, event, arg)
        real_setprofile(combined)

    if day is not None:
        # Reuse the multiday feed, bounds, cold-start seeding and public outputs.
        sys.path.insert(0, str(ROOT / 'results/rust_engine'))
        import multiday_replay_parity as multiday
        from backend_nautilus.backtest.metrics import BacktestMetrics
        original_trade = NativeEngineActor.on_trade_tick
        counts = {'cvd': 0, 'delta': 0}
        def counted_trade(self, tick):
            if self._native_slot in counts:
                counts[self._native_slot] += 1
            return original_trade(self, tick)
        original_strategy_start = YAMLSignalStrategy.on_start
        def strategy_start(self):
            nonlocal topology
            original_strategy_start(self)
            topology = subscriptions(self.msgbus)
        api.DAY = day
        multiday.api.DAY = day
        def financial_replay(engine, instrument, strategy, start, observe=False):
            if observe:
                raise ValueError('financial lane cannot observe callbacks')
            result = multiday.replay_day(engine, instrument, strategy, start)
            result['metrics_without_equity_series'] = BacktestMetrics.calculate_from_event_ledger(result['trades'], 500, [])
            return result
        with patch('backend_nautilus.indicators.native_engine_actor.load_native',
                   lambda *_: SimpleNamespace(IndicatorEngine=module.IndicatorEngine)), \
             patch.object(NativeEngineActor, 'on_start', start), \
             patch.object(NativeEngineActor, 'on_trade_tick', counted_trade), \
             patch.object(YAMLSignalStrategy, 'on_start', strategy_start), \
             patch.object(api, 'replay_day', financial_replay):
            result = api.register_lane(stage, 'on', replay=True)
        ticks = result['ticks']
        expected_counts = {'cvd': 0, 'delta': 0} if fused else {'cvd': ticks, 'delta': ticks}
        if topology is None or counts != expected_counts or calls != (ticks if fused else 0):
            raise ValueError(f'dispatch invocation mismatch: {counts}, pair={calls}, ticks={ticks}')
        result['dispatch_evidence'] = {'initial_topology': topology, 'host_invocations': counts,
                                       'pair_invocations': calls, 'order': expected,
                                       'not_checked': 'subsequent topology changes and callback order'}
        return result

    if plain:
        # The strategy starts after the hosts; validate the entire initial topology
        # before the first replay trade, without a per-tick observer.
        original_strategy_start = YAMLSignalStrategy.on_start
        def strategy_start(self):
            nonlocal topology
            original_strategy_start(self)
            topology = subscriptions(self.msgbus)

        sys.path.insert(0, str(ROOT / 'results/rust_engine'))
        import plain_replay_ab
        def plain_replay(engine, instrument, strategy, start, observe=False):
            if observe:
                raise ValueError('plain lane cannot observe callbacks')
            return plain_replay_ab.replay_day(engine, instrument, strategy, start)
        with patch('backend_nautilus.indicators.native_engine_actor.load_native',
                   lambda *_: SimpleNamespace(IndicatorEngine=module.IndicatorEngine)), \
             patch.object(NativeEngineActor, 'on_start', start), \
             patch.object(YAMLSignalStrategy, 'on_start', strategy_start), \
             patch.object(api, 'replay_day', plain_replay):
            result = api.register_lane(stage, 'on', replay=True)
        if topology is None or (fused and calls != result['ticks']) or (not fused and calls != 0):
            raise ValueError(f'initial topology or pair invocation count mismatch: {calls}, {result["ticks"]}')
        result['dispatch_evidence'] = {'initial_topology': topology, 'pair_invocations': calls,
                                       'order': expected,
                                       'timed_checks': 'host subscription validation and initial full topology validation during on_start; pair invocation count increment per fused tick; bar checks',
                                       'not_checked': 'subsequent topology changes, callback order and per-tick subscription identity'}
        return result

    try:
        with patch('backend_nautilus.indicators.native_engine_actor.load_native',
                   lambda *_: SimpleNamespace(IndicatorEngine=module.IndicatorEngine)), \
             patch.object(NativeEngineActor, 'on_start', start), patch.object(sys, 'setprofile', setprofile):
            result = api.register_lane(stage, 'on', replay=True)
    finally:
        real_setprofile(profile_before)
    if current is not None:
        if sequence != expected:
            raise ValueError('incomplete final callback sequence')
        complete += 1
    if complete != result['ticks'] or (calls != result['ticks'] if fused else calls != 0):
        raise ValueError(f'callback/tick count mismatch: {complete}, {calls}, {result["ticks"]}')
    result.pop('replay_finalization_seconds', None)
    result['dispatch_evidence'] = {'complete_ticks': complete, 'pair_invocations': calls,
                                   'order': expected, 'topology': topology}
    return result


def plain_run(name):
    output = ROOT / 'results/rust_engine/engine_ab_runs' / ('plain-cvd-delta-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    print('output:', output, flush=True)
    report = {'status': 'error', 'lane': name, 'scratch_sha256': SHA,
              'yaml_revision': api.REVISION, 'reference_revision': '10ea2dab',
              'boundary': 'replay_one_day through engine.end; no profiler or trace; startup subscription checks and fused per-tick call counter are timed',
              'scope': 'single registered API lane; no timing comparison or sampled equity curve'}
    try:
        report['pilot_before'] = api.pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', api.REVISION + ':' + api.YAML], cwd=ROOT)
        ref_path = 'results/rust_engine/engine_ab_runs/cvd-delta-9cb5d1276ddd4a75a734dfd411fd785c/' + name + '.json'
        reference = json.loads(subprocess.check_output(['git', 'show', '10ea2dab:' + ref_path], cwd=ROOT))
        with tempfile.TemporaryDirectory(prefix='plain-cvd-delta-stage-') as tmp:
            stage = Path(tmp)
            (stage / (api.STRATEGY + '.yaml')).write_bytes(blob)
            result = lane(stage, name == 'fused', plain=True)
        (output / (name + '.json')).write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False), encoding='utf-8')
        fields = ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'bar_counts', 'signals', 'fills', 'trades')
        for field in fields:
            if result[field] != reference[field]:
                raise ValueError('reference mismatch: ' + field)
        if not result['fills'] or not result['trades']:
            raise ValueError('vacuous financial output')
        report.update(status='match', reference_path=ref_path, compared_fields=list(fields),
                      counts={key: len(result[key]) for key in ('signals', 'fills', 'trades')},
                      dispatch_evidence=result['dispatch_evidence'])
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    try:
        report['pilot_after'] = api.pilot_fingerprint()
        if report.get('pilot_before') != report['pilot_after']:
            raise ValueError('pilot fingerprint changed')
    except Exception as exc:
        report['status'] = 'error'
        report['postcheck_error'] = f'{type(exc).__name__}: {exc}'
    (output / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(report, indent=2, sort_keys=True), flush=True)
    if report['status'] != 'match':
        raise RuntimeError('plain lane incomplete')


def main():
    if len(sys.argv) in (4, 5) and sys.argv[1] == '--child' and sys.argv[3] in ('separate', 'fused'):
        day = sys.argv[4] if len(sys.argv) == 5 else None
        if day is not None and day not in ('2026-08-02', '2026-08-04'):
            raise ValueError('unsupported day')
        print(json.dumps(lane(Path(sys.argv[2]), sys.argv[3] == 'fused', day=day), sort_keys=True, allow_nan=False))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plain-lane', choices=('separate', 'fused'),
                        help='run one unprofiled lane; default runs the legacy comparison')
    parser.add_argument('--day', choices=('2026-08-02', '2026-08-04'),
                        help='financial-only cold-start comparison for a supported day')
    args = parser.parse_args()
    if args.day and args.plain_lane:
        parser.error('--day cannot be combined with --plain-lane')
    if args.plain_lane:
        plain_run(args.plain_lane)
        return
    output = ROOT / 'results/rust_engine/engine_ab_runs' / ('cvd-delta-' + uuid.uuid4().hex)
    output.mkdir(parents=True, exist_ok=False)
    report = {'status': 'error', 'scratch_sha256': SHA, 'yaml_revision': api.REVISION}
    print('output:', output, flush=True)
    try:
        report['pilot_before'] = api.pilot_fingerprint()
        blob = subprocess.check_output(['git', 'show', api.REVISION + ':' + api.YAML], cwd=ROOT)
        with tempfile.TemporaryDirectory(prefix='cvd-delta-stage-') as tmp:
            stage = Path(tmp)
            (stage / (api.STRATEGY + '.yaml')).write_bytes(blob)
            results = []
            for name in ('separate', 'fused'):
                command = [sys.executable, '-B', str(Path(__file__)), '--child', str(stage), name]
                if args.day:
                    command.append(args.day)
                proc = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
                (output / (name + '.stdout')).write_text(proc.stdout, encoding='utf-8')
                (output / (name + '.stderr')).write_text(proc.stderr, encoding='utf-8')
                if proc.returncode:
                    raise RuntimeError(f'{name} child exit {proc.returncode}; see {name}.stderr')
                result = json.loads(proc.stdout.splitlines()[-1])
                (output / (name + '.json')).write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False), encoding='utf-8')
                results.append(result)
                print(name, 'ticks', result['ticks'], 'signals', len(result['signals']), 'fills', len(result['fills']), 'trades', len(result['trades']), flush=True)
        if args.day:
            fields = ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'input_ticks', 'bounds',
                      'bar_counts', 'decision_counts', 'signals', 'fills', 'trades', 'final_equity',
                      'metrics_without_equity_series')
            reference_path = ROOT / 'results/rust_engine/engine_ab_runs/multiday-replay-6348aa56dcf748b0ba7658d825782db6' / (args.day + '-on.json')
            reference = json.loads(reference_path.read_text(encoding='utf-8'))
            prior_fields = tuple(key for key in fields if key != 'metrics_without_equity_series')
            for result in results:
                for key in prior_fields:
                    if result[key] != reference[key]:
                        raise ValueError('prior day mismatch: ' + key)
            report.update(day=args.day, prior_reference=str(reference_path), prior_compared_fields=prior_fields,
                          compared_fields=fields, scope='cold-start registered Replay API; final venue equity and metrics without equity series; not master/CLI parity or timing; no callback order proof',
                          counts={key: len(results[0][key]) for key in ('signals', 'fills', 'trades')},
                          ticks=results[0]['ticks'], bounds=results[0]['bounds'],
                          final_equity=results[0]['final_equity'],
                          dispatch={name: result['dispatch_evidence'] for name, result in zip(('separate', 'fused'), results)})
        else:
            fields = ('strategy', 'plan', 'logical', 'yaml_sha256', 'ticks', 'bar_counts', 'on_start_count',
                      'decisions', 'evaluations', 'signals', 'fills', 'trades', 'equity', 'metrics')
        for key in fields:
            if json.dumps(results[0][key], sort_keys=True, allow_nan=False) != json.dumps(results[1][key], sort_keys=True, allow_nan=False):
                raise ValueError('financial mismatch: ' + key)
        if not all(results[0][key] for key in ('signals', 'fills', 'trades')):
            raise ValueError('vacuous financial output')
        report['status'] = 'match'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    try:
        report['pilot_after'] = api.pilot_fingerprint()
        if report.get('pilot_before') != report['pilot_after']:
            raise ValueError('pilot fingerprint changed')
    except Exception as exc:
        report['status'] = 'error'
        report['postcheck_error'] = f'{type(exc).__name__}: {exc}'
    (output / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True), encoding='utf-8')
    print(json.dumps(report, indent=2, sort_keys=True), flush=True)
    if report['status'] != 'match':
        raise RuntimeError('comparison incomplete')


if __name__ == '__main__':
    main()
