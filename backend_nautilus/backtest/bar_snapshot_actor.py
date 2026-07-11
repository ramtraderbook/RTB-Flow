"""Bar-level snapshot actor — captures registry at each 5m bar close."""
from __future__ import annotations

import logging
import re
from typing import Any

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.cache import snapshot_copy

_log = logging.getLogger(__name__)

# JD-R3 FIX A (redesign of the JD-R3-001 FIX 1 dual-capture overlay): a
# registry key is "HTF-influenced" for a given timeframe token ("4h"/"1D")
# when it is only ever republished inside that timeframe's own actor
# on_bar(4h)/on_bar(1D) handler. Matching by publisher SEMANTICS (not by
# `key.endswith("_4h")`) is required because many such keys carry the token
# as an INFIX, not a suffix — e.g. `cvd_divergence_4h_strength`,
# `cvd_divergence_4h_bars_ago`, `oi_squeeze_4h_bars`, `ohlcv_4h_close`. A
# bare `endswith` check misses every one of these (JD-A-002).
#
# `bar_stats_{tf}_history` deliberately does NOT need this treatment: it is
# republished PER-TICK (BarStatsActor.on_trade_tick), not gated behind
# on_bar(4h)/on_bar(1D), so it is already fresh by the time a coincident 5m
# snapshot is captured — there is no PRE/POST-boundary gap to close for it.
# Matching it anyway via the token regex below is harmless (its PRE and POST
# captures are identical), just redundant.
_HTF_TOKEN_RE = {
    "4h": re.compile(r"(^|_)4h(_|$)"),
    "1D": re.compile(r"(^|_)1D(_|$)"),
}

# CVDActor recomputes multi-TF divergence confluence on EVERY on_bar call
# (any timeframe), reading whatever `cvd_divergence_{t}` currently sits in
# the registry for each `t` in CONFLUENCE_TFS = ("15m", "1h", "4h") — see
# cvd_actor.py. These two keys therefore depend on the 4h leg but carry no
# `4h` token at all, so the regex above cannot catch them; they must be
# enumerated explicitly.
#
# JD-R4 FIX 5 (defensive HTF-key enumeration, CORRECTED — see JD-A-006):
# this dict's contract is precise: a registry key belongs here ONLY when
# BOTH of the following hold —
#
#   1. It is republished ONLY inside that timeframe's own on_bar(4h)/
#      on_bar(1D) handler, never per-tick and never on a lower TF (a
#      per-tick-republished key is already fresh by the time a coincident
#      5m snapshot is captured — there is no PRE/POST-boundary gap to close
#      for it; see the `bar_stats_{tf}_history` note above).
#   2. The strategy's own context-refresh call (`_update_context`, fired
#      from the 4h dispatch — see `nautilus_cache_evaluator._feed_snapshot`)
#      runs AFTER that timeframe's actor dispatch in `_ALL_TFS = ("5m",
#      "15m", "1h", "4h", "1D")` order, so a POST-boundary value is actually
#      what the fresh replay reads at the context-refresh instant. The 4h
#      leg satisfies this (context-refresh IS the 4h dispatch, and every 4h
#      actor registers before the strategy). The 1D leg does NOT: 1D comes
#      AFTER 4h in `_ALL_TFS`, so at the SAME context-refresh instant (which
#      fires from the 4h dispatch) no 1D actor has dispatched yet even at a
#      coincident midnight boundary — the replay reads PRE-1D there, always.
#
#   - flow_confluence_long/short/signal (FlowConfluenceActor.on_bar, fires on
#     EVERY bar TF — see flow_confluence_actor.py): recomputed on the 4h bar
#     close too, reading `value_area_state_4h` (VolumeProfileActor, itself
#     4h-gated) among its 6 producer keys. Same pattern as the CVD
#     confluence keys above — global scalars, no `_{tf}` suffix. Satisfies
#     both criteria for "4h" — KEPT.
#   - vwap_semiannual/vwap_annual and their directly-derived sibling keys
#     (VwapMultiperiodActor) were previously listed under "1D". REMOVED —
#     both criteria fail: (1) `get_indicators()` republishes these keys on
#     EVERY throttled trade tick (`on_trade_tick` -> `get_indicators()` ->
#     `registry.set(...)` for ALL keys, see vwap_multiperiod_actor.py), not
#     only inside `on_bar(1D)` — the underlying VALUE only advances once a
#     day (`on_daily_close`), but the key itself is not exclusively
#     on_bar(1D)-gated the way this dict's contract requires; (2) even if it
#     were, `_update_context` fires from the 4h dispatch, strictly BEFORE
#     1D in `_ALL_TFS` order — so at the context-refresh instant the fresh
#     replay has NEVER seen this day's `on_bar(1D)` fire yet (even at an
#     exact midnight boundary) and always reads PRE-1D. Injecting the POST
#     overlay here would DIVERGE from the replay, not match it — this was a
#     real bug, not a defensive no-op (no MarketModeClassifier/
#     ContextEvaluator read set currently touches a 1D key, so it was
#     latent-only, never a live divergence — but latent-correct is the
#     standard this contract exists to guarantee for the NEXT consumer that
#     reads a 1D key from context).
_HTF_EXTRA_KEYS = {
    "4h": frozenset({
        "cvd_divergence_bullish_confluence",
        "cvd_divergence_bearish_confluence",
        "flow_confluence_long",
        "flow_confluence_short",
        "flow_confluence_signal",
    }),
    "1D": frozenset(),
}


def _is_htf_key(key: str, tf_token: str) -> bool:
    # JD-A-R5-011: the strategy's own context-refresh call (`_update_context`)
    # fires from the 4h dispatch — see the module-level `_HTF_EXTRA_KEYS`
    # comment, point 2 above. 1D strictly follows 4h in `_ALL_TFS`, so at
    # that SAME context-refresh instant no 1D actor has dispatched yet even
    # on a coincident midnight boundary — the fresh replay always reads
    # PRE-1D there. A `_1D`-token key therefore NEVER belongs in
    # `values_post_htf` (the same reasoning that already excluded
    # vwap_semiannual/vwap_annual from `_HTF_EXTRA_KEYS["1D"]`, JD-R4 FIX 5 /
    # JD-A-006) — exclude the whole "1D" leg from the POST overlay
    # unconditionally, not just the keys explicitly enumerated in
    # `_HTF_EXTRA_KEYS`, so a `_1D`-token key matched only by
    # `_HTF_TOKEN_RE["1D"]` (regex) can never slip into the overlay either.
    # Latent-only today (no MarketModeClassifier/ContextEvaluator read set
    # currently touches a 1D key), but latent-correct is the standard this
    # contract exists to guarantee for the NEXT consumer that reads one.
    if tf_token == "1D":
        return False
    return bool(_HTF_TOKEN_RE[tf_token].search(key)) or key in _HTF_EXTRA_KEYS[tf_token]


class BarSnapshotActor(Actor):
    """Captures registry snapshots at each 5m bar close during replay.

    JD-R3 FIX A (redesign of JD-R3-001 FIX 1): at a boundary where a 4h (or
    1D) bar closes COINCIDENTALLY with a 5m bar (e.g. every 4h at :00), the
    fixed dispatch order shared by every actor in this codebase (`_ALL_TFS =
    ("5m", "15m", "1h", "4h", "1D")`, a stable sort over that tuple) means
    ``on_bar(5m)`` always fires BEFORE ``on_bar(4h)``/``on_bar(1D)`` for the
    SAME timestamp — for every actor, including this one. Any registry key
    only republished inside a higher-TF actor's own ``on_bar(4h)``/
    ``on_bar(1D)`` (see ``_is_htf_key`` above) is therefore STILL the
    PRE-boundary value at the instant this actor's own ``on_bar(5m)``
    captures the snapshot — the higher-TF actors haven't run yet for this
    timestamp.

    The FIRST attempt at fixing this (JD-R3-001 FIX 1, commit 2577c525)
    OVERLAID the fresh post-boundary values directly into the main
    ``snapshot["values"]`` dict. That traded one divergence for another: the
    Cribado cache lane's ``_evaluate()`` reads that SAME dict for BOTH the
    FLAT-position entry path (which, in a fresh replay, only ever sees
    PRE-boundary registry state at this exact instant — ``on_bar(4h)``
    strictly follows ``on_bar(5m)``) and the deferred, position-open-only
    ``_update_context`` refresh (which mirrors ``on_bar(4h)`` and DOES need
    the POST-boundary values). Overlaying into the single shared dict made
    the flat-case entry path see POST-boundary data the replay never has at
    that instant — a NEW divergence, confirmed by two independent
    Judgment-Day judges.

    FIX A: keep ``snapshot["values"]`` PRE-boundary always (revert to
    pre-2577c525 behavior for the main dict). Separately capture the
    POST-boundary HTF keys into ``snapshot["values_post_htf"]`` — a sibling
    dict on the SAME coincident snapshot, used ONLY by the cache evaluator's
    position-open deferred context refresh (see
    ``nautilus_cache_evaluator.py::_feed_snapshot``), never injected into the
    main values dict.

    NOTE: this changes the cache's on-disk schema (new ``values_post_htf``
    key inside each snapshot's metadata) — any cache built before this change
    must be rebuilt (old artifacts simply have no post-boundary overlay data,
    degrading gracefully to "no HTF-aware position-open refresh" behavior,
    not a crash).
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
            self._capture_post_htf_keys(bar, "4h")
        elif bar.bar_type == self._bar_type_1d:
            self._capture_post_htf_keys(bar, "1D")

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

    def _capture_post_htf_keys(self, bar: Bar, tf_token: str) -> None:
        """Capture POST-boundary HTF-influenced keys onto a sibling dict of
        the coincident 5m snapshot (JD-R3 FIX A — see class docstring).

        Only runs when the just-closed higher-TF bar's ``ts_event`` matches
        the LAST captured 5m snapshot exactly — i.e. the two bars closed at
        the same instant. If no 5m snapshot has been captured yet, or the
        timestamps don't line up (should not happen in production data, since
        4h/1D are exact multiples of 5m), this is a silent no-op: it must
        never raise or corrupt an unrelated snapshot. Crucially, unlike the
        reverted FIX 1, this NEVER writes into ``snapshot["values"]`` — only
        into a separate ``snapshot["values_post_htf"]`` dict, so the main
        snapshot dict stays PRE-boundary.
        """
        # JD-R4 FIX 5 (Composer JD-R4-003, observability): if the coincident
        # 5m snapshot is missing at this HTF close (should not happen with
        # production data — 4h/1D are exact multiples of 5m — but a data gap
        # or dispatch-order surprise would otherwise silently drop the
        # overlay), make it OBSERVABLE instead of a bare, unlogged no-op.
        if not self.snapshots:
            # JD-A-R5 FIX L3: promoted from DEBUG to WARNING — a 4h/1D close
            # with no coincident 5m snapshot at all is silently dropping the
            # HTF overlay for a boundary the cache evaluator's position-open
            # context refresh will need. Theoretical with production data
            # (4h/1D are exact multiples of 5m) but must not be invisible by
            # default (DEBUG requires --verbose) if it ever happens.
            _log.warning(
                "BarSnapshotActor: %s bar closed at ts_event=%d but no 5m "
                "snapshot has been captured yet — values_post_htf overlay "
                "skipped (theoretical: 4h/1D should always be exact "
                "multiples of 5m).",
                tf_token, bar.ts_event,
            )
            return
        last = self.snapshots[-1]
        if last["ts_event_ns"] != bar.ts_event:
            # JD-A-R5 FIX L3: promoted from DEBUG to WARNING (same rationale
            # as above). No automatic fallback to the nearest earlier 5m
            # snapshot is attempted here: this overlay only ever mirrors what
            # a fresh replay's deferred context refresh actually reads at the
            # EXACT boundary instant (see BarSnapshotActor class docstring /
            # FIX A) — attaching it to a non-coincident earlier snapshot would
            # risk introducing a NEW divergence from the replay (the same
            # class of bug FIX A itself was written to close), not close one.
            # A locked-down regression test
            # (test_cache_r3_4h_boundary_snapshot_overlay.py::
            # test_mismatched_timestamp_does_not_corrupt_the_last_snapshot)
            # already asserts no overlay is attached on a mismatch — keeping
            # that invariant here deliberately.
            _log.warning(
                "BarSnapshotActor: %s bar closed at ts_event=%d but the last "
                "captured 5m snapshot has ts_event=%d (no exact match) — "
                "values_post_htf overlay skipped for this boundary "
                "(theoretical: should not happen with production data).",
                tf_token, bar.ts_event, last["ts_event_ns"],
            )
            return
        if not hasattr(self._registry, '_store'):
            return
        fresh_values = snapshot_copy(self._registry._store)
        overlay = {
            k: v for k, v in fresh_values.items() if _is_htf_key(k, tf_token)
        }
        last.setdefault("values_post_htf", {}).update(overlay)

    def clear(self) -> None:
        self.snapshots.clear()
