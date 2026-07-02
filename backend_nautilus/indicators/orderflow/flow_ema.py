"""FlowEmaCalculator — EMA of bar-close `delta_{tf}`, per timeframe.

Pure recurrence, no wall-clock, no daily reset (contrast with
`DeltaCalculator`, which resets `_session_delta` on UTC day boundaries).
Flow EMA is a continuous smoothing/trend indicator — its state persists
across days by design (Track A, flow-ema-indicator proposal, decision #2).

Period per TF reuses `DELTA_ACCUM_BARS_BY_TF` (decision #1, LOCKED default):
  5m=96, 15m=64, 1h=24, 4h=42, 1D=30.
Standard span EMA: `alpha = 2 / (period + 1)`.
Seed = first-value (decision #3): `ema_0 = first delta_{tf}` closed-bar
value, NOT an SMA warmup. Cold/flat for ~`period` bars until steady-state,
identical in live+backtest (documented known limitation, not a fidelity bug).
"""
from __future__ import annotations

from backend_nautilus.indicators.orderflow.delta import (
    DELTA_ACCUM_BARS_BY_TF,
    TIMEFRAMES,
)


class FlowEmaCalculator:
    """Running EMA of bar-close delta values, one state per timeframe."""

    def __init__(self) -> None:
        self._alpha: dict[str, float] = {
            tf: 2.0 / (period + 1) for tf, period in DELTA_ACCUM_BARS_BY_TF.items()
        }
        self._ema: dict[str, float | None] = {tf: None for tf in TIMEFRAMES}

    def update(self, timeframe: str, delta_value: float) -> float:
        """Update and return the running EMA for `timeframe` with the latest
        bar-close delta value.

        First call for a timeframe seeds `ema = delta_value` (first-value
        seed). Subsequent calls apply the standard EMA recurrence.
        """
        alpha = self._alpha[timeframe]
        prev = self._ema[timeframe]
        new_ema = delta_value if prev is None else alpha * delta_value + (1.0 - alpha) * prev
        self._ema[timeframe] = new_ema
        return new_ema

    def get(self, timeframe: str) -> float | None:
        """Current EMA value for `timeframe`, or None before the first update."""
        return self._ema[timeframe]
