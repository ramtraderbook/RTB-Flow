"""OITrackerActor — NautilusTrader Actor that drives OITracker from parquet OI history.

Fase 2 Lote 2: ports OI tracking from master to Nautilus Actor.

Design:
- OITracker is the single source of truth (copied verbatim from master, 1 import edit).
- OITrackerActor is standalone (NOT BaseAccumulatorActor) — drives OI from parquet, not REST.
- On on_start(): seeds all 3 deques from OILookup (7d of parquet data).
- On each on_trade_tick(): computes 5m period_start, checks if new OI sample, publishes 12 keys.
- 5m cadence matches OILookup granularity (floor snapping).
- Parity reference: old OITracker fed with OILookup injection (NOT master backtester whose
  _history_short is always empty in backtest).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick, DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.oi_lookup import OILookup
from backend_nautilus.indicators.general.open_interest import (
    OITracker,
    LONG_HISTORY_SIZE,
    WEEK_HISTORY_SIZE,
    SHORT_HISTORY_SIZE,
    LONG_SAMPLE_INTERVAL,
)
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

INSTRUMENT_ID_STR = "BTCUSDT-PERP.BINANCE"

# 5-minute bucket size in ms
_5M_MS = 300_000


def _resample_to_interval(
    sorted_entries: list[tuple[int, float]], interval_ms: int,
) -> list[tuple[int, float]]:
    """Simulate the RUNTIME sampling rule for `_history_week`/`_history_long`.

    FIX D (G3 follow-up): the previous implementation kept the LAST 5m entry
    per epoch-aligned `interval_ms` bucket (`ts // interval_ms`) — a
    systematically DIFFERENT sample set than what `on_trade_tick()` actually
    produces at runtime. Runtime uses a ROLLING rule seeded at
    `last_appended_ts = 0`: walk entries ascending, and append the first
    sample where `ts - last_appended_ts >= interval_ms` (see
    `OITrackerActor.on_trade_tick`, `ts_ms - self._oi_tracker._last_long_sample_ts_ms
    >= LONG_SAMPLE_INTERVAL * 1000`). Epoch-aligned bucketing and a rolling
    "at least interval_ms since last append" rule pick DIFFERENT timestamps
    whenever entries don't land exactly on `interval_ms` boundaries — so the
    seeded deque could diverge from what a continuous runtime would have
    stored, corrupting `oi_percentile_week`/`oi_change_*` on the WITH-data
    seed range.

    This walk applies the same rolling rule offline over historical entries
    instead of live ticks, so the seeded deque closely approximates what a
    continuously-running actor would have accumulated. Two bounded, one-time,
    seed-only residuals remain (not corrected here): (a) the seed resets
    `last_appended_ts = 0` at the window start, whereas an actor already
    running before the window would enter it mid-cycle (up to one interval of
    phase offset); (b) runtime samples at first-tick timestamps (>= period
    start), while the seed uses the 5m-aligned OI-entry timestamps, so
    tick-arrival jitter can pick an adjacent sample. Both are single-sample
    boundary effects, not a systematic cadence divergence like the old
    epoch-aligned bucketing.

    `sorted_entries` must already be sorted ascending by timestamp.
    """
    if not sorted_entries:
        return []
    result: list[tuple[int, float]] = []
    last_appended_ts = 0
    for ts, oi in sorted_entries:
        if ts - last_appended_ts >= interval_ms:
            result.append((ts, oi))
            last_appended_ts = ts
    return result


class OITrackerActor(Actor):
    """Standalone Actor that drives OITracker from parquet OI history.

    Key behavioral invariants:
    - Seeds _history_week (336 floats), _history_long (48 dicts), _history_short (30 dicts)
      from OILookup data covering 7 days before date_from.
    - On each tick: computes 5m period_start_ms; if new period, pulls OI from OILookup,
      pushes to all 3 deques, and re-computes + publishes all 12 indicators.
    - Parity: compare against OITracker fed with OILookup injection, NOT master backtester
      (whose _history_short is always empty in backtest = degenerate 0.0).

    B5 — ACCEPTED RESIDUAL (documentation-only, NOT fixed here — see
    `_compute_indicators`'s `oi_trend_1h` block below for the mechanics):
    `SHORT_HISTORY_SIZE` (imported from `open_interest.py`, =60) was sized
    for a 60s sampling cadence (60 samples -> 1h of coverage for
    `oi_trend_1h`). In BACKTEST, `on_trade_tick()` only pushes a new
    `_history_short` sample once per 5m `OILookup` boundary (the only
    granularity the parquet data has) — so the 1h `_window_by_timestamp`
    lookback in `_compute_indicators` sees ~12 samples, not 60, spread
    identically across the same 1h span (fewer, evenly-spaced points, not a
    shorter span). In LIVE, `inject_oi_live()` is driven by a 60s REST poll
    (`OI_POLL_INTERVAL_S`/`_POLL_INTERVAL_S` = 60 in run_live_nautilus.py)
    but shares the SAME `_current_period_ms` 5m-boundary gate with
    `on_trade_tick()` (which also runs concurrently in live, subscribed to
    the live trade-tick stream) — so live's actual `_history_short` push
    cadence/timing is not a clean, deterministic 60s-vs-5m split; it can
    additionally be starved or timing-jittered depending on which of the
    two call sites (trade-tick-driven period advance vs REST-poll-driven
    injection) wins the race to advance `_current_period_ms` for a given 5m
    window. NET EFFECT: `oi_trend_1h`'s sample DENSITY (not the 1h WINDOW
    itself, which is timestamp-based and correct in both modes) plausibly
    differs between backtest and live. Aligning the two cadences was
    deliberately NOT attempted here — it risks introducing a NEW, less
    well-understood divergence (see CLAUDE.md Fidelity: only touch the
    single shared code path, not per-mode branches) — this residual is
    called out explicitly instead so it isn't mistaken for full fidelity.
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        date_from_ms: int = 0,
        symbol: str = "btcusdt",
    ) -> None:
        super().__init__()
        self._registry = registry
        self._data_dir = Path(data_dir)
        self._date_from_ms = date_from_ms
        self._symbol = symbol

        # Initialize OITracker without REST client (backtest mode)
        self._oi_tracker = OITracker(rest_client=None)

        # OILookup built at init (needed for both seed and per-tick lookup)
        self._oi_lookup = OILookup(data_dir=self._data_dir, symbol=self._symbol)

        self._instrument_id = InstrumentId.from_str(INSTRUMENT_ID_STR)

        # Track current 5m period to detect new periods
        self._current_period_ms: int = 0

        # Rate-limit the "missing OI data" warning: emit once per contiguous
        # gap, not once per tick (FIX A/G1 - graceful degradation). FIX H:
        # unlike OISignalsActor, this actor has NO per-timeframe dimension —
        # it tracks a single 5m-cadence OI period per instance — so a plain
        # bool flag is exact here (per-actor == per-gap, no cross-TF
        # ambiguity to worry about).
        self._warned_missing_oi: bool = False

        # FIX 2 (data-layer re-audit, idempotency guard): engine_runner.py
        # calls `_seed_from_oi_lookup()` manually right after construction
        # (pre-warm before the engine starts), AND `on_start()` calls it
        # again when the Nautilus engine actually starts the actor. Neither
        # call clears the deques first, so without this guard the seed data
        # gets appended TWICE. Percentile/trend calculations are mostly
        # duplication-invariant, EXCEPT the `len(week_vals) >= 10` gate for
        # `oi_percentile_week` can flip at the under-seed boundary (5-9 real
        # entries -> single-seed None vs double-seed a value). Guard ensures
        # the seed runs exactly once regardless of call order/count.
        self._seeded: bool = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self.subscribe_trade_ticks(self._instrument_id)
        self._seed_from_oi_lookup()

    def _seed_from_oi_lookup(self) -> None:
        """Pre-fill OITracker deques from OILookup (7d before date_from_ms).

        Replicates the concept of OITracker.seed_from_history() but uses
        parquet data instead of REST API calls. Fills:
        - _history_week: up to WEEK_HISTORY_SIZE (336) floats, all 5m OI values
          sorted ascending up to date_from_ms
        - _history_long: last LONG_HISTORY_SIZE (48) entries as dicts
        - _history_short: last SHORT_HISTORY_SIZE (30) entries (5m granularity)
        - _last_long_sample_ts_ms: timestamp of last _history_long entry
        - _last_week_feed_ts_ms: same

        If OILookup is empty (no parquet files), all deques remain empty.
        """
        # FIX 2: idempotency guard — set unconditionally at the very top so
        # a second call (on_start() after a manual pre-warm call, or vice
        # versa) is always a no-op. Both callers use the same OILookup/data,
        # so a cold/empty first call permanently guarding the deques is
        # fine — a real seed was never available to begin with.
        if self._seeded:
            return
        self._seeded = True

        if not self._oi_lookup.map:
            logger.warning("OITrackerActor: OILookup is empty, deques will start cold.")
            return

        # Determine seed window: 7 days before date_from_ms
        # If date_from_ms == 0, use all available data
        if self._date_from_ms > 0:
            seed_end_ms = self._date_from_ms
            seed_start_ms = seed_end_ms - 7 * 86_400_000
        else:
            all_ts = sorted(self._oi_lookup.map.keys())
            seed_end_ms = all_ts[-1] if all_ts else 0
            seed_start_ms = 0

        # Collect all 5m OI entries in ascending order within the seed window
        sorted_entries = sorted(
            [(ts, oi) for ts, oi in self._oi_lookup.map.items()
             if seed_start_ms <= ts < seed_end_ms],
            key=lambda x: x[0],
        )

        if not sorted_entries:
            logger.warning(
                "OITrackerActor: No OI entries in seed window [%d, %d).",
                seed_start_ms, seed_end_ms,
            )
            return

        # FIX B/G3: resample to 30-min cadence (LONG_SAMPLE_INTERVAL) to match
        # the runtime feed cadence of _history_week/_history_long — seeding
        # with raw 5m entries fills the maxlen window ~6x faster than
        # runtime, giving e.g. 336 slots ~28h of coverage instead of 7 days.
        resampled_30m = _resample_to_interval(sorted_entries, LONG_SAMPLE_INTERVAL * 1000)

        # Feed _history_week with resampled values (capped by maxlen=336 -> 7d)
        for ts, oi in resampled_30m:
            self._oi_tracker._history_week.append(oi)

        # Feed _history_long with last LONG_HISTORY_SIZE resampled entries
        # (30-min cadence -> 48 * 30min = 24h, matching runtime cadence)
        # Each entry: {"oi_current": round(oi, 4), "timestamp": ts_ms}
        long_entries = resampled_30m[-LONG_HISTORY_SIZE:]
        for ts, oi in long_entries:
            self._oi_tracker._history_long.append({"oi_current": round(oi, 4), "timestamp": float(ts)})

        # Feed _history_short with last SHORT_HISTORY_SIZE raw 5m entries.
        # Runtime pushes to _history_short every 5m period boundary (same
        # cadence as OILookup granularity), so raw entries are correct here.
        short_entries = sorted_entries[-SHORT_HISTORY_SIZE:]
        for ts, oi in short_entries:
            self._oi_tracker._history_short.append({"oi_current": round(oi, 4), "timestamp": float(ts)})

        # Update timestamp references
        if self._oi_tracker._history_long:
            last_ts = self._oi_tracker._history_long[-1]["timestamp"]
            self._oi_tracker._last_long_sample_ts_ms = last_ts
            self._oi_tracker._last_week_feed_ts_ms = last_ts

        logger.info(
            "OITrackerActor: seeded from OILookup — week=%d, long=%d, short=%d",
            len(self._oi_tracker._history_week),
            len(self._oi_tracker._history_long),
            len(self._oi_tracker._history_short),
        )

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        ts_ms = tick.ts_event // 1_000_000
        self._oi_tracker.update_price(float(tick.price))

        # Compute 5m period_start_ms (floor snapping — identical to OILookup.get)
        period_ms = (ts_ms // _5M_MS) * _5M_MS

        # Only process on new 5m period boundary
        if period_ms <= self._current_period_ms:
            return

        self._current_period_ms = period_ms

        # Lookup OI for this period
        oi_val = self._oi_lookup.get(period_ms)

        if oi_val is None:
            # FIX A/G1: no OI data for this period (gap, or pre-2026-02-13).
            # Graceful degradation — SKIP this period entirely instead of
            # fabricating an impossible oi=0.0 (real BTC perp OI is never 0).
            # Do NOT push to any deque, do NOT recompute/publish indicators.
            #
            # FIX 4 (data-layer re-audit, documentation only): skipping the
            # deque push/indicator recompute leaves the LAST real OI value
            # sitting in the registry (stale, non-None) for the duration of
            # the gap — a downstream OI condition could still be satisfied by
            # that stale value. This is INTENTIONAL and bt<->live fidelity-
            # safe, NOT a bug: in LIVE, if OI REST polling stalls, the
            # registry ALSO keeps the last polled value (nothing here nulls
            # it out either). Nulling the registry only in backtest would be
            # a backtest-only behavior divergence from live — exactly the
            # kind of fidelity break this project forbids. Proper stale-OI
            # gating (treating an aged registry value as "no data") is
            # deferred to the Nivel-2/P1.3 freshness wiring; until then, both
            # backtest and live share the same (stale-persists) behavior.
            if not self._warned_missing_oi:
                logger.warning(
                    "OITrackerActor: no OI data for period_ms=%d - skipping OI "
                    "update for this period (NOT fabricating 0.0). Further gaps "
                    "in this contiguous window are silenced until data resumes.",
                    period_ms,
                )
                self._warned_missing_oi = True
            return

        self._warned_missing_oi = False

        # Push to history_short (always)
        snapshot_short = {"oi_current": round(oi_val, 4), "timestamp": float(ts_ms), "price": self._oi_tracker._current_price if self._oi_tracker._current_price > 0 else None}
        self._oi_tracker._history_short.append(snapshot_short)
        self._oi_tracker._price_history_short.append({"price": self._oi_tracker._current_price, "timestamp": float(ts_ms)})

        # Push to history_long (every 30min)
        if ts_ms - self._oi_tracker._last_long_sample_ts_ms >= LONG_SAMPLE_INTERVAL * 1000:
            self._oi_tracker._history_long.append({"oi_current": round(oi_val, 4), "timestamp": float(ts_ms)})
            self._oi_tracker._last_long_sample_ts_ms = float(ts_ms)
            # Feed history_week from long sample (every 30min)
            self._oi_tracker._feed_history_week(oi_val, float(ts_ms))

        # Compute all 12 indicators
        indicators = self._compute_indicators(oi_val, float(ts_ms))

        # Publish to registry
        for key, value in indicators.items():
            self._registry.set(key, value)

    # ------------------------------------------------------------------
    # Live OI injection (REST polling — Fase 6.1b+)
    # ------------------------------------------------------------------

    def inject_oi_live(self, oi_value: float, ts_ms: float) -> None:
        """Inject an OI value fetched via REST polling in live mode.

        Called externally (e.g. from a background polling task in run_live_nautilus.py)
        to keep OI indicators alive after startup.

        This mirrors the on_trade_tick() path but accepts the value directly instead
        of looking it up from OILookup (which only holds historical parquet data).

        Thread-safety: RegistryAdapter is a plain dict (CPython GIL-protected for
        individual key updates). The OITracker deques are also GIL-protected.
        This is safe for a single background polling thread + the Nautilus actor thread.
        """
        # Compute 5m period bucket (same floor-snap as on_trade_tick)
        period_ms = (int(ts_ms) // _5M_MS) * _5M_MS

        if period_ms <= self._current_period_ms:
            # Same period — do not push duplicate samples
            return

        self._current_period_ms = period_ms

        # Push to history_short (always)
        snapshot_short = {"oi_current": round(oi_value, 4), "timestamp": float(ts_ms), "price": self._oi_tracker._current_price if self._oi_tracker._current_price > 0 else None}
        self._oi_tracker._history_short.append(snapshot_short)
        self._oi_tracker._price_history_short.append({"price": self._oi_tracker._current_price, "timestamp": float(ts_ms)})

        # Push to history_long every 30min
        if ts_ms - self._oi_tracker._last_long_sample_ts_ms >= LONG_SAMPLE_INTERVAL * 1000:
            self._oi_tracker._history_long.append({"oi_current": round(oi_value, 4), "timestamp": float(ts_ms)})
            self._oi_tracker._last_long_sample_ts_ms = float(ts_ms)
            self._oi_tracker._feed_history_week(oi_value, float(ts_ms))

        # Recompute and publish all 12 OI indicators
        indicators = self._compute_indicators(oi_value, float(ts_ms))
        for key, value in indicators.items():
            self._registry.set(key, value)

        logger.debug(
            "OITrackerActor.inject_oi_live: oi=%.4f ts_ms=%d — indicators updated.",
            oi_value, ts_ms,
        )

    def _compute_indicators(self, new_oi: float, ts_ms: float) -> dict:
        """Compute all 12 OI indicators from current deque state.

        Mirrors OITracker.poll() logic exactly, using current deque state.
        """
        hist_short = list(self._oi_tracker._history_short)
        hist_long = list(self._oi_tracker._history_long)

        # Trend 1h.
        # B5 — ACCEPTED RESIDUAL (documentation-only, see class docstring
        # for the full mechanics): the 1h WINDOW below is timestamp-based
        # (correct in both modes), but the DENSITY of samples inside it is
        # NOT bt<->live equal. `_history_short` is fed at ~5m cadence in
        # backtest (OILookup's only granularity) vs a 60s REST-poll cadence
        # in live that additionally races with `on_trade_tick()`'s shared
        # `_current_period_ms` gate — so this window can hold materially
        # fewer/more samples per call depending on mode. `_calc_trend()`'s
        # linear-regression slope is therefore smoothed over a coarser (or
        # racier) sample set in one mode vs the other. NOT aligned here —
        # forcing identical cadence risks a new, harder-to-verify
        # divergence; flagged so it's not mistaken for full fidelity.
        short_window = self._oi_tracker._window_by_timestamp(
            hist_short,
            ts_ms - 3_600_000,
            ts_ms,
        )
        short_vals = [h["oi_current"] for h in short_window]
        oi_trend_1h = "flat"
        if len(short_vals) >= 3:
            oi_trend_1h = self._oi_tracker._calc_trend(short_vals)

        # Trend 4h
        long_window = self._oi_tracker._window_by_timestamp(
            hist_long,
            ts_ms - 4 * 3_600_000,
            ts_ms,
        )
        long_vals = [h["oi_current"] for h in long_window]
        oi_trend_4h = "flat"
        if len(long_vals) >= 3:
            oi_trend_4h = self._oi_tracker._calc_trend(long_vals)

        day_vals = [h["oi_current"] for h in hist_long]

        # % changes by timestamp
        target_1h = ts_ms - 3_600_000
        target_4h = ts_ms - 4 * 3_600_000
        target_day = ts_ms - 86_400_000

        entry_1h = self._oi_tracker._find_by_timestamp(hist_long, target_1h, 45 * 60 * 1000)
        entry_4h = self._oi_tracker._find_by_timestamp(hist_long, target_4h, 90 * 60 * 1000)
        entry_day = self._oi_tracker._find_by_timestamp(hist_long, target_day, 2 * LONG_SAMPLE_INTERVAL * 1000)

        def _change_pct(ref: dict | None) -> float | None:
            if ref is None or ref["oi_current"] == 0:
                return None
            return round((new_oi - ref["oi_current"]) / ref["oi_current"] * 100, 4)

        oi_change_1h_pct = _change_pct(entry_1h)
        oi_change_4h_pct = _change_pct(entry_4h)
        oi_change_day_pct = _change_pct(entry_day)

        # Stats 24h
        oi_high_24h = max(day_vals) if day_vals else new_oi
        oi_low_24h = min(day_vals) if day_vals else new_oi
        # The current observation belongs to the percentile range even between
        # 30-minute history samples; retain sampled high/low publication semantics.
        day_min = min(oi_low_24h, new_oi)
        day_max = max(oi_high_24h, new_oi)
        oi_range_24h = day_max - day_min
        oi_percentile_24h = (
            round((new_oi - day_min) / oi_range_24h * 100, 1)
            if oi_range_24h > 0 else 50.0
        )

        # Percentile week
        week_vals = list(self._oi_tracker._history_week)
        oi_percentile_week: float | None = None
        if len(week_vals) >= 10:
            week_min = min(min(week_vals), new_oi)
            week_max = max(max(week_vals), new_oi)
            week_range = week_max - week_min
            if week_range > 0:
                oi_percentile_week = round((new_oi - week_min) / week_range * 100, 1)
            else:
                oi_percentile_week = 50.0

        # Divergence and flush
        oi_divergence = self._oi_tracker._calc_divergence(oi_change_1h_pct, ts_ms)
        oi_flush = self._oi_tracker._calc_flush(new_oi, ts_ms)

        return {
            "oi_current": round(new_oi, 4),
            "oi_trend_1h": oi_trend_1h,
            "oi_trend_4h": oi_trend_4h,
            "oi_change_1h_pct": oi_change_1h_pct,
            "oi_change_4h_pct": oi_change_4h_pct,
            "oi_change_day_pct": oi_change_day_pct,
            "oi_high_24h": round(oi_high_24h, 4),
            "oi_low_24h": round(oi_low_24h, 4),
            "oi_percentile_24h": oi_percentile_24h,
            "oi_percentile_week": oi_percentile_week,
            "oi_divergence": oi_divergence,
            "oi_flush": oi_flush,
        }
