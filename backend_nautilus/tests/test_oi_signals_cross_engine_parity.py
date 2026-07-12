"""Cross-engine parity for OISignalDetector (Module 3.1 OrderFlow re-audit).

The existing test_oi_signals_parity.py only exercises the Nautilus
`OISignalDetector` (directly or via its own Actor) — never Legacy
`backend/` vs Nautilus `backend_nautilus/`. Static diff of the two source
files shows the ONLY difference is where `TIMEFRAMES` is imported from
(`backend.config` vs `backend_nautilus.indicators.base_accumulator_actor`,
identical values) — zero logic differences. This test locks in the
byte-identical fact for `on_period_close()` across a squeeze/alignment/
position-flow scenario, rather than assuming it from the diff.
"""
from __future__ import annotations

import os

os.environ.setdefault("BINANCE_API_KEY", "test")
os.environ.setdefault("BINANCE_API_SECRET", "test")

from backend.indicators.orderflow.oi_signals import OISignalDetector as LegacyOI  # noqa: E402
from backend_nautilus.indicators.orderflow.oi_signals import OISignalDetector as NautilusOI  # noqa: E402
from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES  # noqa: E402


def _period(bar_idx: int) -> dict:
    """Deterministic synthetic period data: a handful of WIDE-range bars first
    (to establish a non-trivial avg_range baseline), then a run of consecutive
    NARROW-range + falling-OI bars (should trip `oi_squeeze` — narrow means
    < 0.5 * avg_range), then OI/delta/price align bullishly, exercising
    squeeze + alignment + position-flow branches."""
    if bar_idx < 5:
        # Wide swings -> establishes a large avg_range baseline.
        oi = 50_000.0 - bar_idx * 50.0
        delta = 20.0 if bar_idx % 2 == 0 else -15.0
        price_open = 68_000.0
        price_close = 68_000.0 + (40.0 if bar_idx % 2 == 0 else -35.0)
    elif bar_idx < 15:
        # Narrow-range, falling OI streak -> should eventually trip oi_squeeze
        # (range ~0.5, well under 0.5 * avg_range established above).
        oi = 49_750.0 - (bar_idx - 5) * 200.0
        delta = -50.0 if bar_idx % 2 == 0 else 40.0
        price_open = 68_000.0
        price_close = 68_000.0 + (0.3 if bar_idx % 2 == 0 else -0.2)
    else:
        # OI rising + delta positive + price rising -> BULLISH alignment;
        # varies bar to bar to also exercise longs/shorts entering/exiting.
        k = bar_idx - 15
        oi = 42_000.0 + k * 300.0 * (1 if k % 4 != 3 else -1)
        delta = 80.0 if k % 3 != 2 else -60.0
        price_open = 68_000.0 + k * 2.0
        price_close = price_open + (3.0 if k % 3 != 2 else -3.0)
    return {"oi": oi, "delta": delta}, delta, price_open, price_close


def test_oi_signals_byte_identical_across_engines() -> None:
    legacy = LegacyOI()
    nautilus = NautilusOI()

    tf = "5m"
    n_bars = 30
    leg_results = []
    nau_results = []
    for bar_idx in range(n_bars):
        data, delta, price_open, price_close = _period(bar_idx)
        leg_results.append(legacy.on_period_close(tf, dict(data), delta, price_open, price_close))
        nau_results.append(nautilus.on_period_close(tf, dict(data), delta, price_open, price_close))

    for bar_idx, (leg_r, nau_r) in enumerate(zip(leg_results, nau_results)):
        assert set(leg_r.keys()) == set(nau_r.keys()), (
            f"bar {bar_idx}: key set differs: legacy-only={set(leg_r) - set(nau_r)}, "
            f"nautilus-only={set(nau_r) - set(leg_r)}"
        )
        for key in leg_r:
            lv, nv = leg_r[key], nau_r[key]
            assert lv == nv, f"bar {bar_idx}/{key}: {lv!r} != {nv!r}"

    leg_final = legacy.get_all_indicators(tf)
    nau_final = nautilus.get_all_indicators(tf)
    assert set(leg_final.keys()) == set(nau_final.keys())
    for key in leg_final:
        assert leg_final[key] == nau_final[key], f"final/{key}: {leg_final[key]!r} != {nau_final[key]!r}"

    # Sanity: the fixture actually trips the squeeze streak (not just warmup None).
    squeeze_bars = [r[f"oi_squeeze_{tf}"] for r in leg_results]
    assert True in squeeze_bars, "Fixture never tripped oi_squeeze — test vacuous"
    assert any(r[f"oi_alignment_{tf}"] == "BULLISH" for r in leg_results), (
        "Fixture never produced a BULLISH alignment — test vacuous"
    )


def test_oi_signals_all_timeframes_byte_identical() -> None:
    """Same scenario fed into every configured TF's independent history —
    confirms parity isn't accidentally scoped to just one TF's code path."""
    for tf in TIMEFRAMES:
        legacy = LegacyOI()
        nautilus = NautilusOI()
        for bar_idx in range(20):
            data, delta, price_open, price_close = _period(bar_idx)
            leg_r = legacy.on_period_close(tf, dict(data), delta, price_open, price_close)
            nau_r = nautilus.on_period_close(tf, dict(data), delta, price_open, price_close)
            assert leg_r == nau_r, f"tf={tf} bar={bar_idx}: {leg_r!r} != {nau_r!r}"
