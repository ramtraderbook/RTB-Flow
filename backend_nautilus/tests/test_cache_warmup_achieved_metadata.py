"""Regression test for FIX G6 — cache metadata must record ACHIEVED warmup.

Before the fix, `scripts/build_cache_nautilus.py::_build_chunk` (and its
mirror `backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache`)
stamped `metadata["warmup_days"]` with the INTENDED per-chunk warmup count
regardless of whether the warmup-day parquet actually existed on disk. A
chunk seeded cold (because a warmup-day parquet was missing) was therefore
indistinguishable downstream from a fully-warmed chunk.

This test drives `_build_chunk` with ONE missing warmup-day parquet and ONE
present save-day parquet (synthetic, no real data/ needed) and asserts the
resulting `DayCache.metadata` honestly records:
  - warmup_days_achieved == 0 (the warmup day's parquet never existed)
  - warmup_days_requested == 1 (one warmup day was injected into the chunk)
  - warmup_degraded is True
  - warmup_days (STABLE source-contract key consumed by cache_verify.py's
    spot-check window math — must stay the per-chunk REQUESTED warmup count,
    unchanged since before the G6 metadata additions) == 1
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
# NOTE: "scripts" is a namespace package (no __init__.py). Other test modules
# collected earlier in the same pytest session may have left sys.path with
# _NAUTILUS_ROOT (master checkout) ahead of _PROJECT_ROOT (this worktree) —
# a plain "if not in sys.path" guard would then silently resolve
# `scripts.build_cache_nautilus` to the MASTER file instead of this
# worktree's edited copy. Force _PROJECT_ROOT to the front unconditionally.
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

# Also purge any already-cached "scripts" (sub)modules bound to the wrong
# checkout by an earlier-collected test file — sys.modules caching survives
# across sys.path reordering within the same process.
for _mod_name in list(sys.modules):
    if _mod_name == "scripts" or _mod_name.startswith("scripts."):
        del sys.modules[_mod_name]

nautilus_trader = pytest.importorskip("nautilus_trader")


def _make_args(cache_dir: str, data_dir: str) -> argparse.Namespace:
    return argparse.Namespace(
        date_from="2026-03-11",
        date_to="2026-03-11",
        strategy=None,
        symbol="btcusdt",
        data_dir=data_dir,
        strategies_dir=str(Path(_PROJECT_ROOT) / "backend" / "signals" / "strategies"),
        cache_dir=cache_dir,
        chunk_days=30,
        warmup_days=1,
        workers=1,
        verbose=False,
        dry_run=False,
        force=False,
        imbalance_warmup_days=0,
    )


def _write_synthetic_aggtrades(path: Path, base_ms: int) -> None:
    rows = [
        {"timestamp": base_ms + 15, "price": 90000.0, "quantity": 0.01, "is_buyer_maker": False},
        {"timestamp": base_ms + 3_600_000, "price": 90010.0, "quantity": 0.02, "is_buyer_maker": True},
        {"timestamp": base_ms + 43_200_000, "price": 90020.0, "quantity": 0.03, "is_buyer_maker": False},
    ]
    df = pd.DataFrame(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)


def test_missing_warmup_day_records_achieved_zero_and_degraded_flag(tmp_path):
    from datetime import datetime, timezone

    warmup_day = "2026-03-10"
    save_day = "2026-03-11"

    data_dir = tmp_path / "data"
    save_day_ms = int(datetime.strptime(save_day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    warmup_day_ms = int(datetime.strptime(warmup_day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)

    # Only the SAVE day's parquet exists — the warmup day's is missing.
    _write_synthetic_aggtrades(data_dir / "btcusdt" / "aggTrades" / f"{save_day}.parquet", save_day_ms)

    cache_dir = tmp_path / "cache"
    args = _make_args(cache_dir=str(cache_dir), data_dir=str(data_dir))

    chunk_days = [
        (warmup_day, warmup_day_ms),
        (save_day, save_day_ms),
    ]

    from scripts.build_cache_nautilus import _build_chunk

    result = _build_chunk(chunk_days, save_day, args)
    assert result.days_cached == 1, f"expected the save day to be cached, got errors: {result.errors}"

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
    key = CacheKey.from_context(context, date=save_day)
    storage = CacheStorage(cache_dir)
    day_cache = storage.load(key)
    assert day_cache is not None, "expected the save day's cache file to exist and be readable"

    meta = day_cache.metadata
    assert meta["warmup_days_requested"] == 1, meta
    assert meta["warmup_days_achieved"] == 0, meta
    assert meta["warmup_days"] == 1, "warmup_days must remain the REQUESTED per-chunk count (source contract)"
    assert meta["warmup_degraded"] is True, meta
