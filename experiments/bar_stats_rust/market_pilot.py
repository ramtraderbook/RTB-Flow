"""Owner-scoped BarStats A/B on verified local copies, never the installed cache.

Replay: August 1 and 4, 2026. Cribado plus checkpoint restart: August 1–2.
The strategy is a diagnostic, not an edge test or strategy/promotion candidate.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import pickle
import runpy
import shutil
import statistics
import subprocess
import sys
import time

from check_fixture import encoded, read_json
from replay_fixture import CONDITIONS, ROOT, run as replay

PILOT = ROOT / 'results/bar_stats/market-pilot-v1'
INPUT = PILOT / 'input'
REPLAY_DAYS = ('2026-08-01', '2026-08-04')
CACHE_DAYS = ('2026-08-01', '2026-08-02')
LANES = ('python', 'rust')
INTERRUPTED = 75


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def save_json(path, value):
    with path.open('x', encoding='utf-8') as f:
        json.dump(value, f, indent=2, allow_nan=False)
        f.write('\n')


def stage_inputs():
    source = ROOT.parent / 'campaign-regime-search/results/eligible_campaign'
    manifest_path = source / 'input-manifest-A.json'
    manifest = read_json(manifest_path)
    files = {f'aggTrades/{day}.parquet' for day in set(REPLAY_DAYS) | set(CACHE_DAYS)}
    for bucket in ('klines_1m', 'oi_history'):
        for day in ('2026-07-31', '2026-08-01', '2026-08-02', '2026-08-03', '2026-08-04'):
            files.add(f'{bucket}/{day}.parquet')
    staged = {}
    PILOT.mkdir(parents=True, exist_ok=False)
    for rel in sorted(files):
        item = source / 'inputs/A/btcusdt' / rel
        item.resolve().relative_to(source.resolve())
        expected = manifest[rel]
        if digest(item) != expected:
            raise ValueError(f'previously staged source differs from manifest: {rel}')
        dest = INPUT / 'btcusdt' / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item, dest)
        if digest(dest) != expected:
            raise ValueError(f'pilot copy differs from manifest: {rel}')
        staged[rel] = expected
    receipt = {'source_manifest_sha256': digest(manifest_path), 'files': staged,
               'repo_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
               'prototype_sha256': digest(Path(__file__).parent / 'target/release/barstats_probe_native_ext.dll')}
    save_json(PILOT / 'inputs.json', receipt)
    return receipt


def cache(lane, name, mode):
    if name not in {f'full-{lane}', f'resume-{lane}'} or (mode == 'full') != name.startswith('full-'):
        raise ValueError('unexpected cache experiment target')
    run = PILOT / 'cribado' / name
    run.resolve().relative_to(PILOT / 'cribado')
    checkpoint = run / '_checkpoints' / f'{CACHE_DAYS[0]}__{CACHE_DAYS[1]}.ckpt'
    if mode == 'resume':
        assert checkpoint.is_file(), f'missing state: {checkpoint}'
    else:
        run.mkdir(parents=True, exist_ok=False)
    if lane == 'rust':
        from backend_nautilus.indicators.general import bar_stats_actor
        from barstats_probe_native import BarStatsCalculator
        bar_stats_actor.BarStatsCalculator = BarStatsCalculator
    if mode == 'interrupt':
        from backend_nautilus.backtest import state_checkpoint
        write = state_checkpoint.write_checkpoint

        def stop_after_checkpoint(path, *args, **kwargs):
            write(path, *args, **kwargs)
            if Path(path).resolve() != checkpoint.resolve() or kwargs.get('next_day_index') != 1:
                raise RuntimeError('unexpected checkpoint boundary')
            print('PILOT_CONTROLLED_STOP after first durable checkpoint', flush=True)
            raise SystemExit(INTERRUPTED)

        state_checkpoint.write_checkpoint = stop_after_checkpoint
    os.environ.pop('RTB_FLOW_FORCE_CI_FIXTURE_DATA', None)
    sys.argv = ['build_cache_nautilus.py', '--from', CACHE_DAYS[0], '--to', CACHE_DAYS[1],
                '--data-dir', str(INPUT), '--cache-dir', str(run), '--workers', '1',
                '--chunk-days', '30', '--warmup-days', '60', '--warmup-before-from', '0']
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        runpy.run_module('scripts.build_cache_nautilus', run_name='__main__')
    finally:
        save_json(run / f'{mode}-time.json', {'wall_s': time.perf_counter() - wall,
                                               'cpu_s': time.process_time() - cpu})


def child(log, *args, expected=0):
    log.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, '-B', str(Path(__file__).resolve()), *args]
    env = {k: v for k, v in os.environ.items() if not k.startswith('RTB_')}
    with log.open('xb') as f:
        code = subprocess.run(command, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT).returncode
    if code != expected:
        raise RuntimeError(f'{log.name}: got exit {code}, expected {expected}; see {log}')
    print(f'{log.name}: exit {code}', flush=True)


def replay_pair(a, b, observe):
    for name in ('metrics.json', 'trades.json', 'equity.json', 'execution_evidence.json'):
        x, y = ((p / 'replay' / name).read_bytes() for p in (a, b))
        assert x == y, f'{a.parent.name}: {name} differs'
    m = read_json(a / 'replay/metrics.json')
    assert m['entry_signal_count'] > 0 and m['total_trades'] > 0
    assert m['execution_mode'] == 'nautilus_trade_fill' and m['result_class'] == 'EXPERIMENTAL'
    out = {'signals': m['entry_signal_count'], 'trades': m['total_trades']}
    if observe:
        x, y = (read_json(p / 'probe.json') for p in (a, b))
        keys = ('conditions', 'writes', 'ordered_stream_sha256', 'ordered_native_fills')
        assert encoded({k: x[k] for k in keys}) == encoded({k: y[k] for k in keys})
        assert x['writes'] > 0 and x['writes'] % 46 == 0 and x['ordered_native_fills']
        assert set(x['conditions']) == set(CONDITIONS)
        assert all(t['met'] > 0 for t in x['conditions'].values())
        assert x['conditions'][CONDITIONS[0]]['not_met'] > 0
        out.update(writes=x['writes'], digest=x['ordered_stream_sha256'],
                   native_fills=len(x['ordered_native_fills']), conditions=x['conditions'])
    return out


def run_replay():
    evidence = {}
    for i, day in enumerate(REPLAY_DAYS):
        root = PILOT / 'replay' / day
        for lane in LANES:
            out = root / 'observed' / lane
            child(out.with_suffix('.log'), 'replay-child', lane, day, str(out), '--observe')
        exact = replay_pair(root / 'observed/python', root / 'observed/rust', True)
        print(day, 'parity', json.dumps(exact), flush=True)
        samples = {lane: [] for lane in LANES}
        for j, pair in enumerate(('01', '02')):
            for lane in LANES[::(-1 if (i+j)%2 else 1)]:
                out = root / pair / lane
                child(out.with_suffix('.log'), 'replay-child', lane, day, str(out))
                t = read_json(out / 'probe.json')
                samples[lane].append({k: t[k] for k in ('wall_s', 'cpu_s')})
            replay_pair(root / pair / 'python', root / pair / 'rust', False)
        medians = {lane: {k: statistics.median(r[k] for r in rows) for k in ('wall_s', 'cpu_s')}
                   for lane, rows in samples.items()}
        evidence[day] = {'parity': exact, 'samples': samples, 'medians': medians}
        save_json(root / 'evidence.json', evidence[day])
        print(day, 'timed', json.dumps(evidence[day]), flush=True)
    save_json(PILOT / 'replay-evidence.json', evidence)


def cache_artifact(root, day):
    p, = root.glob(f'{day}__*.pkl.gz')
    return p


def cache_payload(root, day):
    with gzip.open(cache_artifact(root, day), 'rb') as f:
        raw = pickle.load(f)  # Only newly built files in this owned directory.
    assert Path(raw['metadata'].pop('cache_dir')).resolve() == root
    assert raw['total_ticks'] > 0 and len(raw['snapshots']) == 288
    return {'ticks': raw['total_ticks'], 'snapshots': len(raw['snapshots']),
            'payload_sha256': hashlib.sha256(encoded(raw)).hexdigest()}


def run_cache():
    root = PILOT / 'cribado'
    for lane in LANES:
        child(root / f'full-{lane}.log', 'cache-child', lane, f'full-{lane}', 'full')
    diffs = {}
    for day in CACHE_DAYS:
        a, b = [cache_payload(root / f'full-{lane}', day) for lane in LANES]
        assert a == b, f'{day}: uninterrupted Cribado snapshots differ'
        diffs[day] = a
    checkpoints = {}
    for lane in reversed(LANES):
        name = f'resume-{lane}'
        stop = root / f'interrupt-{lane}.log'
        child(stop, 'cache-child', lane, name, 'interrupt', expected=INTERRUPTED)
        assert 'PILOT_CONTROLLED_STOP after first durable checkpoint' in stop.read_text(encoding='utf-8')
        path = root / name
        first = cache_artifact(path, CACHE_DAYS[0])
        assert not list(path.glob(f'{CACHE_DAYS[1]}__*.pkl.gz'))
        first_sha = digest(first)
        ckpt, = (path / '_checkpoints').glob('*.ckpt')
        checkpoints[lane] = digest(ckpt)
        log = root / f'resume-{lane}.log'
        child(log, 'cache-child', lane, name, 'resume')
        raw = log.read_text(encoding='utf-8')
        assert '[checkpoint] RESUME' in raw and 'next day 2026-08-02' in raw and '[checkpoint] REFUSED' not in raw
        assert not ckpt.exists() and digest(first) == first_sha
        for day in CACHE_DAYS:
            assert cache_payload(path, day) == diffs[day], f'{lane} day {day}: resume differs'
    times = {lane: read_json(root / f'full-{lane}/full-time.json') for lane in LANES}
    out = {'identical_payloads': diffs, 'checkpoint_sha256': checkpoints, 'uninterrupted_timing_pair': times}
    save_json(PILOT / 'cache-evidence.json', out)
    print(json.dumps(out), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('pilot')
    rr = commands.add_parser('replay-child')
    rr.add_argument('lane', choices=LANES)
    rr.add_argument('day', choices=REPLAY_DAYS)
    rr.add_argument('output', type=Path)
    rr.add_argument('--observe', action='store_true')
    cc = commands.add_parser('cache-child')
    cc.add_argument('lane', choices=LANES)
    cc.add_argument('name')
    cc.add_argument('mode', choices=('full', 'interrupt', 'resume'))
    a = parser.parse_args()
    if a.action == 'pilot':
        receipt = stage_inputs()
        print('staged', len(receipt['files']), 'manifest-verified files, at', receipt['repo_head'], flush=True)
        run_replay()
        run_cache()
        for rel, expected in receipt['files'].items():
            assert digest(INPUT / 'btcusdt' / rel) == expected, f'pilot input was modified: {rel}'
        print('PILOT_COMPLETE staged inputs intact', flush=True)
    else:
        os.chdir(ROOT)
        sys.path.insert(0, str(ROOT))
        if a.action == 'replay-child':
            a.output.resolve().relative_to(PILOT / 'replay' / a.day)
            replay(a.lane, a.output, a.observe, market_day=a.day)
        else:
            cache(a.lane, a.name, a.mode)


if __name__ == '__main__':
    main()
