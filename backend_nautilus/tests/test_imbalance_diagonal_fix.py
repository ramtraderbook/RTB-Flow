"""Pins the forensic-audit fixes for the Imbalance indicator (Nautilus engine).

FIX-1: diagonal_sell must reference the level BELOW (buy[n-1]), mirroring
       diagonal_buy which references the level ABOVE (sell[n+1]). The old
       code computed sell[n]/buy[n+1] (upward reference) contradicting both
       its own inline comment and manual/INDICATOR_MODULES_3X.md.
FIX-2: a "pure-side" price level (one side == 0, other side > 0) is the
       STRONGEST possible imbalance (infinite ratio) and must be counted,
       not dropped by the ratio-guard as if it were absent. Applies to both
       same-level zones and diagonal counts.

FIX-3 (this round, judgment-day F1/F2): pure-side ratio must be a FINITE
      sentinel (JSON-safe), not float("inf") — and diagonal pure-side
      branches must respect the same MIN_VOL_THRESHOLD volume floor that
      same-level zones already have.

Mirror file: backend/tests/test_imbalance_diagonal_fix.py (legacy engine,
byte-identical assertions against backend.indicators.orderflow.imbalance).
"""
from __future__ import annotations

import json
import math

from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator


def _trade(price: float, qty: float, is_buyer_maker: bool) -> dict:
    return {"price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}


def _fill_level(calc: ImbalanceCalculator, price: float, buy_vol: float, sell_vol: float) -> None:
    """Feed trades so that the $10 level containing `price` accumulates the
    requested buy_vol / sell_vol (is_buyer_maker=False => aggressive buy)."""
    if buy_vol > 0:
        calc.add_trade(_trade(price, buy_vol, is_buyer_maker=False))
    if sell_vol > 0:
        calc.add_trade(_trade(price, sell_vol, is_buyer_maker=True))


# ---------------------------------------------------------------------------
# FIX-1: diagonal_sell reference level
# ---------------------------------------------------------------------------

class TestDiagonalSellReferencesLevelBelow:
    def test_diagonal_sell_fires_when_imbalanced_vs_level_below(self):
        """sell[n] imbalanced vs buy[n-1] (below) but NOT vs buy[n+1] (above)
        must fire diagonal_sell (was missing before the fix)."""
        calc = ImbalanceCalculator()
        # Levels: 100 (buy[n-1]=1.0), 110 (sell[n]=3.5), 120 (buy[n+1]=10.0)
        # sell[110]/buy[100] = 3.5/1.0 = 3.5 >= 3.0  -> should fire (below)
        # sell[110]/buy[120] = 3.5/10.0 = 0.35        -> should NOT fire (above)
        _fill_level(calc, 105.0, buy_vol=1.0, sell_vol=0.0)   # level 100
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=3.5)   # level 110
        _fill_level(calc, 125.0, buy_vol=10.0, sell_vol=0.0)  # level 120

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_sell"] == 1, (
            f"Expected diagonal_sell=1 (sell[110]/buy[100]=3.5 below), got {result['diagonal_sell']}"
        )

    def test_diagonal_sell_does_not_fire_only_vs_level_above(self):
        """Reverse config: sell[n] imbalanced vs buy[n+1] (above) only —
        must NOT fire diagonal_sell (the old buggy behavior)."""
        calc = ImbalanceCalculator()
        # Levels: 100 (buy[n-1]=10.0 -- NOT imbalanced below), 110 (sell[n]=3.5),
        # 120 (buy[n+1]=1.0 -- imbalanced above under the OLD buggy formula)
        _fill_level(calc, 105.0, buy_vol=10.0, sell_vol=0.0)  # level 100
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=3.5)   # level 110
        _fill_level(calc, 125.0, buy_vol=1.0, sell_vol=0.0)   # level 120

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_sell"] == 0, (
            f"diagonal_sell must NOT fire from the level ABOVE (old buggy ref), got {result['diagonal_sell']}"
        )

    def test_diagonal_buy_reference_unchanged_level_above(self):
        """Mirror-check: diagonal_buy must still reference sell[n+1] (above),
        unaffected by the diagonal_sell fix."""
        calc = ImbalanceCalculator()
        # Levels: 100 (buy[n]=3.5), 110 (sell[n+1]=1.0)
        # buy[100]/sell[110] = 3.5/1.0 = 3.5 >= 3.0 -> should fire (above)
        _fill_level(calc, 105.0, buy_vol=3.5, sell_vol=0.0)  # level 100
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=1.0)  # level 110

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_buy"] == 1, (
            f"Expected diagonal_buy=1 (buy[100]/sell[110]=3.5 above), got {result['diagonal_buy']}"
        )


# ---------------------------------------------------------------------------
# FIX-2: pure-side gap
# ---------------------------------------------------------------------------

class TestPureSideImbalanceCounted:
    def test_pure_buy_level_counts_as_buy_zone(self):
        """buy_vol > 0, sell_vol == 0 (100%-one-sided) must count as a buy zone."""
        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.5, sell_vol=0.0)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["buy_count"] == 1, f"Expected pure-buy level counted, got buy_count={result['buy_count']}"
        assert result["buy_zones"][0]["price"] == 100.0
        assert result["buy_zones"][0]["sell_vol"] == 0.0

    def test_pure_sell_level_counts_as_sell_zone(self):
        """sell_vol > 0, buy_vol == 0 (100%-one-sided) must count as a sell zone."""
        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.0, sell_vol=0.5)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["sell_count"] == 1, f"Expected pure-sell level counted, got sell_count={result['sell_count']}"
        assert result["sell_zones"][0]["price"] == 100.0
        assert result["sell_zones"][0]["buy_vol"] == 0.0

    def test_pure_side_diagonal_buy_counted(self):
        """Diagonal pure-side: buy[n] > 0 & sell[n+1] == 0 must count as diagonal_buy."""
        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.5, sell_vol=0.0)   # level 100 (buy[n])
        _fill_level(calc, 115.0, buy_vol=0.01, sell_vol=0.0)  # level 110 (present, sell[n+1] == 0 exactly)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_buy"] == 1, (
            f"Expected diagonal_buy=1 (pure buy[100] vs sell[110]==0), got {result['diagonal_buy']}"
        )

    def test_pure_side_diagonal_sell_counted(self):
        """Diagonal pure-side: sell[n] > 0 & buy[n-1] == 0 must count as diagonal_sell."""
        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.0, sell_vol=0.01)  # level 100 (present, buy[n-1] == 0 exactly)
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=0.5)   # level 110 (sell[n])

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_sell"] == 1, (
            f"Expected diagonal_sell=1 (pure sell[110] vs buy[100]==0), got {result['diagonal_sell']}"
        )


# ---------------------------------------------------------------------------
# F1 (judgment-day): pure-side ratio must be a FINITE, JSON-safe sentinel
# ---------------------------------------------------------------------------

class TestPureSideRatioIsFiniteAndJsonSafe:
    def test_pure_buy_ratio_is_finite_and_still_maximal(self):
        """Pure-side buy zone ratio must be finite AND >= IMBALANCE_RATIO
        (still counts as imbalance) — not float("inf")."""
        from backend_nautilus.indicators.orderflow.imbalance import IMBALANCE_RATIO

        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.5, sell_vol=0.0)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        ratio = result["buy_zones"][0]["ratio"]
        assert math.isfinite(ratio), f"Pure-side ratio must be finite, got {ratio}"
        assert ratio >= IMBALANCE_RATIO, f"Pure-side ratio must still count as imbalance, got {ratio}"

    def test_pure_sell_ratio_is_finite_and_still_maximal(self):
        from backend_nautilus.indicators.orderflow.imbalance import IMBALANCE_RATIO

        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.0, sell_vol=0.5)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        ratio = result["sell_zones"][0]["ratio"]
        assert math.isfinite(ratio), f"Pure-side ratio must be finite, got {ratio}"
        assert ratio >= IMBALANCE_RATIO, f"Pure-side ratio must still count as imbalance, got {ratio}"

    def test_zones_are_json_serializable_with_allow_nan_false(self):
        """Proves no inf/nan reaches a strict JSON boundary (FastAPI
        JSONResponse uses allow_nan=False and raises ValueError on inf)."""
        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.5, sell_vol=0.0)
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=0.5)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        # Must not raise ValueError("Out of range float values are not JSON compliant")
        serialized = json.dumps(
            {"buy_zones": result["buy_zones"], "sell_zones": result["sell_zones"]},
            allow_nan=False,
        )
        assert "Infinity" not in serialized


# ---------------------------------------------------------------------------
# F2 (judgment-day): diagonal pure-side must respect MIN_VOL_THRESHOLD floor
# ---------------------------------------------------------------------------

class TestDiagonalPureSideRespectsVolumeFloor:
    def test_diagonal_buy_dust_below_floor_does_not_count(self):
        """bv_curr=dust (below MIN_VOL_THRESHOLD), sv_next=0, one-sided —
        must NOT count as diagonal_buy (was counting before the floor fix)."""
        from backend_nautilus.indicators.orderflow.imbalance import MIN_VOL_THRESHOLD

        calc = ImbalanceCalculator()
        dust = MIN_VOL_THRESHOLD / 100  # well below the floor
        _fill_level(calc, 105.0, buy_vol=dust, sell_vol=0.0)   # level 100 (dust buy, one-sided)
        _fill_level(calc, 115.0, buy_vol=0.01, sell_vol=0.0)   # level 110 (present, sell[n+1] == 0)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_buy"] == 0, (
            f"Dust diagonal_buy below MIN_VOL_THRESHOLD must NOT count, got {result['diagonal_buy']}"
        )

    def test_diagonal_sell_dust_below_floor_does_not_count(self):
        """sv_next=dust (below MIN_VOL_THRESHOLD), bv_curr=0, one-sided —
        must NOT count as diagonal_sell."""
        from backend_nautilus.indicators.orderflow.imbalance import MIN_VOL_THRESHOLD

        calc = ImbalanceCalculator()
        dust = MIN_VOL_THRESHOLD / 100
        _fill_level(calc, 105.0, buy_vol=0.0, sell_vol=0.01)   # level 100 (present, buy[n-1] == 0)
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=dust)   # level 110 (dust sell, one-sided)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_sell"] == 0, (
            f"Dust diagonal_sell below MIN_VOL_THRESHOLD must NOT count, got {result['diagonal_sell']}"
        )

    def test_diagonal_buy_at_floor_still_counts(self):
        """Volume exactly at/above MIN_VOL_THRESHOLD + one-sided must still count."""
        from backend_nautilus.indicators.orderflow.imbalance import MIN_VOL_THRESHOLD

        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=MIN_VOL_THRESHOLD, sell_vol=0.0)
        _fill_level(calc, 115.0, buy_vol=0.01, sell_vol=0.0)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_buy"] == 1, (
            f"Diagonal_buy at/above MIN_VOL_THRESHOLD must still count, got {result['diagonal_buy']}"
        )

    def test_diagonal_sell_at_floor_still_counts(self):
        """Mirror of test_diagonal_buy_at_floor_still_counts — diagonal_sell
        was the ACTUAL bug direction (FIX-1), so this coverage matters most."""
        from backend_nautilus.indicators.orderflow.imbalance import MIN_VOL_THRESHOLD

        calc = ImbalanceCalculator()
        _fill_level(calc, 105.0, buy_vol=0.0, sell_vol=0.01)
        _fill_level(calc, 115.0, buy_vol=0.0, sell_vol=MIN_VOL_THRESHOLD)

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_sell"] == 1, (
            f"Diagonal_sell at/above MIN_VOL_THRESHOLD must still count, got {result['diagonal_sell']}"
        )

    def test_diagonal_both_zero_does_not_count(self):
        """F3: both sides zero (no volume at all in the pair) must NOT count
        as diagonal imbalance in either direction."""
        calc = ImbalanceCalculator()
        # Force both adjacent levels to exist in the footprint dict with zero
        # volume on both sides (defaultdict entries, no trades contributed).
        calc._footprint["5m"][100.0]
        calc._footprint["5m"][110.0]

        result = calc._analyze_footprint(dict(calc._footprint["5m"]))
        assert result["diagonal_buy"] == 0, f"Both-zero pair must not count diagonal_buy, got {result['diagonal_buy']}"
        assert result["diagonal_sell"] == 0, f"Both-zero pair must not count diagonal_sell, got {result['diagonal_sell']}"
