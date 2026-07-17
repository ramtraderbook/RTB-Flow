"""R3 — the build chunk-level skip guard must detect corrupt-but-present artifacts.

Before this fix, ``_build_chunk``'s skip guard checked only ``storage.exists(key)``
(filename presence), so a truncated/corrupt ``.pkl.gz`` for a save-day was
mistaken for "already cached" and the day was never rebuilt — a silent data
loss masquerading as a complete cache. The guard now also calls
``storage._is_corrupt(path)`` (the SAME primitive R1's ``check_integrity()``
uses) so a corrupt-but-present file is treated as NOT cached and falls
through to a full rebuild.

This does not impose any warmup_days or schema minimum on read — it is a
readability check only, preserving the no-hard-reject contract pinned by
``test_cache_warmup_visibility.py``.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _make_args(cache_dir: str, force: bool = False, verbose: bool = False) -> argparse.Namespace:
    return argparse.Namespace(
        date_from="2026-03-10",
        date_to="2026-03-10",
        strategy=None,
        symbol="btcusdt",
        data_dir=str(_PROJECT_ROOT / "data"),
        strategies_dir=str(_PROJECT_ROOT / "backend" / "signals" / "strategies"),
        cache_dir=cache_dir,
        chunk_days=30,
        warmup_days=14,
        imbalance_warmup_days=0,
        workers=1,
        verbose=verbose,
        dry_run=False,
        force=force,
    )


def _write_corrupt_cache_file(cache_dir: Path, date: str) -> None:
    """Write a present-but-unreadable canonical cache file for the given date."""
    from backend_nautilus.backtest.cache import CacheKey, CacheStorage, resolve_nautilus_cache_context

    context = resolve_nautilus_cache_context(symbol="btcusdt", execution_mode="compat_fixed_slippage")
    key = CacheKey(
        date=date,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    storage = CacheStorage(cache_dir)
    path = storage._path_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"truncated-corrupt-payload")


def test_skip_guard_rebuilds_corrupt_but_present_artifact(tmp_path):
    """A corrupt-but-present cache file for a save-day must NOT be treated as cached."""
    date = "2026-03-10"
    _write_corrupt_cache_file(tmp_path, date)

    args = _make_args(cache_dir=str(tmp_path), force=False)
    chunk = [(date, 1_710_028_800_000)]
    save_from_day = date

    was_called = []

    def fake_build(*a, **kw):
        was_called.append(True)
        raise RuntimeError("Aborting after confirming build_raw_actors_and_strategy was called")

    with patch("backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy", side_effect=fake_build):
        from scripts.build_cache_nautilus import _build_chunk
        with pytest.raises(RuntimeError, match="Aborting"):
            _build_chunk(chunk, save_from_day, args)

    assert was_called, (
        "build_raw_actors_and_strategy was NOT called for a corrupt-but-present cache file. "
        "The skip guard incorrectly treated a corrupt artifact as already cached (R3 regression)."
    )
