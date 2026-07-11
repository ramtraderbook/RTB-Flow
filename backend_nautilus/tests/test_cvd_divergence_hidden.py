"""Tests for CVD HIDDEN divergence (backend_nautilus/ canonical engine).

Mirrors backend/tests/test_cvd_divergence_hidden.py — same fixtures, same
assertions, against the Nautilus-side `CVDCalculator` (byte-identical logic
to the Legacy engine). Also adds a determinism check (same replay twice ->
bit-exact hidden divergence output) — task 4.6.
"""
from __future__ import annotations

from backend_nautilus.indicators.orderflow.cvd import CVDCalculator

TF = "1h"


def _load_bars(calc: CVDCalculator, tf: str, prices: list[float], cvds: list[float]) -> None:
    assert len(prices) == len(cvds)
    for i, (p, c) in enumerate(zip(prices, cvds)):
        calc._history[tf].append({"timestamp": float(i), "cvd_value": c, "price": p})
    # PASS 2 (CVD divergence cycle-scoped gate): check_divergence()/
    # check_divergence_hidden() now also require bars_since_reset[tf] >= 10,
    # not just len(history) >= 10 — mirrors get_cvd_percentile()'s existing
    # cycle-scoping. This test-only helper bypasses close_period() (which
    # normally increments bars_since_reset), so it must set it explicitly to
    # keep representing "these bars are within a single, uninterrupted
    # cycle" — the semantics every fixture in this file already assumes.
    calc._bars_since_reset[tf] = len(prices)


PRICES_HIDDEN_BULLISH_WEAK = [100, 110, 90, 105, 115, 120, 95, 108, 112, 107]
CVDS_HIDDEN_BULLISH_WEAK = [0, 0, 50, 0, 0, 0, 30, 0, 0, 0]

PRICES_HIDDEN_BULLISH_STRONG = [100, 110, 90, 130, 150, 170, 190, 210, 95, 220]
CVDS_HIDDEN_BULLISH_STRONG = [0, 0, 60, 0, 0, 0, 0, 0, 40, 0]

PRICES_HIDDEN_BEARISH = [150, 100, 200, 120, 90, 130, 180, 110, 90, 80]
CVDS_HIDDEN_BEARISH = [0, 0, 40, 0, 0, 0, 80, 0, 0, 0]

PRICES_NO_PIVOTS = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109]
CVDS_NO_PIVOTS = [0.0] * 10


class TestFindPivotsExtractionRegression:
    """Task 1.3: check_divergence() output must be byte-identical pre/post
    the _find_pivots() extraction (Nautilus engine mirror of the Legacy test)."""

    def test_regular_bullish_fixture_unchanged(self):
        prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
        cvds = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]
        calc = CVDCalculator()
        _load_bars(calc, TF, prices, cvds)

        result = calc.check_divergence(TF)

        assert result["divergence"] == "BULLISH"
        assert result["bars_ago"] == 9 - 6
        assert result["strength"] == "WEAK"

    def test_regular_bearish_fixture_unchanged(self):
        prices = [50, 200, 40, 30, 20, 10, 240, 5, 3, 1]
        cvds = [0, 90, 0, 0, 0, 0, 40, 0, 0, 0]
        calc = CVDCalculator()
        _load_bars(calc, TF, prices, cvds)

        result = calc.check_divergence(TF)

        assert result["divergence"] == "BEARISH"
        assert result["bars_ago"] == 9 - 6
        assert result["strength"] == "WEAK"

    def test_no_divergence_fixture_unchanged(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_NO_PIVOTS, CVDS_NO_PIVOTS)

        result = calc.check_divergence(TF)

        assert result == {"divergence": None, "bars_ago": 0, "strength": None}

    def test_warmup_fixture_unchanged(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_NO_PIVOTS[:5], CVDS_NO_PIVOTS[:5])

        result = calc.check_divergence(TF)

        assert result == {"divergence": None, "bars_ago": 0, "strength": None}


class TestHiddenBullishDivergence:
    def test_hidden_bullish_fires_when_regular_is_none(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_HIDDEN_BULLISH_WEAK, CVDS_HIDDEN_BULLISH_WEAK)

        regular = calc.check_divergence(TF)
        hidden = calc.check_divergence_hidden(TF)

        assert regular["divergence"] is None
        assert hidden["divergence"] == "BULLISH"
        assert hidden["bars_ago"] == 9 - 6
        assert hidden["strength"] == "WEAK"

    def test_hidden_bullish_strong(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_HIDDEN_BULLISH_STRONG, CVDS_HIDDEN_BULLISH_STRONG)

        hidden = calc.check_divergence_hidden(TF)

        assert hidden["divergence"] == "BULLISH"
        assert hidden["bars_ago"] == 9 - 8
        assert hidden["strength"] == "STRONG"

    def test_price_lower_low_does_not_fire_hidden_bullish(self):
        prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
        cvds = [0, 50, 0, 0, 0, 0, 30, 0, 0, 0]
        calc = CVDCalculator()
        _load_bars(calc, TF, prices, cvds)

        hidden = calc.check_divergence_hidden(TF)

        assert hidden["divergence"] != "BULLISH"


class TestHiddenBearishDivergence:
    def test_hidden_bearish_fires_when_regular_is_none_and_bullish_hidden_is_none(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_HIDDEN_BEARISH, CVDS_HIDDEN_BEARISH)

        regular = calc.check_divergence(TF)
        hidden = calc.check_divergence_hidden(TF)

        assert regular["divergence"] is None
        assert hidden["divergence"] == "BEARISH"
        assert hidden["bars_ago"] == 9 - 6
        assert hidden["strength"] == "WEAK"


class TestHiddenStrengthAndBarsAgoDefaults:
    def test_no_hidden_divergence_defaults(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_NO_PIVOTS, CVDS_NO_PIVOTS)

        hidden = calc.check_divergence_hidden(TF)

        assert hidden["divergence"] is None
        assert hidden["bars_ago"] == 0
        assert hidden["strength"] is None


class TestHiddenWarmupAndInsufficientPivots:
    def test_fewer_than_10_bars_yields_none(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_HIDDEN_BULLISH_WEAK[:9], CVDS_HIDDEN_BULLISH_WEAK[:9])

        hidden = calc.check_divergence_hidden(TF)

        assert hidden == {"divergence": None, "bars_ago": 0, "strength": None}

    def test_insufficient_pivots_yields_none(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_NO_PIVOTS, CVDS_NO_PIVOTS)

        hidden = calc.check_divergence_hidden(TF)

        assert hidden["divergence"] is None


class TestHiddenKeysPublishedInGetAllIndicators:
    def test_all_timeframes_publish_hidden_keys(self):
        from backend_nautilus.indicators.orderflow.cvd import TIMEFRAMES

        for tf in TIMEFRAMES:
            calc = CVDCalculator()
            _load_bars(calc, tf, PRICES_HIDDEN_BULLISH_WEAK, CVDS_HIDDEN_BULLISH_WEAK)
            result = calc.get_all_indicators(tf)

            assert f"cvd_divergence_hidden_{tf}" in result
            assert f"cvd_divergence_hidden_{tf}_strength" in result
            assert f"cvd_divergence_hidden_{tf}_bars_ago" in result
            assert result[f"cvd_divergence_hidden_{tf}"] == "BULLISH"

    def test_regular_keys_unaffected_by_hidden_presence(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_HIDDEN_BULLISH_WEAK, CVDS_HIDDEN_BULLISH_WEAK)
        result = calc.get_all_indicators(TF)

        assert result[f"cvd_divergence_{TF}"] is None
        assert result[f"cvd_divergence_{TF}_bars_ago"] == 0
        assert result[f"cvd_divergence_{TF}_strength"] is None


class TestHiddenDivergenceDeterminism:
    """Task 4.6: identical replay produces identical hidden divergence output.

    Sim-time-driven: only reads the bar-close `_history` deque populated by
    `close_period()` (fed by `add_trade()`), no wall-clock. Replaying the
    exact same trade+bar-close sequence twice through two independent
    CVDCalculator instances must yield bit-exact hidden keys.
    """

    def test_identical_replay_is_bit_exact(self):
        trades = [
            (68000.0, 0.1, False),
            (68010.0, 0.2, True),
            (67990.0, 0.05, False),
            (68050.0, 0.3, True),
            (67950.0, 0.4, False),
            (68100.0, 0.15, True),
            (67900.0, 0.25, False),
            (68150.0, 0.1, True),
            (67850.0, 0.35, False),
            (68200.0, 0.2, True),
            (67800.0, 0.5, False),
        ]

        def _replay() -> dict:
            calc = CVDCalculator()
            for i, (price, qty, is_buyer_maker) in enumerate(trades):
                calc.add_trade({"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker})
                calc.close_period(TF, float(i))
            return calc.get_all_indicators(TF)

        run_1 = _replay()
        run_2 = _replay()

        for key in (
            f"cvd_divergence_hidden_{TF}",
            f"cvd_divergence_hidden_{TF}_bars_ago",
            f"cvd_divergence_hidden_{TF}_strength",
        ):
            assert run_1[key] == run_2[key], f"{key} diverged across identical replays"
