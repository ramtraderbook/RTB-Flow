"""Cross-engine parity for CVDCalculator + the ONE intentional boundary
divergence (Module 3.1 OrderFlow re-audit).

The existing test_cvd_parity.py / test_cvd_divergence_hidden.py only exercise
the Nautilus `CVDCalculator` in isolation (or the Nautilus Actor vs the
Nautilus calculator) — never Legacy `backend/` vs Nautilus `backend_nautilus/`.
This adds the missing true cross-engine comparison.

FINDING (documented, not fixed here — matches the project's footprint boundary
divergence pattern in test_footprint_cross_engine_parity.py): Nautilus's
`check_divergence()`/`check_divergence_hidden()` carry a "PASS 2" cycle-scoped
gate that Legacy's do NOT have:

    Legacy   backend/indicators/orderflow/cvd.py:99
             `if len(bars) < 10: return None`
    Nautilus backend_nautilus/indicators/orderflow/cvd.py:110
             `if len(bars) < 10 or self._bars_since_reset[timeframe] < 10: return None`

`_bars_since_reset[tf]` resets to 0 on `reset_daily()`/`reset_weekly()`/
`reset_quarterly()`, but `_history[tf]` is NOT cleared (only reset via maxlen
eviction). So right after a reset, Legacy can detect a divergence signal that
MIXES pre-reset and post-reset bars in its trailing-10 window, while Nautilus
correctly returns None until 10 full bars have elapsed inside the new cycle.
The Nautilus docstring calls this out explicitly as a deliberate PASS 2 fix
that was never backported to Legacy (Legacy only feeds the read-only AI
Analysis Engine, never the canonical Nautilus signal path — so this is a
real, understood divergence, not a fidelity violation of the canonical engine).
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.orderflow.cvd import CVDCalculator as LegacyCVD  # noqa: E402
from backend_nautilus.indicators.orderflow.cvd import CVDCalculator as NautilusCVD, TIMEFRAMES  # noqa: E402

TF = "1h"
_TF_PERIOD_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


def _trade(i: int) -> dict:
    return {
        "timestamp": i * 1_000,
        "price": 68_000.0 + (i % 9) * 20.0 - (i % 5) * 8.0,
        "quantity": round(0.03 + (i % 6) * 0.017, 8),
        "is_buyer_maker": (i * 5) % 3 == 0,
    }


def test_cvd_byte_identical_across_engines_no_reset() -> None:
    """Without ever calling reset_*, bars_since_reset and history length track
    each other 1:1 in both engines — so the PASS 2 gate is a no-op and the two
    engines must be fully byte-identical, including divergence/hidden keys."""
    legacy = LegacyCVD()
    nautilus = NautilusCVD()

    n_trades = 350
    next_close_s = {tf: _TF_PERIOD_S[tf] for tf in TIMEFRAMES}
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
        if leg[f"cvd_history_{tf}"]:
            closed_any = True

    assert closed_any, "No bar closes recorded — test vacuous"


def test_cvd_divergence_gate_diverges_after_reset_with_stale_history() -> None:
    """Locks the documented FINDING: right after a reset, with a trailing-10
    window that MIXES pre-reset and post-reset bars, Legacy's check_divergence
    can fire while Nautilus's correctly returns None (cycle-scoped gate).

    Uses the identical known-bullish-divergence price/CVD fixture from
    test_cvd_divergence_hidden.py (10 bars -> regular BULLISH divergence,
    bars_ago=3, strength=WEAK) but seeds `_bars_since_reset` to 9 (<10) on
    BOTH engines identically, simulating "these 10 history bars are on the
    books, but only 9 of them belong to the current post-reset cycle" — the
    exact state a real reset_daily() leaves behind for a TF whose maxlen
    history buffer wasn't fully evicted.
    """
    prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
    cvds = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]

    legacy = LegacyCVD()
    nautilus = NautilusCVD()

    for i, (p, c) in enumerate(zip(prices, cvds)):
        bar = {"timestamp": float(i), "cvd_value": c, "price": p}
        legacy._history[TF].append(dict(bar))
        nautilus._history[TF].append(dict(bar))

    # Identical seeded state on both engines: 10 bars of history, but only 9
    # bars "belong" to the current cycle (post-reset), 1 is stale/pre-reset.
    legacy._bars_since_reset[TF] = 9
    nautilus._bars_since_reset[TF] = 9

    legacy_result = legacy.check_divergence(TF)
    nautilus_result = nautilus.check_divergence(TF)

    # Legacy has no cycle-scoping on check_divergence -> fires on the raw
    # 10-bar window regardless of bars_since_reset.
    assert legacy_result["divergence"] == "BULLISH", (
        f"Fixture assumption broken: legacy no longer detects BULLISH with "
        f"this price/CVD pattern -> {legacy_result!r}"
    )

    # Nautilus's PASS 2 gate blocks it: bars_since_reset=9 < 10.
    assert nautilus_result == {"divergence": None, "bars_ago": 0, "strength": None}, (
        f"Nautilus's cycle-scoped gate regressed — expected None with "
        f"bars_since_reset=9<10, got {nautilus_result!r}"
    )

    # The two engines MUST diverge here — this is the intentional finding.
    assert legacy_result["divergence"] != nautilus_result["divergence"], (
        "Expected engines to diverge on this fixture (documented PASS 2 gate "
        "difference) — if they now agree, either Legacy was backported or "
        "Nautilus's gate was removed; update this test/finding accordingly."
    )

    # Same gate, same fixture shape, applies identically to the hidden variant.
    legacy_hidden = legacy.check_divergence_hidden(TF)
    nautilus_hidden = nautilus.check_divergence_hidden(TF)
    assert nautilus_hidden == {"divergence": None, "bars_ago": 0, "strength": None}
    # (legacy_hidden may or may not fire depending on pivots — not asserted
    # here, only that Nautilus's gate held.)
    assert legacy_hidden is not None and nautilus_hidden is not None


def test_cvd_divergence_gate_agrees_once_cycle_matures() -> None:
    """Sanity: once bars_since_reset reaches 10 (same fixture), both engines
    agree again — confirming the divergence above is SPECIFICALLY caused by
    the transient post-reset window, not a permanent logic split."""
    prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
    cvds = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]

    legacy = LegacyCVD()
    nautilus = NautilusCVD()

    for i, (p, c) in enumerate(zip(prices, cvds)):
        bar = {"timestamp": float(i), "cvd_value": c, "price": p}
        legacy._history[TF].append(dict(bar))
        nautilus._history[TF].append(dict(bar))

    legacy._bars_since_reset[TF] = 10
    nautilus._bars_since_reset[TF] = 10

    assert legacy.check_divergence(TF) == nautilus.check_divergence(TF) == {
        "divergence": "BULLISH", "bars_ago": 3, "strength": "WEAK",
    }
