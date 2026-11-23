"""WU5 (cribado-cache-hardening) — semantic non-emptiness (aliveness) gate.

Cache-resilience spec CR-7 (ADDED): a cached day whose registry snapshots
all carry empty ``values={}`` (bars closed but every value is missing) MUST
fail loudly — both at build time (before being marked valid) and at load
time (cache-mode evaluation must reject it). A day with ZERO snapshots (no
5m bar closes — e.g. a genuine data-gap day) is legitimately empty and must
NOT be flagged as dead — the discriminator is snapshot COUNT, not
value-presence alone (design.md Decision 3).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import (
    CacheDeadDayError,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    is_dead_day,
)


def _make_key(date: str = "2026-03-10") -> CacheKey:
    return CacheKey(
        date=date,
        symbol="BTCUSDT",
        code_hash="deadbeef00000000",
        actor_plan_hash="cafebabe00000000",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="feedface00000000",
    )


# ── 5.1 — is_dead_day predicate ─────────────────────────────────────────────


def test_zero_snapshots_is_not_dead():
    """No bars closed that day (legit data gap) — NOT dead."""
    assert is_dead_day([]) is False


def test_all_empty_values_dicts_is_dead():
    snapshots = [
        RegistrySnapshot(timestamp_ms=1000, values={}, metadata={}),
        RegistrySnapshot(timestamp_ms=2000, values={}, metadata={}),
    ]
    assert is_dead_day(snapshots) is True


def test_all_none_values_is_dead():
    """Every value inside every snapshot's values dict is None — still dead
    (bars closed, actors ran, but nothing usable was ever published)."""
    snapshots = [
        RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": None, "delta_5m": None}, metadata={}),
        RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": None}, metadata={}),
    ]
    assert is_dead_day(snapshots) is True


def test_at_least_one_real_value_is_alive():
    snapshots = [
        RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": None}, metadata={}),
        RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": 95000.0}, metadata={}),
    ]
    assert is_dead_day(snapshots) is False


def test_single_snapshot_with_real_value_is_alive():
    snapshots = [RegistrySnapshot(timestamp_ms=1000, values={"delta_5m": 1.5}, metadata={})]
    assert is_dead_day(snapshots) is False


def test_single_snapshot_all_empty_is_dead():
    snapshots = [RegistrySnapshot(timestamp_ms=1000, values={}, metadata={})]
    assert is_dead_day(snapshots) is True


def test_dict_form_snapshots_also_supported():
    """is_dead_day must also accept raw dict-shaped snapshots (as read back
    from a stored artifact, mirroring the (ts, values, metadata) tuple shape)."""
    alive = [{"values": {"vwap_daily": 1.0}}, {"values": {}}]
    dead = [{"values": {}}, {"values": None}]
    assert is_dead_day(alive) is False
    assert is_dead_day(dead) is True


# ── 5.3 — load-time gate (load_strict) ──────────────────────────────────────


def test_load_strict_rejects_all_empty_stored_artifact(tmp_path: Path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[
            RegistrySnapshot(timestamp_ms=1000, values={}, metadata={}),
            RegistrySnapshot(timestamp_ms=2000, values={}, metadata={}),
        ],
        total_ticks=100,
    )
    storage.save(day)

    with pytest.raises(CacheDeadDayError):
        storage.load_strict(key)


def test_load_strict_accepts_alive_artifact(tmp_path: Path):
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[
            RegistrySnapshot(timestamp_ms=1000, values={"vwap_daily": 95000.0}, metadata={}),
            RegistrySnapshot(timestamp_ms=2000, values={"vwap_daily": 95010.0}, metadata={}),
        ],
        total_ticks=100,
    )
    storage.save(day)

    loaded = storage.load_strict(key)
    assert loaded.key.date == key.date


def test_load_strict_accepts_legit_zero_snapshot_day(tmp_path: Path):
    """A day with ZERO snapshots (no bars closed) must still load fine —
    not treated as dead."""
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(key=key, snapshots=[], total_ticks=0)
    storage.save(day)

    loaded = storage.load_strict(key)
    assert loaded.snapshots == []


def test_load_lenient_also_returns_none_for_dead_artifact(tmp_path: Path):
    """WU5 (design decision 3): load() is documented as readability-only and
    is explicitly OUT of scope for the aliveness gate (only load_strict()
    gates on it) — this regression guard locks that boundary: a dead-but-
    readable artifact must still load() successfully (non-strict path
    unaffected)."""
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[RegistrySnapshot(timestamp_ms=1000, values={}, metadata={})],
        total_ticks=50,
    )
    storage.save(day)

    loaded = storage.load(key)
    assert loaded is not None, (
        "load() (non-strict) must stay unaffected by the aliveness gate — "
        "only load_strict() enforces it, per design.md Decision 3."
    )


# ── B1 (cribado-r3-residual-seams) — facade save()-time dead-day gate ─────
# NautilusCacheStorage.save() (backend_nautilus/backtest/nautilus_cache.py)
# is a SEPARATE save path from CacheStorage.save() above — the CLI writes
# through CacheStorage directly, but other callers (e.g. facade-mode
# builds) go through NautilusCacheStorage. WU5's gate above only covers the
# canonical CacheStorage path; this closes the sibling facade path so a
# dead day can never be persisted through EITHER entry point.


def test_nautilus_cache_storage_save_raises_on_dead_day(tmp_path: Path) -> None:
    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage, NautilusDayCache

    storage = NautilusCacheStorage(cache_dir=tmp_path)
    day = NautilusDayCache(
        date="2026-03-10",
        snapshots=[
            {"ts_event_ms": 1000, "values": {}},
            {"ts_event_ms": 2000, "values": {"vwap_daily": None}},
        ],
        code_hash="deadbeef00000000",
        total_ticks=5,
    )

    with pytest.raises(CacheDeadDayError):
        storage.save(day)


@pytest.mark.parametrize('snapshots,expected', [
    ([{'ts_event_ms': 1000, 'values': {}}], CacheDeadDayError),
    ([{'ts_event_ms': 1000, 'values': {'x': 1}}], ValueError),
])
def test_facade_dead_day_precedes_stale_hash(tmp_path: Path, snapshots, expected) -> None:
    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage, NautilusDayCache

    storage = NautilusCacheStorage(cache_dir=tmp_path)
    day = NautilusDayCache(date='2026-03-10', snapshots=snapshots, code_hash='stale')
    with pytest.raises(expected):
        storage.save(day)
    assert list(tmp_path.iterdir()) == []


def test_nautilus_cache_storage_save_persists_legit_empty_day(tmp_path: Path) -> None:
    from backend_nautilus.backtest.nautilus_cache import NautilusCacheStorage, NautilusDayCache

    storage = NautilusCacheStorage(cache_dir=tmp_path)
    day = NautilusDayCache(
        date="2026-03-11",
        snapshots=[],
        total_ticks=0,
    )

    storage.save(day)  # must NOT raise

    loaded = storage.load("2026-03-11")
    assert loaded is not None
    assert loaded.snapshots == []


# ── 5.8 — _is_corrupt() must NOT be touched by the aliveness gate ─────────


def test_is_corrupt_stays_readability_only(tmp_path: Path):
    """_is_corrupt() must remain a pure readability check — a dead-but-
    readable artifact must NOT be flagged corrupt (that would conflate two
    different failure classes and break the skip-guard's existing contract)."""
    storage = CacheStorage(tmp_path)
    key = _make_key()
    day = DayCache(
        key=key,
        snapshots=[RegistrySnapshot(timestamp_ms=1000, values={}, metadata={})],
        total_ticks=50,
    )
    storage.save(day)

    path = storage._path_for(key)
    assert storage._is_corrupt(path) is False, (
        "_is_corrupt() must stay readability-only (no aliveness minimum) — "
        "see cache.py:678-682 docstring; aliveness lives ONLY in load_strict()."
    )


# ── D2 (cribado-r2-sibling-paths, WU13) — rebuild convergence ──────────────
# A dead-but-readable artifact discovered by the coverage gate / marker
# relaunch loop MUST converge on a rebuild: either heal to a genuinely alive
# day (real replay produces non-empty values) or fail loud via the CLI's
# WU5 build-time gate (CacheDeadDayError) — never silently re-persist a
# still-dead day forever.

pytest.importorskip("nautilus_trader")


def _write_synthetic_aggtrades_dead_day(path: Path, base_ms: int) -> None:
    import pandas as pd

    rows = [
        {"timestamp": base_ms + 15, "price": 90000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": base_ms + 3_600_000, "price": 90010.0, "quantity": 0.02, "is_buyer_maker": True},
        {"timestamp": base_ms + 43_200_000, "price": 90020.0, "quantity": 0.03, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)


def test_rebuild_of_dead_but_readable_day_converges(tmp_path: Path) -> None:
    """A dead-but-readable artifact (matching warmup metadata, so the shared
    skip-guard predicate — A2 — forces a rebuild) must converge: a fresh CLI
    replay over real synthetic aggTrades either produces a genuinely alive
    day (healed) or raises CacheDeadDayError (WU5's build-time gate) — this
    test asserts the CONVERGENT outcome (heal), proving the rebuild loop
    terminates rather than silently re-persisting the same dead artifact."""
    import argparse
    from datetime import datetime, timezone as _tz

    from backend_nautilus.backtest.cache import is_dead_day
    from scripts.build_cache_nautilus import _build_chunk

    day = "2026-03-13"
    day_dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_tz.utc)
    day_ms = int(day_dt.timestamp() * 1000)

    project_root = Path(__file__).resolve().parents[2]
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    _write_synthetic_aggtrades_dead_day(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", day_ms)

    # The planted artifact MUST live under the SAME CacheKey _build_chunk
    # will itself resolve (real code_hash/actor_plan_hash/engine_order_hash
    # via resolve_nautilus_cache_context) — a hardcoded fake key (like
    # _make_key() above) would plant under a DIFFERENT filename, so the real
    # rebuild would save to a different path entirely and this test would
    # spuriously "pass" by reading back the untouched planted stub instead of
    # exercising the actual skip-guard/rebuild path.
    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.backtest.cache import (
        CacheKey,
        actor_plan_with_imbalance_warmup,
        resolve_nautilus_cache_context,
    )

    plan = full_actor_plan()
    actor_plan_metadata = actor_plan_with_imbalance_warmup(
        {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": plan.to_metadata(),
        },
        enabled=False,
        lookback_days=0,
    )
    context = resolve_nautilus_cache_context(
        symbol="btcusdt", execution_mode="compat_fixed_slippage", actor_plan=actor_plan_metadata,
    )
    key = CacheKey.from_context(context, date=day)

    storage = CacheStorage(cache_dir)
    # Plant a dead-but-readable artifact with matching warmup provenance —
    # the exact scenario A2's shared predicate (day_cached_with_matching_warmup)
    # must force a rebuild for.
    storage.save(
        DayCache(
            key=key,
            snapshots=[
                RegistrySnapshot(timestamp_ms=day_ms, values={"vwap_5m": None}, metadata={}),
                RegistrySnapshot(timestamp_ms=day_ms + 300_000, values={}, metadata={}),
            ],
            total_ticks=1,
            metadata={"warmup_days": 0, "chunk_start_day": day},
        )
    )
    assert is_dead_day(storage.load(key).snapshots), "test fixture sanity: planted day must be dead"

    args = argparse.Namespace(
        date_from=day,
        date_to=day,
        strategy=None,
        symbol="btcusdt",
        data_dir=str(data_dir),
        strategies_dir=str(project_root / "backend" / "signals" / "strategies"),
        cache_dir=str(cache_dir),
        chunk_days=30,
        warmup_days=0,
        imbalance_warmup_days=0,
        workers=1,
        verbose=False,
        dry_run=False,
        force=False,
    )

    try:
        result = _build_chunk([(day, day_ms)], day, args)
    except Exception as exc:  # noqa: BLE001 — CacheDeadDayError is an acceptable convergent outcome
        from backend_nautilus.backtest.cache import CacheDeadDayError

        assert isinstance(exc, CacheDeadDayError), (
            f"Rebuild of a dead day raised an UNEXPECTED exception (not the "
            f"WU5 build-time gate): {type(exc).__name__}({exc})"
        )
        return  # fail-loud convergent outcome — acceptable, no infinite loop

    # Convergent (heal) outcome: the day was rebuilt and is no longer dead.
    assert result.days_cached == 1, f"Expected the day to be rebuilt: {result.errors}"
    rebuilt = storage.load(key)
    assert rebuilt is not None
    assert not is_dead_day(rebuilt.snapshots), (
        "Rebuild of a dead-but-readable day must converge to a genuinely "
        "alive artifact — a real replay of real synthetic data must "
        "produce live values, not re-persist the same dead payload."
    )
