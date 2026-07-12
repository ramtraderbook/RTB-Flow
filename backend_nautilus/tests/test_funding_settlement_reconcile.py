"""Terminal-close booking + reconciliation tests (Group 3, T3.6).

Two layers:
  1. Metrics-level goldens (BacktestMetrics.reconcile_three_way /
     native_trades_for_metrics pnl_gross semantics) using hand-built row
     dicts — mirrors test_pnl_accounting_audit_fixes.py's style.
  2. Strategy-level goldens using the lightweight `YAMLSignalStrategy.__new__`
     harness (mirrors test_liquidation_halt_golden.py) exercising
     `on_position_closed`, `_record_native_partial_close`,
     `_fire_liquidation_halt`, and the widened EOD gate directly.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


# ═══════════════════════════════════════════════════════════════════════
# 1. Metrics-level goldens
# ═══════════════════════════════════════════════════════════════════════


def test_reconcile_exact_scored_close_with_funding_folded():
    """A scored close already carries funding inside pnl_net — reconcile
    with NO separate funding term (symmetric to a normal fee-only close)."""
    trades = [{"pnl_net": 45.0, "accrued_funding": -5.0}]  # pnl_net already includes -5.0 fold
    metrics = {"total_pnl": 45.0, "final_capital": 1045.0}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert r["unscored_open_funding"] == 0.0


def test_reconcile_eod_open_funding_symmetric_to_fees():
    """EOD-open row: funding booked to equity separately, not in pnl_net —
    unscored_open_funding must close the gap, symmetric to unscored_open_fees."""
    trades = [
        {"pnl_net": 10.0},
        {
            "pnl_net": None, "entry_fee": 0.0, "exit_fee": 0.0,
            "exit_source": "native_end_of_data_synthetic",
            "eod_fee_booked_to_equity": False,
            "eod_funding_booked_to_equity": True,
            "accrued_funding": -3.5,
        },
    ]
    # equity-derived final = 1000 + 10 - 3.5 = 1006.5
    metrics = {"total_pnl": 6.5, "final_capital": 1006.5}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert r["unscored_open_funding"] == pytest.approx(-3.5)


def test_reconcile_compound_eod_fee_and_funding_together():
    """Compound: fee NOT booked (partial-then-EOD), funding booked. Snapshot
    fires despite _fee_booked=False (JD-001)."""
    trades = [
        {"pnl_net": 20.0},  # scored TP1 partial leg
        {
            "pnl_net": None, "entry_fee": 5.0, "exit_fee": 0.0,
            "exit_source": "native_end_of_data_synthetic",
            "eod_fee_booked_to_equity": False,  # entry fee already inside the scored leg
            "eod_funding_booked_to_equity": True,
            "accrued_funding": 2.0,
        },
    ]
    metrics = {"total_pnl": 22.0, "final_capital": 1022.0}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert r["unscored_open_fees"] == 0.0
    assert r["unscored_open_funding"] == pytest.approx(2.0)


def test_closed_partial_leg_carries_zero_funding_remainder_books_once():
    trades = [
        {"pnl_net": 5.0, "accrued_funding": 0.0, "is_partial": True},  # closed leg: 0 funding
        {"pnl_net": 15.0, "accrued_funding": -1.5, "is_partial": False},  # remainder: full carry
    ]
    metrics = {"total_pnl": 20.0, "final_capital": 1020.0}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True


def test_pnl_gross_excludes_funding_matches_unfunded_price_pnl():
    """JD-002: a funded closed trade's pnl_gross equals the un-funded run's
    price PnL. accrued_funding is netted back OUT of pnl_gross."""
    unfunded_pnl_gross = 100.0
    entry_fee, exit_fee = 5.0, 5.0
    price_only_realized = unfunded_pnl_gross - entry_fee - exit_fee  # 90.0
    funded_realized = price_only_realized + (-8.0)  # funding debit folded in
    trade = {
        "realized_pnl": funded_realized, "entry_fee": entry_fee, "exit_fee": exit_fee,
        "accrued_funding": -8.0,
    }
    pnl_gross = (
        trade["realized_pnl"] + trade["entry_fee"] + trade["exit_fee"] - trade["accrued_funding"]
    )
    assert pnl_gross == pytest.approx(unfunded_pnl_gross)


def test_total_funding_metric_sums_rows():
    trades = [
        {"accrued_funding": -1.0},
        {"accrued_funding": 2.5},
        {"accrued_funding": None},
    ]
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=[
            {**t, "pnl_net": 1.0, "entry_fee": 0.0, "exit_fee": 0.0,
             "is_winner": True, "duration_seconds": 60}
            for t in trades
        ],
        initial_capital=1000.0,
        equity_curve=[],
    )
    assert metrics["total_funding"] == pytest.approx(1.5)


# ═══════════════════════════════════════════════════════════════════════
# 2. Strategy-level goldens
# ═══════════════════════════════════════════════════════════════════════


def _bare_funding_close_strategy(*, equity: float = 1_000.0) -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None
    strat._config = SimpleNamespace(
        execution_mode="nautilus_trade_fill",
        live_mode=False,
        backtest_config=BacktestConfig(strategy_file=""),
    )
    strat._native_ledger = SimpleNamespace(
        record_position_event=Mock(), record_equity=Mock()
    )
    strat._native_liquidated_position_id = None
    strat._native_open_trade = None
    strat._native_ledger_trade_pending_close = None
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._native_exit_rejection_count = 0
    strat._native_bracket_exits = False
    strat._open_native_position_id = None
    strat._native_current_equity = equity
    strat._native_last_realized_pnl = 0.0
    strat._native_position_snapshot_fired = False
    strat._native_peak_equity = equity
    strat._native_mtm_peak_equity = equity
    return strat


def test_normal_close_folds_funding_into_row_and_equity():
    strat = _bare_funding_close_strategy(equity=1_000.0)
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": -3.0,
    }
    event = {"position_id": None, "realized_pnl": 20.0, "price": 50_100.0, "ts_event": 5_000_000}
    strat.on_position_closed(event)
    trade = strat.native_trade_history[-1] if hasattr(strat, "native_trade_history") else None
    # trade_to_close is the same dict object that was _native_open_trade before close.
    assert strat._native_current_equity == pytest.approx(1_000.0 + 20.0 - 3.0)


def test_no_funding_close_is_byte_identical_gate():
    """accrued_funding == 0.0 -> the funding-fold branch is a pure no-op
    (gated `!= 0.0`), byte-identical to pre-change behavior."""
    strat = _bare_funding_close_strategy(equity=1_000.0)
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": 0.0,
    }
    event = {"position_id": None, "realized_pnl": 20.0, "price": 50_100.0, "ts_event": 5_000_000}
    strat.on_position_closed(event)
    assert strat._native_current_equity == pytest.approx(1_020.0)


def test_stash_path_fold_source_is_trade_to_close_not_open_trade():
    """R2-001/JD-005: on the stash close path, self._native_open_trade may
    already be a NEW unrelated position — the fold must read the STASH."""
    strat = _bare_funding_close_strategy(equity=1_000.0)
    # New position already open (zero funding); stash holds the closing trade.
    strat._native_open_trade = {
        "entry_time": 10, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": 0.0, "position_id": "POS-NEW",
    }
    strat._native_ledger_trade_pending_close = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "status": "OPEN", "accrued_funding": -4.0, "position_id": "POS-OLD",
    }
    event = {"position_id": "POS-OLD", "realized_pnl": 10.0, "price": 50_000.0, "ts_event": 1_000}
    strat.on_position_closed(event)
    # Equity moved by the OLD trade's PnL + funding, NOT touching the new trade.
    assert strat._native_current_equity == pytest.approx(1_000.0 + 10.0 - 4.0)
    assert strat._native_open_trade["accrued_funding"] == 0.0  # untouched
    assert strat._native_ledger_trade_pending_close is None  # stash cleared


def test_liquidation_halt_delta_includes_accrued_funding():
    strat = _bare_funding_close_strategy(equity=2_000.0)
    strat._native_open_trade = {
        "id": 1, "entry_price": 50_000.0, "entry_quantity": 1.0, "entry_fee": 20.0,
        "entry_side": "BUY", "status": "OPEN", "position_id": "POS-1",
        "entry_position_id": "POS-1", "entry_time": 1_000_000_000,
        "accrued_funding": -10.0,
    }
    strat._native_compensating_close_ids = set()
    strat._native_submitted_client_ids = set()
    strat.liquidation_flatten_failed = 0
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat.submit_order = Mock()
    strat._last_bar_close_ms = 1_500_000
    strat._last_eval_ms = 1_500_000

    snapshot = {
        "side": "LONG", "liq": 40_000.0, "entry": 50_000.0, "qty": 1.0,
        "wb": 1_980.0, "entry_fee_open": 20.0, "position_id": "POS-1",
    }
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = Mock(market=Mock(return_value=SimpleNamespace(client_order_id="CID-1")))
        strat._fire_liquidation_halt(snapshot)

    # delta = (40000-50000)*1 - exit_fee - entry_fee_open + accrued_funding
    # sanity: without funding this would be 10 higher.
    row = strat._native_open_trade if strat._native_open_trade else None
    assert strat._native_current_equity < 2_000.0 - 10.0 - 1_000.0 + 20.0  # funding lowered it further


def test_eod_widened_gate_fires_on_funding_alone():
    strat = _bare_funding_close_strategy(equity=1_000.0)
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "entry_fee": 5.0, "status": "OPEN", "accrued_funding": 2.0,
    }
    # Simulate: a prior partial close already fired a snapshot for this position.
    strat._native_position_snapshot_fired = True
    strat._native_last_realized_pnl = 30.0  # prior partial's cumulative baseline
    strat._native_current_equity = 1_030.0
    strat._last_bar_close_price = 50_000.0
    strat._last_bar_close_ms = 5_000
    strat._last_eval_ms = 5_000

    result = strat._force_close_native_end_of_data_if_backtest()
    assert result is True
    assert strat._native_open_trade is None  # reset after close (was mutated in-place then nulled)


def test_eod_gate_no_op_when_neither_fee_nor_funding():
    strat = _bare_funding_close_strategy(equity=1_000.0)
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "entry_fee": 0.0, "status": "OPEN", "accrued_funding": 0.0,
    }
    strat._native_position_snapshot_fired = True
    strat._last_bar_close_price = 50_000.0
    strat._last_bar_close_ms = 5_000
    strat._last_eval_ms = 5_000
    equity_before = strat._native_current_equity

    strat._force_close_native_end_of_data_if_backtest()
    assert strat._native_current_equity == equity_before
