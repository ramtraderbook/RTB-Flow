"""Unit test for catalog_helpers conversion parity.

Validates TradeTick and Bar conversion from a synthetic DataFrame against
expected values — no catalog I/O, purely the helpers.
"""

from __future__ import annotations

import numpy as np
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
        offsets = {'5-MINUTE-LAST': 5, '15-MINUTE-LAST': 4, '1-HOUR-LAST': 3,
                   '4-HOUR-LAST': 2, '1-DAY-LAST': 1}
        assert all(b.ts_init == b.ts_event - offsets[str(b.bar_type.spec)] for b in bars)

        bars_5m = [b for b in bars if "-5-MINUTE-" in str(b.bar_type)]
        # live emits a bar per period (Nautilus time_bars_build_with_no_updates=True); see test_bar_semantics_live_parity.py
        assert len(bars_5m) == 13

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


# ---------------------------------------------------------------------------
# Vectorized bars_from_df equivalence (Phase 4 — Task 4.4)
# ---------------------------------------------------------------------------

def _bars_from_df_reference(df, instrument) -> list:
    """Reference implementation using iterrows() — the pre-vectorization path."""
    from nautilus_trader.model.data import Bar, BarSpecification, BarType
    from nautilus_trader.model.enums import PriceType

    bars = []
    src = df[["timestamp", "price", "quantity"]].copy()
    for rank, (_, (dur_ms, step, agg)) in enumerate(BAR_SPECS.items()):
        work = src.copy()
        work["period_start"] = (work["timestamp"] // dur_ms) * dur_ms
        grouped = work.groupby("period_start", sort=True).agg(
            open=("price", "first"),
            high=("price", "max"),
            low=("price", "min"),
            close=("price", "last"),
            volume=("quantity", "sum"),
        )
        bar_type = BarType(
            instrument.id,
            BarSpecification(step, agg, PriceType.LAST),
        )
        # live emits a bar per period (Nautilus time_bars_build_with_no_updates=True); see test_bar_semantics_live_parity.py
        previous_close = None
        for period_start in range(int(grouped.index[0]), int(grouped.index[-1]) + dur_ms, dur_ms):
            if period_start in grouped.index:
                row = grouped.loc[period_start]
                previous_close = row.close
            else:
                row = pd.Series(dict(open=previous_close, high=previous_close, low=previous_close, close=previous_close, volume=0.0))
            ts_ns = int(period_start + dur_ms) * 1_000_000
            bars.append(
                Bar(
                    bar_type=bar_type,
                    open=instrument.make_price(float(row.open)),
                    high=instrument.make_price(float(row.high)),
                    low=instrument.make_price(float(row.low)),
                    close=instrument.make_price(float(row.close)),
                    volume=instrument.make_qty(float(row.volume)),
                    ts_event=ts_ns,
                    ts_init=ts_ns - 5 + rank,
                )
            )
    return bars


def _bar_to_dict(b) -> dict:
    """Extract field dict from a Bar for comparison."""
    return {
        "bar_type_str": str(b.bar_type),
        "open": b.open.as_double(),
        "high": b.high.as_double(),
        "low": b.low.as_double(),
        "close": b.close.as_double(),
        "volume": b.volume.as_double(),
        "ts_event": b.ts_event,
        "ts_init": b.ts_init,
    }


class TestBarsFromDfEquivalence:
    """Vectorized bars_from_df() matches iterrows reference field-by-field."""

    def test_small_synthetic_matches_reference(self):
        """Tiny synthetic DataFrame: vectorized == iterrows reference."""
        df = _make_synthetic_df()
        instrument = make_instrument()

        new_bars = bars_from_df(df, instrument)
        ref_bars = _bars_from_df_reference(df, instrument)

        assert len(new_bars) == len(ref_bars), (
            f"Count mismatch: {len(new_bars)} vs {len(ref_bars)}"
        )

        for i, (nb, rb) in enumerate(zip(new_bars, ref_bars)):
            nd = _bar_to_dict(nb)
            rd = _bar_to_dict(rb)
            assert nd["bar_type_str"] == rd["bar_type_str"], (
                f"Bar {i} bar_type mismatch: {nd['bar_type_str']} vs {rd['bar_type_str']}"
            )
            for key in ("open", "high", "low", "close", "volume", "ts_event", "ts_init"):
                delta = abs(nd[key] - rd[key])
                assert delta < 1e-10, (
                    f"Bar {i} key={key}: {nd[key]} vs {rd[key]} (delta={delta})"
                )

    def test_larger_random_synthetic_matches_reference(self):
        """100-trade random synthetic DataFrame: vectorized == iterrows reference."""
        rng = np.random.default_rng(42)

        base_ts = 1_767_225_600_000  # 2026-01-01 00:00 UTC
        n = 100
        data = {
            "timestamp": (base_ts + rng.integers(0, 86_400_000, size=n)).astype("int64"),
            "price": (90000.0 + rng.uniform(-500, 500, size=n)).round(1),
            "quantity": rng.uniform(0.001, 1.0, size=n).round(3),
        }
        df = pd.DataFrame(data)
        df = df.sort_values("timestamp").reset_index(drop=True)

        instrument = make_instrument()

        new_bars = bars_from_df(df, instrument)
        ref_bars = _bars_from_df_reference(df, instrument)

        assert len(new_bars) == len(ref_bars), (
            f"Count mismatch on random data: {len(new_bars)} vs {len(ref_bars)}"
        )

        for i, (nb, rb) in enumerate(zip(new_bars, ref_bars)):
            nd = _bar_to_dict(nb)
            rd = _bar_to_dict(rb)
            assert nd["bar_type_str"] == rd["bar_type_str"], (
                f"Bar {i} bar_type mismatch"
            )
            for key in ("open", "high", "low", "close", "volume", "ts_event", "ts_init"):
                delta = abs(nd[key] - rd[key])
                assert delta < 1e-10, (
                    f"Bar {i} key={key}: {nd[key]} vs {rd[key]} (delta={delta})"
                )
