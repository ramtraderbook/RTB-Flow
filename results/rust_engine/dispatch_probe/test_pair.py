import importlib.util
from importlib.machinery import ExtensionFileLoader
from pathlib import Path
from types import SimpleNamespace
import unittest
import pickle
from backend_nautilus.native.engine_native import IndicatorEngine

path = Path(__file__).parent / 'target/debug/dispatch_probe.dll'
spec = importlib.util.spec_from_file_location('dispatch_probe', path, loader=ExtensionFileLoader('dispatch_probe', str(path)))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

class PairTests(unittest.TestCase):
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

if __name__ == '__main__': unittest.main()
