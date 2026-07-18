"""klines-primary data spine (Batch 8 design pivot — design.md §2 Decision B
REVISED, `openspec/changes/setup-probability-engine/design.md`).

Owner-approved pivot: the reference author's method computes intraday
level/structure probabilities from OHLC (prior-day + session/overnight
High/Low/Open/Close) over a multi-year sample — NOT from tick order-flow.
This module makes ``klines_1m`` the PRIMARY spine every study mines from by
default: it builds the SAME ``Snapshot`` shape
(``(ts_ms, {"ohlcv_5m_open"/"high"/"low"/"close", ...})``) the existing
``events/detector.py``/``features/session_structure.py``/``outcomes/labels.py``
code already consumes UNCHANGED — those modules are source-agnostic by
construction (Batch 5), so no detector/outcome/label code needed to change
for this pivot, only WHERE the ``Snapshot`` list comes from.

The Cribado tick cache (``runner._load_day_snapshots``) is demoted to an
OPTIONAL order-flow ENRICHMENT layer (``merge_cache_flow_onto_klines``):
when a day is ALSO cached, tick-exact VAH/VAL/VPOC + the flow-confirmation
fields (``volume_5m_zscore``, ``delta_history_5m``) are layered onto the
matching klines bar. klines always DEFINES which bars exist — the cache
never adds a bar the klines spine doesn't already have.

No-look-ahead: a 5m bucket is only emitted once it has its full complement
of five 1m bars — a partial/forming tail bucket (only possible for a day
still in progress, never a historical ``[date_from, date_to]`` this package
mines) is dropped, never fabricated from a partial bar.

Pure stdlib + pandas — ``DataLoader``/``VolumeProfileCalculator`` are BOTH
nautilus-free at import time (verified: neither pulls in ``nautilus_trader``
transitively), so this module is safe to import eagerly. The inner imports
stay function-local anyway, matching the established lazy-import style of
``features/volume_profile.py``/``studies/seasonal.py`` — defense in depth,
not a strict requirement for the import-guard (design.md §3 only forbids a
genuine ``nautilus_trader`` leak, which neither dependency causes).

JD Round 2 FIX R2-2/R2-4/R2-5 (owner-corroborated, ``architecture/
setup-probability-engine-jd-round2``):

  - R2-4 (dedup): ``klines_to_5m_snapshots`` now drops duplicate rows by
    ``open_time`` (keep-first) BEFORE bucketing — a duplicate/overlapping 1m
    row landing in a 5-row group used to satisfy the old ``len(group) < 5``
    guard without covering 5 DISTINCT minutes. Post-dedup, ``len(group)``
    IS the distinct-minute count.
  - R2-2 (completeness gate): ``klines_day_is_complete`` classifies a day's
    raw 1m coverage (post-dedup distinct ``open_time`` count vs the ~1440
    expected for a full UTC day) as materially complete or not.
    ``load_day_snapshots_from_klines`` returns ``[]`` (the SAME "missing
    data" signal an entirely-absent day already produced) for an
    incomplete day — a half-downloaded/in-progress backfill (e.g. klines
    being backfilled piecemeal in another process) is never silently mined
    as if it were a complete, finalized day (false break/touch labels, VP
    seeded from a partial sample). This gate is scoped to the PRIMARY
    klines spine only — the legacy ``resolve_vp_levels_from_klines``
    cache-fallback contract (``features/volume_profile.py``,
    ``source="cache"``) is left byte-identical, unaffected by this gate.
  - R2-5 (memoization): every ``load_day_snapshots_from_klines`` call used
    to load the day's klines TWICE (once for the OHLC bars, again inside
    ``resolve_vp_levels_from_klines``'s own internal load), and Study E's
    volatility-regime baseline re-resolves ~15 lookback days PER mined
    date — thousands of redundant parquet loads/VP re-seeds across a
    180-day book. Two small per-build-run memo dicts (raw klines
    DataFrame + resolved day-snapshot list, both keyed by
    ``(date, symbol, data_dir)``) eliminate the redundancy; correctness is
    unchanged (same deterministic result), only reloads are avoided.
    ``clear_memo()`` is called once at the START of every
    ``runner.build_book()`` so a fresh build never reuses a previous
    build's (possibly monkeypatched, in tests) cached data.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

import pandas as pd

from backend.probability.features.base import (
    FEATURE_SOURCE_KLINES_FALLBACK,
    FeatureResult,
)
from backend.probability.snapshot_utils import Snapshot

logger = logging.getLogger(__name__)

_BAR_MS = 5 * 60_000
_BARS_PER_5M_BUCKET = 5
_VP_KEYS = ("vah_1D", "val_1D", "vpoc_1D")
_FLOW_ENRICHMENT_KEYS = ("vah_1D", "val_1D", "vpoc_1D", "volume_5m_zscore", "delta_history_5m")

# R2-2 — a full UTC day has 1440 distinct 1m bars; a day is honestly
# "MISSING DATA" (not a complete no-event day, R2-1) when its DISTINCT
# (post-dedup, R2-4) `open_time` coverage falls short of this floor.
# Generous default (>=95%, i.e. at most 72 missing 1m bars) so a handful of
# routine WS-drop gaps doesn't false-positive MISSING, but a half-
# downloaded/in-progress backfill (the scenario motivating this gate —
# klines can be backfilled piecemeal in another process) DOES trip it.
_EXPECTED_1M_BARS_PER_DAY = 1440
_DEFAULT_MIN_BAR_COVERAGE_RATIO = 0.95


def _default_load_klines_1m(
    date_from: str, date_to: str, *, symbol: str, data_dir: str
) -> pd.DataFrame:
    from backend.backtest.data_loader import DataLoader

    loader = DataLoader(data_dir=data_dir)
    return loader.load_klines_1m(date_from, date_to, symbol=symbol)


# Monkeypatchable module-level reference (mirrors `studies/seasonal.py`'s
# `load_klines_1m_fn` pattern) — tests replace this directly so the
# default-venv suite never touches real Parquet files on disk.
load_klines_1m_fn: Callable[..., pd.DataFrame] = _default_load_klines_1m


# R2-5 — per-build-run memo caches. Keyed by `(date_str, symbol, data_dir)`;
# `clear_memo()` is called once at the START of every `runner.build_book()`
# so a fresh build never reuses a PREVIOUS build's (possibly monkeypatched,
# in tests) cached data — within THE SAME build, redundant reloads/re-seeds
# are avoided, correctness unchanged (same deterministic result either way).
_KlinesMemoKey = tuple[str, str, str]
_KLINES_DF_MEMO: dict[_KlinesMemoKey, pd.DataFrame] = {}
_DAY_SNAPSHOT_MEMO: dict[_KlinesMemoKey, list[Snapshot]] = {}


def clear_memo() -> None:
    """Clear both per-build-run memo caches (R2-5)."""
    _KLINES_DF_MEMO.clear()
    _DAY_SNAPSHOT_MEMO.clear()


def _load_klines_1m_memoized(date_str: str, *, symbol: str, data_dir: str) -> pd.DataFrame:
    """Single-day klines load, memoized per `(date_str, symbol, data_dir)`
    for the current build run (R2-5). A load FAILURE is never cached (the
    exception propagates uncached) — callers keep their own try/except,
    unchanged; only a SUCCESSFUL load is memoized, so a transient failure
    can still be retried by a later call within the same build."""
    key = (date_str, symbol, data_dir)
    cached = _KLINES_DF_MEMO.get(key)
    if cached is not None:
        return cached
    df = load_klines_1m_fn(date_str, date_str, symbol=symbol, data_dir=data_dir)
    _KLINES_DF_MEMO[key] = df
    return df


def klines_day_is_complete(
    klines_df: pd.DataFrame | None,
    *,
    min_coverage_ratio: float = _DEFAULT_MIN_BAR_COVERAGE_RATIO,
) -> bool:
    """R2-2: True when `klines_df` covers at least `min_coverage_ratio` of
    the expected 1440 DISTINCT 1m bars for a full UTC day (deduped by
    `open_time`, R2-4 — a duplicate row never counts as extra coverage).
    Never raises: a missing/empty df or a df without an `open_time` column
    is honestly `False` (never crashes on a malformed frame)."""
    if klines_df is None or klines_df.empty or "open_time" not in klines_df.columns:
        return False
    distinct_bars = int(klines_df["open_time"].drop_duplicates().shape[0])
    return distinct_bars >= _EXPECTED_1M_BARS_PER_DAY * min_coverage_ratio


def klines_to_5m_snapshots(klines_df: pd.DataFrame | None) -> list[Snapshot]:
    """Aggregate 1m klines into close-stamped 5m OHLC ``Snapshot``s — the
    SAME close-stamp convention as the Cribado cache (``ts`` = the bar's
    CLOSE, per ``features/session_structure.py``'s JD Round 1 FIX 4
    docstring), so the klines-primary spine is a drop-in for every existing
    detector/session_structure boundary check.

    Only FULL 5-bar buckets are emitted — a bucket short of all five 1m
    bars (the tail of a still-forming "today", never a historical day this
    package mines) is dropped, never fabricated from partial coverage.

    R2-4: rows are deduped by `open_time` (keep-first) BEFORE bucketing — a
    duplicate/overlapping 1m row could otherwise pad a bucket to 5 ROWS
    spanning FEWER than 5 distinct minutes, with an open/close from an
    arbitrary duplicate. Post-dedup, `len(group)` below IS the distinct-
    minute count."""
    if klines_df is None or klines_df.empty:
        return []
    df = (
        klines_df.drop_duplicates(subset="open_time", keep="first")
        .sort_values("open_time")
        .reset_index(drop=True)
    )
    df = df.assign(_bucket_start=(df["open_time"] // _BAR_MS) * _BAR_MS)

    out: list[Snapshot] = []
    for bucket_start, group in df.groupby("_bucket_start"):
        if len(group) < _BARS_PER_5M_BUCKET:
            continue  # incomplete bucket — never fabricate
        group = group.sort_values("open_time")
        bucket_close_ms = int(bucket_start) + _BAR_MS
        try:
            values: dict[str, Any] = {
                "ohlcv_5m_open": float(group.iloc[0]["open"]),
                "ohlcv_5m_high": float(group["high"].max()),
                "ohlcv_5m_low": float(group["low"].min()),
                "ohlcv_5m_close": float(group.iloc[-1]["close"]),
            }
        except (TypeError, ValueError, KeyError):
            continue
        out.append((bucket_close_ms, values))
    return sorted(out, key=lambda pair: pair[0])


def resolve_vp_levels_from_klines(
    date: str, *, symbol: str = "btcusdt", data_dir: str = "data"
) -> FeatureResult:
    """Resolve ``date``'s finalized VAH/VAL/VPOC purely from ``klines_1m``
    (``VolumeProfileCalculator.seed_trade_based`` + ``get_vp_levels("1D")``,
    REUSED, never forked — design.md Decision B). Honestly labeled
    ``FEATURE_SOURCE_KLINES_FALLBACK``: this is a typical-price-binning
    APPROXIMATION of the tick-exact Cribado VP (50/50 buy/sell split,
    documented in ``VolumeProfileCalculator.seed_from_klines``), never
    represented as tick-exact. Returns ``FeatureResult.unavailable()``
    (never fabricates) when klines coverage is missing/degenerate."""
    try:
        from backend_nautilus.indicators.general.volume_profile import (
            VolumeProfileCalculator,
        )
    except ImportError:
        logger.debug(
            "resolve_vp_levels_from_klines: VolumeProfileCalculator unavailable "
            "for date=%s", date,
        )
        return FeatureResult.unavailable()

    try:
        # R2-5: memoized load — if `load_day_snapshots_from_klines` (the
        # primary spine caller) already loaded this exact
        # (date, symbol, data_dir) within the current build run, this hits
        # cache instead of re-reading the day's parquet a second time.
        klines_df = _load_klines_1m_memoized(date, symbol=symbol, data_dir=data_dir)
    except Exception:
        logger.exception("resolve_vp_levels_from_klines: klines load failed for date=%s", date)
        return FeatureResult.unavailable()

    if klines_df is None or klines_df.empty:
        return FeatureResult.unavailable()

    klines = klines_df.to_dict("records")
    calc = VolumeProfileCalculator()
    calc.seed_trade_based("1D", klines)
    levels = calc.get_vp_levels("1D")
    if not levels or levels.get("vpoc") is None:
        return FeatureResult.unavailable()

    try:
        vah, val, vpoc = float(levels["vah"]), float(levels["val"]), float(levels["vpoc"])
    except (TypeError, ValueError, KeyError):
        return FeatureResult.unavailable()
    if vah <= val:
        return FeatureResult.unavailable()

    return FeatureResult(
        values={"vah_1D": vah, "val_1D": val, "vpoc_1D": vpoc},
        source=FEATURE_SOURCE_KLINES_FALLBACK,
    )


def load_day_snapshots_from_klines(
    date_str: str, *, symbol: str = "btcusdt", data_dir: str = "data"
) -> list[Snapshot]:
    """Load ONE day's finalized 5m OHLC ``Snapshot`` list built PURELY from
    ``klines_1m`` — the Batch 8 primary spine, full bar-level granularity
    (unlike the old single-synthetic-snapshot klines FALLBACK Study B used
    to fall back to). The day's finalized VAH/VAL/VPOC (when resolvable)
    are merged onto the LAST bar's ``values`` — mirrors the Cribado cache
    convention where ``vah_1D``/``val_1D``/``vpoc_1D`` are read off D-1's
    LAST snapshot (design.md Decision B), so
    ``events/detector.py::resolve_prior_day_vp`` works UNCHANGED against a
    klines-built day.

    Never raises: returns ``[]`` (never fabricates) when klines coverage is
    missing for ``date_str`` — callers degrade to INSUFFICIENT_DATA, the
    same honesty contract as ``runner._load_day_snapshots`` (cache path).

    R2-2: ``[]`` is ALSO returned for a day whose klines coverage is
    materially INCOMPLETE (``klines_day_is_complete`` — e.g. a half-
    downloaded/in-progress backfill), even though some rows exist for that
    day — a partial day must never be silently mined as if it were
    finalized (false break/touch labels, VP seeded from a partial sample).
    Callers (``runner.py``) fold this into ``missing_data_days`` exactly
    like an entirely-absent day (R2-1).

    R2-5: memoized per ``(date_str, symbol, data_dir)`` for the current
    build run — ``runner.build_book()`` clears the memo at the start of
    every build, so repeated lookups of the SAME day within one build
    (Study E's baseline lookback, D-1 resolution, live-prior-day-VP) reuse
    the already-resolved result instead of re-loading/re-seeding."""
    memo_key = (date_str, symbol, data_dir)
    cached = _DAY_SNAPSHOT_MEMO.get(memo_key)
    if cached is not None:
        return list(cached)  # shallow copy — tuples are immutable, safe to share

    try:
        klines_df = _load_klines_1m_memoized(date_str, symbol=symbol, data_dir=data_dir)
    except Exception:
        logger.exception(
            "load_day_snapshots_from_klines: klines load failed for date=%s", date_str
        )
        return []  # a load FAILURE is never memoized — see _load_klines_1m_memoized

    if not klines_day_is_complete(klines_df):
        logger.debug(
            "load_day_snapshots_from_klines: date=%s klines coverage below the "
            "completeness threshold — treating as MISSING DATA (R2-2), never "
            "mining a partial day as if it were finalized", date_str,
        )
        _DAY_SNAPSHOT_MEMO[memo_key] = []
        return []

    snapshots = klines_to_5m_snapshots(klines_df)
    if not snapshots:
        _DAY_SNAPSHOT_MEMO[memo_key] = []
        return []

    vp_result = resolve_vp_levels_from_klines(date_str, symbol=symbol, data_dir=data_dir)
    if vp_result.available:
        last_ts, last_values = snapshots[-1]
        merged_last = dict(last_values)
        merged_last.update(vp_result.values)
        snapshots[-1] = (last_ts, merged_last)

    _DAY_SNAPSHOT_MEMO[memo_key] = snapshots
    return list(snapshots)


def merge_cache_flow_onto_klines(
    klines_snapshots: list[Snapshot], cache_snapshots: list[Snapshot]
) -> list[Snapshot]:
    """Layer tick-exact order-flow/VP fields from ``cache_snapshots`` (the
    Cribado cache) onto the klines-primary spine, keyed by matching
    close-timestamp — the ``source="klines+flow"`` OPTIONAL enrichment
    (Batch 8 pivot: cache is now enrichment, never the required spine).

    klines stays the SPINE: it defines which bars exist. A klines bucket
    with NO matching cache bar keeps its klines-only OHLC, unenriched — a
    day being uncached is NEVER a reason to drop or fabricate a bar. A
    cache-only timestamp with no klines counterpart is NOT added either
    (klines alone decides which bars exist, by design)."""
    if not cache_snapshots:
        return klines_snapshots
    cache_by_ts = {ts: values for ts, values in cache_snapshots}

    out: list[Snapshot] = []
    for ts, values in klines_snapshots:
        cache_values = cache_by_ts.get(ts)
        if not cache_values:
            out.append((ts, values))
            continue
        merged = dict(values)
        for key in _FLOW_ENRICHMENT_KEYS:
            if key in cache_values and cache_values[key] is not None:
                merged[key] = cache_values[key]
        out.append((ts, merged))
    return out
