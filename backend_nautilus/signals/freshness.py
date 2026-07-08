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

from dataclasses import dataclass, field
from typing import Dict, List, Tuple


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

    Thread-safe for READ (is_fresh / has_critical_stale) — touch() is called
    from the Nautilus actor thread and reads happen from the strategy thread.
    Because CPython dict writes are GIL-protected for individual key updates,
    this is safe in practice. If this ever moves to a multi-process model,
    add an explicit lock around touch().
    """

    def __init__(self, config: FreshnessConfig | None = None) -> None:
        self.config = config or FreshnessConfig()
        self._last_updated: Dict[str, float] = {}

    # ── Mutations ──────────────────────────────────────────────────────────

    def touch(self, source: str, now_ms: float) -> None:
        """Record that 'source' delivered fresh data at now_ms."""
        self._last_updated[source] = now_ms

    def reset(self) -> None:
        """Clear all timestamps. Call between backtest runs."""
        self._last_updated.clear()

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
