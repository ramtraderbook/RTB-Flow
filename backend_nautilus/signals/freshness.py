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
        # NOTE (P1.3 debt): this threshold is currently DEAD config — "open_interest"
        # is NOT in critical_sources and nothing calls touch("open_interest") /
        # is_fresh("open_interest") in production, so a stale OI value during a REST
        # gap is not gated (see the stale-OI comments in oi_tracker_actor/oi_signals_actor).
        # Wiring this up is deferred to the Nivel-2 freshness work (P1.3).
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
