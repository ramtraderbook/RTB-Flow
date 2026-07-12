"""D2(b) fix lock-in (Legacy, ported from Nautilus AggressiveActor.on_bar) —
aggressive_percentile_{tf} must rank the just-closed bar's own activity
against PRIOR history only (self-exclusion), same convention as
cvd.get_cvd_percentile (`hist[:-1]`) and the VPIN fix in aggtrade_extras.py.

`on_period_close_sync()` used to call `snapshot_rolling_window()` (which
appends this bar's own snapshot and rebuilds the sorted-array cache used for
ranking) BEFORE `get_all_indicators()` (which ranks this bar's own live
counts against that same cache) — so a bar always ranked against a history
set that already contained an entry identical to itself, inflating the
ranking denominator by one slot. The fix reorders the two calls: rank first
(against prior-only history), then append/rebuild for future bars — mirroring
the already-fixed Nautilus AggressiveActor.on_bar().
"""
from __future__ import annotations

from backend.indicators.orderflow.aggressive import WHALE_THRESHOLD
from backend.indicators.orderflow.module import OrderFlowModule


class _DummyRegistry:
    def get(self, module: str, indicator: str):  # noqa: D401 - helper de test
        return None


def _period_data(close: float = 100.0) -> dict:
    return {
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1.0,
        "buy_volume": 0.5,
        "sell_volume": 0.5,
        "vwap": close,
    }


def _feed_trade(module: OrderFlowModule, ts_ms: int, qty: float, is_buyer_maker: bool) -> None:
    module.process_trade_sync(
        {
            "price": 100.0,
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
            "timestamp": ts_ms,
        }
    )


def test_5m_percentile_excludes_current_bar_from_denominator() -> None:
    module = OrderFlowModule(_DummyRegistry())
    module._backtest_mode = True

    bar_close_s = 300  # 5m
    base_ts_ms = 1_735_689_600_000

    # Bars 1-5: zero whale/large activity — five PRIOR closed windows, all
    # with whale_buy_count == 0. Feed a tiny (below LARGE_THRESHOLD) trade
    # per bar just to advance _last_trade_ts_s deterministically.
    for i in range(5):
        ts_ms = base_ts_ms + i * bar_close_s * 1000
        _feed_trade(module, ts_ms, qty=0.001, is_buyer_maker=False)
        module.on_period_close_sync("5m", _period_data(), ts_ms / 1000)

    # Bar 6: exactly one whale-buy trade, then close.
    ts_ms_6 = base_ts_ms + 5 * bar_close_s * 1000
    _feed_trade(module, ts_ms_6, qty=WHALE_THRESHOLD, is_buyer_maker=False)
    module.on_period_close_sync("5m", _period_data(), ts_ms_6 / 1000)

    pct = module.get_value("aggressive_percentile_5m")
    assert pct is not None, "percentile dict must be populated after 5 prior closes"
    assert pct["bars_history"] == 5, (
        f"prior-only history must be exactly 5 (bars 1-5, NOT including bar 6 "
        f"itself) — got {pct['bars_history']}. If this is 6, the self-exclusion "
        f"ordering fix regressed (bar 6 got appended before ranking)."
    )
    # Self-exclusion: rank vs 5 PRIOR zero-activity closes only ->
    # 5 zeros strictly-below the new whale_buy_count(=1) -> 5/5*100 == 100.0.
    # The old (self-included) ordering would have appended bar 6's own count
    # FIRST, making n=6 and whale_buy_pct == 5/6*100 ~= 83.3 instead.
    assert pct["whale_buy_pct"] == 100.0, (
        f"expected 100.0 (self-excluded, n=5) got {pct['whale_buy_pct']!r} — "
        "if this is ~83.3, self-inclusion regressed (D2(b))"
    )
