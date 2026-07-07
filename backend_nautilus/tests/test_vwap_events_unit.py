"""Unit tests for p1b-vwap-events: `_ReclaimTracker`, `_stretch`, `_slope_trend`.

Targets `backend_nautilus.indicators.general.vwap` (session constants: N=3,
INTERVAL=300s, DEADZONE=2.0bps, COOLDOWN=180s). The identical logic is
duplicated verbatim in `backend_nautilus.indicators.general.vwap_multiperiod`
(weekly constants) and in the two `backend/` mirrors — covered by
`test_vwap_cross_engine_parity.py` (byte-identity across engines) rather than
re-tested unit-by-unit here.
"""
from __future__ import annotations

import os
from collections import deque

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend_nautilus.indicators.general.vwap import (  # noqa: E402
    _ReclaimTracker,
    _slope_trend,
    _stretch,
    _SLOPE_FLAT_DEADZONE_BPS,
    _SLOPE_N,
)

_COOLDOWN_S = 180.0


# ─── _ReclaimTracker ────────────────────────────────────────────────────────

def test_reclaim_first_observation_never_fires() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=100.0, vwap=90.0, now_s=1_000.0, cooldown_s=_COOLDOWN_S)
    assert tracker.get(1_000.0, _COOLDOWN_S) is None
    assert tracker.last_side == "ABOVE"


def test_reclaim_below_to_above_fires_long_reclaim() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=90.0, vwap=100.0, now_s=1_000.0, cooldown_s=_COOLDOWN_S)  # BELOW, first obs
    tracker.update(price=110.0, vwap=100.0, now_s=1_010.0, cooldown_s=_COOLDOWN_S)  # crosses ABOVE
    assert tracker.get(1_010.0, _COOLDOWN_S) == "LONG_RECLAIM"


def test_reclaim_above_to_below_fires_short_reclaim() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=110.0, vwap=100.0, now_s=1_000.0, cooldown_s=_COOLDOWN_S)  # ABOVE, first obs
    tracker.update(price=90.0, vwap=100.0, now_s=1_010.0, cooldown_s=_COOLDOWN_S)  # crosses BELOW
    assert tracker.get(1_010.0, _COOLDOWN_S) == "SHORT_RECLAIM"


def test_reclaim_no_crossing_stays_none() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=110.0, vwap=100.0, now_s=1_000.0, cooldown_s=_COOLDOWN_S)  # first obs, ABOVE
    tracker.update(price=115.0, vwap=100.0, now_s=1_010.0, cooldown_s=_COOLDOWN_S)  # still ABOVE
    assert tracker.get(1_010.0, _COOLDOWN_S) is None


def test_reclaim_cooldown_suppresses_refire_and_invalidates_signal() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=90.0, vwap=100.0, now_s=0.0, cooldown_s=_COOLDOWN_S)  # first obs BELOW
    tracker.update(price=110.0, vwap=100.0, now_s=10.0, cooldown_s=_COOLDOWN_S)  # BELOW->ABOVE fires
    assert tracker.get(10.0, _COOLDOWN_S) == "LONG_RECLAIM"

    # New (opposite) crossing at +60s — cooldown (180s) not yet elapsed since fire at t=10.
    tracker.update(price=90.0, vwap=100.0, now_s=70.0, cooldown_s=_COOLDOWN_S)
    assert tracker.get(70.0, _COOLDOWN_S) is None, (
        "re-crossing inside cooldown window must suppress re-fire AND invalidate the stale signal"
    )
    assert tracker.last_side == "BELOW", "position tracking (last_side) must keep updating regardless of cooldown"


def test_reclaim_fires_again_after_cooldown_elapses() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=90.0, vwap=100.0, now_s=0.0, cooldown_s=_COOLDOWN_S)  # first obs BELOW
    tracker.update(price=110.0, vwap=100.0, now_s=10.0, cooldown_s=_COOLDOWN_S)  # fires LONG_RECLAIM at t=10
    tracker.update(price=90.0, vwap=100.0, now_s=70.0, cooldown_s=_COOLDOWN_S)  # suppressed re-crossing

    # Cooldown elapsed relative to the last successful fire (t=10 + 180 = 190).
    tracker.update(price=110.0, vwap=100.0, now_s=200.0, cooldown_s=_COOLDOWN_S)
    assert tracker.get(200.0, _COOLDOWN_S) == "LONG_RECLAIM"


def test_reclaim_reset_clears_last_side_no_phantom_fire() -> None:
    tracker = _ReclaimTracker()
    tracker.update(price=90.0, vwap=100.0, now_s=0.0, cooldown_s=_COOLDOWN_S)  # BELOW
    tracker.update(price=110.0, vwap=100.0, now_s=10.0, cooldown_s=_COOLDOWN_S)  # fires LONG_RECLAIM

    tracker.reset()
    assert tracker.last_side is None

    # First post-reset observation must not false-fire, regardless of side.
    tracker.update(price=90.0, vwap=100.0, now_s=500.0, cooldown_s=_COOLDOWN_S)
    assert tracker.last_side == "BELOW"


def test_reclaim_reset_clears_fire_state_no_phantom_signal_within_cooldown() -> None:
    """C1 regression: a reclaim that fired just before a session/weekly reset must
    NOT keep being reported after reset(), even if still inside the cooldown window
    of the original fire — the new period's VWAP restarted from scratch, so the
    old fire is a phantom signal (judgment-day round 1, confirmed by both judges).
    """
    tracker = _ReclaimTracker()
    tracker.update(price=90.0, vwap=100.0, now_s=0.0, cooldown_s=_COOLDOWN_S)  # BELOW, first obs
    tracker.update(price=110.0, vwap=100.0, now_s=10.0, cooldown_s=_COOLDOWN_S)  # fires LONG_RECLAIM at t=10
    assert tracker.get(10.0, _COOLDOWN_S) == "LONG_RECLAIM"

    tracker.reset()  # simulates session/weekly boundary reset right after the fire

    assert tracker.fire_side is None
    assert tracker.fire_s == float("-inf")

    # Still well within the original cooldown window (10 + 180 = 190) — without the
    # fix, get() would still return "LONG_RECLAIM" here even though last_side/VWAP
    # restarted for the new period.
    assert tracker.get(15.0, _COOLDOWN_S) is None


# ─── _stretch ───────────────────────────────────────────────────────────────

def test_stretch_normal_within_1sd() -> None:
    assert _stretch(price=100.0, vwap=100.0, sd=5.0) == "NORMAL"
    assert _stretch(price=104.9, vwap=100.0, sd=5.0) == "NORMAL"
    assert _stretch(price=95.1, vwap=100.0, sd=5.0) == "NORMAL"


def test_stretch_above_1sd_but_within_2sd() -> None:
    assert _stretch(price=106.0, vwap=100.0, sd=5.0) == "STRETCHED_ABOVE_1SD"
    assert _stretch(price=110.0, vwap=100.0, sd=5.0) == "STRETCHED_ABOVE_1SD"  # at upper 2SD boundary


def test_stretch_above_2sd() -> None:
    assert _stretch(price=110.01, vwap=100.0, sd=5.0) == "STRETCHED_ABOVE_2SD"


def test_stretch_below_1sd_and_2sd_mirror() -> None:
    assert _stretch(price=94.0, vwap=100.0, sd=5.0) == "STRETCHED_BELOW_1SD"
    assert _stretch(price=90.0, vwap=100.0, sd=5.0) == "STRETCHED_BELOW_1SD"  # at lower 2SD boundary
    assert _stretch(price=89.99, vwap=100.0, sd=5.0) == "STRETCHED_BELOW_2SD"


def test_stretch_none_when_sd_not_ready() -> None:
    assert _stretch(price=100.0, vwap=100.0, sd=0.0) is None
    assert _stretch(price=100.0, vwap=100.0, sd=-1.0) is None
    assert _stretch(price=100.0, vwap=100.0, sd=None) is None


def test_stretch_none_when_vwap_missing() -> None:
    assert _stretch(price=100.0, vwap=None, sd=5.0) is None
    assert _stretch(price=100.0, vwap=0.0, sd=5.0) is None


# ─── _slope_trend ───────────────────────────────────────────────────────────

def test_slope_none_when_buffer_not_full() -> None:
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    buf.append((0, 100.0))
    buf.append((1, 100.5))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) is None


def test_slope_rising_beyond_deadzone() -> None:
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    for i, v in enumerate([100_000.0, 100_005.0, 100_010.0, 100_050.0]):  # +50bps over 3 buckets
        buf.append((i, v))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) == "RISING"


def test_slope_falling_beyond_deadzone() -> None:
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    for i, v in enumerate([100_000.0, 99_995.0, 99_990.0, 99_950.0]):  # -50bps over 3 buckets
        buf.append((i, v))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) == "FALLING"


def test_slope_flat_within_deadzone() -> None:
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    # +1bps change over 3 buckets, inside the 2.0bps deadzone.
    for i, v in enumerate([100_000.0, 100_003.0, 100_005.0, 100_010.0]):
        buf.append((i, v))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) == "FLAT"


def test_slope_none_when_bucket_gap_stretches_window() -> None:
    """W1 regression: if a whole INTERVAL bucket has no trades, the sampled buffer
    still has n+1 entries but they no longer span exactly N contiguous buckets —
    the effective lookback silently stretched (e.g. nominal 15m window becomes
    32m). Must return None instead of lying about the window (judgment-day round
    1, confirmed by both judges)."""
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    # Buckets 0, 1, 2 sampled normally, then bucket 3,4,5 have no trades (gap),
    # so the next sample lands on bucket 6 — buffer keeps last 4 entries
    # (maxlen=N+1=4): buckets 0,1,2,6 — span is 6, not N=3.
    for bucket, vwap in [(0, 100_000.0), (1, 100_050.0), (2, 100_100.0), (6, 100_150.0)]:
        buf.append((bucket, vwap))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) is None


def test_slope_contiguous_buckets_still_classify_as_before() -> None:
    """Sanity check that the contiguity fix does not break the normal (no-gap)
    path: buckets 0..N contiguous must still classify RISING/FALLING/FLAT."""
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    for i, v in enumerate([100_000.0, 100_005.0, 100_010.0, 100_050.0]):  # +50bps, contiguous 0..3
        buf.append((i, v))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) == "RISING"


def test_slope_reset_clears_buffer_back_to_none() -> None:
    buf: deque = deque(maxlen=_SLOPE_N + 1)
    for i, v in enumerate([100.0, 100.1, 100.2, 100.3]):
        buf.append((i, v))
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) is not None

    buf.clear()
    assert _slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS) is None


# ─── Determinism (spec: "Backtest determinism preserved") ─────────────────

def _run_reclaim_sequence(tracker: _ReclaimTracker) -> list[str | None]:
    """Deterministic synthetic price/vwap/time sequence exercising fires + cooldown."""
    observations = [
        (90.0, 100.0, 0.0),
        (110.0, 100.0, 10.0),   # LONG_RECLAIM
        (90.0, 100.0, 70.0),    # suppressed (within cooldown)
        (110.0, 100.0, 200.0),  # LONG_RECLAIM again (cooldown elapsed)
        (90.0, 100.0, 500.0),   # SHORT_RECLAIM
    ]
    results: list[str | None] = []
    for price, vwap, now_s in observations:
        tracker.update(price, vwap, now_s, _COOLDOWN_S)
        results.append(tracker.get(now_s, _COOLDOWN_S))
    return results


def test_reclaim_tracker_is_deterministic_across_reruns() -> None:
    run1 = _run_reclaim_sequence(_ReclaimTracker())
    run2 = _run_reclaim_sequence(_ReclaimTracker())
    assert run1 == run2


def test_slope_trend_is_deterministic_across_reruns() -> None:
    samples = [(i, 100_000.0 + i * 7.0) for i in range(6)]

    def _run() -> list[str | None]:
        buf: deque = deque(maxlen=_SLOPE_N + 1)
        out: list[str | None] = []
        for bucket, vwap in samples:
            buf.append((bucket, vwap))
            out.append(_slope_trend(buf, _SLOPE_N, _SLOPE_FLAT_DEADZONE_BPS))
        return out

    assert _run() == _run()
