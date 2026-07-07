"""Cross-engine parity for the VWAP session calculator (Module 3.0 audit, finding #2/systemic).

The existing test_vwap_parity.py compares the Nautilus ACTOR against the Nautilus
CALCULATOR — it never compares Legacy `backend/` vs Nautilus `backend_nautilus/`,
so the project's "byte-identical Legacy≡Nautilus" invariant was UNVERIFIED for
VWAP and could drift silently. This feeds identical trades to BOTH engines'
`VWAPMultiPeriod` and asserts every published key is byte-identical — locking the
invariant (including the std-dev bands).
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.general.vwap import VWAPMultiPeriod as LegacyVWAP  # noqa: E402
from backend_nautilus.indicators.general.vwap import VWAPMultiPeriod as NautilusVWAP  # noqa: E402
from backend.indicators.general.vwap_multiperiod import (  # noqa: E402
    MultiPeriodVWAPCalculator as LegacyWeeklyVWAP,
)
from backend_nautilus.indicators.general.vwap_multiperiod import (  # noqa: E402
    MultiPeriodVWAPCalculator as NautilusWeeklyVWAP,
)

# 2026-02-26 12:00:00 UTC, within a single UTC day (no session reset mid-run).
_DAY_BASE_MS = 1_772_107_200_000

# p1b-vwap-events: the 3 new keys, both periods — must be byte-identical
# (including both-None cases) across engines.
_P1B_SESSION_KEYS = ["vwap_session_reclaim", "vwap_session_stretch", "vwap_session_slope"]
_P1B_WEEKLY_KEYS = ["vwap_weekly_reclaim", "vwap_weekly_stretch", "vwap_weekly_slope"]


def _trade(i: int) -> dict:
    # Deterministic varied price/qty around 68k; buyer/seller alternating.
    return {
        "timestamp": _DAY_BASE_MS + i * 1_000,
        "price": 68_000.0 + (i % 7) * 12.5 - (i % 3) * 5.0,
        "quantity": round(0.05 + (i % 5) * 0.031, 8),
        "is_buyer_maker": i % 2 == 0,
    }


def test_vwap_session_byte_identical_across_engines() -> None:
    legacy = LegacyVWAP()
    nautilus = NautilusVWAP()

    for i in range(500):
        t = _trade(i)
        legacy.update_trade(t)
        nautilus.update_trade(t)

    leg = legacy.get_indicators()
    nau = nautilus.get_indicators()

    assert set(leg.keys()) == set(nau.keys()), (
        f"key set differs: legacy-only={set(leg) - set(nau)}, nautilus-only={set(nau) - set(leg)}"
    )
    for key in leg:
        assert leg[key] == nau[key], (
            f"Legacy↔Nautilus VWAP divergence on {key}: {leg[key]!r} != {nau[key]!r}"
        )

    # Sanity: the run actually produced a real VWAP + non-degenerate bands.
    assert nau["vwap_session"] > 0.0
    assert nau["vwap_session_1sd_upper"] > nau["vwap_session"] > nau["vwap_session_1sd_lower"]


def test_vwap_session_p1b_reclaim_stretch_slope_byte_identical() -> None:
    """p1b-vwap-events: dedicated scenario forcing reclaim crossings + slope
    buckets, session period. The generic test above already asserts full key-set
    byte-identity (covers these keys too); this adds a scenario that actually
    exercises non-None reclaim/slope values rather than warmup-None defaults.
    """
    legacy = LegacyVWAP()
    nautilus = NautilusVWAP()

    base_price = 68_000.0
    trades = []
    for i in range(400):
        minute = i // 5
        swing = 400.0 if minute % 4 < 2 else -400.0
        price = base_price + swing + (i % 5) * 10.0
        trades.append({
            "timestamp": _DAY_BASE_MS + i * 12_000,  # 12s spacing → 80min span (> 4 slope buckets)
            "price": price,
            "quantity": round(0.05 + (i % 5) * 0.031, 8),
            "is_buyer_maker": i % 2 == 0,
        })

    for t in trades:
        legacy.update_trade(t)
        nautilus.update_trade(t)

    leg = legacy.get_indicators()
    nau = nautilus.get_indicators()

    for key in _P1B_SESSION_KEYS:
        assert leg[key] == nau[key], f"p1b session divergence on {key}: {leg[key]!r} != {nau[key]!r}"

    assert leg["vwap_session_slope"] is not None, "slope buffer should be full after 80min of trades"


def test_vwap_weekly_p1b_reclaim_stretch_slope_byte_identical() -> None:
    """p1b-vwap-events: weekly Legacy↔Nautilus parity for reclaim/stretch/slope.

    No pre-existing full-key-set Legacy↔Nautilus parity test exists for
    `MultiPeriodVWAPCalculator` (test_vwap_multiperiod_parity.py only compares
    the Nautilus Actor vs the Nautilus Calculator) — this is the first one, and
    is scoped to the 3 new p1b keys per this change's boundary.
    """
    from datetime import datetime, timezone

    legacy = LegacyWeeklyVWAP()
    nautilus = NautilusWeeklyVWAP()

    anchor_dt = datetime.fromtimestamp(_DAY_BASE_MS / 1000, tz=timezone.utc)
    legacy._reset_weekly(anchor_dt)
    nautilus._reset_weekly(anchor_dt)

    base_price = 68_000.0
    for i in range(400):
        minute = i // 5
        swing = 400.0 if minute % 4 < 2 else -400.0
        price = base_price + swing + (i % 5) * 10.0
        ts_ms = _DAY_BASE_MS + i * 60_000  # 1min spacing → ~6h40m span (> 4 hourly buckets)
        legacy.update_with_trade(price, 0.1, ts_ms)
        nautilus.update_with_trade(price, 0.1, ts_ms)

    leg = legacy.get_indicators()
    nau = nautilus.get_indicators()

    for key in _P1B_WEEKLY_KEYS:
        assert leg[key] == nau[key], f"p1b weekly divergence on {key}: {leg[key]!r} != {nau[key]!r}"

    assert leg["vwap_weekly_slope"] is not None, "slope buffer should be full after >4h of trades"
