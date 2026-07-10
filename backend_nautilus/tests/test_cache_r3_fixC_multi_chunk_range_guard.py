"""JD-A-004 (WARNING, confirmed) — ``compare_entry_times`` only ever resolves
``chunk_start_day`` for ``date_from`` (via ``_resolve_chunk_start_day``). A
requested range spanning multiple build-time cache chunks has later days
seeded from THEIR OWN chunk's warmup restart, while the warmup-matched fresh
lane replays continuously from date_from's chunk_start_day — a spurious
divergence (or a masked one) reported as a trusted result.

These tests exercise ``_assert_single_chunk_range`` directly against a
synthetic on-disk cache built with ``CacheStorage.save`` — no real aggTrades
data required.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.cache import CacheKey, CacheStorage, DayCache, RegistrySnapshot
from backend_nautilus.backtest.cache_verify import (
    MultiChunkRangeError,
    _assert_single_chunk_range,
)
from backend_nautilus.backtest.nautilus_cache_evaluator import _resolve_cache_context


def _save_fake_day(
    storage: CacheStorage,
    *,
    context,
    date: str,
    chunk_start_day: str | None,
) -> None:
    key = CacheKey(
        date=date,
        symbol=context.symbol,
        code_hash=context.code_hash,
        actor_plan_hash=context.actor_plan_hash,
        execution_mode=context.execution_mode,
        engine_order_hash=context.engine_order_hash,
    )
    metadata = {"warmup_days": [1]}
    if chunk_start_day is not None:
        metadata["chunk_start_day"] = chunk_start_day
    storage.save(DayCache(
        key=key,
        snapshots=[RegistrySnapshot(timestamp_ms=0, values={"ohlcv_close": 50_000.0}, metadata={})],
        total_ticks=1,
        metadata=metadata,
    ))


def _context():
    return _resolve_cache_context(
        symbol="btcusdt",
        execution_mode="compat_fixed_slippage",
        imbalance_warmup_enabled=False,
        imbalance_warmup_lookback_days=0,
    )


class TestMultiChunkRangeFailsClosed:
    def test_two_chunks_in_one_range_raises(self, tmp_path):
        storage = CacheStorage(tmp_path)
        context = _context()
        # Chunk 1: 2026-03-01..2026-03-03, chunk_start_day = warmup start.
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-02-15")
        _save_fake_day(storage, context=context, date="2026-03-02", chunk_start_day="2026-02-15")
        # Chunk 2 starts here: a DIFFERENT chunk_start_day (its own warmup restart).
        _save_fake_day(storage, context=context, date="2026-03-03", chunk_start_day="2026-03-01")

        with pytest.raises(MultiChunkRangeError):
            _assert_single_chunk_range(
                cache_dir=tmp_path, symbol="btcusdt",
                date_from="2026-03-01", date_to="2026-03-03",
            )

    def test_error_names_the_offending_day(self, tmp_path):
        storage = CacheStorage(tmp_path)
        context = _context()
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-02-15")
        _save_fake_day(storage, context=context, date="2026-03-02", chunk_start_day="2026-03-01")

        with pytest.raises(MultiChunkRangeError) as exc_info:
            _assert_single_chunk_range(
                cache_dir=tmp_path, symbol="btcusdt",
                date_from="2026-03-01", date_to="2026-03-02",
            )

        assert "2026-03-02" in str(exc_info.value)
        assert exc_info.value.day == "2026-03-02"


class TestSingleChunkRangeIsANoOp:
    def test_same_chunk_start_day_across_the_range_does_not_raise(self, tmp_path):
        storage = CacheStorage(tmp_path)
        context = _context()
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-02-15")
        _save_fake_day(storage, context=context, date="2026-03-02", chunk_start_day="2026-02-15")
        _save_fake_day(storage, context=context, date="2026-03-03", chunk_start_day="2026-02-15")

        _assert_single_chunk_range(
            cache_dir=tmp_path, symbol="btcusdt",
            date_from="2026-03-01", date_to="2026-03-03",
        )  # must not raise

    def test_missing_chunk_start_day_metadata_is_skipped_not_raised(self, tmp_path):
        """Legacy caches without chunk_start_day metadata are handled by the
        EXISTING warmup-mismatch fail-closed path in compare_entry_times, not
        this guard — must not double-report."""
        storage = CacheStorage(tmp_path)
        context = _context()
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-02-15")
        _save_fake_day(storage, context=context, date="2026-03-02", chunk_start_day=None)

        _assert_single_chunk_range(
            cache_dir=tmp_path, symbol="btcusdt",
            date_from="2026-03-01", date_to="2026-03-02",
        )  # must not raise

    def test_missing_cache_entry_for_a_day_is_skipped_not_raised(self, tmp_path):
        storage = CacheStorage(tmp_path)
        context = _context()
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-02-15")
        # 2026-03-02 has no cache entry at all.

        _assert_single_chunk_range(
            cache_dir=tmp_path, symbol="btcusdt",
            date_from="2026-03-01", date_to="2026-03-02",
        )  # must not raise
