"""FreshnessTracker — detección de datos stale para el motor de señales live.

Self-contained port from backend/signals/freshness.py.
No dependency on backend.runtime_limits — threshold for 'depth' is hardcoded (15s).

Used ONLY in live mode (live_mode=True in YAMLSignalStrategyConfig).
In backtest mode, freshness_tracker=None and all freshness checks are skipped.

Critical sources:
  - aggTrade: without live ticks the order flow engine is blind.
    If no tick arrives for >30s in live, strategy degrades to HOLD.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("signals.freshness")


# ── Config ─────────────────────────────────────────────────────────────────────


@dataclass
class FreshnessConfig:
    """Staleness thresholds per source group (in seconds)."""

    max_age: Dict[str, float] = field(default_factory=lambda: {
        # WebSocket streams
        "aggTrade":  30.0,   # >30s without a tick → stale in live
        "depth":     15.0,   # DEPTH_FRESHNESS_MAX_AGE from master
        "markPrice": 10.0,

        # REST polling
        # NOTE: "open_interest" is now LIVE-GATED — scripts/run_live_nautilus.py's
        # OI REST poller calls touch("open_interest") after each successful inject,
        # so the per-condition staleness gate (B2/M4 in trigger_evaluator) blocks
        # oi_* conditions when the OI feed goes stale in live. "top_traders" and
        # "ob_depth" remain INERT for now: their REST pollers are not yet wired to
        # touch(), so — with was_touched() as the fail-safe — their conditions can
        # never be gated until those pollers land (deferred to P1.3).
        #
        # G11 (documentation, fix/live-order-lifecycle-r1): "markPrice" is ALSO
        # INERT today — nothing in the live lane ever calls touch("markPrice")
        # (verified: grep for touch("markPrice"/touch('markPrice' across the
        # repo only turns up test fixtures, never a production call site).
        # funding_*/mark_price conditions resolve to this source and are
        # therefore never staleness-gated in live either, same fail-safe
        # rationale as top_traders/ob_depth above (was_touched() keeps them
        # from being wrongly blocked, but staleness can never fire).  See
        # `LIVE_FED_SOURCES` below and `scripts/run_live_nautilus.py`'s
        # startup live-feed-coverage cross-check, which now fails loud at
        # startup if a REQUIRED condition depends on markPrice/top_traders/
        # ob_depth/depth (deferred to P1.3 for the underlying wiring).
        "open_interest": 180.0,
        "top_traders":   900.0,
        "ob_depth":       90.0,

        # Bar-close indicators
        "bar_close_5m":   330.0,
        "bar_close_15m":  930.0,
        "bar_close_1h":  3630.0,
        "bar_close_4h": 14700.0,

        "default": 30.0,
    })

    # B4 (live-only): post-reconnect warm-up cool-down knobs.
    # A gap is DETECTED when two consecutive aggTrade touches are farther apart
    # than `gap_detect_threshold_s` — mirrors the aggTrade critical-staleness
    # threshold above (30s) so a gap large enough to already blind the HOLD
    # gate is exactly what arms the cool-down; short/normal inter-tick spacing
    # never triggers it. Once armed, NEW ENTRIES are blocked (existing exits are
    # NOT gated by this — see TriggerEvaluator.evaluate_strategy, which is only
    # ever used to produce entry signals) for `warmup_cooldown_s` seconds after
    # the gap-ending tick, giving the order-flow accumulators (CVD, delta
    # windows, absorption, trapped, sweep) time to rebuild real observations
    # instead of trading on state that silently missed the gap's trades.
    gap_detect_threshold_s: float = 30.0
    warmup_cooldown_s: float = 60.0

    # Sources whose staleness should degrade the engine to HOLD.
    # NOTE: unlike the retired legacy engine (backend/signals/freshness.py),
    # "depth" is intentionally NOT listed here. Depth (M3.2) in the Nautilus
    # live lane is not yet wired for live freshness (nothing ever calls
    # touch("depth")) — it is SCREENING-only in backtest/Cribado. If "depth"
    # were re-added as critical today, is_fresh("depth", ...) would never
    # observe a touch and every depth-dependent condition would be stuck in
    # permanent HOLD in live. Re-add only once the depth-live plumbing lands
    # (pending, tracked as P1.3 — fills book-aware / depth-live wiring).
    critical_sources: List[str] = field(default_factory=lambda: [
        "aggTrade",  # no ticks → completely blind to order flow
    ])


# ── Tracker ─────────────────────────────────────────────────────────────────────


class FreshnessTracker:
    """Tracks last-update timestamp per source group.

    Thread-safe for READ (is_fresh / has_critical_stale) — G17 (accuracy fix,
    fix/live-order-lifecycle-r1): touch() is actually called from TWO distinct
    threads in the live lane today, not one. touch("aggTrade") fires from
    YAMLSignalStrategy.on_trade_tick, which runs on the Nautilus kernel's
    event-loop thread (the same thread that drives strategy evaluation/reads).
    touch("open_interest") fires from `_OIPollerThread`
    (scripts/run_live_nautilus.py) — a plain background `threading.Thread`
    entirely separate from the kernel loop thread — so that write IS a real
    cross-thread write against the kernel-thread reads. Because CPython dict
    writes are GIL-protected for individual key updates, this remains safe in
    practice (no torn writes, no lock needed) for the current write pattern
    (single key set per touch() call, no read-modify-write). If this ever
    moves to a multi-process model, or touch() ever needs to update more than
    one dict entry atomically, add an explicit lock around touch().
    """

    def __init__(self, config: FreshnessConfig | None = None) -> None:
        self.config = config or FreshnessConfig()
        self._last_updated: Dict[str, float] = {}
        # B4 warm-up cool-down state (live-only — this class is only ever
        # instantiated when config.live_mode is True; see yaml_signal_strategy.py
        # `self._freshness_tracker = FreshnessTracker() if cfg.live_mode else None`).
        self._warmup_until_ms: Optional[float] = None
        self._warmup_cooldown_was_active: bool = False
        # JD RONDA 2 (fix/live-order-lifecycle-r1): a LOCAL wall-clock stamp of
        # the last aggTrade touch, used ONLY by the live stale-position watchdog.
        # The watchdog must not derive staleness age from `now - last_touch`
        # where `last_touch` is the EXCHANGE-embedded ts (tick.ts_event) and
        # `now` is local wall-clock — a local-clock offset (broken NTP / VM
        # drift) would bias that age directly and could spuriously force-flatten
        # a healthy position (clock ahead) or delay the defensive flatten (clock
        # behind). Stamping the RECEIVE time in the same local clock and reading
        # the age local-vs-local makes any constant offset cancel out. Live-only
        # (only set from touch_agg_trade_with_gap_detection, which the backtest
        # never calls — freshness_tracker is None there), so no wall-clock enters
        # any backtest path.
        self._last_agg_touch_wall_ms: Optional[float] = None

    # ── Mutations ──────────────────────────────────────────────────────────

    def touch(self, source: str, now_ms: float) -> None:
        """Record that 'source' delivered fresh data at now_ms."""
        self._last_updated[source] = now_ms

    def touch_agg_trade_with_gap_detection(self, now_ms: float) -> None:
        """B4: touch("aggTrade") AND detect a reconnect/data gap.

        If the elapsed time since the PREVIOUS aggTrade touch exceeds
        `config.gap_detect_threshold_s`, arms a warm-up cool-down window
        `[now_ms, now_ms + config.warmup_cooldown_s * 1000)` during which
        `is_in_warmup_cooldown()` returns True. Callers (TriggerEvaluator)
        use that to block NEW ENTRIES only — exits are never gated by this.

        No-op gap detection on the very first tick (nothing to diff against —
        matches the existing "starts stale" semantics, never fabricates a gap
        at boot). Idempotent: calling this every tick is the intended usage
        (mirrors on_trade_tick's existing touch("aggTrade", now_ms) call).
        """
        prev = self._last_updated.get("aggTrade")
        if prev is not None:
            gap_ms = now_ms - prev
            threshold_ms = self.config.gap_detect_threshold_s * 1000
            if gap_ms > threshold_ms:
                self._warmup_until_ms = now_ms + self.config.warmup_cooldown_s * 1000
                logger.info(
                    "[freshness] aggTrade gap detected (%.1fs > %.1fs threshold) — "
                    "arming warm-up cool-down: new entries blocked until %.0fms "
                    "(%.1fs from now).",
                    gap_ms / 1000.0, self.config.gap_detect_threshold_s,
                    self._warmup_until_ms, self.config.warmup_cooldown_s,
                )
        self.touch("aggTrade", now_ms)
        # Stamp the LOCAL receive time for the watchdog's clock-skew-immune age
        # (see _last_agg_touch_wall_ms). Live-only path.
        self._last_agg_touch_wall_ms = time.time() * 1000.0

    def get_agg_wall_age_seconds(self) -> Optional[float]:
        """Seconds since the last aggTrade touch, measured LOCAL-vs-LOCAL.

        Returns None if no aggTrade has been touched yet. Both endpoints use
        the same local wall-clock, so a constant local-clock offset cancels
        out — unlike `get_age_seconds("aggTrade", wall_now)`, which subtracts an
        exchange-stamped ts from a local `now`. Used ONLY by the live
        stale-position watchdog (see JD RONDA 2 note in __init__).
        """
        if self._last_agg_touch_wall_ms is None:
            return None
        return (time.time() * 1000.0 - self._last_agg_touch_wall_ms) / 1000.0

    def is_in_warmup_cooldown(self, now_ms: float) -> bool:
        """True if a B4 warm-up cool-down (post-gap) is currently active.

        Logs (INFO) exactly once on the False transition ("cleared") — the
        True transition is already logged loudly at arm-time in
        `touch_agg_trade_with_gap_detection`. Safe to call multiple times per
        bar (e.g. once per YAML strategy in the evaluation loop): the log only
        fires on the actual state transition, never repeats while unchanged.
        """
        active = self._warmup_until_ms is not None and now_ms < self._warmup_until_ms
        if not active and self._warmup_cooldown_was_active:
            logger.info(
                "[freshness] warm-up cool-down cleared — new entries re-enabled."
            )
        self._warmup_cooldown_was_active = active
        return active

    def reset(self) -> None:
        """Clear all timestamps. Call between backtest runs."""
        self._last_updated.clear()
        self._warmup_until_ms = None
        self._warmup_cooldown_was_active = False
        self._last_agg_touch_wall_ms = None

    # ── Queries ────────────────────────────────────────────────────────────

    def is_fresh(self, source: str, now_ms: float) -> bool:
        """True if source has data within max_age threshold."""
        last = self._last_updated.get(source)
        if last is None:
            return False
        max_age_ms = self.config.max_age.get(source, self.config.max_age["default"]) * 1000
        return (now_ms - last) <= max_age_ms

    def get_age_seconds(self, source: str, now_ms: float) -> float | None:
        """Age in seconds since last touch, or None if never touched."""
        last = self._last_updated.get(source)
        if last is None:
            return None
        return (now_ms - last) / 1000.0

    def was_touched(self, source: str) -> bool:
        """True if 'source' has ever received a touch() (fail-safe gate for the
        per-condition staleness check — a never-touched source must NOT block)."""
        return source in self._last_updated

    def has_threshold(self, source: str) -> bool:
        """True if 'source' has an explicitly configured max_age threshold
        (i.e. not falling back to 'default')."""
        return source in self.config.max_age

    def has_critical_stale(self, now_ms: float) -> Tuple[bool, List[str]]:
        """True if ANY critical source is stale.

        Returns (has_stale, list_of_stale_critical_sources).
        """
        stale_critical: List[str] = []
        for source in self.config.critical_sources:
            if not self.is_fresh(source, now_ms):
                stale_critical.append(source)
        return len(stale_critical) > 0, stale_critical

    def get_health_report(self, now_ms: float) -> Dict[str, object]:
        """Full freshness report for logging/debug."""
        report: Dict[str, object] = {}
        for source, last_ts in sorted(self._last_updated.items()):
            age_s = (now_ms - last_ts) / 1000.0
            max_age = self.config.max_age.get(source, self.config.max_age["default"])
            report[source] = {
                "last_updated_ms": last_ts,
                "age_seconds": round(age_s, 1),
                "max_age_seconds": max_age,
                "is_fresh": age_s <= max_age,
                "is_critical": source in self.config.critical_sources,
            }
        return report


# ── Indicator → REST/stream source resolution ────────────────────────────────
# Ported from backend/signals/freshness.py INDICATOR_SOURCE_MAP. Used by the
# per-condition staleness gate (M4) in trigger_evaluator — resolves which source
# group's freshness gates a given indicator condition. Prefix match, longest wins.
INDICATOR_SOURCE_MAP: Dict[str, str] = {
    # ── Módulo 3.0 — General ───────────────────────────────────────────────
    "vwap_":             "aggTrade",
    "price_above_vwap":  "aggTrade",
    "ohlcv_":            "aggTrade",
    "vpoc_":             "aggTrade",
    "vah_":              "aggTrade",
    "val_":              "aggTrade",
    # NOTE: "naked_vpoc" (live VPOC read, aggTrade) and "naked_vpoc_" (below, the
    # per-TF bar-close variant) are INTENTIONALLY distinct entries — longest-prefix
    # wins, so "naked_vpoc_5m" resolves to bar_close_5m while a bare "naked_vpoc"
    # resolves here to aggTrade. Do not "dedupe" them.
    "naked_vpoc":        "aggTrade",
    "bar_stats_4h_":     "bar_close_4h",
    "bar_stats_1h_":     "bar_close_1h",
    "bar_stats_15m_":    "bar_close_15m",
    "bar_stats_5m_":     "bar_close_5m",
    "bar_stats_":        "bar_close_5m",
    "volume_4h_":        "bar_close_4h",
    "volume_1h_":        "bar_close_1h",
    "volume_15m_":       "bar_close_15m",
    "volume_5m_":        "bar_close_5m",
    "volume_1D_":        "bar_close_5m",
    "volume_":           "bar_close_5m",
    "trades_4h_":        "bar_close_4h",
    "trades_1h_":        "bar_close_1h",
    "trades_15m_":       "bar_close_15m",
    "trades_5m_":        "bar_close_5m",
    "trades_1D_":        "bar_close_5m",
    "trades_":           "bar_close_5m",
    "oi_":               "open_interest",   # REST poll every 60s
    "net_":              "top_traders",     # REST poll every 5min
    "funding_":          "markPrice",
    "mark_price":        "markPrice",
    "price":             "aggTrade",

    # ── Módulo 3.1 — Order Flow ────────────────────────────────────────────
    "delta_":            "aggTrade",
    "cvd_":              "aggTrade",
    "absorption_":       "aggTrade",
    "imbalance_":        "aggTrade",
    "aggressive_":       "aggTrade",
    "trapped_":          "aggTrade",
    "sweep_":            "aggTrade",
    "footprint_":        "aggTrade",
    "naked_vpoc_":       "bar_close_5m",
    "liq_":              "aggTrade",
    "level_rejection_":  "aggTrade",

    # ── Módulo 3.2 — Profundidad ───────────────────────────────────────────
    "dom_":              "depth",
    "nearest_bid_wall":  "depth",
    "nearest_ask_wall":  "depth",
    "wall_":             "depth",
    "pulling_":          "depth",
    "stacking_":         "depth",
    "ltht_":             "depth",
    "channeling_":       "depth",
    "passive_absorption_": "depth",
    "pay_up_":           "depth",
    "pay_down_":         "depth",
    "flipping_":         "depth",
    "spoofing_":         "depth",
    "layering_":         "depth",
    "exhaustion_":       "depth",
    "sat_on_":           "depth",
    "ob_depth_":         "ob_depth",     # REST poll every 30s
    "nearest_persistent_": "depth",
    "persistent_":       "depth",
}


def get_source_for_indicator(indicator_name: str) -> str:
    """Resolve the source group of an indicator by prefix (longest match wins).

    Returns the source group name, or "default" if no prefix matches.
    """
    best_match = "default"
    best_len = 0
    for prefix, source in INDICATOR_SOURCE_MAP.items():
        if indicator_name.startswith(prefix) and len(prefix) > best_len:
            best_match = source
            best_len = len(prefix)
    return best_match


# ── G11: live-startup feed-coverage cross-check ──────────────────────────────
# fix/live-order-lifecycle-r1. Single source of truth for "which source
# groups are actually fed by a live producer today" — used by
# scripts/run_live_nautilus.py to fail loud at startup when a loaded
# strategy's REQUIRED conditions can never fire live (dead-on-arrival), and
# to warn when only OPTIONAL conditions are affected (degraded but usable).
#
# Derived from the REAL touch() call sites (grepped, not guessed):
#   - "aggTrade"       ← YAMLSignalStrategy.on_trade_tick (kernel loop thread)
#   - "open_interest"  ← _OIPollerThread (scripts/run_live_nautilus.py, its
#                        own background thread)
# No other source has a production touch() call site today (top_traders,
# ob_depth, depth, markPrice are all INERT — see the NOTE blocks above).
#
# Additionally includes the "bar_close_*" groups: their VALUES *are*
# genuinely produced live (BarStatsActor/OHLCVActor/etc. receive real Bar
# objects built by Nautilus's own bar aggregator from the same live tick
# feed as aggTrade — on_bar fires with real data), even though nothing calls
# touch("bar_close_5m") etc. specifically — that is a separate, narrower gap
# (the STALENESS gate for bar-close sources is inert, same class of issue as
# top_traders/ob_depth) tracked independently of G11, which is about
# indicators that can NEVER produce a real value live, not about a missing
# staleness gate on an otherwise-live indicator. Do NOT add "depth",
# "top_traders", "ob_depth", or "markPrice" here without first wiring a real
# live producer for them (P1.3).
#
# "default" (the fallback for indicator names matching no known prefix) is
# ALSO treated as fed here, conservatively: an unmapped indicator name is
# ambiguous, not KNOWN-unfed, so it must not trip a fail-loud startup gate.
# If a genuinely dead indicator sneaks in as "default", it degrades to the
# UNGATED behavior it already has today (was_touched() fail-safe) — no
# worse than before this cross-check existed.
#
# Update this set when a new live producer/poller lands (e.g. P1.3 depth-live
# wiring, a top_traders/ob_depth poller, or a markPrice feed) — otherwise the
# G11 startup cross-check will keep flagging strategies that now work fine.
LIVE_FED_SOURCES: frozenset[str] = frozenset({
    "aggTrade",
    "open_interest",
    "bar_close_5m",
    "bar_close_15m",
    "bar_close_1h",
    "bar_close_4h",
    "default",
})


def find_unfed_condition_sources(
    indicator_names: "List[str] | Tuple[str, ...]",
) -> List[Tuple[str, str]]:
    """Resolve each indicator's source group and flag the ones not live-fed.

    Returns a list of (indicator_name, source) pairs for every indicator
    whose resolved source group is NOT in `LIVE_FED_SOURCES` — i.e. an
    indicator that can never receive a live update via any wired producer.
    Preserves input order; does not de-duplicate (callers may want per-
    condition detail, and duplicate indicator names across conditions are
    rare in practice).

    Empty input → empty output (no-op, never raises).
    """
    unfed: List[Tuple[str, str]] = []
    for name in indicator_names:
        source = get_source_for_indicator(name)
        if source not in LIVE_FED_SOURCES:
            unfed.append((name, source))
    return unfed
