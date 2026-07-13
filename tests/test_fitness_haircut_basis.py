"""Tests: FitnessEvaluator prefers haircut-adjusted PnL when available (H1 fidelity fix).

Run with default venv:
    python -m pytest tests/test_fitness_haircut_basis.py -v
"""
from __future__ import annotations

from backend.generator.fitness import FitnessEvaluator


def _base_metrics(**overrides) -> dict:
    metrics = {
        "total_pnl": 45.0,
        "profit_factor": 1.5,
        "max_drawdown_pct": 8.0,
        "max_drawdown_abs": 40.0,
        "total_trades": 50,
        "win_rate": 55.0,
        "avg_trade": 0.9,  # raw-PnL-based, 45.0 / 50
        "max_consecutive_losses": 5,
        "avg_win": 2.5,
        "avg_loss": -1.2,
        "sharpe_ratio": 1.2,
        "sortino_ratio": 1.8,
        "avg_duration_seconds": 1200.0,
    }
    metrics.update(overrides)
    return metrics


def _flat_equity(n: int = 10) -> list[dict]:
    return [
        {"timestamp": i * 3600_000, "equity": 500.0 + i, "peak": 500.0 + i, "drawdown_pct": 0.0}
        for i in range(n)
    ]


def test_haircut_present_drives_net_profit_and_avg_trade():
    """When total_pnl_haircut is present, net_profit/avg_trade_pnl derive from it."""
    metrics = _base_metrics(total_pnl_haircut=30.0)  # lower than raw total_pnl=45.0

    result = FitnessEvaluator().evaluate(
        strategy_name="native_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.haircut_applied is True
    assert result.net_profit == 30.0
    # avg_trade_pnl recomputed from haircut net_profit, NOT the raw avg_trade key
    assert result.avg_trade_pnl == 30.0 / 50


def test_win_rate_haircut_present_drives_reported_win_rate_and_min_win_rate_filter():
    """fill-fidelity R4 fix (JD Judge A, WARNING): win_rate must prefer
    win_rate_haircut when present, and that haircut-aware value must feed the
    eliminatory min_win_rate filter -- a native strategy whose win rate drops
    below min_win_rate under haircut must now be ELIMINATED, even though it
    would have passed on the optimistic raw win_rate."""
    from backend.generator.fitness import FitnessFilters

    metrics = _base_metrics(
        total_pnl_haircut=30.0,
        win_rate=55.0,          # raw -- passes default min_win_rate=40.0
        win_rate_haircut=35.0,  # haircut -- below default min_win_rate=40.0
    )

    result = FitnessEvaluator(filters=FitnessFilters(min_win_rate=40.0)).evaluate(
        strategy_name="native_run_haircut_wr",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.win_rate == 35.0
    assert result.passes_filters is False
    assert any("WR" in f for f in result.filter_failures)


def test_win_rate_haircut_absent_falls_back_to_raw_win_rate():
    """Cribado/compat metrics (no win_rate_haircut key) stay byte-identical to raw."""
    metrics = _base_metrics()  # no win_rate_haircut key, raw win_rate=55.0

    result = FitnessEvaluator().evaluate(
        strategy_name="cribado_run_wr",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.win_rate == 55.0


def test_haircut_absent_falls_back_to_raw_total_pnl():
    """Cribado/compat metrics (no total_pnl_haircut key) stay byte-identical to raw."""
    metrics = _base_metrics()  # no total_pnl_haircut key

    result = FitnessEvaluator().evaluate(
        strategy_name="cribado_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.haircut_applied is False
    assert result.net_profit == 45.0
    assert result.avg_trade_pnl == 0.9  # raw "avg_trade" key, unchanged


def test_haircut_applied_zero_trades_does_not_crash():
    """total_trades == 0 guard: avg_trade_pnl must not divide by zero."""
    metrics = _base_metrics(total_pnl_haircut=0.0, total_trades=0)

    result = FitnessEvaluator().evaluate(
        strategy_name="empty_run",
        metrics=metrics,
        equity_curve=[],
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.haircut_applied is True
    assert result.net_profit == 0.0
    # total_trades == 0 → falls back to the raw "avg_trade" key (0.9), guard avoids ZeroDivisionError
    assert result.avg_trade_pnl == 0.9


def test_to_dict_includes_haircut_applied():
    metrics = _base_metrics(total_pnl_haircut=30.0)
    result = FitnessEvaluator().evaluate(
        strategy_name="native_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )
    d = result.to_dict()
    assert "haircut_applied" in d
    assert d["haircut_applied"] is True


# ─── WU2: profit_factor / sharpe / sortino prefer-with-fallback (H-a/H-b) ─────


def test_profit_factor_haircut_present_drives_pf_and_filter():
    """profit_factor_haircut (lower than raw) is what evaluate() surfaces AND
    what the min_profit_factor eliminatory filter checks against."""
    metrics = _base_metrics(
        total_pnl_haircut=30.0,
        profit_factor=1.5,          # raw, would pass a 1.2 filter
        profit_factor_haircut=1.1,  # haircut, would FAIL a 1.2 filter
    )

    from backend.generator.fitness import FitnessFilters

    result = FitnessEvaluator(filters=FitnessFilters(min_profit_factor=1.2)).evaluate(
        strategy_name="native_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.profit_factor == 1.1
    assert not result.passes_filters
    assert any("PF" in f for f in result.filter_failures)


def test_profit_factor_haircut_absent_falls_back_to_raw():
    """No profit_factor_haircut key (Cribado/compat) -> raw profit_factor,
    byte-identical to pre-WU2 behavior."""
    metrics = _base_metrics()  # profit_factor=1.5, no *_haircut keys at all

    result = FitnessEvaluator().evaluate(
        strategy_name="cribado_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.profit_factor == 1.5


def test_sharpe_sortino_haircut_present_preferred_report_only():
    """sharpe/sortino prefer their *_haircut counterparts (H-b, display-only —
    neither feeds fitness_score nor a filter)."""
    metrics = _base_metrics(
        total_pnl_haircut=30.0,
        sharpe_ratio=1.2,
        sharpe_ratio_haircut=0.8,
        sortino_ratio=1.8,
        sortino_ratio_haircut=1.1,
    )

    result = FitnessEvaluator().evaluate(
        strategy_name="native_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.sharpe == 0.8
    assert result.sortino == 1.1


def test_sharpe_sortino_haircut_absent_falls_back_to_raw():
    metrics = _base_metrics()  # sharpe_ratio=1.2, sortino_ratio=1.8, no haircut keys

    result = FitnessEvaluator().evaluate(
        strategy_name="cribado_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.sharpe == 1.2
    assert result.sortino == 1.8


# ─── WU2 DEBT-FREEZE: composite fitness_score basis pinned (L-test-iii) ──────
#
# INTENTIONAL by design (see fitness.py module docstring "DEUDA DECLARADA",
# corrected fill-fidelity R4): ret_dd_ratio/profit_factor feed fitness_score
# from the HAIRCUT basis (when present), but stag_score/dd_score
# (equity-curve-derived, 45% combined weight) stay RAW — synthesizing a
# haircut-adjusted equity curve is out of scope (would need to align the
# per-trade haircut cost against the native ledger's equity snapshots, which
# don't map 1:1 to trades on a TP1 partial, without rewriting already-audited
# accounting). NOTE: a raw drawdown/stagnation reading here is OPTIMISTIC, not
# conservative — since cumulative haircut cost is non-decreasing, the true
# haircut-adjusted drawdown is always >= the raw drawdown, so RAW
# UNDERSTATES it. This test pins the expected composite so a silent basis
# drift (e.g. someone quietly making dd_score haircut-aware, or reverting the
# profit_factor preference) trips a concrete number instead of passing mute.


def test_fitness_score_debt_freeze_haircut_pf_raw_equity_curve():
    # net_profit (haircut) = 30.0, max_drawdown_abs (RAW) = 40.0
    # -> ret_dd_ratio = 30.0 / 40.0 = 0.75 -> rdr_score = 0.75/10 = 0.075
    # profit_factor_haircut = 1.1 -> pf_score = 1.1/5 = 0.22
    # equity curve: flat/rising 10 points -> stagnation_pct = 0.0 -> stag_score = 1.0
    # max_drawdown_pct RAW = 8.0 (positive in metrics) -> max_dd_pct = -8.0
    #   -> dd_score = 1 - 8/50 = 0.84
    metrics = _base_metrics(
        total_pnl_haircut=30.0,
        profit_factor_haircut=1.1,
        max_drawdown_pct=8.0,
        max_drawdown_abs=40.0,
    )

    result = FitnessEvaluator().evaluate(
        strategy_name="debt_freeze",
        metrics=metrics,
        equity_curve=_flat_equity(n=10),  # strictly rising -> 0% stagnation
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.net_profit == 30.0
    assert result.profit_factor == 1.1
    assert result.ret_dd_ratio == 0.75
    assert result.stagnation_pct == 0.0
    assert result.max_drawdown_pct == -8.0

    expected_fitness = round(
        (0.75 / 10.0) * 0.30
        + (1.1 / 5.0) * 0.25
        + (1.0 - 0.0 / 100.0) * 0.25
        + (1.0 - 8.0 / 50.0) * 0.20,
        4,
    )
    assert result.fitness_score == expected_fitness
