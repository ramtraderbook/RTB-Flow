"""Pins the forensic-audit fixes for the Imbalance indicator (Nautilus engine).

FIX-1: diagonal_sell must reference the level BELOW (buy[n-1]), mirroring
       diagonal_buy which references the level ABOVE (sell[n+1]). The old
       code computed sell[n]/buy[n+1] (upward reference) contradicting both
       its own inline comment and manual/INDICATOR_MODULES_3X.md.
FIX-2: a "pure-side" price level (one side == 0, other side > 0) is the
       STRONGEST possible imbalance (infinite ratio) and must be counted,
       not dropped by the ratio-guard as if it were absent. Applies to both
       same-level zones and diagonal counts.

Mirror file: backend_nautilus/tests/test_imbalance_diagonal_fix.py (Nautilus engine,
byte-identical assertions against backend_nautilus.indicators.orderflow.imbalance).
"""
from __future__ import annotations

from backend.indicators.orderflow.imbalance import ImbalanceCalculator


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
