"""R4-002: the human-readable report must surface funding_windows_skipped_no_qty,
funding_ambiguous_charged, and liq_guard_skips_funding_depleted — previously
computed into metrics but never printed anywhere but the JSON export."""
import os
import sys

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPTS_DIR = os.path.join(_PROJECT_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
if _NAUTILUS_ROOT not in sys.path:
    sys.path.insert(0, _NAUTILUS_ROOT)


_BASE_METRICS = {
    "total_trades": 1, "win_rate": 50.0, "total_pnl": 1.0, "total_pnl_pct": 0.2,
    "max_drawdown_pct": 0.1, "max_drawdown_abs": 0.50, "profit_factor": 1.5,
    "sharpe_ratio": 0.5, "sortino_ratio": 0.6, "sqn": 0.3, "calmar_ratio": 0.4,
    "avg_win": 1.0, "avg_loss": -1.0, "expectancy": 0.0, "avg_rr": 1.0,
    "max_consecutive_wins": 1, "max_consecutive_losses": 0, "total_fees": 0.0,
    "winners": 0, "losers": 0, "trade_count": 1, "final_capital": 501.0,
    "result_class": "VALIDATED", "gate_status": "passed",
    "execution_mode": "nautilus_trade_fill",
}


def _build(metrics_overrides):
    from run_backtest_nautilus import _build_report_text

    metrics = dict(_BASE_METRICS)
    metrics.update(metrics_overrides)
    return _build_report_text(
        strategy_name="test", date_from="2026-03-10", date_to="2026-03-10",
        capital=500.0, leverage=5, slippage_pct=0.01, fees_pct=0.055,
        execution_mode="nautilus_trade_fill", metrics=metrics, trades=[],
    )


def test_report_surfaces_skipped_no_qty_and_ambiguous_charged():
    report = _build({
        "funding_modeled": True,
        "funding_windows_charged": 3,
        "funding_total": -1.5,
        "funding_windows_missing": 0,
        "funding_windows_skipped_inflight": 0,
        "funding_windows_skipped_no_qty": 7,
        "funding_ambiguous_charged": 2,
        "funding_coverage": "partial",
    })
    assert "7 skipped no-qty" in report
    assert "2 ambiguous-bracket charged" in report


def test_report_surfaces_liq_guard_skips_funding_depleted():
    report = _build({
        "funding_modeled": True,
        "funding_windows_charged": 3,
        "funding_total": -1.5,
        "funding_windows_missing": 0,
        "funding_windows_skipped_inflight": 0,
        "funding_windows_skipped_no_qty": 0,
        "funding_ambiguous_charged": 0,
        "funding_coverage": "full",
        "liq_guard_skips_funding_depleted": 4,
    })
    assert "FUNDING-DRIVEN LIQ-GUARD SKIP" in report
    assert "4 bar(s)" in report


def test_report_omits_zero_counters_silently():
    """Sanity: the new lines/fragments do not appear when the counters are
    zero (no noise on a clean run)."""
    report = _build({
        "funding_modeled": True,
        "funding_windows_charged": 3,
        "funding_total": -1.5,
        "funding_windows_missing": 0,
        "funding_windows_skipped_inflight": 0,
        "funding_windows_skipped_no_qty": 0,
        "funding_ambiguous_charged": 0,
        "funding_coverage": "full",
        "liq_guard_skips_funding_depleted": 0,
    })
    assert "skipped no-qty" not in report
    assert "ambiguous-bracket charged" not in report
    assert "FUNDING-DRIVEN LIQ-GUARD SKIP" not in report
