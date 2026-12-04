"""Tick-only differential against the pinned engine; no Nautilus runtime or bars."""
import importlib.util
from importlib.machinery import ExtensionFileLoader
from pathlib import Path
import pickle
import tempfile
from types import SimpleNamespace
import unittest

import pandas as pd
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical

path = Path(__file__).parent / 'target/debug/dispatch_probe.dll'
spec = importlib.util.spec_from_file_location('dispatch_probe', path, loader=ExtensionFileLoader('dispatch_probe', str(path)))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def run(ticks, combined, nested=False):
    engine = probe.Pair() if combined else IndicatorEngine()
    events, observed = [], []
    counts = {'ticks': 0, 'quiet': 0, 'effect': 0, 'extras': 0, 'velocity': 0, 'begin': 0, 'finish': 0}
    triggered = False

    def state():
        if combined:
            return engine.raw_states()
        slots = pickle.loads(engine.__getstate__())
        return slots[12], slots[13]

    def deliver(t, init, price, size, maker, allow_nested=False):
        nonlocal triggered
        counts['ticks'] += 1
        tick = SimpleNamespace(ts_event=t)
        if combined:
            counts['begin'] += 1
            pending, effects = engine.begin(t, init, price, size, maker, tick)
            if pending:
                extra, velocity = effects, []
            else:
                extra, velocity = [], effects
        else:
            counts['extras'] += 1
            extra = engine.extras_on_trade(t, init, price, size, maker)
            pending, velocity = bool(extra), []
        counts['effect' if pending else 'quiet'] += 1
        for key, value in extra:
            events.append((t, 'publish' if key == '__data__' else 'write', key, canonical(value)))
            if key == '__data__' and allow_nested and not triggered:
                triggered = True
                observed.append(('before', canonical(state())))
                deliver(t + 1_000_000_000, init + 1_000_000_000, price, 0.1, False)
                observed.append(('after', canonical(state())))
        if combined and pending:
            counts['finish'] += 1
            velocity = engine.finish(t)
        elif not combined:
            counts['velocity'] += 1
            velocity = engine.velocity_on_trade(t)
        for key, value in velocity:
            events.append((t, 'write', key, canonical(value)))

    for t, init, price, size, maker in ticks:
        deliver(t, init, price, size, maker, nested)
    return events, observed, canonical(state()), counts, triggered


class TapeTests(unittest.TestCase):
    def test_existing_boundaries_tape(self):
        with tempfile.TemporaryDirectory(prefix='dispatch-tape-') as scratch:
            days = generate_tape(Path(scratch), 'boundaries')
            frame = pd.read_parquet(Path(scratch) / 'btcusdt' / 'aggTrades' / (days[0] + '.parquet'))
            self.assertEqual(len(frame), 1800)
            offsets = set((frame.timestamp % 86_400_000).tolist())
            self.assertTrue({300_000, 900_000, 3_600_000} <= offsets)
            ticks = [(int(r.timestamp)*1_000_000, int(r.timestamp)*1_000_000,
                      float(r.price), float(r.quantity), bool(r.is_buyer_maker))
                     for r in frame.itertuples()]
        baseline, pair = run(ticks, False), run(ticks, True)
        for index, (left, right) in enumerate(zip(baseline[0], pair[0])):
            self.assertEqual(left, right, f'first event mismatch at {index}')
        self.assertEqual(len(baseline[0]), len(pair[0]), 'event count mismatch')
        self.assertEqual(baseline[2], pair[2], 'final raw state mismatch')
        bc, pc = baseline[3], pair[3]
        self.assertEqual((bc['quiet'], bc['effect']), (pc['quiet'], pc['effect']))
        self.assertGreater(pc['quiet'], 0)
        self.assertGreater(pc['effect'], 0)
        self.assertGreater(sum(e[1] == 'publish' for e in pair[0]), 0)
        self.assertEqual((bc['extras'], bc['velocity']), (1800, 1800))
        self.assertEqual((pc['begin'], pc['finish']), (1800, pc['effect']))
        print('TAPE_COUNTS', bc, pc, 'writes', sum(e[1] == 'write' for e in pair[0]),
              'publications', sum(e[1] == 'publish' for e in pair[0]), 'mismatches', 0)

    def test_nested_publication_control(self):
        ticks = [(1_000_000_000, 1_000_000_000, 68000.0, 49.9, False),
                 (2_000_000_000, 2_000_000_000, 68000.0, 0.1, False)]
        baseline, pair = run(ticks, False, nested=True), run(ticks, True, nested=True)
        self.assertTrue(baseline[4] and pair[4])
        self.assertEqual(baseline[:3], pair[:3])
        self.assertEqual([x[0] for x in pair[1]], ['before', 'after'])
        self.assertNotEqual(pair[1][0][1], pair[1][1][1])
        self.assertEqual(pair[3]['ticks'], 3)
        self.assertEqual(pair[3]['effect'], 1)
        self.assertEqual(pair[3]['finish'], 1)
        self.assertEqual((baseline[3]['extras'], baseline[3]['velocity']), (3, 3))
        print('NESTED_COUNTS', baseline[3], pair[3], 'mismatches', 0)

if __name__ == '__main__':
    unittest.main()
