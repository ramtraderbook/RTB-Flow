"""No-look-ahead feature freeze — event ts boundary enforcement.

Requirement "No-Look-Ahead Feature Freeze" (spec.md): features/levels
attached to an event at timestamp `ts` MUST use only data with
timestamp <= ts. Prior-day Value Area MUST resolve to D-1's last 5m snapshot
(finalized profile), never today's forming profile.

RED until Batch 2 creates `backend/probability/events/detector.py` — the
module does not exist yet, so this fails at import time.

Fixtures are dict-shaped, mirroring the `(timestamp_ms, values)` pairs
`CacheStorage`/`DayCache.snapshots` actually produce
(`backend_nautilus/backtest/cache.py::RegistrySnapshot`), WITHOUT importing
`nautilus_trader` (design.md §6 "No-look-ahead" test-strategy row).
"""
from __future__ import annotations

import pytest

from backend.probability.events.detector import freeze_features_at, resolve_prior_day_vp

_DAY_MS = 86_400_000

# D-1 (day 10): two finalized 5m snapshots.
_D_MINUS_1_SNAPSHOTS = [
    (10 * _DAY_MS + 5 * 60_000, {"vah_1D": 100.0, "val_1D": 90.0, "vpoc_1D": 95.0}),
    (10 * _DAY_MS + 23 * 60 * 60_000, {"vah_1D": 101.0, "val_1D": 91.0, "vpoc_1D": 96.0}),
]
# D (day 11): today's in-progress profile — must NEVER leak into prior-day VP.
_D_SNAPSHOTS = [
    (11 * _DAY_MS + 5 * 60_000, {"vah_1D": 50.0, "val_1D": 40.0, "vpoc_1D": 45.0}),
]


def test_prior_day_vp_uses_only_d_minus_1_last_snapshot() -> None:
    event_ts = 11 * _DAY_MS + 5 * 60_000

    prior_vp = resolve_prior_day_vp(
        event_ts_ms=event_ts,
        d_minus_1_snapshots=_D_MINUS_1_SNAPSHOTS,
        d_snapshots=_D_SNAPSHOTS,
    )

    # Must equal D-1's LAST snapshot, never D's in-progress profile.
    assert prior_vp == {"vah_1D": 101.0, "val_1D": 91.0, "vpoc_1D": 96.0}


def test_feature_freeze_rejects_data_timestamped_after_event_ts() -> None:
    event_ts = 11 * _DAY_MS + 5 * 60_000
    future_snapshot = (event_ts + 60_000, {"vah_1D": 999.0})

    with pytest.raises(ValueError):
        freeze_features_at(event_ts_ms=event_ts, snapshots=[future_snapshot])


def test_feature_freeze_accepts_data_at_or_before_event_ts() -> None:
    event_ts = 11 * _DAY_MS + 5 * 60_000
    at_ts_snapshot = (event_ts, {"vah_1D": 100.0})
    before_ts_snapshot = (event_ts - 60_000, {"vah_1D": 99.0})

    frozen = freeze_features_at(event_ts_ms=event_ts, snapshots=[before_ts_snapshot, at_ts_snapshot])
    assert frozen == {"vah_1D": 100.0}  # last snapshot <= ts wins
