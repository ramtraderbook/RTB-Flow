"""Tests for BacktestMetrics.execution_haircut (WU1, fix/fill-fidelity-prompt6).

C1/H4/H5/M1/M5 fidelity fix: native (nautilus_trade_fill) mode ignores
--slippage-pct entirely (the SimulatedExchange matches fills natively, not via
a fixed-slippage model), which made the slippage_5x robustness stress a NO-OP
for native runs. execution_haircut is a pure, metrics-layer post-hoc cost model
that estimates what a slippage_pct-per-side execution cost would have been, for
fitness/ranking purposes only — it never touches fills/the ledger.
"""

from __future__ import annotations

import sys

import pytest

from backend_nautilus.backtest.metrics import BacktestMetrics


def test_single_closed_trade_known_cost() -> None:
    # entry_price=100, quantity=2 -> position_size_usdt=200 (entry notional).
    # exit_price=110 -> exit notional = quantity * exit_price = 220.
    # slippage_pct=1.0 (1%/side) -> cost = (200 + 220) * 0.01 = 4.2
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 200.0,
            "pnl_net": 18.0,
            "status": "CLOSED",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert round(result["cost_usdt"], 6) == 4.2
    assert result["per_side_pct"] == 1.0
    assert result["roundtrip_bps"] == 200.0
    assert result["model"] == "post_hoc_notional_bps"
    assert result["applies_to"] == "fitness_ranking"
    assert result["anomalous_rows"] == 0


def test_partial_tp1_split_costs_each_leg_once() -> None:
    # TP1 leg: entry 100, exit 105, qty 1 (notional 100). Cost = (100+105)*0.01 = 2.05
    # Remainder leg (SL): entry 100, exit 95, qty 1 (notional 100). Cost = (100+95)*0.01 = 1.95
    # Total = 4.0 — each leg's OWN position_size_usdt costs it exactly once.
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 105.0,
            "position_size_usdt": 100.0,
            "pnl_net": 5.0,
            "status": "CLOSED",
            "is_partial": True,
            "exit_source": "nautilus_deferred_partial_before_full_close",
        },
        {
            "entry_price": 100.0,
            "exit_price": 95.0,
            "position_size_usdt": 100.0,
            "pnl_net": -5.0,
            "status": "CLOSED",
            "exit_source": "nautilus_position_closed",
        },
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert round(result["cost_usdt"], 6) == 4.0
    assert result["anomalous_rows"] == 0


def test_eod_synthetic_open_costs_entry_side_one_sided() -> None:
    # L3 (fill-fidelity R2): an EOD-open position already paid a real
    # entry-side execution cost. It never exited, so only the entry leg is
    # costed: entry_notional * slip_frac = 100.0 * 0.01 = 1.0 (no exit term).
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": None,
            "position_size_usdt": 100.0,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert round(result["cost_usdt"], 6) == 1.0
    assert result["anomalous_rows"] == 0


def test_eod_synthetic_open_missing_position_size_is_counted_anomalous() -> None:
    # An EOD row with no reliable position_size_usdt can't be costed —
    # fail-loud via anomalous_rows, same discipline as the closed-trade path.
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": None,
            "position_size_usdt": None,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert result["anomalous_rows"] == 1


def test_eod_synthetic_open_zero_entry_price_is_counted_anomalous() -> None:
    trades = [
        {
            "entry_price": 0.0,
            "exit_price": None,
            "position_size_usdt": 100.0,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert result["anomalous_rows"] == 1


def test_zero_trades_zero_cost() -> None:
    result = BacktestMetrics.execution_haircut([], slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert result["anomalous_rows"] == 0
    assert result["per_side_pct"] == 1.0
    assert result["roundtrip_bps"] == 200.0


def test_anomalous_closed_non_eod_row_counted_and_costs_zero() -> None:
    # A CLOSED, non-EOD row with pnl_net=None is a data anomaly (mirrors
    # reconcile_three_way's discipline): fail-loud via anomalous_rows, never a
    # silent drop, and contributes $0 (no reliable price/qty to cost).
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 100.0,
            "pnl_net": None,
            "status": "CLOSED",
            "exit_source": "nautilus_position_closed",
        },
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 100.0,
            "pnl_net": 10.0,
            "status": "CLOSED",
        },
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["anomalous_rows"] == 1
    # Only the second (valid) row costs: (100 + 110) * 0.01 = 2.1
    assert round(result["cost_usdt"], 6) == 2.1


def test_linearity_5x_slippage_is_5x_cost() -> None:
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 108.0,
            "position_size_usdt": 250.0,
            "pnl_net": 20.0,
            "status": "CLOSED",
        },
        {
            "entry_price": 200.0,
            "exit_price": 190.0,
            "position_size_usdt": 400.0,
            "pnl_net": -20.0,
            "status": "CLOSED",
        },
        # L3: include an EOD-open row in the linearity check — its one-sided
        # entry cost must ALSO scale linearly with slippage_pct.
        {
            "entry_price": 150.0,
            "exit_price": None,
            "position_size_usdt": 300.0,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        },
    ]
    base = BacktestMetrics.execution_haircut(trades, slippage_pct=0.03, initial_capital=1000.0)
    stressed = BacktestMetrics.execution_haircut(trades, slippage_pct=5 * 0.03, initial_capital=1000.0)

    assert round(stressed["cost_usdt"], 9) == round(5 * base["cost_usdt"], 9)
    assert stressed["roundtrip_bps"] == 5 * base["roundtrip_bps"]


def test_zero_entry_price_row_degrades_to_zero_cost_and_is_counted_anomalous() -> None:
    # judgment-day round 1, FIX 5: a pnl-bearing, non-EOD row with
    # entry_price == 0 previously contributed $0 silently WITHOUT being
    # counted in anomalous_rows -- under-costing execution risk without
    # surfacing it. It must now be counted (fail-loud, same discipline as
    # the pnl-None branch).
    trades = [
        {
            "entry_price": 0.0,
            "exit_price": 100.0,
            "position_size_usdt": 0.0,
            "pnl_net": 0.0,
            "status": "CLOSED",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert result["anomalous_rows"] == 1


def test_explicit_zero_position_size_with_nonzero_entry_price_is_counted_anomalous() -> None:
    # judgment-day round 2 polish: an EXPLICIT position_size_usdt == 0.0 (NOT
    # None) on a pnl-bearing, non-EOD row with a nonzero entry_price used to
    # silently contribute $0 to the haircut WITHOUT being counted in
    # anomalous_rows -- the round-1 fix only caught None and entry_price==0,
    # not this residual explicit-0.0-with-real-entry-price case. Must now be
    # fail-loud, same discipline as the other anomaly branches.
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 0.0,
            "pnl_net": 5.0,
            "status": "CLOSED",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert result["anomalous_rows"] == 1


def test_tiny_nonzero_position_size_is_not_falsely_counted_anomalous() -> None:
    # Confirm the explicit-0.0 check can't false-count a legitimately
    # tiny-but-nonzero position -- only exactly 0.0 (or None) is anomalous.
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 0.01,
            "pnl_net": 0.001,
            "status": "CLOSED",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["anomalous_rows"] == 0
    assert result["cost_usdt"] > 0.0


def test_per_trade_sum_equals_execution_haircut_cost_exactly() -> None:
    """WU1 (fix/fill-fidelity-r4): execution_haircut_per_trade is a PURE
    per-row refactor of execution_haircut's inner loop -- summing its
    cost_usdt across rows must equal execution_haircut's cost_usdt EXACTLY
    (not merely rounded), and anomalous_rows must match too, over a fixture
    that mixes closed, EOD-synthetic, LIQ-synthetic and anomalous rows."""
    trades = [
        # closed, scored -> roundtrip
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 200.0,
            "pnl_net": 18.0,
            "status": "CLOSED",
        },
        # EOD-synthetic -> entry_only
        {
            "entry_price": 150.0,
            "exit_price": None,
            "position_size_usdt": 300.0,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        },
        # LIQ-synthetic -> entry_only
        {
            "entry_price": 200.0,
            "exit_price": 180.0,
            "position_size_usdt": 400.0,
            "pnl_net": -40.0,
            "status": "CLOSED",
            "exit_source": "native_liquidation_synthetic",
        },
        # anomalous: closed, non-EOD, pnl None
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 100.0,
            "pnl_net": None,
            "status": "CLOSED",
            "exit_source": "nautilus_position_closed",
        },
        # anomalous: EOD-synthetic missing position_size_usdt
        {
            "entry_price": 100.0,
            "exit_price": None,
            "position_size_usdt": None,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        },
    ]
    slippage_pct = 0.75

    per_trade = BacktestMetrics.execution_haircut_per_trade(trades, slippage_pct)
    aggregate = BacktestMetrics.execution_haircut(trades, slippage_pct, initial_capital=1000.0)

    assert len(per_trade) == len(trades)
    assert sum(r["cost_usdt"] for r in per_trade) == aggregate["cost_usdt"]
    assert sum(1 for r in per_trade if r["anomalous"]) == aggregate["anomalous_rows"]
    assert aggregate["anomalous_rows"] == 2


def test_per_trade_sidedness_liq_and_eod_are_entry_only_closed_is_roundtrip() -> None:
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 200.0,
            "pnl_net": 18.0,
            "status": "CLOSED",
        },
        {
            "entry_price": 150.0,
            "exit_price": None,
            "position_size_usdt": 300.0,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        },
        {
            "entry_price": 200.0,
            "exit_price": 180.0,
            "position_size_usdt": 400.0,
            "pnl_net": -40.0,
            "status": "CLOSED",
            "exit_source": "native_liquidation_synthetic",
        },
    ]
    slip_frac = 0.5 / 100.0

    per_trade = BacktestMetrics.execution_haircut_per_trade(trades, slippage_pct=0.5)

    assert per_trade[0]["sided"] == "roundtrip"
    quantity0 = 200.0 / 100.0
    exit_notional0 = quantity0 * 110.0
    assert per_trade[0]["cost_usdt"] == (200.0 + exit_notional0) * slip_frac
    assert per_trade[0]["anomalous"] is False

    assert per_trade[1]["sided"] == "entry_only"
    assert per_trade[1]["cost_usdt"] == 300.0 * slip_frac
    assert per_trade[1]["anomalous"] is False

    assert per_trade[2]["sided"] == "entry_only"
    assert per_trade[2]["cost_usdt"] == 400.0 * slip_frac
    assert per_trade[2]["anomalous"] is False


def test_per_trade_anomalous_row_is_zero_cost_and_sided_none() -> None:
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 100.0,
            "pnl_net": None,
            "status": "CLOSED",
            "exit_source": "nautilus_position_closed",
        }
    ]
    per_trade = BacktestMetrics.execution_haircut_per_trade(trades, slippage_pct=1.0)

    assert per_trade[0] == {"cost_usdt": 0.0, "anomalous": True, "sided": "none"}


def test_missing_position_size_usdt_row_is_counted_anomalous() -> None:
    # Same class of under-costing: position_size_usdt missing/None on a
    # pnl-bearing, non-EOD row.
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": None,
            "pnl_net": 5.0,
            "status": "CLOSED",
        }
    ]
    result = BacktestMetrics.execution_haircut(trades, slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert result["anomalous_rows"] == 1


@pytest.mark.skipif(
    sys.version_info < (3, 12),
    reason=(
        "The sanity check below (sum_builtin != left_to_right) relies on "
        "CPython 3.12+ Neumaier compensated summation in the sum() builtin. "
        "On <3.12, sum() uses naive left-to-right += (same as the manual "
        "loop), so the two accumulation strategies do not provably diverge "
        "and this fixture becomes a no-op / can fail loud on an older "
        "interpreter. The project floor is 3.11; this only skips the "
        "version-sensitive sanity assertion, not real coverage."
    ),
)
def test_execution_haircut_cost_uses_left_to_right_accumulation_not_sum() -> None:
    """fill-fidelity R4 fix (JD Judge A, CRITICAL): `execution_haircut`'s
    `cost_usdt` MUST reproduce the pre-R4 accumulator semantics -- a plain
    left-to-right `total = 0.0; for r in rows: total += r["cost_usdt"]` loop
    -- NOT Python's built-in `sum()`. Since Python 3.12, `sum()` uses Neumaier
    compensated summation, which differs from naive left-to-right `+=` by
    ~1 ULP whenever the running total swings between very large and very
    small magnitudes (exactly the shape below: alternating ~1e16 and ~0.1
    notionals). This fixture is chosen so the two accumulation strategies
    provably diverge -- if `execution_haircut` ever regresses back to
    `sum()`, this test catches it via a real numeric mismatch, not just a
    same-vs-same round-trip check (see
    test_per_trade_sum_equals_execution_haircut_cost_exactly, which is blind
    to this because it compares new-vs-new)."""
    # slippage_pct=100.0 -> slip_frac=1.0, entry_price == exit_price == 1.0
    # -> quantity = position_size_usdt, exit_notional == entry_notional ->
    # cost_usdt == 2 * position_size_usdt exactly (no extra rounding noise
    # from the entry/exit ratio math), so the sizes below map 1:1 onto the
    # known sum()-vs-+= divergence.
    sizes = [0.05, 0.1, 0.15, 5e15, 0.5, -5e15, 0.05, 0.1]
    trades = [
        {
            "entry_price": 1.0,
            "exit_price": 1.0,
            "position_size_usdt": size,
            "pnl_net": 1.0,
            "status": "CLOSED",
        }
        for size in sizes
    ]

    per_trade = BacktestMetrics.execution_haircut_per_trade(trades, slippage_pct=100.0)
    costs = [r["cost_usdt"] for r in per_trade]

    sum_builtin = sum(costs)
    left_to_right = 0.0
    for c in costs:
        left_to_right += c

    # Sanity: the fixture must actually provoke a real divergence between the
    # two accumulation strategies, else this test would be a no-op.
    assert sum_builtin != left_to_right

    result = BacktestMetrics.execution_haircut(trades, slippage_pct=100.0, initial_capital=1000.0)

    assert result["cost_usdt"] == left_to_right
    assert result["cost_usdt"] != sum_builtin


def test_execution_haircut_cost_usdt_is_float_zero_on_empty_trades() -> None:
    """The left-to-right accumulator must start at float 0.0, not int 0 --
    `execution_haircut([], ...)["cost_usdt"]` must be a float, matching the
    pre-R4 `cost_usdt = 0.0` accumulator init (an int 0 would silently pass
    `== 0.0` equality checks but fail `type(...) is float` / JSON-schema-style
    consumers expecting a float)."""
    result = BacktestMetrics.execution_haircut([], slippage_pct=1.0, initial_capital=1000.0)

    assert result["cost_usdt"] == 0.0
    assert type(result["cost_usdt"]) is float
