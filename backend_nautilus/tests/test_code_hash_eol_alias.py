"""EOL-neutral cache identity and bounded legacy compatibility."""
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from backend_nautilus.backtest import cache
from backend_nautilus.tests.test_code_hash_coverage import _copy_hashed_inputs_to

PIN = "ed244264f188eb38"
LEGACY = "671fa38ee0a9f268"


def write_legacy(store, key, metadata=None):
    store._atomic_write(store._path_for(key), {
        'schema_version': cache.CACHE_SCHEMA_VERSION,
        'source': cache.CACHE_SOURCE_NAUTILUS_NATIVE,
        'key': asdict(key), 'metadata': metadata or {}, 'snapshots': [],
        'total_ticks': 0, 'timeframes': [],
    })


def test_malformed_hash_is_a_miss(tmp_path):
    store = cache.CacheStorage(tmp_path)
    ctx = cache.resolve_nautilus_cache_context(code_hash=PIN)
    key = cache.CacheKey.from_context(ctx, date="2026-01-01")
    store.save_empty(key)
    path = tmp_path / key.file_name()
    raw = store._read_raw(path)
    raw["key"]["code_hash"] = []
    store._atomic_write(path, raw)
    assert store.load(key) is None


def test_malformed_marker_is_invalid():
    from scripts.build_cache_range_driver import _marker_is_valid
    ctx = cache.resolve_nautilus_cache_context(code_hash=PIN)
    assert not _marker_is_valid({"code_hash": [], "actor_plan_hash": ctx.actor_plan_hash, "engine_order_hash": ctx.engine_order_hash}, ctx)


def test_malformed_hash_strict_and_integrity(tmp_path):
    store = cache.CacheStorage(tmp_path)
    key = cache.CacheKey.from_context(cache.resolve_nautilus_cache_context(code_hash=PIN), date="2026-01-01")
    store.save_empty(key)
    path = tmp_path / key.file_name()
    raw = store._read_raw(path)
    raw['key']['code_hash'] = []
    store._atomic_write(path, raw)
    with pytest.raises(cache.CacheStaleError):
        store.load_strict(key)
    assert store.check_integrity(PIN) == ([], [key.date], [])
    assert cache.accepted_code_hashes([]) == set()


def test_integrity_rejects_mixed_filename_and_payload(tmp_path):
    store = cache.CacheStorage(tmp_path)
    key = cache.CacheKey.from_context(cache.resolve_nautilus_cache_context(code_hash=PIN), date="2026-01-01")
    store.save_empty(key)
    path = tmp_path / key.file_name()
    raw = store._read_raw(path)
    raw['key']['code_hash'] = LEGACY
    store._atomic_write(path, raw)
    assert store.check_integrity(PIN) == ([], [key.date], [])


def test_writers_do_not_write_legacy_after_hash_change(tmp_path, monkeypatch):
    from backend_nautilus.backtest import nautilus_cache
    monkeypatch.setattr(cache, '_compute_hash_for_backend_nautilus', lambda *args: 'changed')
    monkeypatch.setattr(nautilus_cache, '_code_hash', lambda: 'changed')
    key = cache.CacheKey.from_context(cache.resolve_nautilus_cache_context(code_hash=LEGACY), date='2026-01-01')
    storage = cache.CacheStorage(tmp_path)
    storage.save_empty(key)
    assert storage._read_raw(tmp_path / key.file_name())['key']['code_hash'] == LEGACY
    assert storage.load(replace(key, code_hash='changed')) is None
    facade = nautilus_cache.NautilusCacheStorage(tmp_path)
    with pytest.raises(ValueError):
        facade.save(nautilus_cache.NautilusDayCache(date='2026-01-02', snapshots=[], code_hash=LEGACY))
    facade.save(nautilus_cache.NautilusDayCache(date='2026-01-02', snapshots=[]))
    assert facade.load('2026-01-02').code_hash == 'changed'


def test_indicator_hash_is_independent_of_line_endings(tmp_path):
    lf, crlf = tmp_path / "lf", tmp_path / "crlf"
    lf.mkdir(); crlf.mkdir()
    (lf / "actor.py").write_bytes(b"a = 1\nb = 2\n")
    (crlf / "actor.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    assert cache._code_hash([lf]) == cache._code_hash([crlf])


def test_full_hash_normalizes_all_inputs_and_invalidates_mutations(tmp_path):
    root = Path(__file__).resolve().parents[2]
    lf, crlf = tmp_path / "lf", tmp_path / "crlf"
    _copy_hashed_inputs_to(lf, root)
    _copy_hashed_inputs_to(crlf, root)
    for path in lf.rglob("*.py"):
        path.write_bytes(path.read_bytes().replace(b"\r", b""))
    for path in crlf.rglob("*.py"):
        path.write_bytes(path.read_bytes().replace(b"\r", b"").replace(b"\n", b"\r\n"))
    # The identity is EOL-neutral for whatever tree is checked out; it equals PIN
    # only while the hashed surface is the pinned tree, so compare against the
    # live tree instead of the constant (a legitimate hashed-surface change must
    # not break this test).
    live = cache._compute_hash_for_backend_nautilus(root)
    assert cache._compute_hash_for_backend_nautilus(lf) == live
    assert cache._compute_hash_for_backend_nautilus(crlf) == live
    path = crlf / cache._HASHED_SPECIFIC_FILES[0]
    path.write_bytes(path.read_bytes() + b"\n# changed\n")
    mutated = cache._compute_hash_for_backend_nautilus(crlf)
    assert mutated != live
    assert mutated != PIN
    assert cache.accepted_code_hashes(mutated) == {mutated}


def test_lone_carriage_return_changes_indicator_hash(tmp_path):
    root = tmp_path / 'tree'
    root.mkdir()
    source = root / 'actor.py'
    source.write_bytes(b'key = """ab"""\n')
    original = cache._code_hash([root])
    source.write_bytes(b'key = """ab"""\r\n')
    assert cache._code_hash([root]) == original
    source.write_bytes(b'key = """a\rb"""\n')
    assert cache._code_hash([root]) != original


def test_alias_readers_and_writer(tmp_path):
    assert cache.accepted_code_hashes(PIN) == {PIN, LEGACY}
    assert cache.accepted_code_hashes("other") == {"other"}
    storage = cache.CacheStorage(tmp_path)
    context = cache.resolve_nautilus_cache_context(code_hash=PIN)
    key = cache.CacheKey.from_context(context, date="2026-01-01")
    old = replace(key, code_hash=LEGACY)
    write_legacy(storage, old, {"warmup_days": 0, "chunk_start_day": "2026-01-01"})
    assert storage.exists(key)
    assert storage.load(key).key == old
    assert storage.load_strict(key).key == old
    assert list(storage.load_range_strict([key]))[0].key == old
    assert storage.load_metadata_only(key)["warmup_days"] == 0
    assert storage.check_integrity(PIN)[0] == [key.date]
    assert cache.day_cached_with_matching_warmup(storage, key, expected_warmup_days=0, expected_chunk_start_day=key.date)
    assert storage.load(replace(key, code_hash="changed")) is None
    storage.save(cache.DayCache(key, []))
    assert PIN in key.file_name()
    assert storage._read_raw(tmp_path / key.file_name())["key"]["code_hash"] == PIN


def test_canonical_filename_with_legacy_payload_is_stale(tmp_path):
    storage = cache.CacheStorage(tmp_path)
    key = cache.CacheKey.from_context(cache.resolve_nautilus_cache_context(code_hash=PIN), date="2026-01-01")
    legacy = replace(key, code_hash=LEGACY)
    write_legacy(storage, legacy)
    (tmp_path / key.file_name()).write_bytes((tmp_path / legacy.file_name()).read_bytes())
    assert storage.load(key) is None
    with pytest.raises(cache.CacheStaleError):
        storage.load_strict(key)


def test_legacy_coverage_and_facade_rewrite(tmp_path, monkeypatch):
    from backend_nautilus.backtest import nautilus_cache
    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage
    # Simulate the pinned tree on both hash entry points (the facade resolves
    # its own code hash), so the alias path is tested independently of the
    # checked-out hashed surface.
    monkeypatch.setattr(cache, "_compute_hash_for_backend_nautilus", lambda *args: PIN)
    monkeypatch.setattr(nautilus_cache, "_code_hash", lambda: PIN)
    context = cache.resolve_nautilus_cache_context()
    key = cache.CacheKey.from_context(context, date="2026-01-01")
    storage = cache.CacheStorage(tmp_path)
    write_legacy(storage, replace(key, code_hash=LEGACY))
    assert not cache.check_nautilus_cache_coverage(key.date, key.date, cache_dir=tmp_path).uncovered_dates
    facade = NautilusCacheStorage(tmp_path)
    loaded = facade.load(key.date)
    assert loaded.code_hash == LEGACY
    with pytest.raises(ValueError):
        facade.save(loaded)
    assert not (tmp_path / key.file_name()).exists()
    monkeypatch.setattr(cache, "_compute_hash_for_backend_nautilus", lambda *args: "changed")
    monkeypatch.setattr(nautilus_cache, "_code_hash", lambda: "changed")
    assert cache.check_nautilus_cache_coverage(key.date, key.date, cache_dir=tmp_path).uncovered_dates == [key.date]


def test_status_and_marker_accept_only_pinned_alias(tmp_path, monkeypatch):
    from backend.api import cache_routes
    from scripts.build_cache_range_driver import _marker_is_valid
    context = cache.resolve_nautilus_cache_context(code_hash=PIN)
    key = cache.CacheKey.from_context(context, date="2026-01-01")
    (tmp_path / replace(key, code_hash=LEGACY).file_name()).touch()
    monkeypatch.setattr(cache, "resolve_nautilus_cache_context", lambda **kwargs: context)
    _, valid, stale = cache_routes._classify_nautilus_cache(tmp_path, "btcusdt")
    assert valid == {key.date} and not stale
    import asyncio
    monkeypatch.setenv("NAUTILUS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(cache_routes, "_data_days_for", lambda symbol: set())
    response = asyncio.run(cache_routes.nautilus_cache_status(symbol="btcusdt", date_from=key.date, date_to=key.date))
    assert response["cached_days_list"] == [key.date]
    marker = {"code_hash": LEGACY, "actor_plan_hash": context.actor_plan_hash, "engine_order_hash": context.engine_order_hash}
    assert _marker_is_valid(marker, context)
    changed = replace(context, code_hash="changed")
    monkeypatch.setattr(cache, "resolve_nautilus_cache_context", lambda **kwargs: changed)
    _, valid, stale = cache_routes._classify_nautilus_cache(tmp_path, "btcusdt")
    assert not valid and stale == {key.date}
    response = asyncio.run(cache_routes.nautilus_cache_status(symbol="btcusdt", date_from=key.date, date_to=key.date))
    assert response["cached_days_list"] == []
    assert response["code_hash_warning"]
    assert not _marker_is_valid(marker, changed)
