"""Cross-engine VWAP SD-band variance parity + mutation guard.

Verifies the West's incremental weighted variance fix applied to both engines'
session VWAP calculator:
    - backend/indicators/general/vwap.py::VWAPMultiPeriod        (Legacy)
    - backend_nautilus/indicators/general/vwap.py::VWAPMultiPeriod (Nautilus)

Both must:
    1. Produce a SD band that matches an independently-computed reference
       weighted standard deviation within a tight tolerance, even in a regime
       engineered so the true variance sits far below the float64 precision
       floor at BTC price magnitude (~$95,000) — the exact regime where the
       OLD naive `Σ(p²·v)/Σv − vwap²` form suffers catastrophic cancellation.
    2. Agree with each other byte-for-byte (repr equality) — cross-engine
       fidelity is INVIOLABLE per CLAUDE.md.

MUTATION GUARD: `_naive_sd` reproduces the OLD (pre-fix) two-pass formula.
Feeding it the SAME accumulated state used by the fixed calculators must
produce a materially DIFFERENT (biased/clamped) result at this magnitude —
this proves the test actually exercises the cancellation bug, not just a
tautological re-check of the new formula.
"""
from __future__ import annotations

import math

import pytest

from backend.indicators.general.vwap import VWAPMultiPeriod as LegacyVWAPMultiPeriod
from backend_nautilus.indicators.general.vwap import (
    VWAPMultiPeriod as NautilusVWAPMultiPeriod,
)

# ---------------------------------------------------------------------------
# Synthetic trade stream at BTC magnitude with a KNOWN, TINY true variance.
#
# Base price $95,000 (BTC magnitude — both terms of the naive two-pass form
# land around vwap² ≈ 9.025e9). Offsets are engineered to be symmetric
# (k = -5..5, all volumes equal) so the true weighted mean is EXACTLY the
# base price and the true weighted variance has a simple closed form:
#     true_variance = (offset_step)^2 * mean(k^2 for k in -5..5)
#                    = (1e-4)^2 * 10
#                    = 1e-7
# This sits ~20x BELOW the float64 precision floor at this magnitude
# (floor ≈ vwap^2 * 2^-52 ≈ 9.025e9 * 2.22e-16 ≈ 2e-6) — i.e. the naive
# two-pass subtraction cannot resolve this signal at all. This is the
# adversarial regime the West's-algorithm fix targets.
# ---------------------------------------------------------------------------
_BASE_PRICE = 95_000.0
_OFFSET_STEP = 1e-4
_OFFSETS = list(range(-5, 6))  # symmetric -> weighted mean == _BASE_PRICE exactly
_QTY = 1.0
_TRUE_VARIANCE = (_OFFSET_STEP ** 2) * (sum(k * k for k in _OFFSETS) / len(_OFFSETS))
_TRUE_SD = math.sqrt(_TRUE_VARIANCE)

_BASE_TS_MS = 1_700_000_000_000  # arbitrary fixed sim-time, same UTC day for all trades


def _make_trades() -> list[dict]:
    """Builds the deterministic synthetic trade stream (same for both engines)."""
    trades = []
    for i, k in enumerate(_OFFSETS):
        trades.append(
            {
                "timestamp": _BASE_TS_MS + i * 1000,
                "price": _BASE_PRICE + k * _OFFSET_STEP,
                "quantity": _QTY,
            }
        )
    return trades


def _feed(calc, trades: list[dict]) -> None:
    for trade in trades:
        calc.update_trade(dict(trade))


def _naive_sd(pv2: float, v: float, vwap: float) -> float:
    """Reproduces the OLD (pre-fix) naive two-pass variance formula, verbatim.

    variance = Σ(p²·v)/Σv − vwap²   →   sd = sqrt(variance) if variance > 0 else 0.0

    This is exactly what `_sd_session` computed before the West's-algorithm
    fix (see backend_nautilus/indicators/general/vwap.py::_sd_session and its
    Legacy mirror).
    """
    if v <= 0:
        return 0.0
    variance = (pv2 / v) - (vwap ** 2)
    return variance ** 0.5 if variance > 0 else 0.0


# ---------------------------------------------------------------------------
# 1. Correctness — both engines match the independently-computed reference.
# ---------------------------------------------------------------------------

def test_legacy_session_sd_matches_reference() -> None:
    calc = LegacyVWAPMultiPeriod()
    _feed(calc, _make_trades())
    vwap_session = calc._session_pv / calc._session_v
    sd = calc._sd_session(vwap_session)

    assert vwap_session == pytest.approx(_BASE_PRICE, rel=1e-9)
    assert sd == pytest.approx(_TRUE_SD, rel=1e-6), (
        f"Legacy session SD={sd!r} does not match reference={_TRUE_SD!r}"
    )


def test_nautilus_session_sd_matches_reference() -> None:
    calc = NautilusVWAPMultiPeriod()
    _feed(calc, _make_trades())
    vwap_session = calc._session_pv / calc._session_v
    sd = calc._sd_session(vwap_session)

    assert vwap_session == pytest.approx(_BASE_PRICE, rel=1e-9)
    assert sd == pytest.approx(_TRUE_SD, rel=1e-6), (
        f"Nautilus session SD={sd!r} does not match reference={_TRUE_SD!r}"
    )


# ---------------------------------------------------------------------------
# 2. Cross-engine parity — Legacy and Nautilus must agree byte-for-byte.
#    Fidelity backtest<->live is INVIOLABLE (CLAUDE.md); the two mirrors run
#    the identical West's-algorithm formula in the identical order, so their
#    outputs must be repr-identical, not merely "close".
# ---------------------------------------------------------------------------

def test_legacy_and_nautilus_session_sd_are_byte_identical() -> None:
    trades = _make_trades()

    legacy = LegacyVWAPMultiPeriod()
    _feed(legacy, trades)
    legacy_vwap = legacy._session_pv / legacy._session_v
    legacy_sd = legacy._sd_session(legacy_vwap)

    nautilus = NautilusVWAPMultiPeriod()
    _feed(nautilus, trades)
    nautilus_vwap = nautilus._session_pv / nautilus._session_v
    nautilus_sd = nautilus._sd_session(nautilus_vwap)

    assert repr(legacy_vwap) == repr(nautilus_vwap)
    assert repr(legacy_sd) == repr(nautilus_sd), (
        f"Cross-engine SD parity broken: legacy={legacy_sd!r} nautilus={nautilus_sd!r}"
    )
    # Also lock the underlying West state (mu/M2) byte-identical, not just the
    # derived sd — a future change that coincidentally produces the same sd
    # via different mu/M2 would still be a fidelity regression waiting to
    # surface once the two mirrors diverge on a longer trade stream.
    assert repr(legacy._session_mu) == repr(nautilus._session_mu)
    assert repr(legacy._session_M2) == repr(nautilus._session_M2)


# ---------------------------------------------------------------------------
# 3. MUTATION GUARD — the old naive formula, fed the SAME accumulated state,
#    must produce a materially different (biased/clamped) result. If this
#    assertion ever starts failing (naive == correct), the synthetic fixture
#    above has stopped exercising the cancellation regime and must be
#    re-tuned to a smaller offset step — it must NOT be silently weakened.
# ---------------------------------------------------------------------------

def test_naive_formula_is_provably_wrong_at_this_magnitude() -> None:
    calc = NautilusVWAPMultiPeriod()
    _feed(calc, _make_trades())
    vwap_session = calc._session_pv / calc._session_v
    correct_sd = calc._sd_session(vwap_session)
    naive_sd = _naive_sd(calc._session_pv2, calc._session_v, vwap_session)

    # Sanity: the fixture's true variance floor claim actually holds for
    # THIS calc instance's accumulated pv2/v/vwap (guards against silent
    # fixture drift across future edits).
    variance_floor = (vwap_session ** 2) * 2.0 ** -52
    assert _TRUE_VARIANCE < variance_floor, (
        "Fixture no longer sits below the float64 cancellation floor — "
        "tighten _OFFSET_STEP so this mutation guard stays meaningful."
    )

    assert naive_sd != pytest.approx(correct_sd, rel=1e-3), (
        f"Naive formula ({naive_sd!r}) unexpectedly agrees with the fixed "
        f"West's-algorithm result ({correct_sd!r}) — this test no longer "
        "proves the fix matters; re-tune the fixture's offset magnitude."
    )
    # The correct value is well above float noise; the naive value at this
    # magnitude is either 0.0 (negative variance clamped) or dominated by
    # cancellation noise unrelated to the true 1e-7 signal.
    assert correct_sd == pytest.approx(_TRUE_SD, rel=1e-6)
