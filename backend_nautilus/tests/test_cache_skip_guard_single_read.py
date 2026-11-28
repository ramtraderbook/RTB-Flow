import importlib.util
import subprocess
import sys

import numpy as np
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
    assert spy.call_count == (0 if case == 'absent' else 1)


def test_missing_private_method_propagates():
    class Storage:
        def exists(self, key): return True
        def _read_path_for(self, key): return 'path'
    with pytest.raises(AttributeError):
        day_cached_with_matching_warmup(Storage(), None, expected_warmup_days=0, expected_chunk_start_day='day')


def test_build_failure_warns(tmp_path, caplog):
    storage = CacheStorage(tmp_path)
    key = CacheKey('2026-03-10', 'BTCUSDT', 'deadbeef00000000', 'cafebabe00000000', 'compat_fixed_slippage', engine_order_hash='feedface00000000')
    storage.save(DayCache(key=key, snapshots=[RegistrySnapshot(1, {'x': 1.0}, {})], total_ticks=1, metadata={'warmup_days': 60, 'chunk_start_day': key.date}))
    path = storage._path_for(key)
    with gzip.open(path, 'rb') as f: data = pickle.load(f)
    data['total_ticks'] = 'abc'
    with gzip.open(path, 'wb') as f: pickle.dump(data, f)
    assert not day_cached_with_matching_warmup(storage, key, expected_warmup_days=60, expected_chunk_start_day=key.date)
    assert f'Corrupt nautilus_native cache payload ignored on load: path={path} date={key.date} exception=' in caplog.text


@pytest.mark.parametrize('case', ['absent', 'corrupt', 'malformed', 'warmup', 'chunk', 'key', 'dead', 'empty', 'valid', 'alias', 'bad_hash', 'hash_disagreement', 'actor', 'engine', 'missing_metadata', 'bad_metadata', 'arity', 'nongzip', 'array_hash'])
def test_differential(tmp_path, case):
    source = subprocess.check_output(['git', 'show', '520d3473:backend_nautilus/backtest/cache.py'])
    module_path = tmp_path / 'original_cache.py'
    module_path.write_bytes(source)
    spec = importlib.util.spec_from_file_location('backend_nautilus.backtest._original_cache_test', module_path)
    original_module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = original_module
    spec.loader.exec_module(original_module)
    storage = CacheStorage(tmp_path)
    old_storage = original_module.CacheStorage(tmp_path)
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
            if case == 'malformed': data['snapshots'] = ['bad']
            if case == 'arity': data['snapshots'] = [(1, {})]
            if case == 'warmup': data['metadata']['warmup_days'] = 1
            if case == 'chunk': data['metadata']['chunk_start_day'] = 'other'
            if case == 'key': data['key']['date'] = '2026-03-11'
            if case == 'bad_hash': data['key']['code_hash'] = None
            if case == 'array_hash': data['key']['code_hash'] = np.array(['bad', 'hash'])
            if case == 'hash_disagreement': data['key']['code_hash'] = '671fa38ee0a9f268'
            if case == 'actor': data['key']['actor_plan_hash'] = 'different'
            if case == 'engine': data['key']['engine_order_hash'] = 'different'
            if case == 'missing_metadata': data.pop('metadata')
            if case == 'bad_metadata': data['metadata'] = 42
            with gzip.open(path, 'wb') as f:
                pickle.dump(data, f)
    def outcome(fn):
        try:
            value = fn()
            return ('return', value if isinstance(value, (bool, type(None), dict)) else 'loaded')
        except Exception as exc:
            return ('exception', type(exc))
    kwargs = dict(expected_warmup_days=60, expected_chunk_start_day=key.date)
    assert outcome(lambda: original_module.day_cached_with_matching_warmup(old_storage, key, **kwargs)) == outcome(lambda: day_cached_with_matching_warmup(storage, key, **kwargs))
    assert outcome(lambda: old_storage.load_metadata_only(key)) == outcome(lambda: storage.load_metadata_only(key))
    old_load = outcome(lambda: old_storage.load(key))
    new_load = outcome(lambda: storage.load(key))
    if case == 'array_hash':
        # The original load raises on this malformed hash; a cache miss safely rebuilds it.
        assert old_load == ('exception', ValueError)
        assert new_load == ('return', None)
    else:
        assert old_load == new_load
