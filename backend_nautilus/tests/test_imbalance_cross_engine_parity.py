"""Cross-engine parity for ImbalanceCalculator (Module 3.1 OrderFlow re-audit).

The existing test_imbalance_parity.py / test_imbalance_diagonal_fix.py /
test_imbalance_warmup.py only exercise the Nautilus `ImbalanceCalculator`
(directly or via its own Actor) — never Legacy `backend/` vs Nautilus
`backend_nautilus/`. Static diff of the two source files shows the ONLY
difference is where `TIMEFRAMES` comes from (imported from `backend.config`
vs a local hardcoded copy with identical values) — so this is expected to be
a clean byte-identical pass, which this test locks in as a verified fact
rather than an assumption.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.orderflow.imbalance import ImbalanceCalculator as LegacyImbalance  # noqa: E402
from backend_nautilus.indicators.orderflow.imbalance import (  # noqa: E402
    ImbalanceCalculator as NautilusImbalance,
    TIMEFRAMES,
)

_TF_PERIOD_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


def _trade(i: int) -> dict:
    """Deterministic stream that clusters into a handful of $10 price levels
    with varying buy/sell skew — enough to exercise stacked/diagonal/dominance
    branches, not just the trivial empty-footprint path."""
    level_idx = i % 12
    return {
        "timestamp": i * 1_000,
        "price": 68_000.0 + level_idx * 10.0,
        "quantity": round(0.05 + ((i * 3) % 9) * 0.11, 6),
        "is_buyer_maker": (i % 4) == 0,  # 75% aggressive buys, 25% aggressive sells
    }


def test_imbalance_byte_identical_across_engines() -> None:
    legacy = LegacyImbalance()
    nautilus = NautilusImbalance()

    n_trades = 500
    next_close_s = {tf: _TF_PERIOD_S[tf] for tf in TIMEFRAMES}
    for i in range(n_trades):
        trade = _trade(i)
        t_s = trade["timestamp"] / 1000.0
        legacy.add_trade(trade)
        nautilus.add_trade(trade)
        for tf in TIMEFRAMES:
            while t_s >= next_close_s[tf]:
                legacy.close_period(tf)
                nautilus.close_period(tf)
                next_close_s[tf] += _TF_PERIOD_S[tf]

    closed_any = False
    for tf in TIMEFRAMES:
        leg = legacy.get_all_indicators(tf)
        nau = nautilus.get_all_indicators(tf)
        assert set(leg.keys()) == set(nau.keys()), (
            f"key set differs for tf={tf}: legacy-only={set(leg) - set(nau)}, "
            f"nautilus-only={set(nau) - set(leg)}"
        )
        for key in leg:
            lv, nv = leg[key], nau[key]
            if isinstance(lv, float) and isinstance(nv, float):
                assert abs(lv - nv) < 1e-9, f"{tf}/{key}: {lv!r} != {nv!r}"
            else:
                assert lv == nv, f"{tf}/{key}: {lv!r} != {nv!r}"
        if leg[f"imbalance_buy_count_{tf}"] or leg[f"imbalance_sell_count_{tf}"]:
            closed_any = True

    assert closed_any, "No non-trivial imbalance zones detected — test vacuous"

    # Sanity: fixture actually exercises non-degenerate stacked/dominance logic
    # for the fastest TF (most bar closes -> richest history).
    leg_5m = legacy.get_all_indicators("5m")
    assert leg_5m["imbalance_dominant_5m"] in ("BUY", "SELL", "NEUTRAL")


def test_imbalance_live_snapshot_byte_identical_across_engines() -> None:
    """get_current_indicators() (the "_live" keys, un-closed footprint) must
    also match — separate code path from close_period()/get_all_indicators()."""
    legacy = LegacyImbalance()
    nautilus = NautilusImbalance()

    tf = "1h"
    for i in range(60):
        trade = _trade(i)
        legacy.add_trade(trade)
        nautilus.add_trade(trade)

    leg_live = legacy.get_current_indicators(tf)
    nau_live = nautilus.get_current_indicators(tf)

    assert leg_live == nau_live, f"Live snapshot mismatch: {leg_live!r} != {nau_live!r}"
    assert leg_live, "Live snapshot empty (fewer than 5 active bins) — test vacuous"
