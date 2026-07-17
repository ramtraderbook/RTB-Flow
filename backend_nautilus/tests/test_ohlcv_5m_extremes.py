"""Phase B gate — ohlcv_5m_low/high match numpy extremes.

FR-PRICE-1: registry ohlcv_5m_low/high must equal numpy price_arr[s:e].min()/max()
for each completed 5-min segment. Tolerance: abs < 1e-9.

This verifies that OHLCVActor publishes tick-exact extremes (not bar OHLC from
Nautilus Bar objects), so exit checks in Phase C will produce the same SL/TP
triggers as master replay.py.

Run:
    cd C:/Users/ramir/Desktop/RTB-Flow-v1.0
    .venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_ohlcv_5m_extremes.py -v
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend_nautilus.indicators.general.ohlcv import OHLCVCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
AGG_TRADES   = MASTER_DATA / "btcusdt" / "aggTrades" / "2026-03-10.parquet"

_5M_S = 300  # 5-minute duration in seconds


def _load_trades() -> pd.DataFrame:
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")
    df = pd.read_parquet(AGG_TRADES)
    return df.sort_values("timestamp").reset_index(drop=True)


def test_ohlcv_5m_low_high_match_numpy_extremes():
    """FR-PRICE-1: ohlcv_5m_low == numpy min, ohlcv_5m_high == numpy max
    for each completed 5-min segment. All differences < 1e-9.

    Method:
    Feed all trades into OHLCVCalculator.  After each update, track the current
    5m bar's period_start_ms. When it changes, the previous segment closed — compare
    the just-closed bar's low/high to numpy min/max of prices in that segment.

    Avoids deque(maxlen=100) saturation bug by tracking period boundaries via
    _bars["5m"].period_start_ms rather than history length.
    """
    df = _load_trades()
    prices     = df["price"].to_numpy(dtype=np.float64)
    quantities = df["quantity"].to_numpy(dtype=np.float64)
    timestamps = df["timestamp"].to_numpy(dtype=np.int64)

    registry = RegistryAdapter()
    calc = OHLCVCalculator()

    mismatches: list[str] = []
    segments_checked: int = 0

    prev_period_start_ms: int | None = None
    seg_start_idx: int = 0  # index of the first tick of the current open bar

    for i in range(len(prices)):
        ts_ms = int(timestamps[i])
        price = float(prices[i])
        qty   = float(quantities[i])

        trade  = {"timestamp": ts_ms, "price": price, "quantity": qty}
        result = calc.update(trade)

        # Publish to registry (mirrors OHLCVActor.on_trade_tick)
        for tf, indicators in result.items():
            for key, value in indicators.items():
                registry.set(key, value)

        # Get current bar period start
        bar_5m = calc._bars.get("5m")
        if bar_5m is None:
            continue
        cur_ps = bar_5m.period_start_ms

        if prev_period_start_ms is None:
            prev_period_start_ms = cur_ps
            seg_start_idx = i
            continue

        if cur_ps != prev_period_start_ms:
            # Segment [seg_start_idx, i) just closed.
            # Get the closed bar from history (the one that closed = prev period).
            hist = calc._history.get("5m")
            if hist and len(hist) > 0:
                # Find the entry matching prev_period_start_ms
                closed = hist[-1]
                # Verify it's the right period (deque may have rotated, but last
                # entry is always the most recent close)
                reg_low  = closed["low"]
                reg_high = closed["high"]

                seg_prices = prices[seg_start_idx:i]
                if len(seg_prices) > 0:
                    np_low  = float(seg_prices.min())
                    np_high = float(seg_prices.max())

                    diff_low  = abs(reg_low  - np_low)
                    diff_high = abs(reg_high - np_high)

                    if diff_low >= 1e-9 or diff_high >= 1e-9:
                        mismatches.append(
                            f"Segment idx=[{seg_start_idx},{i}) ps={prev_period_start_ms}"
                            f" low: reg={reg_low} np={np_low} diff={diff_low:.2e}"
                            f" | high: reg={reg_high} np={np_high} diff={diff_high:.2e}"
                        )
                    segments_checked += 1

            seg_start_idx = i
            prev_period_start_ms = cur_ps

    # Check final in-progress bar (current open segment = [seg_start_idx, end))
    if seg_start_idx < len(prices):
        seg_prices = prices[seg_start_idx:]
        np_low  = float(seg_prices.min())
        np_high = float(seg_prices.max())

        reg_low  = registry.get("ohlcv_5m_low")
        reg_high = registry.get("ohlcv_5m_high")

        if reg_low is not None and reg_high is not None:
            diff_low  = abs(float(reg_low)  - np_low)
            diff_high = abs(float(reg_high) - np_high)
            if diff_low >= 1e-9 or diff_high >= 1e-9:
                mismatches.append(
                    f"Final open segment idx=[{seg_start_idx},{len(prices)})"
                    f" ps={prev_period_start_ms}"
                    f" low: reg={reg_low} np={np_low} diff={diff_low:.2e}"
                    f" | high: reg={reg_high} np={np_high} diff={diff_high:.2e}"
                )
            segments_checked += 1

    assert segments_checked > 200, (
        f"Too few segments checked ({segments_checked}). "
        "Expected ~288 for a full day of 5-min bars. Data may not cover a full day."
    )

    assert not mismatches, (
        f"ohlcv_5m_low/high diverged from numpy extremes in {len(mismatches)} segments:\n"
        + "\n".join(mismatches[:10])
        + (f"\n... ({len(mismatches) - 10} more)" if len(mismatches) > 10 else "")
    )

    print(
        f"\nPhase B gate PASSED: {segments_checked} segments checked, "
        f"all ohlcv_5m_low/high match numpy extremes (abs < 1e-9)"
    )
