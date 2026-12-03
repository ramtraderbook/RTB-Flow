import nautilus_trader
import pytest
from backend_nautilus.backtest import cache
from scripts.build_cache_nautilus import _chunk_fully_cached_with_matching_warmup


def test_other_engine_cache_cannot_be_read_or_skipped(tmp_path, monkeypatch):
    day = '2026-08-01'
    current = cache.resolve_nautilus_cache_context()
    monkeypatch.setattr(nautilus_trader, '__version__', '99.0.0')
    old = cache.CacheKey.from_context(cache.resolve_nautilus_cache_context(), date=day)
    stock = cache.CacheKey.from_context(current, date=day)
    storage = cache.CacheStorage(tmp_path)
    storage.save(cache.DayCache(old, [cache.RegistrySnapshot(1, {'x': 1.0})],
                                metadata={'warmup_days': 0, 'chunk_start_day': day}))
    artifact = tmp_path / old.file_name()
    before = artifact.read_bytes()
    args = dict(expected_warmup_days=0, expected_chunk_start_day=day)
    assert _chunk_fully_cached_with_matching_warmup(storage, [old], **args)
    assert not _chunk_fully_cached_with_matching_warmup(storage, [stock], **args)
    with pytest.raises(cache.CacheStaleError, match=day):
        list(storage.load_range_strict([stock]))
    assert artifact.read_bytes() == before
