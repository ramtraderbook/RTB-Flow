"""Isolated four-process Aug 1 Cribado API measurement, gated by parity."""
import dataclasses
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from results.rust_engine.real_cribado_parity import DAY, FILES, INPUT, digest

REVISION = '99a677096c7bf2b453bb3b686b37eccef51b2f1a'
FINGERPRINT = '6a1754e86744d3e1413ed239da5f685278893ea59fc303db459f2a47691024f0'


def head():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()


def check_revision():
    if head() != REVISION:
        raise ValueError('HEAD changed or is not the frozen revision')
    if subprocess.run(['git', 'diff', '--quiet'], cwd=ROOT).returncode or subprocess.run(
            ['git', 'diff', '--cached', '--quiet'], cwd=ROOT).returncode:
        raise ValueError('tracked worktree/index differs from frozen revision')


def fingerprint(mapping):
    return hashlib.sha256(json.dumps(mapping, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def input_hashes():
    return {name: digest(INPUT / name) for name in FILES}


def child(out, index, lane):
    from backend_nautilus.backtest import engine_runner
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from results.rust_engine.measure_engine_ab import SLOTS
    assert len(SLOTS) == 27 and set(SLOTS) == set(SUPPORTED_NATIVE_SLOTS)
    check_revision()
    os.environ['RTB_NATIVE_ENGINE'] = '' if lane == 'off' else ','.join(SLOTS)
    observed, keys = [], []
    build, save = engine_runner.build_raw_actors_and_strategy, CacheStorage.save

    def capture_build(*args, **kwargs):
        actors, strategy = build(*args, **kwargs)
        observed.append(sorted(a._native_slot for a in actors if isinstance(a, NativeEngineActor)))
        return actors, strategy

    def capture_save(self, cache):
        keys.append(cache.key)
        return save(self, cache)

    engine_runner.build_raw_actors_and_strategy = capture_build
    CacheStorage.save = capture_save
    directory = out / f'{index}-{lane}'
    start = time.perf_counter()
    result = build_nautilus_cache(DAY, DAY, data_dir=out / 'input', cache_dir=directory,
                                  strategies_dir=str(out), chunk_days=1, warmup_days=0)
    elapsed = time.perf_counter() - start
    check_revision()
    if not result.is_complete or result.days_cached != 1 or result.total_ticks != 399219:
        raise ValueError(f'build failed: ticks={result.total_ticks}, errors={result.errors}')
    if len(keys) != 1 or observed != ([[]] if lane == 'off' else [sorted(SLOTS)]):
        raise ValueError('incorrect keys or constructed slots')
    cache = CacheStorage(directory).load_strict(keys[0])
    if cache.key != keys[0] or len(cache.snapshots) != 288:
        raise ValueError('invalid cache key or snapshot count')
    entries = sum(v is not None for snap in cache.snapshots for v in snap.values.values())
    if entries <= 288:
        raise ValueError('cache lacks populated values')
    record = {'lane': lane, 'revision': REVISION, 'key': dataclasses.asdict(keys[0]),
              'slots': observed[0], 'ticks': result.total_ticks, 'snapshots': len(cache.snapshots),
              'non_null_entries': entries, 'api_seconds': elapsed}
    (out / f'{index}-{lane}.json').write_text(json.dumps(record, sort_keys=True, indent=2), encoding='utf-8')


def main():
    from backend_nautilus.backtest.cache import CacheKey
    from results.rust_engine.measure_engine_ab import compare_cache_day
    base = ROOT / 'results/rust_engine/engine_ab_runs'
    base.mkdir(parents=True, exist_ok=True)
    out = base / ('real-cribado-' + uuid.uuid4().hex)
    out.mkdir(exist_ok=False)
    report = {'status': 'error', 'revision': REVISION, 'measurement_boundary':
              'build_nautilus_cache API wall time only; excludes CLI, process startup, input copy and verification',
              'limitations': 'Serial lanes; external machine activity was not controlled or measured.'}
    before = None
    try:
        check_revision()
        before = input_hashes()
        report['input_sha256_before'] = before
        report['pilot_fingerprint_before'] = fingerprint(before)
        if report['pilot_fingerprint_before'] != FINGERPRINT:
            raise ValueError('pilot fingerprint mismatch')
        for name in FILES:
            dest = out / 'input' / 'btcusdt' / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(INPUT / name, dest)
            if digest(dest) != before[name]:
                raise ValueError(f'copy mismatch: {name}')
        report['private_copies_verified'] = len(FILES)
        records = []
        for i, lane in enumerate(('off', 'on', 'on', 'off'), 1):
            check_revision()
            with (out / f'{i}-{lane}.log').open('w', encoding='utf-8') as log:
                proc = subprocess.run([sys.executable, '-B', str(Path(__file__)), '--child', str(out), str(i), lane],
                                      cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            if proc.returncode:
                raise ValueError(f'lane {i}-{lane} failed with exit {proc.returncode}; see log')
            records.append(json.loads((out / f'{i}-{lane}.json').read_text(encoding='utf-8')))
        for a, b in ((0, 1), (2, 3)):
            ka, kb = CacheKey(**records[a]['key']), CacheKey(**records[b]['key'])
            if ka == kb or ka.file_name() == kb.file_name():
                raise ValueError('OFF/ON keys not distinct')
            compare_cache_day(out / f'{a+1}-{records[a]["lane"]}', ka,
                              out / f'{b+1}-{records[b]["lane"]}', kb)
        report['comparison'] = 'both pairs strictly equal'
        check_revision()
        after = input_hashes()
        report['input_sha256_after'] = after
        report['pilot_fingerprint_after'] = fingerprint(after)
        if before != after or report['pilot_fingerprint_after'] != FINGERPRINT:
            raise ValueError('input changed during run')
        report['lanes'] = records
        report['median_api_seconds'] = {lane: statistics.median(r['api_seconds'] for r in records if r['lane'] == lane)
                                        for lane in ('off', 'on')}
        report['status'] = 'pass'
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        report['traceback'] = traceback.format_exc()
    (out / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(out), **report}, indent=2, sort_keys=True))
    return 0 if report['status'] == 'pass' else 1


if __name__ == '__main__':
    if len(sys.argv) == 5 and sys.argv[1] == '--child':
        child(Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4])
    elif len(sys.argv) == 1:
        sys.exit(main())
    else:
        raise SystemExit('invalid arguments')
