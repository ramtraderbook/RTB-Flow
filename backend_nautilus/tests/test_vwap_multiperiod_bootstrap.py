"""Weekly/monthly VWAP bootstrap -> West path coverage (FIX 2, indicators re-audit).

Before this file there was ZERO test coverage of the seed-then-live-trade path
for MultiPeriodVWAPCalculator's weekly/monthly SD bands: _bootstrap_trade_M2()
(the one-shot two-pass reconstruction of M2 from externally-seeded
_cum_pv2_weekly/_cum_pv2_monthly) was never exercised by any existing test.

Tests:
    1. test_weekly_bootstrap_matches_independent_reference (Nautilus)
    2. test_monthly_bootstrap_matches_independent_reference (Nautilus)
    3. test_legacy_weekly_monthly_bootstrap_matches_independent_reference
    4. test_legacy_and_nautilus_bootstrap_are_byte_identical
    5. test_bootstrap_exact_mean_avoids_false_zero_clamp — pins FIX 1:
       _bootstrap_trade_M2 must be called with the EXACT mean, not the
       2-decimal-rounded published vwap. Reproduces the concrete failure
       mode (up to ~$950 absolute variance error at BTC magnitude -> can
       flip a small true variance negative -> clamped to 0.0 by the
       max(0.0, ...) guard).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.indicators.general.vwap_multiperiod import (
    MultiPeriodVWAPCalculator as LegacyCalc,
)
from backend_nautilus.indicators.general.vwap_multiperiod import (
    MultiPeriodVWAPCalculator as NautilusCalc,
)

# ---------------------------------------------------------------------------
# Realistic-magnitude synthetic seed: "hourly klines" with a dispersion of a
# few hundred dollars around a BTC-magnitude base price (~$95,000) — NOT the
# degenerate near-zero-dispersion fixtures used by the cross-engine session
# variance test. This is the seed shape initialize()/load_from_cached_klines()/
# the actor's sync _seed() actually produce.
# ---------------------------------------------------------------------------
_BASE_PRICE = 95_000.0
_ANCHOR_DT = datetime(2026, 3, 9, 12, 0, tzinfo=timezone.utc)  # a Monday, mid-week


def _make_seed_klines(n: int, spread: float = 350.0, seed: int = 0) -> list[dict]:
    """Deterministic pseudo-random-looking kline batch (no real randomness —
    reproducible across runs), price dispersion of `spread` dollars."""
    klines = []
    for i in range(n):
        # Deterministic wobble in [-spread, +spread], not monotonic/symmetric
        # in a trivial way (mixes two frequencies) so mean != base trivially.
        wobble = spread * (
            0.6 * ((i * 37 + seed) % 101 - 50) / 50.0
            + 0.4 * ((i * 13 + seed) % 61 - 30) / 30.0
        )
        price = _BASE_PRICE + wobble
        vol = 5.0 + (i % 7)  # non-uniform volume, always > 0
        klines.append(
            {
                "high": price + 4.0,
                "low": price - 4.0,
                "close": price,
                "volume": vol,
                "timestamp": int((_ANCHOR_DT - timedelta(hours=n - i)).timestamp() * 1000),
            }
        )
    return klines


def _make_live_trades(n: int, spread: float = 300.0, seed: int = 1) -> list[dict]:
    """A handful of live trades feeding into update_with_trade() post-seed."""
    trades = []
    base_ts = int(_ANCHOR_DT.timestamp() * 1000)
    for i in range(n):
        wobble = spread * (
            0.5 * ((i * 29 + seed) % 47 - 23) / 23.0
            + 0.5 * ((i * 11 + seed) % 19 - 9) / 9.0
        )
        price = _BASE_PRICE + wobble
        qty = 0.5 + (i % 5) * 0.25
        trades.append(
            {
                "price": price,
                "qty": qty,
                "ts_ms": base_ts + (i + 1) * 60_000,
            }
        )
    return trades


def _seed_weekly_and_monthly(calc, seed_klines: list[dict]) -> None:
    """Reproduces the real seed path (initialize()/load_from_cached_klines()/
    the actor's sync _seed()): reset the period, then set the accumulators
    DIRECTLY from a batch of klines, bypassing update_with_trade()'s
    incremental West update entirely — this is exactly what makes the
    one-shot _bootstrap_trade_M2() reconstruction necessary."""
    calc._reset_weekly(_ANCHOR_DT)
    calc._reset_monthly(_ANCHOR_DT)

    pv = 0.0
    v = 0.0
    pv2 = 0.0
    for k in seed_klines:
        tp = (k["high"] + k["low"] + k["close"]) / 3
        vol = k["volume"]
        pv += tp * vol
        v += vol
        pv2 += tp * tp * vol

    calc._cum_pv_weekly = pv
    calc._cum_v_weekly = v
    calc._cum_pv2_weekly = pv2
    calc.vwap_weekly = round(pv / v, 2)

    calc._cum_pv_monthly = pv
    calc._cum_v_monthly = v
    calc._cum_pv2_monthly = pv2
    calc.vwap_monthly = round(pv / v, 2)


def _feed_live_trades(calc, live_trades: list[dict]) -> None:
    for t in live_trades:
        calc.update_with_trade(t["price"], t["qty"], trade_timestamp_ms=t["ts_ms"])


def _independent_weighted_mean_and_variance(
    points: list[tuple[float, float]],
) -> tuple[float, float]:
    """Independent two-pass weighted mean/variance reference — NOT reusing
    _calc_deque_with_sd/_bootstrap_trade_M2/West's algorithm. At this
    magnitude (dispersion of hundreds of dollars, true variance ~1e4-1e5,
    comfortably above the float64 cancellation floor ~2e-6 for a ~$95k
    vwap), the naive two-pass form is numerically safe as an independent
    oracle."""
    total_w = sum(w for _, w in points)
    mean = sum(x * w for x, w in points) / total_w
    variance = sum(w * (x - mean) ** 2 for x, w in points) / total_w
    return mean, variance


def _combined_points(seed_klines: list[dict], live_trades: list[dict]) -> list[tuple[float, float]]:
    points = []
    for k in seed_klines:
        tp = (k["high"] + k["low"] + k["close"]) / 3
        points.append((tp, k["volume"]))
    for t in live_trades:
        points.append((t["price"], t["qty"]))
    return points


# ---------------------------------------------------------------------------
# 1/2. Correctness — Nautilus weekly/monthly SD match an independent
#      reference after the seed -> bootstrap -> live-trade West path.
# ---------------------------------------------------------------------------

def test_weekly_bootstrap_matches_independent_reference() -> None:
    seed_klines = _make_seed_klines(24)  # ~1 day of hourly klines, well within the ISO week
    live_trades = _make_live_trades(15)

    calc = NautilusCalc()
    _seed_weekly_and_monthly(calc, seed_klines)
    _feed_live_trades(calc, live_trades)
    calc.get_indicators()  # exercises the full publish path (bands/taps/etc.)

    sd_weekly = calc._calc_trade_sd(calc._weekly_M2, calc._cum_v_weekly)

    ref_mean, ref_variance = _independent_weighted_mean_and_variance(
        _combined_points(seed_klines, live_trades)
    )
    ref_sd = round(ref_variance ** 0.5, 2)

    assert sd_weekly > 0.0, "weekly SD must be strictly positive on a realistic non-degenerate series"
    assert sd_weekly == pytest.approx(ref_sd, rel=1e-9, abs=1e-2), (
        f"weekly SD={sd_weekly!r} does not match independent reference={ref_sd!r}"
    )
    assert calc.vwap_weekly == pytest.approx(ref_mean, rel=1e-6)


def test_monthly_bootstrap_matches_independent_reference() -> None:
    seed_klines = _make_seed_klines(200)  # well within the calendar month
    live_trades = _make_live_trades(15)

    calc = NautilusCalc()
    _seed_weekly_and_monthly(calc, seed_klines)
    _feed_live_trades(calc, live_trades)
    calc.get_indicators()

    sd_monthly = calc._calc_trade_sd(calc._monthly_M2, calc._cum_v_monthly)

    ref_mean, ref_variance = _independent_weighted_mean_and_variance(
        _combined_points(seed_klines, live_trades)
    )
    ref_sd = round(ref_variance ** 0.5, 2)

    assert sd_monthly > 0.0, "monthly SD must be strictly positive on a realistic non-degenerate series"
    assert sd_monthly == pytest.approx(ref_sd, rel=1e-9, abs=1e-2), (
        f"monthly SD={sd_monthly!r} does not match independent reference={ref_sd!r}"
    )
    assert calc.vwap_monthly == pytest.approx(ref_mean, rel=1e-6)


# ---------------------------------------------------------------------------
# 3. Same correctness check for the Legacy engine.
# ---------------------------------------------------------------------------

def test_legacy_weekly_monthly_bootstrap_matches_independent_reference() -> None:
    seed_klines = _make_seed_klines(48)
    live_trades = _make_live_trades(10)

    calc = LegacyCalc()
    _seed_weekly_and_monthly(calc, seed_klines)
    _feed_live_trades(calc, live_trades)
    calc.get_indicators()

    sd_weekly = calc._calc_trade_sd(calc._weekly_M2, calc._cum_v_weekly)
    sd_monthly = calc._calc_trade_sd(calc._monthly_M2, calc._cum_v_monthly)

    ref_mean, ref_variance = _independent_weighted_mean_and_variance(
        _combined_points(seed_klines, live_trades)
    )
    ref_sd = round(ref_variance ** 0.5, 2)

    assert sd_weekly > 0.0
    assert sd_monthly > 0.0
    assert sd_weekly == pytest.approx(ref_sd, rel=1e-9, abs=1e-2)
    assert sd_monthly == pytest.approx(ref_sd, rel=1e-9, abs=1e-2)
    assert calc.vwap_weekly == pytest.approx(ref_mean, rel=1e-6)


# ---------------------------------------------------------------------------
# 4. Cross-engine parity — Legacy and Nautilus must agree byte-for-byte
#    through the SAME seed -> bootstrap -> live-trade sequence.
# ---------------------------------------------------------------------------

def test_legacy_and_nautilus_bootstrap_are_byte_identical() -> None:
    seed_klines = _make_seed_klines(60)
    live_trades = _make_live_trades(12)

    legacy = LegacyCalc()
    _seed_weekly_and_monthly(legacy, seed_klines)
    _feed_live_trades(legacy, live_trades)
    legacy_ind = legacy.get_indicators()

    nautilus = NautilusCalc()
    _seed_weekly_and_monthly(nautilus, seed_klines)
    _feed_live_trades(nautilus, live_trades)
    nautilus_ind = nautilus.get_indicators()

    assert repr(legacy.vwap_weekly) == repr(nautilus.vwap_weekly)
    assert repr(legacy.vwap_monthly) == repr(nautilus.vwap_monthly)
    assert repr(legacy._weekly_mu) == repr(nautilus._weekly_mu)
    assert repr(legacy._weekly_M2) == repr(nautilus._weekly_M2)
    assert repr(legacy._monthly_mu) == repr(nautilus._monthly_mu)
    assert repr(legacy._monthly_M2) == repr(nautilus._monthly_M2)
    assert repr(legacy_ind["vwap_weekly_1sd_upper"]) == repr(nautilus_ind["vwap_weekly_1sd_upper"])
    assert repr(legacy_ind["vwap_monthly_1sd_upper"]) == repr(nautilus_ind["vwap_monthly_1sd_upper"])


# ---------------------------------------------------------------------------
# 5. FIX 1 pin — bootstrap must use the EXACT mean, not the rounded vwap.
#    Constructs a minimal cum_pv2/cum_v pair where the true variance is
#    small (100) and the rounding-induced error (~950 at BTC magnitude,
#    2 * vwap * 0.005) is large enough to flip the reconstructed variance
#    negative -> incorrectly clamped to 0.0 by max(0.0, ...) if the rounded
#    vwap is used instead of the exact mean.
# ---------------------------------------------------------------------------

def test_bootstrap_exact_mean_avoids_false_zero_clamp() -> None:
    exact_mean = 95_000.0
    true_variance = 100.0  # true SD = 10.0 — small but real dispersion
    cum_v = 1.0
    cum_pv2 = true_variance * cum_v + exact_mean ** 2  # Sigma p^2*v with cum_v=1

    # Simulates the OLD BUG: bootstrapping with the 2-decimal-rounded
    # published vwap instead of the exact mean. 0.005 is within the
    # rounding tolerance of round(x, 2).
    rounded_vwap = exact_mean + 0.005

    m2_correct = NautilusCalc._bootstrap_trade_M2(cum_pv2, cum_v, exact_mean)
    m2_buggy = NautilusCalc._bootstrap_trade_M2(cum_pv2, cum_v, rounded_vwap)

    assert m2_correct == pytest.approx(true_variance, rel=1e-9), (
        f"exact-mean bootstrap must reconstruct the true variance, got M2={m2_correct!r}"
    )
    assert m2_buggy == 0.0, (
        "this test's fixture must reproduce the OLD bug's false zero-clamp "
        f"when fed the rounded vwap — got M2={m2_buggy!r} instead of 0.0; "
        "re-tune true_variance/rounding delta so this mutation guard stays meaningful"
    )

    # Both engines must be byte-identical on this static method.
    legacy_correct = LegacyCalc._bootstrap_trade_M2(cum_pv2, cum_v, exact_mean)
    assert repr(legacy_correct) == repr(m2_correct)
