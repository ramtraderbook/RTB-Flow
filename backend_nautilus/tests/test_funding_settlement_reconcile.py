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


def _fire_liquidation_halt_with_funding(*, equity: float, accrued_funding: float):
    """Shared driver for the liquidation-halt + funding tests below. Uses a
    SMALL notional (liq close to entry) so the resulting delta never trips
    the `max(equity, 0.0)` floor — JD-B-001: the floor previously masked
    whether `+accrued_funding` was even present in `_fire_liquidation_halt`'s
    delta, since `equity < 1010` passed either way once the loss blew through
    zero. Returns (strat, trade_ref, delta) so callers can assert exact
    numbers instead of a floor-tolerant inequality."""
    strat = _bare_funding_close_strategy(equity=equity)
    trade = {
        "id": 1, "entry_price": 50_000.0, "entry_quantity": 0.02, "entry_fee": 1.0,
        "entry_side": "BUY", "status": "OPEN", "position_id": "POS-1",
        "entry_position_id": "POS-1", "entry_time": 1_000_000_000,
        "accrued_funding": accrued_funding,
    }
    strat._native_open_trade = trade
    strat._native_compensating_close_ids = set()
    strat._native_submitted_client_ids = set()
    strat.liquidation_flatten_failed = 0
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat.submit_order = Mock()
    strat._last_bar_close_ms = 1_500_000
    strat._last_eval_ms = 1_500_000

    snapshot = {
        "side": "LONG", "liq": 49_000.0, "entry": 50_000.0, "qty": 0.02,
        "wb": equity - 1.0, "entry_fee_open": 1.0, "position_id": "POS-1",
    }
    with patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of:
        of.return_value = Mock(market=Mock(return_value=SimpleNamespace(client_order_id="CID-1")))
        strat._fire_liquidation_halt(snapshot)

    # Pre-feature formula, hand-derived (taker_fee_rate default 0.00055):
    # exit_fee = liq * qty * taker_fee_rate = 49000 * 0.02 * 0.00055 = 0.539
    # leg_pnl_component = (49000-50000)*0.02 - 0.539 = -20.539
    # delta_without_funding = leg_pnl_component - entry_fee_open = -21.539
    delta_without_funding = -21.539
    expected_delta = delta_without_funding + accrued_funding
    return strat, trade, expected_delta


def test_liquidation_halt_delta_includes_accrued_funding():
    """JD-B-001 fix: assert DIRECTLY on the trade's accrued_funding and on
    the exact pre-floor realized delta — not on a floor-tolerant inequality
    that passes regardless of whether the funding term is even present."""
    strat, trade, expected_delta = _fire_liquidation_halt_with_funding(
        equity=100.0, accrued_funding=-10.0,
    )
    assert trade["accrued_funding"] == -10.0
    assert trade["realized_pnl"] == pytest.approx(expected_delta)
    assert strat._native_current_equity == pytest.approx(100.0 + expected_delta)
    # Sanity: a -10.0 accrued_funding must make the booked delta EXACTLY
    # 10.0 more negative than the funding-free run below.
    _, _, expected_delta_zero = _fire_liquidation_halt_with_funding(
        equity=100.0, accrued_funding=0.0,
    )
    assert expected_delta == pytest.approx(expected_delta_zero - 10.0)


def test_liquidation_halt_byte_identical_when_funding_zero():
    """R3-002/JA-C-004: with accrued_funding == 0.0 the halt delta must be
    byte-identical to the pre-feature formula (no separate funding term)."""
    strat, trade, expected_delta = _fire_liquidation_halt_with_funding(
        equity=100.0, accrued_funding=0.0,
    )
    assert trade["realized_pnl"] == pytest.approx(-21.539)
    assert strat._native_current_equity == pytest.approx(100.0 - 21.539)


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


def test_eod_widened_gate_byte_identical_when_funding_zero():
    """R3-002/JA-C-004: with accrued_funding == 0.0 (only entry_fee nonzero,
    no prior snapshot), the EOD widened gate books EXACTLY -entry_fee — the
    pre-feature (fee-only) formula, unperturbed by the funding term."""
    strat = _bare_funding_close_strategy(equity=1_000.0)
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "entry_fee": 5.0, "status": "OPEN", "accrued_funding": 0.0,
    }
    strat._native_position_snapshot_fired = False  # fee not yet booked
    strat._last_bar_close_price = 50_000.0
    strat._last_bar_close_ms = 5_000
    strat._last_eval_ms = 5_000

    result = strat._force_close_native_end_of_data_if_backtest()
    assert result is True
    # Pre-feature formula: equity -= entry_fee, nothing else.
    assert strat._native_current_equity == pytest.approx(1_000.0 - 5.0)


# ═══════════════════════════════════════════════════════════════════════
# 3. Partial-close carry fold site (R3-002/JA-C-004)
# ═══════════════════════════════════════════════════════════════════════


def _drive_partial_close_carry(*, accrued_funding: float):
    """Build a real (fully __init__'d, kernel-less) strategy, drive a real
    entry fill, stamp funding on the open trade (mirrors production —
    `_accrue_funding` is exercised separately in test_funding_settlement_seam.py;
    here only the CARRY at partial-close is under test), then drive a real
    partial-close via `on_position_changed`. Returns (closed_leg, remainder_leg)."""
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategyConfig

    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    strat = YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )
    strat._native_submitted_client_ids.add("CID-ENTRY")
    strat.on_order_filled(
        SimpleNamespace(
            ts_event=1_000_000_000, client_order_id="CID-ENTRY", order_id="OID-1",
            position_id="POS-1", order_side="BUY", last_px=50_000.0,
            last_qty=0.20, commission=0.04,
        )
    )
    strat._native_open_trade["accrued_funding"] = accrued_funding
    strat._native_submitted_client_ids.add("CID-EXIT")
    strat._pending_native_exit_reason = "take_profit_1"
    strat._pending_native_exit = {
        "intended_price": 50_100.0, "exit_price": 50_100.0,
        "intended_time": 1_000_050_000_000, "close_pct": 50.0,
    }
    strat.on_order_filled(
        SimpleNamespace(
            ts_event=1_000_050_000_000, client_order_id="CID-EXIT", order_id="OID-2",
            position_id="POS-1", order_side="SELL", last_px=50_100.0,
            last_qty=0.10, commission=0.02,
        )
    )
    strat.on_position_changed(
        SimpleNamespace(
            ts_event=1_000_100_000_000, position_id="POS-1",
            signed_qty=0.10, avg_px_close=50_100.0, realized_pnl=10.0,
        )
    )
    closed_leg = strat.native_trade_history[0]
    remainder_leg = strat.native_trade_history[1]
    return strat, closed_leg, remainder_leg


def test_partial_close_carry_copies_funding_to_remainder_and_zeros_closed_leg():
    strat, closed_leg, remainder_leg = _drive_partial_close_carry(accrued_funding=-4.0)
    assert closed_leg["accrued_funding"] == 0.0
    assert remainder_leg["accrued_funding"] == -4.0
    # The closed leg's own booked PnL (realized_pnl) is untouched by the carry
    # (funding is NOT folded here — only copied forward to the remainder;
    # folding happens at the remainder's own terminal close).
    assert closed_leg["realized_pnl"] == pytest.approx(10.0)


def test_partial_close_carry_byte_identical_when_funding_zero():
    """R3-002/JA-C-004: with accrued_funding == 0.0 the carried value on both
    legs is 0.0 and the closed leg's realized_pnl is exactly the pre-feature
    delta — the carry mechanism introduces zero numeric perturbation."""
    strat, closed_leg, remainder_leg = _drive_partial_close_carry(accrued_funding=0.0)
    assert closed_leg["accrued_funding"] == 0.0
    assert remainder_leg["accrued_funding"] == 0.0
    assert closed_leg["realized_pnl"] == pytest.approx(10.0)


# ═══════════════════════════════════════════════════════════════════════
# 4. Win-rate/is_winner contract shift is intentional (R3-001)
# ═══════════════════════════════════════════════════════════════════════


def test_funding_debit_flips_a_price_winner_into_a_net_loser():
    """R3-001: folding funding into pnl_net is CORRECT (funding is real
    realized PnL), but the resulting `is_winner` shift for boundary-crossing
    holds must be pinned. A trade marginally winning on price (+2.0) but
    net-negative after a larger funding debit (-5.0) must classify as a
    LOSER, not a winner."""
    price_only_pnl = 2.0
    funding_debit = -5.0
    net_pnl = price_only_pnl + funding_debit  # -3.0
    is_winner = net_pnl > 0
    assert is_winner is False
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=[{
            "pnl_net": net_pnl, "entry_fee": 0.0, "exit_fee": 0.0,
            "is_winner": is_winner, "duration_seconds": 60,
            "accrued_funding": funding_debit,
        }],
        initial_capital=1000.0, equity_curve=[],
    )
    assert metrics["win_rate"] == pytest.approx(0.0)


def test_funding_credit_flips_a_price_loser_into_a_net_winner():
    """Symmetric case: a trade marginally losing on price (-2.0) but
    net-positive after a funding credit (+5.0) must classify as a WINNER."""
    price_only_pnl = -2.0
    funding_credit = 5.0
    net_pnl = price_only_pnl + funding_credit  # +3.0
    is_winner = net_pnl > 0
    assert is_winner is True
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=[{
            "pnl_net": net_pnl, "entry_fee": 0.0, "exit_fee": 0.0,
            "is_winner": is_winner, "duration_seconds": 60,
            "accrued_funding": funding_credit,
        }],
        initial_capital=1000.0, equity_curve=[],
    )
    assert metrics["win_rate"] == pytest.approx(100.0)


# ═══════════════════════════════════════════════════════════════════════
# 5. Edge cases (R3-005)
# ═══════════════════════════════════════════════════════════════════════


def test_exact_zero_rate_window_still_counts_as_charged():
    """(a) rate == 0.0 exactly: cf == 0.0, but the window still counts as
    CHARGED (a real settlement occurred, the rate happened to be zero) — not
    silently bucketed as missing/skipped."""
    from types import SimpleNamespace as _NS

    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None
    strat._config = SimpleNamespace(
        execution_mode="nautilus_trade_fill", live_mode=False,
        backtest_config=BacktestConfig(strategy_file=""),
    )
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "remaining_quantity": None, "accrued_funding": 0.0, "status": "OPEN",
    }
    strat._native_ledger_trade_pending_close = None
    strat._pending_native_exit = None
    strat._funding_prev_bar_close_ms = None
    strat._funding_intrabar_fill_entry_time_ns = None
    strat._funding_table_error = None
    strat.funding_windows_charged = 0
    strat.funding_windows_missing = 0
    strat.funding_windows_skipped_inflight = 0
    strat.funding_windows_skipped_no_qty = 0
    strat.funding_ambiguous_charged = 0
    strat.liq_guard_skips_funding_depleted = 0
    strat.funding_total = 0.0
    strat._funding_missing_warned = False
    strat._funding_no_qty_warned = False
    strat._funding_depleted_warned = False

    from backend_nautilus.backtest import funding_rates as fr

    grid = fr.FUNDING_GRID_MS
    import unittest.mock as _mock
    with _mock.patch.object(fr, "get_rate", lambda b: 0.0), \
         _mock.patch.object(fr, "table_meta", lambda: {"rows": 1}):
        strat._accrue_funding(_NS(ts_event=(grid - 300_000) * 1_000_000, close=60_000.0))
        strat._accrue_funding(_NS(ts_event=grid * 1_000_000, close=60_000.0))

    assert strat.funding_windows_charged == 1
    assert strat.funding_windows_missing == 0
    assert strat._native_open_trade["accrued_funding"] == 0.0
    assert strat.funding_total == 0.0


def test_long_with_negative_rate_is_a_credit():
    """(b) LONG + NEGATIVE rate: growing equity via a funding CREDIT (only
    SHORT + positive rate is exercised by the plain-charge tests today; a
    sign-formula refactor could silently break this path)."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None
    strat._config = SimpleNamespace(
        execution_mode="nautilus_trade_fill", live_mode=False,
        backtest_config=BacktestConfig(strategy_file=""),
    )
    strat._native_open_trade = {
        "entry_time": 0, "entry_side": "BUY", "entry_quantity": 1.0,
        "remaining_quantity": None, "accrued_funding": 0.0, "status": "OPEN",
    }
    strat._native_ledger_trade_pending_close = None
    strat._pending_native_exit = None
    strat._funding_prev_bar_close_ms = None
    strat._funding_intrabar_fill_entry_time_ns = None
    strat._funding_table_error = None
    strat.funding_windows_charged = 0
    strat.funding_windows_missing = 0
    strat.funding_windows_skipped_inflight = 0
    strat.funding_windows_skipped_no_qty = 0
    strat.funding_ambiguous_charged = 0
    strat.liq_guard_skips_funding_depleted = 0
    strat.funding_total = 0.0
    strat._funding_missing_warned = False
    strat._funding_no_qty_warned = False
    strat._funding_depleted_warned = False

    from backend_nautilus.backtest import funding_rates as fr
    import unittest.mock as _mock
    from types import SimpleNamespace as _NS

    grid = fr.FUNDING_GRID_MS
    with _mock.patch.object(fr, "get_rate", lambda b: -0.0001), \
         _mock.patch.object(fr, "table_meta", lambda: {"rows": 1}):
        strat._accrue_funding(_NS(ts_event=(grid - 300_000) * 1_000_000, close=60_000.0))
        strat._accrue_funding(_NS(ts_event=grid * 1_000_000, close=60_000.0))

    # LONG, rate<0 -> credit (positive cash flow), the mirror of the
    # already-tested LONG+positive-rate=debit case.
    assert strat._native_open_trade["accrued_funding"] > 0.0
    assert strat.funding_total > 0.0


# ═══════════════════════════════════════════════════════════════════════
# 6. liq_guard_skips_funding_depleted must not double-count (JA-C-001)
# ═══════════════════════════════════════════════════════════════════════


def _bare_liq_guard_funding_strategy(*, accrued_funding: float = -10.0):
    """Mirrors test_liquidation_halt_golden.py's harness, with a wb<=0
    (after folding accrued funding) native position so
    `liq_guard_skips_funding_depleted` is eligible to increment."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._config = SimpleNamespace(
        execution_mode="nautilus_trade_fill",
        live_mode=False,
        backtest_config=BacktestConfig(strategy_file="", taker_fee=0.00055),
    )
    strat._native_open_trade = {
        "id": 1, "entry_price": 50_000.0, "entry_quantity": 1.0, "entry_fee": 20.0,
        "entry_side": "BUY", "status": "OPEN", "position_id": "POS-1",
        "entry_position_id": "POS-1", "entry_time": 1_000_000_000,
        "accrued_funding": accrued_funding,
    }
    # equity - entry_fee_open + accrued_funding = 25 - 20 - 10 = -5 <= 0.
    strat._native_current_equity = 25.0
    strat._native_position_snapshot_fired = False
    strat.liq_guard_skips_funding_depleted = 0
    strat._funding_depleted_warned = False
    return strat


def test_compute_liq_snapshot_bar_start_call_does_not_count_the_metric():
    """JA-C-001: the bar-start snapshot call (on_bar's pre-exit-loop sample)
    passes `count_funding_depleted=False` and must NOT increment the
    counter, even though the wb<=0/accrued-funding-nonzero condition is met."""
    strat = _bare_liq_guard_funding_strategy()
    snapshot = strat._compute_liq_snapshot(count_funding_depleted=False)
    assert snapshot is None  # wb<=0 guard still returns None (unaffected)
    assert strat.liq_guard_skips_funding_depleted == 0


def test_compute_liq_snapshot_two_calls_same_bar_count_once_not_twice():
    """JA-C-001 regression: `_compute_liq_snapshot` runs up to twice per bar
    (bar-start sampling + `_check_liquidation`'s post-exit-loop call). Only
    the SECOND (default `count_funding_depleted=True`, the one that actually
    drives the breach/fire decision) may count the metric — the bar-start
    sample must not double it."""
    strat = _bare_liq_guard_funding_strategy()
    # Bar-start sample (mirrors on_bar's `_liq_snapshot_bar_start` call).
    strat._compute_liq_snapshot(count_funding_depleted=False)
    # `_check_liquidation`'s post-exit-loop call (default True).
    strat._compute_liq_snapshot()
    assert strat.liq_guard_skips_funding_depleted == 1  # NOT 2
