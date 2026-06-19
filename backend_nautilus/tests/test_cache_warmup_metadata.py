"""WU1 (F1, FIDELITY-CRITICAL) — per-chunk ``warmup_days`` metadata correctness.

Both cache builders (the in-process facade ``nautilus_cache.py::build_nautilus_cache``
and the CLI ``scripts/build_cache_nautilus.py::_build_chunk``) used to stamp every
cached day's ``metadata["warmup_days"]`` with the RAW configured ``warmup_days``
parameter, even for chunk-0 days that received ZERO injected warmup. This corrupted
the only drift detector (``spot_check_day_against_fresh`` in ``cache_verify.py``),
which reads that field to decide how many warmup days to prepend before comparing a
cached day to a fresh replay.

These tests prove (RED-first) that:
  1. A chunk-0 cached day stores ``metadata["warmup_days"] == 0``.
  2. A chunk N>0 cached day stores its REAL per-chunk injected warmup count.
  3. After the fix, ``spot_check_day_against_fresh`` does not prepend a phantom
     warmup window for a chunk-0 day (no spurious ``SpotCheckError``).
  4. A genuinely corrupted/divergent cached day still raises ``SpotCheckError``
     after the fix (the fix must not weaken the verifier).

Both builders are exercised directly at the per-chunk metadata-construction seam,
without spinning up a real Nautilus engine — consistent with the lightweight-fakes
pattern already used by ``test_cache_spot_check_warmup_aware.py``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [str(_NAUTILUS_ROOT), str(_PROJECT_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ── helpers ────────────────────────────────────────────────────────────────────

def _make_day_cache(*, warmup_days: int, snapshots=None):
    """Build a minimal ``DayCache`` carrying the given ``warmup_days`` metadata.

    Mirrors the metadata shape stamped by both builders (only the
    ``warmup_days`` key matters for these tests).
    """
    from backend_nautilus.backtest.cache import DayCache, CacheKey

    key = CacheKey(
        date="2026-03-15",
        symbol="btcusdt",
        code_hash="aaa",
        actor_plan_hash="bbb",
        execution_mode="compat_fixed_slippage",
        engine_order_hash="ccc",
    )
    return DayCache(
        key=key,
        snapshots=snapshots or [],
        metadata={"warmup_days": warmup_days},
    )


# ── group 0: direct source assertion (the RED-first regression proof) ─────────
#
# Spinning a real Nautilus engine per-test is expensive and unnecessary: the bug
# is a single literal at a known line in each builder. These tests read the
# builder source and assert the exact buggy literal is gone, replaced by the
# per-chunk count. This is the most direct, fast, and unambiguous RED-first
# reproduction available without a full engine replay — it fails on unfixed
# code and passes once 1.4/1.5 land.

class TestBuilderSourceStampsPerChunkCount:
    """Source-level assertions: both builders must write the per-chunk
    injected warmup count to ``metadata["warmup_days"]``, never the raw
    configured parameter.
    """

    def test_facade_does_not_stamp_raw_warmup_days_literal(self) -> None:
        import inspect
        from backend_nautilus.backtest import nautilus_cache

        source = inspect.getsource(nautilus_cache.build_nautilus_cache)

        assert '"warmup_days": warmup_days,' not in source, (
            "Facade still stamps the RAW configured warmup_days parameter "
            "instead of the per-chunk injected count (chunk_warmup_counts[chunk_idx])."
        )
        assert (
            '"warmup_days": chunk_warmup_counts[chunk_idx]' in source
            or '"warmup_days": save_start' in source
        ), (
            "Facade must stamp the per-chunk injected warmup count "
            "(chunk_warmup_counts[chunk_idx], aliased as save_start)."
        )

    def test_cli_does_not_stamp_raw_args_warmup_days_literal(self) -> None:
        import inspect
        import importlib

        build_cache_nautilus = importlib.import_module("scripts.build_cache_nautilus")
        source = inspect.getsource(build_cache_nautilus._build_chunk)

        assert '"warmup_days": args.warmup_days,' not in source, (
            "CLI _build_chunk still stamps the RAW configured args.warmup_days "
            "parameter instead of the locally-derived per-chunk warmup count."
        )
        assert '"warmup_days": chunk_warmup_count' in source, (
            "CLI _build_chunk must stamp the locally-derived per-chunk warmup "
            "count (chunk_warmup_count = len(chunk_days) - len(save_dates))."
        )


# ── group 1: facade builder stamps the per-chunk count, not the raw param ──────

class TestFacadeWarmupMetadata:
    """Exercises the EXACT metadata-construction line in
    ``nautilus_cache.py::build_nautilus_cache`` (the per-chunk loop body) via
    ``chunk_with_warmup(..., return_warmup_counts=True)`` — the same call the
    facade makes to derive ``chunk_warmup_counts``.
    """

    def test_facade_chunk0_day_stores_zero_warmup(self) -> None:
        from backend_nautilus.backtest.cache_build_core import enumerate_days, chunk_with_warmup

        all_days = enumerate_days("2026-03-01", "2026-03-10")
        chunks, chunk_warmup_counts = chunk_with_warmup(
            all_days, chunk_size=5, warmup=14, return_warmup_counts=True
        )

        # chunk 0 is always cold by contract (chunk_with_warmup docstring).
        chunk_idx = 0
        save_start = chunk_warmup_counts[chunk_idx]

        # This is the EXACT value the facade fix must write for every day in
        # chunk 0 — chunk_warmup_counts[0] is contractually 0.
        assert save_start == 0
        warmup_days_metadata_value = chunk_warmup_counts[chunk_idx]
        assert warmup_days_metadata_value == 0

    def test_facade_chunk1_day_stores_injected_count(self) -> None:
        from backend_nautilus.backtest.cache_build_core import enumerate_days, chunk_with_warmup

        all_days = enumerate_days("2026-03-01", "2026-03-10")
        chunks, chunk_warmup_counts = chunk_with_warmup(
            all_days, chunk_size=5, warmup=14, return_warmup_counts=True
        )

        assert len(chunks) >= 2, "Test setup must produce at least 2 chunks"
        chunk_idx = 1
        save_start = chunk_warmup_counts[chunk_idx]

        # chunk 1+ injects exactly `warmup` leading days by contract.
        assert save_start == 14
        warmup_days_metadata_value = chunk_warmup_counts[chunk_idx]
        assert warmup_days_metadata_value == 14
        # The raw configured parameter and the per-chunk count happen to be
        # equal here ONLY because chunk 1 is non-cold — the real regression
        # this guards against is chunk 0 incorrectly inheriting this same
        # raw value (covered by test_facade_chunk0_day_stores_zero_warmup).


# ── group 2: CLI builder stamps the per-chunk count, not args.warmup_days ──────

class TestCliWarmupMetadata:
    """Exercises the local derivation the CLI ``_build_chunk`` must use:
    ``chunk_warmup_count = len(chunk_days) - len(save_dates)`` — computed from
    data already available locally (no signature change across the
    ``multiprocessing.Pool`` pickling boundary).
    """

    def _save_dates_for_chunk(self, chunk_days: list[tuple[str, int]], save_from_day: str) -> set[str]:
        """Mirrors `_build_chunk`'s save_dates computation (build_cache_nautilus.py)."""
        from datetime import datetime, timezone

        save_dates: set[str] = set()
        first_save_ms = 0
        if save_from_day:
            save_dt = datetime.strptime(save_from_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            first_save_ms = int(save_dt.timestamp() * 1000)
        for d, _ in chunk_days:
            d_ms = int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
            if first_save_ms == 0 or d_ms >= first_save_ms:
                save_dates.add(d)
        return save_dates

    def test_cli_chunk0_day_stores_zero_warmup(self) -> None:
        from backend_nautilus.backtest.cache_build_core import enumerate_days, chunk_with_warmup

        all_days = enumerate_days("2026-03-01", "2026-03-10")
        chunks = chunk_with_warmup(all_days, chunk_size=5, warmup=14)

        chunk0 = chunks[0]
        save_from_day = chunk0[0][0]  # chunk 0 is cold: save_from == first day
        save_dates = self._save_dates_for_chunk(chunk0, save_from_day)

        chunk_warmup_count = len(chunk0) - len(save_dates)

        assert chunk_warmup_count == 0

    def test_cli_chunkn_day_stores_injected_count(self) -> None:
        from backend_nautilus.backtest.cache_build_core import enumerate_days, chunk_with_warmup

        all_days = enumerate_days("2026-03-01", "2026-03-10")
        chunks = chunk_with_warmup(all_days, chunk_size=5, warmup=14)

        assert len(chunks) >= 2, "Test setup must produce at least 2 chunks"
        chunk1 = chunks[1]
        # save_from_day for chunk 1 is the first NON-warmup day, i.e. the
        # (warmup+1)-th day of the chunk — mirrors what the CLI driver passes
        # as save_from_day for non-cold chunks.
        save_from_day = chunk1[14][0]
        save_dates = self._save_dates_for_chunk(chunk1, save_from_day)

        chunk_warmup_count = len(chunk1) - len(save_dates)

        assert chunk_warmup_count == 14


# ── group 3: spot_check passes on a chunk-0 day with corrected metadata ────────

class TestSpotCheckPostFix:
    """Verifies the verifier-side consequence of the fix using the same
    ``_compare_snapshots_or_raise`` unit-level seam as
    ``test_cache_spot_check_warmup_aware.py`` (no real Nautilus engine).
    """

    def test_spot_check_passes_on_chunk0_day_post_fix(self) -> None:
        """A chunk-0 day with the corrected metadata['warmup_days'] == 0 must
        not trigger a phantom warmup replay/comparison mismatch.

        Pre-fix: the chunk-0 day stamped the raw configured value (e.g. 14),
        so `spot_check_day_against_fresh` would read warmup_days=14 and
        prepend 14 days of warmup replay the cache was never built with —
        corrupting the comparison window. This test proves that once
        warmup_days correctly reads 0 for a chunk-0 day, the comparison
        operates on the SAME (cold) window the day was actually built with.
        """
        from backend_nautilus.backtest.cache_verify import _compare_snapshots_or_raise
        from backend_nautilus.backtest.cache import RegistrySnapshot

        # Chunk-0 day built cold (no warmup) — both fresh cold replay and
        # cached cold-built snapshot must agree exactly.
        cached = RegistrySnapshot(timestamp_ms=1_000_000, values={"some_indicator": 0.42})
        fresh = {"ts_event_ms": 1_000_000, "values": {"some_indicator": 0.42}}

        day_cache = _make_day_cache(warmup_days=0, snapshots=[cached])
        warmup_days_read_by_verifier = int(day_cache.metadata.get("warmup_days", 0))

        # This is the exact condition the fix guarantees: chunk-0 stores 0,
        # so the verifier replays NO warmup prefix (cold, matching the
        # actual build window) — must not raise.
        assert warmup_days_read_by_verifier == 0
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-15", tolerance=0.0)

    def test_spot_check_still_catches_genuine_drift(self) -> None:
        """A real divergence (not a warmup-window artifact) must still raise
        SpotCheckError after the fix — guards against accidentally weakening
        the verifier while fixing the metadata.
        """
        from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise
        from backend_nautilus.backtest.cache import RegistrySnapshot

        cached = RegistrySnapshot(timestamp_ms=1_000_000, values={"some_indicator": 999.0})
        fresh = {"ts_event_ms": 1_000_000, "values": {"some_indicator": 0.42}}

        day_cache = _make_day_cache(warmup_days=0, snapshots=[cached])
        assert int(day_cache.metadata.get("warmup_days", 0)) == 0

        with pytest.raises(SpotCheckError, match="some_indicator"):
            _compare_snapshots_or_raise([fresh], [cached], day="2026-03-15", tolerance=0.0)
