"""WU11 (cribado-r2-sibling-paths, A2) — el facade comparte el predicado
canónico ``day_cached_with_matching_warmup`` (``cache.py``) en vez de su
propio ``exists() and not _is_corrupt()`` ad-hoc.

Antes de este WU, el gate de skip por-día del facade
(``build_nautilus_cache``, ``nautilus_cache.py``) solo comprobaba
existencia + no-corrupción — nunca la provenance de warmup ni el
aliveness (``is_dead_day``). Un artefacto stale-warmup o
muerto-pero-legible se trataba como "ya cacheado" y se preservaba
silenciosamente en vez de reconstruirse, exactamente el bug que RONDA-1 ya
había cerrado para el CLI (``_day_cached_with_matching_warmup``) pero nunca
se propagó al facade.

Estos tests usan el engine REAL de Nautilus con aggTrades sintéticos
(mismo patrón que ``test_cache_metadata_schema_parity.py``) — sin mocks del
engine, para probar el comportamiento real end-to-end del facade.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

nautilus_trader = pytest.importorskip("nautilus_trader")

from backend_nautilus.backtest.actor_planner import full_actor_plan
from backend_nautilus.backtest.cache import (
    CacheDeadDayError,
    CacheKey,
    CacheStorage,
    DayCache,
    RegistrySnapshot,
    actor_plan_with_imbalance_warmup,
    is_dead_day,
    resolve_nautilus_cache_context,
)
from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache


def _write_synthetic_aggtrades(path: Path, base_ms: int) -> None:
    rows = [
        {"timestamp": base_ms + 15, "price": 90000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": base_ms + 3_600_000, "price": 90010.0, "quantity": 0.02, "is_buyer_maker": True},
        {"timestamp": base_ms + 43_200_000, "price": 90020.0, "quantity": 0.03, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)


def _day_start_ms(day_str: str) -> int:
    dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _canonical_key(day: str) -> CacheKey:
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
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan_metadata,
    )
    return CacheKey.from_context(context, date=day)


def test_facade_rebuilds_day_cached_with_mismatched_warmup(tmp_path):
    """A day cached under a DIFFERENT warmup_days must be rebuilt by the
    facade, not silently kept — the same guarantee RONDA-1 already gave the
    CLI, now shared via ``day_cached_with_matching_warmup``."""
    day = "2026-03-11"
    day_ms = _day_start_ms(day)
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    _write_synthetic_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", day_ms)

    key = _canonical_key(day)

    # Plant a STALE artifact directly: same key, but warmup_days=999 (never
    # matches a warmup_days=0/chunk_days=30 request) — simulates a real
    # artifact left over from a prior build with different --warmup-days.
    storage = CacheStorage(cache_dir)
    storage.save(
        DayCache(
            key=key,
            snapshots=[RegistrySnapshot(timestamp_ms=day_ms, values={"stale_marker": 1.0}, metadata={})],
            total_ticks=1,
            metadata={"warmup_days": 999, "chunk_start_day": day},
        )
    )

    report = build_nautilus_cache(
        date_from=day,
        date_to=day,
        data_dir=str(data_dir),
        cache_dir=str(cache_dir),
        chunk_days=30,
        warmup_days=0,
        force=False,
    )
    assert report.days_cached == 1

    rebuilt = storage.load(key)
    assert rebuilt is not None
    assert rebuilt.metadata["warmup_days"] == 0, (
        "Facade must have REBUILT the day (fresh warmup_days=0 metadata), "
        f"not kept the stale warmup_days=999 artifact; got {rebuilt.metadata}"
    )
    assert rebuilt.metadata["chunk_start_day"] == day
    # The stale sentinel value must be gone — a real replay produced these
    # snapshots, not the hand-planted stub.
    assert not any(
        "stale_marker" in (snap.values or {}) for snap in rebuilt.snapshots
    ), "stale artifact's sentinel value must not survive the rebuild"


# ── JD-R2 FIX 1 — facade pre-save aliveness gate (WU16) ─────────────────────
# Before this fix, the facade (build_nautilus_cache) routed the per-day SKIP
# guard through the shared predicate (WU11) but had NO pre-save
# is_dead_day() check of its own before storage.save() — a freshly-replayed
# dead day (bars closed, every published value empty/None) would be silently
# persisted, unlike the CLI's _build_chunk (WU5), which raises
# CacheDeadDayError BEFORE saving. This mirrors that gate in the facade.


def test_facade_rejects_freshly_built_dead_day_before_save(tmp_path, monkeypatch):
    """A freshly-replayed day that is_dead_day() flags as dead must raise
    CacheDeadDayError from build_nautilus_cache and must NOT be persisted —
    mirroring the CLI's WU5 build-time gate. Uses a monkeypatched
    ``is_dead_day`` (real synthetic aggTrades always produce genuinely alive
    values via the actor pipeline, so the deterministic way to exercise the
    "freshly built AND dead" branch is to force the predicate's answer, the
    same technique used to prove the branch is reached and wired correctly)."""
    day = "2026-03-14"
    day_ms = _day_start_ms(day)
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    _write_synthetic_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", day_ms)

    key = _canonical_key(day)
    storage = CacheStorage(cache_dir)

    import backend_nautilus.backtest.nautilus_cache as nautilus_cache_mod

    monkeypatch.setattr(nautilus_cache_mod, "is_dead_day", lambda snapshots: True)

    with pytest.raises(CacheDeadDayError):
        build_nautilus_cache(
            date_from=day,
            date_to=day,
            data_dir=str(data_dir),
            cache_dir=str(cache_dir),
            chunk_days=30,
            warmup_days=0,
            force=False,
        )

    assert storage.load(key) is None, (
        "A freshly-built day flagged dead by is_dead_day() must NOT be "
        "persisted — the pre-save gate must run BEFORE storage.save()."
    )


def test_facade_does_not_false_trip_legit_empty_day(tmp_path):
    """Sanity guard: is_dead_day([]) is False by design (zero snapshots is a
    legit data-gap day, not dead) — the new pre-save gate must not
    false-trip a genuinely empty day. Direct predicate check (no engine
    needed) locks the contract this fix depends on not being broken."""
    assert is_dead_day([]) is False


def test_facade_rebuilds_dead_but_readable_day(tmp_path):
    """A dead-but-readable artifact (bars closed, every published value
    empty/None) with MATCHING warmup metadata must still be rebuilt by the
    facade — aliveness is folded into the shared predicate, not just
    warmup-identity."""
    day = "2026-03-12"
    day_ms = _day_start_ms(day)
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    _write_synthetic_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", day_ms)

    key = _canonical_key(day)

    storage = CacheStorage(cache_dir)
    dead_snapshots = [
        RegistrySnapshot(timestamp_ms=day_ms, values={"vwap_5m": None}, metadata={}),
        RegistrySnapshot(timestamp_ms=day_ms + 300_000, values={}, metadata={}),
    ]
    assert is_dead_day(dead_snapshots), "test fixture sanity: planted snapshots must be dead"
    storage.save(
        DayCache(
            key=key,
            snapshots=dead_snapshots,
            total_ticks=1,
            # Matching warmup metadata for a warmup_days=0/chunk_days=30
            # single-day request — ONLY the aliveness check should force
            # the rebuild here.
            metadata={"warmup_days": 0, "chunk_start_day": day},
        )
    )

    report = build_nautilus_cache(
        date_from=day,
        date_to=day,
        data_dir=str(data_dir),
        cache_dir=str(cache_dir),
        chunk_days=30,
        warmup_days=0,
        force=False,
    )
    assert report.days_cached == 1

    rebuilt = storage.load(key)
    assert rebuilt is not None
    assert not is_dead_day(rebuilt.snapshots), (
        "Facade must never persist a dead-but-readable day as valid coverage "
        "— a fresh replay of real synthetic data must produce live values."
    )
