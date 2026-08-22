"""Unit tests for native metrics annotations in run_backtest_nautilus CLI."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend_nautilus.backtest.metrics import BacktestMetrics
from scripts.run_backtest_nautilus import (
    RESULT_BLOCKED,
    RESULT_VALIDATED,
    _annotate_native_execution_metrics,
    _annotate_parity_report,
    _apply_parity_report_override,
    _compat_baseline_env,
    _fidelity_summary_path,
    _augment_native_metrics,
    _compare_parity_metrics,
    get_gate_status,
)


def test_compat_parity_baseline_does_not_inherit_fresh_checkpoint_writer_env() -> None:
    env = _compat_baseline_env({
        "PATH": "kept",
        "RTB_FRESH_ARTIFACT_DIR": "shared-artifact",
        "RTB_FRESH_GENERATION_ID": "freshgen_1",
        "RTB_FRESH_STARTED_AT_NS": "123456789",
    })

    assert env == {"PATH": "kept"}


def test_parity_report_override_native_mode_baseline_failure_is_blocked() -> None:
    """A requested parity baseline that did not run cannot authorize VALIDATED."""
    metrics = {
        "result_class": RESULT_VALIDATED,
        "parity_report": {"status": "baseline_failed"},
    }

    _apply_parity_report_override(
        metrics,
        execution_mode="nautilus_trade_fill",
        parity_report_requested=True,
    )

    assert metrics["result_class"] == RESULT_BLOCKED


def test_native_runner_uses_sealed_fidelity_summary_override(tmp_path) -> None:
    sealed = tmp_path / "sealed-fidelity.json"

    assert _fidelity_summary_path("project", {"RTB_FIDELITY_GATES_SUMMARY": str(sealed)}) == str(sealed)


def test_fidelity_summary_rejects_future_or_unmatched_environment(tmp_path) -> None:
    """Only a past gate summary from this interpreter may authorize fidelity."""
    summary = tmp_path / "fidelity-summary.json"
    base = {
        "gate_status": "passed",
        "nautilus_trader_available": True,
        "python_executable": sys.executable,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    summary.write_text(json.dumps(base), encoding="utf-8")
    assert get_gate_status(summary)["gate_status"] == "passed"

    summary.write_text(
        json.dumps(base | {
            "generated_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
        }),
        encoding="utf-8",
    )
    assert get_gate_status(summary)["gate_status"] == "untested"

    summary.write_text(
        json.dumps(base | {"python_executable": "C:/unexpected/python.exe"}),
        encoding="utf-8",
    )
    assert get_gate_status(summary)["gate_status"] == "untested"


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


def test_annotate_native_execution_metrics_downgrades_liquidation_modeled_on_table_error() -> None:
    """JA2-002 / JD-B-001: when `_liq_table_error` is set on the strategy
    (surviving to this read after the JA2-001 on_stop/on_start fix),
    `liquidation_modeled` must be downgraded to False — the halt was NOT
    actually enforced this run, even though it was initially computed True
    from static nautilus_trade_fill + liquidation_halt_enabled flags."""
    metrics = {"liquidation_modeled": True}

    _annotate_native_execution_metrics(
        metrics=metrics,
        all_trades=[],
        closed_trades_for_metrics=0,
        strategy=SimpleNamespace(_liq_table_error="MarginTableError: bad table"),
    )

    assert metrics["liq_table_error"] == "MarginTableError: bad table"
    assert metrics["liquidation_modeled"] is False


def test_annotate_native_execution_metrics_keeps_liquidation_modeled_without_table_error() -> None:
    metrics = {"liquidation_modeled": True}

    _annotate_native_execution_metrics(
        metrics=metrics,
        all_trades=[],
        closed_trades_for_metrics=0,
        strategy=SimpleNamespace(_liq_table_error=None),
    )

    assert metrics["liq_table_error"] is None
    assert metrics["liquidation_modeled"] is True


def test_parity_report_records_warning_without_claiming_approval() -> None:
    metrics = {}

    _annotate_parity_report(metrics, "nautilus_trade_fill", requested=True)

    assert metrics["parity_report"]["status"] == "native_metrics_recorded_no_compat_rerun"
    assert metrics["parity_warnings"]


def test_compare_parity_metrics_passes_within_tolerances() -> None:
    # Realistic sample (N=20): win_rate is realizable (10/20 vs 9/20 = 1 marginal
    # flip = 5pp, within the count-based tolerance at N>=4) and fees differ within
    # the relative tolerance. The prior data (N=2, win_rate 50.2 vs 50.0) was
    # impossible — at 2 trades win_rate can only be 0/50/100% — and fell under the
    # R1 tiny-N exact-match guard. This realistic data exercises the within-tolerance
    # happy path the test is meant to lock.
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 40, "total_pnl": 10.05, "win_rate": 50.0, "total_fees": 1.01},
        compat_metrics={"total_trades": 40, "total_pnl": 10.00, "win_rate": 47.5, "total_fees": 1.00},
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


def test_parity_report_override_native_mode_warning_keeps_validated() -> None:
    """Native-vs-compat warning is informational and must not demote VALIDATED.

    Real 7-day Fresh runs emit parity_report.status='warning' when win_rate
    diverges within the by-design fill-model gap (native vs compat). That
    warning must not set result_class BLOCKED, or a PID-consistent Fresh
    receipt cannot reach VALIDATED.
    """
    metrics = {
        "result_class": RESULT_VALIDATED,
        "parity_report": {
            "status": "warning",
            "checks": {
                "win_rate": {"native": 25.0, "compat": 21.9, "ok": False},
                "total_pnl": {"informational_only": True},
                "total_fees": {"informational_only": True},
            },
        },
    }

    _apply_parity_report_override(
        metrics,
        execution_mode="nautilus_trade_fill",
        parity_report_requested=True,
    )

    assert metrics["result_class"] == RESULT_VALIDATED
    assert metrics["parity_report"]["status"] == "warning"


def test_parity_report_override_native_zero_trade_warning_keeps_validated() -> None:
    """Zero-trade parity is warning/inconclusive, not a BLOCKED demotion."""
    metrics = {
        "result_class": RESULT_VALIDATED,
        "parity_report": {
            "status": "warning",
            "checks": {
                "execution_observed": {"native": 0, "compat": 0, "ok": False},
            },
        },
    }

    _apply_parity_report_override(
        metrics,
        execution_mode="nautilus_trade_fill",
        parity_report_requested=True,
    )

    assert metrics["result_class"] == RESULT_VALIDATED


def test_parity_report_override_native_mode_structural_failure_is_blocked() -> None:
    """Native runs with a true structural parity failure MUST become BLOCKED.

    status 'error' and incomplete comparison ('native_metrics_recorded_no_compat_rerun')
    remain demotions. status 'warning' is covered separately and must stay VALIDATED.
    """
    for bad_status in ("error", "native_metrics_recorded_no_compat_rerun"):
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


def test_zero_trade_parity_is_not_vacuous() -> None:
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 0, "total_pnl": 0.0, "win_rate": 0.0, "total_fees": 0.0},
        compat_metrics={"total_trades": 0, "total_pnl": 0.0, "win_rate": 0.0, "total_fees": 0.0},
    )

    assert report["status"] == "warning"
    assert report["checks"]["execution_observed"]["ok"] is False


def test_baseline_infrastructure_failure_is_blocked_not_candidate_rejection() -> None:
    metrics = {
        "result_class": RESULT_VALIDATED,
        "parity_report": {"status": "baseline_failed"},
    }

    _apply_parity_report_override(
        metrics,
        execution_mode="nautilus_trade_fill",
        parity_report_requested=True,
    )

    assert metrics["result_class"] == RESULT_BLOCKED
    assert metrics["parity_report"]["classification"] == "infrastructure_blocked"


def test_production_fee_and_pnl_divergence_are_informational_only() -> None:
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 6, "total_pnl": -0.01, "win_rate": 50.0, "total_fees": 1.25},
        compat_metrics={"total_trades": 6, "total_pnl": -9.0, "win_rate": 50.0, "total_fees": 9.0},
    )

    assert report["status"] == "pass"
    assert report["checks"]["total_fees"]["ok"] is False
    assert report["checks"]["total_fees"]["informational_only"] is True
    assert report["checks"]["total_pnl"]["ok"] is False
    assert report["checks"]["total_pnl"]["informational_only"] is True


def test_production_compare_parity_metrics_tiny_n1_fails() -> None:
    """FIX C: production _compare_parity_metrics must fail on N=1 win_rate divergence.

    N=1 with 0% vs 100% win_rate, equal trade_count and fees — the gate must
    return status != 'pass'.  Mirrors test_parity_gate_tiny_sample_requires_exact_winrate
    in test_native_parity.py but calls the PRODUCTION function directly.
    """
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 1, "total_pnl": "1.0", "win_rate": "0.0", "total_fees": "1.83"},
        compat_metrics={"total_trades": 1, "total_pnl": "1.0", "win_rate": "100.0", "total_fees": "1.83"},
    )

    assert report["status"] != "pass", (
        f"N=1 win_rate divergence (0% vs 100%) must FAIL the production gate; "
        f"got {report['status']!r}. checks={report['checks']}"
    )
    assert report["checks"]["win_rate"]["allowed_trade_flips"] == 0


def test_production_compare_parity_metrics_tiny_n3_single_flip_fails() -> None:
    """FIX C: production _compare_parity_metrics must fail on N=3 single-flip divergence."""
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 3, "total_pnl": "1.0", "win_rate": "66.666667", "total_fees": "5.0"},
        compat_metrics={"total_trades": 3, "total_pnl": "1.0", "win_rate": "33.333333", "total_fees": "5.0"},
    )

    assert report["status"] != "pass", (
        f"N=3 single flip (33.3pp) must FAIL the production gate under tiny-sample exact-match; "
        f"got {report['status']!r}. checks={report['checks']}"
    )


def _native_args(**overrides) -> SimpleNamespace:
    defaults = dict(
        latency_ms=0.0,
        insert_latency_ms=0.0,
        cancel_latency_ms=0.0,
        prob_fill_on_limit=None,
        prob_slippage=None,
        fill_model_seed=42,
        slippage_pct=0.05,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_execution_haircut_keys_wired_into_native_metrics() -> None:
    """WU1 (fix/fill-fidelity-prompt6), mutation-proofed at FIX 4 (judgment-day
    round 1): calls the PRODUCTION `_augment_native_metrics` helper directly
    (not a re-implementation of its math) --
    metrics["execution_haircut"]/["total_pnl_haircut"]/["total_pnl_pct_haircut"]
    must exist for a nautilus_trade_fill run and total_pnl_haircut must equal
    total_pnl - execution_haircut["cost_usdt"] on this fixture.
    """
    capital = 1_000.0
    trades = [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 200.0,
            "realized_pnl": 18.0,
            "pnl_net": 18.0,
            "entry_fee": 0.4,
            "exit_fee": 0.44,
            "status": "CLOSED",
        },
        {
            "entry_price": 200.0,
            "exit_price": 190.0,
            "position_size_usdt": 400.0,
            "realized_pnl": -20.0,
            "pnl_net": -20.0,
            "entry_fee": 0.8,
            "exit_fee": 0.76,
            "status": "CLOSED",
        },
    ]
    equity_curve = [
        {"timestamp": 1, "equity": 998.0, "peak": 1018.0, "drawdown_pct": -1.9646}
    ]
    slippage_pct = 0.05

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=capital, equity_curve=equity_curve
    )
    args = _native_args(slippage_pct=slippage_pct)
    _augment_native_metrics(metrics, trades, args, capital, "nautilus_trade_fill")

    assert "execution_haircut" in metrics
    assert "total_pnl_haircut" in metrics
    assert "total_pnl_pct_haircut" in metrics
    assert metrics["total_pnl_haircut"] == metrics["total_pnl"] - metrics["execution_haircut"]["cost_usdt"]
    assert metrics["execution_haircut"]["cost_usdt"] > 0.0
    assert metrics["execution_haircut"]["anomalous_rows"] == 0
    # FIX 8: recorded (not "n/a_compat_mode") on a native run.
    assert metrics["fill_model"] != "n/a_compat_mode"


def test_augment_native_metrics_compat_mode_skips_haircut_and_fill_model() -> None:
    """FIX 8 (judgment-day round 1): a compat_fixed_slippage run must NOT get
    execution_haircut/*_haircut keys (native-only cost model) and must record
    fill_model as the explicit "n/a_compat_mode" sentinel (TradeSimulator
    ignores the venue FillModel entirely -- recording real probs there would
    be a knob with zero effect)."""
    metrics = {"total_pnl": 10.0}
    args = _native_args(prob_fill_on_limit=0.8, prob_slippage=0.1)

    _augment_native_metrics(metrics, [], args, 1000.0, "compat_fixed_slippage")

    assert "execution_haircut" not in metrics
    assert "total_pnl_haircut" not in metrics
    assert "total_pnl_pct_haircut" not in metrics
    assert metrics["fill_model"] == "n/a_compat_mode"
    # zero_latency_baseline is unconditional (both modes).
    assert metrics["zero_latency_baseline"] is True


def test_zero_latency_baseline_true_at_defaults() -> None:
    """WU3 (H2), mutation-proofed at FIX 4: calls the production helper --
    at CLI defaults (--latency-ms/--insert-latency-ms/--cancel-latency-ms all
    0.0), the flag must be True.
    """
    metrics = {"total_pnl": 0.0}
    args = _native_args()
    _augment_native_metrics(metrics, [], args, 1000.0, "nautilus_trade_fill")
    assert metrics["zero_latency_baseline"] is True


def test_zero_latency_baseline_false_when_latency_set() -> None:
    """WU3 (H2), mutation-proofed at FIX 4: any non-zero latency knob flips
    the flag to False, via the production helper."""
    for overrides in (
        dict(latency_ms=30.0, insert_latency_ms=0.0, cancel_latency_ms=0.0),
        dict(latency_ms=0.0, insert_latency_ms=5.0, cancel_latency_ms=0.0),
        dict(latency_ms=0.0, insert_latency_ms=0.0, cancel_latency_ms=5.0),
    ):
        metrics = {"total_pnl": 0.0}
        args = _native_args(**overrides)
        _augment_native_metrics(metrics, [], args, 1000.0, "nautilus_trade_fill")
        assert metrics["zero_latency_baseline"] is False


def test_production_compare_parity_metrics_tiny_n3_identical_winrate_passes() -> None:
    """FIX C: production _compare_parity_metrics must pass on N=3 with identical win_rate."""
    report = _compare_parity_metrics(
        native_metrics={"total_trades": 3, "total_pnl": "1.0", "win_rate": "66.666667", "total_fees": "5.0"},
        compat_metrics={"total_trades": 3, "total_pnl": "1.0", "win_rate": "66.666667", "total_fees": "5.0"},
    )

    assert report["status"] == "pass", (
        f"N=3 with identical win_rate must PASS the production gate; "
        f"got {report['status']!r}. checks={report['checks']}"
    )


# ── WU1 (fix/fill-fidelity-r4): haircut-adjusted ratio metrics ──────────────

def _haircut_fixture_trades() -> list:
    return [
        {
            "entry_price": 100.0,
            "exit_price": 110.0,
            "position_size_usdt": 200.0,
            "realized_pnl": 18.0,
            "pnl_net": 18.0,
            "entry_fee": 0.4,
            "exit_fee": 0.44,
            "status": "CLOSED",
        },
        {
            "entry_price": 200.0,
            "exit_price": 190.0,
            "position_size_usdt": 400.0,
            "realized_pnl": -20.0,
            "pnl_net": -20.0,
            "entry_fee": 0.8,
            "exit_fee": 0.76,
            "status": "CLOSED",
        },
    ]


def test_profit_factor_haircut_lower_than_raw_profit_factor() -> None:
    """A positive-cost fixture with wins and losses must have
    profit_factor_haircut < profit_factor (the haircut shrinks wins and/or
    deepens losses, never improves the ratio)."""
    capital = 1_000.0
    trades = _haircut_fixture_trades()
    equity_curve = [
        {"timestamp": 1, "equity": 998.0, "peak": 1018.0, "drawdown_pct": -1.9646}
    ]
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=capital, equity_curve=equity_curve
    )
    args = _native_args(slippage_pct=0.05)
    _augment_native_metrics(metrics, trades, args, capital, "nautilus_trade_fill")

    assert "profit_factor_haircut" in metrics
    assert "win_rate_haircut" in metrics
    assert "sharpe_ratio_haircut" in metrics
    assert "sortino_ratio_haircut" in metrics
    assert metrics["profit_factor_haircut"] < metrics["profit_factor"]


def test_haircut_ratio_keys_not_emitted_at_zero_slippage() -> None:
    """Gate: slippage_pct == 0 must NOT emit the *_haircut ratio keys, same
    gating discipline as total_pnl_haircut."""
    capital = 1_000.0
    trades = _haircut_fixture_trades()
    equity_curve = [
        {"timestamp": 1, "equity": 998.0, "peak": 1018.0, "drawdown_pct": -1.9646}
    ]
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=capital, equity_curve=equity_curve
    )
    args = _native_args(slippage_pct=0.0)
    _augment_native_metrics(metrics, trades, args, capital, "nautilus_trade_fill")

    # total_pnl_haircut and execution_haircut are still emitted (native mode) --
    # only the ratio keys are gated on slippage_pct > 0.
    assert "execution_haircut" in metrics
    assert "profit_factor_haircut" not in metrics
    assert "win_rate_haircut" not in metrics
    assert "sharpe_ratio_haircut" not in metrics
    assert "sortino_ratio_haircut" not in metrics


def test_haircut_ratio_keys_not_emitted_on_compat_mode() -> None:
    metrics = {"total_pnl": 10.0}
    trades = _haircut_fixture_trades()
    args = _native_args(slippage_pct=0.05)
    _augment_native_metrics(metrics, trades, args, 1000.0, "compat_fixed_slippage")

    assert "profit_factor_haircut" not in metrics
    assert "win_rate_haircut" not in metrics


def test_trades_gain_haircut_cost_usdt_annotation_summing_to_execution_haircut_cost() -> None:
    """Every input trade dict gains an additive haircut_cost_usdt key (mutated
    in place); the sum of ALL row costs equals execution_haircut's cost_usdt
    exactly (the EOD-synthetic row, if any, is annotated too even though it is
    later dropped from trades.json persistence by `_persistable_trades`)."""
    capital = 1_000.0
    trades = _haircut_fixture_trades()
    trades.append(
        {
            "entry_price": 150.0,
            "exit_price": None,
            "position_size_usdt": 300.0,
            "pnl_net": None,
            "status": "OPEN",
            "exit_source": "native_end_of_data_synthetic",
        }
    )
    equity_curve = [
        {"timestamp": 1, "equity": 998.0, "peak": 1018.0, "drawdown_pct": -1.9646}
    ]
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=capital, equity_curve=equity_curve
    )
    args = _native_args(slippage_pct=0.05)
    _augment_native_metrics(metrics, trades, args, capital, "nautilus_trade_fill")

    assert all("haircut_cost_usdt" in t for t in trades)
    assert sum(t["haircut_cost_usdt"] for t in trades) == metrics["execution_haircut"]["cost_usdt"]
