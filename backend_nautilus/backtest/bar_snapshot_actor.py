"""Bar-level snapshot actor — captures registry at each 5m bar close."""
from __future__ import annotations

import logging
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.cache import snapshot_copy

_log = logging.getLogger(__name__)

# Registry key suffixes that identify values derived from (and only ever
# republished inside) a higher-timeframe bar close. Used by the dual-capture
# overlay below (JD-R3-001 FIX 1) to detect which keys need refreshing when a
# 4h/1D bar closes coincidentally with the captured 5m snapshot.
_HTF_SUFFIXES = ("_4h", "_1D")


class BarSnapshotActor(Actor):
    """Captures registry snapshots at each 5m bar close during replay.

    JD-R3-001 FIX 1 (dual-capture overlay for higher-timeframe staleness):

    Root cause: this actor only used to subscribe to the 5m bar and captured
    the registry snapshot inside ``on_bar(5m)``. At a boundary where a 4h (or
    1D) bar closes COINCIDENTALLY with a 5m bar (e.g. every 4h at :00), the
    fixed dispatch order shared by every actor in this codebase (`_ALL_TFS =
    ("5m", "15m", "1h", "4h", "1D")`, a stable sort over that tuple) means
    ``on_bar(5m)`` always fires BEFORE ``on_bar(4h)``/``on_bar(1D)`` for the
    SAME timestamp — for every actor, including this one. Any registry key
    that is only republished inside a higher-TF actor's own ``on_bar(4h)`` /
    ``on_bar(1D)`` (e.g. ``cvd_divergence_4h``, ``oi_squeeze_4h``,
    ``vah_4h``/``val_4h``, ``ohlcv_4h_close``, ``bar_stats_4h_history``, and
    any dynamically-suffixed ``*_4h``/``*_1D`` key from the orderflow
    multi-TF actors) is therefore STILL the PRE-boundary value at the instant
    this actor's own ``on_bar(5m)`` captures the snapshot — the higher-TF
    actors haven't run yet for this timestamp.

    This is invisible for ordinary 5m snapshots (every 5m bar strictly
    BETWEEN two 4h boundaries already reflects fresh 4h data, captured
    normally, because by the time that snapshot's own on_bar(5m) fires, the
    PRECEDING boundary's on_bar(4h) already ran). Only the snapshot exactly
    AT the boundary is one 4h/1D period stale. That single stale snapshot is
    what the Cribado cache lane's deferred ``_update_context`` call
    (``nautilus_cache_evaluator.py``) reads when a position is open across
    the boundary — reading the persisted snapshot's registry dict directly,
    with no fresh-replay equivalent to correct it.

    Fix: subscribe to the 4h and 1D bars too. When ``on_bar(4h)``/
    ``on_bar(1D)`` fires — AFTER every indicator actor's own on_bar for that
    TF, since this actor is registered LAST in the actor plan (see
    ``nautilus_cache.py``/``cache_verify.py`` registration order) — take a
    fresh registry snapshot and OVERLAY only the keys suffixed ``_4h``/``_1D``
    onto the just-captured coincident 5m snapshot (matched by identical
    ``ts_event``), replacing the stale pre-boundary values with the
    post-boundary ones. This makes the persisted snapshot for the boundary
    bar carry the SAME post-4h/1D-publish values the fresh replay has when it
    processes ``on_bar(4h)``/``on_bar(1D)`` right after ``on_bar(5m)`` for
    that instant — closing the gap the deferred ``_update_context`` call
    exploited.

    NOTE: this changes what gets PERSISTED to the cache (one snapshot per 4h
    boundary carries different values for `_4h`/`_1D`-suffixed keys than
    before this fix) — any cache built before this change must be rebuilt for
    the fix to take effect (existing cache artifacts still carry the old,
    stale values at those specific boundary snapshots).
    """

    def __init__(self, registry: Any, instrument_id: InstrumentId):
        super().__init__()
        self._registry = registry
        spec_5m = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
        self._bar_type_5m = BarType(instrument_id, spec_5m)
        spec_4h = BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)
        self._bar_type_4h = BarType(instrument_id, spec_4h)
        spec_1d = BarSpecification(1, BarAggregation.DAY, PriceType.LAST)
        self._bar_type_1d = BarType(instrument_id, spec_1d)
        self.snapshots: list[dict] = []

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type_5m)
        self.subscribe_bars(self._bar_type_4h)
        self.subscribe_bars(self._bar_type_1d)

    def on_bar(self, bar: Bar) -> None:
        if bar.bar_type == self._bar_type_5m:
            self._on_bar_5m(bar)
        elif bar.bar_type == self._bar_type_4h:
            self._overlay_htf_keys(bar, "_4h")
        elif bar.bar_type == self._bar_type_1d:
            self._overlay_htf_keys(bar, "_1D")

    def _on_bar_5m(self, bar: Bar) -> None:
        values = {}
        if hasattr(self._registry, '_store'):
            values = snapshot_copy(self._registry._store)

        # FIDELITY (bar-event fix, symmetric to ohlcv_close): override the
        # snapshot's ohlcv_5m_open/low/high/close/volume with the just-closed
        # bar's own bar.open/low/high/close/volume BEFORE persisting to cache.
        # Root cause: these registry keys are published per-tick by
        # OHLCVActor.on_trade_tick from the IN-PROGRESS bar; on a
        # boundary-aligned tick (price lands exactly on the 5m boundary,
        # ~2-3% of bars) the calculator has already rolled to bar N+1's
        # single-tick state by the time this on_bar(N) snapshot is captured,
        # so the raw registry values would freeze bar N+1's first tick into
        # the cache instead of bar N's true [open, low, high, close, volume]
        # (collapsing the wick range the cached exit path checks against, and
        # feeding a wrong entry-bar open/volume to any consumer that reads
        # them). bar.open/low/high/close/volume come from the same
        # period-bucket max/min/last/sum semantics as OHLCVCalculator (see
        # catalog_helpers.py::bars_from_df) and are timing-independent —
        # overriding here only affects what gets PERSISTED to cache, not the
        # live registry consumed by other actors mid-bar.
        #
        # FIX 5 (JD-R3): extended from low/high/close-only to also cover open
        # and volume — the same boundary-aligned-tick desync affects those
        # two keys identically; leaving them un-overridden was an unclosed
        # residual of the original bar-event fix.
        values["ohlcv_5m_open"] = float(bar.open)
        values["ohlcv_5m_low"] = float(bar.low)
        values["ohlcv_5m_high"] = float(bar.high)
        values["ohlcv_5m_close"] = float(bar.close)
        values["ohlcv_5m_volume"] = float(bar.volume)

        self.snapshots.append({
            "ts_event_ns": bar.ts_event,
            "ts_event_ms": bar.ts_event // 1_000_000,
            "values": values,
        })

    def _overlay_htf_keys(self, bar: Bar, suffix: str) -> None:
        """Overlay ``suffix``-tagged registry keys onto the coincident 5m
        snapshot (JD-R3-001 FIX 1 — see class docstring).

        Only runs when the just-closed higher-TF bar's ``ts_event`` matches
        the LAST captured 5m snapshot exactly — i.e. the two bars closed at
        the same instant. If no 5m snapshot has been captured yet, or the
        timestamps don't line up (should not happen in production data, since
        4h/1D are exact multiples of 5m), this is a silent no-op: it must
        never raise or corrupt an unrelated snapshot.
        """
        if not self.snapshots:
            return
        last = self.snapshots[-1]
        if last["ts_event_ns"] != bar.ts_event:
            return
        if not hasattr(self._registry, '_store'):
            return
        fresh_values = snapshot_copy(self._registry._store)
        overlay = {k: v for k, v in fresh_values.items() if k.endswith(suffix)}
        last["values"].update(overlay)

    def clear(self) -> None:
        self.snapshots.clear()
