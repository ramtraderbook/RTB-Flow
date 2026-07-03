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
  trade_velocity_rate         — trades/sec of the PEAK bucket closed in the
                                 most recent add_trade() batch (see
                                 `TradeVelocityCalculator.add_trade` for the
                                 batch/peak semantics that keep a burst
                                 bucket from being swallowed by a trailing
                                 empty gap bucket in the same batch)
  trade_velocity_z            — z-score of that PEAK bucket's rate vs the
                                 rolling baseline (deque(maxlen=ROLLING_WINDOW))
  trade_velocity_bucket_count — total closed buckets (monotonic, warmup
                                 visibility) — always the running total, even
                                 when rate/z above belong to an earlier
                                 bucket in the same batch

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
        more buckets to close, else None (trade landed inside the still-open
        current bucket).

        Batch/peak semantics (fix-round Fix 1): when a single call closes
        MULTIPLE buckets — the bucket that was accumulating trades, plus any
        intervening empty gap buckets — the PUBLISHED rate/z belong to the
        batch's PEAK bucket, not necessarily the last one closed. In
        practice the bucket that was accumulating trades is the only bucket
        in the batch that can be nonzero (every gap bucket below is empty by
        construction), so its rate is always >= every gap bucket's rate
        (0.0) and it IS the peak — this guarantees a burst bucket followed
        by a quiet bucket in the same batch still surfaces the burst instead
        of being silently overwritten by the trailing 0.0.
        `trade_velocity_bucket_count` is UNCHANGED by this: it always
        publishes the running TOTAL of closed buckets (monotonic), even
        though the rate/z it accompanies belong to an earlier bucket in the
        same batch.

        Bound (fix-round Fix 2): a batch's zero-bucket gap-fill loop is
        capped at `ROLLING_WINDOW` iterations. Beyond that many consecutive
        zero-bucket closures the rolling deque (`maxlen=ROLLING_WINDOW`) is
        already fully evicted to an all-zero window, so pushing further
        zeros is a no-op on observable state (`_closed_rates` content,
        mean/std/z) — the remaining gap is fast-forwarded by directly
        advancing the logical counters instead of re-doing identical deque
        pushes. `_closed_bucket_count`/`_current_bucket_id` still reflect
        the TRUE gap size; only the redundant per-bucket deque work is
        skipped.
        """
        bucket_id = ts_event_ns // BUCKET_NS

        if self._current_bucket_id is None:
            self._current_bucket_id = bucket_id
            self._current_bucket_count = 1
            return None

        if bucket_id == self._current_bucket_id:
            self._current_bucket_count += 1
            return None

        # The bucket that was accumulating trades closes first — this is
        # the batch's peak (see docstring above).
        peak_result = self._close_bucket(self._current_bucket_count)

        gap = bucket_id - self._current_bucket_id - 1
        capped_gap = min(gap, ROLLING_WINDOW)
        for _ in range(capped_gap):
            self._close_bucket(0)

        extra = gap - capped_gap
        if extra > 0:
            # capped_gap == ROLLING_WINDOW here, so `_closed_rates` is
            # already ROLLING_WINDOW consecutive zeros -> std == 0 -> every
            # further zero closure would compute rate=0.0, z=0.0, and leave
            # the deque unchanged (maxlen eviction of a zero for a zero).
            # Fast-forward the logical counters only.
            self._closed_bucket_count += extra
            self._last_rate = 0.0
            self._last_z = 0.0

        self._current_bucket_id = bucket_id
        self._current_bucket_count = 1

        return {
            "trade_velocity_rate": peak_result["trade_velocity_rate"],
            "trade_velocity_z": peak_result["trade_velocity_z"],
            "trade_velocity_bucket_count": self._closed_bucket_count,
        }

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
