"""Symmetric price-band tests for AbsorptionDetector (Nautilus canonical).

Pins the FIX for the forensic audit finding: the price-band comparison in
absorption_sell/absorption_buy was ONE-SIDED, admitting large ADVERSE
(wrong-direction) price moves as "absorption". True absorption requires the
price to stay roughly FLAT (symmetric band): abs(price_change_pct) <= max_price_pct.

Reference: Engram sdd/absorption-symmetric-band audit report (obs #2547).

- Flat-case behavior (price within tolerance) must be UNCHANGED (no regression).
- Adverse-tail cases (strong delta but price moved big in the "wrong" direction
  beyond tolerance) must now be REJECTED (was incorrectly flagged before the fix).
"""
from __future__ import annotations

from backend_nautilus.indicators.orderflow.absorption import (
    AbsorptionDetector,
    ABSORPTION_MAX_PRICE_PCT,
)

TF = "5m"
MAX_PCT = ABSORPTION_MAX_PRICE_PCT[TF]  # 0.08% for 5m


def _seed_small_delta_history(calc: AbsorptionDetector, n: int = 6) -> None:
    """Seed n small-delta, flat-price bars so a later strong-delta bar ranks P100."""
    price = 90_000.0
    for _ in range(n):
        calc.add_trade({"price": price, "quantity": 1.0, "is_buyer_maker": False})
        calc.add_trade({"price": price, "quantity": 0.9, "is_buyer_maker": True})
        calc.close_period(TF)


def _close_strong_delta_bar(
    calc: AbsorptionDetector, *, buy: bool, price_change_pct: float
) -> dict:
    """Close one bar with a strong one-sided delta and a specific price move.

    buy=True  -> strong BUY delta (aggressor not buyer_maker)  -> tests absorption_sell
    buy=False -> strong SELL delta (aggressor is buyer_maker)  -> tests absorption_buy
    """
    open_price = 90_000.0
    close_price = open_price * (1 + price_change_pct / 100.0)

    # First trade sets the "open" price.
    calc.add_trade({"price": open_price, "quantity": 0.001, "is_buyer_maker": not buy})
    # Bulk of the volume — strong one-sided delta.
    calc.add_trade({"price": open_price, "quantity": 10.0, "is_buyer_maker": not buy})
    # Last trade sets the "close" price (drives price_change_pct).
    calc.add_trade({"price": close_price, "quantity": 0.001, "is_buyer_maker": not buy})

    return calc.close_period(TF)


class TestSymmetricBandSellAbsorption:
    def test_flat_bar_still_flags_absorption_sell(self):
        """Unchanged: strong buy delta + price flat (within tolerance) -> absorption_sell True."""
        calc = AbsorptionDetector()
        _seed_small_delta_history(calc)

        bar = _close_strong_delta_bar(calc, buy=True, price_change_pct=MAX_PCT / 2)

        assert bar["percentile"] is not None and bar["percentile"] >= 75
        assert bar["absorption_sell"] is True

    def test_adverse_crash_no_longer_flags_absorption_sell(self):
        """THE FIX: strong buy delta + price CRASHES -2% (beyond tolerance) -> absorption_sell False.

        Before the fix (one-sided band `price_change_pct <= max_price_pct`), a large
        NEGATIVE price move satisfied the cap and incorrectly flagged absorption_sell.
        """
        calc = AbsorptionDetector()
        _seed_small_delta_history(calc)

        bar = _close_strong_delta_bar(calc, buy=True, price_change_pct=-2.0)

        assert bar["percentile"] is not None and bar["percentile"] >= 75
        assert bar["absorption_sell"] is False, (
            "Adverse crash (-2%%) with strong buy delta must NOT flag absorption_sell "
            "after the symmetric-band fix"
        )


class TestSymmetricBandBuyAbsorption:
    def test_flat_bar_still_flags_absorption_buy(self):
        """Unchanged: strong sell delta + price flat (within tolerance) -> absorption_buy True."""
        calc = AbsorptionDetector()
        _seed_small_delta_history(calc)

        bar = _close_strong_delta_bar(calc, buy=False, price_change_pct=-MAX_PCT / 2)

        assert bar["percentile"] is not None and bar["percentile"] >= 75
        assert bar["absorption_buy"] is True

    def test_adverse_blowoff_no_longer_flags_absorption_buy(self):
        """THE FIX: strong sell delta + price BLOWS OFF +2% (beyond tolerance) -> absorption_buy False.

        Before the fix (one-sided band `price_change_pct >= -max_price_pct`), a large
        POSITIVE price move satisfied the cap and incorrectly flagged absorption_buy.
        """
        calc = AbsorptionDetector()
        _seed_small_delta_history(calc)

        bar = _close_strong_delta_bar(calc, buy=False, price_change_pct=2.0)

        assert bar["percentile"] is not None and bar["percentile"] >= 75
        assert bar["absorption_buy"] is False, (
            "Adverse blow-off (+2%%) with strong sell delta must NOT flag absorption_buy "
            "after the symmetric-band fix"
        )


class TestSymmetricBandGetCurrentAbsorption:
    """get_current_absorption() (unclosed-bar live view) must use the same symmetric band."""

    def test_live_sell_adverse_crash_no_longer_flags(self):
        calc = AbsorptionDetector()
        _seed_small_delta_history(calc)

        open_price = 90_000.0
        close_price = open_price * (1 - 2.0 / 100.0)  # -2%
        calc.add_trade({"price": open_price, "quantity": 0.001, "is_buyer_maker": False})
        calc.add_trade({"price": open_price, "quantity": 10.0, "is_buyer_maker": False})
        calc.add_trade({"price": close_price, "quantity": 0.001, "is_buyer_maker": False})

        live = calc.get_current_absorption(TF)
        assert live[f"absorption_sell_live_{TF}"] is False


class TestSymmetricBandSeedFromKlines:
    """seed_from_klines() must use the same symmetric band as close_period()."""

    def test_seed_adverse_crash_no_longer_flags_absorption_sell(self):
        calc = AbsorptionDetector()

        # 5 small-delta flat-price seed klines (escape the <5-bar guard).
        klines = [
            {"volume": 2.0, "taker_buy_base_vol": 1.1, "open": 90_000.0, "close": 90_000.0},
            {"volume": 2.0, "taker_buy_base_vol": 0.9, "open": 90_000.0, "close": 90_000.0},
            {"volume": 2.0, "taker_buy_base_vol": 1.1, "open": 90_000.0, "close": 90_000.0},
            {"volume": 2.0, "taker_buy_base_vol": 0.9, "open": 90_000.0, "close": 90_000.0},
            {"volume": 2.0, "taker_buy_base_vol": 1.1, "open": 90_000.0, "close": 90_000.0},
            # Strong buy delta + a -2% adverse crash — must NOT flag absorption_sell.
            {
                "volume": 10.0,
                "taker_buy_base_vol": 10.0,
                "open": 90_000.0,
                "close": 90_000.0 * (1 - 2.0 / 100.0),
            },
        ]
        calc.seed_from_klines(TF, klines)

        last_bar = list(calc._history[TF])[-1]
        assert last_bar["percentile"] is not None and last_bar["percentile"] >= 75
        assert last_bar["absorption_sell"] is False
