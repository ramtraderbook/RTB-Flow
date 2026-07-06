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

# 2026-03-10 12:00:00 UTC, within a single UTC day (no session reset mid-run).
_DAY_BASE_MS = 1_772_107_200_000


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
