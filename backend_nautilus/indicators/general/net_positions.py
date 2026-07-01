"""NetPositionsCalculator — Nautilus port of legacy NetPositionTracker (8 keys).

Fidelity-inviolable: no wall-clock, exact key compatibility with legacy.
Absent-data contract: all 8 keys publish `None`.

Published keys:
  net_ls_ratio      — Long/Short ratio (float, 4 decimal places)
  net_long_pct      — Long percentage (float, 2 decimal places)
  net_short_pct     — Short percentage (float, 2 decimal places)
  net_trend_1h      — Trend direction over last 1h ("rising"|"falling"|"flat")
  net_trend_4h      — Trend direction over last 4h ("rising"|"falling"|"flat")
  net_percentile_7d — Percentile within 7-day range (float|None)
  net_divergence    — Price vs position divergence dict
  timestamp         — Latest event timestamp ms (int)

Local constants match legacy NetPositionTracker exactly. No backend.config
dependency. Sim-time only — zero wall-clock calls.
"""
from __future__ import annotations

from collections import deque
from typing import Any

# ── Local constants (exact legacy match) ────────────────────────────────

SHORT_HISTORY_SIZE: int = 100    # 8h at 5m intervals
WEEK_HISTORY_SIZE: int = 168     # 7d at 1h intervals
_ONE_HOUR_MS: int = 3_600_000
_FIVE_MIN_MS: int = 300_000

# Thresholds for divergence (exact legacy match)
_DIVERGENCE_PRICE_THRESHOLD_PCT: float = 0.5
_DIVERGENCE_NET_THRESHOLD_PCT: float = 0.05


def _calc_trend(values: list[float]) -> str:
    """Linear regression slope to determine trend direction.

    Byte-exact port of NetPositionTracker._calc_trend().
    """
    n = len(values)
    if n < 3:
        return "flat"
    x_mean = (n - 1) / 2.0
    y_mean = sum(values) / n
    numerator = sum((i - x_mean) * (v - y_mean) for i, v in enumerate(values))
    denominator = sum((i - x_mean) ** 2 for i in range(n))
    if denominator == 0:
        return "flat"
    slope = numerator / denominator
    slope_pct = (slope / y_mean * 100) if y_mean > 0 else 0.0
    if slope_pct > 0.1:
        return "rising"
    if slope_pct < -0.1:
        return "falling"
    return "flat"


class NetPositionsCalculator:
    """Process topLongShortPositionRatio data from REST polling.

    Sample event format (matching Binance endpoint):
        timestamp      (int): event timestamp ms
        longAccount    (float): long account ratio (0-1)
        shortAccount   (float): short account ratio (0-1)
        longShortRatio (float): long/short ratio
        price          (float): current price for divergence calc

    Sim-time compliance:
        - All timestamps come from event["timestamp"] (sim-time in backtest,
          wall-clock in live injection at the actor boundary).
        - Zero wall-clock calls in indicator logic.
    """

    def __init__(self) -> None:
        self._history_short: deque[dict] = deque(maxlen=SHORT_HISTORY_SIZE)
        self._history_week: deque[float] = deque(maxlen=WEEK_HISTORY_SIZE)
        self._price_history_short: deque[float] = deque(maxlen=SHORT_HISTORY_SIZE)

        self._last_week_feed_ts_ms: float = 0.0
        self._current_price: float = 0.0

        # Cache the last result for get_all_indicators()
        self._last_result: dict[str, Any] | None = None

    # ------------------------------------------------------------------
    # Core feed — matches legacy NetPositionTracker byte-exact
    # ------------------------------------------------------------------

    def feed(self, event: dict[str, Any]) -> dict[str, Any]:
        """Feed one poll event and return all indicators.

        Args:
            event: dict with keys:
                timestamp (int): event timestamp ms
                longAccount (float): long account ratio [0, 1]
                shortAccount (float): short account ratio [0, 1]
                longShortRatio (float): long/short ratio
                price (float): current price

        Returns:
            dict with all 8 net_* indicator keys.
        """
        long_pct = float(event.get("longAccount", 0.0)) * 100
        short_pct = float(event.get("shortAccount", 0.0)) * 100
        ls_ratio = float(event.get("longShortRatio", 0.0))
        price = float(event.get("price", 0.0))
        ts_ms = int(event["timestamp"])

        self._current_price = price
        self._price_history_short.append(price)

        # ── Store in short history ───────────────────────────────────────
        snap = {
            "ratio": ls_ratio,
            "long": long_pct,
            "short": short_pct,
            "timestamp": ts_ms,
        }
        self._history_short.append(snap)

        # Feed week history every hour
        if ts_ms - self._last_week_feed_ts_ms >= _ONE_HOUR_MS:
            self._history_week.append(ls_ratio)
            self._last_week_feed_ts_ms = ts_ms

        hist_short = list(self._history_short)
        short_vals = [h["ratio"] for h in hist_short]

        # ── Trend 1h (last 12 samples = 60m) ─────────────────────────────
        trend_1h = "flat"
        if len(short_vals) >= 6:
            trend_1h = _calc_trend(short_vals[-12:])

        # ── Trend 4h (last 48 samples = 240m) ────────────────────────────
        trend_4h = "flat"
        if len(short_vals) >= 12:
            trend_4h = _calc_trend(short_vals[-48:])

        # ── Percentile 7d ────────────────────────────────────────────────
        week_vals = list(self._history_week)
        percentile_7d: float | None = None
        if len(week_vals) >= 24:  # at least 24h of data
            week_min = min(week_vals)
            week_max = max(week_vals)
            week_range = week_max - week_min
            if week_range > 0:
                percentile_7d = round((ls_ratio - week_min) / week_range * 100, 1)
            else:
                percentile_7d = 50.0

        # ── Divergence ────────────────────────────────────────────────────
        divergence = self._calc_divergence(ls_ratio, hist_short)

        result = {
            "net_ls_ratio": round(ls_ratio, 4),
            "net_long_pct": round(long_pct, 2),
            "net_short_pct": round(short_pct, 2),
            "net_trend_1h": trend_1h,
            "net_trend_4h": trend_4h,
            "net_percentile_7d": percentile_7d,
            "net_divergence": divergence,
            "timestamp": ts_ms,
        }
        self._last_result = result
        return result

    # ------------------------------------------------------------------
    # Divergence — byte-exact port of NetPositionTracker._calc_divergence
    # ------------------------------------------------------------------

    def _calc_divergence(self, current_ratio: float, hist_short: list[dict]) -> dict:
        """Calculate price vs net position divergence (whales signal)."""
        price_vals = list(self._price_history_short)

        lookback = 48  # ~4h at 5m intervals

        if len(hist_short) < 10 or len(price_vals) < 10:
            return {
                "type": "NEUTRAL",
                "signal": "NEUTRAL",
                "ratio_change": 0.0,
                "price_change_pct": 0.0,
            }

        ref_entry = hist_short[-lookback] if len(hist_short) >= lookback else hist_short[0]
        ref_ratio = ref_entry["ratio"]
        ratio_change = current_ratio - ref_ratio

        ref_price = price_vals[-lookback] if len(price_vals) >= lookback else price_vals[0]
        price_change_pct = (
            ((self._current_price - ref_price) / ref_price * 100)
            if ref_price > 0
            else 0.0
        )

        # Evaluate
        ratio_up = ratio_change > _DIVERGENCE_NET_THRESHOLD_PCT
        ratio_down = ratio_change < -_DIVERGENCE_NET_THRESHOLD_PCT
        price_up = price_change_pct > _DIVERGENCE_PRICE_THRESHOLD_PCT
        price_down = price_change_pct < -_DIVERGENCE_PRICE_THRESHOLD_PCT

        if ratio_up and price_down:
            div_type = "BULLISH_DIVERGENCE"
            signal = "WHALES_BUYING_DIP"
        elif ratio_down and price_up:
            div_type = "BEARISH_DIVERGENCE"
            signal = "WHALES_SELLING_PUMP"
        elif ratio_up and price_up:
            div_type = "BULLISH_CONFIRMATION"
            signal = "TREND_CONFIRM"
        elif ratio_down and price_down:
            div_type = "BEARISH_CONFIRMATION"
            signal = "TREND_CONFIRM"
        else:
            div_type = "NEUTRAL"
            signal = "NEUTRAL"

        return {
            "type": div_type,
            "signal": signal,
            "ratio_change": round(ratio_change, 4),
            "price_change_pct": round(price_change_pct, 2),
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_all_indicators(self) -> dict[str, Any]:
        """Return current indicator snapshot (cached last feed result).

        When no events have been fed, returns baseline defaults matching the
        legacy behavior of a freshly-initialized NetPositionTracker with no
        history. This is NOT the absent-data None contract (use
        get_none_snapshot() for that).
        """
        if self._last_result is not None:
            return self._last_result
        return {
            "net_ls_ratio": 0.0,
            "net_long_pct": 0.0,
            "net_short_pct": 0.0,
            "net_trend_1h": "flat",
            "net_trend_4h": "flat",
            "net_percentile_7d": None,
            "net_divergence": {
                "type": "NEUTRAL",
                "signal": "NEUTRAL",
                "ratio_change": 0.0,
                "price_change_pct": 0.0,
            },
            "timestamp": 0,
        }

    def get_none_snapshot(self) -> dict[str, None]:
        """Return None for all 8 net_* keys — absent-data contract.

        When no REST data is available (no seeding, no live feed),
        all keys MUST publish None. YAML conditions referencing net_*
        evaluate as non-triggering under None.
        """
        return {
            "net_ls_ratio": None,
            "net_long_pct": None,
            "net_short_pct": None,
            "net_trend_1h": None,
            "net_trend_4h": None,
            "net_percentile_7d": None,
            "net_divergence": None,
            "timestamp": None,
        }
