"""FIX F — both cache builders must emit an identical warmup-metadata schema.

`backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache` (the
in-process facade) and `scripts/build_cache_nautilus.py::_build_chunk` (the
CLI, invoked per-worker) carry near-identical warmup-metadata construction
logic. A full refactor into one shared helper risks breaking the
source-literal contract tests in test_cache_warmup_metadata.py (FIX B), so
instead of merging the code, this test locks the CONTRACT: both builders,
given the same single-day/no-warmup input, must stamp a `DayCache.metadata`
dict carrying the SAME warmup-related key set with the SAME semantics
(`warmup_days` == requested count, `warmup_days_achieved` == achieved count,
`warmup_days_requested` == requested count, `warmup_degraded` == bool).

If a future edit adds/renames a key in one builder but not the other, this
test catches the drift without requiring the two implementations to share
code.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

for _mod_name in list(sys.modules):
    if _mod_name == "scripts" or _mod_name.startswith("scripts."):
        del sys.modules[_mod_name]

nautilus_trader = pytest.importorskip("nautilus_trader")

_WARMUP_SCHEMA_KEYS = {
    "warmup_days",
    "warmup_days_achieved",
    "warmup_days_requested",
    "warmup_degraded",
}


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


def test_facade_and_cli_emit_identical_warmup_schema(tmp_path):
    day = "2026-03-11"
    day_ms = _day_start_ms(day)

    data_dir = tmp_path / "data"
    _write_synthetic_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{day}.parquet", day_ms)

    from backend_nautilus.backtest.cache import (
        CacheStorage,
        CacheKey,
        actor_plan_with_imbalance_warmup,
        resolve_nautilus_cache_context,
    )
    from backend_nautilus.backtest.actor_planner import full_actor_plan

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
    key = CacheKey.from_context(context, date=day)

    # ── Facade builder ──────────────────────────────────────────────────
    from backend_nautilus.backtest.nautilus_cache import build_nautilus_cache

    facade_cache_dir = tmp_path / "cache_facade"
    build_nautilus_cache(
        date_from=day,
        date_to=day,
        data_dir=str(data_dir),
        cache_dir=str(facade_cache_dir),
        chunk_days=30,
        warmup_days=0,
    )
    facade_storage = CacheStorage(facade_cache_dir)
    facade_day = facade_storage.load(key)
    assert facade_day is not None, "facade builder did not produce a cache entry"

    # ── CLI builder ──────────────────────────────────────────────────────
    import argparse
    from scripts.build_cache_nautilus import _build_chunk

    cli_cache_dir = tmp_path / "cache_cli"
    args = argparse.Namespace(
        date_from=day,
        date_to=day,
        strategy=None,
        symbol="btcusdt",
        data_dir=str(data_dir),
        strategies_dir=str(Path(_PROJECT_ROOT) / "backend" / "signals" / "strategies"),
        cache_dir=str(cli_cache_dir),
        chunk_days=30,
        warmup_days=0,
        workers=1,
        verbose=False,
        dry_run=False,
        force=False,
        imbalance_warmup_days=0,
    )
    chunk_days = [(day, day_ms)]
    result = _build_chunk(chunk_days, day, args)
    assert result.days_cached == 1, f"CLI builder did not cache the day: {result.errors}"

    cli_storage = CacheStorage(cli_cache_dir)
    cli_day = cli_storage.load(key)
    assert cli_day is not None, "CLI builder did not produce a cache entry"

    # ── Schema parity ─────────────────────────────────────────────────────
    facade_keys = set(facade_day.metadata.keys()) & (
        _WARMUP_SCHEMA_KEYS | {k for k in facade_day.metadata if k.startswith("warmup")}
    )
    cli_keys = set(cli_day.metadata.keys()) & (
        _WARMUP_SCHEMA_KEYS | {k for k in cli_day.metadata if k.startswith("warmup")}
    )
    assert facade_keys == cli_keys == _WARMUP_SCHEMA_KEYS, (
        f"warmup metadata schema drifted between builders: "
        f"facade={sorted(facade_keys)} cli={sorted(cli_keys)} expected={sorted(_WARMUP_SCHEMA_KEYS)}"
    )

    # Same semantics for a cold (warmup_days=0), fully-achieved single day.
    for meta, label in ((facade_day.metadata, "facade"), (cli_day.metadata, "cli")):
        assert meta["warmup_days"] == 0, f"{label}: warmup_days"
        assert meta["warmup_days_achieved"] == 0, f"{label}: warmup_days_achieved"
        assert meta["warmup_days_requested"] == 0, f"{label}: warmup_days_requested"
        assert meta["warmup_degraded"] is False, f"{label}: warmup_degraded"
