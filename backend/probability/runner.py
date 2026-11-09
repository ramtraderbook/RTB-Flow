"""Offline Probability Book miner (design.md §4 "Offline mine -> book").

Runs on ``.venv-nautilus`` via ``scripts/build_probability_book.py`` for
real Cribado-cache mining, but also degrades HONESTLY (INSUFFICIENT_DATA,
never an exception) on the default venv or against a missing/partial cache
— ``test_probability_determinism.py`` exercises exactly that degrade-
honestly path with zero data-availability assumptions, and passes on
whichever venv/cache state happens to be present.

Study B's day-by-day pipeline (``CacheStorage.load(D-1)`` -> prior-day VP
-> ``CacheStorage.load(D)`` -> event/outcome -> Wilson-CI cell aggregation)
is unchanged from Batch 2. Batch 5 adds a per-study MINER dispatch
(``_STUDY_MINERS``) so ``build_book()`` stays the single deterministic
entry point for every study (B, A, C, D, E, F) while each study's own
event-detection logic lives where it belongs (``events/detector.py``,
``outcomes/labels.py``, ``features/session_structure.py``,
``studies/seasonal.py``) — the OUTER shell (date-range plumbing, RNG
seeding, code/feature hashing, book assembly) stays shared and generic;
only the per-day/per-record mining differs by study.

``np.random.SeedSequence(seed).spawn`` per study (design.md Decision D,
mirrors ``backend_nautilus/analysis/runner.py:122``'s per-analysis RNG-
stream pattern) — every Phase 1 study's cells are Wilson-only (no draws),
but the seeded stream is threaded through so a future bootstrap-CI study
slots in without changing this contract.

No wall-clock: ``built_at`` is derived from ``date_to`` (the mined range's
end), NEVER ``datetime.now()`` — required for
"Rebuilding ... MUST produce a byte-identical book" (spec.md "Deterministic
Book Rebuild") to hold across two SEPARATE process invocations, not just
within one.

Batch 8 (owner-approved design pivot — design.md §2 Decision B REVISED):
``build_book()``'s ``source`` parameter controls WHERE each day's
``Snapshot`` series comes from: ``"klines"`` (DEFAULT — ``klines_1m`` is
the PRIMARY spine, mirrors the reference author's OHLC-only method, never
touches the Cribado cache), ``"klines+flow"`` (klines spine + OPTIONAL
tick-exact order-flow/VP enrichment layered on top when a day is ALSO
cached), or ``"cache"`` (legacy pre-pivot Cribado-cache-only path, kept for
backward compatibility). The detector/outcomes/session_structure/labels
modules are completely UNCHANGED by this pivot — they were already
source-agnostic (Batch 5), consuming only the ``Snapshot`` shape, never how
it was produced. ``_resolve_day_snapshots`` is the single dispatch point;
``features/klines_spine.py`` owns the klines-building logic.

JD Round 2 fixes (owner-corroborated, ``architecture/
setup-probability-engine-jd-round2``):

  - R2-1 (CRITICAL) — every per-study miner now tallies
    ``missing_data_days`` (true data absence) SEPARATELY from
    ``no_event_days`` (complete data, the study's own trigger/filter simply
    didn't fire — e.g. Study D's ``NO_GAP``, a normal frequent outcome).
    ONLY ``missing_data_days`` feed ``_coverage_ok``/the DEGRADED gate and
    the "skipped (INSUFFICIENT_DATA coverage)" note; ``no_event_days`` are
    excluded from the event population silently (reported as a separate,
    neutral ``global_notes`` count, never as data absence).
  - R2-3 — ``book_id`` now folds in a short fingerprint of the ACTUALLY
    mined data (``_compute_data_fingerprint``), not just code/config/range,
    so a legitimate re-run over the SAME window against NEW underlying data
    (e.g. a klines backfill landing between two daily refreshes) produces a
    DISTINCT ``book_id`` instead of colliding with `BookImmutabilityError`.
  - R2-5 — ``klines_spine.clear_memo()`` runs once at the START of every
    build so the per-build-run memo caches never leak across builds.
  - R2-7 — ``_compute_feature_hash`` is now ``source``-aware: a
    ``source="klines"`` book never includes the order-flow feature keys
    (``volume_5m_zscore``/``delta_history_5m``) that are structurally
    unavailable in that mode.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

import numpy as np

from backend.probability.calendar import CalendarConfig, date_str_to_day_start_ms
from backend.probability.features import klines_spine
from backend.probability.events.detector import (
    DayEvent,
    GapEvent,
    InitialBalanceEvent,
    OvernightEvent,
    Snapshot,
    classify_gap_skip_reason,
    detect_day_event,
    detect_gap_event,
    detect_initial_balance_event,
    detect_overnight_event,
    freeze_features_at,
)
from backend.probability.events import specs_phase1
from backend.probability.features import session_structure
from backend.probability.features.flow_volatility import (
    confirmation_bucket,
    delta_zscore,
    read_volume_z,
)
from backend.probability.outcomes.conditional_labels import resolve_two_extreme_conditional
from backend.probability.outcomes.labels import (
    OutcomeLabels,
    label_day_event,
    label_gap_event,
    label_initial_balance_event,
    label_overnight_event,
)
from backend.probability.stats.aggregation import AggregationRecord, aggregate_boolean_cells
from backend.probability.stats.conditional import (
    ConditionalRecord,
    UnconditionalRecord,
    aggregate_conditional_cells,
    aggregate_unconditional_same_outcome,
)
from backend.probability.stats.descriptives import describe
from backend.probability.stats.proportion import wilson_interval
import backend.probability.studies  # noqa: F401  (side effect: registers all shipped studies)
from backend.probability.studies import registry as studies_registry
from backend.probability.types import (
    CELL_STATUS_DEGRADED,
    CELL_STATUS_INSUFFICIENT_DATA,
    CELL_STATUS_OK,
    Cell,
    CellDescriptives,
    OutcomeStats,
    PriorDayVP,
    ProbabilityBook,
)

# Mirrors backend_nautilus/analysis/runner.py:122 — per-study RNG stream
# slot index (Phase 1 ships exactly one draw-consuming stream reservation).
_RNG_STREAM_INDEX = 0

# Matches backend/config.py DELTA_ACCUM_BARS_BY_TF["5m"] (96 bars = 8h on
# 5m) — the delta z-score confirmation window. Not imported directly to
# keep `backend/probability/` decoupled from the Legacy indicator config
# module (design.md §3 isolation spirit); duplicated as a documented
# constant instead.
_DELTA_Z_WINDOW_BARS_5M = 96

_PKG_DIR = Path(__file__).parent
_RUNNER_FILE = Path(__file__)
_DETECTOR_FILE = _PKG_DIR / "events" / "detector.py"
_SPECS_FILE = _PKG_DIR / "events" / "specs_phase1.py"
_LABELS_FILE = _PKG_DIR / "outcomes" / "labels.py"
_AGGREGATION_FILE = _PKG_DIR / "stats" / "aggregation.py"
_VP_FEATURE_FILE = _PKG_DIR / "features" / "volume_profile.py"
_FLOW_VOL_FILE = _PKG_DIR / "features" / "flow_volatility.py"
_SESSION_STRUCTURE_FILE = _PKG_DIR / "features" / "session_structure.py"
_SNAPSHOT_UTILS_FILE = _PKG_DIR / "snapshot_utils.py"
_KLINES_SPINE_FILE = _PKG_DIR / "features" / "klines_spine.py"  # Batch 8 pivot
# spe-dynamic-conditional-probabilities — the shared conditional (sequential
# probability) resolver + aggregator, hashed into every study that mines
# conditional cells (A, B, C) so a change there bumps their `code_hash` too.
_CONDITIONAL_LABELS_FILE = _PKG_DIR / "outcomes" / "conditional_labels.py"
_CONDITIONAL_STATS_FILE = _PKG_DIR / "stats" / "conditional.py"

# Per-study hashed module files (design.md Decision D) — deliberately
# per-study (not one shared giant list) so a code change confined to, say,
# Study D's own module never bumps Study A's `code_hash`/`book_id`.
_STUDY_HASHED_FILES: dict[str, tuple[Path, ...]] = {
    "B": (
        _RUNNER_FILE, _DETECTOR_FILE, _SPECS_FILE, _LABELS_FILE, _VP_FEATURE_FILE,
        _FLOW_VOL_FILE, _KLINES_SPINE_FILE, _PKG_DIR / "studies" / "vp_prior_day.py",
        _CONDITIONAL_LABELS_FILE, _CONDITIONAL_STATS_FILE,
    ),
    "A": (
        _RUNNER_FILE, _DETECTOR_FILE, _SPECS_FILE, _LABELS_FILE, _SESSION_STRUCTURE_FILE,
        _SNAPSHOT_UTILS_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE,
        _PKG_DIR / "studies" / "overnight.py",
        _CONDITIONAL_LABELS_FILE, _CONDITIONAL_STATS_FILE,
    ),
    "C": (
        _RUNNER_FILE, _DETECTOR_FILE, _SPECS_FILE, _LABELS_FILE, _SESSION_STRUCTURE_FILE,
        _SNAPSHOT_UTILS_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE,
        _PKG_DIR / "studies" / "initial_balance.py",
        _CONDITIONAL_LABELS_FILE, _CONDITIONAL_STATS_FILE,
    ),
    "D": (
        _RUNNER_FILE, _DETECTOR_FILE, _SPECS_FILE, _LABELS_FILE, _SESSION_STRUCTURE_FILE,
        _SNAPSHOT_UTILS_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE, _PKG_DIR / "studies" / "gap.py",
    ),
    "E": (
        _RUNNER_FILE, _DETECTOR_FILE, _SPECS_FILE, _LABELS_FILE, _SESSION_STRUCTURE_FILE,
        _SNAPSHOT_UTILS_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE,
        _PKG_DIR / "studies" / "volatility_regime.py",
        # JD C3 WARNING (spe-dynamic-conditional-probabilities) — Study E
        # reuses `_mine_study_c`/`_mine_study_d` DIRECTLY (`_mine_study_e`
        # docstring), so its own registration modules AND the shared
        # conditional (sequential) machinery must be hashed here too —
        # matches how A/B/C already include `_CONDITIONAL_LABELS_FILE`/
        # `_CONDITIONAL_STATS_FILE`. Without this, a change to either
        # study's own module (or the conditional resolver/aggregator) never
        # bumps E's `code_hash`/`book_id`, silently staling its cache.
        _PKG_DIR / "studies" / "initial_balance.py", _PKG_DIR / "studies" / "gap.py",
        _CONDITIONAL_LABELS_FILE, _CONDITIONAL_STATS_FILE,
    ),
    "F": (
        _RUNNER_FILE, _SPECS_FILE, _AGGREGATION_FILE, _PKG_DIR / "studies" / "seasonal.py",
    ),
    "H": (_RUNNER_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE, _VP_FEATURE_FILE,
          _PKG_DIR / "events" / "session_states.py", _PKG_DIR / "studies" / "session_states.py",
          _PKG_DIR / "session_states_book.py", _PKG_DIR / "types.py", _PKG_DIR / "stats" / "proportion.py"),
    "I": (_RUNNER_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE, _VP_FEATURE_FILE,
          _PKG_DIR / "events" / "session_states.py", _PKG_DIR / "studies" / "session_states.py",
          _PKG_DIR / "session_states_book.py", _PKG_DIR / "events" / "session_null.py",
          _PKG_DIR / "studies" / "session_null.py", _PKG_DIR / "session_null_book.py",
          _PKG_DIR / "types.py", _PKG_DIR / "stats" / "proportion.py"),
    "G": (
        _RUNNER_FILE, _DETECTOR_FILE, _AGGREGATION_FILE, _KLINES_SPINE_FILE,
        _VP_FEATURE_FILE, _PKG_DIR / "events" / "session_va.py",
        _PKG_DIR / "studies" / "session_va.py", _PKG_DIR / "session_va_book.py",
        _PKG_DIR / "stats" / "proportion.py", _PKG_DIR / "types.py",
    ),
}

_FEATURE_KEYS_B = (
    "vah_1D",
    "val_1D",
    "vpoc_1D",
    "ohlcv_5m_open",
    "ohlcv_5m_high",
    "ohlcv_5m_low",
    "ohlcv_5m_close",
    "volume_5m_zscore",
    "delta_history_5m",
)
_FEATURE_KEYS_OHLC_ONLY = (
    "ohlcv_5m_open", "ohlcv_5m_high", "ohlcv_5m_low", "ohlcv_5m_close",
)
_FEATURE_KEYS_KLINES = ("open_time", "open", "close")

_STUDY_FEATURE_KEYS: dict[str, tuple[str, ...]] = {
    "B": _FEATURE_KEYS_B,
    "A": _FEATURE_KEYS_OHLC_ONLY,
    "C": _FEATURE_KEYS_OHLC_ONLY,
    "D": _FEATURE_KEYS_OHLC_ONLY,
    "E": _FEATURE_KEYS_OHLC_ONLY,
    "F": _FEATURE_KEYS_KLINES,
    "G": tuple(k for k in _FEATURE_KEYS_B if k not in ('volume_5m_zscore', 'delta_history_5m')),
    "H": ('val_1D', 'vpoc_1D', 'vah_1D', 'open_time', 'open', 'high', 'low', 'close'),
    "I": ('val_1D', 'vpoc_1D', 'vah_1D', 'open_time', 'open', 'high', 'low', 'close'),
}


def _date_range(date_from: str, date_to: str) -> list[str]:
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    out: list[str] = []
    cur = start
    while cur <= end:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _prior_date(date_str: str) -> str:
    return (date.fromisoformat(date_str) - timedelta(days=1)).isoformat()


def _load_day_snapshots(
    date_str: str, *, symbol: str, cache_dir: Path | None
) -> list[Snapshot]:
    """Load D's finalized 5m snapshot list from the Cribado cache —
    read-only, LAZY ``backend_nautilus`` import (design.md §3). Returns
    ``[]`` (never raises) when the cache module is unavailable or the day
    isn't cached — callers degrade to INSUFFICIENT_DATA.

    Module-level function — every study's day-loop calls this SAME
    function, and tests monkeypatch it directly
    (``monkeypatch.setattr(runner, "_load_day_snapshots", fake)``) to stay
    nautilus-free without touching the lazy import chain at all."""
    try:
        from backend_nautilus.backtest.cache import (
            CACHE_DIR_DEFAULT,
            CacheKey,
            CacheStorage,
            default_actor_plan_metadata,
            resolve_nautilus_cache_context,
        )
    except ImportError:
        return []

    try:
        ctx = resolve_nautilus_cache_context(
            symbol=symbol,
            execution_mode="compat_fixed_slippage",
            actor_plan=default_actor_plan_metadata(),
        )
        key = CacheKey.from_context(ctx, date=date_str)
        storage = CacheStorage(cache_dir or CACHE_DIR_DEFAULT)
        day_cache = storage.load(key)
    except Exception:
        return []

    if day_cache is None:
        return []
    return [(snap.timestamp_ms, snap.values) for snap in day_cache.snapshots]


# Batch 8 pivot — valid `build_book(source=...)` values (design.md §2
# Decision B REVISED). "klines" is the NEW DEFAULT.
SOURCE_KLINES = "klines"
SOURCE_KLINES_FLOW = "klines+flow"
SOURCE_CACHE = "cache"
_VALID_SOURCES = frozenset({SOURCE_KLINES, SOURCE_KLINES_FLOW, SOURCE_CACHE})


def _resolve_day_snapshots(
    date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str, source: str,
) -> list[Snapshot]:
    """Batch 8 single dispatch point for "resolve ONE day's finalized 5m
    OHLC `Snapshot` list (+ VP fields merged onto the last bar, when
    resolvable)" per `source` (design.md §2 Decision B REVISED):

      - ``"klines"`` (DEFAULT): `klines_1m` ONLY — the PRIMARY spine, NEVER
        touches the Cribado cache (`features/klines_spine.py`).
      - ``"cache"``: legacy pre-pivot Cribado-cache-only path — delegates
        to `_load_day_snapshots` UNCHANGED (backward compat; every test
        that monkeypatches `_load_day_snapshots` keeps working exactly as
        before when it passes `source="cache"`).
      - ``"klines+flow"``: klines is STILL the spine (defines which bars
        exist); when the SAME day is ALSO Cribado-cached, tick-exact
        order-flow/VP fields are merged onto matching bars
        (`klines_spine.merge_cache_flow_onto_klines`) — OPTIONAL
        enrichment, never required for a bar to exist.

    Never raises — degrades to `[]` (INSUFFICIENT_DATA) on any failure,
    the same honesty contract as `_load_day_snapshots`."""
    if source == SOURCE_CACHE:
        return _load_day_snapshots(date_str, symbol=symbol, cache_dir=cache_dir)

    klines_snapshots = klines_spine.load_day_snapshots_from_klines(
        date_str, symbol=symbol, data_dir=data_dir
    )
    if source == SOURCE_KLINES or not klines_snapshots:
        return klines_snapshots

    # source == "klines+flow": optional cache overlay — klines stays the spine.
    cache_snapshots = _load_day_snapshots(date_str, symbol=symbol, cache_dir=cache_dir)
    if not cache_snapshots:
        return klines_snapshots
    return klines_spine.merge_cache_flow_onto_klines(klines_snapshots, cache_snapshots)


def _resolve_d_minus_1_snapshots(
    prior_date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str,
    source: str = SOURCE_CACHE,
) -> list[Snapshot]:
    """Resolve D-1's finalized snapshot list per `source` (design.md
    Decision B REVISED, Batch 8).

    ``source in {"klines", "klines+flow"}``: delegates to
    `_resolve_day_snapshots` — full bar-level granularity (5m OHLC across
    the WHOLE day) PLUS VAH/VAL/VPOC merged onto the last bar, which is
    strictly MORE than the legacy fallback below ever gave Study B (a
    single VP-only synthetic snapshot) — and, unlike the legacy fallback,
    now ALSO usable by Studies A/C/D/E's ON/IB/gap windows (design.md §2
    Decision B REVISED closes the Phase-1 "klines fallback has no bar
    granularity" gap for those studies).

    ``source == "cache"`` (DEFAULT of this function, NOT of `build_book` —
    preserves exact pre-pivot behavior for any direct/legacy caller):
    cache first, single-synthetic-VP-snapshot klines fallback second, else
    ``[]`` (INSUFFICIENT_DATA) — design.md Decision B (original). Study B
    ONLY: the klines-VP fallback yields a single VP-levels-only synthetic
    snapshot; Studies A/C/D/E's cache-only day-builders don't call this
    function in `"cache"` mode (they call `_load_day_snapshots` directly),
    so they keep honestly skipping an uncached day in `"cache"` mode,
    unchanged."""
    if source in (SOURCE_KLINES, SOURCE_KLINES_FLOW):
        return _resolve_day_snapshots(
            prior_date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source,
        )

    cache_snapshots = _load_day_snapshots(prior_date_str, symbol=symbol, cache_dir=cache_dir)
    if cache_snapshots:
        return cache_snapshots

    from backend.probability.calendar import DAY_MS
    from backend.probability.features.volume_profile import resolve_prior_day_vp_levels

    result = resolve_prior_day_vp_levels(prior_date_str, symbol=symbol, data_dir=data_dir)
    if not result.available:
        return []

    day_end_ms = date_str_to_day_start_ms(prior_date_str) + DAY_MS - 1
    return [(day_end_ms, dict(result.values))]


def _resolve_confirmation(event: DayEvent, d_snapshots: list[Snapshot]) -> dict[str, str | None]:
    # `d_snapshots` covers the WHOLE mined day (needed elsewhere for break
    # detection); the freeze boundary must only ever see snapshots known AT
    # open time, so filter BEFORE calling the strict-reject
    # `freeze_features_at` (design.md "No-Look-Ahead Feature Freeze" — that
    # function raises on any future timestamp by design, it does not filter).
    known_so_far = [(ts, values) for ts, values in d_snapshots if ts <= event.open_ts_ms]
    frozen = freeze_features_at(event_ts_ms=event.open_ts_ms, snapshots=known_so_far)
    volume_z = read_volume_z(frozen, timeframe="5m")
    delta_bars = frozen.get("delta_history_5m")
    delta_z = delta_zscore(delta_bars, window_bars=_DELTA_Z_WINDOW_BARS_5M)
    return {
        "volume_z_bucket": confirmation_bucket(volume_z),
        "delta_z_bucket": confirmation_bucket(delta_z),
    }


def _build_day_event(
    date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str, source: str,
) -> tuple[DayEvent | None, list[Snapshot]]:
    d_snapshots = _resolve_day_snapshots(
        date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_snapshots:
        return None, []

    prior_date_str = _prior_date(date_str)
    d_minus_1_snapshots = _resolve_d_minus_1_snapshots(
        prior_date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_minus_1_snapshots:
        return None, d_snapshots

    event = detect_day_event(
        date=date_str, d_minus_1_snapshots=d_minus_1_snapshots, d_snapshots=d_snapshots
    )
    return event, d_snapshots


# JD Round 1 FIX 4 — CELL_STATUS_DEGRADED wiring: above this skip ratio
# (fraction of the requested date range that is TRUE missing data —
# R2-1: includes days rejected by the boundary-proximity checks in
# `events/detector.py`/`features/session_structure.py`, but NEVER a
# legitimate "no event" day like Study D's NO_GAP), every otherwise-OK
# cell in the book honestly downgrades to DEGRADED rather than reporting
# confident OK stats over a gappy slice of the requested range.
_MAX_SKIP_RATIO_FOR_OK_COVERAGE = 0.20


def _coverage_ok(missing_data_days: list[str], dates: list[str]) -> bool:
    """R2-1: gated ONLY by `missing_data_days` (true data absence) — a
    `no_event_days` count (complete data, the study's filter didn't fire)
    must NEVER trip this gate."""
    if not dates:
        return True
    return (len(missing_data_days) / len(dates)) <= _MAX_SKIP_RATIO_FOR_OK_COVERAGE


def _resolve_live_prior_day_vp(
    date_to: str, *, symbol: str, cache_dir: Path | None, data_dir: str,
    source: str = SOURCE_CACHE,
) -> PriorDayVP | None:
    """Finalized VA (vah/val/vpoc) of the LAST day in the book's
    `data_range` (`date_to`) — for a daily-refreshed book this IS the live
    day's true D-1 (JD Round 1 CRITICAL FIX 1). Reuses
    `_resolve_d_minus_1_snapshots` against `date_to` itself — the SAME
    resolution Study B already applies to any D-1, just pointed at the
    range's last day, now source-aware (Batch 8: `source` defaults to
    `"cache"` HERE — the pre-pivot legacy default — so direct callers keep
    working unchanged; `build_book()` always passes its own `source`
    explicitly). Returns `None` (never fabricates) when `date_to` has no
    resolvable VP."""
    snapshots = _resolve_d_minus_1_snapshots(
        date_to, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not snapshots:
        return None
    _, values = max(snapshots, key=lambda pair: pair[0])
    vah, val, vpoc = values.get("vah_1D"), values.get("val_1D"), values.get("vpoc_1D")
    try:
        vah_f, val_f, vpoc_f = float(vah), float(val), float(vpoc)
    except (TypeError, ValueError):
        return None
    if vah_f <= val_f:
        return None
    return PriorDayVP(vah=vah_f, val=val_f, vpoc=vpoc_f, source_date=date_to)


def aggregate_cells(
    events_and_labels: list[tuple[DayEvent, OutcomeLabels, dict[str, str | None]]],
    *,
    min_n: int,
    coverage_ok: bool = True,
) -> list[Cell]:
    """Aggregate ``(event, labels, confirmation)`` triples into Wilson-CI
    cells: ONE cell per ``(opening_context, outcome_key)`` pair, PLUS one
    additional stratified cell per ``(opening_context, outcome_key,
    volume_z_bucket)`` when a confirmation bucket is available (spec.md
    "Confirmation stratum narrows the cell"). Stable-sorted output
    (design.md Decision D).

    Study B's OWN aggregator — kept exactly as Batch 2 shipped it (existing
    tests import this function directly by name). ``stats/aggregation.py``
    (Batch 5) generalizes the SAME pattern for Studies A/C/D/E/F.

    ``coverage_ok=False`` (JD Round 1 FIX 4) downgrades every otherwise-OK
    cell to ``DEGRADED`` — see ``stats.aggregation.aggregate_boolean_cells``
    docstring for the full rationale (mirrored here for Study B's own
    aggregator). Cells below ``min_n`` never publish descriptives either
    (JD Round 1 FIX 5)."""
    groups: dict[tuple[str, str, str | None], list[bool]] = defaultdict(list)
    descriptives: dict[tuple[str, str, str | None], dict[str, list[float]]] = defaultdict(
        lambda: {"mfe": [], "mae": [], "ttt": []}
    )

    def _accumulate(key: tuple[str, str, str | None], success: bool, labels: OutcomeLabels) -> None:
        groups[key].append(success)
        if labels.mfe_bps is not None:
            descriptives[key]["mfe"].append(labels.mfe_bps)
        if labels.mae_bps is not None:
            descriptives[key]["mae"].append(labels.mae_bps)
        if labels.time_to_first_touch_min is not None:
            descriptives[key]["ttt"].append(labels.time_to_first_touch_min)

    outcome_keys = (
        "break_only_one_va_extreme",
        "break_both",
        "walks_va_end_to_end",
    )

    for event, labels, confirmation in events_and_labels:
        volume_bucket = confirmation.get("volume_z_bucket")
        for outcome_key in outcome_keys:
            success = bool(getattr(labels, outcome_key))
            _accumulate((event.opening_context, outcome_key, None), success, labels)
            if volume_bucket is not None:
                _accumulate(
                    (event.opening_context, outcome_key, volume_bucket), success, labels
                )

    cells: list[Cell] = []
    for key in sorted(groups.keys(), key=lambda k: (k[0], k[1], k[2] or "")):
        opening_context, outcome_key, volume_bucket = key
        successes = groups[key]
        n = len(successes)
        n_success = sum(1 for v in successes if v)
        desc = descriptives[key]

        cell_key = f"{opening_context}::{outcome_key}"
        filters: dict[str, Any] = {
            "opening_context": opening_context,
            "outcome_key": outcome_key,
        }
        if volume_bucket is not None:
            cell_key = f"{cell_key}::volume_z={volume_bucket}"
            filters["volume_z_bucket"] = volume_bucket

        if n >= min_n:
            wilson = wilson_interval(n_success, n)
            outcome_stats = OutcomeStats(
                p_hat=wilson.p_hat,
                ci_low=wilson.ci_low,
                ci_high=wilson.ci_high,
                method=wilson.method,
                n_success=wilson.n_success,
            )
            status = CELL_STATUS_OK if coverage_ok else CELL_STATUS_DEGRADED
        else:
            outcome_stats = OutcomeStats.insufficient()
            status = CELL_STATUS_INSUFFICIENT_DATA

        if status == CELL_STATUS_INSUFFICIENT_DATA:
            cell_descriptives = CellDescriptives.empty()
        else:
            cell_descriptives = CellDescriptives(
                mfe_bps=describe(desc["mfe"]),
                mae_bps=describe(desc["mae"]),
                time_to_touch_min=describe(desc["ttt"]),
            )

        cells.append(
            Cell(
                cell_key=cell_key,
                filters=filters,
                n=n,
                outcomes=outcome_stats,
                descriptives=cell_descriptives,
                status=status,
            )
        )
    return cells


# ── Per-study miners (Batch 5 dispatch — build_book() stays the single
# generic entry point; only the per-day/per-record mining differs) ────────

_MinerResult = tuple[list[Cell], list[str], list[str], list[str]]
_Miner = Callable[..., _MinerResult]


def _mine_study_b(
    *, date_from: str, date_to: str, symbol: str, cache_dir: Path | None, data_dir: str,
    min_n: int, config: CalendarConfig, source: str,
) -> _MinerResult:
    del config  # Study B (Phase 1) does not consume calendar overrides.
    dates = _date_range(date_from, date_to)
    events_and_labels: list[tuple[DayEvent, OutcomeLabels, dict[str, str | None]]] = []
    # R2-1: Study B has NO "no event" filter — a valid day with sufficient
    # data ALWAYS classifies into one of the four opening contexts, so
    # `event is None` here is ALWAYS true missing/degenerate data.
    missing_data_days: list[str] = []
    no_event_days: list[str] = []
    # spe-dynamic-conditional-probabilities — "given the FIRST VA extreme
    # broken was VAH, P(then also breaks VAL / walks VA end-to-end);
    # symmetric for VAL-first" (reuses `event.break_vah_ts_ms`/
    # `break_val_ts_ms`, already captured no-look-ahead by the detector —
    # no new event field needed).
    conditional_records: list[ConditionalRecord] = []
    # JD C1 CRITICAL FIX — the SAME (context, outcome_key) as above, but
    # recorded for EVERY valid day regardless of whether either VA extreme
    # fired first (a strict superset population) — the honest base for the
    # conditional cell's "dynamic shift" (see `stats/conditional.py`
    # `aggregate_unconditional_same_outcome` docstring).
    unconditional_records: list[UnconditionalRecord] = []

    for date_str in dates:
        event, d_snapshots = _build_day_event(
            date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source,
        )
        if event is None:
            missing_data_days.append(date_str)
            continue
        labels = label_day_event(event, d_snapshots)
        confirmation = _resolve_confirmation(event, d_snapshots)
        events_and_labels.append((event, labels, confirmation))

        unconditional_records.append((
            specs_phase1.CONDITIONAL_CONTEXT_VA, specs_phase1.OUTCOME_BREAK_VAH,
            event.break_vah_ts_ms is not None,
        ))
        unconditional_records.append((
            specs_phase1.CONDITIONAL_CONTEXT_VA, specs_phase1.OUTCOME_BREAK_VAL,
            event.break_val_ts_ms is not None,
        ))
        unconditional_records.append((
            specs_phase1.CONDITIONAL_CONTEXT_VA, specs_phase1.OUTCOME_WALKS_END_TO_END,
            labels.walks_va_end_to_end,
        ))

        touch = resolve_two_extreme_conditional(
            ts_a=event.break_val_ts_ms,
            ts_b=event.break_vah_ts_ms,
            precondition_a_first=specs_phase1.PRECONDITION_VAL_FIRST,
            precondition_b_first=specs_phase1.PRECONDITION_VAH_FIRST,
            outcome_touch_b=specs_phase1.OUTCOME_BREAK_VAH,
            outcome_touch_a=specs_phase1.OUTCOME_BREAK_VAL,
        )
        if touch is not None:
            conditional_records.append((
                specs_phase1.CONDITIONAL_CONTEXT_VA, touch.precondition, touch.outcome_key,
                touch.success, touch.time_to_touch_min,
            ))
            # "walks VA end-to-end" — trivially False when the OTHER extreme
            # never broke too (`label_day_event`'s own tie/no-break handling
            # already covers that), so it is always safe to record given the
            # precondition fired.
            conditional_records.append((
                specs_phase1.CONDITIONAL_CONTEXT_VA, touch.precondition,
                specs_phase1.OUTCOME_WALKS_END_TO_END, labels.walks_va_end_to_end, None,
            ))

    base_cells = aggregate_cells(
        events_and_labels, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates)
    )
    unconditional_by_key = aggregate_unconditional_same_outcome(
        unconditional_records, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates),
    )
    conditional_cells = aggregate_conditional_cells(
        conditional_records, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates),
        unconditional=unconditional_by_key,
    )
    cells = base_cells + conditional_cells
    return cells, missing_data_days, no_event_days, dates


def _build_overnight_event(
    date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str, config: CalendarConfig,
    source: str,
) -> tuple[OvernightEvent | None, list[Snapshot]]:
    d_snapshots = _resolve_day_snapshots(
        date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_snapshots:
        return None, []

    prior_date_str = _prior_date(date_str)
    d_minus_1_snapshots = _resolve_day_snapshots(
        prior_date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_minus_1_snapshots:
        return None, d_snapshots

    day_start_ms = date_str_to_day_start_ms(date_str)
    event = detect_overnight_event(
        date=date_str, day_start_ms=day_start_ms, d_minus_1_snapshots=d_minus_1_snapshots,
        d_snapshots=d_snapshots, config=config,
    )
    return event, d_snapshots


def _mine_study_a(
    *, date_from: str, date_to: str, symbol: str, cache_dir: Path | None, data_dir: str,
    min_n: int, config: CalendarConfig, source: str,
) -> _MinerResult:
    dates = _date_range(date_from, date_to)
    records: list[AggregationRecord] = []
    # R2-1: Study A has no "no event" filter (every day with a resolvable
    # overnight range + open classifies) — `event is None` is always
    # missing/degenerate data.
    missing_data_days: list[str] = []
    no_event_days: list[str] = []
    # spe-dynamic-conditional-probabilities — "among days whose FIRST
    # touched ON extreme was ONL, P(ONH also touched later the same day);
    # symmetric for ONH-first" (reuses `event.break_onh_ts_ms`/
    # `break_onl_ts_ms`, already captured no-look-ahead by the detector —
    # no new event field needed).
    conditional_records: list[ConditionalRecord] = []
    # JD C1 CRITICAL FIX — the SAME (context, outcome_key) as above, but
    # recorded for EVERY valid day regardless of whether either ON extreme
    # fired first (a strict superset population) — the honest base for the
    # conditional cell's "dynamic shift" (see `stats/conditional.py`
    # `aggregate_unconditional_same_outcome` docstring).
    unconditional_records: list[UnconditionalRecord] = []

    for date_str in dates:
        event, d_snapshots = _build_overnight_event(
            date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, config=config,
            source=source,
        )
        if event is None:
            missing_data_days.append(date_str)
            continue
        labels = label_overnight_event(event, d_snapshots)
        records.append((
            {"opening_vs_on": event.opening_vs_on},
            {k: getattr(labels, k) for k in specs_phase1.OVERNIGHT_OUTCOME_KEYS},
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            {},
        ))

        unconditional_records.append((
            specs_phase1.CONDITIONAL_CONTEXT_ON, specs_phase1.OUTCOME_TOUCH_ONH,
            event.break_onh_ts_ms is not None,
        ))
        unconditional_records.append((
            specs_phase1.CONDITIONAL_CONTEXT_ON, specs_phase1.OUTCOME_TOUCH_ONL,
            event.break_onl_ts_ms is not None,
        ))

        touch = resolve_two_extreme_conditional(
            ts_a=event.break_onl_ts_ms,
            ts_b=event.break_onh_ts_ms,
            precondition_a_first=specs_phase1.PRECONDITION_ONL_FIRST,
            precondition_b_first=specs_phase1.PRECONDITION_ONH_FIRST,
            outcome_touch_b=specs_phase1.OUTCOME_TOUCH_ONH,
            outcome_touch_a=specs_phase1.OUTCOME_TOUCH_ONL,
        )
        if touch is not None:
            conditional_records.append((
                specs_phase1.CONDITIONAL_CONTEXT_ON, touch.precondition, touch.outcome_key,
                touch.success, touch.time_to_touch_min,
            ))

    base_cells = aggregate_boolean_cells(
        records, outcome_keys=specs_phase1.OVERNIGHT_OUTCOME_KEYS, min_n=min_n,
        coverage_ok=_coverage_ok(missing_data_days, dates),
    )
    unconditional_by_key = aggregate_unconditional_same_outcome(
        unconditional_records, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates),
    )
    conditional_cells = aggregate_conditional_cells(
        conditional_records, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates),
        unconditional=unconditional_by_key,
    )
    cells = base_cells + conditional_cells
    return cells, missing_data_days, no_event_days, dates


def _resolve_vol_regime_bucket(
    date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str, source: str,
) -> str | None:
    from backend.probability.studies.volatility_regime import (
        BASELINE_SESSIONS,
        classify_volatility_regime,
    )

    prior_date = _prior_date(date_str)
    current_snapshots = _resolve_day_snapshots(
        prior_date, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    current_value = session_structure.session_avg_bar_range_bps(current_snapshots)

    baseline_values: list[float] = []
    cursor = prior_date
    for _ in range(BASELINE_SESSIONS):
        cursor = _prior_date(cursor)
        snaps = _resolve_day_snapshots(
            cursor, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
        )
        v = session_structure.session_avg_bar_range_bps(snaps)
        if v is not None:
            baseline_values.append(v)

    bucket, _z = classify_volatility_regime(current_value, baseline_values)
    return bucket


def _mine_study_e(
    *, date_from: str, date_to: str, symbol: str, cache_dir: Path | None, data_dir: str,
    min_n: int, config: CalendarConfig, source: str,
) -> _MinerResult:
    """Study E's `vol_regime` confirmation filter, applied to THREE
    components: Study A's overnight-break pipeline (original Batch 5 scope)
    PLUS Study C's Initial Balance extension pipeline and Study D's gap
    pipeline (spe-dynamic-conditional-probabilities task 3 — "Study E
    stratifies C and D too"). Components C/D reuse `_mine_study_c`/
    `_mine_study_d` DIRECTLY via `extra_strata` so Study E's own
    stratification can never silently drift from Study C/D's own
    unconditional pipeline (one code path, not a parallel copy)."""
    dates = _date_range(date_from, date_to)

    def _vol_regime_strata(date_str: str) -> dict[str, str | None]:
        return {
            "vol_regime": _resolve_vol_regime_bucket(
                date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source,
            )
        }

    # ── Component A — overnight-break pipeline (original Study E scope) ──
    records_a: list[AggregationRecord] = []
    # R2-1: same overnight builder as Study A — no "no event" filter.
    missing_a: list[str] = []

    for date_str in dates:
        event, d_snapshots = _build_overnight_event(
            date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, config=config,
            source=source,
        )
        if event is None:
            missing_a.append(date_str)
            continue
        labels = label_overnight_event(event, d_snapshots)
        records_a.append((
            {"opening_vs_on": event.opening_vs_on},
            {k: getattr(labels, k) for k in specs_phase1.OVERNIGHT_OUTCOME_KEYS},
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            _vol_regime_strata(date_str),
        ))

    cells_a = aggregate_boolean_cells(
        records_a, outcome_keys=specs_phase1.OVERNIGHT_OUTCOME_KEYS, min_n=min_n,
        coverage_ok=_coverage_ok(missing_a, dates),
    )

    # ── Component C — Initial Balance extension, vol_regime-stratified ──
    cells_c_raw, missing_c, no_event_c, _ = _mine_study_c(
        date_from=date_from, date_to=date_to, symbol=symbol, cache_dir=cache_dir,
        data_dir=data_dir, min_n=min_n, config=config, source=source,
        extra_strata=_vol_regime_strata,
    )
    # `_mine_study_c` ALSO mines Study C's own precondition-conditional
    # cells (spe-dynamic-conditional-probabilities task 1) — those are
    # `vol_regime`-independent (unaffected by `extra_strata`) and byte-
    # identical to what Study C's OWN book already carries, so Study E only
    # merges in the vol_regime-stratified (or unstratified) BASE cells,
    # never a redundant duplicate of Study C's own conditional cells.
    cells_c = [c for c in cells_c_raw if not c.filters.get("conditional")]

    # ── Component D — gap/half-gap, vol_regime-stratified ──
    cells_d, missing_d, no_event_d, _ = _mine_study_d(
        date_from=date_from, date_to=date_to, symbol=symbol, cache_dir=cache_dir,
        data_dir=data_dir, min_n=min_n, config=config, source=source,
        extra_strata=_vol_regime_strata,
    )

    cells = sorted(cells_a + cells_c + cells_d, key=lambda c: c.cell_key)
    missing_data_days = sorted(set(missing_a) | set(missing_c) | set(missing_d))
    no_event_days = sorted(set(no_event_c) | set(no_event_d))
    return cells, missing_data_days, no_event_days, dates


def _build_ib_event(
    date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str, config: CalendarConfig,
    source: str,
) -> tuple[InitialBalanceEvent | None, list[Snapshot]]:
    d_snapshots = _resolve_day_snapshots(
        date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_snapshots:
        return None, []
    day_start_ms = date_str_to_day_start_ms(date_str)
    event = detect_initial_balance_event(
        date=date_str, day_start_ms=day_start_ms, d_snapshots=d_snapshots, config=config
    )
    return event, d_snapshots


def _mine_study_c(
    *, date_from: str, date_to: str, symbol: str, cache_dir: Path | None, data_dir: str,
    min_n: int, config: CalendarConfig, source: str,
    extra_strata: Callable[[str], dict[str, str | None]] | None = None,
) -> _MinerResult:
    """``extra_strata`` (optional, keyword-only) — Study E (tasks.md batch:
    spe-dynamic-conditional-probabilities) reuses THIS SAME miner to
    stratify Study C's own pipeline by `vol_regime`, passing a callback that
    resolves the extra stratum for a given `date_str`. `_STUDY_MINERS["C"]`
    (Study C's own book) never passes it — defaults to `None`, unchanged
    behavior for every existing caller."""
    dates = _date_range(date_from, date_to)
    records: list[AggregationRecord] = []
    # R2-1: Study C has no "no event" filter — `ib_high <= ib_low` on real
    # 24/7 market data is a genuine degenerate-coverage case, not a
    # legitimate business filter, so `event is None` stays missing_data.
    missing_data_days: list[str] = []
    no_event_days: list[str] = []
    # spe-dynamic-conditional-probabilities — "given IB broke UP first,
    # P(extend 0.5x/1x/1.5x/2x UP); symmetric for DOWN-first". Study C's
    # `direction` (already computed by `label_initial_balance_event`, itself
    # direction-gated no-look-ahead) IS the precondition — no new resolver/
    # event field needed.
    conditional_records: list[ConditionalRecord] = []
    # JD C1 CRITICAL FIX — the SAME (context, outcome_key) as above, but
    # recorded for EVERY valid day regardless of `direction` (a strict
    # superset population) — the honest base for the conditional cell's
    # "dynamic shift" (see `stats/conditional.py`
    # `aggregate_unconditional_same_outcome` docstring). Note this happens
    # to equal Study C's own unstratified base cell (`extend_*x` with no
    # `direction` stratum) — recorded separately here anyway so every study
    # goes through the SAME attach mechanism (uniform, not a fragile
    # cell-key lookup into `base_cells`).
    unconditional_records: list[UnconditionalRecord] = []

    for date_str in dates:
        event, d_snapshots = _build_ib_event(
            date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, config=config,
            source=source,
        )
        if event is None:
            missing_data_days.append(date_str)
            continue
        labels = label_initial_balance_event(event, d_snapshots)
        strata: dict[str, str | None] = {"direction": labels.direction}
        if extra_strata is not None:
            strata.update(extra_strata(date_str))
        records.append((
            {},
            {
                "break_ib": labels.break_ib,
                "extend_0_5x": labels.extend_0_5x,
                "extend_1_0x": labels.extend_1_0x,
                "extend_1_5x": labels.extend_1_5x,
                "extend_2_0x": labels.extend_2_0x,
            },
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            strata,
        ))

        for outcome_key in specs_phase1.INITIAL_BALANCE_EXTEND_OUTCOME_KEYS:
            unconditional_records.append((
                specs_phase1.CONDITIONAL_CONTEXT_IB, outcome_key,
                bool(getattr(labels, outcome_key)),
            ))

        precondition: str | None = None
        break_ts: int | None = None
        if labels.direction == "up":
            precondition = specs_phase1.PRECONDITION_IB_UP_FIRST
            break_ts = event.break_up_ts_ms
        elif labels.direction == "down":
            precondition = specs_phase1.PRECONDITION_IB_DOWN_FIRST
            break_ts = event.break_down_ts_ms
        if precondition is not None:
            for outcome_key in specs_phase1.INITIAL_BALANCE_EXTEND_OUTCOME_KEYS:
                # JD C6 SUGGESTION — populate time_to_touch_min from the
                # extension's own first-touch ts (now retained on
                # `labels.extension_touch_ts_ms`) instead of hardcoding
                # `None`, consistent with Studies A/B.
                touch_ts = labels.extension_touch_ts_ms.get(outcome_key)
                ttt = (
                    (touch_ts - break_ts) / 60_000.0
                    if touch_ts is not None and break_ts is not None
                    else None
                )
                conditional_records.append((
                    specs_phase1.CONDITIONAL_CONTEXT_IB, precondition, outcome_key,
                    bool(getattr(labels, outcome_key)), ttt,
                ))

    base_cells = aggregate_boolean_cells(
        records, outcome_keys=specs_phase1.INITIAL_BALANCE_OUTCOME_KEYS, min_n=min_n,
        coverage_ok=_coverage_ok(missing_data_days, dates),
    )
    unconditional_by_key = aggregate_unconditional_same_outcome(
        unconditional_records, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates),
    )
    conditional_cells = aggregate_conditional_cells(
        conditional_records, min_n=min_n, coverage_ok=_coverage_ok(missing_data_days, dates),
        unconditional=unconditional_by_key,
    )
    cells = base_cells + conditional_cells
    return cells, missing_data_days, no_event_days, dates


def _build_gap_event(
    date_str: str, *, symbol: str, cache_dir: Path | None, data_dir: str, config: CalendarConfig,
    source: str,
) -> tuple[GapEvent | None, list[Snapshot], str | None]:
    """Returns ``(event, d_snapshots, skip_reason)`` — R2-1 (CRITICAL):
    ``skip_reason`` is ``None`` when ``event`` was produced, else
    ``"missing_data"`` or ``"no_event"`` (``events.detector.
    classify_gap_skip_reason`` — distinguishes true data absence from a
    COMPLETE day where the gap epsilon simply didn't fire, e.g. NO_GAP)."""
    d_snapshots = _resolve_day_snapshots(
        date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_snapshots:
        return None, [], "missing_data"
    prior_date_str = _prior_date(date_str)
    d_minus_1_snapshots = _resolve_day_snapshots(
        prior_date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source
    )
    if not d_minus_1_snapshots:
        return None, d_snapshots, "missing_data"
    event = detect_gap_event(
        date=date_str, d_minus_1_snapshots=d_minus_1_snapshots, d_snapshots=d_snapshots,
        config=config,
    )
    if event is None:
        reason = classify_gap_skip_reason(
            date=date_str, d_minus_1_snapshots=d_minus_1_snapshots, d_snapshots=d_snapshots,
            config=config,
        )
        return None, d_snapshots, reason
    return event, d_snapshots, None


def _mine_study_d(
    *, date_from: str, date_to: str, symbol: str, cache_dir: Path | None, data_dir: str,
    min_n: int, config: CalendarConfig, source: str,
    extra_strata: Callable[[str], dict[str, str | None]] | None = None,
) -> _MinerResult:
    """``extra_strata`` (optional, keyword-only) — Study E reuses THIS SAME
    miner to stratify Study D's own pipeline by `vol_regime` (see
    `_mine_study_c`'s matching docstring). `_STUDY_MINERS["D"]` never passes
    it — defaults to `None`, unchanged behavior for every existing caller."""
    dates = _date_range(date_from, date_to)
    records: list[AggregationRecord] = []
    # R2-1 (CRITICAL): a NO_GAP day (complete data, gap epsilon didn't
    # fire) is a `no_event_day` — it must NEVER feed the DEGRADED/
    # INSUFFICIENT_DATA coverage gate the way a `missing_data_day` does.
    missing_data_days: list[str] = []
    no_event_days: list[str] = []

    for date_str in dates:
        event, d_snapshots, skip_reason = _build_gap_event(
            date_str, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, config=config,
            source=source,
        )
        if event is None:
            if skip_reason == "no_event":
                no_event_days.append(date_str)
            else:
                missing_data_days.append(date_str)
            continue
        labels = label_gap_event(event, d_snapshots)
        strata: dict[str, str | None] = {}
        if extra_strata is not None:
            strata.update(extra_strata(date_str))
        records.append((
            {"opening_type": event.opening_type},
            {"touch_gap": labels.touch_gap, "touch_half_gap": labels.touch_half_gap},
            {"mfe": labels.mfe_bps, "mae": labels.mae_bps, "ttt": labels.time_to_first_touch_min},
            strata,
        ))

    cells = aggregate_boolean_cells(
        records, outcome_keys=specs_phase1.GAP_OUTCOME_KEYS, min_n=min_n,
        coverage_ok=_coverage_ok(missing_data_days, dates),
    )
    return cells, missing_data_days, no_event_days, dates


def _mine_study_f(
    *, date_from: str, date_to: str, symbol: str, cache_dir: Path | None, data_dir: str,
    min_n: int, config: CalendarConfig, source: str,
) -> _MinerResult:
    # Study F reads klines directly regardless of `source` (Decision J proof
    # — always klines-direct, no cache, unaffected by the Batch 8 pivot).
    del cache_dir, config, source
    from backend.probability.studies import seasonal

    klines = seasonal.load_klines_1m_fn(date_from, date_to, symbol=symbol, data_dir=data_dir)
    daily = seasonal.klines_to_daily_returns(klines)
    hourly = seasonal.klines_to_hourly_returns(klines)

    records: list[AggregationRecord] = []
    for d in daily:
        outcomes = {specs_phase1.OUTCOME_HIT_RATE_POSITIVE: d.return_bps > 0}
        descriptives = {"mfe": d.return_bps, "mae": None, "ttt": None}
        records.append((
            {"bucket_type": seasonal.BUCKET_MONTH, "bucket_value": f"{d.month:02d}"},
            outcomes, descriptives, {"year": str(d.year)},
        ))
        records.append((
            {"bucket_type": seasonal.BUCKET_WEEKDAY, "bucket_value": str(d.weekday)},
            outcomes, descriptives, {"year": str(d.year)},
        ))

    for h in hourly:
        records.append((
            {"bucket_type": seasonal.BUCKET_HOUR, "bucket_value": f"{h.hour:02d}"},
            {specs_phase1.OUTCOME_HIT_RATE_POSITIVE: h.return_bps > 0},
            {"mfe": h.return_bps, "mae": None, "ttt": None},
            {},
        ))

    cells = aggregate_boolean_cells(
        records, outcome_keys=specs_phase1.SEASONAL_OUTCOME_KEYS, min_n=min_n
    )
    dates = [d.date for d in daily]
    return cells, [], [], dates


_STUDY_MINERS: dict[str, _Miner] = {
    "B": _mine_study_b,
    "A": _mine_study_a,
    "C": _mine_study_c,
    "D": _mine_study_d,
    "E": _mine_study_e,
    "F": _mine_study_f,
}


def _compute_code_hash(study_id: str, calendar_config: CalendarConfig, source: str) -> str:
    """Deterministic code-version hash — hashes this study's own
    runner/event/outcome/feature module sources, its ``calendar_config``
    (a config override changes mined results, so it must change the
    ``book_id`` too — spec.md "Calendar override changes windows"), its
    ``source`` (Batch 8 pivot — a klines-only book and a klines+flow book
    over the SAME date range must never silently collide under the same
    ``book_id``, same rationale as the calendar-override fold-in), plus its
    registered ``StudyDefinition`` version (design.md Decision D)."""
    study = studies_registry.get_study(study_id)
    h = hashlib.sha256()
    h.update(study_id.encode("utf-8"))
    if study is not None:
        h.update(study.version.encode("utf-8"))
    h.update(json.dumps(calendar_config.to_dict(), sort_keys=True).encode("utf-8"))
    # Study F ignores `source` entirely (always klines-direct, Decision J) —
    # fold in a fixed label so F's `book_id` never varies with a caller's
    # `source` choice that had zero effect on what was actually mined.
    h.update(("klines_direct" if study_id == "F" else source).encode("utf-8"))
    for path in _STUDY_HASHED_FILES.get(study_id, (_RUNNER_FILE,)):
        try:
            h.update(path.read_bytes())
        except OSError:
            continue
    return h.hexdigest()[:16]


# R2-7 — order-flow feature keys that are STRUCTURALLY unavailable when
# `source="klines"` (no cache touched at all, Batch 8 pivot honesty note).
_ORDER_FLOW_FEATURE_KEYS = frozenset({"volume_5m_zscore", "delta_history_5m"})


def _compute_feature_hash(study_id: str, source: str) -> str:
    """Hash of the set of cache/klines keys this study consumes — changes
    if the study starts reading a different feature contract.

    R2-7 (``source``-aware): Study B's feature contract nominally includes
    the order-flow confirmation keys (``volume_5m_zscore``/
    ``delta_history_5m``), but those are STRUCTURALLY unavailable when
    ``source="klines"`` (no cache is ever touched in that mode — see
    ``_SOURCE_HONESTY_NOTES[SOURCE_KLINES]``). Excluding them from the hash
    in that mode makes ``feature_hash`` describe the features the book
    ACTUALLY consumes, instead of claiming a feature contract that mode
    structurally can never satisfy."""
    keys = _STUDY_FEATURE_KEYS.get(study_id, ())
    if source == SOURCE_KLINES:
        keys = tuple(k for k in keys if k not in _ORDER_FLOW_FEATURE_KEYS)
    payload = json.dumps(sorted(keys)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _compute_data_fingerprint(
    missing_data_days: list[str], no_event_days: list[str], cells: list[Cell]
) -> str:
    """R2-3: short fingerprint of the ACTUALLY mined data (not just the
    requested code/config/range) — folded into ``book_id`` so a legitimate
    re-run over the SAME ``[date_from, date_to]`` window against NEW
    underlying data (e.g. ``klines_1m`` backfilled after an earlier partial
    build) produces a DISTINCT ``book_id`` instead of colliding with
    ``BookImmutabilityError`` against the old book's now-stale content.

    Deterministic: an IDENTICAL rebuild (same missing/no-event days, same
    cell samples) yields the SAME fingerprint — Decision D determinism is
    unaffected; only a genuinely DIFFERENT mined outcome changes it."""
    payload = {
        "missing_data_days": sorted(missing_data_days),
        "no_event_days": sorted(no_event_days),
        "cells": sorted(
            (
                (c.cell_key, c.n, c.outcomes.n_success, c.status)
                for c in cells
            ),
            key=lambda row: row[0],
        ),
    }
    blob = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:8]


_SOURCE_HONESTY_NOTES: dict[str, str] = {
    SOURCE_KLINES: (
        "data source: klines_1m (PRIMARY spine, Batch 8 pivot) — prior-day "
        "VAH/VAL/VPOC derived from klines typical-price binning "
        "(VolumeProfileCalculator.seed_trade_based), an APPROXIMATION of the "
        "tick-exact Cribado VP (50/50 buy/sell split, no true order-flow). "
        "Order-flow confirmation (volume_z/delta_z) is UNAVAILABLE in this "
        "mode — pass source=\"klines+flow\" to opt in where the range is "
        "also Cribado-cached."
    ),
    SOURCE_KLINES_FLOW: (
        "data source: klines_1m (PRIMARY spine) + Cribado-cache order-flow "
        "ENRICHMENT where a day is also cached (tick-exact VAH/VAL/VPOC + "
        "volume_z/delta_z confirmation buckets); days without cache "
        "coverage fall back to the klines-derived approximation, never "
        "fabricated."
    ),
    SOURCE_CACHE: (
        "data source: Cribado cache ONLY (legacy pre-pivot mode) — "
        "tick-exact VAH/VAL/VPOC; days without cache coverage are honestly "
        "skipped (INSUFFICIENT_DATA), no klines fallback for the day's own "
        "OHLC bars in this mode."
    ),
}


def _build_session_va_book(*, study: Any, date_from: str, date_to: str, symbol: str,
                           cache_dir: Path | None, data_dir: str, min_n: int,
                           config: CalendarConfig, source: str) -> ProbabilityBook:
    from backend.probability.events.session_va import daily_evidence, post_touch_evidence
    from backend.probability.session_va_book import SessionVAStats
    from backend.probability.studies.session_va import build_direction_study, build_post_touch_study

    evidence = []
    for day in _date_range(date_from, date_to):
        prior = _resolve_d_minus_1_snapshots(_prior_date(day), symbol=symbol, cache_dir=cache_dir,
                                              data_dir=data_dir, source=source)
        snapshots = _resolve_day_snapshots(day, symbol=symbol, cache_dir=cache_dir,
                                           data_dir=data_dir, source=source)
        # A partial prior day must never masquerade as its finalized profile.
        # The existing cache fallback represents its resolved VP at end-1ms.
        boundary = date_str_to_day_start_ms(day)
        fallback = (source == SOURCE_CACHE and len(prior) == 1 and prior[0][0] == boundary - 1
                    and set(prior[0][1]) == {'vah_1D', 'val_1D', 'vpoc_1D'})
        if prior and max(ts for ts, _ in prior) != boundary and not fallback:
            prior = []
        evidence.append(daily_evidence(date=day, prior_snapshots=prior, snapshots=snapshots))
    detail = SessionVAStats(
        provenance={
            'source': source, 'method': 'nearest_midpoints_v1',
            'profile_inputs': {'klines': 'klines_typical_price_approximation',
                               'cache': 'cache_or_klines_fallback',
                               'klines+flow': 'klines_with_optional_cache'}[source],
            'timeframe_quality': '5m_ohlc_close_stamped_intrabar_order_unknown',
        },
        direction=build_direction_study(evidence, min_n=min_n),
        post_touch=build_post_touch_study([post_touch_evidence(day) for day in evidence], min_n=min_n),
    )
    live_vp = _resolve_live_prior_day_vp(date_to, symbol=symbol, cache_dir=cache_dir,
                                         data_dir=data_dir, source=source)
    code_hash = _compute_code_hash('G', config, source)
    feature_hash = _compute_feature_hash('G', source)
    data_range = f'{date_from}_{date_to}'
    # The standard cell fingerprint cannot represent detailed yearly counts.
    # Include the complete serialized detail and VP to protect immutability.
    fingerprint = hashlib.sha256(json.dumps(
        {'detail': detail.to_dict(), 'vp': live_vp.to_dict() if live_vp else None},
        sort_keys=True, separators=(',', ':'), allow_nan=False,
    ).encode()).hexdigest()[:8]
    return ProbabilityBook(
        book_id=f'G__{data_range}__{code_hash[:8]}__{fingerprint}', study_id='G',
        study_version=study.version, symbol=symbol.upper(), built_at=f'{date_to}T23:59:59+00:00',
        data_range=data_range, code_hash=code_hash, feature_hash=feature_hash,
        calendar_config=config.to_dict(), min_n=min_n, cells=[],
        global_notes=[_SOURCE_HONESTY_NOTES[source]], live_prior_day_vp=live_vp,
        session_va=detail,
    )


def _session_levels(day, *, symbol, cache_dir, data_dir, source):
    """Finalized prior-day VA levels for an H/I session day, or {}."""
    prior = _resolve_d_minus_1_snapshots(_prior_date(day), symbol=symbol, cache_dir=cache_dir,
                                         data_dir=data_dir, source=source)
    boundary = date_str_to_day_start_ms(day)
    fallback = (source == SOURCE_CACHE and len(prior) == 1 and prior[0][0] == boundary - 1
                and set(prior[0][1]) == {'vah_1D', 'val_1D', 'vpoc_1D'})
    if prior and max(ts for ts, _ in prior) != boundary and not fallback:
        prior = []
    return max(prior, key=lambda x: x[0])[1] if prior else {}


def _load_session_frame(day, *, symbol, data_dir):
    try:
        return klines_spine.load_klines_1m_fn(day, day, symbol=symbol, data_dir=data_dir)
    except Exception:
        return None


def _build_session_states_book(*, study, date_from, date_to, symbol, cache_dir, data_dir, min_n, config, source):
    from backend.probability.events.session_states import samples_for_day

    dates = _date_range(date_from, date_to)
    counts = {'requested': len(dates), 'complete': 0, 'missing_context': 0, 'missing_data': 0}
    samples = []
    for day in dates:
        levels = _session_levels(day, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source)
        frame = _load_session_frame(day, symbol=symbol, data_dir=data_dir)
        classification, rows = samples_for_day(day, frame, levels)
        counts[classification] += 1
        samples.extend(rows)
    return _session_states_book_from(study=study, date_from=date_from, date_to=date_to, symbol=symbol,
        cache_dir=cache_dir, data_dir=data_dir, min_n=min_n, config=config, source=source,
        counts=counts, samples=samples)


def _session_states_book_from(*, study, date_from, date_to, symbol, cache_dir, data_dir, min_n, config, source,
                              counts, samples):
    from backend.probability.session_states_book import SessionStatesStats
    from backend.probability.studies.session_states import aggregate_samples

    detail = SessionStatesStats(
        provenance={'source': source, 'method': 'close_5m_locations_v1',
                    'profile_inputs': {'klines': 'klines_typical_price_approximation',
                        'cache': 'cache_or_klines_fallback', 'klines+flow': 'klines_with_optional_cache'}[source],
                    'block_hours': 6}, counts=counts, cells=aggregate_samples(samples, min_n))
    live_vp = _resolve_live_prior_day_vp(date_to, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source)
    code_hash = _compute_code_hash('H', config, source)
    feature_hash = _compute_feature_hash('H', source)
    data_range = f'{date_from}_{date_to}'
    fingerprint = hashlib.sha256(json.dumps({'detail': detail.to_dict(), 'vp': live_vp.to_dict() if live_vp else None, 'min_n': min_n},
        sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()[:8]
    return ProbabilityBook(book_id=f'H__{data_range}__{code_hash[:8]}__{fingerprint}', study_id='H',
        study_version=study.version, symbol=symbol.upper(), built_at=f'{date_to}T23:59:59+00:00',
        data_range=data_range, code_hash=code_hash, feature_hash=feature_hash, calendar_config=config.to_dict(),
        min_n=min_n, cells=[], global_notes=[_SOURCE_HONESTY_NOTES[source]], live_prior_day_vp=live_vp,
        session_states=detail)


def _build_session_null_book(*, study, date_from, date_to, symbol, cache_dir, data_dir, min_n, config, source,
                             seed, variant, k, placebo_seed):
    """Study I: H samples beside a level-blind bootstrap of earlier real 5-minute bars."""
    from backend.probability.events.session_null import (
        MIN_POOL_DAYS, PLACEBO_REFERENCE, POOL_WINDOW_DAYS, VOL_BARS, log_bars, placebo_levels, simulate_null,
        slot_volatilities,
    )
    from backend.probability.events.session_states import complete_day_bars, day_samples, parse_levels
    from backend.probability.session_null_book import SessionNullStats
    from backend.probability.studies.session_null import SIGNIFICANCE_Q, aggregate_null

    if variant not in ('M1', 'M2', 'M3', 'M4') or type(k) is not int or k < 1:
        raise ValueError('build_book: study I needs null_variant M1|M2|M3|M4 and a positive null_k')
    if placebo_seed is not None and type(placebo_seed) is not int:
        raise ValueError('build_book: null_placebo_seed must be an integer or None')
    dates = _date_range(date_from, date_to)
    targets = set(dates)
    first = date.fromisoformat(date_from) - timedelta(days=POOL_WINDOW_DAYS + 1)
    history = {}  # day -> (log bars, closes) for complete earlier days only
    counts = {'requested': len(dates), 'complete': 0, 'missing_context': 0, 'missing_data': 0}
    h_samples, rows = [], []
    samples = unavailable = 0
    for current in _date_range(first.isoformat(), date_to):
        frame = _load_session_frame(current, symbol=symbol, data_dir=data_dir)
        if current in targets:
            levels = _session_levels(current, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source)
            classification, bars, h_rows = day_samples(current, frame, levels)
            counts[classification] += 1
            h_samples.extend((key, block, year, observed) for _, key, block, year, observed in h_rows)
            used = parse_levels(levels)
            if classification == 'complete':
                null_rows = h_rows
                if placebo_seed is not None:
                    used = placebo_levels(used, current, placebo_seed)
                    shifted = {'val_1D': used[0], 'vpoc_1D': used[1], 'vah_1D': used[2]}
                    _, bars, null_rows = day_samples(current, frame, shifted)
                closes = np.array([v['ohlcv_5m_close'] for _, v in bars])
                previous = history.get((date.fromisoformat(current) - timedelta(days=1)).isoformat())
                vols = slot_volatilities(closes, previous[1] if previous else None)
                window = [(date.fromisoformat(current) - timedelta(days=j)).isoformat()
                          for j in range(1, POOL_WINDOW_DAYS + 1)]
                pool_days = [d for d in window if d in history]
                for slot, key, block, year, observed in null_rows:
                    samples += 1
                    chosen = pool_days
                    pool_vols = recent = None
                    if variant in ('M2', 'M4'):
                        chosen = [d for d in pool_days if np.isfinite(history[d][2][slot])]
                        pool_vols = [history[d][2][slot] for d in chosen]
                        recent = float(vols[slot]) if np.isfinite(vols[slot]) else None
                    shares = None
                    if len(chosen) >= MIN_POOL_DAYS:
                        shares = simulate_null(np.stack([history[d][0] for d in chosen]), pool_dates=chosen,
                            day=current, block=block, state=key, slot=slot, start=float(closes[slot]), levels=used,
                            variant=variant, k=k, seed=seed, recent_vol=recent, pool_vols=pool_vols)
                    if shares is None:
                        unavailable += 1
                        continue
                    rows.append((key, block, year, observed, shares))
        loaded = complete_day_bars(current, frame)
        if loaded is not None:
            bars = loaded[1]
            closes = np.array([v['ohlcv_5m_close'] for _, v in bars])
            previous = history.get((date.fromisoformat(current) - timedelta(days=1)).isoformat())
            history[current] = (log_bars(bars), closes, slot_volatilities(closes, previous[1] if previous else None))
        stale = (date.fromisoformat(current) - timedelta(days=POOL_WINDOW_DAYS + 1)).isoformat()
        history.pop(stale, None)
    cells, tested, significant = aggregate_null(rows, min_n, k)
    h_book = _session_states_book_from(study=studies_registry.get_study('H'), date_from=date_from, date_to=date_to,
        symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, min_n=min_n, config=config, source=source,
        counts=dict(counts), samples=h_samples)
    detail = SessionNullStats(
        provenance={'source': source, 'method': 'bootstrap_5m_bars_v1', 'variant': variant, 'k': k, 'seed': seed,
                    'pool_window_days': POOL_WINDOW_DAYS, 'min_pool_days': MIN_POOL_DAYS, 'vol_bars': VOL_BARS,
                    'placebo_seed': placebo_seed, 'placebo_reference': PLACEBO_REFERENCE.get(variant),
                    'significance_q': SIGNIFICANCE_Q, 'block_hours': 6,
                    'h_reference_book_id': h_book.book_id},
        counts={**counts, 'samples': samples, 'null_unavailable': unavailable,
                'tested_cells': tested, 'significant_cells': significant},
        cells=cells)
    code_hash = _compute_code_hash('I', config, source)
    feature_hash = _compute_feature_hash('I', source)
    data_range = f'{date_from}_{date_to}'
    fingerprint = hashlib.sha256(json.dumps({'detail': detail.to_dict(), 'min_n': min_n},
        sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()[:8]
    return ProbabilityBook(book_id=f'I__{data_range}__{code_hash[:8]}__{fingerprint}', study_id='I',
        study_version=study.version, symbol=symbol.upper(), built_at=f'{date_to}T23:59:59+00:00',
        data_range=data_range, code_hash=code_hash, feature_hash=feature_hash, calendar_config=config.to_dict(),
        min_n=min_n, cells=[], global_notes=[_SOURCE_HONESTY_NOTES[source]], live_prior_day_vp=None,
        session_null=detail)


def build_book(
    *,
    study_id: str,
    date_from: str,
    date_to: str,
    seed: int,
    symbol: str = "btcusdt",
    min_n: int = 50,
    cache_dir: Path | None = None,
    data_dir: str = "data",
    calendar_config: CalendarConfig | None = None,
    source: str = SOURCE_KLINES,
    null_variant: str = 'M4',
    null_k: int = 200,
    null_placebo_seed: int | None = None,
) -> ProbabilityBook:
    """Mine ``study_id`` over ``[date_from, date_to]`` into a
    ``ProbabilityBook`` (design.md §4 "Offline mine -> book").

    Deterministic: no wall-clock, ``np.random.SeedSequence(seed).spawn``
    per study (Decision D), stable sorts throughout. Never raises on
    missing/partial cache/klines coverage — days without enough data are
    skipped and recorded in ``global_notes``, never silently fabricated
    (spec.md "Honest Data-Absence Handling").

    ``calendar_config`` overrides the default session/calendar windows
    (spec.md "Calendar override changes windows", e.g.
    ``CalendarConfig(ib_minutes=30)`` for Study C) — defaults to
    ``CalendarConfig()`` (UTC day, IB=60m, overnight=8h) when omitted.

    ``source`` (Batch 8 owner-approved design pivot — design.md §2 Decision
    B REVISED) selects WHERE each day's data comes from:

      - ``"klines"`` (**DEFAULT**): ``klines_1m`` is the PRIMARY spine —
        mirrors the reference author's OHLC-only method, never touches the
        Cribado cache. A full book can be built from klines ALONE, no tick
        cache required.
      - ``"klines+flow"``: klines is still the spine; OPTIONALLY enriched
        with tick-exact Cribado order-flow/VP where a day is also cached.
      - ``"cache"``: legacy pre-pivot Cribado-cache-only path, kept for
        backward compatibility.
    """
    if source not in _VALID_SOURCES:
        raise ValueError(
            f"build_book: source={source!r} must be one of {sorted(_VALID_SOURCES)}"
        )

    study = studies_registry.get_study(study_id)
    if study is None:
        raise ValueError(
            f"build_book: unknown study_id={study_id!r} — is it registered "
            "(backend.probability.studies.__init__ imports every shipped "
            "study module for its registration side effect)?"
        )

    if study_id == 'I':
        klines_spine.clear_memo()
        return _build_session_null_book(study=study, date_from=date_from, date_to=date_to,
            symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, min_n=min_n,
            config=calendar_config or CalendarConfig(), source=source, seed=seed,
            variant=null_variant, k=null_k, placebo_seed=null_placebo_seed)

    if study_id == 'H':
        klines_spine.clear_memo()
        return _build_session_states_book(study=study, date_from=date_from, date_to=date_to,
            symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, min_n=min_n,
            config=calendar_config or CalendarConfig(), source=source)

    if study_id == 'G':
        klines_spine.clear_memo()
        return _build_session_va_book(
            study=study, date_from=date_from, date_to=date_to, symbol=symbol,
            cache_dir=cache_dir, data_dir=data_dir, min_n=min_n,
            config=calendar_config or CalendarConfig(), source=source,
        )

    miner = _STUDY_MINERS.get(study_id)
    if miner is None:
        raise ValueError(f"build_book: no miner registered for study_id={study_id!r}")

    config = calendar_config or CalendarConfig()

    # R2-5 — clear the per-build-run klines memo caches at the START of
    # every build, so a fresh build never reuses a PREVIOUS build's
    # (possibly monkeypatched, in tests) cached day data.
    klines_spine.clear_memo()

    # Per-study RNG stream (Decision D) — reserved for a future bootstrap-CI
    # cell; every Phase 1 study's cells are Wilson-only (no draws), but the
    # seeded stream is threaded through for parity with
    # `backend_nautilus/analysis/runner.py`'s per-study seeding convention.
    np.random.SeedSequence(seed).spawn(1)[_RNG_STREAM_INDEX]

    # R2-1: `missing_data_days` (true data absence) vs `no_event_days`
    # (complete data, the study's own trigger/filter simply didn't fire —
    # e.g. Study D's NO_GAP) are now tallied SEPARATELY by every miner.
    cells, missing_data_days, no_event_days, dates = miner(
        date_from=date_from, date_to=date_to, symbol=symbol, cache_dir=cache_dir,
        data_dir=data_dir, min_n=min_n, config=config, source=source,
    )

    code_hash = _compute_code_hash(study_id, config, source)
    feature_hash = _compute_feature_hash(study_id, source)
    # R2-3: fold a fingerprint of the ACTUALLY mined data into `book_id` so
    # a legitimate re-run over the SAME window against NEW underlying data
    # never collides with `BookImmutabilityError` against a stale book.
    data_fingerprint = _compute_data_fingerprint(missing_data_days, no_event_days, cells)
    data_range = f"{date_from}_{date_to}"
    book_id = f"{study_id}__{data_range}__{code_hash[:8]}__{data_fingerprint}"

    if study_id == "F":
        # Study F always reads klines directly, regardless of `source`
        # (Decision J) — its own honesty note, never the cache/enrichment
        # framing of the other studies.
        global_notes: list[str] = [
            "data source: klines_1m (direct, always — Study F never touches "
            "the Cribado cache regardless of `source`, Decision J)."
        ]
    else:
        global_notes = [_SOURCE_HONESTY_NOTES[source]]
    if missing_data_days:
        global_notes.append(
            f"{len(missing_data_days)}/{len(dates)} day(s) skipped "
            f"(INSUFFICIENT_DATA coverage): {', '.join(sorted(missing_data_days))}"
        )
    if no_event_days:
        # R2-1 — NEVER phrased as data absence: this is a NORMAL count of
        # days with complete data where the study's own trigger/filter
        # simply didn't fire (excluded from the event population).
        global_notes.append(
            f"{len(no_event_days)}/{len(dates)} day(s) had no qualifying "
            f"{study_id} event (normal — excluded from the event population, "
            f"NOT data absence): {', '.join(sorted(no_event_days))}"
        )

    live_prior_day_vp = _resolve_live_prior_day_vp(
        date_to, symbol=symbol, cache_dir=cache_dir, data_dir=data_dir, source=source,
    )

    return ProbabilityBook(
        book_id=book_id,
        study_id=study_id,
        study_version=study.version,
        symbol=symbol.upper(),
        built_at=f"{date_to}T23:59:59+00:00",
        data_range=data_range,
        code_hash=code_hash,
        feature_hash=feature_hash,
        calendar_config=config.to_dict(),
        min_n=min_n,
        cells=cells,
        global_notes=global_notes,
        live_prior_day_vp=live_prior_day_vp,
    )
