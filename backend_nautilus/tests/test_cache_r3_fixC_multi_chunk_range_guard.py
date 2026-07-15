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


class TestFix2ChunkZeroAnchorNotSkippedByCompareEntryTimes:
    """FIX 2 (JD round-1, HIGH, Judge A, confirmed) — the multi-chunk hazard is
    ORTHOGONAL to ``warmup_mismatch``. A chunk-0-anchored day (``chunk_start_day
    == date_from``) resolves ``_WARMUP_GATE_NO_PRECEDING_WARMUP`` /
    ``warmup_mismatch=False``, and the OLD code only called
    ``_assert_single_chunk_range`` from INSIDE
    ``if warmup_mismatch and fresh_lane == "engine":`` — so a multi-chunk range
    anchored at a chunk-0 day skipped the guard entirely and would have
    certified parity against a wrong continuous-replay baseline for the later
    day(s).

    Exercised through ``compare_entry_times`` itself (not just the extracted
    ``_assert_single_chunk_range`` predicate) with the cache-eval side
    (``evaluate_from_nautilus_cache``) monkeypatched to a stub — this proves
    the CALL SITE now reaches the guard unconditionally for a multi-day
    engine-lane range, which the direct-predicate tests above cannot prove on
    their own (that function was never broken; the call site's gating was).
    The stub raises before reaching ``_run_fresh_replay_via_engine`` (the only
    ``nautilus_trader``-dependent code in this path), so this stays fully
    sys-py testable.
    """

    def test_chunk_zero_anchored_multi_day_range_still_raises(self, tmp_path, monkeypatch):
        import backend_nautilus.backtest.nautilus_cache_evaluator as nce
        from backend_nautilus.backtest.cache_verify import compare_entry_times

        storage = CacheStorage(tmp_path)
        context = _context()
        # date_from is chunk-0 anchored: chunk_start_day == date_from itself
        # (a genuine cold start, NO warmup prefix -> warmup_mismatch=False
        # under _resolve_warmup_gating).
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-03-01")
        # date_to belongs to a DIFFERENT chunk (its own restart) -> the
        # multi-chunk hazard FIX 2 exists to catch.
        _save_fake_day(storage, context=context, date="2026-03-02", chunk_start_day="2026-03-02")

        def _fake_evaluate_from_nautilus_cache(*args, **kwargs):
            fake_strategy = type("FakeStrategy", (), {"_sim": None})()
            fake_metrics = {
                "eval_clean": True,
                "eval_errors": 0,
                "dropped_values": 0,
                "cache_stats": {"warmup_days": []},
            }
            return [], fake_metrics, fake_strategy

        monkeypatch.setattr(
            nce, "evaluate_from_nautilus_cache", _fake_evaluate_from_nautilus_cache
        )

        with pytest.raises(MultiChunkRangeError):
            compare_entry_times(
                "fake_strategy",
                date_from="2026-03-01",
                date_to="2026-03-02",
                cache_dir=tmp_path,
                data_dir=tmp_path,
                strategies_dir=str(tmp_path),
                symbol="btcusdt",
                fresh_lane="engine",
            )

    def test_single_day_range_is_still_unaffected(self, tmp_path, monkeypatch):
        """Preserve existing behavior for single-day ranges (date_from ==
        date_to, e.g. the shipped --verify-parity canary): FIX 2's hoisted
        guard must stay a no-op for them, same as before. Reaching past the
        guard here would hit ``_run_fresh_replay_via_engine`` (needs
        ``nautilus_trader``), so this only asserts the guard itself does NOT
        raise — it does not exercise the full fresh-replay lane."""
        import backend_nautilus.backtest.nautilus_cache_evaluator as nce
        from backend_nautilus.backtest.cache_verify import _assert_single_chunk_range

        storage = CacheStorage(tmp_path)
        context = _context()
        _save_fake_day(storage, context=context, date="2026-03-01", chunk_start_day="2026-03-01")

        # Same-day range: _requested_dates(date_from, date_to) with
        # date_from == date_to only ever visits ONE day, so
        # _assert_single_chunk_range trivially cannot observe a second,
        # differently-chunked day — locking that this stays a no-op.
        _assert_single_chunk_range(
            cache_dir=tmp_path, symbol="btcusdt",
            date_from="2026-03-01", date_to="2026-03-01",
        )  # must not raise
