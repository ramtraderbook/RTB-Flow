"""Cross-engine parity for DeltaCalculator (Module 3.1 OrderFlow re-audit).

The existing test_delta_parity.py only compares the Nautilus DeltaActor against
its OWN Nautilus DeltaCalculator — it never compares Legacy `backend/` vs
Nautilus `backend_nautilus/`, so the project's "byte-identical Legacy==Nautilus"
invariant was UNVERIFIED for Delta and could drift silently (the Legacy engine
still feeds the AI Analysis Engine / supervisor per CLAUDE.md).

This feeds an identical deterministic synthetic trade stream to BOTH engines'
`DeltaCalculator` and asserts every key PRESENT IN BOTH is byte-identical.

FINDING (documented, not a regression to "fix" here): the Nautilus calculator
publishes ONE extra key, `delta_accum_zscore_{tf}` (a regime-independent
z-score of the trailing accum-delta window, added standalone to
backend_nautilus/indicators/orderflow/delta.py — see its `_compute_accum_zscore`
docstring). The Legacy calculator has NO such key and NO equivalent computation.
This is a Nautilus-only feature addition that was never backported to Legacy —
harmless for fidelity (Legacy only feeds the read-only AI Engine, never the
canonical Nautilus signal/backtest path), but it IS a real Legacy<->Nautilus
key-set divergence that a same-engine test can never catch. Locked here so any
future attempt to backport (or remove) it is a deliberate, visible change.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.orderflow.delta import DeltaCalculator as LegacyDelta  # noqa: E402
from backend_nautilus.indicators.orderflow.delta import (  # noqa: E402
    DeltaCalculator as NautilusDelta,
    TIMEFRAMES,
    DELTA_ACCUM_BARS_BY_TF,
)

_TF_PERIOD_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}

# The Nautilus-only key documented above — excluded from the byte-identical
# key-set comparison and asserted separately in its own dedicated test.
_NAUTILUS_ONLY_SUFFIX = "delta_accum_zscore_"


def _trade(i: int) -> dict:
    """Deterministic varied price/qty/side trade — no wall-clock, sim-time only."""
    return {
        "timestamp": i * 1_000,
        "price": 68_000.0 + (i % 11) * 15.0 - (i % 4) * 6.0,
        "quantity": round(0.02 + (i % 7) * 0.013, 8),
        "is_buyer_maker": (i * 7) % 3 == 0,
    }


def test_delta_byte_identical_across_engines_shared_keys() -> None:
    """~400 synthetic trades, closing every TF's period repeatedly.

    Every key that BOTH engines publish must be byte-identical (int/str/list
    exact equality, float within 1e-9 relative tolerance).
    """
    legacy = LegacyDelta()
    nautilus = NautilusDelta()

    n_trades = 400
    next_close_s = {tf: _TF_PERIOD_S[tf] for tf in TIMEFRAMES}
    t_s = 0

    for i in range(n_trades):
        trade = _trade(i)
        t_s = trade["timestamp"] / 1000.0
        legacy.add_trade(trade)
        nautilus.add_trade(trade)

        for tf in TIMEFRAMES:
            while t_s >= next_close_s[tf]:
                legacy.close_period(tf, next_close_s[tf])
                nautilus.close_period(tf, next_close_s[tf])
                next_close_s[tf] += _TF_PERIOD_S[tf]

    closed_any = False
    for tf in TIMEFRAMES:
        leg = legacy.get_all_indicators(tf)
        nau = nautilus.get_all_indicators(tf)

        shared_keys = set(leg.keys()) & set(nau.keys())
        assert shared_keys, f"No shared keys for tf={tf} — comparison vacuous"
        nautilus_only = set(nau.keys()) - set(leg.keys())
        assert nautilus_only == {f"{_NAUTILUS_ONLY_SUFFIX}{tf}"}, (
            f"Unexpected key-set drift for tf={tf}: nautilus_only={nautilus_only}"
        )
        assert set(leg.keys()) - set(nau.keys()) == set(), (
            f"Legacy has keys Nautilus lacks for tf={tf}: {set(leg.keys()) - set(nau.keys())}"
        )

        for key in shared_keys:
            lv, nv = leg[key], nau[key]
            if isinstance(lv, float) and isinstance(nv, float):
                assert abs(lv - nv) < 1e-9, f"{tf}/{key}: {lv!r} != {nv!r}"
            elif isinstance(lv, list) and isinstance(nv, list):
                assert lv == nv, f"{tf}/{key}: list mismatch"
            else:
                assert lv == nv, f"{tf}/{key}: {lv!r} != {nv!r}"

        if leg[f"delta_accum_24bars_{tf}_n"] > 0:
            closed_any = True

    assert closed_any, "No bar closes accumulated any history — test vacuous"


def test_delta_accum_zscore_is_nautilus_only_addition() -> None:
    """Locks the documented FINDING: Nautilus has a key Legacy does not.

    Feeds enough trades/closes to fill a full DELTA_ACCUM_BARS_BY_TF window for
    "5m" (96 bars) plus a handful more so `_compute_accum_zscore` has >=2
    trailing-sum samples and a non-degenerate std (i.e. produces a real float,
    not None) — proving the Nautilus-only computation actually runs, and that
    Legacy has no equivalent key at all (not even as None).
    """
    tf = "5m"
    period_s = _TF_PERIOD_S[tf]
    legacy = LegacyDelta()
    nautilus = NautilusDelta()

    n_bars = DELTA_ACCUM_BARS_BY_TF[tf] + 5
    for bar_i in range(n_bars):
        # Vary buy/sell mix per bar so trailing-sum series isn't degenerate
        # (a symmetric 2-buy/2-sell split every bar makes delta==0 forever,
        # which degenerates the z-score to a permanent None via std==0).
        n_buys = 1 + (bar_i % 4)  # 1..4 aggressive buys
        n_sells = 5 - n_buys      # 4..1 aggressive sells -> non-zero, varying delta
        for j in range(n_buys):
            trade = {
                "timestamp": (bar_i * period_s + j * 5) * 1000,
                "price": 68_000.0 + bar_i * 3.0,
                "quantity": 0.1 + (bar_i % 5) * 0.05,
                "is_buyer_maker": False,
            }
            legacy.add_trade(trade)
            nautilus.add_trade(trade)
        for j in range(n_sells):
            trade = {
                "timestamp": (bar_i * period_s + 50 + j * 5) * 1000,
                "price": 68_000.0 + bar_i * 3.0,
                "quantity": 0.1 + (bar_i % 3) * 0.07,
                "is_buyer_maker": True,
            }
            legacy.add_trade(trade)
            nautilus.add_trade(trade)
        legacy.close_period(tf, float(bar_i * period_s))
        nautilus.close_period(tf, float(bar_i * period_s))

    leg = legacy.get_all_indicators(tf)
    nau = nautilus.get_all_indicators(tf)

    key = f"delta_accum_zscore_{tf}"
    assert key not in leg, (
        f"Legacy DeltaCalculator unexpectedly has {key} — the documented "
        f"Nautilus-only addition may have been backported; update this test/"
        f"finding if that was intentional."
    )
    assert key in nau, f"Nautilus DeltaCalculator lost {key} — regression of the intended feature"
    assert isinstance(nau[key], float), (
        f"Expected a real z-score float after {n_bars} bars, got {nau[key]!r} "
        f"(warmup/degenerate-std guard may need more bars)"
    )
