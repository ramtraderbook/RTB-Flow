"""JD-A-R5 SUSPECT (Composer, 1 judge, UNconfirmed) — verification of whether
``cache_verify.py``'s ``_resolve_chunk_start_day`` / ``_assert_single_chunk_range``
hardcoding ``imbalance_warmup_enabled=False`` when resolving the
``CacheContext`` used to look up a cache's ``chunk_start_day`` metadata is a
real bug.

VERDICT: NOT a bug. Evidence below.

``_resolve_cache_context(..., imbalance_warmup_enabled=False,
imbalance_warmup_lookback_days=0)`` feeds
``actor_plan_with_imbalance_warmup(enabled=False, ...)`` (``cache.py``),
which — when ``enabled`` is False — returns the actor-plan metadata dict
UNCHANGED (no ``imbalance_warmup`` key attached). A cache actually BUILT with
``--imbalance-warmup-days > 0`` (``scripts/build_cache_nautilus.py``) DOES
attach that key to its own ``actor_plan_hash`` computation. So the
``CacheKey`` this hardcode resolves for a day whose cache was built WITH
imbalance warmup NEVER matches the on-disk artifact's real key.

Consequence: ``storage.load(key)`` returns ``None`` (a clean cache MISS, not
a wrong artifact loaded under the wrong key) — ``_resolve_chunk_start_day``
then returns ``None``, which ``compare_entry_times`` already treats as
"no chunk_start_day metadata found" and falls back to the PRE-EXISTING
Round-2 JD FIX 4 fail-closed behavior (raises ``WarmupMismatchError`` unless
``allow_warmup_mismatch=True``). This is a MISSED OPTIMIZATION (a cache built
with imbalance warmup never benefits from the JD-R3-002 FIX 2
warmup-matched-replay upgrade — it always falls back to the older, stricter
fail-closed path), not a false-positive "wrong artifact used" correctness
bug: nothing is silently trusted incorrectly.
"""
from __future__ import annotations

from pathlib import Path

import pytest


class TestImbalanceWarmupHardcodeFailsSafeNotWrong:
    def test_resolve_chunk_start_day_misses_cache_key_when_built_with_imbalance_warmup(
        self, tmp_path, monkeypatch
    ):
        """A cache built WITH imbalance warmup enabled must not be silently
        (mis-)resolved by _resolve_chunk_start_day's hardcoded
        imbalance_warmup_enabled=False context -- it must miss (return None),
        not resolve a wrong/stale chunk_start_day."""
        from backend_nautilus.backtest.cache import (
            CacheKey,
            CacheStorage,
            DayCache,
            RegistrySnapshot,
            actor_plan_with_imbalance_warmup,
            default_actor_plan_metadata,
            resolve_nautilus_cache_context,
        )
        from backend_nautilus.backtest.cache_verify import _resolve_chunk_start_day

        cache_dir = tmp_path / "nautilus_cache"
        storage = CacheStorage(cache_dir)

        # Build the cache's REAL key the way scripts/build_cache_nautilus.py
        # would with --imbalance-warmup-days > 0: imbalance_warmup_enabled=True.
        real_plan_metadata = actor_plan_with_imbalance_warmup(
            default_actor_plan_metadata(),
            enabled=True,
            lookback_days=7,
        )
        real_context = resolve_nautilus_cache_context(
            symbol="btcusdt",
            execution_mode="compat_fixed_slippage",
            actor_plan=real_plan_metadata,
        )
        real_key = CacheKey(
            date="2026-03-10",
            symbol=real_context.symbol,
            code_hash=real_context.code_hash,
            actor_plan_hash=real_context.actor_plan_hash,
            execution_mode=real_context.execution_mode,
            engine_order_hash=real_context.engine_order_hash,
        )
        storage.save(
            DayCache(
                key=real_key,
                snapshots=[RegistrySnapshot(timestamp_ms=0, values={}, metadata={})],
                total_ticks=1,
                metadata={"chunk_start_day": "2026-02-24"},
            )
        )

        # Sanity: the key _resolve_chunk_start_day actually computes (hardcoded
        # imbalance_warmup_enabled=False) must differ from the real key above --
        # otherwise this test isn't exercising the hardcode gap at all.
        hardcoded_plan_metadata = actor_plan_with_imbalance_warmup(
            default_actor_plan_metadata(), enabled=False, lookback_days=0,
        )
        hardcoded_context = resolve_nautilus_cache_context(
            symbol="btcusdt",
            execution_mode="compat_fixed_slippage",
            actor_plan=hardcoded_plan_metadata,
        )
        assert hardcoded_context.actor_plan_hash != real_context.actor_plan_hash, (
            "the hardcoded (imbalance_warmup_enabled=False) actor_plan_hash "
            "coincidentally matches the real (True) one on this build -- the "
            "SUSPECT scenario is not reproducible with the current "
            "actor_plan_with_imbalance_warmup() implementation; re-verify "
            "the SUSPECT's premise before trusting the rest of this test."
        )

        result = _resolve_chunk_start_day(
            cache_dir=cache_dir, symbol="btcusdt", date_from="2026-03-10",
        )

        # FAIL-SAFE (not a bug): a clean miss (None), never a wrong
        # chunk_start_day resolved under a mismatched key.
        assert result is None, (
            f"_resolve_chunk_start_day resolved {result!r} instead of a clean "
            f"miss (None) -- this WOULD be a real bug (a wrong/stale "
            f"chunk_start_day silently used for a cache built with a "
            f"different imbalance-warmup config)."
        )
