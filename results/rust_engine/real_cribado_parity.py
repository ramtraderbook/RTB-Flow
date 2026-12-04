"""Private real-day Cribado semantic diagnostic; input hashes bind this run only."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import traceback
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DAY = '2026-08-01'
INPUT = ROOT / 'results/rust_engine/pilot_input/btcusdt'
FILES = sorted([f'aggTrades/2026-08-{d}.parquet' for d in ('01', '02', '04')] +
               [f'{kind}/2026-{day}.parquet' for kind in ('klines_1m', 'oi_history')
                for day in ('07-31', '08-01', '08-02', '08-03', '08-04')])


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def hashes():
    return {f'results/rust_engine/pilot_input/btcusdt/{name}': digest(INPUT / name)
            for name in FILES}


def run(out, report):
    from backend_nautilus.backtest import engine_runner
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
    from backend_nautilus.backtest.cache import CacheStorage
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from results.rust_engine.measure_engine_ab import SLOTS, compare_cache_day

    assert len(SLOTS) == 27 and set(SLOTS) == set(SUPPORTED_NATIVE_SLOTS)
    before = hashes()
    report['input_sha256_before'] = before
    data = out / 'input' / 'btcusdt'
    for name in FILES:
        target = data / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(INPUT / name, target)
        if digest(target) != before[f'results/rust_engine/pilot_input/btcusdt/{name}']:
            raise ValueError(f'private copy mismatch: {name}')
    report['private_copies_verified'] = len(FILES)
    original_build, original_save = engine_runner.build_raw_actors_and_strategy, CacheStorage.save
    keys, observed = [], []

    def capture_build(*args, **kwargs):
        actors, strategy = original_build(*args, **kwargs)
        observed.append(sorted(a._native_slot for a in actors if isinstance(a, NativeEngineActor)))
        return actors, strategy

    def capture_save(self, cache):
        keys.append(cache.key)
        return original_save(self, cache)

    engine_runner.build_raw_actors_and_strategy = capture_build
    CacheStorage.save = capture_save
    directories = [out / 'off', out / 'on']
    try:
        for directory, selector in zip(directories, ['', ','.join(SLOTS)]):
            os.environ['RTB_NATIVE_ENGINE'] = selector
            result = build_nautilus_cache(DAY, DAY, data_dir=out / 'input', cache_dir=directory,
                                          strategies_dir=str(out), chunk_days=1, warmup_days=0)
            report.setdefault('lanes', []).append({'lane': directory.name, 'ticks': result.total_ticks,
                                                  'complete': result.is_complete,
                                                  'days_cached': result.days_cached,
                                                  'errors': list(result.errors)})
            if not result.is_complete or result.days_cached != 1 or result.total_ticks <= 0:
                raise ValueError(f'{directory.name} build incomplete: {result.errors}')
        report['constructed_slots'] = observed
        if len(observed) != 2 or observed[0] != [] or set(observed[1]) != set(SLOTS):
            raise ValueError('constructed slot mismatch')
        if len(keys) != 2 or keys[0] == keys[1] or keys[0].file_name() == keys[1].file_name():
            raise ValueError('lane keys not distinct')
        for lane, directory, key in zip(report['lanes'], directories, keys):
            cache = CacheStorage(directory).load_strict(key)
            lane['key'] = str(key)
            lane['key_file'] = key.file_name()
            lane['snapshots'] = len(cache.snapshots)
            lane['non_null_entries'] = sum(value is not None for snap in cache.snapshots for value in snap.values.values())
            if cache.key != key or lane['snapshots'] != 288 or lane['non_null_entries'] <= 288:
                raise ValueError(f'{directory.name} invalid cache')
        compare_cache_day(directories[0], keys[0], directories[1], keys[1])
        report['comparison'] = 'strict equality'
    finally:
        engine_runner.build_raw_actors_and_strategy = original_build
        CacheStorage.save = original_save


def main():
    evidence = ROOT / 'results/rust_engine/real_cribado_parity_evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    out = evidence / ('run-' + uuid.uuid4().hex)
    out.mkdir(exist_ok=False)
    report = {'status': 'error', 'revision': subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'input_scope': 'run immutability only; no origin claim'}
    try:
        with (out / 'execution.log').open('w', encoding='utf-8') as log, redirect_stdout(log), redirect_stderr(log):
            try:
                run(out, report)
                report['status'] = 'pass'
            except Exception as exc:
                report['error'] = f'{type(exc).__name__}: {exc}'
                traceback.print_exc()
    finally:
        # Do not retry denied reads: only perform the post-computation digest when
        # the initial complete input set was read successfully.
        if 'input_sha256_before' in report:
            try:
                report['input_sha256_after'] = hashes()
                report['inputs_unchanged'] = report['input_sha256_before'] == report['input_sha256_after']
                if not report['inputs_unchanged']:
                    report['status'] = 'error'
                    report['error'] = 'input digest changed during run'
            except Exception as exc:
                report['status'] = 'error'
                report['post_hash_error'] = f'{type(exc).__name__}: {exc}'
        (out / 'report.json').write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(out), **report}, indent=2, sort_keys=True, default=str))
    return 0 if report['status'] == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
