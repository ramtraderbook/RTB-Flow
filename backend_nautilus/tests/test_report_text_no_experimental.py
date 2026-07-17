"""TDD: _build_report_text omits native experimental labels (B1 promotion)."""
import sys
import os
from pathlib import Path

import pytest

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPTS_DIR = os.path.join(_PROJECT_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
if _NAUTILUS_ROOT not in sys.path:
    sys.path.insert(0, _NAUTILUS_ROOT)


def test_report_text_native_mode_has_no_experimental_label():
    """2.4 spec: Report text must not contain 'experimental' or 'native is experimental'."""
    from run_backtest_nautilus import _build_report_text

    report = _build_report_text(
        strategy_name="test",
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        metrics={
            "total_trades": 1,
            "win_rate": 50.0,
            "total_pnl": 1.0,
            "total_pnl_pct": 0.2,
            "max_drawdown_pct": 0.1,
            "max_drawdown_abs": 0.50,
            "profit_factor": 1.5,
            "sharpe_ratio": 0.5,
            "sortino_ratio": 0.6,
            "sqn": 0.3,
            "calmar_ratio": 0.4,
            "avg_win": 1.0,
            "avg_loss": -1.0,
            "expectancy": 0.0,
            "avg_rr": 1.0,
            "max_consecutive_wins": 1,
            "max_consecutive_losses": 0,
            "total_fees": 0.0,
            "winners": 0,
            "losers": 0,
            "trade_count": 1,
            "final_capital": 501.0,
            "result_class": "VALIDATED",
            "gate_status": "passed",
            "execution_mode": "nautilus_trade_fill",
        },
        trades=[],
    )
    report_lower = report.lower()
    assert "experimental" not in report_lower, "Report must not contain 'experimental'"
    assert (
        "native is experimental" not in report_lower
    ), "Report must not state 'native is experimental'"
    assert "parity-approved" not in report_lower or "not parity-approved" not in report_lower, (
        "Report must not reference parity approval status"
    )


def test_report_text_compat_mode_has_no_experimental_block():
    """Compat mode report does not contain experimental native block."""
    from run_backtest_nautilus import _build_report_text

    report = _build_report_text(
        strategy_name="test",
        date_from="2026-03-10",
        date_to="2026-03-10",
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        execution_mode="compat_fixed_slippage",
        metrics={
            "total_trades": 0,
            "win_rate": 0.0,
            "total_pnl": 0.0,
            "total_pnl_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "max_drawdown_abs": 0.0,
            "profit_factor": 0.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "sqn": 0.0,
            "calmar_ratio": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "expectancy": 0.0,
            "avg_rr": 0.0,
            "max_consecutive_wins": 0,
            "max_consecutive_losses": 0,
            "total_fees": 0.0,
            "winners": 0,
            "losers": 0,
            "trade_count": 0,
            "final_capital": 500.0,
            # ADR-2: compat_fixed_slippage produces RESULT_COMPAT, not VALIDATED.
            "result_class": "COMPAT",
            "gate_status": "passed",
            "execution_mode": "compat_fixed_slippage",
        },
        trades=[],
    )
    report_lower = report.lower()
    assert "experimental" not in report_lower
