"""Intrabar sim-time-bucketed trade velocity z-score for Nautilus (Track A).

This is deliberately NOT the per-TF duplicate of the shipped
`trades_{tf}_zscore` (Módulo 3.0, `TradeActivityAnalyzer` — bar-close trade
count z-score). `trades_{tf}_zscore` is scale-invariant under
velocity = count / T for fixed per-TF T, so a per-TF velocity z-score would be
byte-identical to the existing indicator (see explore #2402). This module
instead buckets trades into FIXED 10s SIM-TIME windows (single global stream,
no `_{tf}` suffix) to expose genuine intrabar activity-pace bursts that a
5m/15m/... bar-close count is blind to.

Pure, deterministic, single-threaded: no randomness, no wall-clock reads
(`time.time()`/`time.monotonic()`/`datetime.now()` are FORBIDDEN in this
module — see `test_no_wall_clock_backtest_paths.py` and
`test_trade_velocity_parity.py::test_no_wall_clock_imports_in_module`).
Bucket assignment is keyed EXCLUSIVELY on each trade's own `ts_event`
(nanoseconds), never on arrival/delivery time — this guarantees identical
output in backtest replay and live.

Published keys (single global stream):
  trade_velocity_rate         — trades/sec of the last CLOSED bucket
  trade_velocity_z            — z-score of that bucket rate vs the rolling
                                 baseline (deque(maxlen=ROLLING_WINDOW))
  trade_velocity_bucket_count — total closed buckets (warmup visibility)

std=0 handling deliberately uses BOTH existing codebase conventions in
distinct roles (not a single inherited choice):
  - warmup (closed_bucket_count < ROLLING_WINDOW)  -> z = None
    (absent-data contract, mirrors trade_activity.py:98-102 `_zscore()`)
  - warm but flat (N buckets closed, sample std == 0) -> z = 0.0
    (mirrors volume_analyzer.py:247-249/362-366/427-431 "std>0 ? z : 0.0")
"""
from __future__ import annotations

from collections import deque

BUCKET_SECONDS: float = 10.0
BUCKET_NS: int = int(BUCKET_SECONDS) * 1_000_000_000
ROLLING_WINDOW: int = 180


def _sample_stddev(values) -> float:
    """Sample standard deviation (n-1 denominator), matching
    `volume_analyzer.py::_stddev` (Convention B). Returns 0.0 if n < 2."""
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / (n - 1)
    return variance ** 0.5


class TradeVelocityCalculator:
    """Deterministic sim-time-bucketed trade velocity z-score calculator.

    Callers feed each trade's `ts_event` (nanoseconds) in strictly ascending
    order via `add_trade()`. A bucket closes the moment an incoming trade's
    `ts_event` crosses into a new `bucket_id = ts_event // BUCKET_NS` — never
    on a timer. Any bucket_ids skipped between the previous open bucket and
    the new one are closed as zero-trade (rate 0.0) buckets, so gaps are
    counted, not silently dropped (keeps `trade_velocity_bucket_count` and
    the rolling baseline honest).
    """

    def __init__(self) -> None:
        self._current_bucket_id: int | None = None
        self._current_bucket_count: int = 0
        self._closed_rates: deque[float] = deque(maxlen=ROLLING_WINDOW)
        self._closed_bucket_count: int = 0
        self._last_rate: float | None = None
        self._last_z: float | None = None

    def add_trade(self, ts_event_ns: int) -> dict | None:
        """Process one trade's sim-time timestamp (nanoseconds).

        Returns the closed-bucket snapshot dict if this trade caused one or
        more buckets to close (the snapshot reflects the LAST bucket closed
        in that sequence), else None (trade landed inside the still-open
        current bucket).
        """
        bucket_id = ts_event_ns // BUCKET_NS

        if self._current_bucket_id is None:
            self._current_bucket_id = bucket_id
            self._current_bucket_count = 1
            return None

        if bucket_id == self._current_bucket_id:
            self._current_bucket_count += 1
            return None

        result = self._close_bucket(self._current_bucket_count)
        gap = bucket_id - self._current_bucket_id - 1
        for _ in range(gap):
            result = self._close_bucket(0)

        self._current_bucket_id = bucket_id
        self._current_bucket_count = 1
        return result

    def _close_bucket(self, count: int) -> dict:
        rate = count / BUCKET_SECONDS
        self._closed_rates.append(rate)
        self._closed_bucket_count += 1
        self._last_rate = rate

        if self._closed_bucket_count < ROLLING_WINDOW:
            z = None
        else:
            mean = sum(self._closed_rates) / len(self._closed_rates)
            std = _sample_stddev(self._closed_rates)
            z = 0.0 if std == 0.0 else (rate - mean) / std

        self._last_z = z
        return self.snapshot()

    def snapshot(self) -> dict:
        """Return the current public keys (last closed bucket's state)."""
        return {
            "trade_velocity_rate": self._last_rate,
            "trade_velocity_z": self._last_z,
            "trade_velocity_bucket_count": self._closed_bucket_count,
        }
