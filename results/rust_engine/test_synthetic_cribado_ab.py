"""Synthetic full-day cache-builder OFF/ON identity (not real-day evidence)."""
from datetime import datetime, timezone

import pandas as pd
import pytest

from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
from backend_nautilus.backtest.cache import CacheStorage
from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from results.rust_engine.measure_engine_ab import SLOTS, compare_cache_day


def test_full_synthetic_day_cache_builder_off_vs_27_on(tmp_path, monkeypatch):
    day = '2026-03-10'
    start = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000)
    # One trade in every bar; both endpoints ensure the full day is represented.
    offsets = [i * 300_000 + 1 for i in range(288)] + [86_399_999]
    n = len(offsets)
    ids = list(range(n))
    frame = pd.DataFrame({'agg_trade_id': ids, 'first_trade_id': ids, 'last_trade_id': ids,
                          'timestamp': [start + x for x in offsets],
                          'price': [100_000.0 + (i % 17) for i in ids],
                          'quantity': [0.01 + (i % 5) * 0.001 for i in ids],
                          'is_buyer_maker': [bool(i % 2) for i in ids]})
    data = tmp_path / 'input'
    folder = data / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True)
    frame.to_parquet(folder / f'{day}.parquet', index=False)
    assert set(SLOTS) == set(SUPPORTED_NATIVE_SLOTS) and len(SLOTS) == 27

    from backend_nautilus.backtest import engine_runner
    original_build = engine_runner.build_raw_actors_and_strategy
    original_save = CacheStorage.save
    keys, observed = [], []

    def capture_build(*args, **kwargs):
        actors, strategy = original_build(*args, **kwargs)
        observed.append({a._native_slot for a in actors if isinstance(a, NativeEngineActor)})
        return actors, strategy

    def capture_save(self, cache):
        keys.append(cache.key)
        return original_save(self, cache)

    monkeypatch.setattr(engine_runner, 'build_raw_actors_and_strategy', capture_build)
    monkeypatch.setattr(CacheStorage, 'save', capture_save)
    directories = [tmp_path / 'off', tmp_path / 'on']
    for directory, selector in zip(directories, ['', ','.join(SLOTS)]):
        monkeypatch.setenv('RTB_NATIVE_ENGINE', selector)
        report = build_nautilus_cache(day, day, data_dir=data, cache_dir=directory,
                                      strategies_dir=str(tmp_path), chunk_days=1, warmup_days=0)
        assert report.is_complete and report.days_cached == 1 and report.total_ticks == n, report.errors
    assert observed == [set(), set(SLOTS)]
    assert len(keys) == 2
    for directory, key in zip(directories, keys):
        cache = CacheStorage(directory).load_strict(key)
        assert cache.key == key and len(cache.snapshots) == 288
        populated = sum(value is not None for snap in cache.snapshots for value in snap.values.values())
        assert populated > 288
        print(f'{directory.name}: snapshots={len(cache.snapshots)} populated_entries={populated}')
    compare_cache_day(directories[0], keys[0], directories[1], keys[1])

    # Mutate a genuine builder artifact, not a separately fabricated fixture.
    altered = CacheStorage(directories[1]).load_strict(keys[1])
    altered.snapshots[100].values['ohlcv_5m_close'] += 1.0
    original_save(CacheStorage(directories[1]), altered)
    with pytest.raises(ValueError, match='cache snapshot mismatch'):
        compare_cache_day(directories[0], keys[0], directories[1], keys[1])
