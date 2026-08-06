"""Streaming contract for ``CacheStorage.load_range_strict``.

Materializing a whole requested range at once peaked at ~3.4 GB for a 176-day
cache (``[self.load_strict(k) for k in keys]``), which turned a long screening
range into a ``MemoryError`` — and made it non-deterministic under memory
pressure, since whether it survived depended on what else was running. Both
evaluator call sites already consumed the days in a single sequential pass, so
nothing needed the full list.

These tests pin the parts of the fix that can silently regress:

* days are produced ONE AT A TIME (a future refactor back to a list comprehension
  fails here);
* the coverage preflight still runs EAGERLY for everything decidable from the raw
  stored payload — presence, key staleness, ``schema_version``, ``source``,
  snapshot-payload structure — so those errors surface at call time rather than
  mid-evaluation;
* days are yielded in CHRONOLOGICAL order no matter what order the keys arrive in
  (cross-day strategy state makes any other order silently wrong); and
* the two gates that are DELIBERATELY deferred (snapshot count/order and
  dead-day aliveness, both of which need the rebuilt ``DayCache``) stay
  fail-closed. That deferral is a real trade — a bad day late in a long range
  aborts only after the earlier days were evaluated — and it is pinned here so it
  reads as a decision rather than an oversight.
"""
from __future__ import annotations

import gzip
import pickle
from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    CACHE_SCHEMA_VERSION,
    CacheDeadDayError,
    CacheInvalidSnapshotError,
    CacheKey,
    CacheMissError,
    CacheStaleError,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
)

DATES = ["2026-03-10", "2026-03-11", "2026-03-12"]


def _key(date: str, *, code_hash: str = "code123") -> CacheKey:
    return CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash=code_hash,
        actor_plan_hash="plan123",
        execution_mode="compat_fixed_slippage",
    )


def _day_cache(key: CacheKey) -> DayCache:
    snapshots = [
        RegistrySnapshot(
            timestamp_ms=1710028800000 + idx * 300_000,
            values={"ohlcv_close": 70_000.0 + idx},
            metadata={"boundary": "5m_bar_close", "day": key.date},
        )
        for idx in range(2)
    ]
    return DayCache(
        key=key,
        snapshots=snapshots,
        total_ticks=100,
        metadata={
            "builder": "test",
            "mode": "precise",
            "snapshot_boundary": "5m_bar_close",
            "actor_plan": {"actors": ["GeneralActor"]},
            "warmup_days": 14,
            "chunk_days": 1,
        },
    )


def _storage_with_days(tmp_path, dates=DATES) -> CacheStorage:
    storage = CacheStorage(tmp_path)
    for date in dates:
        storage.save(_day_cache(_key(date)))
    return storage


def _count_loads(monkeypatch) -> list[str]:
    """Record every ``load_strict`` call, preserving the real behavior."""
    loaded: list[str] = []
    original = CacheStorage.load_strict

    def _spy(self, key):  # noqa: ANN001, ANN202
        loaded.append(key.date)
        return original(self, key)

    monkeypatch.setattr(CacheStorage, "load_strict", _spy)
    return loaded


def test_load_range_strict_loads_one_day_per_step(tmp_path, monkeypatch):
    """Each day is read only when the consumer asks for it."""
    storage = _storage_with_days(tmp_path)
    loaded = _count_loads(monkeypatch)

    stream = storage.load_range_strict([_key(date) for date in DATES])

    # Nothing loaded yet: the call itself must not decode any day.
    assert loaded == []

    first = next(iter(stream))
    assert first.key.date == DATES[0]
    assert loaded == [DATES[0]], "a second day was decoded before it was needed"


def test_load_range_strict_yields_every_day_in_key_order(tmp_path):
    """Full consumption is equivalent to the old eager list."""
    storage = _storage_with_days(tmp_path)

    days = list(storage.load_range_strict([_key(date) for date in DATES]))

    assert [day.key.date for day in days] == DATES
    assert all(len(day.snapshots) == 2 for day in days)
    # Provenance the evaluators read at the end of a run survives streaming.
    assert {day.metadata["warmup_days"] for day in days} == {14}


def test_load_range_strict_preflights_missing_day_before_loading_any(tmp_path, monkeypatch):
    """A missing day fails at CALL time, not on first ``next()``."""
    storage = _storage_with_days(tmp_path, dates=DATES[:2])
    loaded = _count_loads(monkeypatch)

    with pytest.raises(CacheMissError) as excinfo:
        storage.load_range_strict([_key(date) for date in DATES])

    assert DATES[2] in str(excinfo.value)
    assert loaded == [], "days were decoded before the coverage preflight failed"


def test_load_range_strict_preflights_stale_day_before_loading_any(tmp_path, monkeypatch):
    """Same eager contract for staleness, not just absence."""
    storage = _storage_with_days(tmp_path)
    loaded = _count_loads(monkeypatch)

    # Same dates, different code_hash — every day on disk is now stale.
    with pytest.raises(CacheStaleError) as excinfo:
        storage.load_range_strict([_key(date, code_hash="other_hash") for date in DATES])

    assert "stale" in str(excinfo.value).lower()
    assert loaded == []


def _rewrite_payload(storage: CacheStorage, key: CacheKey, **overrides) -> None:
    """Mutate a stored artifact's raw payload in place."""
    path = storage._path_for(key)
    with gzip.open(path, "rb") as fh:
        data = pickle.load(fh)
    data.update(overrides)
    with gzip.open(path, "wb") as fh:
        pickle.dump(data, fh)


@pytest.mark.parametrize(
    "overrides",
    [
        {"schema_version": CACHE_SCHEMA_VERSION + 1},
        {"source": "legacy_indicator_cache"},
    ],
    ids=["schema_version", "source"],
)
def test_preflight_rejects_schema_and_source_drift_before_loading_any(
    tmp_path, monkeypatch, overrides
):
    """Schema/source staleness is decidable from the raw payload — stays eager.

    These two used to be caught by the eager list build. Streaming would have
    silently demoted them to mid-evaluation failures if the preflight had only
    kept the presence + key checks.
    """
    storage = _storage_with_days(tmp_path)
    _rewrite_payload(storage, _key(DATES[2]), **overrides)
    loaded = _count_loads(monkeypatch)

    with pytest.raises(CacheStaleError) as excinfo:
        storage.load_range_strict([_key(date) for date in DATES])

    assert DATES[2] in str(excinfo.value)
    assert loaded == []


def test_preflight_rejects_malformed_snapshot_payload_before_loading_any(tmp_path, monkeypatch):
    """A structurally broken payload is a named contract error, raised eagerly."""
    storage = _storage_with_days(tmp_path)
    # Snapshot rows must be 3-tuples; a bare int is not unpackable.
    _rewrite_payload(storage, _key(DATES[1]), snapshots=[42])
    loaded = _count_loads(monkeypatch)

    with pytest.raises(CacheInvalidSnapshotError):
        storage.load_range_strict([_key(date) for date in DATES])

    assert loaded == []


def test_days_are_yielded_chronologically_regardless_of_key_order(tmp_path):
    """Cross-day strategy state makes any non-chronological order silently wrong.

    The eager version was re-sorted by its consumers; the guarantee now lives in
    the library so a future caller cannot lose it by forgetting to sort.
    """
    storage = _storage_with_days(tmp_path)
    shuffled = [_key(DATES[2]), _key(DATES[0]), _key(DATES[1])]

    days = list(storage.load_range_strict(shuffled))

    assert [day.key.date for day in days] == DATES


def test_dead_day_is_deferred_to_the_stream_but_stays_fail_closed(tmp_path):
    """Documents the ONE honest regression of streaming: fail-closed, not fail-fast.

    ``is_dead_day`` needs the rebuilt DayCache, so hoisting it into the preflight
    would decode every day twice on the screening hot path. The trade accepted
    instead: a dead day is caught when the stream reaches it. What must NEVER
    regress is that it is still caught — the run raises rather than silently
    screening on a day whose every published value is empty.
    """
    storage = _storage_with_days(tmp_path)
    # Bars closed, but every published value is empty => dead, not a data gap.
    _rewrite_payload(
        storage,
        _key(DATES[2]),
        snapshots=[(1710028800000, {}, {}), (1710029100000, {}, {})],
    )

    stream = storage.load_range_strict([_key(date) for date in DATES])

    # The earlier days stream out fine — that is exactly the deferral.
    assert next(stream).key.date == DATES[0]
    assert next(stream).key.date == DATES[1]
    # ...and the bad day still hard-fails instead of being screened on.
    with pytest.raises(CacheDeadDayError) as excinfo:
        next(stream)
    assert DATES[2] in str(excinfo.value)


# ── warmup provenance survives streaming (end-to-end through the evaluator) ──


def test_warmup_provenance_survives_streaming_end_to_end(tmp_path):
    """The under-seeding disclosure must survive the day objects being released.

    Streaming means the evaluator no longer holds the DayCache list it used to
    hand to ``_warmup_days_seen``/``_warmup_degraded_dates`` at the end of a run;
    it keeps a lightweight per-day carrier instead. If that carrier ever stopped
    forwarding the real metadata, the operator-facing warmup disclosure would go
    quietly wrong — a plausible-looking report, not a crash. So assert it through
    the REAL evaluator, not against hand-made fakes.

    Mixed values on purpose: one day built with the standard 14-day warmup, one
    under-warmed at 5, one flagged ``warmup_degraded``.
    """
    from backend_nautilus.backtest.cache import resolve_nautilus_cache_context
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        evaluate_from_nautilus_cache,
    )

    strategies_dir = str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies")
    context = resolve_nautilus_cache_context(
        symbol="btcusdt", execution_mode="compat_fixed_slippage"
    )
    storage = CacheStorage(tmp_path)
    warmups = {DATES[0]: 14, DATES[1]: 5, DATES[2]: 14}
    for date in DATES:
        key = CacheKey(
            date=date,
            symbol="BTCUSDT",
            code_hash=context.code_hash,
            actor_plan_hash=context.actor_plan_hash,
            execution_mode=context.execution_mode,
            engine_order_hash=context.engine_order_hash,
        )
        day = _day_cache(key)
        day.metadata["warmup_days"] = warmups[date]
        if date == DATES[2]:
            day.metadata["warmup_degraded"] = True
        storage.save(day)

    _trades, metrics, _strategy = evaluate_from_nautilus_cache(
        strategy_name="05152026_diagnostic_vwap_tap_fidelity",
        date_from=DATES[0],
        date_to=DATES[2],
        strategies_dir=strategies_dir,
        cache_dir=tmp_path,
        execution_mode="compat_fixed_slippage",
    )

    stats = metrics["cache_stats"]
    assert stats["validated_dates"] == DATES
    # Mixed warmup is the whole point: [5, 14] exposes the under-warmed day
    # blended into the range instead of hiding it behind the majority value.
    assert stats["warmup_days"] == [5, 14]
    assert stats["warmup_degraded_dates"] == [DATES[2]]
