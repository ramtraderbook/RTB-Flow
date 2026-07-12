"""Cross-engine parity for AbsorptionDetector (Module 3.1 OrderFlow re-audit).

The existing test_absorption_parity.py / test_absorption_symmetric_band.py /
test_absorption_audit_hardening.py only exercise the Nautilus
`AbsorptionDetector` (directly or via its own Actor) — never Legacy
`backend/` vs Nautilus `backend_nautilus/`. Static diff of the two source
files shows the only differences are (1) where `TIMEFRAMES` comes from
(imported vs local hardcoded copy, identical values) and (2) comment wording
— zero logic differences. This test locks in the byte-identical fact rather
than assuming it from the diff.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.orderflow.absorption import AbsorptionDetector as LegacyAbsorption  # noqa: E402
from backend_nautilus.indicators.orderflow.absorption import (  # noqa: E402
    AbsorptionDetector as NautilusAbsorption,
    TIMEFRAMES,
)

_TF_PERIOD_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


def _bar_trades(bar_idx: int) -> list[dict]:
    """Deterministic per-bar trade batch. Most bars are small-delta "filler"
    (establishes a low baseline for the rolling |delta| percentile). Every
    5th bar is a LARGE one-sided-delta bar with price held FLAT — a clear
    top-percentile outlier vs. the filler baseline, at (near-)zero price
    change, which is exactly AbsorptionDetector's definition of absorption.
    Alternates the outlier's side (buy-side vs sell-side) so both
    `absorption_buy`/`absorption_sell` branches get exercised."""
    trades = []
    if bar_idx % 5 == 0:
        base_price = 68_000.0 + (bar_idx % 9) * 3.0
        buy_side = (bar_idx % 10) == 0  # alternate outlier side every other outlier bar
        for j in range(6):
            trades.append({
                "timestamp": 0,  # overwritten by caller with the real bar offset
                "price": base_price + j * 0.005,  # near-zero movement
                "quantity": round(3.0 + (j % 4) * 0.4, 6),
                "is_buyer_maker": not buy_side,
            })
    else:
        base_price = 68_000.0 + (bar_idx % 7) * 4.0
        for j in range(6):
            trades.append({
                "timestamp": 0,
                "price": base_price + (j % 3) * 4.0 - (j % 2) * 2.0,
                "quantity": round(0.05 + (j % 5) * 0.02, 6),
                "is_buyer_maker": (j % 2) == 0,
            })
    return trades


def test_absorption_byte_identical_across_engines() -> None:
    legacy = LegacyAbsorption()
    nautilus = NautilusAbsorption()

    n_bars_5m = 45  # 45 * 300s = 13_500s -> 45 5m closes, 15 15m, 3.75 1h, ...
    bar_counters = {tf: 0 for tf in TIMEFRAMES}
    next_close_s = {tf: _TF_PERIOD_S[tf] for tf in TIMEFRAMES}
    t_s = 0.0

    for bar_idx in range(n_bars_5m):
        bar_start_s = bar_idx * _TF_PERIOD_S["5m"]
        for k, trade in enumerate(_bar_trades(bar_idx)):
            trade["timestamp"] = int((bar_start_s + k * 10) * 1000)
            t_s = trade["timestamp"] / 1000.0
            legacy.add_trade(trade)
            nautilus.add_trade(trade)
        for tf in TIMEFRAMES:
            while t_s >= next_close_s[tf]:
                legacy.close_period(tf)
                nautilus.close_period(tf)
                next_close_s[tf] += _TF_PERIOD_S[tf]
                bar_counters[tf] += 1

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
        if bar_counters[tf] >= 5:
            closed_any = True

    assert closed_any, "No TF reached the 5-bar percentile warmup — test vacuous"

    # Sanity: the fixture actually exercises real absorption detections on the
    # richest TF, not just the empty/warmup path.
    leg_5m = legacy.get_all_indicators("5m")
    assert leg_5m["absorption_buy_count_5m"] + leg_5m["absorption_sell_count_5m"] > 0


def test_absorption_seed_from_klines_byte_identical_across_engines() -> None:
    """seed_from_klines() is a separate code path from add_trade/close_period —
    must be verified independently."""
    legacy = LegacyAbsorption()
    nautilus = NautilusAbsorption()

    tf = "1h"
    klines = [
        {
            "timestamp": float(k * 3600),
            "volume": 10.0 + (k % 5) * 2.0,
            "taker_buy_base_vol": 6.0 + (k % 3) * 1.5 if k % 3 != 1 else 2.0,
            "open": 68_000.0 + k * 5.0,
            "close": 68_000.0 + k * 5.0 + (0.5 if k % 2 == 0 else -0.5),
        }
        for k in range(30)
    ]

    legacy.seed_from_klines(tf, klines)
    nautilus.seed_from_klines(tf, klines)

    leg = legacy.get_all_indicators(tf)
    nau = nautilus.get_all_indicators(tf)
    assert set(leg.keys()) == set(nau.keys())
    for key in leg:
        lv, nv = leg[key], nau[key]
        if isinstance(lv, float) and isinstance(nv, float):
            assert abs(lv - nv) < 1e-9, f"{key}: {lv!r} != {nv!r}"
        else:
            assert lv == nv, f"{key}: {lv!r} != {nv!r}"
