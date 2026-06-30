"""FundingCalculator — Nautilus port of legacy FundingTracker (10 keys).

Fidelity-inviolable: no wall-clock, exact key compatibility with legacy.
Absent-data contract: all 10 keys publish `None`.

Published keys:
  funding_rate_current      — current rate × 100 (float, 6 decimal places)
  funding_rate_annualized   — rate × 3 × 365 × 100 (float, 4 decimal places)
  next_funding_time         — next funding settlement timestamp (int, ms)
  next_funding_countdown_s  — seconds until next funding (float)
  funding_direction         — "long_pays" | "short_pays" | "neutral"
  funding_trend             — "rising" | "falling" | "flat"
  funding_hours_in_zone     — consecutive hours in current zone (float)
  funding_prev_settlement   — rate from ~8h ago × 100, or None (float|None)
  funding_avg_recent        — average of all history × 100 (float)
  funding_history           — list of {rate, timestamp} dicts

Local constants match legacy FundingTracker exactly. No backend.config
dependency.
"""
from __future__ import annotations

from collections import deque
from typing import Any

# ── Local constants (exact legacy match, no backend.config) ─────────────

SAMPLE_INTERVAL_S: int = 1800     # 1 sample every 30 minutes
HISTORY_SIZE: int = 48            # 48 × 30min = 24h of history
SETTLEMENT_LOOKBACK: int = 16     # 16 × 30min ≈ 8h → previous funding cycle
TREND_THRESHOLD: float = 0.00001  # Δrate minimum to declare trend (~0.001%)

# ── FundingCalculator ───────────────────────────────────────────────────


class FundingCalculator:
    """Process funding rate data from markPrice stream.

    Samples every 30 minutes to maintain 24h of useful history.
    The mark stream arrives every second but the rate changes slowly,
    so sampling avoids storing data with no signal value.

    Sim-time compliance:
      - All timestamps come from event["timestamp"] (sim-time in backtest,
        wall-clock in live injection).
      - Zero wall-clock calls in indicator logic.
      - The `MissingSimTimeError` guard fires from the actor layer, not here.
    """

    def __init__(self) -> None:
        self._history: deque[dict] = deque(maxlen=HISTORY_SIZE)
        self._last_sample_ts_s: float = 0.0
        self._last_rate: float = 0.0
        self._last_next_time: int = 0
        self._last_ts_ms: float = 0.0
        # Cache the last update result for get_all_indicators()
        self._last_result: dict[str, Any] | None = None

    # ------------------------------------------------------------------
    # Core update — matches legacy FundingTracker.update() byte-exact
    # ------------------------------------------------------------------

    def update(self, data: dict[str, Any]) -> dict[str, Any]:
        """Update with markPrice stream data and return all indicators.

        Args:
            data: dict with keys:
                funding_rate (float): current funding rate (raw, not ×100)
                next_funding_time (int): next settlement timestamp ms
                timestamp (float|int): event timestamp ms

        Returns:
            dict with all 10 funding indicator keys.
        """
        rate = float(data.get("funding_rate", 0.0))
        next_time = int(data.get("next_funding_time", 0))
        ts_ms = float(data.get("timestamp") or self._last_ts_ms or self._last_next_time or 0.0)
        ts_s = ts_ms / 1000.0

        self._last_rate = rate
        self._last_next_time = next_time
        self._last_ts_ms = ts_ms

        # Save sample every 30 minutes (sim-time)
        if ts_s - self._last_sample_ts_s >= SAMPLE_INTERVAL_S:
            self._history.append({"rate": rate, "timestamp": ts_ms})
            self._last_sample_ts_s = ts_s

        hist = list(self._history)

        # ── Direction ──────────────────────────────────────────────────
        direction: str
        if rate > 0:
            direction = "long_pays"
        elif rate < 0:
            direction = "short_pays"
        else:
            direction = "neutral"

        # ── Countdown to next funding ───────────────────────────────────
        now_ms = ts_ms
        countdown_s = max(0.0, (next_time - now_ms) / 1000.0) if next_time else 0.0

        # ── Trend (first vs last history entry) ─────────────────────────
        trend = "flat"
        if len(hist) >= 2:
            delta = hist[-1]["rate"] - hist[0]["rate"]
            if delta > TREND_THRESHOLD:
                trend = "rising"
            elif delta < -TREND_THRESHOLD:
                trend = "falling"

        # ── Hours in current zone (consecutive same-sign samples) ───────
        hours_in_zone = 0.0
        if hist:
            current_sign = 1 if rate >= 0 else -1
            consecutive = 0
            for entry in reversed(hist):
                entry_sign = 1 if entry["rate"] >= 0 else -1
                if entry_sign == current_sign:
                    consecutive += 1
                else:
                    break
            hours_in_zone = round(consecutive * SAMPLE_INTERVAL_S / 3600.0, 1)

        # ── Previous settlement rate (~8h ago) ──────────────────────────
        prev_settlement: float | None = None
        if len(hist) >= SETTLEMENT_LOOKBACK:
            prev_settlement = round(hist[-SETTLEMENT_LOOKBACK]["rate"] * 100.0, 6)

        # ── Average of available history (honest, no fabrication) ───────
        avg_recent: float
        if hist:
            avg_recent = round(sum(h["rate"] for h in hist) / len(hist) * 100.0, 6)
        else:
            avg_recent = 0.0

        result = {
            "funding_rate_current":      round(rate * 100.0, 6),
            "funding_rate_annualized":   round(rate * 3.0 * 365.0 * 100.0, 4),
            "next_funding_time":         next_time,
            "next_funding_countdown_s":  round(countdown_s, 1),
            "funding_direction":         direction,
            "funding_trend":             trend,
            "funding_hours_in_zone":     hours_in_zone,
            "funding_prev_settlement":   prev_settlement,
            "funding_avg_recent":        avg_recent,
            "funding_history": [
                {"rate": round(h["rate"] * 100.0, 6), "timestamp": h["timestamp"]}
                for h in hist
            ],
        }
        self._last_result = result
        return result

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_all_indicators(self) -> dict[str, Any]:
        """Return current indicator snapshot (cached last update result).

        When no events have been fed, returns baseline defaults matching the
        legacy behavior of a freshly-initialized FundingTracker with no history.
        This is NOT the absent-data None contract (use get_none_snapshot() for that).
        """
        if self._last_result is not None:
            return self._last_result
        return {
            "funding_rate_current":      0.0,
            "funding_rate_annualized":   0.0,
            "next_funding_time":         0,
            "next_funding_countdown_s":  0.0,
            "funding_direction":         "neutral",
            "funding_trend":             "flat",
            "funding_hours_in_zone":     0.0,
            "funding_prev_settlement":   None,
            "funding_avg_recent":        0.0,
            "funding_history":           [],
        }

    def get_none_snapshot(self) -> dict[str, None]:
        """Return None for all 10 funding keys — absent-data contract.

        When no funding mark data is available (no Parquet, no live stream),
        all keys MUST publish None. YAML conditions referencing funding_*
        evaluate as non-triggering under None.
        """
        return {
            "funding_rate_current":      None,
            "funding_rate_annualized":   None,
            "next_funding_time":         None,
            "next_funding_countdown_s":  None,
            "funding_direction":         None,
            "funding_trend":             None,
            "funding_hours_in_zone":     None,
            "funding_prev_settlement":   None,
            "funding_avg_recent":        None,
            "funding_history":           None,
        }
