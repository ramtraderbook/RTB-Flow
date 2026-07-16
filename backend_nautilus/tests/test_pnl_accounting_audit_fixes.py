"""Regression tests for the PnL/equity accounting audit fixes (F1/F3/F9/F11).

These lock in the behavior added after the judgment-day audit of the end-to-end
PnL/equity chain. They are PURE unit tests over BacktestMetrics — no data, no
Nautilus engine — so they run fast and deterministically.

- F1: with zero SCORABLE trades, metrics derive final_capital/total_pnl from the
      equity curve (so the entry fee of a position left open at end-of-data, which
      IS counted in total_fees, also lands in total_pnl → the two reconcile).
- F3: the equity floor (max(equity,0)) must not MASK a real loss. When realized
      PnL implies a lower final than the floored curve, report the unfloored figure
      (covers both a true wipeout and a floor-then-recover run).
- F9: reconcile_three_way is an independent trade-ledger recomputation that flags
      any silent divergence and accounts for open-at-EOD fees.
- F11: by_convergence_score must include CS 6+ (not a hardcoded 1..5 range).
"""

from __future__ import annotations

from unittest.mock import MagicMock

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.backtest.simulator import TradeSimulator
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


class _T:
    """Minimal SimulatedTrade-like proxy."""

    def __init__(self, pnl_net, cs=1, entry_fee=0.0, exit_fee=0.0):
        self.pnl_net = pnl_net
        self.is_winner = pnl_net > 0
        self.entry_fee = entry_fee
        self.exit_fee = exit_fee
        self.convergence_score = cs
        self.market_mode = ""
        self.exit_reason = "tp"
        self.duration_seconds = 60.0


def _curve(points):
    """points = list of (equity, peak) → equity-curve dicts with dd_pct."""
    out = []
    for i, (eq, peak) in enumerate(points):
        dd = ((eq - peak) / peak * 100.0) if peak > 0 else 0.0
        out.append({"timestamp": i, "equity": eq, "peak": peak, "drawdown_pct": dd})
    return out


# ── F1 ──────────────────────────────────────────────────────────────────────

def test_f1_empty_metrics_derives_pnl_from_equity_curve():
    """Zero scorable trades but an equity curve carrying a charged entry fee."""
    initial = 1000.0
    # Position opened, entry fee 0.90 booked into equity, never closed (EOD).
    curve = _curve([(1000.0, 1000.0), (999.10, 1000.0)])
    m = BacktestMetrics.calculate(trades=[], initial_capital=initial, equity_curve=curve)
    assert m["total_trades"] == 0
    assert m["final_capital"] == 999.10
    assert abs(m["total_pnl"] - (-0.90)) < 1e-9
    # total_pnl is no longer a phantom 0 while a real cost exists.
    assert m["total_pnl"] != 0


def test_f1_empty_metrics_no_curve_is_backward_compatible():
    m = BacktestMetrics.calculate(trades=[], initial_capital=500.0, equity_curve=[])
    assert m["final_capital"] == 500.0
    assert m["total_pnl"] == 0


# ── F3 ──────────────────────────────────────────────────────────────────────

def test_f3_floor_recover_reports_unfloored_loss():
    """Equity dips below 0 mid-run and recovers; floor masked part of the loss."""
    initial = 1000.0
    # Realized legs: -1200 then +300 → true final 100, but floored equity path:
    # after -1200 equity floored 0, then +300 → floored curve final = 300.
    trades = [_T(-1200.0), _T(300.0)]
    curve = _curve([(0.0, 1000.0), (300.0, 1000.0)])
    m = BacktestMetrics.calculate(trades, initial, curve)
    # Honest (unfloored) loss = -900, NOT the floored -700.
    assert m["equity_floor_masked"] is True
    assert abs(m["total_pnl"] - (-900.0)) < 1e-9
    assert abs(m["final_capital"] - 100.0) < 1e-9
    # Not a true wipeout (initial + Σrealized = 100 > 0).
    assert m["liquidated"] is False


def test_f3_true_wipeout_still_liquidated():
    initial = 1000.0
    trades = [_T(-1200.0)]
    curve = _curve([(0.0, 1000.0)])
    m = BacktestMetrics.calculate(trades, initial, curve)
    assert m["liquidated"] is True
    assert m["equity_floor_masked"] is True
    assert abs(m["total_pnl"] - (-1200.0)) < 1e-9


def test_f3_normal_run_is_byte_identical():
    """No floor → realized == equity-derived → branch skipped, nothing changes."""
    initial = 1000.0
    trades = [_T(50.0), _T(-20.0)]
    curve = _curve([(1050.0, 1050.0), (1030.0, 1050.0)])
    m = BacktestMetrics.calculate(trades, initial, curve)
    assert m["equity_floor_masked"] is False
    assert m["liquidated"] is False
    assert abs(m["total_pnl"] - 30.0) < 1e-9
    assert abs(m["final_capital"] - 1030.0) < 1e-9


def test_f3_reconcile_final_capital_honors_floor_masked():
    # producer (floored) final = 300, but metrics corrected to 100.
    metrics = {"equity_floor_masked": True, "liquidated": False, "final_capital": 100.0}
    assert BacktestMetrics.reconcile_final_capital(metrics, 300.0) == 100.0
    # normal run → producer wins.
    metrics2 = {"equity_floor_masked": False, "liquidated": False, "final_capital": 100.0}
    assert BacktestMetrics.reconcile_final_capital(metrics2, 300.0) == 300.0


# ── F9 ──────────────────────────────────────────────────────────────────────

def test_f9_reconcile_ok_on_normal_run():
    trades = [{"pnl_net": 50.0}, {"pnl_net": -20.0}]
    metrics = {"total_pnl": 30.0, "final_capital": 1030.0}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert abs(r["sum_trade_pnl"] - 30.0) < 1e-9
    assert r["unscored_open_fees"] == 0.0


def test_f9_reconcile_accounts_for_open_at_eod_fee():
    """EOD-synthetic row (never-partial): entry fee WAS booked separately into
    equity (eod_fee_booked_to_equity True) but is not in sum_pnl → subtract it."""
    trades = [
        {"pnl_net": 10.0},
        {"pnl_net": None, "entry_fee": 0.90, "exit_fee": 0.0,
         "exit_source": "native_end_of_data_synthetic",
         "eod_fee_booked_to_equity": True},
    ]
    # equity-derived final = 1000 + 10 - 0.90 = 1009.10
    metrics = {"total_pnl": 9.10, "final_capital": 1009.10}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert abs(r["unscored_open_fees"] - 0.90) < 1e-9
    assert abs(r["expected_final_from_trades"] - 1009.10) < 1e-9


def test_f9_reconcile_flags_a_silent_desync():
    trades = [{"pnl_net": 10.0}]
    # final_capital wrong by 5 (simulate a regression where equity desynced).
    metrics = {"total_pnl": 15.0, "final_capital": 1015.0}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is False
    assert abs(r["max_abs_diff"] - 5.0) < 1e-9


def test_f9_reconcile_skips_equity_leg_when_floor_masked():
    trades = [{"pnl_net": -1200.0}, {"pnl_net": 300.0}]
    metrics = {"total_pnl": -900.0, "final_capital": 100.0, "equity_floor_masked": True}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert r["floor_masked"] is True


# ── F11 ─────────────────────────────────────────────────────────────────────

def test_f11_by_convergence_score_includes_cs_above_five():
    initial = 1000.0
    trades = [_T(10.0, cs=6), _T(-5.0, cs=7), _T(3.0, cs=1)]
    curve = _curve([(1010.0, 1010.0), (1005.0, 1010.0), (1008.0, 1010.0)])
    m = BacktestMetrics.calculate(trades, initial, curve)
    by_cs = m["by_convergence_score"]
    assert "6" in by_cs and "7" in by_cs and "1" in by_cs
    assert by_cs["6"]["trades"] == 1
    assert by_cs["7"]["trades"] == 1


# ── F7 (compat lane) ─────────────────────────────────────────────────────────

def _sig(direction, price):
    sig = MagicMock()
    sig.type.value = direction
    sig.strategy_name = "t"
    sig.convergence_score = 3
    sig.market_mode = "RANGE"
    sig.position_size_pct = 100.0
    sig.sizing_mode = "convergence"
    sig.entry_price = price
    sig.price = price
    sig.timestamp = 0.0
    return sig


def test_f7_compat_exit_fee_uses_exit_notional_not_entry_notional():
    """TradeSimulator exit fee must be charged on qty*exit_price, not entry value."""
    cfg = BacktestConfig(strategy_file="test")
    cfg.initial_capital = 1000.0
    cfg.leverage = 1
    cfg.slippage_pct = 0.0
    cfg.taker_fee = 0.00055
    cfg.maker_fee = 0.0002
    cfg.exit_fee_type = "taker"
    cfg.verbose = False

    sim = TradeSimulator(cfg)
    entry_price = 100.0
    sim.on_signal(_sig("LONG", entry_price), entry_price, 0.0)
    trade = sim.current_trade
    assert trade is not None
    entry_notional = sim._remaining_notional
    qty = entry_notional / entry_price

    exit_price = 110.0
    closed = sim._close_position(exit_price, 1_000.0, "take_profit_2")

    expected_exit_fee = (qty * exit_price) * cfg.taker_fee  # exit-notional based
    wrong_entry_based = entry_notional * cfg.taker_fee
    assert abs(closed.exit_fee - expected_exit_fee) < 1e-9
    # And it is meaningfully different from the old entry-notional formula.
    assert abs(closed.exit_fee - wrong_entry_based) > 1e-9


def test_f7_compat_partial_close_exit_fee_uses_exit_notional():
    """The partial-close (TP1) leg must also charge exit fee on exit notional."""
    cfg = BacktestConfig(strategy_file="test")
    cfg.initial_capital = 1000.0
    cfg.leverage = 1
    cfg.slippage_pct = 0.0
    cfg.taker_fee = 0.00055
    cfg.maker_fee = 0.0002
    cfg.exit_fee_type = "taker"
    cfg.verbose = False

    sim = TradeSimulator(cfg)
    entry_price = 100.0
    sim.on_signal(_sig("LONG", entry_price), entry_price, 0.0)
    entry_notional = sim._remaining_notional
    fraction = 0.5
    partial_entry_notional = entry_notional * fraction
    partial_qty = partial_entry_notional / entry_price

    exit_price = 110.0
    partial = sim._partial_close(exit_price, 1_000.0, "take_profit_1", 50.0)

    expected = (partial_qty * exit_price) * cfg.taker_fee
    wrong = partial_entry_notional * cfg.taker_fee
    assert abs(partial.exit_fee - expected) < 1e-9
    assert abs(partial.exit_fee - wrong) > 1e-9


# ── RONDA 2 regression locks ─────────────────────────────────────────────────

def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def test_f1_eod_fee_NOT_double_booked_after_partial():
    """RONDA 2 BLOCKER lock: a position with a prior partial close (its snapshot
    already booked the full entry commission) must NOT have the remaining entry
    fee deducted again at the EOD synthetic close."""
    strat = _build_strategy()
    strat._sim = None
    strat._native_current_equity = 503.0
    strat._native_peak_equity = 505.0
    strat._native_last_realized_pnl = 3.0
    strat._native_position_snapshot_fired = True  # a partial snapshot already fired
    strat._native_open_trade = {"status": "OPEN", "entry_fee": 1.0}
    strat._last_bar_close_price = 50_000.0
    strat._last_bar_close_ms = 1_773_148_200_000

    before = strat._native_current_equity
    fired = strat._force_close_native_end_of_data_if_backtest()

    assert fired is True
    # Guard skips the (already-booked) fee → equity unchanged (NOT 502.0).
    assert strat._native_current_equity == before


def test_f1_eod_fee_NOT_double_booked_when_partial_netted_to_zero():
    """RONDA 3 knife-edge: a partial whose cumulative realized_pnl netted to EXACTLY
    0.0 still counts as 'snapshot fired' (flag), so the entry fee is not re-booked —
    the exact-boolean discriminator, immune to the float-equality edge."""
    strat = _build_strategy()
    strat._sim = None
    strat._native_current_equity = 500.0
    strat._native_peak_equity = 500.0
    strat._native_last_realized_pnl = 0.0  # cumulative netted to exactly 0.0...
    strat._native_position_snapshot_fired = True  # ...but a snapshot DID fire
    strat._native_open_trade = {"status": "OPEN", "entry_fee": 1.0}
    strat._last_bar_close_price = 50_000.0
    strat._last_bar_close_ms = 1_773_148_200_000

    before = strat._native_current_equity
    fired = strat._force_close_native_end_of_data_if_backtest()

    assert fired is True
    assert strat._native_current_equity == before  # NOT 499.0 (no double-book)


def test_f1_eod_fee_booked_once_when_no_prior_partial():
    """Never-partially-closed position: the entry fee IS un-booked, so the EOD
    close books it exactly once."""
    strat = _build_strategy()
    strat._sim = None
    strat._native_current_equity = 1_000.0
    strat._native_peak_equity = 1_000.0
    strat._native_last_realized_pnl = 0.0  # no snapshot yet → fee un-booked
    strat._native_open_trade = {"status": "OPEN", "entry_fee": 0.9}
    strat._last_bar_close_price = 50_000.0
    strat._last_bar_close_ms = 1_773_148_200_000

    fired = strat._force_close_native_end_of_data_if_backtest()

    assert fired is True
    assert abs(strat._native_current_equity - 999.1) < 1e-9  # booked exactly once


def test_f9_reconcile_stays_active_on_floor_masked_and_catches_regression():
    """RONDA 2: F9 must NOT blind-pass a floor-masked run. A wrong final_capital
    on a floor-masked run must still be flagged."""
    trades = [{"pnl_net": -1200.0}, {"pnl_net": 300.0}]
    # F3 contract: final_capital should be initial + Σscored = -900 → 100.
    good = {"total_pnl": -900.0, "final_capital": 100.0, "equity_floor_masked": True}
    r_good = BacktestMetrics.reconcile_three_way(good, trades, initial_capital=1000.0)
    assert r_good["ok"] is True
    # A regression that leaves final_capital wrong must be caught even when masked.
    bad = {"total_pnl": -900.0, "final_capital": 250.0, "equity_floor_masked": True}
    r_bad = BacktestMetrics.reconcile_three_way(bad, trades, initial_capital=1000.0)
    assert r_bad["ok"] is False
    assert abs(r_bad["max_abs_diff"] - 150.0) < 1e-9


def test_f9_reconcile_flags_anomalous_non_eod_none_pnl_row():
    """A CLOSED, non-EOD row with no pnl_net is a data anomaly → ok=False."""
    trades = [
        {"pnl_net": 10.0},
        {"pnl_net": None, "entry_fee": 0.5, "exit_fee": 0.0, "exit_source": "weird"},
    ]
    metrics = {"total_pnl": 9.5, "final_capital": 1009.5}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["anomalous_rows"] == 1
    assert r["ok"] is False


def test_f9_reconcile_partial_then_eod_does_NOT_false_positive():
    """RONDA 5 A-001 fix: TP1 scored leg + an EOD-open remainder whose fee was NOT
    booked separately (partial case) must reconcile ok — the fee is already inside
    the TP1 leg's pnl_net (NT nets the FULL entry fee at the first realized event),
    so reconcile must NOT subtract it again."""
    trades = [
        {"pnl_net": 4.5},  # scored TP1 leg — pnl_net ALREADY nets the full entry fee
        {"pnl_net": None, "entry_fee": 1.0, "exit_fee": 0.0,
         "exit_source": "native_end_of_data_synthetic",
         "eod_fee_booked_to_equity": False},  # partial case → fee NOT re-booked
    ]
    # Real producer equity: 1000 + 4.5 (the remainder fee is inside the 4.5).
    metrics = {"total_pnl": 4.5, "final_capital": 1004.5}
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert r["unscored_open_fees"] == 0.0  # nothing subtracted for the partial EOD row


def test_f9_reconcile_never_partial_eod_subtracts_booked_fee():
    """Never-partial position open at EOD: F1 booked -entry_fee separately into
    equity (eod_fee_booked_to_equity True), so reconcile SUBTRACTS it to reconcile
    with the zero-scored-trade equity."""
    trades = [
        {"pnl_net": None, "entry_fee": 0.9, "exit_fee": 0.0,
         "exit_source": "native_end_of_data_synthetic",
         "eod_fee_booked_to_equity": True},  # never-partial → fee booked into equity
    ]
    metrics = {"total_pnl": -0.9, "final_capital": 999.1}  # 1000 - 0.9 (F1 booked it)
    r = BacktestMetrics.reconcile_three_way(metrics, trades, initial_capital=1000.0)
    assert r["ok"] is True
    assert abs(r["unscored_open_fees"] - 0.9) < 1e-9


def test_f3_floor_gate_no_false_positive_without_a_floored_point():
    """RONDA 2: equity_floor_masked requires an actual 0.0 point in the curve —
    a bare realized<final drift with no floor event must NOT trip masking."""
    initial = 1000.0
    trades = [_T(-50.0)]  # realized_final = 950
    # Curve final 960 (> 950) but NEVER touches the floor (no 0.0 point).
    curve = _curve([(980.0, 1000.0), (960.0, 1000.0)])
    m = BacktestMetrics.calculate(trades, initial, curve)
    assert m["equity_floor_masked"] is False
    assert m["liquidated"] is False
    assert abs(m["total_pnl"] - (-40.0)) < 1e-9  # equity-derived, NOT unfloored -50


def test_f1_empty_metrics_derives_drawdown_from_curve():
    """The zero-scorable-trades path also derives drawdown fields from the curve."""
    curve = _curve([(1000.0, 1000.0), (940.0, 1000.0), (960.0, 1000.0)])
    m = BacktestMetrics.calculate(trades=[], initial_capital=1000.0, equity_curve=curve)
    assert abs(m["max_drawdown_pct"] - 6.0) < 1e-9  # worst dip 940 vs peak 1000
    assert abs(m["max_drawdown_abs"] - 60.0) < 1e-9


def test_empty_metrics_none_safe_on_malformed_curve():
    """None equity/drawdown_pct in a curve point must not crash or fabricate loss."""
    curve = [{"timestamp": 0, "equity": None, "peak": None, "drawdown_pct": None}]
    m = BacktestMetrics.calculate(trades=[], initial_capital=500.0, equity_curve=curve)
    # equity None → falls back to initial_capital (not a bogus 0.0 → -100%).
    assert m["final_capital"] == 500.0
    assert m["total_pnl"] == 0.0


def test_f7_exact_zero_equity_is_flagged_liquidated():
    """RONDA 5 F-7: a run landing at EXACTLY 0 equity (realized PnL == -capital) is
    flagged liquidated (was missed by the old strict `< -eps`)."""
    m = BacktestMetrics.calculate([_T(-1000.0)], 1000.0, _curve([(0.0, 1000.0)]))
    assert m["liquidated"] is True
    # A healthy losing run (equity far above 0) is NOT liquidated.
    m2 = BacktestMetrics.calculate([_T(-50.0)], 1000.0, _curve([(950.0, 1000.0)]))
    assert m2["liquidated"] is False


def test_f5_avg_trade_uses_scored_sum_not_equity_total():
    """RONDA 5 F-5: avg_trade is the mean of scored pnl_net, not equity-derived
    total_pnl/n (which would mix in an EOD-open position's fee not in the count)."""
    # 2 scored trades sum +10; equity ends at 1009.1 (an EOD fee of 0.9 in equity).
    m = BacktestMetrics.calculate([_T(6.0), _T(4.0)], 1000.0, _curve([(1006.0, 1006.0), (1009.1, 1009.1)]))
    assert abs(m["avg_trade"] - 5.0) < 1e-9        # scored: (6+4)/2
    assert abs(m["avg_trade"] - m["total_pnl"] / 2) > 1e-3  # NOT total_pnl/n (9.1/2)


def test_f9_calmar_is_inf_for_profitable_zero_drawdown():
    """RONDA 5 F-9: a profitable run with no drawdown → Calmar inf (not 0)."""
    m = BacktestMetrics.calculate([_T(10.0), _T(5.0)], 1000.0, _curve([(1010.0, 1010.0), (1015.0, 1015.0)]))
    assert m["max_drawdown_pct"] == 0.0
    assert m["calmar_ratio"] == float('inf')


def test_f2_mtm_drawdown_captures_intra_trade_excursion():
    """RONDA 5 F-2: a LONG open position drawing down to bar.low mid-hold registers
    an MTM drawdown the realized (closed-trade) curve is blind to."""
    strat = _build_strategy()
    strat._native_current_equity = 1000.0
    strat._native_mtm_peak_equity = 1000.0
    strat._native_max_mtm_drawdown_pct = 0.0
    strat._native_max_mtm_drawdown_abs = 0.0
    strat._native_open_trade = {
        "entry_price": 100.0, "entry_quantity": 1.0, "entry_side": "BUY",
    }
    # Bar dips to 90 (worst) and peaks at 105 (best) while the position is open.
    strat._update_mtm_drawdown(bar_low=90.0, bar_high=105.0)
    # peak = 1000 + (105-100) = 1005; worst mtm = 1000 + (90-100) = 990; dd = 15.
    assert abs(strat._native_max_mtm_drawdown_abs - 15.0) < 1e-9
    assert abs(strat._native_max_mtm_drawdown_pct - (15.0 / 1005.0 * 100.0)) < 1e-9


def test_f2_mtm_drawdown_short_direction_and_flat_noop():
    strat = _build_strategy()
    strat._native_current_equity = 1000.0
    strat._native_mtm_peak_equity = 1000.0
    strat._native_max_mtm_drawdown_pct = 0.0
    strat._native_max_mtm_drawdown_abs = 0.0
    # SHORT: worst is at bar.high. entry 100, high 108 → worst unreal -8.
    strat._native_open_trade = {
        "entry_price": 100.0, "entry_quantity": 1.0, "entry_side": "SELL",
    }
    strat._update_mtm_drawdown(bar_low=98.0, bar_high=108.0)
    assert strat._native_max_mtm_drawdown_abs > 0.0  # SHORT DD registered
    # Flat (no open trade) is a no-op.
    strat._native_open_trade = None
    before = strat._native_max_mtm_drawdown_abs
    strat._update_mtm_drawdown(bar_low=1.0, bar_high=1e9)
    assert strat._native_max_mtm_drawdown_abs == before


def test_f2_mtm_unknown_direction_is_skipped_not_assumed_long():
    """RONDA 2 R4-001: a missing/unrecognized entry_side must NOT default to LONG
    (which would fabricate a directionally-wrong MTM figure) — it skips."""
    strat = _build_strategy()
    strat._native_current_equity = 1000.0
    strat._native_mtm_peak_equity = 1000.0
    strat._native_max_mtm_drawdown_abs = 0.0
    strat._native_max_mtm_drawdown_pct = 0.0
    strat._native_open_trade = {
        "entry_price": 100.0, "entry_quantity": 1.0, "entry_side": "???",
    }
    strat._update_mtm_drawdown(bar_low=50.0, bar_high=150.0)
    # Unknown side → no sample taken (would have been a huge fake DD if assumed LONG).
    assert strat._native_max_mtm_drawdown_abs == 0.0


def test_g2_mtm_drawdown_uses_live_remaining_not_stale_entry_quantity():
    """G2 (JD PROMPT B R2 follow-up): during a deferred multi-slice partial-close
    window, `entry_quantity` still holds the ORIGINAL (stale, overstated) size —
    the MTM sample must use the LIVE remaining exposure (`remaining_quantity`)
    instead, or it overstates the unrealized extremes / `mtm_liquidation_breach`
    metric. Metric-only: never touches realized equity/PnL."""
    strat = _build_strategy()
    strat._native_current_equity = 1000.0
    strat._native_mtm_peak_equity = 1000.0
    strat._native_max_mtm_drawdown_pct = 0.0
    strat._native_max_mtm_drawdown_abs = 0.0
    equity_before = strat._native_current_equity
    # Original entry was 1.0 BTC; a TP1 partial already closed 0.5 BTC (deferred
    # window), leaving 0.5 BTC LIVE — entry_quantity is STALE at 1.0.
    strat._native_open_trade = {
        "entry_price": 100.0, "entry_quantity": 1.0, "entry_side": "BUY",
        "remaining_quantity": 0.5,
    }
    strat._update_mtm_drawdown(bar_low=90.0, bar_high=105.0)
    # peak = 1000 + (105-100)*0.5 = 1002.5; worst mtm = 1000 + (90-100)*0.5 = 995; dd = 7.5
    assert abs(strat._native_max_mtm_drawdown_abs - 7.5) < 1e-9
    assert abs(strat._native_max_mtm_drawdown_pct - (7.5 / 1002.5 * 100.0)) < 1e-9
    # Using the STALE 1.0 qty (F2 golden's fixture shape) would have produced
    # dd_abs == 15.0 — prove we are NOT overstating with that number.
    assert abs(strat._native_max_mtm_drawdown_abs - 15.0) > 1e-6
    # Metric-only: realized equity/PnL must be untouched.
    assert strat._native_current_equity == equity_before


def test_g2_mtm_drawdown_flat_remaining_quantity_is_noop():
    """`_native_live_open_quantity` returns None (does NOT fall back to
    entry_quantity) when remaining_quantity is present but <= 0 (flat/closing) —
    the MTM sampler must skip cleanly instead of sampling on the stale original
    size."""
    strat = _build_strategy()
    strat._native_current_equity = 1000.0
    strat._native_mtm_peak_equity = 1000.0
    strat._native_max_mtm_drawdown_pct = 0.0
    strat._native_max_mtm_drawdown_abs = 0.0
    strat._native_open_trade = {
        "entry_price": 100.0, "entry_quantity": 1.0, "entry_side": "BUY",
        "remaining_quantity": 0.0,
    }
    strat._update_mtm_drawdown(bar_low=1.0, bar_high=1_000_000.0)
    assert strat._native_max_mtm_drawdown_abs == 0.0


def test_g3_position_size_usdt_uses_entry_quantity_not_live_remaining():
    """G3 (JD PROMPT B R2 follow-up — INVESTIGATED, unchanged by design):
    `_native_position_size_usdt` reports ENTRY notional (position size AT
    ENTRY of THIS row/leg), so it must keep using `entry_quantity` even when a
    LIVE `remaining_quantity` is present on the row (e.g. a still-open row read
    mid-flight by the live cockpit during a deferred partial-close window) —
    switching to the live-remaining basis would break the entry-notional
    contract `execution_haircut`/promotion metrics rely on (see the golden
    partial-split test)."""
    trade = {
        "entry_price": 100.0, "entry_quantity": 1.0,
        "remaining_quantity": 0.5,  # LIVE remaining differs from entry_quantity
    }
    size = YAMLSignalStrategy._native_position_size_usdt(trade)
    assert size == 100.0  # entry_price * entry_quantity (1.0), NOT * 0.5


def test_r5_11_sum_native_values_salvages_money_string_operand():
    """RONDA 2 R3-003: _sum_native_values must salvage a Money-string operand
    (parse via _native_float) instead of dropping the accumulated left value."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    # left is a plain float already accumulated, right is a Money string.
    out = YAMLSignalStrategy._sum_native_values(0.90479532, "0.16517688 USDT")
    assert abs(out - (0.90479532 + 0.16517688)) < 1e-9
    # None passthrough unchanged.
    assert YAMLSignalStrategy._sum_native_values(None, 1.5) == 1.5
    assert YAMLSignalStrategy._sum_native_values(2.5, None) == 2.5


def test_followup2_compound_ratios_fall_back_to_fixed_base_without_capital_at_entry():
    """Follow-up #2: with no capital_at_entry, the compound ratios equal the
    fixed-base ratios (byte-identical fallback)."""
    m = BacktestMetrics.calculate([_T(10.0), _T(-5.0), _T(7.0)], 1000.0,
                                  _curve([(1010.0, 1010.0), (1005.0, 1010.0), (1012.0, 1012.0)]))
    assert m["sharpe_ratio_compound"] == m["sharpe_ratio"]
    assert m["sortino_ratio_compound"] == m["sortino_ratio"]
    assert m["sqn_compound"] == m["sqn"]


def test_followup2_compound_ratios_use_per_trade_capital_when_present():
    """With capital_at_entry set per trade, the compound Sharpe differs from the
    fixed-base one (per-trade ROE under compounding)."""
    class _TC(_T):
        def __init__(self, pnl, cae):
            super().__init__(pnl)
            self.capital_at_entry = cae
    # Same PnL, but the rolling base grew (compounding): 1000 → 1010 → 1005.
    trades = [_TC(10.0, 1000.0), _TC(-5.0, 1010.0), _TC(7.0, 1005.0)]
    m = BacktestMetrics.calculate(trades, 1000.0,
                                  _curve([(1010.0, 1010.0), (1005.0, 1010.0), (1012.0, 1012.0)]))
    # Compound uses per-trade bases → different from the fixed 1000 base.
    assert m["sharpe_ratio_compound"] != m["sharpe_ratio"]
    # Both finite and same sign (small perturbation).
    assert (m["sharpe_ratio_compound"] > 0) == (m["sharpe_ratio"] > 0)


def test_followup2_compat_to_dict_exposes_capital_at_entry():
    """R3-003: the compat SimulatedTrade carries capital_at_entry (rolling equity)
    and now exposes it via to_dict, so metrics can compute the compound ratios."""
    cfg = BacktestConfig(strategy_file="test")
    cfg.initial_capital = 1000.0
    cfg.leverage = 1
    cfg.slippage_pct = 0.0
    cfg.taker_fee = 0.00055
    cfg.maker_fee = 0.0002
    cfg.exit_fee_type = "taker"
    cfg.verbose = False
    sim = TradeSimulator(cfg)
    sim.on_signal(_sig("LONG", 100.0), 100.0, 0.0)
    closed = sim._close_position(110.0, 1_000.0, "take_profit_2")
    d = closed.to_dict()
    assert "capital_at_entry" in d
    assert d["capital_at_entry"] == 1_000.0  # opened at initial capital


def test_f11_by_convergence_score_surfaces_cs_zero():
    """CS 0 (previously hidden by range(1,6)) now appears — a data-anomaly tell."""
    initial = 1000.0
    trades = [_T(5.0, cs=0), _T(3.0, cs=1)]
    curve = _curve([(1005.0, 1005.0), (1008.0, 1008.0)])
    m = BacktestMetrics.calculate(trades, initial, curve)
    assert "0" in m["by_convergence_score"]
    assert m["by_convergence_score"]["0"]["trades"] == 1
