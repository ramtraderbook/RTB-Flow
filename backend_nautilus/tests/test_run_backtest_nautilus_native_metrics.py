"""Unit tests for native metrics annotations in run_backtest_nautilus CLI."""

from __future__ import annotations

from types import SimpleNamespace

from scripts.run_backtest_nautilus import (
    _annotate_native_execution_metrics,
    _annotate_parity_report,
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


def test_compare_parity_metrics_warns_outside_tolerances() -> None:
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 1, "total_pnl": 12.0, "win_rate": 100.0, "total_fees": 0.5},
        compat_metrics={"total_trades": 2, "total_pnl": 10.0, "win_rate": 50.0, "total_fees": 0.1},
    )

    assert report["status"] == "warning"
    assert report["checks"]["trade_count"]["ok"] is False
