import gzip
import pickle
from unittest.mock import patch
from dataclasses import replace

import pytest

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot, day_cached_with_matching_warmup, is_dead_day


@pytest.mark.parametrize('case,expected', [
    ('absent', False), ('corrupt', False), ('malformed', False),
    ('warmup', False), ('chunk', False), ('key', False),
    ('dead', False), ('empty', True), ('valid', True),
])
def test_single_read(tmp_path, case, expected):
    storage = CacheStorage(tmp_path)
    key = CacheKey('2026-03-10', 'BTCUSDT', 'deadbeef00000000', 'cafebabe00000000', 'compat_fixed_slippage', engine_order_hash='feedface00000000')
    metadata = {'warmup_days': 60, 'chunk_start_day': '2026-03-10'}
    snapshots = [] if case == 'empty' else [RegistrySnapshot(1, {} if case == 'dead' else {'x': 1.0}, {})]
    if case != 'absent':
        storage.save(DayCache(key=key, snapshots=snapshots, total_ticks=1, metadata=metadata))
        path = storage._path_for(key)
        if case == 'corrupt':
            path.write_bytes(b'\x1f\x8b')
        elif case in ('malformed', 'warmup', 'chunk', 'key'):
            with gzip.open(path, 'rb') as f:
                data = pickle.load(f)
            if case == 'malformed': data['snapshots'] = ['bad']
            if case == 'warmup': data['metadata']['warmup_days'] = 1
            if case == 'chunk': data['metadata']['chunk_start_day'] = 'other'
            if case == 'key': data['key']['date'] = '2026-03-11'
            with gzip.open(path, 'wb') as f:
                pickle.dump(data, f)
    with patch.object(storage, '_read_raw', wraps=storage._read_raw) as spy:
        result = day_cached_with_matching_warmup(storage, key, expected_warmup_days=60, expected_chunk_start_day='2026-03-10')
    assert result is expected
    assert spy.call_count <= 1


def original(storage, key, *, expected_warmup_days, expected_chunk_start_day):
    if not storage.exists(key) or storage._is_corrupt(storage._read_path_for(key)):
        return False
    metadata = storage.load_metadata_only(key)
    if metadata is None:
        return False
    if metadata.get('warmup_days') != expected_warmup_days:
        return False
    if metadata.get('chunk_start_day') != expected_chunk_start_day:
        return False
    day_cache = storage.load(key)
    if day_cache is None:
        return False
    if is_dead_day(day_cache.snapshots):
        return False
    return True


@pytest.mark.parametrize('case', ['absent', 'corrupt', 'malformed', 'warmup', 'chunk', 'key', 'dead', 'empty', 'valid', 'alias', 'bad_hash', 'hash_disagreement', 'actor', 'engine', 'missing_metadata', 'bad_metadata', 'arity', 'nongzip'])
def test_differential(tmp_path, case):
    storage = CacheStorage(tmp_path)
    key = CacheKey('2026-03-10', 'BTCUSDT', 'ed244264f188eb38', 'cafebabe00000000', 'compat_fixed_slippage', engine_order_hash='feedface00000000')
    saved_key = replace(key, code_hash='671fa38ee0a9f268') if case == 'alias' else key
    snapshots = [] if case == 'empty' else [RegistrySnapshot(1, {} if case == 'dead' else {'x': 1.0}, {})]
    if case != 'absent':
        storage.save(DayCache(key=saved_key, snapshots=snapshots, total_ticks=1, metadata={'warmup_days': 60, 'chunk_start_day': key.date}))
        path = storage._path_for(saved_key)
        if case in ('corrupt', 'nongzip'):
            path.write_bytes(b'\x1f\x8b' if case == 'corrupt' else b'not gzip')
        else:
            with gzip.open(path, 'rb') as f:
                data = pickle.load(f)
            if case in ('malformed', 'arity'): data['snapshots'] = [(1, {})]
            if case == 'warmup': data['metadata']['warmup_days'] = 1
            if case == 'chunk': data['metadata']['chunk_start_day'] = 'other'
            if case == 'key': data['key']['date'] = '2026-03-11'
            if case == 'bad_hash': data['key']['code_hash'] = None
            if case == 'hash_disagreement': data['key']['code_hash'] = '671fa38ee0a9f268'
            if case == 'actor': data['key']['actor_plan_hash'] = 'different'
            if case == 'engine': data['key']['engine_order_hash'] = 'different'
            if case == 'missing_metadata': data.pop('metadata')
            if case == 'bad_metadata': data['metadata'] = 42
            with gzip.open(path, 'wb') as f:
                pickle.dump(data, f)
    def outcome(fn):
        try:
            return ('return', fn(storage, key, expected_warmup_days=60, expected_chunk_start_day=key.date))
        except Exception as exc:
            return ('exception', type(exc))
    assert outcome(original) == outcome(day_cached_with_matching_warmup)
