"""Tests for sweep_follow_through_{tf} (ADR-0013).

Covers the ADR-0013 §5 "Required tests" list:
1. Anti-lookahead (mandatory)
2. Causality/determinism
3. Sign convention
4. Best-score wins within one origin bar
5. Overlapping windows resolve independently, FIFO
6. Wall-clock guard (MissingSimTimeError)
7. Availability classification
8. Existing gates stay green (test_sweep_parity.py, run separately)

Plus (from the apply-phase task brief, not literally itemized in the ADR
but required by the fidelity contract):
- Normalization: same %-move at $30k vs $110k -> identical value.
- None contract: None until first resolution / insufficient bars.

All tests drive `SweepDetector` directly (the exact code path `SweepActor`
calls — single code path, no actor/nautilus scaffolding needed to exercise
the causality mechanism deterministically).
"""
from __future__ import annotations

import pytest

from backend_nautilus.indicators.errors import MissingSimTimeError
from backend_nautilus.indicators.orderflow.sweep import (
    SweepDetector,
    SWEEP_FT_K,
    SWEEP_FT_TFS,
)

BAR_MS_5M = 300_000  # 5m bar duration in ms

# Bar duration per TF, for the parametrized anti-lookahead test — mirrors
# _TF_SECONDS in test_sweep_parity.py.
TF_BAR_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}


def _feed_sweep(
    detector: SweepDetector,
    ts_ms_start: int,
    direction: str,
    prices: list[float],
    qty_each: float = 0.02,
) -> dict | None:
    """Feed a synthetic sweep (ascending prices for BUY, descending for SELL).

    All trades land within the same SWEEP_WINDOW_MS=100ms window so they
    form a single sweep candidate. Returns the FIRST registered sweep dict
    from this batch (subsequent trades in the same batch keep re-detecting
    the same sweep but get debounced -> None, which is expected and does
    not mean detection failed).
    """
    first_result = None
    for i, price in enumerate(prices):
        trade = {
            "timestamp": ts_ms_start + i,
            "price": price,
            "quantity": qty_each,
            "is_buyer_maker": direction == "SELL",
        }
        result = detector.add_trade(trade)
        if first_result is None and result is not None:
            first_result = result
    return first_result


def _bar_close_ms(bar_index: int, bar_ms: int = BAR_MS_5M) -> int:
    """bar_index=1 -> first bar close (T), bar_index=2 -> T+1, etc."""
    return bar_index * bar_ms


# ---------------------------------------------------------------------------
# 1. Anti-lookahead (mandatory)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tf", SWEEP_FT_TFS)
def test_anti_lookahead(tf):
    """A sweep registered in bar T must not leak into published values before T+K.

    Parametrized over all of SWEEP_FT_TFS (5m/15m/1h) — the causality
    mechanism (resolve-then-enroll in on_bar_close_ft) is TF-agnostic
    (K=3 bars fixed cross-TF, per ADR-0013 §1), so a lookahead regression in
    any single TF's wiring would previously have gone undetected if only
    5m was exercised.
    """
    bar_ms = TF_BAR_MS[tf]
    det = SweepDetector()

    # Sweep (BUY) fires early inside bar 1 (origin bar T).
    sweep = _feed_sweep(det, ts_ms_start=2000, direction="BUY", prices=[84000, 84010, 84020, 84030])
    assert sweep is not None, "synthetic trades must form a detected sweep"

    # Bar closes T (bar 1) .. T+2 (bar 3): value must stay None (never resolved yet).
    closes = [84100.0, 84150.0, 84300.0]  # C_T, C_T+1, C_T+2
    for bar_index, close_price in zip([1, 2, 3], closes):
        now_s = _bar_close_ms(bar_index, bar_ms) / 1000.0
        det.on_bar_close_ft(tf, close_price, now_s)
        ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(bar_index, bar_ms))
        assert ind[f"sweep_follow_through_{tf}"] is None, (
            f"lookahead leak at bar {bar_index} (tf={tf}): sweep from T must not resolve before T+K"
        )

    # Bar close T+3 (bar 4): resolves. ref_close = C_T = close of bar 1 (origin bar).
    ref_close = closes[0]
    resolve_close = 84400.0
    now_s_resolve = _bar_close_ms(4, bar_ms) / 1000.0
    det.on_bar_close_ft(tf, resolve_close, now_s_resolve)
    ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(4, bar_ms))

    expected = 1.0 * (resolve_close - ref_close) / ref_close * 100.0
    assert ind[f"sweep_follow_through_{tf}"] == pytest.approx(expected, abs=1e-12)

    # And it must be exactly the hand-computed BUY formula: sign=+1.
    assert expected > 0  # continuation (close moved up) — sanity on test construction


def test_anti_lookahead_registered_after_would_be_resolution_bar_is_untouched():
    """A NEWLY enrolled candidate at bar close T can never resolve on that same call."""
    det = SweepDetector()
    # Enroll via bar close 1 with a sweep captured inside bar 1's window.
    _feed_sweep(det, ts_ms_start=2000, direction="BUY", prices=[84000, 84010, 84020, 84030])
    now_s = _bar_close_ms(1) / 1000.0
    det.on_bar_close_ft("5m", 84100.0, now_s)
    # Immediately after enrollment (same call), nothing has resolved (K=3 >= 1).
    ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(1))
    assert ind["sweep_follow_through_5m"] is None


# ---------------------------------------------------------------------------
# 2. Causality / determinism
# ---------------------------------------------------------------------------

def _run_stream(seed_prices: list[float]) -> list[float | None]:
    """Deterministic stream: sweep at bar 1, then bar closes 1..6, tracking published value."""
    det = SweepDetector()
    _feed_sweep(det, ts_ms_start=2000, direction="BUY", prices=[84000, 84010, 84020, 84030])
    published: list[float | None] = []
    for bar_index, close_price in zip(range(1, 7), seed_prices):
        now_s = _bar_close_ms(bar_index) / 1000.0
        det.on_bar_close_ft("5m", close_price, now_s)
        ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(bar_index))
        published.append(ind["sweep_follow_through_5m"])
    return published


def test_determinism_identical_streams_bit_identical():
    closes = [84100.0, 84150.0, 84300.0, 84400.0, 84420.0, 84500.0]
    run1 = _run_stream(closes)
    run2 = _run_stream(closes)
    assert run1 == run2
    # And every value is either exactly None or an exact float (bit-identical, not approx).
    for a, b in zip(run1, run2):
        assert a == b


# ---------------------------------------------------------------------------
# 3. Sign convention
# ---------------------------------------------------------------------------

def _resolve_single(direction: str, ref_close: float, resolve_close: float) -> float | None:
    det = SweepDetector()
    prices = [84000, 84010, 84020, 84030] if direction == "BUY" else [84030, 84020, 84010, 84000]
    _feed_sweep(det, ts_ms_start=2000, direction=direction, prices=prices)
    for bar_index, close_price in enumerate(
        [ref_close, ref_close, ref_close, resolve_close], start=1
    ):
        now_s = _bar_close_ms(bar_index) / 1000.0
        det.on_bar_close_ft("5m", close_price, now_s)
    ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(4))
    return ind["sweep_follow_through_5m"]


def test_sign_sell_sweep_falling_closes_is_positive():
    # SELL sweep + price continues falling -> follow-through in sweep's direction -> positive.
    value = _resolve_single("SELL", ref_close=84000.0, resolve_close=83900.0)
    assert value is not None and value > 0


def test_sign_buy_sweep_falling_closes_is_negative():
    # BUY sweep + price falls (fades/reverses) -> negative.
    value = _resolve_single("BUY", ref_close=84000.0, resolve_close=83900.0)
    assert value is not None and value < 0


def test_sign_buy_sweep_rising_closes_is_positive():
    value = _resolve_single("BUY", ref_close=84000.0, resolve_close=84100.0)
    assert value is not None and value > 0


# ---------------------------------------------------------------------------
# Normalization: regime-independent (% of price)
# ---------------------------------------------------------------------------

def test_normalization_regime_independent():
    """Same percent move at $30k vs $110k must yield the identical published value."""
    pct_move = 0.5  # 0.5%

    def run(base_price: float) -> float | None:
        det = SweepDetector()
        prices = [base_price, base_price + 10, base_price + 20, base_price + 30]
        _feed_sweep(det, ts_ms_start=2000, direction="BUY", prices=prices)
        ref_close = base_price + 100
        resolve_close = ref_close * (1 + pct_move / 100.0)
        for bar_index, close_price in enumerate(
            [ref_close, ref_close, ref_close, resolve_close], start=1
        ):
            now_s = _bar_close_ms(bar_index) / 1000.0
            det.on_bar_close_ft("5m", close_price, now_s)
        ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(4))
        return ind["sweep_follow_through_5m"]

    value_30k = run(30_000.0)
    value_110k = run(110_000.0)
    assert value_30k == pytest.approx(pct_move, abs=1e-9)
    assert value_110k == pytest.approx(pct_move, abs=1e-9)
    assert value_30k == pytest.approx(value_110k, abs=1e-9)


# ---------------------------------------------------------------------------
# 4. Best-score wins within one origin bar
# ---------------------------------------------------------------------------

def test_best_score_wins_within_one_origin_bar():
    det = SweepDetector()

    # Weak BUY sweep (small volume/levels/range -> low score) inside bar 1's window.
    weak = _feed_sweep(det, ts_ms_start=2000, direction="BUY", prices=[84000, 84001, 84002], qty_each=0.02)
    assert weak is not None

    # Strong SELL sweep >= 1000ms later (debounce) still inside bar 1, higher score
    # (bigger volume + bigger price range).
    strong = _feed_sweep(
        det, ts_ms_start=3200, direction="SELL",
        prices=[84200, 84100, 84000, 83900], qty_each=0.5,
    )
    assert strong is not None
    assert strong["score"] > weak["score"]

    # Enroll at bar 1 close.
    now_s = _bar_close_ms(1) / 1000.0
    det.on_bar_close_ft("5m", 84150.0, now_s)

    # The pending entry must carry the SELL direction (higher-score winner).
    pending = det._ft_pending["5m"]
    assert len(pending) == 1
    assert pending[0]["direction"] == "SELL"


# ---------------------------------------------------------------------------
# 5. Overlapping windows resolve independently, FIFO
# ---------------------------------------------------------------------------

def test_overlapping_windows_resolve_independently_fifo():
    det = SweepDetector()

    # Sweep A (BUY) enrolls at bar 1 close.
    _feed_sweep(det, ts_ms_start=2000, direction="BUY", prices=[84000, 84010, 84020, 84030])
    det.on_bar_close_ft("5m", 84100.0, _bar_close_ms(1) / 1000.0)  # enroll A: ref=84100, remaining=3

    # Sweep B (SELL) forms inside bar 2's window (>=1000ms after A's trades, debounce) and
    # enrolls at bar 2 close — while A is still pending (remaining=2 after this close).
    _feed_sweep(det, ts_ms_start=_bar_close_ms(1) + 100, direction="SELL",
                prices=[84200, 84100, 84000, 83900])
    det.on_bar_close_ft("5m", 84120.0, _bar_close_ms(2) / 1000.0)  # A remaining 3->2; enroll B: ref=84120, remaining=3

    # A resolves at bar 4 close (enrolled at bar1, K=3 -> resolves at bar1+3=bar4).
    det.on_bar_close_ft("5m", 84500.0, _bar_close_ms(3) / 1000.0)  # A remaining 2->1
    ind3 = det.get_all_indicators(now_ts_ms=_bar_close_ms(3))
    assert ind3["sweep_follow_through_5m"] is None  # nothing resolved yet

    det.on_bar_close_ft("5m", 84600.0, _bar_close_ms(4) / 1000.0)  # A remaining 1->0: resolves
    ind4 = det.get_all_indicators(now_ts_ms=_bar_close_ms(4))
    expected_a = 1.0 * (84600.0 - 84100.0) / 84100.0 * 100.0  # BUY: sign +1, ref=84100 (bar1 close)
    assert ind4["sweep_follow_through_5m"] == pytest.approx(expected_a, abs=1e-12)

    # B resolves independently at bar2+3=bar5, overwriting the published value.
    det.on_bar_close_ft("5m", 84300.0, _bar_close_ms(5) / 1000.0)  # B remaining 0: resolves
    ind5 = det.get_all_indicators(now_ts_ms=_bar_close_ms(5))
    expected_b = -1.0 * (84300.0 - 84120.0) / 84120.0 * 100.0  # SELL: sign -1, ref=84120 (bar2 close)
    assert ind5["sweep_follow_through_5m"] == pytest.approx(expected_b, abs=1e-12)
    assert ind5["sweep_follow_through_5m"] != ind4["sweep_follow_through_5m"]


# ---------------------------------------------------------------------------
# 6. Wall-clock guard
# ---------------------------------------------------------------------------

def test_on_bar_close_ft_raises_on_missing_sim_time():
    det = SweepDetector()
    with pytest.raises(MissingSimTimeError):
        det.on_bar_close_ft("5m", 84000.0, None)


# ---------------------------------------------------------------------------
# 7. Availability classification
# ---------------------------------------------------------------------------

def test_availability_classification():
    from backend_nautilus.backtest.indicator_availability import is_trade_only

    # Vectorized/Cribado: trade-only (blocked, same profile as sweep_detected).
    assert is_trade_only("orderflow", "sweep_follow_through_5m") is True
    assert is_trade_only("orderflow", "sweep_follow_through_15m") is True
    assert is_trade_only("orderflow", "sweep_follow_through_1h") is True


def test_availability_trade_aware_unlocked():
    from backend_nautilus.backtest.indicator_availability import (
        _ORDERFLOW_TRADE_AWARE_UNLOCKED,
    )

    assert any(k.startswith("sweep_follow_through_") or k == "sweep_follow_through_"
               for k in _ORDERFLOW_TRADE_AWARE_UNLOCKED)


# ---------------------------------------------------------------------------
# None contract
# ---------------------------------------------------------------------------

def test_none_until_first_resolution():
    det = SweepDetector()
    for tf in SWEEP_FT_TFS:
        ind = det.get_all_indicators(now_ts_ms=1)
        assert ind[f"sweep_follow_through_{tf}"] is None


def test_none_with_insufficient_bars_no_sweep_ever_registered():
    det = SweepDetector()
    # No sweep fed at all — closing bars must never produce a resolution.
    for bar_index in range(1, SWEEP_FT_K + 3):
        det.on_bar_close_ft("5m", 84000.0 + bar_index, _bar_close_ms(bar_index) / 1000.0)
    ind = det.get_all_indicators(now_ts_ms=_bar_close_ms(SWEEP_FT_K + 2))
    assert ind["sweep_follow_through_5m"] is None
