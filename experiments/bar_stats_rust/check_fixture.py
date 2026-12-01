"""Compare only artifacts produced by these committed-fixture diagnostic runners."""
from __future__ import annotations

import argparse
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import pickle
import statistics

from replay_fixture import CONDITIONS, ROOT


def encoded(value):
    return json.dumps(value, separators=(',', ':'), allow_nan=False).encode('ascii')


def read_json(path):
    return json.loads(path.read_bytes())


def compare_replay(control: Path, candidate: Path, *, observe: bool) -> dict:
    files = ('metrics.json', 'trades.json', 'equity.json', 'execution_evidence.json')
    for name in files:
        assert (control / 'replay' / name).read_bytes() == (candidate / 'replay' / name).read_bytes(), name
    metrics = read_json(control / 'replay/metrics.json')
    assert metrics['execution_mode'] == 'nautilus_trade_fill' and metrics['result_class'] == 'EXPERIMENTAL'
    assert metrics['entry_signal_count'] == len(read_json(control / 'replay/trades.json')) == 3
    out = {'signals': metrics['entry_signal_count'], 'trades': metrics['total_trades'], 'files': files}
    if observe:
        a, b = [read_json(p / 'probe.json') for p in (control, candidate)]
        for key in ('conditions', 'writes', 'ordered_stream_sha256', 'ordered_native_fills'):
            assert encoded(a[key]) == encoded(b[key]), key
        assert a['writes'] == 46 * 50_000
        assert set(a['conditions']) == set(CONDITIONS)
        assert all(v['met'] and v['not_met'] for v in a['conditions'].values())
        fills = a['ordered_native_fills']
        # Two legs split 0.007 BTC into 0.003 + 0.004 fills on this tape.
        assert len(fills) == 8
        for side in ('1', '2'):
            quantities = sorted(Decimal(row[3]) for row in fills if row[1] == side)
            assert quantities == list(map(Decimal, ('0.003', '0.004', '0.007', '0.007')))
        out.update(writes=a['writes'], ordered_stream_sha256=a['ordered_stream_sha256'],
                   native_fills=len(fills), conditions=a['conditions'])
    return out


def compare_cache(control: Path, candidate: Path) -> dict:
    paths, payloads = [], []
    for run in (control, candidate):
        path, = (run / 'cache').glob('*.pkl.gz')
        paths.append(path.name)
        # Only the builder's newly written output under the owned scratch path.
        with gzip.open(path, 'rb') as f:
            payload = pickle.load(f)
        assert Path(payload['metadata'].pop('cache_dir')).resolve() == run.resolve() / 'cache'
        payloads.append(payload)
    a, b = payloads
    assert paths[0] == paths[1]
    assert a['total_ticks'] == b['total_ticks'] == 50_000
    assert len(a['snapshots']) == 7
    assert encoded(a) == encoded(b)
    return {'ticks': a['total_ticks'], 'snapshots': len(a['snapshots']),
            'payload_sha256_excluding_cache_dir': hashlib.sha256(encoded(a)).hexdigest()}


def check(mode: str, root: Path):
    root = root.resolve()
    root.relative_to(ROOT / 'results/bar_stats')
    if mode == 'replay-observed':
        assert (root / 'python/probe.json').is_file() and (root / 'rust/probe.json').is_file()
        return compare_replay(root / 'python', root / 'rust', observe=True)
    if mode == 'cache-parity':
        return compare_cache(root / 'python', root / 'rust')
    samples = {lane: [] for lane in ('python', 'rust')}
    for pair in ('01', '02', '03'):
        a, b = [root / f'{pair}-{lane}' for lane in samples]
        if mode == 'replay-timed':
            compare_replay(a, b, observe=False)
        else:
            compare_cache(a, b)
        for lane, path in zip(samples, (a, b), strict=True):
            samples[lane].append(read_json(path / 'probe.json'))
    medians = {lane: {key: statistics.median(r[key] for r in runs)
                      for key in ('wall_s', 'cpu_s')} for lane, runs in samples.items()}
    change = {key: 100 * (medians['rust'][key] / medians['python'][key] - 1)
              for key in ('wall_s', 'cpu_s')}
    return {'mode': mode, 'samples': samples, 'medians': medians, 'rust_delta_pct': change}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['replay-observed', 'cache-parity', 'replay-timed', 'cache-timed'])
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    print(json.dumps(check(args.mode, args.root), indent=2))


if __name__ == '__main__':
    main()
