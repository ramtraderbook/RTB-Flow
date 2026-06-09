"""Unit tests for native metrics annotations in run_backtest_nautilus CLI."""

from __future__ import annotations

from types import SimpleNamespace

from scripts.run_backtest_nautilus import (
    RESULT_BLOCKED,
    RESULT_VALIDATED,
    _annotate_native_execution_metrics,
    _annotate_parity_report,
    _apply_parity_report_override,
    _compare_parity_metrics,
)


def test_native_execution_metrics_include_event_ledger_counts() -> None:
    ledger = SimpleNamespace(
        order_events=[{"id": 1}, {"id": 2}],
        commission_events=[{"commission": 0.1}],
    )
    metrics = {}

    _annotate_native_execution_metrics(
        metrics=metrics,
        all_trades=[{"entry_fill_delta": 1.0, "exit_fill_delta": -0.5}],
        closed_trades_for_metrics=1,
        strategy=SimpleNamespace(_native_ledger=ledger),
    )

    assert metrics["native_fills_count"] == 2
    assert metrics["commission_events_total"] == 1
    assert metrics["parity_warnings"] == []


def test_parity_report_records_warning_without_claiming_approval() -> None:
    metrics = {}

    _annotate_parity_report(metrics, "nautilus_trade_fill", requested=True)

    assert metrics["parity_report"]["status"] == "native_metrics_recorded_no_compat_rerun"
    assert metrics["parity_warnings"]


def test_compare_parity_metrics_passes_within_tolerances() -> None:
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 2, "total_pnl": 10.05, "win_rate": 50.2, "total_fees": 1.01},
        compat_metrics={"total_trades": 2, "total_pnl": 10.00, "win_rate": 50.0, "total_fees": 1.00},
    )

    assert report["status"] == "pass"
    assert all(check["ok"] for check in report["checks"].values())


def test_parity_report_override_compat_mode_never_blocked() -> None:
    """FIX A: compat runs with status 'skipped_not_native_mode' must NOT be demoted to BLOCKED.

    When --parity-report is passed on a compat_fixed_slippage run, the parity
    report status is 'skipped_not_native_mode'. The override guard must not fire
    because execution_mode != 'nautilus_trade_fill'.
    """
    metrics = {
        "result_class": RESULT_VALIDATED,
        "parity_report": {"status": "skipped_not_native_mode"},
    }
    _apply_parity_report_override(
        metrics,
        execution_mode="compat_fixed_slippage",
        parity_report_requested=True,
    )
    assert metrics["result_class"] == RESULT_VALIDATED, (
        "Compat-mode run must not be demoted to BLOCKED by parity-report override"
    )


def test_parity_report_override_native_mode_structural_failure_is_blocked() -> None:
    """FIX A: native runs with a non-pass structural parity status MUST become BLOCKED.

    When execution_mode is 'nautilus_trade_fill' and parity_report.status is
    something other than None / 'pass' / 'baseline_failed', the result must be
    demoted to BLOCKED.
    """
    for bad_status in ("warning", "native_metrics_recorded_no_compat_rerun", "error"):
        metrics = {
            "result_class": RESULT_VALIDATED,
            "parity_report": {"status": bad_status},
        }
        _apply_parity_report_override(
            metrics,
            execution_mode="nautilus_trade_fill",
            parity_report_requested=True,
        )
        assert metrics["result_class"] == RESULT_BLOCKED, (
            f"Native parity status '{bad_status}' must produce RESULT_BLOCKED"
        )


def test_parity_report_override_native_mode_pass_stays_validated() -> None:
    """FIX A: native runs where parity passes must remain VALIDATED."""
    metrics = {
        "result_class": RESULT_VALIDATED,
        "parity_report": {"status": "pass"},
    }
    _apply_parity_report_override(
        metrics,
        execution_mode="nautilus_trade_fill",
        parity_report_requested=True,
    )
    assert metrics["result_class"] == RESULT_VALIDATED


def test_compare_parity_metrics_warns_outside_tolerances() -> None:
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 1, "total_pnl": 12.0, "win_rate": 100.0, "total_fees": 0.5},
        compat_metrics={"total_trades": 2, "total_pnl": 10.0, "win_rate": 50.0, "total_fees": 0.1},
    )

    assert report["status"] == "warning"
    assert report["checks"]["trade_count"]["ok"] is False
