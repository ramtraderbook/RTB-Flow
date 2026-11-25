"""Synthetic PR2 skip-guard benchmark; scratch is isolated and cleaned up."""
import argparse
import sys
import json
import statistics
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot, day_cached_with_matching_warmup, is_dead_day


def old(storage, key, start):
    if not storage.exists(key) or storage._is_corrupt(storage._read_path_for(key)):
        return False
    meta = storage.load_metadata_only(key)
    if meta is None or meta.get('warmup_days') != 60 or meta.get('chunk_start_day') != start:
        return False
    day = storage.load(key)
    return day is not None and not is_dead_day(day.snapshots)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=Path('results/cache_builder_perf/pr2/benchmark.json'))
    args = parser.parse_args()
    results = {}
    with tempfile.TemporaryDirectory(prefix='rtb_pr2_') as tmp:
        storage = CacheStorage(Path(tmp))
        keys = []
        start = '2026-01-01'
        values = {f'key_{i}': float(i) for i in range(750)}
        for i in range(30):
            key = CacheKey(str(date(2026, 1, 1) + timedelta(days=i)), 'BTCUSDT', 'deadbeef00000000', 'cafebabe00000000', 'compat_fixed_slippage', engine_order_hash='feedface00000000')
            snapshots = [RegistrySnapshot(j * 300000, dict(values), {}) for j in range(288)]
            storage.save(DayCache(key=key, snapshots=snapshots, total_ticks=288, metadata={'warmup_days': 60, 'chunk_start_day': start}))
            keys.append(key)
        for name in ('old', 'new'):
            times, counts = [], []
            for _ in range(5):
                with patch.object(storage, '_read_raw', wraps=storage._read_raw) as spy:
                    t = time.perf_counter()
                    for key in keys:
                        result = old(storage, key, start) if name == 'old' else day_cached_with_matching_warmup(storage, key, expected_warmup_days=60, expected_chunk_start_day=start)
                        if not result:
                            raise RuntimeError(f'{name} rejected {key.date}')
                    times.append(time.perf_counter() - t)
                    counts.append(spy.call_count)
            results[name] = {'median_seconds': statistics.median(times), 'min_seconds': min(times), 'max_seconds': max(times), 'read_counts': counts}
    path = args.out
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2) + '\n')
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
