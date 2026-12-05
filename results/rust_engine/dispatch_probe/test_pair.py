import importlib.util
from importlib.machinery import ExtensionFileLoader
from pathlib import Path
from types import SimpleNamespace
import unittest
import pickle
import os
import hashlib
import sys
# Separate process/mode: do not load the production engine or Pair extension first.
if os.environ.get('SHARED_DISPATCH_TEST') == '1':
    path = Path(os.environ['SHARED_DISPATCH_PYD']).resolve(strict=True)
    expected = os.environ['SHARED_DISPATCH_SHA256']
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if len(expected) != 64 or actual != expected.lower():
        raise ValueError(f'SHA-256 mismatch for {path}: {actual}')
    print('shared dispatch binary:', path, actual, flush=True)
    loader = ExtensionFileLoader('rtb_indicator_engine', str(path))
    spec = importlib.util.spec_from_file_location(loader.name, path, loader=loader)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    IndicatorEngine = module.IndicatorEngine
else:
    from backend_nautilus.native.engine_native import IndicatorEngine
    path = Path(os.environ.get('DISPATCH_PROBE_DLL', Path(__file__).parent / 'target/debug/dispatch_probe.dll')).resolve(strict=True)
    if 'DISPATCH_PROBE_SHA256' in os.environ:
        assert hashlib.sha256(path.read_bytes()).hexdigest() == os.environ['DISPATCH_PROBE_SHA256']
    print('dispatch probe binary:', path, hashlib.sha256(path.read_bytes()).hexdigest())
    spec = importlib.util.spec_from_file_location('dispatch_probe', path, loader=ExtensionFileLoader('dispatch_probe', str(path)))
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)

class PairTests(unittest.TestCase):
    def test_single_entry_matches_split_with_reentry_and_failure(self):
        def run(single, failure=False):
            pair = probe.Pair()
            events, counts = [], {'outer': 0, 'nested': 0, 'callbacks': 0}
            sentinel = RuntimeError('observer failure')
            def deliver(t, size, nested=False):
                counts['nested' if nested else 'outer'] += 1
                tick = SimpleNamespace(ts_event=t)
                def apply(effects):
                    counts['callbacks'] += 1
                    for key, value in effects:
                        events.append((t, key, value))
                        if key == 'vpin_value':
                            events.append(('before', pair.raw_states()))
                            if failure:
                                raise sentinel
                            deliver(t + 1_000_000_000, 0.1, True)
                            events.append(('after', pair.raw_states()))
                if single:
                    pair.dispatch_trade(t, t, 68000.0, size, False, tick, apply)
                else:
                    pending, effects = pair.begin(t, t, 68000.0, size, False, tick)
                    if pending:
                        apply(effects)
                        effects = pair.finish(tick.ts_event)
                    if effects:
                        apply(effects)
            deliver(1_000_000_000, 49.9)
            try:
                deliver(2_000_000_000, 0.1)
            except RuntimeError as error:
                self.assertIs(error, sentinel)
            else:
                self.assertFalse(failure)
            return events, pair.raw_states(), counts
        for failure in (False, True):
            reference, actual = run(False, failure), run(True, failure)
            self.assertEqual(reference, actual)
            self.assertEqual(actual[2]['outer'], 2)
            self.assertEqual(actual[2]['nested'], 0 if failure else 1)
            self.assertEqual(actual[0][0][1], 'vpin_value')
            self.assertEqual(actual[2]['callbacks'], 1)

    def test_single_timestamp_error_after_extras(self):
        pair, reference = probe.Pair(), probe.Pair()
        class Tick:
            @property
            def ts_event(self):
                self.assertion = pair.raw_states()
                raise ValueError('timestamp failure')
        tick = Tick()
        with self.assertRaisesRegex(ValueError, 'timestamp failure'):
            pair.dispatch_trade(1, 1, 68000.0, 1.0, False, tick, lambda effects: self.fail('unexpected effects'))
        reference.begin(1, 1, 68000.0, 1.0, False, SimpleNamespace(ts_event=1))
        self.assertEqual(tick.assertion[0], reference.raw_states()[0])
        self.assertEqual(pair.velocity_state(), probe.Pair().velocity_state())

    def test_quiet_and_boundary_reentry(self):
        def run(combined):
            engine = probe.Pair() if combined else IndicatorEngine()
            writes, observations = [], []
            counts = {'combined': 0, 'extras': 0, 'velocity': 0, 'resume': 0}
            def raw():
                if combined: return engine.raw_states()
                state = pickle.loads(engine.__getstate__())
                return state[12], state[13]
            def deliver(t, size, nested=False):
                if combined:
                    counts['combined'] += 1
                    pending, effects = engine.begin(t, t, 68000.0, size, False, SimpleNamespace(ts_event=t))
                    velocity_effects = [] if pending else effects
                    if not pending: effects = []
                else:
                    counts['extras'] += 1
                    effects = engine.extras_on_trade(t, t, 68000.0, size, False)
                    pending = True
                for key, value in effects:
                    writes.append((t, key, value))
                    if nested and key == 'vpin_value':
                        observations.append(('before', engine.extras_state(), engine.velocity_state(), raw()))
                        deliver(t + 1_000_000_000, 0.1)
                        observations.append(('after', engine.extras_state(), engine.velocity_state(), raw()))
                if pending:
                    counts['resume' if combined else 'velocity'] += 1
                    effects = engine.finish(t) if combined else engine.velocity_on_trade(t)
                else:
                    effects = velocity_effects
                writes.extend((t, key, value) for key, value in effects)
            deliver(1_000_000_000, 49.9)
            deliver(2_000_000_000, 0.1, True)
            deliver(12_000_000_000, 0.1)
            return writes, observations, engine.extras_state(), engine.velocity_state(), counts
        old, new = run(False), run(True)
        self.assertEqual(old[:4], new[:4])
        self.assertEqual(old[4], {'combined': 0, 'extras': 4, 'velocity': 4, 'resume': 0})
        self.assertEqual(new[4], {'combined': 4, 'extras': 0, 'velocity': 0, 'resume': 1})
        self.assertEqual([x[1] for x in new[0][:8]], ['vpin_value','vpin_bucket_count','vpin_current_bucket_fill','vpin_imbalance','vpin_percentile','vpin_toxicity_active','vpin_toxicity_level','__data__'])
        self.assertEqual(new[1][0][2], new[1][1][2])
        self.assertEqual(new[1][0][3][1][1], 1)
        self.assertEqual(new[1][1][3][1][1], 2)
        self.assertNotEqual(new[1][0][1]['vpin_current_bucket_fill'], new[1][1][1]['vpin_current_bucket_fill'])

    def test_coincident_extras_and_velocity_boundary(self):
        def run(single):
            pair = probe.Pair()
            writes = []
            for t, size in ((9_999_999_999, 49.9), (10_000_000_000, 0.1)):
                tick = SimpleNamespace(ts_event=t)
                def apply(effects):
                    writes.extend((t, key, value) for key, value in effects)
                if single:
                    pair.dispatch_trade(t, t, 68000.0, size, False, tick, apply)
                else:
                    pending, effects = pair.begin(t, t, 68000.0, size, False, tick)
                    if pending:
                        apply(effects)
                        effects = pair.finish(tick.ts_event)
                    if effects:
                        apply(effects)
            return writes, pair.raw_states(), pair.extras_state(), pair.velocity_state()
        split, paired = run(False), run(True)
        self.assertEqual(split, paired)
        keys = [key for t, key, value in paired[0] if t == 10_000_000_000]
        self.assertEqual(keys[:7], ['vpin_value', 'vpin_bucket_count', 'vpin_current_bucket_fill',
                                    'vpin_imbalance', 'vpin_percentile', 'vpin_toxicity_active',
                                    'vpin_toxicity_level'])
        self.assertEqual(keys[7:], ['__data__', 'trade_velocity_rate', 'trade_velocity_z',
                                    'trade_velocity_bucket_count'])

    def test_profile_real_native_entries_and_reverse_callbacks(self):
        def run(single):
            pair = probe.Pair()
            entries, callbacks, writes = [], [], []
            depth = 0
            def profile(frame, event, arg):
                if event == 'c_call' and getattr(arg, '__self__', None) is pair:
                    name = getattr(arg, '__name__', '')
                    if name in ('begin', 'finish', 'dispatch_trade'):
                        entries.append((name, depth))
                elif event == 'call' and frame.f_code is apply.__code__:
                    callbacks.append(depth)
            def apply(effects):
                for key, value in effects:
                    writes.append((key, value))
                    if key == 'vpin_value':
                        deliver(11_000_000_000, 0.1)
            def deliver(t, size):
                nonlocal depth
                depth += 1
                try:
                    tick = SimpleNamespace(ts_event=t)
                    if single:
                        pair.dispatch_trade(t, t, 68000.0, size, False, tick, apply)
                    else:
                        pending, effects = pair.begin(t, t, 68000.0, size, False, tick)
                        if pending:
                            apply(effects)
                            effects = pair.finish(tick.ts_event)
                        if effects:
                            apply(effects)
                finally:
                    depth -= 1
            previous = sys.getprofile()
            try:
                sys.setprofile(profile)
                deliver(9_999_999_999, 49.9)
                deliver(10_000_000_000, 0.1)
            finally:
                sys.setprofile(previous)
            return entries, callbacks, writes, pair.raw_states()
        split, paired = run(False), run(True)
        self.assertEqual(split[2:], paired[2:])
        self.assertEqual(split[0], [('begin', 1), ('begin', 1), ('begin', 2), ('finish', 1)])
        self.assertEqual(paired[0], [('dispatch_trade', 1), ('dispatch_trade', 1), ('dispatch_trade', 2)])
        self.assertEqual(split[1], paired[1])
        self.assertEqual(paired[1], [1, 2])

    def test_partial_error(self):
        base, pair = IndicatorEngine(), probe.Pair()
        for engine, method in ((base, base.extras_on_trade), (pair, pair.begin)):
            with self.assertRaisesRegex(ValueError, 'cannot convert float NaN'):
                if engine is base: method(1, 1, float('nan'), 1.0, False)
                else: method(1, 1, float('nan'), 1.0, False, SimpleNamespace(ts_event=1))
        self.assertEqual(base.extras_state(), pair.extras_state())
        self.assertEqual(base.velocity_state(), pair.velocity_state())

    def test_deferred_lookup_and_publication_error(self):
        pair = probe.Pair()
        class Tick:
            @property
            def ts_event(self):
                self.assertion = pair.extras_state()['vpin_bucket_count']
                return 1
        tick = Tick()
        pending, _ = pair.begin(1, 1, 1.0, 49.9, False, tick)
        self.assertFalse(pending)
        self.assertEqual(tick.assertion, 0)
        del tick.assertion
        pending, effects = pair.begin(2, 2, 1.0, 0.1, False, tick)
        self.assertTrue(pending)
        self.assertFalse(hasattr(tick, 'assertion'))
        self.assertEqual(effects[0], ('vpin_value', None))
        # A host publication failure stops before finish, retaining Extras state.
        self.assertEqual(pair.extras_state()['vpin_bucket_count'], 1)
        self.assertEqual(pair.velocity_state()['trade_velocity_bucket_count'], 0)

    def test_velocity_timestamp_failure_after_extras(self):
        pair, base = probe.Pair(), IndicatorEngine()
        class Tick:
            @property
            def ts_event(self):
                self.assert_count = pair.extras_state()['vpin_current_bucket_fill']
                raise ValueError('timestamp failure')
        tick = Tick()
        base.extras_on_trade(1, 1, 68000.0, 1.0, False)
        with self.assertRaisesRegex(ValueError, 'timestamp failure'):
            pair.begin(1, 1, 68000.0, 1.0, False, tick)
        self.assertEqual(tick.assert_count, 0.02)
        self.assertEqual(pair.extras_state(), base.extras_state())
        self.assertEqual(pair.velocity_state(), base.velocity_state())
        old = pickle.loads(base.__getstate__())
        self.assertEqual(pair.raw_states(), (old[12], old[13]))

    def test_publication_exception_prefix_matches(self):
        def run(combined):
            engine = probe.Pair() if combined else IndicatorEngine()
            tick = SimpleNamespace(ts_event=1)
            if combined: engine.begin(1, 1, 68000.0, 49.9, False, tick)
            else:
                engine.extras_on_trade(1, 1, 68000.0, 49.9, False)
                engine.velocity_on_trade(1)
            events = []
            try:
                if combined: pending, effects = engine.begin(2, 2, 68000.0, 0.1, False, tick)
                else: effects = engine.extras_on_trade(2, 2, 68000.0, 0.1, False)
                for key, value in effects:
                    events.append((key, value))
                    raise RuntimeError('publish failed')
                if combined and pending: engine.finish(2)
                elif not combined: engine.velocity_on_trade(2)
            except RuntimeError as error:
                return events, str(error), engine.extras_state(), engine.velocity_state()
            self.fail('publication should fail')
        self.assertEqual(run(False), run(True))
        self.assertEqual(run(True)[0], [('vpin_value', None)])

@unittest.skipUnless(os.environ.get('SHARED_DISPATCH_TEST') == '1', 'explicit shared dispatch mode only')
class SharedDispatchTests(unittest.TestCase):
    def test_cvd_delta_order_sentinel_failure_and_recovery(self):
        from nautilus_trader.model.enums import AggressorSide
        from backend_nautilus.indicators.native_engine_actor import _calendar_day_ms

        def run(combined, scenario):
            engine = IndicatorEngine()
            trace, writes = [], []
            class Tick:
                def __init__(self): self.calls = 0
                @property
                def trade_id(self):
                    self.calls += 1
                    trace.append(('id', self.calls))
                    if scenario == 'first_failure' and self.calls == 1: raise ValueError('first')
                    if scenario == 'second_failure' and self.calls == 2: raise ValueError('second')
                    return 'NATIVE-CLOSE-x' if scenario == 'sentinel' or (scenario == 'second_skip' and self.calls == 2) else 'real'
                @property
                def ts_event(self): trace.append('time'); return 1_000_000_000
                @property
                def price(self): trace.append('price'); return 68000.0
                @property
                def size(self): trace.append('size'); return 2.0
                @property
                def aggressor_side(self): trace.append('side'); return AggressorSide.BUYER
            def extract(tick, slot):
                trace.append(slot)
                if str(tick.trade_id).startswith('NATIVE-CLOSE-'): return None
                return (_calendar_day_ms(tick.ts_event), float(tick.price), float(tick.size),
                        tick.aggressor_side == AggressorSide.SELLER)
            def deliver(slot, effects):
                writes.extend((slot, key, value) for key, value in effects)
            def dispatch(tick):
                if combined:
                    if combined == 'ordered':
                        engine.experimental_ordered_trade_dispatch(['cvd', 'delta'], 0, 0, 0.0, 0.0, False, tick, extract, deliver, lambda tick: None)
                    else:
                        engine.experimental_cvd_delta_dispatch(tick, extract, deliver)
                else:
                    args = extract(tick, 'cvd')
                    if args is not None: engine.cvd_on_trade(*args)
                    args = extract(tick, 'delta')
                    if args is not None:
                        effects = engine.delta_on_trade(*args)
                        if effects: deliver('delta', effects)
            try: dispatch(Tick())
            except ValueError as error: trace.append(('error', str(error)))
            before = pickle.loads(engine.__getstate__())
            cvd_bar = engine.cvd_on_bar('5m', 300_000_000_000, 300_000_000_000)
            delta_bar = engine.delta_on_bar('5m', 300_000_000_000, 300_000_000_000)
            snapshot = (engine.cvd_state(), engine.delta_state())
            scenario = 'normal'
            dispatch(Tick())
            return trace, writes, before, cvd_bar, delta_bar, snapshot, pickle.loads(engine.__getstate__())

        empty = run(False, 'sentinel')
        for scenario in ('normal', 'sentinel', 'second_skip', 'first_failure', 'second_failure'):
            with self.subTest(scenario=scenario):
                direct, combined = run(False, scenario), run(True, scenario)
                self.assertEqual(direct, combined)
                self.assertEqual(combined, run('ordered', scenario))
                if scenario == 'first_failure': self.assertEqual(direct[2], empty[2])
                if scenario in ('normal', 'second_failure', 'second_skip'):
                    self.assertNotEqual(direct[2], empty[2])
                    self.assertNotEqual(direct[3], empty[3])
                if scenario == 'second_failure': self.assertIn(('error', 'second'), direct[0])
                if scenario == 'second_skip': self.assertEqual(direct[0].count('size'), 3)

    def run_case(self, combined, fail_tick=False, reenter=False):
        engine = IndicatorEngine()
        writes, observations = [], []
        def deliver(t, size, outer=False):
            class Tick:
                @property
                def ts_event(self):
                    observations.append(('getter', engine.extras_state()['vpin_bucket_count']))
                    if outer and fail_tick:
                        raise ValueError('timestamp failure')
                    return t + (10_000_000_000 if outer else 0)
            tick = Tick()
            def apply(slot, effects):
                for key, value in effects:
                    # Data objects compare by identity; compare their published type instead.
                    writes.append((slot, key, type(value).__name__ if key == '__data__' else value))
                    if outer and reenter and key == 'vpin_value':
                        observations.append(('before', engine.velocity_state()))
                        deliver(t + 1_000_000_000, 0.1)
                        observations.append(('after', engine.velocity_state()))
            if combined:
                engine.experimental_extras_velocity_dispatch(t, t, 68000.0, size, False, tick, apply)
            else:
                pending, effects = engine.extras_velocity_begin(t, t, 68000.0, size, False, tick)
                if pending:
                    apply('extras', effects)
                    effects = engine.extras_velocity_finish(tick.ts_event)
                if effects:
                    apply('velocity', effects)
        deliver(9_999_999_999, 49.9)
        try:
            deliver(10_000_000_000, 0.1, True)
        except ValueError as error:
            if not fail_tick or str(error) != 'timestamp failure':
                raise
            observations.append(('error', str(error)))
        else:
            if fail_tick:
                self.fail('timestamp getter must raise')
        state = pickle.loads(engine.__getstate__())
        return writes, observations, engine.extras_state(), engine.velocity_state(), state[12:14]

    def test_three_slot_direct_order_and_failure_prefix(self):
        from nautilus_trader.model.enums import AggressorSide

        def run(combined, failure=None):
            engine = IndicatorEngine()
            engine.level_rejection_set_levels([(68000.0, 'VPOC')])
            engine.velocity_on_trade(1)
            writes, trace = [], []
            class Number:
                def __init__(self, name, value): self.name, self.value = name, value
                def __float__(self):
                    trace.append(self.name)
                    if failure == self.name: raise ValueError(self.name)
                    return self.value
            class Side:
                def __eq__(self, other):
                    trace.append('side')
                    if failure == 'side': raise ValueError('side')
                    return other == AggressorSide.SELLER
            class Tick:
                @property
                def ts_event(self):
                    trace.append('timestamp')
                    return 10_000_000_000
                @property
                def price(self): return Number('price', 68000.0)
                @property
                def size(self): return Number('size', 31.0)
                @property
                def aggressor_side(self): return Side()
            tick = Tick()
            def apply(slot, effects):
                trace.append(slot)
                for key, value in effects:
                    writes.append((slot, key, type(value).__name__ if key == '__data__' else value))
                    if failure == slot: raise ValueError(slot)
            def extract(tick):
                trace.append('extract')
                return (tick.ts_event, float(tick.price), float(tick.size),
                        tick.aggressor_side == AggressorSide.SELLER)
            def direct():
                effects = engine.extras_on_trade(10_000_000_000, 10_000_000_000, 68000.0, 50.0, False)
                if effects: apply('extras', effects)
                effects = engine.velocity_on_trade(tick.ts_event)
                if effects: apply('velocity', effects)
                effects = engine.level_rejection_on_trade(*extract(tick))
                if effects: apply('level_rejection', effects)
            try:
                if combined == 'ordered':
                    engine.experimental_ordered_trade_dispatch(
                        ['extras', 'velocity', 'level_rejection'], 10_000_000_000, 10_000_000_000,
                        68000.0, 50.0, False, tick, lambda *args: None, apply, extract)
                elif combined:
                    engine.experimental_extras_velocity_level_rejection_dispatch(
                        10_000_000_000, 10_000_000_000, 68000.0, 50.0, False, tick, apply, extract)
                else: direct()
            except ValueError as error:
                trace.append(('error', str(error)))
            state = pickle.loads(engine.__getstate__())
            return writes, trace, state[12:14], state[16], engine.level_rejection_state()

        for failure in (None, 'extras', 'velocity', 'price', 'size', 'side', 'level_rejection'):
            with self.subTest(failure=failure):
                direct, combined = run(False, failure), run(True, failure)
                self.assertEqual(direct, combined)
                self.assertEqual(combined, run('ordered', failure))
                if failure is None:
                    self.assertTrue(direct[4]['level_rejection_watching'])
                    self.assertEqual(direct[1].count('extract'), 1)
                    self.assertLess(direct[1].index('velocity'), direct[1].index('extract'))
                elif failure in ('extras', 'velocity'):
                    self.assertNotIn('extract', direct[1])

    def test_ordered_reentry_matches_dedicated(self):
        def run(plan, ordered):
            engine = IndicatorEngine()
            events = []
            nested = False
            def extract(tick, slot):
                nonlocal nested
                events.append(('extract', slot))
                if plan[0] == 'cvd' and slot == 'delta' and not nested:
                    nested = True
                    dispatch(2_000_000_000, 1.0)
                return (tick.ts_event // 1_000_000, 68000.0, 1.0, False)
            def level(tick):
                events.append(('level', tick.ts_event))
                return (tick.ts_event, 68000.0, 1.0, False)
            def deliver(slot, effects):
                nonlocal nested
                events.append((slot, [(key, type(value).__name__ if key == '__data__' else value) for key, value in effects]))
                if plan[0] == 'extras' and slot == 'extras' and not nested:
                    nested = True
                    dispatch(11_000_000_000, 0.1)
            def dispatch(ts, size):
                tick = SimpleNamespace(ts_event=ts)
                if ordered:
                    engine.experimental_ordered_trade_dispatch(plan, ts, ts, 68000.0, size, False, tick, extract, deliver, level)
                elif plan[0] == 'cvd':
                    engine.experimental_cvd_delta_dispatch(tick, extract, deliver)
                else:
                    engine.experimental_extras_velocity_level_rejection_dispatch(ts, ts, 68000.0, size, False, tick, deliver, level)
            if plan[0] == 'extras': dispatch(9_000_000_000, 49.9)
            dispatch(10_000_000_000, 0.1)
            return events, engine.__getstate__(), nested
        for plan in (['cvd', 'delta'], ['extras', 'velocity', 'level_rejection']):
            with self.subTest(plan=plan):
                expected = run(plan, False)
                self.assertTrue(expected[2])
                self.assertEqual(expected, run(plan, True))

    def test_ordered_plan_rejects_before_any_effect(self):
        engine = IndicatorEngine()
        original = engine.__getstate__()
        calls = []
        def callback(*args):
            calls.append(args)
            raise AssertionError('unexpected callback')
        for plan in ([], ['cvd'], ['delta', 'cvd'], ['cvd', 'delta', 'unknown'],
                     ['cvd', 'delta', 'delta'], ['extras', 'velocity', 'unknown'],
                     ['extras', 'level_rejection', 'velocity'], ['extras', 'velocity', 'level_rejection', 'bad']):
            with self.subTest(plan=plan):
                with self.assertRaises(ValueError):
                    engine.experimental_ordered_trade_dispatch(plan, 1, 1, 68000.0, 1.0, False,
                                                               object(), callback, callback, callback)
                self.assertEqual(original, engine.__getstate__())
                self.assertEqual(calls, [])

    def test_delayed_timestamp_and_coincident_effects(self):
        expected = self.run_case(False)
        self.assertIn(('getter', 1), expected[1])
        self.assertTrue(any(slot == 'extras' for slot, _, _ in expected[0]))
        self.assertTrue(any(slot == 'velocity' for slot, _, _ in expected[0]))
        self.assertEqual(expected, self.run_case(True))

    def test_timestamp_failure_preserves_prefix(self):
        expected = self.run_case(False, fail_tick=True)
        self.assertEqual(expected[1][-1], ('error', 'timestamp failure'))
        self.assertEqual(expected, self.run_case(True, fail_tick=True))

    def test_reentry_order(self):
        expected = self.run_case(False, reenter=True)
        self.assertTrue(any(item[0] == 'before' for item in expected[1]))
        self.assertEqual(expected, self.run_case(True, reenter=True))

if __name__ == '__main__': unittest.main()
