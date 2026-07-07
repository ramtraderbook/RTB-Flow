"""RED->GREEN: VPIN percentile bounded rolling window (finding #2).

BUG: `_vpin_history` was an unbounded expanding list, so vpin_percentile ranked
against the WHOLE history. Two nodes with different elapsed bucket counts (a long
backtest vs a fresh live node) mapped the SAME vpin_value to different
percentiles/toxicity -> soft backtest<->live divergence in a shipped strategy
(vpin_toxicity_gate_scalp_long.yaml). It also grew memory without bound.

FIX: back `_vpin_history` with deque(maxlen=VPIN_PERCENTILE_WINDOW=500). Once the
window fills, a long-history node and a fresh node converge on identical
vpin_value -> identical vpin_percentile.
"""
from __future__ import annotations

from backend_nautilus.indicators.orderflow.aggtrade_extras import (
    VPIN_BUCKET_VOLUME,
    VPIN_PERCENTILE_WINDOW,
    AggTradeOrderFlowExtrasCalculator,
)


def _add_bucket(calc: AggTradeOrderFlowExtrasCalculator, *, buy: float) -> None:
    """Close exactly one VPIN bucket with buy/sell split summing to bucket vol."""
    sell = VPIN_BUCKET_VOLUME - buy
    if buy:
        calc.add_trade({"price": 84_000.0, "quantity": buy, "is_buyer_maker": False})
    if sell:
        calc.add_trade({"price": 84_000.0, "quantity": sell, "is_buyer_maker": True})


def _tail_buy(i: int) -> float:
    # Deterministic varied imbalance so percentile ranking is non-trivial.
    return 25.0 + (i % 20)  # buy in [25, 44] -> imbalance in [0, 0.76]


def test_bounded_window_converges_across_elapsed_bucket_counts() -> None:
    tail_len = VPIN_PERCENTILE_WINDOW + 50  # 550 > window so warmup fully evicted

    calc_a = AggTradeOrderFlowExtrasCalculator()
    calc_b = AggTradeOrderFlowExtrasCalculator()

    # calc A: short warmup (150 buckets), constant strong imbalance.
    for _ in range(150):
        _add_bucket(calc_a, buy=VPIN_BUCKET_VOLUME)  # imbalance 1.0
    # calc B: long warmup (2000 buckets), same constant imbalance.
    for _ in range(2000):
        _add_bucket(calc_b, buy=VPIN_BUCKET_VOLUME)

    # Both fed the IDENTICAL tail sequence.
    for i in range(tail_len):
        _add_bucket(calc_a, buy=_tail_buy(i))
        _add_bucket(calc_b, buy=_tail_buy(i))

    snap_a = calc_a.get_vpin_snapshot()
    snap_b = calc_b.get_vpin_snapshot()

    assert snap_a["vpin_value"] == snap_b["vpin_value"]
    assert snap_a["vpin_percentile"] == snap_b["vpin_percentile"]
    assert snap_a["vpin_percentile"] is not None

    # Bounded memory.
    assert len(calc_a._vpin_history) <= VPIN_PERCENTILE_WINDOW
    assert len(calc_b._vpin_history) <= VPIN_PERCENTILE_WINDOW
