"""Tests for CVD HIDDEN divergence (backend/ Legacy engine).

Covers:
- Regression: `check_divergence()` output byte-identical before/after the
  `_find_pivots()` extraction (captured pre-refactor values pinned below).
- Hidden BULLISH/BEARISH detection on synthetic fixtures where REGULAR
  independently returns `None` (proves hidden is not a negation of regular).
- Strength / bars_ago mirror regular semantics.
- Warmup and insufficient-pivot contract.

Byte-identical logic lives in backend_nautilus/indicators/orderflow/cvd.py —
mirrored in backend_nautilus/tests/test_cvd_divergence_hidden.py.
"""
from __future__ import annotations

from backend.indicators.base import IndicatorRegistry
from backend.indicators.orderflow.cvd import CVDCalculator
from backend.indicators.orderflow.module import OrderFlowModule

TF = "1h"


def _load_bars(calc: CVDCalculator, tf: str, prices: list[float], cvds: list[float]) -> None:
    assert len(prices) == len(cvds)
    for i, (p, c) in enumerate(zip(prices, cvds)):
        calc._history[tf].append({"timestamp": float(i), "cvd_value": c, "price": p})


# ---------------------------------------------------------------------------
# Fixture: price Higher Low (90 -> 95) + CVD Lower Low (50 -> 30).
# Regular BULLISH requires price LL (fails: 95 is NOT < 90) -> regular None.
# Regular BEARISH requires the max-pivot branch; also fails here -> regular None.
# Hidden BULLISH fires: price HL + CVD LL. bars_ago = 9 - 6 = 3 -> WEAK.
# ---------------------------------------------------------------------------
PRICES_HIDDEN_BULLISH_WEAK = [100, 110, 90, 105, 115, 120, 95, 108, 112, 107]
CVDS_HIDDEN_BULLISH_WEAK = [0, 0, 50, 0, 0, 0, 30, 0, 0, 0]

# ---------------------------------------------------------------------------
# Fixture: price Higher Low (90 -> 95) + CVD Lower Low (60 -> 40), pivots at
# i1=2, i2=8. bars_ago = 9 - 8 = 1 -> STRONG.
# ---------------------------------------------------------------------------
PRICES_HIDDEN_BULLISH_STRONG = [100, 110, 90, 130, 150, 170, 190, 210, 95, 220]
CVDS_HIDDEN_BULLISH_STRONG = [0, 0, 60, 0, 0, 0, 0, 0, 40, 0]

# ---------------------------------------------------------------------------
# Fixture: price Lower High (200 -> 180) + CVD Higher High (40 -> 80) at max
# pivots i1=2, i2=6. Two local minima exist (i=1, i=4) but the bullish
# condition fails on price (90 is NOT > 100) so hidden bullish is None and
# the bearish branch is checked. Regular divergence is None on both branches.
# ---------------------------------------------------------------------------
PRICES_HIDDEN_BEARISH = [150, 100, 200, 120, 90, 130, 180, 110, 90, 80]
CVDS_HIDDEN_BEARISH = [0, 0, 40, 0, 0, 0, 80, 0, 0, 0]

# Monotonically increasing -> zero local minima/maxima (insufficient pivots).
PRICES_NO_PIVOTS = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109]
CVDS_NO_PIVOTS = [0.0] * 10


class TestFindPivotsExtractionRegression:
    """Task 1.3: check_divergence() output must be byte-identical pre/post
    the _find_pivots() extraction. Values below are the pre-refactor
    computation, verified independently against the pre-extraction logic
    (inline min/max scans identical to _find_pivots' body)."""

    def test_regular_bullish_fixture_unchanged(self):
        # Regular BULLISH: price LL + CVD HL.
        prices = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
        cvds = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]
        calc = CVDCalculator()
        _load_bars(calc, TF, prices, cvds)

        result = calc.check_divergence(TF)

        # min_indices = [1, 6] (local minima at 90 and 70).
        # prices[6]=70 < prices[1]=90 (LL) and cvds[6]=90 > cvds[1]=50 (HL) -> BULLISH.
        assert result["divergence"] == "BULLISH"
        assert result["bars_ago"] == 9 - 6
        assert result["strength"] == "WEAK"

    def test_regular_bearish_fixture_unchanged(self):
        # Regular BEARISH: price HH + CVD LH.
        prices = [50, 200, 40, 30, 20, 10, 240, 5, 3, 1]
        cvds = [0, 90, 0, 0, 0, 0, 40, 0, 0, 0]
        calc = CVDCalculator()
        _load_bars(calc, TF, prices, cvds)

        result = calc.check_divergence(TF)

        # max_indices = [1, 6]. prices[6]=240 > prices[1]=200 (HH),
        # cvds[6]=40 < cvds[1]=90 (LH) -> BEARISH.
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

        assert regular["divergence"] is None, (
            "Fixture must NOT independently satisfy regular's LL+HL condition"
        )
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
        """Price LL (not HL) at the min-pivot branch must not fire hidden bullish."""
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
        from backend.config import TIMEFRAMES

        for tf in TIMEFRAMES:
            calc = CVDCalculator()
            _load_bars(calc, tf, PRICES_HIDDEN_BULLISH_WEAK, CVDS_HIDDEN_BULLISH_WEAK)
            result = calc.get_all_indicators(tf)

            assert f"cvd_divergence_hidden_{tf}" in result
            assert result[f"cvd_divergence_hidden_{tf}"] == "BULLISH"
            assert f"cvd_divergence_hidden_{tf}_strength" in result
            assert f"cvd_divergence_hidden_{tf}_bars_ago" in result


# ---------------------------------------------------------------------------
# p2b-cvd-divergence-confluence: Legacy OrderFlowModule wiring integration
# (judgment-day R1 Fix 3 — the parity/unit tests only exercise the pure
# `divergence_confluence()` function; this drives the ACTUAL registry
# read-and-publish path at `backend/indicators/orderflow/module.py:661-676`
# through a real `OrderFlowModule` + real `IndicatorRegistry`, proving the
# module namespace ("orderflow") and key strings are wired correctly.)
# ---------------------------------------------------------------------------
REGULAR_BULLISH_PRICES = [100, 90, 110, 80, 120, 130, 70, 140, 150, 160]
REGULAR_BULLISH_CVDS = [0, 50, 0, 0, 0, 0, 90, 0, 0, 0]


class TestOrderFlowModuleConfluenceWiring:
    """Integration coverage for the Legacy confluence wiring block."""

    def test_two_of_three_tfs_bullish_publishes_confluence_true_via_real_module(self):
        registry = IndicatorRegistry()
        module = OrderFlowModule(registry)
        registry.register_module(module)

        # Seed 15m and 1h with a fixture that independently produces a real
        # regular BULLISH divergence (verified byte-identical in
        # TestFindPivotsExtractionRegression above). 4h is left empty (None).
        _load_bars(module.cvd, "15m", REGULAR_BULLISH_PRICES, REGULAR_BULLISH_CVDS)
        _load_bars(module.cvd, "1h", REGULAR_BULLISH_PRICES, REGULAR_BULLISH_CVDS)

        # Drive the period-close indicator publish path for each closed TF —
        # this is the exact call site (`_update_period_indicators`) that
        # contains the confluence wiring block under test.
        module._update_period_indicators("15m", current_price=0.0)
        module._update_period_indicators("1h", current_price=0.0)

        assert registry.get("orderflow", "cvd_divergence_15m") == "BULLISH"
        assert registry.get("orderflow", "cvd_divergence_1h") == "BULLISH"
        assert registry.get("orderflow", "cvd_divergence_bullish_confluence") is True
        assert registry.get("orderflow", "cvd_divergence_bearish_confluence") is False

    def test_confluence_keys_published_as_booleans_even_with_no_divergence(self):
        """Weaker fallback guarantee: even with all-None per-TF inputs, the
        wiring path must still publish both keys as real booleans (never
        None, never missing) — proving the namespace/key strings resolve."""
        registry = IndicatorRegistry()
        module = OrderFlowModule(registry)
        registry.register_module(module)

        module._update_period_indicators("15m", current_price=0.0)
        module._update_period_indicators("1h", current_price=0.0)
        module._update_period_indicators("4h", current_price=0.0)

        bullish = registry.get("orderflow", "cvd_divergence_bullish_confluence")
        bearish = registry.get("orderflow", "cvd_divergence_bearish_confluence")
        assert bullish is False
        assert bearish is False
        assert isinstance(bullish, bool)
        assert isinstance(bearish, bool)


class TestHiddenKeysDoNotAffectRegular:
    def test_regular_keys_unaffected_by_hidden_presence(self):
        calc = CVDCalculator()
        _load_bars(calc, TF, PRICES_HIDDEN_BULLISH_WEAK, CVDS_HIDDEN_BULLISH_WEAK)
        result = calc.get_all_indicators(TF)

        assert result[f"cvd_divergence_{TF}"] is None
        assert result[f"cvd_divergence_{TF}_bars_ago"] == 0
        assert result[f"cvd_divergence_{TF}_strength"] is None
