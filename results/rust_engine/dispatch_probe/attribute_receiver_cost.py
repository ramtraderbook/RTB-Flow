"""Attribute the existing synthetic ordinary receiver; never suppress registry writes."""
import collections
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[3]
BENCHMARK = Path(__file__).with_name('time_full_receiver_triple.py')


def load_benchmark():
    # Reuse the exact receiver/setup/tape, inserting probes only around its callbacks.
    source = BENCHMARK.read_text(encoding='utf-8')
    assert source.count('    writes = []\n') == 1
    assert source.count('            bus = hosts[0].msgbus\n') == 1
    source = source.replace('    writes = []\n', '''    writes = []
    probe = globals()['probe']
    original_set_probe = registry.set
    def counted_set(key, value):
        probe.write(key, value)
        return original_set_probe(key, value)
    if probe.mode in ('count', 'untagged'):
        registry.set = counted_set
''', 1)
    source = source.replace('            bus = hosts[0].msgbus\n', '''            probe.reset()
            if probe.mode in ('count', 'timed'):
                for j, handler in enumerate(handlers):
                    handlers[j] = probe.wrap(slots[j], handler)
            bus = hosts[0].msgbus
''', 1)
    namespace = {'__file__': str(BENCHMARK), '__name__': '_receiver_benchmark', 'probe': probe}
    exec(compile(source, str(BENCHMARK), 'exec'), namespace)
    return namespace


class Probe:
    def __init__(self, mode):
        self.mode = mode
        self.reset()

    def reset(self):
        self.slot = None
        self.total = 0
        self.by_slot = collections.Counter()
        self.keys = collections.Counter()
        self.repeated = collections.Counter()
        self.last = {}
        self.ns = collections.Counter()
        self.calls = collections.Counter()

    @staticmethod
    def typed_bits(value):
        if type(value) is float:
            return ('float', struct.pack('!d', value))
        if type(value) in (str, int, bool, bytes, type(None)):
            return (type(value).__name__, value)
        # Diagnostic comparison is deliberately conservative for non-primitive values.
        return None

    def write(self, key, value):
        self.total += 1
        slot = self.slot or '<untagged>'
        self.by_slot[slot] += 1
        self.keys[(slot, key)] += 1
        bits = self.typed_bits(value)
        if bits is not None:
            if key in self.last and self.last[key] == bits:
                self.repeated[slot] += 1
            self.last[key] = bits

    def wrap(self, slot, handler):
        def callback(tick):
            previous = self.slot
            self.slot = slot
            start = time.perf_counter_ns() if self.mode == 'timed' else 0
            try:
                return handler(tick)
            finally:
                if self.mode == 'timed':
                    self.ns[slot] += time.perf_counter_ns() - start
                    self.calls[slot] += 1
                self.slot = previous
        return callback

    def result(self):
        return {'total': self.total, 'by_slot': dict(self.by_slot),
                'keys': {slot: {key: count for (s, key), count in self.keys.items() if s == slot}
                         for slot in self.by_slot},
                'repeated_same_typed_bits': dict(self.repeated),
                'inclusive_ns': dict(self.ns), 'calls': dict(self.calls)}


def main():
    global probe
    if len(sys.argv) == 3 and sys.argv[1] == '--child':
        probe = Probe(sys.argv[2])
        bench = load_benchmark()
        result = bench['child']('ordinary', False)
        print('ATTRIBUTION ' + json.dumps({'benchmark': result, 'probe': probe.result()}, sort_keys=True))
        return
    assert len(sys.argv) == 1
    # Exercise accounting and typed float bits independently of the workload.
    check = Probe('count')
    check.write('k', 0.0)
    check.write('k', 0.0)
    check.write('k', -0.0)
    check.write('k', False)
    assert check.total == 4 and check.repeated['<untagged>'] == 1
    def inner(_):
        check.write('k', False)
    def outer(_):
        check.write('k', False)
        check.wrap('inner', inner)(None)
        check.write('k', False)
    check.wrap('outer', outer)(None)
    assert check.by_slot == {'<untagged>': 4, 'outer': 2, 'inner': 1}
    assert check.slot is None and sum(check.by_slot.values()) == check.total == 7
    runs = {}
    for mode in ('baseline', 'untagged', 'count', 'timed'):
        cmd = [sys.executable, '-B', str(Path(__file__).resolve()), '--child', mode]
        p = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
        if p.returncode:
            raise RuntimeError(f'{mode} exit {p.returncode}\n{p.stdout}\n{p.stderr}')
        lines = [line[12:] for line in p.stdout.splitlines() if line.startswith('ATTRIBUTION ')]
        assert len(lines) == 1, (p.stdout, p.stderr)
        runs[mode] = json.loads(lines[0])
    base = runs['baseline']['benchmark']
    assert all(r['benchmark']['tape_sha256'] == base['tape_sha256'] and r['benchmark']['active_slots'] == base['active_slots'] for r in runs.values())
    untagged = runs['untagged']['probe']
    count = runs['count']['probe']
    timing = runs['timed']['probe']
    assert count['total'] == untagged['total'] == 5882403
    assert untagged['by_slot'] == {'<untagged>': untagged['total']}
    assert sum(count['by_slot'].values()) == count['total'] and count['by_slot'].get('<untagged>', 0) == 0
    assert all(sum(count['keys'][slot].values()) == n for slot, n in count['by_slot'].items())
    assert all(n <= count['by_slot'][slot] for slot, n in count['repeated_same_typed_bits'].items())
    assert set(timing['calls']) == set(base['active_slots']) and all(n == base['ticks'] for n in timing['calls'].values())
    report = {'scope': 'bounded synthetic ordinary full receiver; inclusive callback times include instrumentation, not additive speedup estimates; repeated values diagnostic only', 'runs': runs,
              'rank_writes': sorted(count['by_slot'].items(), key=lambda x: -x[1]),
              'rank_inclusive_ns': sorted(timing['inclusive_ns'].items(), key=lambda x: -x[1])}
    destination = ROOT / 'results/rust_engine/engine_ab_runs' / ('receiver-attribution-' + uuid.uuid4().hex + '.json')
    with destination.open('x', encoding='utf-8') as f:
        json.dump(report, f, indent=2, sort_keys=True)
    print('REPORT', destination)
    print(json.dumps({'rank_writes': report['rank_writes'], 'rank_inclusive_ns': report['rank_inclusive_ns'], 'elapsed_s': {k: v['benchmark']['elapsed_s'] for k, v in runs.items()}}, indent=2))


if __name__ == '__main__':
    main()
