"""Cribado-cache adapter for prior-day Value Area levels (design.md
Decision B).

Reads ``vah_1D``/``val_1D``/``vpoc_1D`` from the LAST 5m snapshot of the
requested day's finalized Cribado cache
(``backend_nautilus/backtest/cache.py`` ``CacheStorage.load``). Falls back
to ``DataLoader.load_klines_1m`` + ``VolumeProfileCalculator.get_vp_levels
("1D")`` (REUSED, never forked — design.md Decision B) when the cache has no
coverage for that day. Neither source available -> the caller receives
``FeatureResult.unavailable()`` and MUST mark the cell/day
``INSUFFICIENT_DATA`` — this module never fabricates a VP level (spec.md
"Honest Data-Absence Handling").

Import boundary (design.md §3): the ``backend_nautilus`` imports below are
LAZY — inside the function bodies, never at module top-level — so importing
THIS module stays safe on the default venv. It is only actually CALLED from
``runner.py``/the CLI, which normally run on ``.venv-nautilus``; the lazy
imports also degrade honestly (caught ``ImportError`` -> cache path skipped,
klines fallback attempted) if ``nautilus_trader`` genuinely is not
installed, which keeps ``runner.build_book`` callable even on the default
venv (exercised by ``test_probability_determinism.py``).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from backend.probability.features.base import (
    FEATURE_SOURCE_CACHE,
    FeatureResult,
)

logger = logging.getLogger(__name__)

_VP_CACHE_KEYS = ("vah_1D", "val_1D", "vpoc_1D")


def resolve_prior_day_vp_levels(
    date: str,
    *,
    symbol: str = "btcusdt",
    cache_dir: Path | None = None,
    data_dir: str = "data",
) -> FeatureResult:
    """Resolve finalized VAH/VAL/VPOC for ``date``.

    Callers pass D-1's date string here — the "prior day" relationship is
    the CALLER's responsibility (``events/detector.py``/``runner.py``);
    this adapter itself just resolves "the finalized VP for the day it is
    asked about", cache first, klines fallback second.
    """
    from_cache = _resolve_from_cache(date, symbol=symbol, cache_dir=cache_dir)
    if from_cache.available:
        return from_cache
    return _resolve_from_klines_fallback(date, symbol=symbol, data_dir=data_dir)


def _resolve_from_cache(
    date: str, *, symbol: str, cache_dir: Path | None
) -> FeatureResult:
    try:
        from backend_nautilus.backtest.cache import (
            CACHE_DIR_DEFAULT,
            CacheKey,
            CacheStorage,
            default_actor_plan_metadata,
            resolve_nautilus_cache_context,
        )
    except ImportError:
        logger.debug(
            "resolve_prior_day_vp_levels: backend_nautilus cache module "
            "unavailable, skipping cache path for date=%s", date,
        )
        return FeatureResult.unavailable()

    try:
        ctx = resolve_nautilus_cache_context(
            symbol=symbol,
            execution_mode="compat_fixed_slippage",
            actor_plan=default_actor_plan_metadata(),
        )
        key = CacheKey.from_context(ctx, date=date)
        storage = CacheStorage(cache_dir or CACHE_DIR_DEFAULT)
        day_cache = storage.load(key)
    except Exception:
        logger.exception(
            "resolve_prior_day_vp_levels: cache load failed for date=%s", date
        )
        return FeatureResult.unavailable()

    if day_cache is None or not day_cache.snapshots:
        return FeatureResult.unavailable()

    last_values = day_cache.snapshots[-1].values
    return _extract_vp(last_values, source=FEATURE_SOURCE_CACHE)


def _extract_vp(values: dict[str, Any], *, source: str) -> FeatureResult:
    vah = values.get("vah_1D")
    val = values.get("val_1D")
    vpoc = values.get("vpoc_1D")
    if vah is None or val is None or vpoc is None:
        return FeatureResult.unavailable()
    try:
        return FeatureResult(
            values={
                "vah_1D": float(vah),
                "val_1D": float(val),
                "vpoc_1D": float(vpoc),
            },
            source=source,
        )
    except (TypeError, ValueError):
        return FeatureResult.unavailable()


def _resolve_from_klines_fallback(
    date: str, *, symbol: str, data_dir: str
) -> FeatureResult:
    """Thin wrapper (Batch 8) — delegates to
    ``features/klines_spine.py::resolve_vp_levels_from_klines``, the module
    that now OWNS "how to compute VP from klines" now that klines is the
    PRIMARY spine, not just this adapter's fallback. Kept here, unchanged
    signature, so ``resolve_prior_day_vp_levels``'s cache-first-klines-
    second contract (Decision B, pre-pivot ``source="cache"`` legacy mode)
    stays byte-identical — zero behavior change, only the implementation
    moved to avoid duplicating the klines-VP logic (Batch 8 primary spine
    now needs the SAME logic outside of any cache-first framing)."""
    from backend.probability.features.klines_spine import resolve_vp_levels_from_klines

    return resolve_vp_levels_from_klines(date, symbol=symbol, data_dir=data_dir)
