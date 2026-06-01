"""Unit test for catalog_helpers conversion parity.

Validates TradeTick and Bar conversion from a synthetic DataFrame against
expected values — no catalog I/O, purely the helpers.
"""

from __future__ import annotations

import pandas as pd
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.data.catalog_helpers import (
    make_instrument,
    trade_ticks_from_df,
    bars_from_df,
    BAR_SPECS,
)


def test_make_instrument_allows_fee_override():
    """Native execution can align instrument fee model with CLI fees."""
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.00055)

    assert str(instrument.taker_fee) == "0.00055"
    assert str(instrument.maker_fee) == "0.00055"


def _make_synthetic_df():
    data = {
        "timestamp": [
            1768003200015,
            1768003200100,
            1768003500030,  # +5 min later
            1768003800050,  # +10 min
            1768006800010,  # +1h later
        ],
        "price": [
            90603.7,
            90604.1,
            90610.0,
            90590.0,
            90600.0,
        ],
        "quantity": [
            0.001,
            0.002,
            0.005,
            0.003,
            0.010,
        ],
        "is_buyer_maker": [
            False,
            True,
            False,
            True,
            False,
        ],
    }
    return pd.DataFrame(data)


class TestTradeTickConversion:
    def test_trade_tick_count(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        ticks = trade_ticks_from_df(df, instrument)
        assert len(ticks) == 5

    def test_first_tick_values(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        ticks = trade_ticks_from_df(df, instrument)
        t = ticks[0]
        assert t.price.as_double() == 90603.7
        assert t.size.as_double() == 0.001
        assert t.aggressor_side == AggressorSide.BUYER  # is_buyer_maker=False => BUYER
        assert t.ts_event == 1768003200015 * 1_000_000

    def test_seller_aggressor(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        ticks = trade_ticks_from_df(df, instrument)
        t = ticks[1]  # is_buyer_maker=True => SELLER
        assert t.aggressor_side == AggressorSide.SELLER

    def test_trade_id_format(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        ticks = trade_ticks_from_df(df, instrument)
        assert str(ticks[0].trade_id).startswith("T")


class TestBarConversion:
    def test_bar_count_5m(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        bars = bars_from_df(df, instrument)

        bars_5m = [b for b in bars if "-5-MINUTE-" in str(b.bar_type)]
        assert len(bars_5m) == 4

    def test_bar_ohlcv_5m_first_bucket(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        bars = bars_from_df(df, instrument)
        bars_5m = [b for b in bars if "-5-MINUTE-" in str(b.bar_type)]
        bars_5m.sort(key=lambda b: b.ts_event)
        b = bars_5m[0]
        assert b.open.as_double() == 90603.7
        assert b.high.as_double() == 90604.1
        assert b.low.as_double() == 90603.7
        assert b.close.as_double() == 90604.1
        assert b.volume.as_double() == 0.003

    def test_bar_1h_count(self):
        df = _make_synthetic_df()
        instrument = make_instrument()
        bars = bars_from_df(df, instrument)
        bars_1h = [b for b in bars if "-1-HOUR-" in str(b.bar_type)]
        assert len(bars_1h) >= 1  # at least 1h bucket
